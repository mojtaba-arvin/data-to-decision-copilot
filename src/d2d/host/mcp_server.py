"""Authenticated Streamable HTTP MCP host backed by the local reference host."""

from __future__ import annotations

import base64
import binascii
import logging
import sqlite3
import time
from collections import OrderedDict, deque
from collections.abc import Awaitable
from threading import Lock
from typing import Any, cast
from urllib.parse import parse_qs, unquote_plus, urlsplit

import httpx2
import uvicorn
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken, TokenVerifier
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import AnyHttpUrl
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from d2d.host.auth import (
    LocalAuthStore,
    SessionCredentials,
)
from d2d.host.mcp_auth import (
    MCP_SCOPES,
    MCPAccessTokenCredentials,
    MCPAuthError,
    MCPAuthStore,
    MCPClientAuthenticationError,
)

logger = logging.getLogger("d2d.host.mcp")


_MAX_OAUTH_BODY_BYTES = 16 * 1024
_MAX_MCP_BODY_BYTES = 1024 * 1024
_MAX_MCP_SESSIONS = 100
_MCP_SESSION_IDLE_SECONDS = 15 * 60


class _ClientAuthLimiter:
    def __init__(
        self,
        *,
        max_attempts: int = 10,
        window_seconds: int = 60,
        global_max_attempts: int = 600,
        max_keys: int = 4096,
    ) -> None:
        self._max_attempts = max_attempts
        self._window_seconds = window_seconds
        self._global_max_attempts = global_max_attempts
        self._max_keys = max_keys
        self._attempts: OrderedDict[str, deque[float]] = OrderedDict()
        self._global_attempts: deque[float] = deque()
        self._lock = Lock()

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        with self._lock:
            while self._global_attempts and now - self._global_attempts[0] >= self._window_seconds:
                self._global_attempts.popleft()

            attempts = self._attempts.get(key)
            if attempts is None:
                if len(self._attempts) >= self._max_keys:
                    self._attempts.popitem(last=False)
                attempts = deque[float]()
                self._attempts[key] = attempts
            else:
                self._attempts.move_to_end(key)
            while attempts and now - attempts[0] >= self._window_seconds:
                attempts.popleft()
            if len(attempts) >= self._max_attempts:
                return False
            if len(self._global_attempts) >= self._global_max_attempts:
                return False

            self._global_attempts.append(now)
            attempts.append(now)
            return True

class LocalMCPTokenVerifier(TokenVerifier):
    def __init__(
        self,
        *,
        auth_store: LocalAuthStore,
        mcp_auth_store: MCPAuthStore,
        resource_url: str,
    ) -> None:
        self.auth_store = auth_store
        self.mcp_auth_store = mcp_auth_store
        self.resource_url = resource_url

    async def verify_token(self, token: str) -> AccessToken | None:
        try:
            verified = self.mcp_auth_store.verify_access_token(
                self.auth_store,
                token=token,
                resource=self.resource_url,
            )
        except Exception as exc:
            logger.error(
                "mcp.auth.token_verification_error error_type=%s",
                type(exc).__name__,
            )
            return None
        if verified is None:
            logger.warning("mcp.auth.token_rejected")
            return None
        return AccessToken(
            token=token,
            client_id=verified.client_id,
            scopes=list(verified.scopes),
            expires_at=verified.expires_at,
            resource=verified.resource,
            subject=verified.subject,
            claims={"tenant_id": verified.tenant_id},
        )


class BrowserHostClient:
    """Forward MCP operations through the sole Engine-owning browser host."""

    def __init__(
        self,
        *,
        auth_store: LocalAuthStore,
        browser_origin: str,
        browser_public_origin: str | None = None,
        timeout_seconds: float = 35.0,
    ) -> None:
        internal = urlsplit(browser_origin)
        public = urlsplit(browser_public_origin or browser_origin)
        internal_port = internal.port
        public_port = public.port
        internal_host = internal.hostname or ""
        is_loopback = internal_host in {"127.0.0.1", "localhost", "::1"}
        is_service_name = (
            "." not in internal_host
            and ":" not in internal_host
            and internal_host != "0.0.0.0"
            and internal_host.isascii()
            and len(internal_host) <= 63
            and bool(internal_host)
            and internal_host[0].isalnum()
            and internal_host[-1].isalnum()
            and all(char.isalnum() or char == "-" for char in internal_host)
        )
        if (
            internal.scheme != "http"
            or not internal.hostname
            or internal_port is None
            or not 1 <= internal_port <= 65535
            or internal.username is not None
            or internal.password is not None
            or internal.path not in ("", "/")
            or internal.query
            or internal.fragment
            or not (is_loopback or is_service_name)
        ):
            raise ValueError(
                "browser host internal origin must use loopback or a single-label service name"
            )
        if (
            public.scheme != "http"
            or public.hostname not in {"127.0.0.1", "localhost"}
            or public_port is None
            or not 1 <= public_port <= 65535
            or internal_port != public_port
            or public.username is not None
            or public.password is not None
            or public.path not in ("", "/")
            or public.query
            or public.fragment
        ):
            raise ValueError("browser host public origin must be an explicit loopback HTTP origin")
        self.auth_store = auth_store
        self.origin = f"http://{internal.netloc}"
        self.host_header = public.netloc
        self.origin_header = f"http://{public.netloc}"
        self.timeout_seconds = timeout_seconds

    async def request(
        self,
        *,
        user_id: str,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
    ) -> Any:
        if method not in {"GET", "POST"} or not path.startswith("/api/") or "?" in path or "#" in path:
            raise ToolError("The requested local host operation is not allowed.")
        try:
            credentials: SessionCredentials = self.auth_store.create_session(
                user_id,
                ttl_seconds=min(120, self.auth_store.session_ttl_seconds),
            )
        except Exception as exc:
            raise ToolError("The authenticated local user is no longer available.") from exc

        headers = {
            "Host": self.host_header,
            "Origin": self.origin_header,
            "Cookie": f"d2d_session={credentials.session_token}",
            "X-CSRF-Token": credentials.csrf_token,
        }
        try:
            async with httpx2.AsyncClient(
                timeout=self.timeout_seconds,
                trust_env=False,
                follow_redirects=False,
            ) as client:
                response = await client.request(
                    method,
                    f"{self.origin}{path}",
                    headers=headers,
                    json=payload if method == "POST" else None,
                )
            if response.status_code in {401, 403}:
                raise ToolError("The local user is not authorized for this operation.")
            if response.status_code == 404:
                raise ToolError("The requested tenant resource was not found.")
            if response.status_code == 429:
                raise ToolError("The principal's execution budget is currently exhausted.")
            if response.status_code == 400:
                raise ToolError("The local host rejected the operation parameters.")
            if response.status_code >= 500:
                raise ToolError("The local host could not complete the operation.")
            response.raise_for_status()
            if not response.content:
                return {}
            return response.json()
        except ToolError:
            raise
        except (httpx2.HTTPError, ValueError) as exc:
            raise ToolError("The local host is unavailable or returned an invalid response.") from exc
        finally:
            try:
                revoked = self.auth_store.revoke_session(credentials.session_token)
                if not revoked:
                    logger.warning(
                        "mcp.internal_session_revoke_noop subject=%s",
                        user_id,
                    )
            except Exception as exc:
                logger.error(
                    "mcp.internal_session_revoke_error subject=%s error_type=%s",
                    user_id,
                    type(exc).__name__,
                )


def _parse_public_url(
    public_url: str,
    *,
    bind_host: str,
    port: int,
    allow_container_bind: bool = False,
) -> tuple[str, str, list[str], list[str]]:
    parsed = urlsplit(public_url)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in ("", "/")
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("public MCP URL must be an origin without a path, query, or fragment")
    if bind_host in {"127.0.0.1", "::1"}:
        if allow_container_bind:
            raise ValueError("--allow-container-bind requires bind host 0.0.0.0")
        local_host = bind_host
    elif bind_host == "0.0.0.0":
        if not allow_container_bind:
            raise ValueError("non-loopback MCP binds require --allow-container-bind")
        local_host = "127.0.0.1"
    else:
        raise ValueError("the MCP listener supports only loopback or explicit container binds")
    if parsed.scheme == "http":
        if bind_host == "0.0.0.0":
            valid_public_host = parsed.hostname in {"127.0.0.1", "localhost"}
        else:
            valid_public_host = parsed.hostname == bind_host
        if not valid_public_host or parsed.port != port:
            raise ValueError(
                "remote MCP URLs must use HTTPS and local HTTP URLs must match the loopback listener and port"
            )
    issuer_url = f"{parsed.scheme}://{parsed.netloc}"
    resource_url = f"{issuer_url}/mcp"
    local_netloc = f"[{local_host}]:{port}" if ":" in local_host else f"{local_host}:{port}"
    local_origin = f"http://{local_netloc}"
    allowed_hosts = [parsed.netloc, local_netloc]
    if parsed.scheme == "https" and parsed.port is None:
        allowed_hosts.append(f"{parsed.hostname}:443")
    allowed_origins = [issuer_url, local_origin]
    return issuer_url, resource_url, allowed_hosts, allowed_origins


def _reject_untrusted_custom_request(
    request: Request,
    *,
    allowed_hosts: list[str],
    allowed_origins: list[str],
) -> Response | None:
    hosts = request.headers.getlist("host")
    if len(hosts) != 1 or hosts[0].lower() not in {
        value.lower() for value in allowed_hosts
    }:
        return Response(status_code=421)
    origins = request.headers.getlist("origin")
    if len(origins) > 1 or (
        origins and origins[0].lower() not in {value.lower() for value in allowed_origins}
    ):
        return Response(status_code=403)
    return None


def _oauth_response(
    payload: dict[str, object],
    status_code: int = 200,
    *,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    response_headers = {
        "Cache-Control": "no-store",
        "Pragma": "no-cache",
    }
    response_headers.update(headers or {})
    return JSONResponse(payload, status_code=status_code, headers=response_headers)


async def _read_oauth_form(request: Request) -> dict[str, str]:
    lengths = request.headers.getlist("content-length")
    if (
        len(lengths) != 1
        or "transfer-encoding" in request.headers
        or request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        != "application/x-www-form-urlencoded"
    ):
        raise ValueError("invalid_request")
    try:
        content_length = int(lengths[0])
    except ValueError as exc:
        raise ValueError("invalid_request") from exc
    if content_length < 0 or content_length > _MAX_OAUTH_BODY_BYTES:
        raise ValueError("invalid_request")
    body = await request.body()
    if len(body) != content_length:
        raise ValueError("invalid_request")
    try:
        parsed = parse_qs(
            body.decode("ascii"),
            keep_blank_values=True,
            strict_parsing=True,
            max_num_fields=8,
        )
    except (UnicodeDecodeError, ValueError) as exc:
        raise ValueError("invalid_request") from exc
    if any(len(values) != 1 for values in parsed.values()):
        raise ValueError("invalid_request")
    return {key: values[0] for key, values in parsed.items()}


def _basic_credentials(request: Request) -> tuple[str, str]:
    authorization_headers = request.headers.getlist("authorization")
    if len(authorization_headers) != 1 or len(authorization_headers[0]) > 1024:
        raise MCPClientAuthenticationError("OAuth client authentication failed")
    header = authorization_headers[0]
    try:
        scheme, encoded = header.split(" ", 1)
        if scheme.lower() != "basic":
            raise ValueError
        decoded = base64.b64decode(encoded, validate=True).decode("utf-8")
        client_id, client_secret = decoded.split(":", 1)
        return unquote_plus(client_id), unquote_plus(client_secret)
    except (ValueError, UnicodeDecodeError, binascii.Error) as exc:
        raise MCPClientAuthenticationError("OAuth client authentication failed") from exc


def _require_access_token(required_scope: str, tool_name: str) -> AccessToken:
    token = get_access_token()
    if token is None or not token.subject:
        logger.warning(
            "mcp.tool.denied tool=%s outcome=missing_identity",
            tool_name,
        )
        raise ToolError("An authenticated MCP client is required.")
    if required_scope not in token.scopes:
        logger.warning(
            "mcp.tool.denied tool=%s client_id=%s subject=%s tenant_id=%s required_scope=%s outcome=insufficient_scope",
            tool_name,
            token.client_id,
            token.subject,
            token.claims.get("tenant_id", "unknown") if token.claims else "unknown",
            required_scope,
        )
        raise ToolError(f"The authenticated client lacks the required scope: {required_scope}")
    return token


async def _audit_tool_call(
    token: AccessToken,
    tool_name: str,
    operation: Awaitable[Any],
) -> Any:
    started = time.monotonic()
    try:
        result = await operation
    except ToolError:
        logger.warning(
            "mcp.tool.completed tool=%s client_id=%s subject=%s tenant_id=%s outcome=rejected duration_ms=%d",
            tool_name,
            token.client_id,
            token.subject,
            token.claims.get("tenant_id", "unknown") if token.claims else "unknown",
            int((time.monotonic() - started) * 1000),
        )
        raise
    except Exception as exc:
        logger.error(
            "mcp.tool.completed tool=%s client_id=%s subject=%s tenant_id=%s outcome=error error_type=%s duration_ms=%d",
            tool_name,
            token.client_id,
            token.subject,
            token.claims.get("tenant_id", "unknown") if token.claims else "unknown",
            type(exc).__name__,
            int((time.monotonic() - started) * 1000),
        )
        raise ToolError("The local host operation failed.") from exc
    logger.info(
        "mcp.tool.completed tool=%s client_id=%s subject=%s tenant_id=%s outcome=success duration_ms=%d",
        tool_name,
        token.client_id,
        token.subject,
        token.claims.get("tenant_id", "unknown") if token.claims else "unknown",
        int((time.monotonic() - started) * 1000),
    )
    return result


def create_mcp_app(
    *,
    auth_store: LocalAuthStore,
    mcp_auth_store: MCPAuthStore,
    browser_origin: str = "http://127.0.0.1:8765",
    browser_public_origin: str = "http://127.0.0.1:8765",
    public_url: str = "http://127.0.0.1:8766",
    bind_host: str = "127.0.0.1",
    port: int = 8766,
    allow_container_bind: bool = False,
) -> Starlette:
    issuer_url, resource_url, allowed_hosts, allowed_origins = _parse_public_url(
        public_url,
        bind_host=bind_host,
        port=port,
        allow_container_bind=allow_container_bind,
    )
    browser = BrowserHostClient(
        auth_store=auth_store,
        browser_origin=browser_origin,
        browser_public_origin=browser_public_origin,
    )
    limiter = _ClientAuthLimiter()
    verifier = LocalMCPTokenVerifier(
        auth_store=auth_store,
        mcp_auth_store=mcp_auth_store,
        resource_url=resource_url,
    )
    auth_settings = AuthSettings(
        issuer_url=cast(AnyHttpUrl, issuer_url),
        resource_server_url=cast(AnyHttpUrl, resource_url),
        required_scopes=["mcp:connect"],
        validate_token_resource=True,
    )
    server = MCPServer(
        name="data-to-decision-copilot",
        title="Data-to-Decision Copilot",
        instructions=(
            "Use only the authenticated local user's permissions. Never infer or request tenant, "
            "principal, role, capability, or execution-budget identity from tool arguments."
        ),
        auth=auth_settings,
        token_verifier=verifier,
        log_level="WARNING",
    )

    @server.custom_route("/.well-known/oauth-authorization-server", methods=["GET"])
    async def authorization_server_metadata(request: Request) -> Response:
        rejected = _reject_untrusted_custom_request(
            request,
            allowed_hosts=allowed_hosts,
            allowed_origins=allowed_origins,
        )
        if rejected is not None:
            return rejected
        return JSONResponse(
            {
                "issuer": issuer_url,
                "authorization_endpoint": f"{issuer_url}/authorize",
                "token_endpoint": f"{issuer_url}/token",
                "revocation_endpoint": f"{issuer_url}/revoke",
                "grant_types_supported": ["client_credentials"],
                "token_endpoint_auth_methods_supported": ["client_secret_basic"],
                "revocation_endpoint_auth_methods_supported": ["client_secret_basic"],
                "response_types_supported": [],
                "scopes_supported": list(MCP_SCOPES),
            },
            headers={"Cache-Control": "public, max-age=300"},
        )

    @server.custom_route("/authorize", methods=["GET"])
    async def unsupported_authorization_endpoint(request: Request) -> Response:
        rejected = _reject_untrusted_custom_request(
            request,
            allowed_hosts=allowed_hosts,
            allowed_origins=allowed_origins,
        )
        if rejected is not None:
            return rejected
        return _oauth_response({"error": "unsupported_response_type"}, 400)

    @server.custom_route("/token", methods=["POST"])
    async def token_endpoint(request: Request) -> Response:
        rejected = _reject_untrusted_custom_request(
            request,
            allowed_hosts=allowed_hosts,
            allowed_origins=allowed_origins,
        )
        if rejected is not None:
            return rejected
        remote = request.client.host if request.client is not None else "unknown"
        client_id = ""
        rate_key = f"{remote}:unknown"
        try:
            client_id, client_secret = _basic_credentials(request)
            rate_key = f"{remote}:{client_id}"
            if not limiter.allow(rate_key):
                logger.warning("mcp.oauth.rate_limited")
                return _oauth_response({"error": "temporarily_unavailable"}, 429)
            form = await _read_oauth_form(request)
            if set(form) - {"grant_type", "scope", "resource"}:
                return _oauth_response({"error": "invalid_request"}, 400)
            if form.get("grant_type") != "client_credentials":
                return _oauth_response({"error": "unsupported_grant_type"}, 400)
            requested_resource = form.get("resource")
            if requested_resource is not None and requested_resource != resource_url:
                return _oauth_response({"error": "invalid_target"}, 400)
            scope_value = form.get("scope")
            scopes = tuple(scope_value.split()) if scope_value else None
            issued: MCPAccessTokenCredentials = mcp_auth_store.issue_access_token(
                auth_store,
                client_id=client_id,
                client_secret=client_secret,
                resource=resource_url,
                scopes=scopes,
            )
            logger.info(
                "mcp.oauth.token_issued client_id=%s subject=%s tenant_id=%s scopes=%s expires_in=%d",
                issued.client_id,
                issued.subject,
                issued.tenant_id,
                " ".join(issued.scopes),
                issued.expires_at - issued.created_at,
            )
            return _oauth_response(
                {
                    "access_token": issued.access_token,
                    "token_type": issued.token_type,
                    "expires_in": issued.expires_at - issued.created_at,
                    "scope": " ".join(issued.scopes),
                }
            )
        except MCPClientAuthenticationError:
            if not client_id and not limiter.allow(rate_key):
                logger.warning("mcp.oauth.rate_limited")
                return _oauth_response({"error": "temporarily_unavailable"}, 429)
            logger.warning("mcp.oauth.client_auth_failed")
            return _oauth_response(
                {"error": "invalid_client"},
                401,
                headers={"WWW-Authenticate": 'Basic realm="d2d-mcp"'},
            )
        except MCPAuthError:
            logger.warning("mcp.oauth.scope_rejected client_id=%s", client_id)
            return _oauth_response({"error": "invalid_scope"}, 400)
        except ValueError:
            logger.warning("mcp.oauth.invalid_request")
            return _oauth_response({"error": "invalid_request"}, 400)
        except sqlite3.Error as exc:
            logger.error("mcp.oauth.token_store_error error_type=%s", type(exc).__name__)
            return _oauth_response({"error": "server_error"}, 500)

    @server.custom_route("/revoke", methods=["POST"])
    async def revoke_endpoint(request: Request) -> Response:
        rejected = _reject_untrusted_custom_request(
            request,
            allowed_hosts=allowed_hosts,
            allowed_origins=allowed_origins,
        )
        if rejected is not None:
            return rejected
        remote = request.client.host if request.client is not None else "unknown"
        client_id = ""
        rate_key = f"{remote}:unknown"
        try:
            client_id, client_secret = _basic_credentials(request)
            rate_key = f"{remote}:{client_id}"
        except MCPClientAuthenticationError:
            if not limiter.allow(rate_key):
                logger.warning("mcp.oauth.rate_limited")
                return _oauth_response({"error": "temporarily_unavailable"}, 429)
            logger.warning("mcp.oauth.revocation_auth_failed")
            return _oauth_response(
                {"error": "invalid_client"},
                401,
                headers={"WWW-Authenticate": 'Basic realm="d2d-mcp"'},
            )
        if not limiter.allow(rate_key):
            logger.warning("mcp.oauth.rate_limited")
            return _oauth_response({"error": "temporarily_unavailable"}, 429)
        try:
            client = mcp_auth_store.authenticate_client(
                auth_store,
                client_id=client_id,
                client_secret=client_secret,
            )
        except sqlite3.Error as exc:
            logger.error("mcp.oauth.revoke_store_error error_type=%s", type(exc).__name__)
            return _oauth_response({"error": "server_error"}, 500)
        if client is None:
            logger.warning("mcp.oauth.revocation_auth_failed")
            return _oauth_response(
                {"error": "invalid_client"},
                401,
                headers={"WWW-Authenticate": 'Basic realm="d2d-mcp"'},
            )
        try:
            form = await _read_oauth_form(request)
        except ValueError:
            return _oauth_response({"error": "invalid_request"}, 400)
        if set(form) - {"token", "token_type_hint"} or not form.get("token"):
            return _oauth_response({"error": "invalid_request"}, 400)
        try:
            revoked = mcp_auth_store.revoke_access_token(token=form["token"], client_id=client_id)
        except sqlite3.Error as exc:
            logger.error("mcp.oauth.revoke_store_error error_type=%s", type(exc).__name__)
            return _oauth_response({"error": "server_error"}, 500)
        logger.info(
            "mcp.oauth.token_revocation client_id=%s matched=%s",
            client_id,
            revoked,
        )
        return Response(
            status_code=200,
            headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
        )

    @server.tool(
        name="d2d_query",
        description="Ask a data question using the authenticated local user's query permissions.",
    )
    async def d2d_query(question: str) -> dict[str, Any]:
        token = _require_access_token("query:execute", "d2d_query")
        if not question.strip() or len(question) > 10_000:
            raise ToolError("Question must contain 1 to 10000 characters.")
        return await _audit_tool_call(
            token,
            "d2d_query",
            browser.request(
                user_id=token.subject or "",
                method="POST",
                path="/api/query",
                payload={"question": question},
            ),
        )

    @server.tool(
        name="d2d_get_schema",
        description="Read the tenant's available data schema.",
    )
    async def d2d_get_schema() -> dict[str, Any]:
        token = _require_access_token("schema:read", "d2d_get_schema")
        return await _audit_tool_call(
            token,
            "d2d_get_schema",
            browser.request(
                user_id=token.subject or "",
                method="GET",
                path="/api/schema",
            ),
        )

    @server.tool(
        name="d2d_get_history",
        description="Read recent decision and query history allowed for the authenticated user.",
    )
    async def d2d_get_history() -> list[dict[str, Any]]:
        token = _require_access_token("history:read", "d2d_get_history")
        return await _audit_tool_call(
            token,
            "d2d_get_history",
            browser.request(
                user_id=token.subject or "",
                method="GET",
                path="/api/history",
            ),
        )

    @server.tool(
        name="d2d_list_traces",
        description="List execution traces available to the authenticated user.",
    )
    async def d2d_list_traces() -> list[dict[str, Any]]:
        token = _require_access_token("trace:read", "d2d_list_traces")
        return await _audit_tool_call(
            token,
            "d2d_list_traces",
            browser.request(
                user_id=token.subject or "",
                method="GET",
                path="/api/traces",
            ),
        )

    @server.tool(
        name="d2d_get_trace",
        description="Read one execution trace by its identifier.",
    )
    async def d2d_get_trace(trace_id: str) -> dict[str, Any]:
        token = _require_access_token("trace:read", "d2d_get_trace")
        if not trace_id or len(trace_id) > 256:
            raise ToolError("Trace identifier is invalid.")
        from urllib.parse import quote

        return await _audit_tool_call(
            token,
            "d2d_get_trace",
            browser.request(
                user_id=token.subject or "",
                method="GET",
                path=f"/api/traces/{quote(trace_id, safe='')}",
            ),
        )

    @server.tool(
        name="d2d_get_evidence",
        description="Read one evidence record by its identifier.",
    )
    async def d2d_get_evidence(evidence_id: str) -> dict[str, Any]:
        token = _require_access_token("evidence:read", "d2d_get_evidence")
        if not evidence_id or len(evidence_id) > 256:
            raise ToolError("Evidence identifier is invalid.")
        from urllib.parse import quote

        return await _audit_tool_call(
            token,
            "d2d_get_evidence",
            browser.request(
                user_id=token.subject or "",
                method="GET",
                path=f"/api/evidence/{quote(evidence_id, safe='')}",
            ),
        )

    @server.tool(
        name="d2d_readiness",
        description="Read the tenant service readiness state.",
    )
    async def d2d_readiness() -> dict[str, Any]:
        token = _require_access_token("service:read", "d2d_readiness")
        return await _audit_tool_call(
            token,
            "d2d_readiness",
            browser.request(
                user_id=token.subject or "",
                method="GET",
                path="/api/readiness",
            ),
        )

    @server.tool(
        name="d2d_verify_evidence",
        description="Run the evidence integrity verification available to the authenticated user.",
    )
    async def d2d_verify_evidence() -> dict[str, Any]:
        token = _require_access_token("evidence:verify", "d2d_verify_evidence")
        return await _audit_tool_call(
            token,
            "d2d_verify_evidence",
            browser.request(
                user_id=token.subject or "",
                method="POST",
                path="/api/evidence/verify",
                payload={},
            ),
        )

    @server.tool(
        name="d2d_verify_traces",
        description="Run trace integrity verification available to the authenticated user.",
    )
    async def d2d_verify_traces() -> dict[str, Any]:
        token = _require_access_token("trace:verify", "d2d_verify_traces")
        return await _audit_tool_call(
            token,
            "d2d_verify_traces",
            browser.request(
                user_id=token.subject or "",
                method="POST",
                path="/api/traces/verify",
                payload={},
            ),
        )

    @server.tool(
        name="d2d_submit_decision",
        description="Submit a human decision proposal using the authenticated local user's permissions.",
    )
    async def d2d_submit_decision(
        question: str,
        evidence_id: str,
        decision: dict[str, Any],
        claims: list[dict[str, Any]],
    ) -> dict[str, Any]:
        token = _require_access_token("decision:submit", "d2d_submit_decision")
        if not question.strip() or len(question) > 10_000:
            raise ToolError("Question must contain 1 to 10000 characters.")
        if not evidence_id or len(evidence_id) > 256 or len(claims) > 500:
            raise ToolError("Decision proposal parameters exceed the allowed bounds.")
        return await _audit_tool_call(
            token,
            "d2d_submit_decision",
            browser.request(
                user_id=token.subject or "",
                method="POST",
                path="/api/decisions",
                payload={
                    "question": question,
                    "evidence_id": evidence_id,
                    "decision": decision,
                    "claims": claims,
                },
            ),
        )

    app = server.streamable_http_app(
        streamable_http_path="/mcp",
        json_response=False,
        stateless_http=False,
        max_request_body_size=_MAX_MCP_BODY_BYTES,
        session_idle_timeout=_MCP_SESSION_IDLE_SECONDS,
        max_sessions=_MAX_MCP_SESSIONS,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=allowed_hosts,
            allowed_origins=allowed_origins,
        ),
        host=bind_host,
    )

    # MCP SDK 2.3 exposes only required_scopes in AuthSettings. Advertise the
    # supported tool scopes separately so OAuth clients request them, while the
    # token issuer narrows each grant to the client's provisioned permissions.
    metadata_path = "/.well-known/oauth-protected-resource/mcp"

    async def protected_resource_metadata(request: Request) -> Response:
        rejected = _reject_untrusted_custom_request(
            request,
            allowed_hosts=allowed_hosts,
            allowed_origins=allowed_origins,
        )
        if rejected is not None:
            return rejected
        return JSONResponse(
            {
                "resource": resource_url,
                "authorization_servers": [issuer_url],
                "scopes_supported": list(MCP_SCOPES),
                "bearer_methods_supported": ["header"],
            },
            headers={"Cache-Control": "public, max-age=300"},
        )

    app.router.routes = [
        route for route in app.router.routes if getattr(route, "path", None) != metadata_path
    ]
    app.router.routes.insert(
        0,
        Route(metadata_path, endpoint=protected_resource_metadata, methods=["GET"]),
    )
    return app


def run_mcp_server(
    *,
    auth_store: LocalAuthStore,
    mcp_auth_store: MCPAuthStore,
    browser_origin: str = "http://127.0.0.1:8765",
    browser_public_origin: str = "http://127.0.0.1:8765",
    public_url: str = "http://127.0.0.1:8766",
    bind_host: str = "127.0.0.1",
    port: int = 8766,
    allow_container_bind: bool = False,
) -> None:
    app = create_mcp_app(
        auth_store=auth_store,
        mcp_auth_store=mcp_auth_store,
        browser_origin=browser_origin,
        browser_public_origin=browser_public_origin,
        public_url=public_url,
        bind_host=bind_host,
        port=port,
        allow_container_bind=allow_container_bind,
    )
    uvicorn.run(
        app,
        host=bind_host,
        port=port,
        log_level="info",
        access_log=False,
        proxy_headers=False,
        server_header=False,
        timeout_keep_alive=5,
        limit_concurrency=100,
    )

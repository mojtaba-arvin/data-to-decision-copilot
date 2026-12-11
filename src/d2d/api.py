"""Loopback-only JSON REST API for the shared copilot service."""
from __future__ import annotations

import asyncio
import errno
import ipaddress
import json
import logging
import secrets
import socket
import sqlite3
import ssl
import time
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import BoundedSemaphore, Condition
from typing import Any, cast
from urllib.parse import unquote

from d2d.application import CopilotService
from d2d.core.contracts import Decision, DecisionClaim
from d2d.core.model_planning import QueryAbstainedError
from d2d.core.ollama_provider import OllamaProviderError, OllamaProviderTimeoutError
from d2d.core.query_planning import QueryInputError
from d2d.core.sql_executor import QueryExecutionError, QueryTimeoutError, QueryWorkerError
from d2d.engine import (
    Engine,
    EngineCapability,
    ExecutionBudget,
    ExecutionContext,
    HumanProposalRequest,
    QueryRequest,
    ResourceLimitError,
)
from d2d.identity import IdentityRegistry
from d2d.identity_quota import PrincipalQueryLimiter
from d2d.protocols import require_adapter_capabilities
from d2d.tenant_runtime import TenantServicePool

_MAX_BODY_BYTES = 8_192
_logger = logging.getLogger(__name__)
_ROLE_CAPABILITIES = {
    "service:read": EngineCapability.SERVICE_READ,
    "schema:read": EngineCapability.SCHEMA_READ,
    "query:execute": EngineCapability.QUERY_EXECUTE,
    "history:read": EngineCapability.HISTORY_READ,
    "trace:read": EngineCapability.TRACE_READ,
    "decision:submit": EngineCapability.DECISION_SUBMIT,
}


class _DrainableThreadingHTTPServer(ThreadingHTTPServer):
    daemon_threads = False
    block_on_close = True

    def __init__(
        self,
        server_address: tuple[str, int],
        handler: type[BaseHTTPRequestHandler],
        *,
        socket_timeout: float,
    ) -> None:
        self._socket_timeout = socket_timeout
        self._active_condition = Condition()
        self._active_handlers = 0
        super().__init__(server_address, handler)

    def handler_started(self) -> None:
        with self._active_condition:
            self._active_handlers += 1

    def handler_finished(self) -> None:
        with self._active_condition:
            self._active_handlers -= 1
            self._active_condition.notify_all()

    @property
    def active_handlers(self) -> int:
        """Return the current number of accepted connections being handled."""
        with self._active_condition:
            return self._active_handlers

    def wait_for_idle(self, timeout_seconds: float) -> bool:
        """Wait at most timeout_seconds for active request handlers to finish."""
        if timeout_seconds < 0:
            raise ValueError("shutdown drain timeout must not be negative")
        deadline = time.monotonic() + timeout_seconds
        with self._active_condition:
            while self._active_handlers:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._active_condition.wait(remaining)
        return True

    def get_request(self) -> tuple[socket.socket, Any]:
        connection, address = super().get_request()
        connection.settimeout(self._socket_timeout)
        return connection, address


def validate_server_config(
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    max_concurrent_queries: int = 4,
    request_socket_timeout_seconds: float = 10.0,
    bearer_token: str | None = None,
    tls_certfile: str | None = None,
    tls_keyfile: str | None = None,
    identity_registry_configured: bool = False,
    allow_insecure_container_bind: bool = False,
    trusted_client_cidrs: tuple[str, ...] = (),
) -> None:
    """Validate REST bind and transport settings without opening service resources."""
    if not 0 <= port <= 65_535:
        raise ValueError("REST API port must be between 0 and 65535")
    if not 1 <= max_concurrent_queries <= 32:
        raise ValueError("max_concurrent_queries must be between 1 and 32")
    if not 1.0 <= request_socket_timeout_seconds <= 120.0:
        raise ValueError("request_socket_timeout_seconds must be between 1 and 120")
    try:
        is_loopback = host.lower() == "localhost" or ipaddress.ip_address(host).is_loopback
    except ValueError as exc:
        raise ValueError("REST API host must be localhost or a valid IP address") from exc
    if bearer_token is not None and len(bearer_token) < 32:
        raise ValueError("REST bearer token must contain at least 32 characters")
    local_container_bind = (
        allow_insecure_container_bind
        and host == "0.0.0.0"
        and bearer_token is None
        and tls_certfile is None
        and tls_keyfile is None
        and not identity_registry_configured
    )
    if allow_insecure_container_bind and not local_container_bind:
        raise ValueError(
            "insecure container bind is allowed only for an unauthenticated 0.0.0.0 listener"
        )
    try:
        networks = tuple(ipaddress.ip_network(item, strict=False) for item in trusted_client_cidrs)
    except ValueError as exc:
        raise ValueError("trusted client CIDRs must be valid IP networks") from exc
    if not is_loopback and not local_container_bind and (
        (not bearer_token and not identity_registry_configured)
        or not tls_certfile
        or not tls_keyfile
    ):
        raise ValueError(
            "remote REST binds require a principal registry or shared bearer token and TLS certificate/key"
        )
    if (tls_certfile is None) != (tls_keyfile is None):
        raise ValueError("TLS certificate and key must be configured together")
    if tls_certfile is not None and tls_keyfile is not None:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        try:
            context.load_cert_chain(certfile=tls_certfile, keyfile=tls_keyfile)
        except (OSError, ssl.SSLError) as exc:
            raise ValueError("REST TLS certificate/key could not be loaded") from exc
    if not is_loopback and not local_container_bind and not networks:
        raise ValueError("remote REST binds require at least one trusted client CIDR")


def create_server(
    service: CopilotService | TenantServicePool, *, host: str = "127.0.0.1", port: int = 8765,
    max_concurrent_queries: int = 4,
    request_socket_timeout_seconds: float = 10.0,
    bearer_token: str | None = None,
    tls_certfile: str | None = None,
    tls_keyfile: str | None = None,
    identity_registry: IdentityRegistry | None = None,
    allow_insecure_container_bind: bool = False,
    trusted_client_cidrs: tuple[str, ...] = (),
) -> _DrainableThreadingHTTPServer:
    """Create a loopback or TLS-protected remote server.

    request_socket_timeout_seconds bounds idle socket I/O while reading or
    writing an HTTP request/response; it is not a total query execution deadline.
    """
    validate_server_config(
        host=host,
        port=port,
        max_concurrent_queries=max_concurrent_queries,
        request_socket_timeout_seconds=request_socket_timeout_seconds,
        bearer_token=bearer_token,
        tls_certfile=tls_certfile,
        tls_keyfile=tls_keyfile,
        identity_registry_configured=identity_registry is not None,
        allow_insecure_container_bind=allow_insecure_container_bind,
        trusted_client_cidrs=trusted_client_cidrs,
    )
    if identity_registry is not None and bearer_token is not None:
        raise ValueError("identity registry and shared bearer token are mutually exclusive")

    tenant_engines: dict[str, Engine] = {}
    engine: Engine | None = None
    if isinstance(service, TenantServicePool):
        require_adapter_capabilities(
            service, tenant_scoping=True, isolation_scope="process"
        )
        if identity_registry is None:
            raise ValueError("tenant service pool requires an authenticated identity registry")
        if set(identity_registry.tenant_ids) != set(service.tenant_ids):
            raise ValueError("identity registry tenant IDs must exactly match tenant runtime mappings")
        service.validate_all()
        tenant_engines = {
            tenant_id: Engine(
                service.resolve(tenant_id),
                tenant_id=tenant_id,
                max_budget=ExecutionBudget(max_concurrent_requests=min(2, max_concurrent_queries)),
            )
            for tenant_id in service.tenant_ids
        }
        engine_tenant_id = "local"
    else:
        if identity_registry is not None and len(identity_registry.tenant_ids) > 1:
            raise ValueError("multiple identity tenants require an isolated TenantServicePool")
        engine_tenant_id = identity_registry.tenant_id if identity_registry is not None else "local"
        engine = Engine(
            service,
            tenant_id=engine_tenant_id,
            max_budget=ExecutionBudget(max_concurrent_requests=max_concurrent_queries),
        )
    query_slots = BoundedSemaphore(max_concurrent_queries)
    principal_query_slots = (
        PrincipalQueryLimiter(max_concurrent=2) if identity_registry is not None else None
    )

    trusted_networks = tuple(ipaddress.ip_network(item, strict=False) for item in trusted_client_cidrs)

    class Handler(BaseHTTPRequestHandler):
        _principal_id: str | None = None
        _tenant_id: str | None = None
        _execution_context: ExecutionContext | None = None

        def setup(self) -> None:
            super().setup()
            cast(_DrainableThreadingHTTPServer, self.server).handler_started()

        def finish(self) -> None:
            try:
                super().finish()
            finally:
                cast(_DrainableThreadingHTTPServer, self.server).handler_finished()

        def _begin_request(self) -> None:
            self._request_started_at = time.monotonic()
            if self.path.startswith("/v1/traces/"):
                self._route_label = "/v1/traces/{trace_id}"
            elif self.path in {
                "/health", "/ready", "/v1/schema", "/v1/history",
                "/v1/traces", "/v1/query", "/v1/decision", "/v1/metrics",
            }:
                self._route_label = self.path
            else:
                self._route_label = "/unknown"

        def _send(self, status: int, payload: dict[str, object]) -> None:
            body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            if status == 401:
                self.send_header("WWW-Authenticate", 'Bearer realm="d2d"')
            self.end_headers()
            _logger.info(json.dumps({
                "timestamp": datetime.now(UTC).isoformat(),
                "event": "http_request",
                "method": getattr(self, "command", "UNKNOWN"),
                "route": getattr(self, "_route_label", "/unknown"),
                "status": status,
                "principal_id": getattr(self, "_principal_id", None),
                "tenant_id": getattr(self, "_tenant_id", None),
                "duration_ms": round(
                    (time.monotonic() - getattr(self, "_request_started_at", time.monotonic()))
                    * 1000,
                    2,
                ),
            }, separators=(",", ":")))
            self.wfile.write(body)

        def _send_request_failure(self, exc: Exception) -> None:
            if isinstance(exc, OllamaProviderTimeoutError):
                status, code = 504, "query_timeout"
            elif isinstance(exc, OllamaProviderError):
                status, code = 503, "model_unavailable"
            elif isinstance(exc, QueryTimeoutError):
                status, code = 504, "query_timeout"
            elif isinstance(exc, QueryWorkerError):
                status, code = 503, "query_worker_unavailable"
            elif isinstance(exc, QueryExecutionError):
                status, code = 422, "query_execution_failed"
            elif isinstance(exc, sqlite3.OperationalError):
                message = str(exc).lower()
                if "locked" in message or "busy" in message:
                    status, code = 503, "storage_busy"
                elif "full" in message or "disk i/o" in message or "readonly" in message:
                    status, code = 507, "storage_unavailable"
                else:
                    status, code = 503, "storage_unavailable"
            elif isinstance(exc, sqlite3.DatabaseError):
                status, code = 503, "storage_unavailable"
            elif isinstance(exc, OSError) and exc.errno == errno.ENOSPC:
                status, code = 507, "storage_unavailable"
            elif isinstance(exc, OSError) and exc.errno in (errno.EACCES, errno.EROFS):
                status, code = 503, "storage_unavailable"
            else:
                status, code = 500, "request_failed"
            _logger.error(json.dumps({
                "timestamp": datetime.now(UTC).isoformat(),
                "event": "request_failure",
                "route": getattr(self, "_route_label", "/unknown"),
                "status": status,
                "error_code": code,
            }, separators=(",", ":")))
            self._send(status, {"error": code})

        def _request_engine(self) -> Engine:
            if isinstance(service, TenantServicePool):
                if self._tenant_id is None:
                    raise RuntimeError("tenant runtime requires an authenticated principal")
                try:
                    return tenant_engines[self._tenant_id]
                except KeyError:
                    raise RuntimeError("authenticated tenant has no isolated Engine") from None
            if engine is None:
                raise RuntimeError("Engine is unavailable")
            return engine

        def _trusted_client(self) -> bool:
            if not trusted_networks:
                return True
            try:
                address = ipaddress.ip_address(self.client_address[0])
            except ValueError:
                address = None
            if address is not None and any(address in network for network in trusted_networks):
                return True
            self._send(403, {"error": "client_address_not_trusted"})
            return False

        def _authorized(self, required_role: str) -> bool:
            if identity_registry is not None:
                supplied = self.headers.get("Authorization", "")
                prefix = "Bearer "
                token = supplied[len(prefix):] if supplied.startswith(prefix) else None
                principal = identity_registry.authenticate(token)
                if principal is None:
                    self._send(401, {"error": "unauthorized"})
                    return False
                self._principal_id = principal.principal_id
                self._tenant_id = principal.tenant_id
                if required_role not in principal.roles:
                    self._send(403, {"error": "forbidden"})
                    return False
                capabilities = frozenset(
                    _ROLE_CAPABILITIES[role]
                    for role in principal.roles
                    if role in _ROLE_CAPABILITIES
                )
                self._execution_context = ExecutionContext(
                    subject_id=principal.principal_id,
                    tenant_id=principal.tenant_id,
                    capabilities=capabilities,
                    budget=ExecutionBudget(
                        max_concurrent_requests=min(2, max_concurrent_queries)
                    ),
                )
                return True
            if bearer_token is None:
                self._execution_context = ExecutionContext(
                    subject_id="local-loopback-service",
                    tenant_id=engine_tenant_id,
                    capabilities=frozenset({_ROLE_CAPABILITIES[required_role]}),
                    budget=ExecutionBudget(max_concurrent_requests=max_concurrent_queries),
                )
                return True
            supplied = self.headers.get("Authorization", "")
            expected = f"Bearer {bearer_token}"
            if secrets.compare_digest(supplied, expected):
                self._execution_context = ExecutionContext(
                    subject_id="shared-bearer-service",
                    tenant_id=engine_tenant_id,
                    capabilities=frozenset({_ROLE_CAPABILITIES[required_role]}),
                    budget=ExecutionBudget(max_concurrent_requests=max_concurrent_queries),
                )
                return True
            self._send(401, {"error": "unauthorized"})
            return False

        def _serve_browser_shell(self) -> None:
            asset = Path(__file__).with_name("web") / "index.html"
            try:
                body = asset.read_bytes()
            except OSError:
                self._send(503, {"error": "browser_ui_unavailable"})
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
            self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; script-src 'self' 'unsafe-inline'; "
                "style-src 'self' 'unsafe-inline'; connect-src 'self'; img-src 'self' data:; "
                "font-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'",
            )
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            self._begin_request()
            if not self._trusted_client():
                return
            request_path = self.path.partition("?")[0]
            if request_path in ("/", "/index.html"):
                if identity_registry is not None:
                    self._send(403, {"error": "browser_ui_not_supported_with_identity_registry"})
                    return
                self._serve_browser_shell()
                return
            if request_path in {"/health", "/ready"}:
                required_role = "service:read"
            elif request_path == "/v1/schema":
                required_role = "schema:read"
            elif request_path == "/v1/history":
                required_role = "history:read"
            elif request_path == "/v1/traces" or request_path.startswith("/v1/traces/"):
                required_role = "trace:read"
            else:
                required_role = "service:read"
            if not self._authorized(required_role):
                return
            try:
                request_engine = self._request_engine()
            except Exception:
                self._send(503, {"error": "tenant_runtime_unavailable"})
                return
            if self.path == "/health":
                self._send(200, {"status": "ok"})
            elif self.path == "/ready":
                context = self._execution_context
                if context is None:
                    self._send(401, {"error": "unauthorized"})
                    return
                report = request_engine.readiness(context=context)
                status = 200 if report["status"] == "ready" else 503
                self._send(status, report)
            elif request_path == "/v1/metrics":
                context = self._execution_context
                if context is None:
                    self._send(401, {"error": "unauthorized"})
                    return
                report = request_engine.runtime_metrics()
                if tenant_service_pool is not None:
                    report["storage"] = tenant_service_pool.storage_usage_summary(
                        context.tenant_id
                    )
                else:
                    report["storage"] = {
                        "status": "unavailable",
                        "reason": "tenant_resource_registry_not_configured",
                    }
                server = cast(_DrainableThreadingHTTPServer, self.server)
                report["http"] = {
                    "status": "measured",
                    "active_handlers": server.active_handlers,
                    "scope": "process",
                }
                self._send(200, report)
            elif self.path == "/v1/schema":
                context = self._execution_context
                if context is None:
                    self._send(401, {"error": "unauthorized"})
                    return
                self._send(200, request_engine.schema(context=context))
            elif self.path == "/v1/history":
                context = self._execution_context
                if context is None:
                    self._send(401, {"error": "unauthorized"})
                    return
                self._send(200, {"items": request_engine.history(context=context)})
            elif self.path == "/v1/traces":
                try:
                    context = self._execution_context
                    if context is None:
                        self._send(401, {"error": "unauthorized"})
                        return
                    self._send(200, {"items": request_engine.list_traces(context=context)})
                except ValueError:
                    self._send(503, {"error": "trace_verification_failed"})
            elif self.path.startswith("/v1/traces/"):
                trace_id = unquote(self.path.removeprefix("/v1/traces/"))
                if not trace_id or "/" in trace_id:
                    self._send(400, {"error": "invalid_trace_id"})
                    return
                try:
                    context = self._execution_context
                    if context is None:
                        self._send(401, {"error": "unauthorized"})
                        return
                    trace = request_engine.get_trace(trace_id, context=context)
                except ValueError:
                    self._send(503, {"error": "trace_verification_failed"})
                    return
                if trace is None:
                    self._send(404, {"error": "trace_not_found"})
                else:
                    self._send(200, trace.model_dump(mode="json"))
            else:
                self._send(404, {"error": "not_found"})

        def do_POST(self) -> None:
            self._begin_request()
            if not self._trusted_client():
                return
            if self.path not in ("/v1/query", "/v1/decision"):
                if not self._authorized("service:read"):
                    return
                self._send(404, {"error": "not_found"})
                return
            required_role = (
                "query:execute" if self.path == "/v1/query" else "decision:submit"
            )
            if not self._authorized(required_role):
                return
            try:
                request_engine = self._request_engine()
            except Exception:
                self._send(503, {"error": "tenant_runtime_unavailable"})
                return
            if self.headers.get_content_type() != "application/json":
                self._send(415, {"error": "invalid_input"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                self._send(400, {"error": "invalid_input"})
                return
            if length < 1 or length > _MAX_BODY_BYTES:
                self._send(413, {"error": "invalid_input"})
                return
            try:
                decoded: object = json.loads(self.rfile.read(length))
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._send(400, {"error": "invalid_input"})
                return
            if not isinstance(decoded, dict):
                self._send(400, {"error": "invalid_input"})
                return
            payload = cast(dict[str, object], decoded)
            if {"subject_id", "tenant_id", "principal_id", "roles", "capabilities", "budget"} & payload.keys():
                self._send(400, {"error": "invalid_input"})
                return
            question_value = payload.get("question")
            if not isinstance(question_value, str):
                self._send(400, {"error": "invalid_input"})
                return
            question = question_value
            if not question.strip() or len(question.encode("utf-8")) > _MAX_BODY_BYTES:
                self._send(400, {"error": "invalid_input"})
                return
            principal_id = self._principal_id
            principal_slot_acquired = False
            if principal_query_slots is not None:
                if principal_id is None or not principal_query_slots.acquire(principal_id):
                    request_engine.record_admission_denial()
                    self._send(503, {"error": "principal_busy"})
                    return
                principal_slot_acquired = True
            if not query_slots.acquire(blocking=False):
                request_engine.record_admission_denial()
                if (
                    principal_slot_acquired
                    and principal_id is not None
                    and principal_query_slots is not None
                ):
                    principal_query_slots.release(principal_id)
                self._send(503, {"error": "server_busy"})
                return
            try:
                try:
                    context = self._execution_context
                    if context is None:
                        self._send(401, {"error": "unauthorized"})
                        return
                    if self.path == "/v1/query":
                        self._send(
                            200,
                            asyncio.run(
                                request_engine.query_payload(QueryRequest(question), context=context)
                            ),
                        )
                    else:
                        evidence_id = payload.get("evidence_id")
                        decision = payload.get("decision")
                        claims = payload.get("claims")
                        if (
                            not isinstance(evidence_id, str)
                            or not isinstance(decision, dict)
                            or not isinstance(claims, list)
                            or not all(isinstance(item, dict) for item in cast(list[object], claims))
                        ):
                            self._send(400, {"error": "invalid_input"})
                            return
                        proposal = HumanProposalRequest(
                            question=question,
                            evidence_id=evidence_id,
                            decision=Decision.model_validate(cast(dict[str, object], decision)),
                            claims=tuple(
                                DecisionClaim.model_validate(item)
                                for item in cast(list[dict[str, object]], claims)
                            ),
                        )
                        self._send(
                            201,
                            request_engine.submit_human_proposal_payload(proposal, context=context),
                        )
                except QueryAbstainedError:
                    self._send(422, {"error": "query_abstained"})
                except QueryInputError:
                    self._send(400, {"error": "invalid_input"})
                except ResourceLimitError:
                    self._send(429, {"error": "resource_limit_exceeded"})
                except ValueError:
                    self._send(422, {"error": "request_rejected_by_validation_or_policy"})
                except Exception as exc:
                    self._send_request_failure(exc)
            finally:
                query_slots.release()
                if (
                    principal_slot_acquired
                    and principal_id is not None
                    and principal_query_slots is not None
                ):
                    principal_query_slots.release(principal_id)

        def _method_not_allowed(self) -> None:
            self._begin_request()
            self.send_response(405)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(b'{"error":"method_not_allowed"}')))
            self.send_header("Allow", "GET, POST")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(b'{"error":"method_not_allowed"}')

        def do_PUT(self) -> None:
            self._method_not_allowed()

        def do_PATCH(self) -> None:
            self._method_not_allowed()

        def do_DELETE(self) -> None:
            self._method_not_allowed()

        def do_OPTIONS(self) -> None:
            self._method_not_allowed()

        def do_HEAD(self) -> None:
            self._method_not_allowed()

        def log_message(self, format: str, *args: object) -> None:
            return

    handler: type[BaseHTTPRequestHandler] = Handler

    server = _DrainableThreadingHTTPServer(
        (host, port), handler, socket_timeout=request_socket_timeout_seconds
    )
    if tls_certfile is not None and tls_keyfile is not None:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(certfile=tls_certfile, keyfile=tls_keyfile)
        server.socket = context.wrap_socket(server.socket, server_side=True)
    return server

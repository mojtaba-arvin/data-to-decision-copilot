from __future__ import annotations

import asyncio
import base64
import importlib
import json
import logging
import socket
import sqlite3
import time
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path
from threading import Thread
from typing import Any, cast

import pytest
import uvicorn
from starlette.requests import Request

from d2d.engine import AuthorizationError, Engine, ExecutionContext
from d2d.host.auth import LocalAuthStore
from d2d.host.http import create_reference_server
from d2d.host.mcp_auth import MCPAuthStore

httpx2 = pytest.importorskip("httpx2")
mcp = pytest.importorskip("mcp")
mcp_server = importlib.import_module("d2d.host.mcp_server")
_ClientAuthLimiter = mcp_server._ClientAuthLimiter
_reject_untrusted_custom_request = mcp_server._reject_untrusted_custom_request
_parse_public_url = mcp_server._parse_public_url
BrowserHostClient = mcp_server.BrowserHostClient
create_mcp_app = mcp_server.create_mcp_app
ClientSession = mcp.ClientSession
ClientCredentialsOAuthProvider = importlib.import_module(
    "mcp.client.auth.extensions.client_credentials"
).ClientCredentialsOAuthProvider
streamable_http_client = importlib.import_module(
    "mcp.client.streamable_http"
).streamable_http_client


def _run_async_test(coroutine: Any) -> None:
    asyncio.run(asyncio.wait_for(coroutine, timeout=60.0))


@dataclass
class FakeQueryResult:
    question: str
    rows: list[dict[str, object]]


@dataclass
class FakeIntegrityReport:
    valid: bool
    checked: int


@dataclass
class FakeModel:
    value: str

    def model_dump(self, *, mode: str = "python") -> dict[str, str]:
        return {"value": self.value}


class FakeEngine:
    tenant_id = "local"

    def __init__(self) -> None:
        self.query_contexts: list[ExecutionContext] = []
        self.decision_contexts: list[ExecutionContext] = []

    def schema(self, *, context: ExecutionContext) -> dict[str, object]:
        assert "schema:read" in context.capabilities
        return {"tables": ["orders"]}

    def history(self, *, context: ExecutionContext) -> list[dict[str, object]]:
        assert "history:read" in context.capabilities
        return []

    def list_traces(self, *, context: ExecutionContext) -> list[dict[str, object]]:
        assert "trace:read" in context.capabilities
        return []

    def readiness(self, *, context: ExecutionContext) -> dict[str, str]:
        assert "service:read" in context.capabilities
        return {"status": "ready"}

    def runtime_metrics(self) -> dict[str, int]:
        return {"active": 0}

    def get_trace(self, trace_id: str, *, context: ExecutionContext) -> FakeModel:
        assert "trace:read" in context.capabilities
        return FakeModel(trace_id)

    def get_evidence(self, evidence_id: str, *, context: ExecutionContext) -> FakeModel:
        assert "evidence:read" in context.capabilities
        return FakeModel(evidence_id)

    def query(self, request: Any, *, context: ExecutionContext) -> FakeQueryResult:
        if "query:execute" not in context.capabilities:
            raise AuthorizationError("query capability required")
        self.query_contexts.append(context)
        return FakeQueryResult(question=request.question, rows=[{"answer": 42}])

    def submit_human_proposal_payload(
        self, request: Any, *, context: ExecutionContext
    ) -> dict[str, bool]:
        if "decision:submit" not in context.capabilities:
            raise AuthorizationError("decision capability required")
        self.decision_contexts.append(context)
        return {"accepted": True}

    def verify_evidence(self, *, context: ExecutionContext) -> FakeIntegrityReport:
        if "evidence:verify" not in context.capabilities:
            raise AuthorizationError("evidence verification capability required")
        return FakeIntegrityReport(valid=True, checked=1)

    def verify_traces(self, *, context: ExecutionContext) -> FakeIntegrityReport:
        if "trace:verify" not in context.capabilities:
            raise AuthorizationError("trace verification capability required")
        return FakeIntegrityReport(valid=True, checked=1)


class InMemoryTokenStorage:
    def __init__(self) -> None:
        self.tokens: Any = None
        self.client_info: Any = None

    async def get_tokens(self) -> Any:
        return self.tokens

    async def set_tokens(self, tokens: Any) -> None:
        self.tokens = tokens

    async def get_client_info(self) -> Any:
        return self.client_info

    async def set_client_info(self, client_info: Any) -> None:
        self.client_info = client_info


@pytest.fixture
def mcp_host(tmp_path: Path) -> Iterator[dict[str, Any]]:
    auth_store = LocalAuthStore(tmp_path / "host-auth.sqlite", tenant_id="local")
    user = auth_store.create_first_admin("owner", "correct-horse-battery-42")
    mcp_auth_store = MCPAuthStore(tmp_path / "mcp-auth.sqlite", tenant_id="local")
    engine = FakeEngine()
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        browser_port = probe.getsockname()[1]
    browser_origin = f"http://127.0.0.1:{browser_port}"
    browser_public_origin = f"http://localhost:{browser_port}"
    browser_server = create_reference_server(
        cast(Engine, engine),
        auth_store,
        host="127.0.0.1",
        port=browser_port,
        public_origin=browser_public_origin,
    )
    thread = Thread(target=browser_server.serve_forever, daemon=True)
    thread.start()
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        mcp_port = probe.getsockname()[1]
    public_url = f"http://127.0.0.1:{mcp_port}"
    app = create_mcp_app(
        auth_store=auth_store,
        mcp_auth_store=mcp_auth_store,
        browser_origin=browser_origin,
        browser_public_origin=browser_public_origin,
        public_url=public_url,
        port=mcp_port,
    )
    try:
        yield {
            "auth_store": auth_store,
            "mcp_auth_store": mcp_auth_store,
            "user": user,
            "engine": engine,
            "browser_server": browser_server,
            "browser_thread": thread,
            "browser_origin": browser_origin,
            "browser_public_origin": browser_public_origin,
            "public_url": public_url,
            "resource_url": f"{public_url}/mcp",
            "mcp_port": mcp_port,
            "app": app,
        }
    finally:
        browser_server.shutdown()
        browser_server.server_close()
        thread.join(timeout=5)


@contextmanager
def _running_mcp_server(mcp_host: dict[str, Any]) -> Generator[str]:
    server = uvicorn.Server(
        uvicorn.Config(
            mcp_host["app"],
            host="127.0.0.1",
            port=mcp_host["mcp_port"],
            log_level="critical",
            access_log=False,
        )
    )
    thread = Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10.0
    while not server.started and thread.is_alive() and time.monotonic() < deadline:
        time.sleep(0.01)
    if not server.started:
        server.should_exit = True
        thread.join(timeout=5)
        raise RuntimeError("MCP HTTP test server did not start")
    try:
        yield mcp_host["public_url"]
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        if thread.is_alive():
            raise RuntimeError("MCP HTTP test server did not stop")


def test_oauth_custom_routes_reject_duplicate_host_and_origin_headers() -> None:
    def request_with_headers(headers: list[tuple[bytes, bytes]]) -> Request:
        return Request(
            {
                "type": "http",
                "asgi": {"version": "3.0"},
                "http_version": "1.1",
                "method": "GET",
                "scheme": "http",
                "path": "/",
                "raw_path": b"/",
                "query_string": b"",
                "headers": headers,
                "client": ("127.0.0.1", 12345),
                "server": ("127.0.0.1", 8766),
            }
        )

    duplicate_host = request_with_headers(
        [
            (b"host", b"127.0.0.1:8766"),
            (b"host", b"attacker.example"),
        ]
    )
    rejected_host = _reject_untrusted_custom_request(
        duplicate_host,
        allowed_hosts=["127.0.0.1:8766"],
        allowed_origins=["http://127.0.0.1:8766"],
    )
    assert rejected_host is not None
    assert rejected_host.status_code == 421

    duplicate_origin = request_with_headers(
        [
            (b"host", b"127.0.0.1:8766"),
            (b"origin", b"http://127.0.0.1:8766"),
            (b"origin", b"https://attacker.example"),
        ]
    )
    rejected_origin = _reject_untrusted_custom_request(
        duplicate_origin,
        allowed_hosts=["127.0.0.1:8766"],
        allowed_origins=["http://127.0.0.1:8766"],
    )
    assert rejected_origin is not None
    assert rejected_origin.status_code == HTTPStatus.FORBIDDEN


def test_public_mcp_url_requires_https_outside_loopback() -> None:
    with pytest.raises(ValueError, match="HTTPS"):
        _parse_public_url(
            "http://mcp.example.test:8766",
            bind_host="127.0.0.1",
            port=8766,
        )
    with pytest.raises(ValueError, match="loopback listener and port"):
        _parse_public_url(
            "http://127.0.0.1:9000",
            bind_host="127.0.0.1",
            port=8766,
        )

    issuer, resource, allowed_hosts, allowed_origins = _parse_public_url(
        "https://mcp.example.test",
        bind_host="127.0.0.1",
        port=8766,
    )
    assert issuer == "https://mcp.example.test"
    assert resource == "https://mcp.example.test/mcp"
    assert "mcp.example.test" in allowed_hosts
    assert "https://mcp.example.test" in allowed_origins


def test_browser_host_internal_origin_rejects_external_dns(mcp_host: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="single-label service name"):
        BrowserHostClient(
            auth_store=mcp_host["auth_store"],
            browser_origin="http://browser.example.test:8765",
            browser_public_origin="http://127.0.0.1:8765",
        )


def test_mcp_container_bind_requires_explicit_loopback_public_url() -> None:
    with pytest.raises(ValueError, match="allow-container-bind"):
        _parse_public_url(
            "http://127.0.0.1:8766",
            bind_host="0.0.0.0",
            port=8766,
        )

    issuer, resource, allowed_hosts, allowed_origins = _parse_public_url(
        "http://127.0.0.1:8766",
        bind_host="0.0.0.0",
        port=8766,
        allow_container_bind=True,
    )
    assert issuer == "http://127.0.0.1:8766"
    assert resource == "http://127.0.0.1:8766/mcp"
    assert "127.0.0.1:8766" in allowed_hosts
    assert "http://127.0.0.1:8766" in allowed_origins

    with pytest.raises(ValueError, match="loopback listener and port"):
        _parse_public_url(
            "http://0.0.0.0:8766",
            bind_host="0.0.0.0",
            port=8766,
            allow_container_bind=True,
        )

    proxy_issuer, proxy_resource, proxy_hosts, proxy_origins = _parse_public_url(
        "https://mcp.example.test",
        bind_host="0.0.0.0",
        port=8766,
        allow_container_bind=True,
    )
    assert proxy_issuer == "https://mcp.example.test"
    assert proxy_resource == "https://mcp.example.test/mcp"
    assert "mcp.example.test" in proxy_hosts
    assert "https://mcp.example.test" in proxy_origins


def test_protected_resource_metadata_advertises_tool_scopes(mcp_host: dict[str, Any]) -> None:
    async def run() -> None:
        with _running_mcp_server(mcp_host):
            async with httpx2.AsyncClient(trust_env=False) as client:
                response = await client.get(
                    f"{mcp_host['public_url']}/.well-known/oauth-protected-resource/mcp"
                )
        assert response.status_code == 200
        metadata = response.json()
        assert metadata["resource"] == mcp_host["resource_url"]
        assert "mcp:connect" in metadata["scopes_supported"]
        assert "query:execute" in metadata["scopes_supported"]
        assert "trace:read" in metadata["scopes_supported"]

    _run_async_test(run())


def test_oauth_rate_limiter_bounds_global_traffic_and_client_keys() -> None:
    limiter = _ClientAuthLimiter(
        max_attempts=1,
        global_max_attempts=2,
        max_keys=1,
    )
    assert limiter.allow("client-a")
    assert limiter.allow("client-b")
    assert not limiter.allow("client-c")
    assert len(limiter._attempts) <= 1

    per_client = _ClientAuthLimiter(max_attempts=1, global_max_attempts=2)
    assert per_client.allow("same-client")
    assert not per_client.allow("same-client")
    assert per_client.allow("other-client")
    assert not per_client.allow("third-client")


def test_authenticated_streamable_http_uses_server_derived_identity(
    mcp_host: dict[str, Any], caplog: Any
) -> None:
    caplog.set_level(logging.INFO, logger="d2d.host.mcp")

    async def run() -> None:
        credentials = mcp_host["mcp_auth_store"].create_client(
            mcp_host["auth_store"],
            owner_user_id=mcp_host["user"].user_id,
            scopes=("mcp:connect", "query:execute"),
        )
        with _running_mcp_server(mcp_host):
            storage = InMemoryTokenStorage()
            oauth = ClientCredentialsOAuthProvider(
                server_url=mcp_host["resource_url"],
                storage=storage,
                client_id=credentials.client_id,
                client_secret=credentials.client_secret,
                scope="mcp:connect query:execute",
                issuer=mcp_host["public_url"],
            )
            async with (
                httpx2.AsyncClient(
                    auth=oauth,
                    base_url=mcp_host["public_url"],
                    timeout=30.0,
                    trust_env=False,
                ) as http_client,
                streamable_http_client(
                    mcp_host["resource_url"],
                    http_client=http_client,
                ) as (read_stream, write_stream),
                ClientSession(read_stream, write_stream) as session,
            ):
                await session.initialize()
                tools = await session.list_tools()
                identity_fields = {
                    "tenant_id",
                    "user_id",
                    "role",
                    "capabilities",
                    "budget",
                }
                for tool in tools.tools:
                    properties = tool.input_schema.get("properties", {})
                    assert not identity_fields.intersection(properties)
                query_tool = next(tool for tool in tools.tools if tool.name == "d2d_query")
                assert set(query_tool.input_schema.get("properties", {})) == {"question"}

                result = await session.call_tool(
                    "d2d_query",
                    {"question": "How many orders were placed?"},
                )
                assert result.is_error is not True
                assert mcp_host["engine"].query_contexts
                context = mcp_host["engine"].query_contexts[-1]
                assert context.subject_id == mcp_host["user"].user_id
                assert context.tenant_id == "local"
                assert "query:execute" in context.capabilities

        with sqlite3.connect(mcp_host["auth_store"].path) as connection:
            active_sessions = int(
                connection.execute(
                    "SELECT COUNT(*) FROM sessions WHERE revoked_at IS NULL"
                ).fetchone()[0]
            )
            internal_sessions = connection.execute(
                "SELECT expires_at - created_at, revoked_at FROM sessions"
            ).fetchall()
        assert active_sessions == 0
        assert len(internal_sessions) == 1
        assert internal_sessions[0][0] == 120
        assert internal_sessions[0][1] is not None
        assert "mcp.tool.completed" in caplog.text
        assert "d2d_query" in caplog.text
        assert "How many orders were placed?" not in caplog.text
        assert credentials.client_secret not in caplog.text
        assert storage.tokens is not None
        assert storage.tokens.access_token not in caplog.text

    _run_async_test(run())


def test_mcp_2026_discovery_protocol_is_supported(mcp_host: dict[str, Any]) -> None:
    async def run() -> None:
        credentials = mcp_host["mcp_auth_store"].create_client(
            mcp_host["auth_store"],
            owner_user_id=mcp_host["user"].user_id,
            scopes=("mcp:connect",),
        )
        with _running_mcp_server(mcp_host):
            oauth = ClientCredentialsOAuthProvider(
                server_url=mcp_host["resource_url"],
                storage=InMemoryTokenStorage(),
                client_id=credentials.client_id,
                client_secret=credentials.client_secret,
                scope="mcp:connect",
                issuer=mcp_host["public_url"],
            )
            async with (
                httpx2.AsyncClient(
                    auth=oauth,
                    base_url=mcp_host["public_url"],
                    timeout=30.0,
                    trust_env=False,
                ) as http_client,
                streamable_http_client(
                    mcp_host["resource_url"],
                    http_client=http_client,
                ) as (read_stream, write_stream),
                ClientSession(read_stream, write_stream) as session,
            ):
                discovered = await session.discover()
                assert discovered is not None
                tools = await session.list_tools()
                assert any(tool.name == "d2d_query" for tool in tools.tools)

    _run_async_test(run())


def test_mcp_scope_is_checked_before_internal_host_forwarding(mcp_host: dict[str, Any]) -> None:
    async def run() -> None:
        credentials = mcp_host["mcp_auth_store"].create_client(
            mcp_host["auth_store"],
            owner_user_id=mcp_host["user"].user_id,
            scopes=("mcp:connect",),
        )
        with _running_mcp_server(mcp_host):
            oauth = ClientCredentialsOAuthProvider(
                server_url=mcp_host["resource_url"],
                storage=InMemoryTokenStorage(),
                client_id=credentials.client_id,
                client_secret=credentials.client_secret,
                scope="mcp:connect",
                issuer=mcp_host["public_url"],
            )
            async with (
                httpx2.AsyncClient(
                    auth=oauth,
                    base_url=mcp_host["public_url"],
                    timeout=30.0,
                    trust_env=False,
                ) as http_client,
                streamable_http_client(
                    mcp_host["resource_url"],
                    http_client=http_client,
                ) as (read_stream, write_stream),
                ClientSession(read_stream, write_stream) as session,
            ):
                await session.initialize()
                result = await session.call_tool(
                    "d2d_query",
                    {"question": "This request must not reach Engine."},
                )
                assert result.is_error is True
                decision_result = await session.call_tool(
                    "d2d_submit_decision",
                    {
                        "question": "This proposal must remain opt-in.",
                        "evidence_id": "evidence-1",
                        "decision": {"status": "proposed"},
                        "claims": [],
                    },
                )
                assert decision_result.is_error is True
        assert mcp_host["engine"].query_contexts == []
        assert mcp_host["engine"].decision_contexts == []

    _run_async_test(run())


def test_oauth_resource_binding_and_revocation_endpoints(mcp_host: dict[str, Any]) -> None:
    async def run() -> None:
        credentials = mcp_host["mcp_auth_store"].create_client(
            mcp_host["auth_store"],
            owner_user_id=mcp_host["user"].user_id,
            scopes=("mcp:connect",),
        )
        with _running_mcp_server(mcp_host):
            async with httpx2.AsyncClient(
                base_url=mcp_host["public_url"],
                timeout=10.0,
                trust_env=False,
                auth=(credentials.client_id, credentials.client_secret),
            ) as client:
                wrong_resource = await client.post(
                    "/token",
                    data={
                        "grant_type": "client_credentials",
                        "resource": "https://attacker.example/mcp",
                        "scope": "mcp:connect",
                    },
                )
                assert wrong_resource.status_code == HTTPStatus.BAD_REQUEST
                assert wrong_resource.json()["error"] == "invalid_target"

                issued = await client.post(
                    "/token",
                    data={
                        "grant_type": "client_credentials",
                        "resource": mcp_host["resource_url"],
                        "scope": "mcp:connect",
                    },
                )
                assert issued.status_code == HTTPStatus.OK
                access_token = issued.json()["access_token"]

                rejected_revoke_host = await client.post(
                    "/revoke",
                    headers={"Host": "attacker.example"},
                    data={"token": access_token},
                )
                assert rejected_revoke_host.status_code == HTTPStatus.MISDIRECTED_REQUEST
                rejected_revoke_origin = await client.post(
                    "/revoke",
                    headers={"Origin": "https://attacker.example"},
                    data={"token": access_token},
                )
                assert rejected_revoke_origin.status_code == HTTPStatus.FORBIDDEN
                assert mcp_host["mcp_auth_store"].verify_access_token(
                    mcp_host["auth_store"],
                    token=access_token,
                    resource=mcp_host["resource_url"],
                ) is not None

                revoked = await client.post(
                    "/revoke",
                    data={"token": access_token, "token_type_hint": "access_token"},
                )
                assert revoked.status_code == HTTPStatus.OK
                assert mcp_host["mcp_auth_store"].verify_access_token(
                    mcp_host["auth_store"],
                    token=access_token,
                    resource=mcp_host["resource_url"],
                ) is None
                with sqlite3.connect(mcp_host["mcp_auth_store"].path) as connection:
                    token_rows = int(
                        connection.execute(
                            "SELECT COUNT(*) FROM mcp_access_tokens"
                        ).fetchone()[0]
                    )
                assert token_rows == 0

                oversized = await client.post(
                    "/token",
                    headers={"Content-Type": "application/x-www-form-urlencoded"},
                    content="x" * (16 * 1024 + 1),
                )
                assert oversized.status_code == HTTPStatus.BAD_REQUEST

    _run_async_test(run())


def test_oauth_revocation_authentication_is_rate_limited(
    mcp_host: dict[str, Any],
) -> None:
    async def run() -> None:
        credentials = mcp_host["mcp_auth_store"].create_client(
            mcp_host["auth_store"],
            owner_user_id=mcp_host["user"].user_id,
            scopes=("mcp:connect",),
        )
        encoded = base64.b64encode(
            f"{credentials.client_id}:incorrect-secret".encode()
        ).decode("ascii")
        valid_encoded = base64.b64encode(
            f"{credentials.client_id}:{credentials.client_secret}".encode()
        ).decode("ascii")
        with _running_mcp_server(mcp_host):
            async with httpx2.AsyncClient(
                base_url=mcp_host["public_url"],
                timeout=10.0,
                trust_env=False,
            ) as client:
                duplicate_authorization = await client.post(
                    "/revoke",
                    headers=[
                        ("Authorization", f"Basic {valid_encoded}"),
                        ("Authorization", f"Basic {valid_encoded}"),
                    ],
                    data={"token": "unknown-token"},
                )
                assert duplicate_authorization.status_code == HTTPStatus.UNAUTHORIZED

                for attempt in range(10):
                    malformed_token_auth = await client.post(
                        "/token",
                        headers={"Authorization": "Bearer not-basic"},
                        data={"grant_type": "client_credentials"},
                    )
                    if attempt < 9:
                        assert malformed_token_auth.status_code == HTTPStatus.UNAUTHORIZED
                    else:
                        assert malformed_token_auth.status_code == HTTPStatus.TOO_MANY_REQUESTS

                for attempt in range(11):
                    response = await client.post(
                        "/revoke",
                        headers={"Authorization": f"Basic {encoded}"},
                        data={"token": "unknown-token"},
                    )
                    if attempt < 10:
                        assert response.status_code == HTTPStatus.UNAUTHORIZED
                    else:
                        assert response.status_code == HTTPStatus.TOO_MANY_REQUESTS

    _run_async_test(run())


def test_mcp_oauth_metadata_and_transport_host_origin_guards(mcp_host: dict[str, Any]) -> None:
    async def run() -> None:
        with _running_mcp_server(mcp_host):
            async with httpx2.AsyncClient(
                base_url=mcp_host["public_url"],
                timeout=10.0,
                trust_env=False,
            ) as client:
                metadata = await client.get("/.well-known/oauth-authorization-server")
                assert metadata.status_code == HTTPStatus.OK
                assert metadata.json()["issuer"] == mcp_host["public_url"]
                assert metadata.json()["authorization_endpoint"] == f'{mcp_host["public_url"]}/authorize'
                assert metadata.json()["grant_types_supported"] == ["client_credentials"]

                unsupported_authorization = await client.get("/authorize")
                assert unsupported_authorization.status_code == HTTPStatus.BAD_REQUEST
                assert unsupported_authorization.json()["error"] == "unsupported_response_type"

                protected = await client.get("/.well-known/oauth-protected-resource/mcp")
                assert protected.status_code == HTTPStatus.OK
                assert mcp_host["public_url"] in protected.json()["authorization_servers"]

                bad_custom_host = await client.get(
                    "/.well-known/oauth-authorization-server",
                    headers={"Host": "attacker.example"},
                )
                assert bad_custom_host.status_code == 421
                duplicate_host = await client.get(
                    "/.well-known/oauth-authorization-server",
                    headers={
                        "Host": (
                            f'{mcp_host["public_url"].removeprefix("http://")},'
                            "attacker.example"
                        )
                    },
                )
                assert duplicate_host.status_code == 421
                duplicate_origin = await client.post(
                    "/token",
                    headers={
                        "Origin": f'{mcp_host["public_url"]}, https://attacker.example',
                        "Content-Type": "application/x-www-form-urlencoded",
                    },
                    content="grant_type=client_credentials",
                )
                assert duplicate_origin.status_code == HTTPStatus.FORBIDDEN
                bad_custom_origin = await client.post(
                    "/token",
                    headers={"Origin": "https://attacker.example"},
                    data={"grant_type": "client_credentials"},
                )
                assert bad_custom_origin.status_code == HTTPStatus.FORBIDDEN

                credentials = mcp_host["mcp_auth_store"].create_client(
                    mcp_host["auth_store"],
                    owner_user_id=mcp_host["user"].user_id,
                    scopes=("mcp:connect",),
                )
                issued = mcp_host["mcp_auth_store"].issue_access_token(
                    mcp_host["auth_store"],
                    client_id=credentials.client_id,
                    client_secret=credentials.client_secret,
                    resource=mcp_host["resource_url"],
                    scopes=("mcp:connect",),
                )

                unauthenticated = await client.post(
                    "/mcp",
                    headers={"Content-Type": "application/json"},
                    content=json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "id": 1,
                            "method": "initialize",
                            "params": {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}},
                        }
                    ),
                )
                assert unauthenticated.status_code == HTTPStatus.UNAUTHORIZED

                bad_host = await client.post(
                    "/mcp",
                    headers={
                        "Host": "attacker.example",
                        "Origin": "https://attacker.example",
                        "Authorization": f"Bearer {issued.access_token}",
                        "Content-Type": "application/json",
                    },
                    content="{}",
                )
                assert bad_host.status_code in {400, 403, 421}

    _run_async_test(run())

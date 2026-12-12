from __future__ import annotations

import http.client
import io
import json
import socket
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path
from threading import Thread
from types import SimpleNamespace
from typing import Any, cast

import pytest

from d2d.cli import build_parser
from d2d.engine import AuthorizationError, Engine, ExecutionContext
from d2d.host import LocalAuthStore
from d2d.host import cli as host_cli
from d2d.host.http import create_reference_server


@dataclass
class FakeQueryResult:
    question: str
    rows: list[dict[str, object]]


@dataclass
class FakeIntegrityReport:
    valid: bool
    checked: int


class FakeModel:
    def __init__(self, value: str) -> None:
        self.value = value

    def model_dump(self, *, mode: str = "python") -> dict[str, str]:
        return {"value": self.value}


class FakeEngine:
    tenant_id = "local"

    def __init__(self) -> None:
        self.query_contexts: list[ExecutionContext] = []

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
        return {"accepted": True}

    def verify_evidence(self, *, context: ExecutionContext) -> FakeIntegrityReport:
        if "evidence:verify" not in context.capabilities:
            raise AuthorizationError("evidence verification capability required")
        return FakeIntegrityReport(valid=True, checked=1)

    def verify_traces(self, *, context: ExecutionContext) -> FakeIntegrityReport:
        if "trace:verify" not in context.capabilities:
            raise AuthorizationError("trace verification capability required")
        return FakeIntegrityReport(valid=True, checked=1)


class HostClient:
    def __init__(self, server: Any) -> None:
        self.server = server
        self.host = server.allowed_host
        self.origin = server.allowed_origin
        self.last_set_cookie: str | None = None

    def request(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, object] | None = None,
        headers: dict[str, str] | None = None,
        cookie: str | None = None,
    ) -> tuple[int, http.client.HTTPMessage, Any]:
        request_headers = {"Host": self.host}
        if method.upper() in {"POST", "PUT", "PATCH", "DELETE"}:
            request_headers["Origin"] = self.origin
        if cookie is not None:
            request_headers["Cookie"] = cookie
        if body is not None:
            request_headers["Content-Type"] = "application/json"
        request_headers.update(headers or {})
        raw_body = json.dumps(body).encode("utf-8") if body is not None else None
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            connection.request(method, path, body=raw_body, headers=request_headers)
            response = connection.getresponse()
            raw_response = response.read()
            if not raw_response:
                payload = None
            elif response.headers.get_content_type() == "application/json":
                payload = json.loads(raw_response)
            else:
                payload = raw_response.decode("utf-8")
            return response.status, response.headers, payload
        finally:
            connection.close()

    def login(self, username: str, password: str) -> tuple[str, str]:
        status, _, nonce_payload = self.request("POST", "/api/login-nonce", body={})
        assert status == HTTPStatus.OK
        nonce = nonce_payload["nonce"]
        status, headers, payload = self.request(
            "POST",
            "/api/login",
            body={"username": username, "password": password},
            headers={"X-Login-CSRF": nonce},
        )
        assert status == HTTPStatus.OK
        cookie_header = headers.get("Set-Cookie")
        assert cookie_header is not None
        self.last_set_cookie = cookie_header
        cookie = cookie_header.split(";", 1)[0]
        return cookie, payload["csrf_token"]


@pytest.fixture
def host(tmp_path: Path) -> Any:
    auth_store = LocalAuthStore(tmp_path / "host-auth.sqlite", tenant_id="local")
    auth_store.create_first_admin("owner", "correct-horse-battery-42")
    engine = FakeEngine()
    server = create_reference_server(
        cast(Engine, engine),
        auth_store,
        port=0,
    )
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    client = HostClient(server)
    try:
        yield SimpleNamespace(
            auth_store=auth_store,
            engine=engine,
            server=server,
            thread=thread,
            client=client,
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_reference_host_login_cookie_csrf_and_logout(host: Any) -> None:
    status, headers, html = host.client.request("GET", "/")
    assert status == HTTPStatus.OK
    assert "nonce-" in headers.get("Content-Security-Policy", "")
    assert "__D2D_NONCE__" not in html
    assert "localStorage" not in html
    assert "sessionStorage" not in html

    cookie, csrf = host.client.login("owner", "correct-horse-battery-42")
    assert host.client.last_set_cookie is not None
    assert "HttpOnly" in host.client.last_set_cookie
    assert "SameSite=Lax" in host.client.last_set_cookie
    assert "Path=/" in host.client.last_set_cookie
    assert "Secure" not in host.client.last_set_cookie
    status, headers, _ = host.client.request(
        "POST",
        "/api/logout",
        body={},
        cookie=cookie,
    )
    assert status == HTTPStatus.FORBIDDEN

    status, headers, _ = host.client.request(
        "POST",
        "/api/logout",
        body={},
        headers={"X-CSRF-Token": csrf},
        cookie=cookie,
    )
    assert status == HTTPStatus.NO_CONTENT
    assert "Max-Age=0" in headers.get("Set-Cookie", "")
    status, _, _ = host.client.request(
        "POST",
        "/api/session/refresh",
        body={},
        cookie=cookie,
    )
    assert status == HTTPStatus.UNAUTHORIZED


def test_reference_host_requires_exact_host_and_origin(host: Any) -> None:
    status, _, _ = host.client.request(
        "GET",
        "/",
        headers={"Host": "attacker.example"},
    )
    assert status == HTTPStatus.BAD_REQUEST

    status, _, _ = host.client.request(
        "POST",
        "/api/login-nonce",
        body={},
        headers={"Origin": "https://attacker.example"},
    )
    assert status == HTTPStatus.FORBIDDEN

    status, _, _ = host.client.request(
        "POST",
        "/api/login-nonce",
        body={"unexpected": True},
    )
    assert status == HTTPStatus.BAD_REQUEST


def test_reference_host_builds_trusted_context_and_rejects_identity_injection(
    host: Any,
) -> None:
    cookie, csrf = host.client.login("owner", "correct-horse-battery-42")

    status, _, _ = host.client.request(
        "POST",
        "/api/query",
        body={"question": "How many orders?"},
        cookie=cookie,
    )
    assert status == HTTPStatus.FORBIDDEN

    status, _, _ = host.client.request(
        "POST",
        "/api/query",
        body={"question": "How many orders?", "tenant_id": "other"},
        headers={"X-CSRF-Token": csrf},
        cookie=cookie,
    )
    assert status == HTTPStatus.BAD_REQUEST
    assert host.engine.query_contexts == []

    status, _, payload = host.client.request(
        "POST",
        "/api/query",
        body={"question": "How many orders?"},
        headers={"X-CSRF-Token": csrf},
        cookie=cookie,
    )
    assert status == HTTPStatus.OK
    assert payload["question"] == "How many orders?"
    context = host.engine.query_contexts[-1]
    assert context.tenant_id == "local"
    subject = host.auth_store.get_user(context.subject_id)
    assert subject is not None
    assert context.subject_id == subject.user_id
    assert "query:execute" in context.capabilities


def test_viewer_cannot_query_or_verify_but_can_read_schema(host: Any) -> None:
    viewer = host.auth_store.create_user(
        "viewer",
        "viewer-password-123",
        roles=("viewer",),
    )
    cookie, csrf = host.client.login("viewer", "viewer-password-123")

    status, _, payload = host.client.request("GET", "/api/schema", cookie=cookie)
    assert status == HTTPStatus.OK
    assert payload == {"tables": ["orders"]}

    status, _, _ = host.client.request(
        "POST",
        "/api/query",
        body={"question": "How many orders?"},
        headers={"X-CSRF-Token": csrf},
        cookie=cookie,
    )
    assert status == HTTPStatus.FORBIDDEN

    status, _, _ = host.client.request(
        "POST",
        "/api/evidence/verify",
        body={},
        headers={"X-CSRF-Token": csrf},
        cookie=cookie,
    )
    assert status == HTTPStatus.FORBIDDEN
    assert viewer.user_id == host.auth_store.get_user(viewer.user_id).user_id


def test_admin_user_lifecycle_routes_revoke_sessions(host: Any) -> None:
    admin_cookie, admin_csrf = host.client.login("owner", "correct-horse-battery-42")
    status, _, created = host.client.request(
        "POST",
        "/api/admin/users",
        body={
            "username": "analyst",
            "password": "analyst-password-123",
            "roles": ["analyst"],
        },
        headers={"X-CSRF-Token": admin_csrf},
        cookie=admin_cookie,
    )
    assert status == HTTPStatus.CREATED
    user_id = created["user_id"]

    analyst_session = host.auth_store.create_session(user_id)
    analyst_cookie = f"d2d_session={analyst_session.session_token}"
    status, _, _ = host.client.request(
        "POST",
        "/api/session/refresh",
        body={},
        cookie=analyst_cookie,
    )
    assert status == HTTPStatus.OK

    status, _, disabled = host.client.request(
        "POST",
        f"/api/admin/users/{user_id}/disable",
        body={},
        headers={"X-CSRF-Token": admin_csrf},
        cookie=admin_cookie,
    )
    assert status == HTTPStatus.OK
    assert disabled["active"] is False
    status, _, _ = host.client.request(
        "POST",
        "/api/session/refresh",
        body={},
        cookie=analyst_cookie,
    )
    assert status == HTTPStatus.UNAUTHORIZED

    status, _, enabled = host.client.request(
        "POST",
        f"/api/admin/users/{user_id}/enable",
        body={},
        headers={"X-CSRF-Token": admin_csrf},
        cookie=admin_cookie,
    )
    assert status == HTTPStatus.OK
    assert enabled["active"] is True

    status, _, roles = host.client.request(
        "POST",
        f"/api/admin/users/{user_id}/roles",
        body={"roles": ["viewer"]},
        headers={"X-CSRF-Token": admin_csrf},
        cookie=admin_cookie,
    )
    assert status == HTTPStatus.OK
    assert roles["roles"] == ["viewer"]

    status, _, reset = host.client.request(
        "POST",
        f"/api/admin/users/{user_id}/password-reset",
        body={"password": "new-analyst-password-456"},
        headers={"X-CSRF-Token": admin_csrf},
        cookie=admin_cookie,
    )
    assert status == HTTPStatus.OK
    assert reset["password_reset"] is True

    status, _, revoked = host.client.request(
        "POST",
        f"/api/admin/users/{user_id}/sessions/revoke",
        body={},
        headers={"X-CSRF-Token": admin_csrf},
        cookie=admin_cookie,
    )
    assert status == HTTPStatus.OK
    assert revoked["user_id"] == user_id

    status, _, _ = host.client.request(
        "POST",
        "/api/admin/users/owner/disable",
        body={},
        headers={"X-CSRF-Token": admin_csrf},
        cookie=admin_cookie,
    )
    assert status == HTTPStatus.NOT_FOUND


def test_admin_cannot_disable_last_active_admin(host: Any) -> None:
    cookie, csrf = host.client.login("owner", "correct-horse-battery-42")
    owner = next(
        user for user in host.auth_store.list_users() if user.username == "owner"
    )
    status, _, payload = host.client.request(
        "POST",
        f"/api/admin/users/{owner.user_id}/disable",
        body={},
        headers={"X-CSRF-Token": csrf},
        cookie=cookie,
    )
    assert status == HTTPStatus.CONFLICT
    assert payload["error"] == "last_active_admin"


def test_reference_host_requires_explicit_loopback_origin_for_container_bind(
    tmp_path: Path,
) -> None:
    auth_store = LocalAuthStore(tmp_path / "container-auth.sqlite", tenant_id="local")
    auth_store.create_first_admin("owner", "correct-horse-battery-42")
    engine = cast(Engine, FakeEngine())
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]

    with pytest.raises(ValueError, match="allow-container-bind"):
        create_reference_server(engine, auth_store, host="0.0.0.0", port=port)

    with pytest.raises(ValueError, match="loopback HTTP public origin"):
        create_reference_server(
            engine,
            auth_store,
            host="0.0.0.0",
            port=port,
            public_origin=f"http://example.test:{port}",
            allow_container_bind=True,
        )

    server = create_reference_server(
        engine,
        auth_store,
        host="0.0.0.0",
        port=port,
        public_origin=f"http://127.0.0.1:{port}",
        allow_container_bind=True,
    )
    try:
        assert server.allowed_host == f"127.0.0.1:{port}"
        assert server.allowed_origin == f"http://127.0.0.1:{port}"
        assert server.secure_cookie is False
    finally:
        server.server_close()

    proxy_server = create_reference_server(
        engine,
        auth_store,
        host="127.0.0.1",
        port=port,
        public_origin="https://copilot.example.test",
    )
    try:
        assert proxy_server.allowed_host == "copilot.example.test"
        assert proxy_server.allowed_origin == "https://copilot.example.test"
        assert proxy_server.secure_cookie is True
    finally:
        proxy_server.server_close()


def test_reference_host_rejects_cross_tenant_engine_binding(tmp_path: Path) -> None:
    auth_store = LocalAuthStore(tmp_path / "other.sqlite", tenant_id="other")
    auth_store.create_first_admin("other-owner", "other-password-123")
    with pytest.raises(ValueError, match="same tenant"):
        create_reference_server(
            cast(Engine, FakeEngine()),
            auth_store,
            port=0,
        )


def test_host_cli_parser_and_interactive_bootstrap(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    args = build_parser().parse_args(
        [
            "host",
            "serve",
            "--tenant-root",
            str(tmp_path),
            "--auth-db",
            str(tmp_path / "auth.sqlite"),
            "--tenant-id",
            "local",
            "--catalog",
            str(tmp_path / "catalog.duckdb"),
        ]
    )
    assert args.command == "host"
    assert args.host_action == "serve"
    assert args.host == "127.0.0.1"
    assert args.port == 8765
    assert args.public_origin is None
    assert args.allow_container_bind is False

    container_args = build_parser().parse_args(
        [
            "host",
            "serve",
            "--tenant-root",
            str(tmp_path),
            "--auth-db",
            str(tmp_path / "auth.sqlite"),
            "--tenant-id",
            "local",
            "--catalog",
            str(tmp_path / "catalog.duckdb"),
            "--host",
            "0.0.0.0",
            "--public-origin",
            "http://127.0.0.1:8765",
            "--allow-container-bind",
        ]
    )
    assert container_args.host == "0.0.0.0"
    assert container_args.public_origin == "http://127.0.0.1:8765"
    assert container_args.allow_container_bind is True

    values = iter(("bootstrap-password-123", "bootstrap-password-123"))

    def fake_getpass(_prompt: str) -> str:
        return next(values)

    monkeypatch.setattr(host_cli.getpass, "getpass", fake_getpass)
    bootstrap_args = SimpleNamespace(
        host_action="bootstrap",
        tenant_root=tmp_path,
        auth_db=Path("bootstrap.sqlite"),
        tenant_id="local",
        username="first-admin",
    )
    assert host_cli.run_host_command(bootstrap_args) == 0
    assert (tmp_path / "bootstrap.sqlite").is_file()
    store = LocalAuthStore(tmp_path / "bootstrap.sqlite", tenant_id="local")
    assert store.is_bootstrapped()
    assert any(user.username == "first-admin" for user in store.list_users())

    monkeypatch.setattr(
        host_cli.sys,
        "stdin",
        io.StringIO("stdin-bootstrap-password-42\nstdin-bootstrap-password-42\n"),
    )
    stdin_args = SimpleNamespace(
        host_action="bootstrap",
        tenant_root=tmp_path,
        auth_db=Path("stdin-bootstrap.sqlite"),
        tenant_id="local",
        username="stdin-admin",
        password_stdin=True,
    )
    assert host_cli.run_host_command(stdin_args) == 0
    stdin_store = LocalAuthStore(tmp_path / "stdin-bootstrap.sqlite", tenant_id="local")
    assert stdin_store.authenticate_password(
        "stdin-admin",
        "stdin-bootstrap-password-42",
        client_key="127.0.0.1",
    ) is not None

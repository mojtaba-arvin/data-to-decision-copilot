from __future__ import annotations

import json
import ssl
from http.client import HTTPConnection
from threading import Thread
from typing import Any, cast

import pytest

from d2d.api import create_server, validate_server_config
from d2d.application import CopilotService
from d2d.identity import IdentityRegistry, token_sha256


class _Service:
    def __init__(self) -> None:
        self.query_calls = 0

    async def query(
        self,
        question: str,
        *,
        max_rows: int = 1_000,
        max_output_bytes: int = 1_000_000,
        max_execution_seconds: float = 30.0,
    ) -> dict[str, object]:
        self.query_calls += 1
        return {"question": question, "status": "ok"}

    def schema(self) -> dict[str, object]:
        return {"tables": []}

    def history(self) -> list[dict[str, object]]:
        return []

    def traces(self) -> list[dict[str, object]]:
        return []

    def get_trace(self, trace_id: str):
        return None

    def readiness(self) -> dict[str, object]:
        return {"status": "ready"}

    def decide(self, **kwargs: Any) -> dict[str, object]:
        return {}


def _registry(roles: list[str]) -> IdentityRegistry:
    return IdentityRegistry.from_json(json.dumps({
        "version": 1,
        "principals": [{
            "principal_id": "analyst-1",
            "tenant_id": "single-tenant",
            "token_sha256": token_sha256("x" * 40),
            "roles": roles,
            "active": True,
        }],
    }))


def test_rest_registry_enforces_authentication_and_route_roles() -> None:
    service = _Service()
    registry = _registry(["query:execute"])
    assert registry.tenant_id == "single-tenant"
    server = create_server(
        cast(CopilotService, service), host="127.0.0.1", port=0,
        identity_registry=_registry(["query:execute"]),
    )
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    connection = HTTPConnection("127.0.0.1", server.server_address[1], timeout=3)
    try:
        connection.request("GET", "/v1/schema")
        response = connection.getresponse()
        assert response.status == 401
        response.read()

        connection.request("GET", "/", headers={"Authorization": "Bearer " + "x" * 40})
        response = connection.getresponse()
        assert response.status == 403
        assert json.loads(response.read())["error"] == "browser_ui_not_supported_with_identity_registry"

        connection.request(
            "GET", "/v1/schema",
            headers={"Authorization": "Bearer " + "x" * 40},
        )
        response = connection.getresponse()
        assert response.status == 403
        response.read()

        body = json.dumps({"question": "count rows"})
        connection.request(
            "POST", "/v1/query", body=body,
            headers={
                "Authorization": "Bearer " + "x" * 40,
                "Content-Type": "application/json",
            },
        )
        response = connection.getresponse()
        assert response.status == 200
        assert json.loads(response.read())["status"] == "ok"
        assert service.query_calls == 1

        forged_body = json.dumps({
            "question": "count rows",
            "subject_id": "victim",
            "tenant_id": "another-tenant",
            "capabilities": ["decision:submit"],
            "budget": {"max_rows": 999_999},
        })
        connection.request(
            "POST", "/v1/query", body=forged_body,
            headers={
                "Authorization": "Bearer " + "x" * 40,
                "Content-Type": "application/json",
            },
        )
        response = connection.getresponse()
        assert response.status == 400
        assert json.loads(response.read())["error"] == "invalid_input"
        assert service.query_calls == 1
    finally:
        connection.close()
        server.shutdown()
        thread.join(timeout=3)
        server.server_close()
        assert not thread.is_alive()


def test_remote_bind_accepts_identity_registry_only_with_tls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def accept_test_certificate(
        context: ssl.SSLContext,
        certfile: str | bytes,
        keyfile: str | bytes | None = None,
    ) -> None:
        del context, certfile, keyfile

    monkeypatch.setattr(ssl.SSLContext, "load_cert_chain", accept_test_certificate)
    validate_server_config(
        host="0.0.0.0",
        port=8443,
        tls_certfile="/tmp/server.crt",
        tls_keyfile="/tmp/server.key",
        identity_registry_configured=True,
    )


def test_remote_bind_rejects_missing_identity_or_shared_token() -> None:
    with pytest.raises(ValueError, match="principal registry"):
        validate_server_config(
            host="0.0.0.0",
            port=8443,
            tls_certfile="/tmp/server.crt",
            tls_keyfile="/tmp/server.key",
        )


def test_insecure_container_bind_requires_explicit_opt_in() -> None:
    with pytest.raises(ValueError, match="principal registry"):
        validate_server_config(host="0.0.0.0", port=8765)

    validate_server_config(
        host="0.0.0.0",
        port=8765,
        allow_insecure_container_bind=True,
    )


def test_insecure_container_bind_cannot_be_used_for_other_hosts() -> None:
    with pytest.raises(ValueError, match="only for an unauthenticated 0.0.0.0 listener"):
        validate_server_config(
            host="192.0.2.10",
            port=8765,
            allow_insecure_container_bind=True,
        )

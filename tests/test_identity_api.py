from __future__ import annotations

import json
import os
import ssl
import sys
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from pathlib import Path
from threading import Barrier, Thread
from typing import Any, cast

import pytest

from d2d.api import create_server, validate_server_config
from d2d.application import CopilotService
from d2d.identity import IdentityRegistry, token_sha256
from d2d.protocols import AdapterCapabilities
from d2d.tenant_runtime import TenantResourceRegistry, TenantServicePool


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

    def get_trace(self, trace_id: str) -> Any:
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

        connection.request("GET", "/v1/metrics")
        response = connection.getresponse()
        assert response.status == 401
        response.read()

        connection.request(
            "GET", "/v1/metrics",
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
        trusted_client_cidrs=("10.20.0.0/16",),
    )


def test_remote_bind_rejects_missing_identity_or_shared_token() -> None:
    with pytest.raises(ValueError, match="principal registry"):
        validate_server_config(
            host="0.0.0.0",
            port=8443,
            tls_certfile="/tmp/server.crt",
            tls_keyfile="/tmp/server.key",
            trusted_client_cidrs=("10.20.0.0/16",),
        )


def test_insecure_container_bind_requires_explicit_opt_in() -> None:
    with pytest.raises(ValueError, match="principal registry"):
        validate_server_config(
            host="0.0.0.0", port=8765,
            trusted_client_cidrs=("10.20.0.0/16",),
        )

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


@pytest.mark.skipif(sys.platform != "linux", reason="tenant resource mode currently supports Linux only")
def test_rest_routes_each_authenticated_tenant_to_its_own_service(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from d2d import application

    root = tmp_path / "tenant-data"
    root.mkdir(mode=0o700)
    if os.name == "posix":
        root.chmod(0o700)
    tenant_rows: list[dict[str, str]] = []
    for tenant_id in ("tenant-a", "tenant-b"):
        tenant_dir = root / tenant_id
        tenant_dir.mkdir(mode=0o700)
        (tenant_dir / "recovery").mkdir()
        (tenant_dir / "journal-archives").mkdir()
        catalog_fixture = (
            b"catalog-fixture" if tenant_id == "tenant-a" else b"other-tenant-fixture"
        )
        (tenant_dir / "catalog.duckdb").write_bytes(catalog_fixture)
        tenant_rows.append({
            "tenant_id": tenant_id,
            "catalog": f"{tenant_id}/catalog.duckdb",
            "evidence": f"{tenant_id}/evidence.sqlite",
            "decision_trace": f"{tenant_id}/decision-trace.sqlite",
            "query_history": f"{tenant_id}/query-history.sqlite",
            "recovery_root": f"{tenant_id}/recovery",
            "journal_archive_root": f"{tenant_id}/journal-archives",
        })
    document: dict[str, object] = {
        "schema_version": 1, "storage_root": str(root), "tenants": tenant_rows,
    }
    resources = TenantResourceRegistry.from_document(document)

    class TenantFakeService(_Service):
        def __init__(self, tenant_id: str) -> None:
            self.tenant_id = tenant_id

        def close(self) -> None:
            return None

        def schema(self) -> dict[str, object]:
            return {"tenant_id": self.tenant_id}

        def history(self) -> list[dict[str, object]]:
            return [{"tenant_id": self.tenant_id, "history_id": f"history-{self.tenant_id}"}]

        def traces(self) -> list[dict[str, object]]:
            return [{"tenant_id": self.tenant_id, "trace_id": f"trace-{self.tenant_id}"}]

        def get_trace(self, trace_id: str):
            if trace_id != f"trace-{self.tenant_id}":
                return None
            tenant_id = self.tenant_id

            class TenantTrace:
                def model_dump(self, *, mode: str) -> dict[str, object]:
                    assert mode == "json"
                    return {"tenant_id": tenant_id, "trace_id": trace_id}

            return TenantTrace()

        def decide(self, **kwargs: Any) -> dict[str, object]:
            question = cast(str, kwargs["question"])
            evidence_id = cast(str, kwargs["evidence_id"])
            decision = cast(dict[str, object], kwargs["decision"])
            claims = cast(list[dict[str, object]], kwargs["claims"])
            _ = question, decision, claims
            if evidence_id != f"evidence-{self.tenant_id}":
                raise ValueError("evidence is not owned by the authenticated tenant")
            return {
                "proposal_origin": "caller_supplied",
                "tenant_id": self.tenant_id,
                "evidence_id": evidence_id,
            }

        async def query(self, question: str, *, max_rows: int = 1000, max_output_bytes: int = 1000000, max_execution_seconds: float = 30.0) -> dict[str, object]:
            return {
                "question": question,
                "tenant_id": self.tenant_id,
                "evidence_id": f"evidence-{self.tenant_id}",
            }

    def fake_build_service(**kwargs: object) -> TenantFakeService:
        catalog = str(kwargs["catalog_path"])
        tenant_id = Path(catalog).parent.name
        return TenantFakeService(tenant_id)

    monkeypatch.setattr(application, "build_service", fake_build_service)
    pool = TenantServicePool(resources)
    pool.validate_all()
    tokens = {"tenant-a": "a" * 40, "tenant-b": "b" * 40}
    registry = IdentityRegistry.from_json(json.dumps({
        "version": 1,
        "principals": [
            {
                "principal_id": f"analyst-{tenant_id[-1]}",
                "tenant_id": tenant_id,
                "token_sha256": token_sha256(token),
                "roles": [
                    "service:read", "query:execute", "schema:read", "history:read",
                    "trace:read", "decision:submit",
                ],
                "active": True,
            }
            for tenant_id, token in tokens.items()
        ],
    }))
    server = create_server(
        cast(CopilotService, pool), host="127.0.0.1", port=0,
        identity_registry=registry,
    )
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        for tenant_id, token in tokens.items():
            connection = HTTPConnection("127.0.0.1", server.server_address[1], timeout=3)
            try:
                connection.request(
                    "POST", "/v1/query", body=json.dumps({"question": "count rows"}),
                    headers={
                        "Authorization": "Bearer " + token,
                        "Content-Type": "application/json",
                    },
                )
                response = connection.getresponse()
                assert response.status == 200
                assert json.loads(response.read())["tenant_id"] == tenant_id
                connection.request(
                    "GET", "/v1/schema",
                    headers={"Authorization": "Bearer " + token},
                )
                schema_response = connection.getresponse()
                assert schema_response.status == 200
                assert json.loads(schema_response.read())["tenant_id"] == tenant_id

                connection.request(
                    "GET", "/v1/metrics",
                    headers={"Authorization": "Bearer " + token},
                )
                metrics_response = connection.getresponse()
                assert metrics_response.status == 200
                metrics_payload = json.loads(metrics_response.read())
                assert metrics_payload["tenant_id"] == tenant_id
                assert metrics_payload["requests"]["tenant_id"] == tenant_id
                assert metrics_payload["storage"]["status"] == "measured"
                expected_storage_bytes = (
                    len(b"catalog-fixture")
                    if tenant_id == "tenant-a"
                    else len(b"other-tenant-fixture")
                )
                assert metrics_payload["storage"]["total_logical_bytes"] == expected_storage_bytes
                serialized_metrics = json.dumps(metrics_payload)
                assert str(root) not in serialized_metrics
                assert str(root / ("tenant-b" if tenant_id == "tenant-a" else "tenant-a")) not in serialized_metrics

                query_body = json.dumps({"question": "show tenant-scoped source data"})
                connection.request(
                    "POST", "/v1/query", body=query_body,
                    headers={
                        "Authorization": "Bearer " + token,
                        "Content-Type": "application/json",
                    },
                )
                query_response = connection.getresponse()
                assert query_response.status == 200
                query_payload = json.loads(query_response.read())
                assert query_payload["tenant_id"] == tenant_id
                assert query_payload["evidence_id"] == f"evidence-{tenant_id}"

                for route, collection in (("/v1/history", "items"), ("/v1/traces", "items")):
                    connection.request(
                        "GET", route,
                        headers={"Authorization": "Bearer " + token},
                    )
                    scoped_response = connection.getresponse()
                    assert scoped_response.status == 200
                    scoped_items = json.loads(scoped_response.read())[collection]
                    assert scoped_items == [{
                        "tenant_id": tenant_id,
                        "history_id" if route == "/v1/history" else "trace_id":
                            f"{'history' if route == '/v1/history' else 'trace'}-{tenant_id}",
                    }]

                other_tenant = "tenant-b" if tenant_id == "tenant-a" else "tenant-a"
                connection.request(
                    "GET", f"/v1/traces/trace-{tenant_id}",
                    headers={"Authorization": "Bearer " + token},
                )
                own_trace = connection.getresponse()
                assert own_trace.status == 200
                assert json.loads(own_trace.read()) == {
                    "tenant_id": tenant_id, "trace_id": f"trace-{tenant_id}"
                }
                connection.request(
                    "GET", f"/v1/traces/trace-{other_tenant}",
                    headers={"Authorization": "Bearer " + token},
                )
                foreign_trace = connection.getresponse()
                assert foreign_trace.status == 404
                assert json.loads(foreign_trace.read())["error"] == "trace_not_found"

                other_tenant = "tenant-b" if tenant_id == "tenant-a" else "tenant-a"
                for evidence_tenant in (tenant_id, other_tenant):
                    evidence_id = f"evidence-{evidence_tenant}"
                    decision_body = json.dumps({
                        "question": "should this be approved?",
                        "evidence_id": evidence_id,
                        "decision": {
                            "action": "approve",
                            "rationale": "The evidence supports the proposal.",
                            "evidence_ids": [evidence_id],
                            "confidence": "high",
                        },
                        "claims": [{
                            "claim_id": "claim-1",
                            "statement": "The evidence supports the proposal.",
                            "evidence_ids": [evidence_id],
                        }],
                    })
                    connection.request(
                        "POST", "/v1/decision", body=decision_body,
                        headers={
                            "Authorization": "Bearer " + token,
                            "Content-Type": "application/json",
                        },
                    )
                    decision_response = connection.getresponse()
                    decision_payload = json.loads(decision_response.read())
                    if evidence_tenant == tenant_id:
                        assert decision_response.status == 201
                        assert decision_payload["tenant_id"] == tenant_id
                    else:
                        assert decision_response.status == 422
                        assert decision_payload["error"] == "request_rejected_by_validation_or_policy"

                forged_body = json.dumps({
                    "question": "count rows",
                    "tenant_id": other_tenant,
                })
                connection.request(
                    "POST", "/v1/query", body=forged_body,
                    headers={
                        "Authorization": "Bearer " + token,
                        "Content-Type": "application/json",
                    },
                )
                forged_response = connection.getresponse()
                assert forged_response.status == 400
                assert json.loads(forged_response.read())["error"] == "invalid_input"
            finally:
                connection.close()
    finally:
        server.shutdown()
        thread.join(timeout=3)
        server.server_close()
        pool.close()
        assert not thread.is_alive()


def test_multi_tenant_identity_registry_cannot_use_shared_service() -> None:
    document = {
        "version": 1,
        "principals": [
            {
                "principal_id": f"analyst-{suffix}",
                "tenant_id": f"tenant-{suffix}",
                "token_sha256": token_sha256(token),
                "roles": ["query:execute"],
                "active": True,
            }
            for suffix, token in (("a", "a" * 40), ("b", "b" * 40))
        ],
    }
    registry = IdentityRegistry.from_json(json.dumps(document))
    with pytest.raises(ValueError, match="isolated TenantServicePool"):
        create_server(
            cast(CopilotService, _Service()),
            host="127.0.0.1",
            port=0,
            identity_registry=registry,
        )



@pytest.mark.skipif(sys.platform != "linux", reason="tenant resource mode currently supports Linux only")

def test_tenant_runtime_rejects_adapter_without_declared_tenant_scoping(
    tmp_path: Path,
) -> None:
    root = tmp_path / "tenant-data"
    root.mkdir(mode=0o700)
    if os.name == "posix":
        root.chmod(0o700)
    tenant_dir = root / "tenant-a"
    tenant_dir.mkdir(mode=0o700)
    (tenant_dir / "recovery").mkdir()
    (tenant_dir / "journal-archives").mkdir()
    (tenant_dir / "catalog.duckdb").write_bytes(b"catalog-fixture")
    resources = TenantResourceRegistry.from_document({
        "schema_version": 1,
        "storage_root": str(root),
        "tenants": [{
            "tenant_id": "tenant-a",
            "catalog": "tenant-a/catalog.duckdb",
            "evidence": "tenant-a/evidence.sqlite",
            "decision_trace": "tenant-a/decision-trace.sqlite",
            "query_history": "tenant-a/query-history.sqlite",
            "recovery_root": "tenant-a/recovery",
            "journal_archive_root": "tenant-a/journal-archives",
        }],
    })

    class UnscopedTenantServicePool(TenantServicePool):
        @property
        def capabilities(self) -> AdapterCapabilities:
            return AdapterCapabilities(
                adapter_id="test.unscoped-pool",
                version="1",
                tenant_scoping=False,
                isolation_scope="database_file",
            )

    registry = IdentityRegistry.from_json(json.dumps({
        "version": 1,
        "principals": [{
            "principal_id": "analyst-a",
            "tenant_id": "tenant-a",
            "token_sha256": token_sha256("a" * 40),
            "roles": ["query:execute"],
            "active": True,
        }],
    }))
    pool = UnscopedTenantServicePool(resources)
    try:
        with pytest.raises(ValueError, match="tenant_scoping, isolation_scope"):
            create_server(
                pool, host="127.0.0.1", port=0, identity_registry=registry,
            )
    finally:
        pool.close()

def test_concurrent_tenant_requests_keep_engine_and_store_isolation(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from d2d import application

    root = tmp_path / "tenant-data"
    root.mkdir(mode=0o700)
    if os.name == "posix":
        root.chmod(0o700)
    tenant_rows: list[dict[str, str]] = []
    for tenant_id in ("tenant-a", "tenant-b"):
        tenant_dir = root / tenant_id
        tenant_dir.mkdir(mode=0o700)
        (tenant_dir / "recovery").mkdir()
        (tenant_dir / "journal-archives").mkdir()
        (tenant_dir / "catalog.duckdb").write_bytes(b"catalog-fixture")
        tenant_rows.append({
            "tenant_id": tenant_id,
            "catalog": f"{tenant_id}/catalog.duckdb",
            "evidence": f"{tenant_id}/evidence.sqlite",
            "decision_trace": f"{tenant_id}/decision-trace.sqlite",
            "query_history": f"{tenant_id}/query-history.sqlite",
            "recovery_root": f"{tenant_id}/recovery",
            "journal_archive_root": f"{tenant_id}/journal-archives",
        })
    resources = TenantResourceRegistry.from_document({
        "schema_version": 1, "storage_root": str(root), "tenants": tenant_rows,
    })
    concurrent = Barrier(2)

    class ConcurrentTenantService(_Service):
        def __init__(self, tenant_id: str) -> None:
            self.tenant_id = tenant_id

        def close(self) -> None:
            return None

        def schema(self) -> dict[str, object]:
            return {"tenant_id": self.tenant_id}

        async def query(
            self,
            question: str,
            *,
            max_rows: int = 1000,
            max_output_bytes: int = 1000000,
            max_execution_seconds: float = 30.0,
        ) -> dict[str, object]:
            concurrent.wait(timeout=5)
            return {"question": question, "tenant_id": self.tenant_id}

    def fake_build_service(**kwargs: object) -> ConcurrentTenantService:
        tenant_id = Path(str(kwargs["catalog_path"])).parent.name
        return ConcurrentTenantService(tenant_id)

    monkeypatch.setattr(application, "build_service", fake_build_service)
    pool = TenantServicePool(resources)
    tokens = {"tenant-a": "a" * 40, "tenant-b": "b" * 40}
    registry = IdentityRegistry.from_json(json.dumps({
        "version": 1,
        "principals": [
            {
                "principal_id": f"analyst-{tenant_id[-1]}",
                "tenant_id": tenant_id,
                "token_sha256": token_sha256(token),
                "roles": ["query:execute"],
                "active": True,
            }
            for tenant_id, token in tokens.items()
        ],
    }))
    server = create_server(
        pool, host="127.0.0.1", port=0,
        identity_registry=registry, max_concurrent_queries=4,
    )
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def query_tenant(tenant_id: str, token: str) -> tuple[int, dict[str, object]]:
        connection = HTTPConnection("127.0.0.1", server.server_address[1], timeout=8)
        try:
            connection.request(
                "POST", "/v1/query", body=json.dumps({"question": "count rows"}),
                headers={
                    "Authorization": "Bearer " + token,
                    "Content-Type": "application/json",
                },
            )
            response = connection.getresponse()
            payload = json.loads(response.read())
            return response.status, payload
        finally:
            connection.close()

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [
                executor.submit(query_tenant, tenant_id, token)
                for tenant_id, token in tokens.items()
            ]
            results = {
                tenant_id: future.result(timeout=10)
                for (tenant_id, _), future in zip(tokens.items(), futures, strict=True)
            }
        for tenant_id, (status, payload) in results.items():
            assert status == 200
            assert payload["tenant_id"] == tenant_id
    finally:
        server.shutdown()
        thread.join(timeout=3)
        server.server_close()
        pool.close()
        assert not thread.is_alive()



@pytest.mark.parametrize(
    ("trusted_cidrs", "expected_status"),
    [
        (("127.0.0.0/8",), 200),
        (("192.0.2.0/24",), 403),
    ],
)
def test_rest_enforces_trusted_client_cidrs(
    trusted_cidrs: tuple[str, ...], expected_status: int
) -> None:
    service = _Service()
    server = create_server(
        cast(CopilotService, service),
        host="127.0.0.1",
        port=0,
        trusted_client_cidrs=trusted_cidrs,
    )
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    connection = HTTPConnection("127.0.0.1", server.server_address[1], timeout=3)
    try:
        connection.request("GET", "/health")
        response = connection.getresponse()
        assert response.status == expected_status
        payload = json.loads(response.read())
        if expected_status == 403:
            assert payload == {"error": "client_address_not_trusted"}
            assert service.query_calls == 0
            connection.request(
                "POST", "/v1/query", body=json.dumps({"question": "count rows"}),
                headers={"Content-Type": "application/json"},
            )
            denied_post = connection.getresponse()
            assert denied_post.status == 403
            assert json.loads(denied_post.read()) == {"error": "client_address_not_trusted"}
            assert service.query_calls == 0
        else:
            assert payload == {"status": "ok"}
    finally:
        connection.close()
        server.shutdown()
        thread.join(timeout=3)
        server.server_close()
        assert not thread.is_alive()


def test_remote_bind_requires_a_trusted_client_cidr(monkeypatch: pytest.MonkeyPatch) -> None:
    def accept_test_certificate(
        context: ssl.SSLContext,
        certfile: str | bytes,
        keyfile: str | bytes | None = None,
    ) -> None:
        del context, certfile, keyfile

    monkeypatch.setattr(ssl.SSLContext, "load_cert_chain", accept_test_certificate)
    with pytest.raises(ValueError, match="trusted client CIDR"):
        validate_server_config(
            host="0.0.0.0",
            port=8443,
            tls_certfile="/tmp/server.crt",
            tls_keyfile="/tmp/server.key",
            identity_registry_configured=True,
        )


def test_trusted_client_cidrs_reject_malformed_networks() -> None:
    with pytest.raises(ValueError, match="valid IP networks"):
        validate_server_config(
            host="127.0.0.1",
            port=8765,
            trusted_client_cidrs=("not-a-network",),
        )

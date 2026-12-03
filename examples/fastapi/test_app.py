"""Executable integration test for the documented FastAPI example."""
from __future__ import annotations

from fastapi.testclient import TestClient

from d2d.application import build_service
from d2d.demo import create_demo_catalog
from examples.fastapi.app import create_app


def test_fastapi_host_runs_query_against_installed_d2d_package(tmp_path):
    catalog = create_demo_catalog(tmp_path / "analytics.duckdb")
    service = build_service(
        catalog_path=str(catalog),
        evidence_path=str(tmp_path / "evidence.sqlite"),
        history_path=str(tmp_path / "history.sqlite"),
        trace_path=str(tmp_path / "traces.sqlite"),
    )
    app = create_app(service_factory=lambda: service)

    with TestClient(app) as client:
        health = client.get("/health")
        assert health.status_code == 200
        assert health.json() == {"status": "ok"}

        response = client.post("/ask", json={"question": "count rows in sales"})
        assert response.status_code == 200
        payload = response.json()
        assert payload["question"] == "count rows in sales"
        assert payload["rows"] == [[4]]
        assert payload["evidence_id"]
        assert payload["sql"]

        invalid = client.post("/ask", json={"question": ""})
        assert invalid.status_code == 422

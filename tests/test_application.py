from __future__ import annotations

import os
from pathlib import Path
from typing import cast

import duckdb
import pytest

import d2d.application as application
from d2d.connectors.duckdb import DuckDBConnector
from d2d.core.ollama_provider import OllamaStructuredPlanProvider
from d2d.query_history import SQLiteQueryHistoryStore


def test_build_service_closes_partial_resources_when_trace_store_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    catalog = tmp_path / "analytics.duckdb"
    connection = duckdb.connect(str(catalog))
    connection.execute("CREATE TABLE orders (id INTEGER)")
    connection.close()

    closed: list[str] = []
    original_catalog_close = DuckDBConnector.close
    original_history_close = SQLiteQueryHistoryStore.close

    def track_catalog_close(source: DuckDBConnector) -> None:
        closed.append("catalog")
        original_catalog_close(source)

    def track_history_close(store: SQLiteQueryHistoryStore) -> None:
        closed.append("history")
        original_history_close(store)

    def fail_trace_store(*args: object, **kwargs: object) -> None:
        raise RuntimeError("simulated trace-store startup failure")

    monkeypatch.setattr(DuckDBConnector, "close", track_catalog_close)
    monkeypatch.setattr(SQLiteQueryHistoryStore, "close", track_history_close)
    monkeypatch.setattr(application, "SQLiteDecisionTraceStore", fail_trace_store)

    with pytest.raises(RuntimeError, match="simulated trace-store startup failure"):
        application.build_service(
            catalog_path=str(catalog),
            evidence_path=str(tmp_path / "evidence.sqlite"),
            history_path=str(tmp_path / "history.sqlite"),
            trace_path=str(tmp_path / "traces.sqlite"),
        )

    assert closed == ["history", "catalog"]



def test_invalid_history_retention_fails_before_opening_persistent_stores(tmp_path: Path) -> None:
    catalog = tmp_path / "analytics.duckdb"
    connection = duckdb.connect(str(catalog))
    connection.execute("CREATE TABLE orders (id INTEGER)")
    connection.close()
    evidence_path = tmp_path / "evidence.sqlite"
    history_path = tmp_path / "history.sqlite"

    with pytest.raises(ValueError, match="history_max_records"):
        application.build_service(
            catalog_path=str(catalog),
            evidence_path=str(evidence_path),
            history_path=str(history_path),
            trace_path=str(tmp_path / "traces.sqlite"),
            history_max_records=0,
        )

    assert not evidence_path.exists()
    assert not history_path.exists()
    assert not (tmp_path / "traces.sqlite").exists()



def test_readiness_includes_the_configured_ollama_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    catalog = tmp_path / "analytics.duckdb"
    connection = duckdb.connect(str(catalog))
    connection.execute("CREATE TABLE orders (id INTEGER)")
    connection.close()

    def unavailable(provider: OllamaStructuredPlanProvider) -> bool:
        return False

    monkeypatch.setattr(OllamaStructuredPlanProvider, "is_ready", unavailable)
    service = application.build_service(
        catalog_path=str(catalog),
        evidence_path=str(tmp_path / "evidence.sqlite"),
        history_path=str(tmp_path / "history.sqlite"),
        trace_path=str(tmp_path / "traces.sqlite"),
        provider="ollama",
        model="qwen3:8b",
    )
    try:
        report = service.readiness()
        assert report["status"] == "not_ready"
        checks = cast(dict[str, str], report["checks"])
        assert checks["model_provider"] == "unavailable"
    finally:
        service.close()



def test_build_service_rejects_catalog_and_journal_path_aliases_before_opening(
    tmp_path: Path,
) -> None:
    catalog = tmp_path / "analytics.duckdb"
    connection = duckdb.connect(str(catalog))
    connection.execute("CREATE TABLE orders (id INTEGER)")
    connection.close()
    history = tmp_path / "history.sqlite"
    traces = tmp_path / "traces.sqlite"

    with pytest.raises(ValueError, match="must be distinct files"):
        application.build_service(
            catalog_path=str(catalog),
            evidence_path=str(catalog),
            history_path=str(history),
            trace_path=str(traces),
        )

    assert not history.exists()
    assert not traces.exists()


def test_build_service_rejects_duplicate_sqlite_paths_before_creating_stores(
    tmp_path: Path,
) -> None:
    catalog = tmp_path / "analytics.duckdb"
    connection = duckdb.connect(str(catalog))
    connection.execute("CREATE TABLE orders (id INTEGER)")
    connection.close()
    shared_path = tmp_path / "shared.sqlite"

    with pytest.raises(ValueError, match="must be distinct files"):
        application.build_service(
            catalog_path=str(catalog),
            evidence_path=str(shared_path),
            history_path=str(shared_path),
            trace_path=str(tmp_path / "traces.sqlite"),
        )

    assert not shared_path.exists()
    assert not (tmp_path / "traces.sqlite").exists()


def test_build_service_rejects_hard_linked_journal_paths(tmp_path: Path) -> None:
    catalog = tmp_path / "analytics.duckdb"
    connection = duckdb.connect(str(catalog))
    connection.execute("CREATE TABLE orders (id INTEGER)")
    connection.close()
    evidence_path = tmp_path / "evidence.sqlite"
    history_path = tmp_path / "history.sqlite"
    evidence_path.touch()
    os.link(evidence_path, history_path)

    with pytest.raises(ValueError, match="must be distinct files"):
        application.build_service(
            catalog_path=str(catalog),
            evidence_path=str(evidence_path),
            history_path=str(history_path),
            trace_path=str(tmp_path / "traces.sqlite"),
        )

    assert not (tmp_path / "traces.sqlite").exists()


def test_build_service_rejects_database_paths_nested_under_a_file(
    tmp_path: Path,
) -> None:
    catalog = tmp_path / "analytics.duckdb"
    connection = duckdb.connect(str(catalog))
    connection.execute("CREATE TABLE orders (id INTEGER)")
    connection.close()
    blocked_parent = tmp_path / "not-a-directory"
    blocked_parent.write_text("file", encoding="utf-8")

    with pytest.raises(ValueError, match="parent path must be a directory"):
        application.build_service(
            catalog_path=str(catalog),
            evidence_path=str(blocked_parent / "evidence.sqlite"),
            history_path=str(tmp_path / "history.sqlite"),
            trace_path=str(tmp_path / "traces.sqlite"),
        )

    assert not (tmp_path / "history.sqlite").exists()
    assert not (tmp_path / "traces.sqlite").exists()


def test_build_service_rejects_missing_catalog_before_creating_journals(
    tmp_path: Path,
) -> None:
    evidence_path = tmp_path / "evidence.sqlite"
    history_path = tmp_path / "history.sqlite"
    trace_path = tmp_path / "traces.sqlite"

    with pytest.raises(ValueError, match="catalog file does not exist"):
        application.build_service(
            catalog_path=str(tmp_path / "missing.duckdb"),
            evidence_path=str(evidence_path),
            history_path=str(history_path),
            trace_path=str(trace_path),
        )

    assert not evidence_path.exists()
    assert not history_path.exists()
    assert not trace_path.exists()


@pytest.mark.parametrize(
    ("provider", "model", "timeout"),
    [
        ("unknown", "qwen3:8b", 30.0),
        ("ollama", " ", 30.0),
        ("ollama", "qwen3:8b", float("nan")),
    ],
)
def test_build_service_rejects_invalid_provider_configuration_before_store_creation(
    tmp_path: Path,
    provider: str,
    model: str,
    timeout: float,
) -> None:
    catalog = tmp_path / "analytics.duckdb"
    connection = duckdb.connect(str(catalog))
    connection.execute("CREATE TABLE orders (id INTEGER)")
    connection.close()
    evidence_path = tmp_path / "evidence.sqlite"
    history_path = tmp_path / "history.sqlite"
    trace_path = tmp_path / "traces.sqlite"

    with pytest.raises(ValueError):
        application.build_service(
            catalog_path=str(catalog),
            evidence_path=str(evidence_path),
            history_path=str(history_path),
            trace_path=str(trace_path),
            provider=provider,
            model=model,
            ollama_timeout_seconds=timeout,
        )

    assert not evidence_path.exists()
    assert not history_path.exists()
    assert not trace_path.exists()


def test_build_service_rejects_in_memory_journals(tmp_path: Path) -> None:
    catalog = tmp_path / "analytics.duckdb"
    connection = duckdb.connect(str(catalog))
    connection.execute("CREATE TABLE orders (id INTEGER)")
    connection.close()

    with pytest.raises(ValueError, match="persistent file path"):
        application.build_service(
            catalog_path=str(catalog),
            evidence_path=":memory:",
            history_path=str(tmp_path / "history.sqlite"),
            trace_path=str(tmp_path / "traces.sqlite"),
        )



def test_isolated_worker_rejects_in_memory_catalog_before_store_creation(
    tmp_path: Path,
) -> None:
    evidence_path = tmp_path / "evidence.sqlite"
    history_path = tmp_path / "history.sqlite"
    trace_path = tmp_path / "traces.sqlite"

    with pytest.raises(ValueError, match="persistent catalog file"):
        application.build_service(
            catalog_path=":memory:",
            evidence_path=str(evidence_path),
            history_path=str(history_path),
            trace_path=str(trace_path),
            isolated_worker=True,
        )

    assert not evidence_path.exists()
    assert not history_path.exists()
    assert not trace_path.exists()


def test_query_history_append_failure_emits_redacted_subsystem_event(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio
    import logging

    from d2d.application import CopilotService
    from d2d.core.decision_trace_store import SQLiteDecisionTraceStore
    from d2d.core.evidence_store import SQLiteEvidenceStore
    from d2d.core.query_planning import DeterministicQueryPlanner, QueryPlan
    from d2d.core.sql_executor import DuckDBQueryExecutor
    from d2d.operational_events import (
        WorkerEventMonitor,
        close_worker_event_log,
        configure_worker_event_log,
    )

    catalog = tmp_path / "analytics.duckdb"
    connection = duckdb.connect(str(catalog))
    connection.execute("CREATE TABLE orders (id INTEGER)")
    connection.execute("INSERT INTO orders VALUES (1), (2)")
    connection.close()

    source = DuckDBConnector(catalog)
    source.open()
    snapshot = source.snapshot()
    evidence_store = SQLiteEvidenceStore(tmp_path / "evidence.sqlite")
    history_store = SQLiteQueryHistoryStore(tmp_path / "history.sqlite")
    trace_store = SQLiteDecisionTraceStore(tmp_path / "traces.sqlite")
    planner = DeterministicQueryPlanner(
        QueryPlan(
            schema_name="main",
            table_name="orders",
            schema_fingerprint=snapshot.fingerprint,
            columns=("id",),
            limit=10,
        )
    )
    service = CopilotService(
        source=source,
        executor=DuckDBQueryExecutor(catalog),
        evidence_store=evidence_store,
        planner=planner,
        source_id="sales",
        history_store=history_store,
        trace_store=trace_store,
    )

    def fail_append(_item: object) -> None:
        raise OSError("private history path /srv/customer/history.sqlite")

    monkeypatch.setattr(history_store, "append", fail_append)
    event_path = tmp_path / "events.jsonl"
    configure_worker_event_log(event_path)
    monitor = WorkerEventMonitor(event_path)
    try:
        with pytest.raises(OSError):
            asyncio.run(service.query("List order identifiers"))
        for handler in logging.getLogger("d2d.worker").handlers:
            handler.flush()
        events = monitor.poll()
        raw = event_path.read_text(encoding="utf-8")
    finally:
        monitor.close()
        close_worker_event_log()
        history_store.close()
        source.close()

    assert len(events) == 1
    assert events[0]["event"] == "query_history_persistence_failed"
    assert events[0]["component"] == "query_history_store"
    assert events[0]["severity"] == "warning"
    assert "/srv/customer" not in raw


def test_build_service_postgres_profile_uses_fenced_adapters_without_sqlite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import d2d.storage
    from d2d.storage import PostgresStorageAdapters

    catalog = tmp_path / "analytics.duckdb"
    connection = duckdb.connect(str(catalog))
    connection.execute("CREATE TABLE orders (id INTEGER)")
    connection.close()

    class FakeHistoryStore:
        max_records: int | None = None

        def __init__(self) -> None:
            self.closed = False

        def close(self) -> None:
            self.closed = True

    class FakeStorage:
        def __init__(self) -> None:
            self.store = object()
            self.evidence_store = object()
            self.trace_store = object()
            self.history_store = FakeHistoryStore()

        def current_token(self) -> object:
            return object()

        def rotate_paired_journals(self) -> object:
            return {"rotated": True}

        def close(self) -> None:
            self.history_store.close()

    storage = FakeStorage()
    captured: dict[str, object] = {}

    def fake_create(
        dsn: str,
        *,
        tenant_id: str,
        max_history_records: int | None = None,
        lease_seconds: int = 30,
        **kwargs: object,
    ) -> PostgresStorageAdapters:
        captured.update(
            {
                "dsn": dsn,
                "tenant_id": tenant_id,
                "max_history_records": max_history_records,
                "lease_seconds": lease_seconds,
                "artifact_root": kwargs.get("artifact_root"),
            }
        )
        return cast(PostgresStorageAdapters, storage)

    monkeypatch.setattr(d2d.storage, "create_postgres_storage_adapters", fake_create)
    evidence_path = tmp_path / "evidence.sqlite"
    history_path = tmp_path / "history.sqlite"
    trace_path = tmp_path / "traces.sqlite"

    service = application.build_service(
        catalog_path=str(catalog),
        evidence_path=str(evidence_path),
        history_path=str(history_path),
        trace_path=str(trace_path),
        storage_backend="postgres",
        postgres_dsn="postgresql://test.invalid/d2d",
        postgres_tenant_id="tenant-a",
        postgres_lease_seconds=45,
        history_max_records=20,
    )

    assert captured == {
        "dsn": "postgresql://test.invalid/d2d",
        "tenant_id": "tenant-a",
        "max_history_records": 20,
        "lease_seconds": 45,
        "artifact_root": tmp_path / "postgres-artifacts",
    }
    assert not evidence_path.exists()
    assert not history_path.exists()
    assert not trace_path.exists()

    assert service.rotate_paired_journals() == {"rotated": True}

    service.close()
    assert storage.history_store.closed


def test_build_service_postgres_profile_requires_trusted_configuration(
    tmp_path: Path,
) -> None:
    catalog = tmp_path / "analytics.duckdb"
    connection = duckdb.connect(str(catalog))
    connection.execute("CREATE TABLE orders (id INTEGER)")
    connection.close()

    with pytest.raises(ValueError, match="server-side DSN"):
        application.build_service(
            catalog_path=str(catalog),
            storage_backend="postgres",
            postgres_tenant_id="tenant-a",
        )

    with pytest.raises(ValueError, match="trusted tenant ID"):
        application.build_service(
            catalog_path=str(catalog),
            storage_backend="postgres",
            postgres_dsn="postgresql://test.invalid/d2d",
        )

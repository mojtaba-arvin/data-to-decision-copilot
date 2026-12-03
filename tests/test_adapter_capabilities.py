from __future__ import annotations

from contextlib import closing

import pytest

from d2d.connectors.duckdb import DuckDBConnector
from d2d.core.decision_trace_store import SQLiteDecisionTraceStore
from d2d.core.evidence_store import SQLiteEvidenceStore
from d2d.core.sql_executor import DuckDBQueryExecutor
from d2d.protocols import AdapterCapabilities, require_adapter_capabilities
from d2d.query_history import SQLiteQueryHistoryStore


def test_duckdb_adapters_declare_read_only_bounded_file_access(tmp_path) -> None:
    catalog = tmp_path / "catalog.duckdb"
    connector = DuckDBConnector(catalog)
    executor = DuckDBQueryExecutor(catalog)

    for adapter in (connector, executor):
        capabilities = adapter.capabilities
        assert capabilities.read_only_enforced is True
        assert capabilities.bounded_execution is True
        assert capabilities.tenant_scoping is False
        assert capabilities.isolation_scope == "database_file"
        with pytest.raises(ValueError, match="tenant_scoping"):
            require_adapter_capabilities(adapter, tenant_scoping=True)


def test_duckdb_in_memory_mode_does_not_claim_read_only_or_tenant_isolation() -> None:
    capabilities = DuckDBConnector(":memory:").capabilities
    assert capabilities.read_only_enforced is False
    assert capabilities.tenant_scoping is False
    assert capabilities.isolation_scope == "connection"


def test_sqlite_journals_declare_transactional_durable_append_without_tenant_scope(
    tmp_path,
) -> None:
    evidence = SQLiteEvidenceStore(tmp_path / "evidence.sqlite")
    traces = SQLiteDecisionTraceStore(tmp_path / "traces.sqlite")

    for adapter in (evidence, traces):
        capabilities = adapter.capabilities
        assert capabilities.transactional_writes is True
        assert capabilities.durable_append is True
        assert capabilities.tenant_scoping is False
        assert capabilities.isolation_scope == "database_file"
        assert capabilities.bounded_execution is False
        with closing(adapter._connect()) as connection:
            assert connection.execute("PRAGMA synchronous").fetchone()[0] == 2


def test_query_history_declares_boundedness_only_with_explicit_retention(
    tmp_path,
) -> None:
    bounded = SQLiteQueryHistoryStore(tmp_path / "bounded.sqlite", max_records=500)
    unbounded = SQLiteQueryHistoryStore(tmp_path / "unbounded.sqlite")
    try:
        assert bounded.capabilities.bounded_execution is True
        assert unbounded.capabilities.bounded_execution is False
        for adapter in (bounded, unbounded):
            capabilities = adapter.capabilities
            assert capabilities.transactional_writes is True
            assert capabilities.durable_append is True
            assert capabilities.tenant_scoping is False
            assert capabilities.isolation_scope == "database_file"
            assert adapter._connection.execute("PRAGMA synchronous").fetchone()[0] == 2
    finally:
        bounded.close()
        unbounded.close()


def test_capability_contract_rejects_contradictory_or_missing_declarations() -> None:
    with pytest.raises(ValueError, match="read-only adapters"):
        AdapterCapabilities(
            adapter_id="invalid.read-only-writer",
            version="1",
            read_only_enforced=True,
            durable_append=True,
        )

    class LegacyAdapter:
        pass

    with pytest.raises(TypeError, match="AdapterCapabilities"):
        require_adapter_capabilities(LegacyAdapter(), tenant_scoping=True)

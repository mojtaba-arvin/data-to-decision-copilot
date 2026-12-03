from __future__ import annotations

import asyncio
from pathlib import Path

import duckdb
import pytest

from d2d.connectors.duckdb import DuckDBConnector
from d2d.core.evidence_store import SQLiteEvidenceStore
from d2d.core.query_planning import (
    AggregateFunction,
    AggregateSpec,
    DeterministicQueryPlanner,
    QueryPlan,
    QueryPlanningError,
    QueryPlanningRuntime,
)
from d2d.core.semantic_model import SemanticMetric, SemanticModel, SemanticName
from d2d.core.sql_executor import DuckDBQueryExecutor


def _database(path: Path) -> None:
    connection = duckdb.connect(str(path))
    connection.execute("CREATE TABLE orders (id INTEGER, amount INTEGER)")
    connection.execute("INSERT INTO orders VALUES (1, 10), (2, 20)")
    connection.close()


def _semantic_model(schema_fingerprint: str) -> SemanticModel:
    return SemanticModel(
        model_id="finance.core",
        version="1.0.0",
        schema_fingerprint=schema_fingerprint,
        metrics=(
            SemanticMetric(
                metric_id="finance.total_amount",
                names=(SemanticName(locale="en", value="Total amount"),),
                description="Sum of order amounts.",
                expression="SUM(orders.amount)",
                owner="finance",
                approved=True,
            ),
        ),
    )


def test_runtime_binds_semantic_fingerprint_to_plan_and_evidence(tmp_path: Path) -> None:
    async def scenario() -> None:
        catalog = tmp_path / "semantic.duckdb"
        _database(catalog)
        source = DuckDBConnector(catalog)
        source.open()
        store = SQLiteEvidenceStore(tmp_path / "evidence.sqlite")
        try:
            snapshot = source.snapshot()
            model = _semantic_model(snapshot.fingerprint)
            plan = QueryPlan(
                schema_name="main",
                table_name="orders",
                schema_fingerprint=snapshot.fingerprint,
                semantic_fingerprint=model.fingerprint,
                aggregates=(
                    AggregateSpec(function=AggregateFunction.SUM, column="amount", alias="total"),
                ),
                limit=10,
            )
            runtime = QueryPlanningRuntime(
                source_id="orders",
                data_source=source,
                executor=DuckDBQueryExecutor(catalog),
                evidence_store=store,
                semantic_model=model,
            )
            result = await runtime.run("total amount", DeterministicQueryPlanner(plan))
            saved = store.get(result.evidence_id)
            assert result.query.semantic_fingerprint == model.fingerprint
            assert saved is not None
            assert saved.semantic_fingerprint == model.fingerprint
        finally:
            source.close()

    asyncio.run(scenario())


def test_runtime_rejects_stale_or_unconfigured_semantic_models(tmp_path: Path) -> None:
    async def scenario() -> None:
        catalog = tmp_path / "stale.duckdb"
        _database(catalog)
        source = DuckDBConnector(catalog)
        source.open()
        try:
            snapshot = source.snapshot()
            stale = _semantic_model("0" * 64)
            plan = QueryPlan(
                schema_name="main",
                table_name="orders",
                schema_fingerprint=snapshot.fingerprint,
                semantic_fingerprint=stale.fingerprint,
                aggregates=(
                    AggregateSpec(function=AggregateFunction.SUM, column="amount", alias="total"),
                ),
            )
            runtime = QueryPlanningRuntime(
                source_id="orders",
                data_source=source,
                executor=DuckDBQueryExecutor(catalog),
                evidence_store=SQLiteEvidenceStore(tmp_path / "stale-evidence.sqlite"),
                semantic_model=stale,
            )
            with pytest.raises(QueryPlanningError, match="semantic model schema fingerprint is stale"):
                await runtime.run("total amount", DeterministicQueryPlanner(plan))

            unconfigured = QueryPlanningRuntime(
                source_id="orders",
                data_source=source,
                executor=DuckDBQueryExecutor(catalog),
                evidence_store=SQLiteEvidenceStore(tmp_path / "unconfigured-evidence.sqlite"),
            )
            with pytest.raises(QueryPlanningError, match="semantic model that is not configured"):
                await unconfigured.run("total amount", DeterministicQueryPlanner(plan))
        finally:
            source.close()

    asyncio.run(scenario())

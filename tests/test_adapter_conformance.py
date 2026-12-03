from __future__ import annotations

import asyncio
from pathlib import Path

import duckdb

from d2d.connectors.duckdb import DuckDBConnector
from d2d.core.contracts import (
    Alternative,
    ClaimKind,
    Confidence,
    Decision,
    DecisionClaim,
    Evidence,
)
from d2d.core.decision_trace import create_decision_trace
from d2d.core.query_contracts import QueryPlan
from d2d.core.decision_trace_store import SQLiteDecisionTraceStore
from d2d.core.evidence import create_execution_evidence
from d2d.core.evidence_store import SQLiteEvidenceStore
from d2d.core.query_planning import DeterministicQueryPlanner
from d2d.core.sql_executor import DuckDBQueryExecutor, QueryResult
from d2d.testing.conformance import (
    assert_data_source_conforms,
    assert_evidence_store_conforms,
    assert_query_executor_conforms,
    assert_query_planner_conforms,
    assert_trace_store_conforms,
)


def create_catalog(path: Path) -> None:
    with duckdb.connect(str(path)) as connection:
        connection.execute("CREATE TABLE sales (amount DOUBLE)")
        connection.execute("INSERT INTO sales VALUES (10.0), (20.0)")


def create_evidence() -> Evidence:
    result = QueryResult(
        columns=("value",),
        rows=((1,),),
        captured_rows=1,
        output_bytes=8,
        truncated=False,
    )
    return create_execution_evidence(
        sql="SELECT 1 AS value",
        dialect="duckdb",
        result=result,
        source_id="conformance",
        schema_fingerprint="a" * 64,
        execution_ms=1.0,
    )


def test_duckdb_source_and_deterministic_planner_conform(tmp_path: Path) -> None:
    catalog = tmp_path / "source.duckdb"
    create_catalog(catalog)
    source = DuckDBConnector(catalog)
    source.open()
    try:
        source_report = assert_data_source_conforms(source)
        snapshot = source.snapshot()
        plan = QueryPlan(
            schema_name="main",
            table_name="sales",
            schema_fingerprint=snapshot.fingerprint,
            columns=("amount",),
            limit=1,
        )
        planner_report = assert_query_planner_conforms(
            DeterministicQueryPlanner(plan),
            question="show one sales amount",
            snapshot=snapshot,
        )
        assert "snapshot-stability" in source_report.checks
        assert "schema-binding" in planner_report.checks
    finally:
        source.close()


def test_duckdb_query_executor_conforms() -> None:
    report = asyncio.run(
        assert_query_executor_conforms(DuckDBQueryExecutor(":memory:"))
    )
    assert "parameterized-query" in report.checks
    assert "read-only-enforcement" in report.checks


def test_sqlite_evidence_store_conforms(tmp_path: Path) -> None:
    store = SQLiteEvidenceStore(tmp_path / "evidence.sqlite")
    report = assert_evidence_store_conforms(store, evidence=create_evidence())
    assert report.records_checked == 1
    assert "read-after-write" in report.checks


def test_sqlite_trace_store_conforms_with_linked_evidence(tmp_path: Path) -> None:
    evidence_store = SQLiteEvidenceStore(tmp_path / "trace-evidence.sqlite")
    evidence = create_evidence()
    evidence_store.append(evidence)
    decision = Decision(
        action="Review the observed value",
        rationale="Use the persisted evidence for a manual review.",
        evidence_ids=(evidence.evidence_id,),
        confidence=Confidence.MEDIUM,
        alternatives=(
            Alternative(
                action="Keep the current approach",
                trade_off="Could miss a change in the observed value.",
            ),
        ),
        reversal_conditions=("Reconsider after the next verified observation.",),
    )
    claims = (
        DecisionClaim(
            claim_id="value-claim",
            statement="The query returned a value of 1.",
            evidence_ids=(evidence.evidence_id,),
            kind=ClaimKind.FACT,
        ),
    )
    trace = create_decision_trace(
        question="What value did the conformance probe return?",
        decision=decision,
        claims=claims,
        planner_version="conformance-planner-v1",
        policy_version="conformance-policy-v1",
        evidence_store=evidence_store,
    )
    store = SQLiteDecisionTraceStore(tmp_path / "traces.sqlite")
    report = assert_trace_store_conforms(
        store, trace=trace, evidence_store=evidence_store
    )
    assert report.records_checked == 1
    assert "evidence-aware-replay" in report.checks

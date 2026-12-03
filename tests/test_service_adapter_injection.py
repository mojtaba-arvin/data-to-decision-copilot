from __future__ import annotations

import asyncio
from pathlib import Path
from typing import cast

import duckdb

from d2d.application import build_service_with_adapters
from d2d.connectors.base import SchemaSnapshot, TableInfo, TableSchema
from d2d.connectors.duckdb import DuckDBConnector
from d2d.core.contracts import (
    Alternative,
    ClaimKind,
    Confidence,
    Decision,
    DecisionClaim,
    DecisionTrace,
    Evidence,
)
from d2d.core.decision_trace import create_decision_trace
from d2d.core.decision_trace_store import SQLiteDecisionTraceStore, TraceStoreVerificationReport
from d2d.core.evidence import create_execution_evidence
from d2d.core.evidence_store import SQLiteEvidenceStore, VerificationReport
from d2d.core.query_contracts import QueryPlan
from d2d.core.query_planning import QueryPlannerIdentity
from d2d.core.semantic_planning import RuleBasedSemanticPlanner
from d2d.core.sql_executor import DuckDBQueryExecutor, QueryResult
from d2d.protocols import (
    EvidenceReader,
    EvidenceStore,
    QueryExecutionResult,
)
from d2d.query_history import QueryHistoryItem, SQLiteQueryHistoryStore
from d2d.testing.conformance import (
    assert_data_source_conforms,
    assert_evidence_store_conforms,
    assert_query_executor_conforms,
    assert_query_history_store_conforms,
    assert_query_planner_conforms,
    assert_trace_store_conforms,
)


class FakeDataSource:
    def __init__(self, delegate: DuckDBConnector) -> None:
        self.delegate = delegate

    def list_tables(self, *, include_views: bool = False) -> tuple[TableInfo, ...]:
        return self.delegate.list_tables(include_views=include_views)

    def describe_table(self, schema: str, table: str) -> TableSchema:
        return self.delegate.describe_table(schema, table)

    def snapshot(self, *, include_views: bool = False) -> SchemaSnapshot:
        return self.delegate.snapshot(include_views=include_views)


class FakePlanner:
    def __init__(self) -> None:
        self.delegate = RuleBasedSemanticPlanner()

    @property
    def identity(self) -> QueryPlannerIdentity:
        return self.delegate.identity

    def plan(self, question: str, snapshot: SchemaSnapshot) -> QueryPlan:
        return self.delegate.plan(question, snapshot)


class FakeExecutor:
    def __init__(self, delegate: DuckDBQueryExecutor) -> None:
        self.delegate = delegate

    async def execute(
        self,
        sql: str,
        parameters: list[object] | tuple[object, ...] | None = None,
        *,
        dialect: str = "duckdb",
    ) -> QueryExecutionResult:
        return await self.delegate.execute(sql, parameters, dialect=dialect)


class FakeEvidenceStore:
    def __init__(self, delegate: SQLiteEvidenceStore) -> None:
        self.delegate = delegate

    def append(self, evidence: Evidence) -> int:
        return self.delegate.append(evidence)

    def get(self, evidence_id: str) -> Evidence | None:
        return self.delegate.get(evidence_id)

    def verify(self) -> VerificationReport:
        return self.delegate.verify()

    def count(self) -> int:
        return self.delegate.count()


class FakeTraceStore:
    def __init__(self, delegate: SQLiteDecisionTraceStore) -> None:
        self.delegate = delegate

    def append(self, trace: DecisionTrace) -> int:
        return self.delegate.append(trace)

    def get(self, trace_id: str) -> DecisionTrace | None:
        return self.delegate.get(trace_id)

    def replay(self, trace_id: str, *, evidence_store: EvidenceReader) -> DecisionTrace:
        return self.delegate.replay(trace_id, evidence_store=evidence_store)

    def verify(
        self, *, evidence_store: EvidenceReader | None = None
    ) -> TraceStoreVerificationReport:
        return self.delegate.verify(evidence_store=evidence_store)

    def count(self) -> int:
        return self.delegate.count()

    def list(
        self, *, limit: int = 100, evidence_store: EvidenceReader | None = None
    ) -> list[DecisionTrace]:
        return self.delegate.list(limit=limit, evidence_store=evidence_store)


class FakeHistoryStore:
    def __init__(self, delegate: SQLiteQueryHistoryStore) -> None:
        self.delegate = delegate

    @property
    def max_records(self) -> int | None:
        return self.delegate.max_records

    def append(self, item: QueryHistoryItem) -> None:
        self.delegate.append(item)

    def list(self, *, limit: int = 100) -> list[QueryHistoryItem]:
        return self.delegate.list(limit=limit)

    def close(self) -> None:
        self.delegate.close()


def _create_evidence() -> Evidence:
    result = QueryResult(
        columns=("value",), rows=((1,),), captured_rows=1, output_bytes=8, truncated=False
    )
    return create_execution_evidence(
        sql="SELECT 1 AS value",
        dialect="duckdb",
        result=result,
        source_id="adapter-fixture",
        schema_fingerprint="a" * 64,
        execution_ms=1.0,
    )


def test_fake_adapters_pass_public_conformance_and_service_injection(tmp_path: Path) -> None:
    catalog = tmp_path / "sales.duckdb"
    with duckdb.connect(str(catalog)) as connection:
        connection.execute("CREATE TABLE sales (amount DOUBLE)")
        connection.execute("INSERT INTO sales VALUES (10.0), (20.0)")

    source_backend = DuckDBConnector(catalog)
    source_backend.open()
    source = FakeDataSource(source_backend)
    planner = FakePlanner()
    executor = FakeExecutor(DuckDBQueryExecutor(catalog))
    evidence_store = FakeEvidenceStore(SQLiteEvidenceStore(tmp_path / "evidence.sqlite"))
    trace_store = FakeTraceStore(SQLiteDecisionTraceStore(tmp_path / "traces.sqlite"))
    history_store = FakeHistoryStore(SQLiteQueryHistoryStore(tmp_path / "history.sqlite"))

    try:
        snapshot = source.snapshot()
        assert "snapshot-stability" in assert_data_source_conforms(source).checks
        assert "schema-binding" in assert_query_planner_conforms(
            planner, question="count rows in sales", snapshot=snapshot
        ).checks
        assert "parameterized-query" in asyncio.run(
            assert_query_executor_conforms(executor)
        ).checks

        evidence = _create_evidence()
        assert "read-after-write" in assert_evidence_store_conforms(
            evidence_store, evidence=evidence
        ).checks
        decision = Decision(
            action="Review the observed value",
            rationale="Use the persisted value for a manual review.",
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
        claim = DecisionClaim(
            claim_id="value-claim",
            statement="The query returned a value of 1.",
            evidence_ids=(evidence.evidence_id,),
            kind=ClaimKind.FACT,
        )
        trace = create_decision_trace(
            question="What value did the query return?",
            decision=decision,
            claims=(claim,),
            planner_version="fake-planner@1",
            policy_version="fake-policy@1",
            evidence_store=evidence_store,
        )
        assert "evidence-aware-replay" in assert_trace_store_conforms(
            trace_store, trace=trace, evidence_store=evidence_store
        ).checks
        history_item = QueryHistoryItem(
            question="conformance history probe",
            evidence_id=evidence.evidence_id,
            evidence_sequence=1,
            schema_fingerprint="a" * 64,
            planner_reference="fake-planner@1",
            created_at="2026-12-03T00:00:00+00:00",
        )
        assert "read-after-write" in assert_query_history_store_conforms(
            history_store, item=history_item
        ).checks

        service = build_service_with_adapters(
            source=source,
            executor=executor,
            evidence_store=evidence_store,
            planner=planner,
            source_id="fake-sales",
            history_store=history_store,
            trace_store=trace_store,
        )
        response = asyncio.run(service.query("count rows in sales"))
        assert response["rows"] == [[2]]
        assert service.get_evidence(str(response["evidence_id"])) is not None
        assert service.verify_evidence().valid
        assert service.history(limit=1)[0]["question"] == "count rows in sales"
        evidence_id = str(response["evidence_id"])
        proposal = Decision(
            action="Review current sales",
            rationale="The query returned two sales rows.",
            evidence_ids=(evidence_id,),
            confidence=Confidence.MEDIUM,
            alternatives=(
                Alternative(
                    action="Keep the current approach",
                    trade_off="Could miss a change in the next observation.",
                ),
            ),
            reversal_conditions=("Reconsider after the next verified sales query.",),
        )
        proposal_claim = DecisionClaim(
            claim_id="sales-count",
            statement="The sales query returned a count of 2.",
            evidence_ids=(evidence_id,),
            kind=ClaimKind.FACT,
        )
        decision_result = service.decide(
            question="count rows in sales",
            evidence_id=evidence_id,
            decision=proposal.model_dump(mode="json"),
            claims=[proposal_claim.model_dump(mode="json")],
        )
        trace_payload = cast(dict[str, object], decision_result["trace"])
        trace_id = str(trace_payload["trace_id"])
        assert service.get_trace(trace_id) is not None
        assert service.verify_traces().valid
        service.close()
        assert history_store.list(limit=1)[0].question == "count rows in sales"
    finally:
        history_store.close()
        source_backend.close()

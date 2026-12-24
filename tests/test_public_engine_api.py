from __future__ import annotations

import asyncio
import subprocess
import sys
from pathlib import Path

import duckdb
import pytest

from d2d import (
    Alternative,
    AuthorizationError,
    ClaimKind,
    Confidence,
    Decision,
    DecisionClaim,
    Engine,
    EngineCapability,
    EngineClosedError,
    EngineConfig,
    ExecutionBudget,
    ExecutionContext,
    HumanProposalRequest,
    QueryRequest,
    QueryResult,
    ResourceLimitError,
    UnsupportedBackendError,
)
from d2d.runtime_services import NoOpEventSink


def create_catalog(path: Path) -> None:
    with duckdb.connect(str(path)) as connection:
        connection.execute("CREATE TABLE sales (amount DOUBLE)")
        connection.execute("INSERT INTO sales VALUES (10.0), (20.0)")


def full_context() -> ExecutionContext:
    return ExecutionContext(
        subject_id="test-user",
        tenant_id="local",
        capabilities=frozenset(EngineCapability),
    )


def open_engine(tmp_path: Path) -> Engine:
    catalog = tmp_path / "analytics.duckdb"
    create_catalog(catalog)
    return Engine.open(
        EngineConfig(
            catalog_path=str(catalog),
            evidence_path=str(tmp_path / "evidence.sqlite"),
            history_path=str(tmp_path / "history.sqlite"),
            trace_path=str(tmp_path / "traces.sqlite"),
        )
    )


def test_importing_public_package_does_not_load_host_or_provider_integrations() -> None:
    script = (
        "import sys; import d2d; import d2d.testing.conformance; "
        "assert 'd2d.application' not in sys.modules; "
        "assert 'fastapi' not in sys.modules; "
        "assert 'ollama' not in sys.modules; assert 'duckdb' not in sys.modules; "
        "assert hasattr(d2d, 'Engine')"
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        check=False,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr


def test_public_engine_query_evidence_and_trace_verification(tmp_path: Path) -> None:
    engine = open_engine(tmp_path)
    context = full_context()
    try:
        result = engine.query(QueryRequest("count rows in sales"), context=context)
        assert result.question == "count rows in sales"
        assert result.columns
        assert result.rows == ((2,),)
        assert result.evidence_id
        assert result.evidence_sequence == 1
        assert len(result.schema_fingerprint) == 64
        assert result.planner_reference
        assert result.created_at.tzinfo is not None
        metrics = engine.runtime_metrics(context=context)
        assert metrics["tenant_id"] == "local"
        assert metrics["requests"]["total_requests"] == 1
        assert metrics["requests"]["completed_requests"] == 1
        assert metrics["requests"]["active_requests"] == 0
        assert metrics["requests"]["query_duration_ms"]["count"] == 1
        assert "process" not in metrics

        evidence = engine.get_evidence(result.evidence_id, context=context)
        assert evidence is not None
        assert evidence.evidence_id == result.evidence_id
        assert evidence.row_count == 1

        evidence_report = engine.verify_evidence(context=context)
        assert evidence_report.valid is True
        assert evidence_report.records_checked == 1

        proposal = HumanProposalRequest(
            question=result.question,
            evidence_id=result.evidence_id,
            decision=Decision(
                action="Review current sales",
                rationale="Use the observed sales baseline for manual review.",
                evidence_ids=(result.evidence_id,),
                confidence=Confidence.MEDIUM,
                alternatives=(
                    Alternative(
                        action="Keep the current approach",
                        trade_off="Could miss a change in demand.",
                    ),
                ),
                reversal_conditions=(
                    "Reconsider when the next observed sales result differs.",
                ),
            ),
            claims=(
                DecisionClaim(
                    claim_id="sales-count",
                    statement="The sales query returned a count of 2.",
                    evidence_ids=(result.evidence_id,),
                    kind=ClaimKind.FACT,
                ),
            ),
        )
        trace = engine.submit_human_proposal(proposal, context=context)
        assert trace.trace_id
        assert engine.get_trace(trace.trace_id, context=context) == trace
        trace_report = engine.verify_traces(context=context)
        assert trace_report.valid is True
        assert trace_report.records_checked == 1
        assert trace_report.evidence_checked == 1
    finally:
        engine.close()


def test_public_engine_async_query(tmp_path: Path) -> None:
    engine = open_engine(tmp_path)

    async def execute() -> QueryResult:
        return await engine.aquery(
            QueryRequest("count rows in sales"), context=full_context()
        )

    try:
        result = asyncio.run(execute())
        assert result.rows == ((2,),)
    finally:
        engine.close()


def test_sync_query_rejects_an_existing_event_loop(tmp_path: Path) -> None:
    engine = open_engine(tmp_path)

    async def execute() -> None:
        engine.query(QueryRequest("count rows in sales"), context=full_context())

    try:
        with pytest.raises(RuntimeError, match="use await Engine.aquery"):
            asyncio.run(execute())
    finally:
        engine.close()


def test_public_engine_enforces_capabilities_and_closed_state(tmp_path: Path) -> None:
    engine = open_engine(tmp_path)
    no_query = ExecutionContext(
        subject_id="test-user",
        tenant_id="local",
        capabilities=frozenset({EngineCapability.EVIDENCE_READ})
    )
    try:
        with pytest.raises(AuthorizationError, match="query:execute"):
            engine.query(QueryRequest("count rows in sales"), context=no_query)
    finally:
        engine.close()

    engine.close()
    with pytest.raises(EngineClosedError, match="Engine is closed"):
        engine.verify_evidence(context=full_context())


def test_engine_rejects_unsupported_backends(tmp_path: Path) -> None:
    with pytest.raises(UnsupportedBackendError, match="only the local DuckDB"):
        EngineConfig(catalog_path=str(tmp_path / "analytics.duckdb"), backend="postgres")  # type: ignore[arg-type]


def test_documented_python_quickstart_runs_as_an_external_consumer(tmp_path: Path) -> None:
    script = Path(__file__).parents[1] / "examples" / "python" / "quickstart.py"
    catalog = tmp_path / "quickstart.duckdb"
    result = subprocess.run(
        [sys.executable, str(script), "--catalog", str(catalog)],
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    import json

    payload = json.loads(result.stdout)
    assert payload["rows"] == [[2]]
    assert payload["evidence_found"] is True
    assert payload["evidence_valid"] is True
    assert payload["trace_journal_valid"] is True


def test_default_journals_are_namespaced_to_each_catalog(tmp_path: Path) -> None:
    catalog = tmp_path / "regional-sales.duckdb"
    create_catalog(catalog)
    engine = Engine.open(EngineConfig(catalog_path=str(catalog)))
    engine.close()

    assert (tmp_path / "regional-sales.evidence.sqlite").is_file()
    assert (tmp_path / "regional-sales.history.sqlite").is_file()
    assert (tmp_path / "regional-sales.traces.sqlite").is_file()


def test_execution_context_requires_host_subject_tenant_and_known_capabilities() -> None:
    with pytest.raises(ValueError, match="subject_id"):
        ExecutionContext(subject_id=" ", tenant_id="local", capabilities=frozenset())
    with pytest.raises(ValueError, match="unsupported"):
        ExecutionContext(
            subject_id="user-1",
            tenant_id="local",
            capabilities=frozenset({"admin:all"}),
        )


def test_engine_rejects_mismatched_tenant_forged_and_over_budget_contexts(
    tmp_path: Path,
) -> None:
    engine = open_engine(tmp_path)
    try:
        own_context = full_context()
        result = engine.query(QueryRequest("count rows in sales"), context=own_context)
        assert engine.get_evidence(result.evidence_id, context=own_context) is not None

        wrong_tenant = ExecutionContext(
            subject_id="user-1",
            tenant_id="another-tenant",
            capabilities=frozenset(EngineCapability),
        )
        with pytest.raises(AuthorizationError, match="tenant"):
            engine.query(QueryRequest("count rows in sales"), context=wrong_tenant)
        with pytest.raises(AuthorizationError, match="tenant"):
            engine.get_evidence(result.evidence_id, context=wrong_tenant)
        with pytest.raises(AuthorizationError, match="tenant"):
            engine.verify_evidence(context=wrong_tenant)
        with pytest.raises(AuthorizationError, match="tenant"):
            engine.history(context=wrong_tenant)
        with pytest.raises(AuthorizationError, match="tenant"):
            engine.list_traces(context=wrong_tenant)
        with pytest.raises(AuthorizationError, match="tenant"):
            engine.get_trace("trace-from-local-tenant", context=wrong_tenant)
        with pytest.raises(AuthorizationError, match="tenant"):
            engine.verify_traces(context=wrong_tenant)
        with pytest.raises(AuthorizationError, match="tenant"):
            engine.schema(context=wrong_tenant)
        with pytest.raises(AuthorizationError, match="tenant"):
            engine.readiness(context=wrong_tenant)
        with pytest.raises(AuthorizationError, match="tenant"):
            engine.runtime_metrics(context=wrong_tenant)

        proposal = HumanProposalRequest(
            question=result.question,
            evidence_id=result.evidence_id,
            decision=Decision(
                action="Review current sales",
                rationale="Use the observed sales baseline for manual review.",
                evidence_ids=(result.evidence_id,),
                confidence=Confidence.MEDIUM,
                alternatives=(
                    Alternative(
                        action="Keep the current approach",
                        trade_off="Could miss a change in demand.",
                    ),
                ),
                reversal_conditions=(
                    "Reconsider when the next observed sales result differs.",
                ),
            ),
            claims=(
                DecisionClaim(
                    claim_id="sales-count",
                    statement="The sales query returned a count of 2.",
                    evidence_ids=(result.evidence_id,),
                    kind=ClaimKind.FACT,
                ),
            ),
        )
        with pytest.raises(AuthorizationError, match="tenant"):
            engine.submit_human_proposal(proposal, context=wrong_tenant)
        with pytest.raises(AuthorizationError, match="host-constructed"):
            engine.query(QueryRequest("count rows in sales"), context=object())  # type: ignore[arg-type]
        with pytest.raises(AuthorizationError, match="host-constructed"):
            engine.query(QueryRequest("count rows in sales"), context=None)  # type: ignore[arg-type]
        excessive = ExecutionContext(
            subject_id="user-1",
            tenant_id="local",
            capabilities=frozenset(EngineCapability),
            budget=ExecutionBudget(max_rows=1_001),
        )
        with pytest.raises(AuthorizationError, match="budget"):
            engine.query(QueryRequest("count rows in sales"), context=excessive)

        audit = engine.authorization_audit_journal
        assert audit is not None
        records = audit.records()
        assert any(
            item.event.decision == "allow"
            and item.event.subject_id == own_context.subject_id
            and item.event.reason_code == "capability_granted"
            for item in records
        )
        assert any(
            item.event.decision == "deny"
            and item.event.presented_tenant_id == "another-tenant"
            and item.event.reason_code == "tenant_mismatch"
            for item in records
        )
        assert any(
            item.event.decision == "deny"
            and item.event.reason_code == "context_untrusted"
            and item.event.subject_id is None
            for item in records
        )
        assert audit.verify().valid
    finally:
        engine.close()


def test_output_budget_fails_before_evidence_persistence(tmp_path: Path) -> None:
    engine = open_engine(tmp_path)
    context = ExecutionContext(
        subject_id="budget-user",
        tenant_id="local",
        capabilities=frozenset({
            EngineCapability.QUERY_EXECUTE,
            EngineCapability.EVIDENCE_VERIFY,
            EngineCapability.SERVICE_READ,
        }),
        budget=ExecutionBudget(max_output_bytes=1),
    )
    try:
        with pytest.raises(ResourceLimitError, match="execution budget"):
            engine.query(QueryRequest("count rows in sales"), context=context)
        report = engine.verify_evidence(context=context)
        assert report.valid
        assert report.records_checked == 0
        metrics = engine.runtime_metrics(context=context)
        assert metrics["requests"]["total_requests"] == 1
        assert metrics["requests"]["budget_denials"] == 1
        assert metrics["requests"]["failed_requests"] == 1
    finally:
        engine.close()


def test_per_subject_concurrency_budget_is_enforced() -> None:
    class BlockingService:
        def __init__(self) -> None:
            self.started = asyncio.Event()
            self.release = asyncio.Event()

        async def query(
            self,
            question: str,
            *,
            max_rows: int,
            max_output_bytes: int,
            max_execution_seconds: float,
        ) -> dict[str, object]:
            self.started.set()
            await self.release.wait()
            return {
                "question": question,
                "columns": ["count"],
                "rows": [[2]],
                "truncated": False,
                "evidence_id": "evidence-1",
                "evidence_sequence": 1,
                "schema_fingerprint": "a" * 64,
                "planner_reference": "fake@1",
                "prompt_sha256": None,
                "created_at": "2026-12-03T00:00:00+00:00",
            }

        def close(self) -> None:
            return None

    async def exercise() -> None:
        service = BlockingService()
        engine = Engine(
            service,  # type: ignore[arg-type]
            tenant_id="local",
            max_budget=ExecutionBudget(max_concurrent_requests=1),
            event_sink=NoOpEventSink(),
        )
        context = ExecutionContext(
            subject_id="same-user",
            tenant_id="local",
            capabilities=frozenset({EngineCapability.QUERY_EXECUTE, EngineCapability.SERVICE_READ}),
        )
        first = asyncio.create_task(
            engine.aquery(QueryRequest("count rows in sales"), context=context)
        )
        await service.started.wait()
        with pytest.raises(ResourceLimitError, match="concurrency"):
            await engine.aquery(QueryRequest("count rows in sales"), context=context)
        service.release.set()
        result = await first
        assert result.rows == ((2,),)
        metrics = engine.runtime_metrics(context=context)
        assert metrics["requests"]["total_requests"] == 2
        assert metrics["requests"]["completed_requests"] == 1
        assert metrics["requests"]["budget_denials"] == 1
        assert metrics["requests"]["active_requests"] == 0
        engine.close()

    asyncio.run(exercise())

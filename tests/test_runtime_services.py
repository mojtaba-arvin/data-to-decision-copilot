from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from d2d.core.contracts import ClaimKind, Confidence, Decision, DecisionClaim
from d2d.core.decision_trace import create_decision_trace
from d2d.core.evidence import create_execution_evidence
from d2d.protocols import QueryExecutionResult
from d2d.runtime_services import NoOpEventSink, SystemClock


@dataclass(frozen=True)
class FakeClock:
    instant: datetime

    def now(self) -> datetime:
        return self.instant


@dataclass(frozen=True)
class FakeResult:
    columns: tuple[str, ...] = ("value",)
    rows: tuple[tuple[object, ...], ...] = ((7,),)
    captured_rows: int = 1
    output_bytes: int = 1
    truncated: bool = False


class FakeEvidenceStore:
    def __init__(self, evidence: object) -> None:
        self.evidence = evidence

    def verify(self) -> object:
        return type("Verification", (), {"valid": True, "error": None})()

    def get(self, evidence_id: str) -> object | None:
        return self.evidence if getattr(self.evidence, "evidence_id") == evidence_id else None


def test_system_clock_is_timezone_aware_utc() -> None:
    value = SystemClock().now()
    assert value.tzinfo is not None
    assert value.utcoffset() == UTC.utcoffset(value)


def test_fake_clock_controls_evidence_and_trace_timestamps() -> None:
    instant = datetime(2026, 12, 3, 9, 0, tzinfo=UTC)
    clock = FakeClock(instant)
    evidence = create_execution_evidence(
        sql="SELECT 7",
        dialect="duckdb",
        result=FakeResult(),
        source_id="fixture",
        schema_fingerprint="a" * 64,
        execution_ms=1.0,
        clock=clock,
    )
    assert evidence.executed_at == instant
    decision = Decision(
        action="retain",
        rationale="The measured value is 7.",
        evidence_ids=(evidence.evidence_id,),
        confidence=Confidence.LOW,
    )
    claim = DecisionClaim(
        claim_id="claim-1",
        statement="The measured value is 7.",
        evidence_ids=(evidence.evidence_id,),
        kind=ClaimKind.FACT,
    )
    trace = create_decision_trace(
        question="What was measured?",
        decision=decision,
        claims=(claim,),
        planner_version="planner@1",
        policy_version="policy@1",
        evidence_store=FakeEvidenceStore(evidence),  # type: ignore[arg-type]
        clock=clock,
    )
    assert trace.created_at == instant


def test_noop_event_sink_accepts_events_without_side_effects() -> None:
    NoOpEventSink().emit(
        "evidence_persistence_failed",
        component="evidence_store",
        error=RuntimeError("private message must not be serialized"),
    )

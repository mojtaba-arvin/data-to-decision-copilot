import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest

from d2d.core.contracts import Confidence, Decision, DecisionClaim
from d2d.core.decision_review_store import SQLiteDecisionReviewStore
from d2d.core.decision_trace import create_decision_trace
from d2d.core.decision_trace_store import SQLiteDecisionTraceStore
from d2d.core.evidence import create_execution_evidence
from d2d.core.evidence_store import SQLiteEvidenceStore
from d2d.core.sql_executor import QueryResult
from d2d.host.auth import AuthenticatedSession, LocalUser
from d2d.host.decision_review import record_decision_review


class FixedClock:
    def __init__(self, value: datetime) -> None:
        self.value = value

    def now(self) -> datetime:
        return self.value


def make_stores(tmp_path: Path):
    evidence_store = SQLiteEvidenceStore(tmp_path / "evidence.sqlite")
    evidence = create_execution_evidence(
        sql="SELECT 3 AS total",
        dialect="duckdb",
        result=QueryResult(
            columns=("total",), rows=((3,),), captured_rows=1,
            output_bytes=8, truncated=False,
        ),
        source_id="warehouse",
        schema_fingerprint="a" * 64,
        execution_ms=1.0,
    )
    evidence_store.append(evidence)
    decision = Decision(
        action="Review the result",
        rationale="The observed total requires human review.",
        evidence_ids=(evidence.evidence_id,),
        confidence=Confidence.MEDIUM,
    )
    claim = DecisionClaim(
        claim_id="claim-total",
        statement="The observed total is three.",
        evidence_ids=(evidence.evidence_id,),
    )
    trace = create_decision_trace(
        question="What should be reviewed?",
        decision=decision,
        claims=(claim,),
        planner_version="planner-1",
        policy_version="policy-1",
        evidence_store=evidence_store,
    )
    trace_store = SQLiteDecisionTraceStore(tmp_path / "traces.sqlite")
    trace_store.append(trace)
    review_store = SQLiteDecisionReviewStore(tmp_path / "traces.sqlite", tenant_id="tenant-blue")
    return trace, trace_store, review_store


def make_session(*, roles: tuple[str, ...] = ("admin",), active: bool = True,
                 expires_at: int | None = None) -> AuthenticatedSession:
    now = datetime.now(UTC)
    user = LocalUser(
        user_id="host-user-17",
        username="reviewer",
        tenant_id="tenant-blue",
        roles=roles,
        active=active,
        created_at=int(now.timestamp()) - 100,
        updated_at=int(now.timestamp()) - 10,
    )
    return AuthenticatedSession(
        user=user,
        expires_at=expires_at if expires_at is not None else int(now.timestamp()) + 3600,
    )


def test_review_uses_authenticated_host_identity_and_keeps_history(tmp_path: Path):
    trace, trace_store, review_store = make_stores(tmp_path)
    now = datetime.now(UTC)
    event = record_decision_review(
        session=make_session(),
        trace_id=trace.trace_id,
        status="approved",
        review_store=review_store,
        trace_store=trace_store,
        comment="Reviewed against the attached evidence.",
        re_evaluation_conditions=("Re-review when the source snapshot changes.",),
        clock=FixedClock(now),
    )

    assert event.trace_id == trace.trace_id
    assert event.tenant_id == "tenant-blue"
    assert event.reviewer_id == "host-user-17"
    assert event.status == "approved"
    assert review_store.current_status(trace.trace_id) == "approved"
    assert review_store.list_for_trace(trace.trace_id) == (event,)
    assert review_store.verify().valid
    assert trace_store.get(trace.trace_id) == trace
    assert SQLiteDecisionTraceStore(trace_store.path).get(trace.trace_id) == trace
    backup_path = tmp_path / "trace-review-backup.sqlite"
    trace_store.backup(backup_path)
    restored_reviews = SQLiteDecisionReviewStore(backup_path, tenant_id="tenant-blue")
    assert restored_reviews.list_for_trace(trace.trace_id) == (event,)


def test_review_rejects_non_admin_or_inactive_or_expired_session(tmp_path: Path):
    trace, trace_store, review_store = make_stores(tmp_path)
    now = datetime.now(UTC)
    clock = FixedClock(now)

    with pytest.raises(PermissionError, match="role cannot review"):
        record_decision_review(
            session=make_session(roles=("analyst",)), trace_id=trace.trace_id,
            status="approved", review_store=review_store, trace_store=trace_store,
            clock=clock,
        )
    with pytest.raises(PermissionError, match="active authenticated session"):
        record_decision_review(
            session=make_session(active=False), trace_id=trace.trace_id,
            status="approved", review_store=review_store, trace_store=trace_store,
            clock=clock,
        )
    with pytest.raises(PermissionError, match="active authenticated session"):
        record_decision_review(
            session=make_session(expires_at=int(now.timestamp()) - 1),
            trace_id=trace.trace_id, status="approved",
            review_store=review_store, trace_store=trace_store, clock=clock,
        )
    assert review_store.verify().events_checked == 0


def test_review_rejects_trace_outside_current_tenant_store(tmp_path: Path):
    _, trace_store, review_store = make_stores(tmp_path)
    with pytest.raises(ValueError, match="does not exist"):
        record_decision_review(
            session=make_session(), trace_id="not-in-tenant-store",
            status="approved", review_store=review_store,
            trace_store=trace_store,
        )


def test_review_history_is_append_only_and_detects_tampering(tmp_path: Path):
    trace, _, store = make_stores(tmp_path)
    now = datetime.now(UTC)
    with pytest.raises(PermissionError, match="tenant does not match"):
        store.append(
            trace_id=trace.trace_id, tenant_id="tenant-red", reviewer_id="host-user-17",
            status="needs_changes", created_at=now,
        )
    event = store.append(
        trace_id=trace.trace_id, tenant_id="tenant-blue", reviewer_id="host-user-17",
        status="needs_changes", created_at=now,
    )
    with sqlite3.connect(store.path) as connection:
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            connection.execute(
                "UPDATE decision_review_events SET payload = payload WHERE event_id = ?",
                (event.event_id,),
            )
        connection.commit()
    assert store.verify().valid

    with sqlite3.connect(store.path) as connection:
        connection.execute("DROP TRIGGER decision_review_no_update")
        connection.execute(
            "UPDATE decision_review_events SET payload = replace(payload, 'needs_changes', 'rejected')"
        )
        connection.commit()
    report = store.verify()
    assert not report.valid
    assert "digest mismatch" in (report.error or "")


def test_review_store_rejects_a_standalone_database(tmp_path: Path):
    with pytest.raises(RuntimeError, match="must share an initialized decision trace database"):
        SQLiteDecisionReviewStore(tmp_path / "reviews.sqlite", tenant_id="tenant-blue")

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

import d2d.core.retention_execution as retention_execution
from d2d.core.retention_anchors import RetentionAnchorHead
from d2d.core.retention_audit import (
    RetentionAnchorIdentity,
    RetentionDeletionIntent,
    RetentionSegmentRef,
)
from d2d.core.retention_policy import (
    RETENTION_POLICY_SCHEMA_VERSION,
    RetentionCandidate,
    RetentionCopyEvidence,
    RetentionPolicy,
    prepare_retention_deletion_intent,
    retention_candidate_plan_sha256,
)


def _policy(**overrides: object) -> RetentionPolicy:
    document: dict[str, object] = {
        "schema_version": RETENTION_POLICY_SCHEMA_VERSION,
        "policy_id": "policy-v1",
        "revision": 1,
        "minimum_age_seconds": 86_400,
        "minimum_verified_copies": 2,
        "verification_max_age_seconds": 3_600,
        "require_distinct_failure_domains": True,
        "automatic_deletion_enabled": True,
        "legal_hold_pair_ids": [],
    }
    document.update(overrides)
    return RetentionPolicy.from_document(document)


def _segments() -> tuple[RetentionSegmentRef, ...]:
    return (
        RetentionSegmentRef(
            kind="evidence",
            segment_id="evidence-1",
            sha256="1" * 64,
            sequence_start=1,
            sequence_end=2,
        ),
        RetentionSegmentRef(
            kind="decision_trace",
            segment_id="trace-1",
            sha256="2" * 64,
            sequence_start=1,
            sequence_end=2,
        ),
    )


def _candidate(now: datetime) -> RetentionCandidate:
    verified_at = (now - timedelta(minutes=5)).isoformat()
    return RetentionCandidate(
        pair_id="pair-001",
        created_at_utc=(now - timedelta(days=2)).isoformat(),
        evidence_segment_ids=("evidence-1",),
        decision_trace_segment_ids=("trace-1",),
        anchor_verified=True,
        dependencies_verified=True,
        legal_hold=False,
        surviving_copies=(
            RetentionCopyEvidence(
                copy_id="copy-a",
                failure_domain="host-a",
                verification_evidence_sha256="a" * 64,
                verified_at_utc=verified_at,
            ),
            RetentionCopyEvidence(
                copy_id="copy-b",
                failure_domain="host-b",
                verification_evidence_sha256="b" * 64,
                verified_at_utc=verified_at,
            ),
        ),
    )


def _anchor(
    *,
    anchor_id: str,
    generation: int,
    sha256: str,
    previous_sha256: str | None,
    evidence_sha256: str,
) -> SimpleNamespace:
    return SimpleNamespace(
        anchor_id=anchor_id,
        generation=generation,
        sha256=sha256,
        document={
            "previous_anchor_sha256": previous_sha256,
            "verification_evidence_sha256": evidence_sha256,
        },
    )


def _identity(anchor: SimpleNamespace) -> RetentionAnchorIdentity:
    return RetentionAnchorIdentity(
        anchor_id=anchor.anchor_id,
        generation=anchor.generation,
        sha256=anchor.sha256,
        previous_anchor_sha256=anchor.document["previous_anchor_sha256"],
        verification_evidence_sha256=anchor.document["verification_evidence_sha256"],
    )


class _HeadGuard:
    def __init__(self, head: RetentionAnchorHead) -> None:
        self.head = head

    def read_head(self) -> RetentionAnchorHead:
        return self.head

    def compare_and_swap(
        self,
        expected: RetentionAnchorHead,
        replacement: RetentionAnchorHead,
    ) -> bool:
        if self.head != expected:
            return False
        self.head = replacement
        return True


class _Journal:
    def verify(self) -> SimpleNamespace:
        return SimpleNamespace(valid=True)

    def pending_intents(self) -> tuple[RetentionDeletionIntent, ...]:
        return ()

    def has_event(self, _deletion_id: str, _event_type: str) -> bool:
        return False


def _fixed(value: Any) -> Any:
    def replacement(*_args: Any, **_kwargs: Any) -> Any:
        return value

    return replacement


def _coordinator(
    policy: RetentionPolicy,
    tmp_path: Path,
    *,
    head_guard: _HeadGuard | None = None,
    journal: _Journal | None = None,
) -> retention_execution.LocalRetentionExecutionCoordinator:
    trust_directory = tmp_path / "trust"
    evidence_directory = tmp_path / "copy-evidence"
    trust_directory.mkdir(exist_ok=True)
    evidence_directory.mkdir(exist_ok=True)
    registry_path = tmp_path / "copy-registry.json"
    registry_path.write_text("{}", encoding="utf-8")
    return retention_execution.LocalRetentionExecutionCoordinator(
        policy=policy,
        copy_registry_path=registry_path,
        copy_evidence_directory=evidence_directory,
        trust_directory=trust_directory,
        trust_store=cast(Any, object()),
        provider=cast(Any, object()),
        head_guard=cast(Any, head_guard or _HeadGuard(RetentionAnchorHead(1, "a" * 64))),
        journal=cast(Any, journal or _Journal()),
        signing_key_id="test-key",
    )


def test_preview_binds_candidate_to_current_and_next_anchor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime(2026, 12, 16, 3, 30, tzinfo=UTC)
    policy = _policy()
    candidate = _candidate(now)
    current_anchor = _anchor(
        anchor_id="anchor-1",
        generation=1,
        sha256="a" * 64,
        previous_sha256=None,
        evidence_sha256="b" * 64,
    )
    next_anchor = _anchor(
        anchor_id="anchor-2",
        generation=2,
        sha256="c" * 64,
        previous_sha256="a" * 64,
        evidence_sha256="d" * 64,
    )
    current_identity = _identity(current_anchor)
    segments = _segments()
    archive_root = tmp_path / "primary"
    archive_root.mkdir()
    review = SimpleNamespace(
        blockers=(),
        candidate=candidate,
        assessment=SimpleNamespace(deletion_permitted=True),
        current_anchor=current_identity,
        segments=segments,
        primary_archive_root=archive_root,
        segment_files=(
            ("evidence-1", (archive_root / "evidence-1.sqlite", archive_root / "evidence-1.manifest.json")),
            ("trace-1", (archive_root / "trace-1.sqlite", archive_root / "trace-1.manifest.json")),
        ),
    )
    monkeypatch.setattr(
        retention_execution, "load_current_retention_anchor", _fixed(current_anchor)
    )
    monkeypatch.setattr(
        retention_execution, "review_oldest_retention_candidate", _fixed(review)
    )
    monkeypatch.setattr(
        retention_execution, "build_next_retention_anchor", _fixed(next_anchor)
    )
    monkeypatch.setattr(
        retention_execution, "retention_candidate_plan_sha256", _fixed("f" * 64)
    )
    coordinator = _coordinator(
        policy,
        tmp_path,
        head_guard=_HeadGuard(RetentionAnchorHead(1, "a" * 64)),
    )

    plan = coordinator.preview(
        plan_expires_at_utc=(now + timedelta(hours=1)).isoformat(),
        now_utc=now,
    )

    assert plan.current_identity == current_identity
    assert plan.next_identity == _identity(next_anchor)
    assert plan.plan_sha256 == "f" * 64
    assert plan.review is review


def test_preview_surfaces_pre_anchor_reconciliation_blocker(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime(2026, 12, 16, 3, 30, tzinfo=UTC)
    policy = _policy()
    current_anchor = _anchor(
        anchor_id="anchor-1",
        generation=1,
        sha256="a" * 64,
        previous_sha256=None,
        evidence_sha256="b" * 64,
    )
    monkeypatch.setattr(
        retention_execution, "load_current_retention_anchor", _fixed(current_anchor)
    )
    monkeypatch.setattr(
        retention_execution,
        "review_oldest_retention_candidate",
        _fixed(SimpleNamespace(blockers=("pre_anchor_segments_require_intent_recovery",))),
    )
    coordinator = _coordinator(
        policy,
        tmp_path,
        head_guard=_HeadGuard(RetentionAnchorHead(1, "a" * 64)),
    )

    with pytest.raises(retention_execution.RetentionExecutionBlocked) as exc_info:
        coordinator.preview(
            plan_expires_at_utc=(now + timedelta(hours=1)).isoformat(),
            now_utc=now,
        )

    assert exc_info.value.code == "retention_review_blocked"
    assert exc_info.value.blockers == ("pre_anchor_segments_require_intent_recovery",)


def test_execute_publishes_and_reads_back_anchor_before_executor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime(2026, 12, 16, 3, 30, tzinfo=UTC)
    policy = _policy()
    candidate = _candidate(now)
    segments = _segments()
    current_anchor = _anchor(
        anchor_id="anchor-1",
        generation=1,
        sha256="a" * 64,
        previous_sha256=None,
        evidence_sha256="b" * 64,
    )
    next_anchor = _anchor(
        anchor_id="anchor-2",
        generation=2,
        sha256="c" * 64,
        previous_sha256="a" * 64,
        evidence_sha256="d" * 64,
    )
    archive_root = tmp_path / "primary"
    archive_root.mkdir()
    review = SimpleNamespace(
        candidate=candidate,
        assessment=SimpleNamespace(deletion_permitted=True),
        segments=segments,
        primary_archive_root=archive_root,
        segment_files=(
            ("evidence-1", (archive_root / "evidence-1.sqlite", archive_root / "evidence-1.manifest.json")),
            ("trace-1", (archive_root / "trace-1.sqlite", archive_root / "trace-1.manifest.json")),
        ),
    )
    current_identity = _identity(current_anchor)
    next_identity = _identity(next_anchor)
    plan = retention_execution.RetentionExecutionPlan(
        review=cast(Any, review),
        current_anchor=cast(Any, current_anchor),
        next_anchor=cast(Any, next_anchor),
        current_identity=current_identity,
        next_identity=next_identity,
        plan_expires_at_utc=(now + timedelta(hours=1)).isoformat(),
        plan_sha256="f" * 64,
    )
    head_guard = _HeadGuard(RetentionAnchorHead(1, "a" * 64))
    coordinator = _coordinator(policy, tmp_path, head_guard=head_guard)
    events: list[str] = []
    intent = SimpleNamespace(
        deletion_id="delete-001",
        segments=segments,
        next_anchor=next_identity,
    )
    result = SimpleNamespace(already_completed=False)

    def fake_prepare(*_args: Any, **_kwargs: Any) -> SimpleNamespace:
        events.append("prepare")
        return intent

    def fake_publish(*_args: Any, **_kwargs: Any) -> None:
        events.append("publish")
        head_guard.head = RetentionAnchorHead(2, "c" * 64)

    class FakeExecutor:
        def __init__(self, **_kwargs: Any) -> None:
            events.append("executor_constructed")

        def execute(
            self,
            _policy: RetentionPolicy,
            _candidate: RetentionCandidate,
            _intent: Any,
            *,
            now_utc: datetime,
        ) -> SimpleNamespace:
            assert now_utc == now
            events.append("delete")
            return result

    monkeypatch.setattr(
        retention_execution, "retention_candidate_plan_sha256", _fixed("f" * 64)
    )
    monkeypatch.setattr(
        retention_execution,
        "prepare_retention_deletion_intent",
        cast(Any, fake_prepare),
    )
    monkeypatch.setattr(
        retention_execution,
        "load_archive_copy_entries",
        _fixed((SimpleNamespace(archive_root=archive_root),)),
    )
    monkeypatch.setattr(
        retention_execution,
        "sign_retention_anchor",
        _fixed(SimpleNamespace(to_bytes=lambda: b"signed-anchor")),
    )
    monkeypatch.setattr(retention_execution, "publish_retention_anchor", fake_publish)
    monkeypatch.setattr(
        retention_execution, "load_current_retention_anchor", _fixed(next_anchor)
    )
    monkeypatch.setattr(
        retention_execution, "RetentionDeletionExecutor", cast(Any, FakeExecutor)
    )

    actual = coordinator.execute(
        plan,
        deletion_id="delete-001",
        actor="maintainer",
        approval_reference="approval-001",
        approved_plan_sha256="f" * 64,
        requested_at_utc=now.isoformat(),
        now_utc=now,
    )

    assert actual is result
    assert events.index("publish") < events.index("executor_constructed")
    assert events.count("prepare") == 2
    assert events[-1] == "delete"


def test_resume_without_intent_surfaces_anchor_reconciliation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime(2026, 12, 16, 3, 30, tzinfo=UTC)
    policy = _policy()
    current_anchor = _anchor(
        anchor_id="anchor-2",
        generation=2,
        sha256="c" * 64,
        previous_sha256="a" * 64,
        evidence_sha256="d" * 64,
    )
    monkeypatch.setattr(
        retention_execution, "load_current_retention_anchor", _fixed(current_anchor)
    )
    monkeypatch.setattr(
        retention_execution,
        "review_oldest_retention_candidate",
        _fixed(SimpleNamespace(blockers=("pre_anchor_segments_require_intent_recovery",))),
    )
    coordinator = _coordinator(
        policy,
        tmp_path,
        head_guard=_HeadGuard(RetentionAnchorHead(2, "c" * 64)),
    )

    with pytest.raises(retention_execution.RetentionExecutionBlocked) as exc_info:
        coordinator.resume_pending(now_utc=now)

    assert exc_info.value.code == "reconciliation_required"


def test_pending_candidate_rehydrates_from_signed_pair_snapshot(tmp_path: Path) -> None:
    now = datetime(2026, 12, 16, 3, 30, tzinfo=UTC)
    policy = _policy()
    candidate = _candidate(now)
    segments = _segments()
    current_identity = RetentionAnchorIdentity(
        anchor_id="anchor-1",
        generation=1,
        sha256="a" * 64,
        previous_anchor_sha256=None,
        verification_evidence_sha256="b" * 64,
    )
    next_identity = RetentionAnchorIdentity(
        anchor_id="anchor-2",
        generation=2,
        sha256="c" * 64,
        previous_anchor_sha256="a" * 64,
        verification_evidence_sha256="d" * 64,
    )
    expires = (now + timedelta(hours=1)).isoformat()
    plan_sha = retention_candidate_plan_sha256(
        policy,
        candidate,
        segments,
        expires,
        current_anchor=current_identity,
        next_anchor=next_identity,
    )
    intent = cast(
        RetentionDeletionIntent,
        prepare_retention_deletion_intent(
            policy,
            candidate,
            segments=segments,
        deletion_id="delete-001",
        actor="maintainer",
        approval_reference="approval-001",
        approved_plan_sha256=plan_sha,
        plan_expires_at_utc=expires,
        requested_at_utc=now.isoformat(),
        current_anchor=current_identity,
            next_anchor=next_identity,
            now_utc=now,
        ),
    )
    coordinator = _coordinator(policy, tmp_path)
    anchor_report = SimpleNamespace(
        previous_anchor_pair_created_at_utc=candidate.created_at_utc,
    )

    recovered = coordinator.candidate_from_intent(intent, anchor_report)

    assert recovered == candidate

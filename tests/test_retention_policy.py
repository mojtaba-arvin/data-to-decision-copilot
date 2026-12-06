from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from d2d.core.retention_audit import RetentionAnchorIdentity
from d2d.core.retention_policy import (
    RETENTION_POLICY_SCHEMA_VERSION,
    RetentionCandidate,
    RetentionCopyEvidence,
    RetentionPolicy,
    assess_retention_candidate,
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
        "automatic_deletion_enabled": False,
        "legal_hold_pair_ids": [],
    }
    document.update(overrides)
    return RetentionPolicy.from_document(document)


def _candidate(now: datetime, **overrides: object) -> RetentionCandidate:
    copies = (
        RetentionCopyEvidence(
            copy_id="copy-a",
            failure_domain="host-a",
            verification_evidence_sha256="a" * 64,
            verified_at_utc=(now - timedelta(minutes=5)).isoformat(),
        ),
        RetentionCopyEvidence(
            copy_id="copy-b",
            failure_domain="host-b",
            verification_evidence_sha256="b" * 64,
            verified_at_utc=(now - timedelta(minutes=10)).isoformat(),
        ),
    )
    values: dict[str, object] = {
        "pair_id": "pair-001",
        "created_at_utc": (now - timedelta(days=2)).isoformat(),
        "evidence_segment_ids": ("evidence-1",),
        "decision_trace_segment_ids": ("trace-1",),
        "anchor_verified": True,
        "dependencies_verified": True,
        "legal_hold": False,
        "surviving_copies": copies,
    }
    values.update(overrides)
    return RetentionCandidate(**values)  # type: ignore[arg-type]



def _anchor_pair() -> tuple[RetentionAnchorIdentity, RetentionAnchorIdentity]:
    current = RetentionAnchorIdentity(
        anchor_id="anchor-current", generation=3, sha256="1" * 64,
        previous_anchor_sha256="0" * 64, verification_evidence_sha256="2" * 64,
    )
    next_anchor = RetentionAnchorIdentity(
        anchor_id="anchor-next", generation=4, sha256="3" * 64,
        previous_anchor_sha256=current.sha256, verification_evidence_sha256="4" * 64,
    )
    return current, next_anchor


def test_policy_round_trips_canonically_and_hash_is_stable() -> None:
    policy = _policy()
    raw = json.dumps(policy.to_document(), sort_keys=True)
    restored = RetentionPolicy.from_json(raw)

    assert restored == policy
    assert restored.sha256 == policy.sha256


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("schema_version", True),
        ("revision", 0),
        ("minimum_age_seconds", -1),
        ("minimum_verified_copies", 1),
        ("verification_max_age_seconds", 0),
        ("require_distinct_failure_domains", "yes"),
        ("automatic_deletion_enabled", 1),
        ("legal_hold_pair_ids", ["pair-1", "pair-1"]),
    ],
)
def test_policy_rejects_malformed_or_unsafe_fields(field: str, value: object) -> None:
    document = _policy().to_document()
    document[field] = value

    with pytest.raises(ValueError):
        RetentionPolicy.from_document(document)


def test_policy_rejects_unknown_fields() -> None:
    document = _policy().to_document()
    document["delete_after_days"] = 30

    with pytest.raises(ValueError, match="unexpected"):
        RetentionPolicy.from_document(document)


def test_valid_candidate_is_reviewable_but_deletion_is_never_permitted() -> None:
    now = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
    result = assess_retention_candidate(_policy(), _candidate(now), now_utc=now)

    assert result.eligible_for_review is True
    assert result.deletion_permitted is False
    assert result.blockers == ()
    assert "destructive_execution_not_implemented" in result.execution_blockers
    assert "automatic_deletion_disabled" in result.execution_blockers
    assert "operator_approval_required" in result.execution_blockers
    assert "independent_guard_qualification_required" in result.execution_blockers


def test_candidate_is_blocked_by_anchor_dependency_and_legal_hold() -> None:
    now = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
    result = assess_retention_candidate(
        _policy(legal_hold_pair_ids=["pair-001"]),
        _candidate(
            now,
            anchor_verified=False,
            dependencies_verified=False,
        ),
        now_utc=now,
    )

    assert result.eligible_for_review is False
    assert result.blockers == (
        "trusted_anchor_unverified",
        "archive_dependencies_unverified",
        "legal_hold",
    )


def test_candidate_is_blocked_when_retention_age_has_not_elapsed() -> None:
    now = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
    candidate = _candidate(now, created_at_utc=(now - timedelta(hours=1)).isoformat())

    result = assess_retention_candidate(_policy(), candidate, now_utc=now)

    assert "minimum_retention_age_not_met" in result.blockers


def test_candidate_requires_fresh_independent_copies() -> None:
    now = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
    copies = (
        RetentionCopyEvidence(
            copy_id="copy-a",
            failure_domain="host-a",
            verification_evidence_sha256="a" * 64,
            verified_at_utc=(now - timedelta(hours=2)).isoformat(),
        ),
        RetentionCopyEvidence(
            copy_id="copy-b",
            failure_domain="host-b",
            verification_evidence_sha256="b" * 64,
            verified_at_utc=(now - timedelta(minutes=5)).isoformat(),
        ),
    )
    result = assess_retention_candidate(
        _policy(),
        _candidate(now, surviving_copies=copies),
        now_utc=now,
    )

    assert "stale_or_future_copy_verification" in result.blockers
    assert "insufficient_verified_copies" in result.blockers


def test_candidate_requires_distinct_failure_domains() -> None:
    now = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
    copies = (
        RetentionCopyEvidence(
            copy_id="copy-a",
            failure_domain="host-a",
            verification_evidence_sha256="a" * 64,
            verified_at_utc=(now - timedelta(minutes=5)).isoformat(),
        ),
        RetentionCopyEvidence(
            copy_id="copy-b",
            failure_domain="host-a",
            verification_evidence_sha256="b" * 64,
            verified_at_utc=(now - timedelta(minutes=10)).isoformat(),
        ),
    )
    result = assess_retention_candidate(
        _policy(),
        _candidate(now, surviving_copies=copies),
        now_utc=now,
    )

    assert "insufficient_failure_domains" in result.blockers


def test_candidate_rejects_naive_now_timestamp() -> None:
    with pytest.raises(ValueError, match="timezone-aware UTC"):
        assess_retention_candidate(
            _policy(),
            _candidate(datetime(2026, 12, 2, 12, 0, tzinfo=UTC)),
            now_utc=datetime(2026, 12, 2, 12, 0),
        )

def test_policy_json_rejects_duplicate_keys() -> None:
    with pytest.raises(ValueError, match="duplicate JSON key"):
        RetentionPolicy.from_json(
            '{"schema_version":1,"policy_id":"policy-a","policy_id":"policy-b"}'
        )


def test_policy_json_rejects_oversized_input() -> None:
    with pytest.raises(ValueError, match="64 KiB"):
        RetentionPolicy.from_json(" " * 65_537)


def test_deletion_is_never_permitted_even_when_policy_requests_it() -> None:
    now = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
    result = assess_retention_candidate(
        _policy(automatic_deletion_enabled=True),
        _candidate(now),
        now_utc=now,
    )

    assert result.eligible_for_review is True
    assert result.deletion_permitted is False
    assert "destructive_execution_not_implemented" in result.execution_blockers
    assert "independent_guard_qualification_required" in result.execution_blockers


def test_policy_constructor_rejects_unsafe_direct_values() -> None:
    with pytest.raises(ValueError, match="minimum_verified_copies"):
        RetentionPolicy(
            policy_id="policy-v1",
            revision=1,
            minimum_age_seconds=0,
            minimum_verified_copies=1,
            verification_max_age_seconds=60,
            require_distinct_failure_domains=True,
            automatic_deletion_enabled=False,
            legal_hold_pair_ids=frozenset(),
        )



def test_prepare_retention_intent_requires_eligible_candidate_and_exact_pair() -> None:
    from d2d.core.retention_audit import RetentionSegmentRef
    from d2d.core.retention_policy import prepare_retention_deletion_intent

    now = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
    candidate = _candidate(now)
    current_anchor, next_anchor = _anchor_pair()
    segments = (
        RetentionSegmentRef(
            kind="evidence", segment_id="evidence-1", sha256="c" * 64,
            sequence_start=1, sequence_end=10,
        ),
        RetentionSegmentRef(
            kind="decision_trace", segment_id="trace-1", sha256="d" * 64,
            sequence_start=1, sequence_end=5,
        ),
    )
    policy = _policy()
    plan_expires_at_utc = "2026-12-02T12:15:00Z"
    approved_plan_sha256 = retention_candidate_plan_sha256(
        policy, candidate, segments, plan_expires_at_utc,
        current_anchor=current_anchor, next_anchor=next_anchor,
    )
    intent = prepare_retention_deletion_intent(
        policy, candidate, deletion_id="delete-pair-001",
        actor="operator-01", approval_reference="change-approval-001",
        approved_plan_sha256=approved_plan_sha256,
        current_anchor=current_anchor, next_anchor=next_anchor,
        plan_expires_at_utc=plan_expires_at_utc,
        requested_at_utc="2026-12-02T12:00:00Z", segments=segments, now_utc=now,
    )
    assert intent.pair_id == candidate.pair_id
    assert intent.approval_reference == "change-approval-001"
    assert intent.current_anchor == current_anchor
    assert intent.next_anchor == next_anchor
    assert {item.copy_id for item in intent.surviving_copies} == {"copy-a", "copy-b"}

    with pytest.raises(ValueError, match="not eligible.*legal_hold"):
        prepare_retention_deletion_intent(
            _policy(), _candidate(now, legal_hold=True),
            deletion_id="delete-pair-002", actor="operator-01",
            approval_reference="change-approval-002",
            approved_plan_sha256=approved_plan_sha256,
            current_anchor=current_anchor, next_anchor=next_anchor,
            plan_expires_at_utc=plan_expires_at_utc,
            requested_at_utc="2026-12-02T12:00:00Z",
            segments=segments, now_utc=now,
        )

    wrong_pair = (segments[0], RetentionSegmentRef(
        kind="decision_trace", segment_id="trace-other", sha256="e" * 64,
        sequence_start=1, sequence_end=5,
    ))
    with pytest.raises(ValueError, match="complete candidate pair"):
        prepare_retention_deletion_intent(
            _policy(), candidate, deletion_id="delete-pair-003",
            actor="operator-01", approval_reference="change-approval-003",
            approved_plan_sha256=approved_plan_sha256,
            current_anchor=current_anchor, next_anchor=next_anchor,
            plan_expires_at_utc=plan_expires_at_utc,
            requested_at_utc="2026-12-02T12:00:00Z",
            segments=wrong_pair, now_utc=now,
        )

    with pytest.raises(ValueError, match="approval_reference"):
        prepare_retention_deletion_intent(
            _policy(), candidate, deletion_id="delete-pair-004",
            actor="operator-01", approval_reference="",
            approved_plan_sha256=approved_plan_sha256,
            current_anchor=current_anchor, next_anchor=next_anchor,
            plan_expires_at_utc=plan_expires_at_utc,
            requested_at_utc="2026-12-02T12:00:00Z",
            segments=segments, now_utc=now,
        )


def test_retention_approval_cannot_be_reused_after_policy_or_plan_changes() -> None:
    from d2d.core.retention_audit import RetentionSegmentRef
    from d2d.core.retention_policy import prepare_retention_deletion_intent

    now = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
    candidate = _candidate(now)
    current_anchor, next_anchor = _anchor_pair()
    segments = (
        RetentionSegmentRef(
            kind="evidence", segment_id="evidence-1", sha256="c" * 64,
            sequence_start=1, sequence_end=10,
        ),
        RetentionSegmentRef(
            kind="decision_trace", segment_id="trace-1", sha256="d" * 64,
            sequence_start=1, sequence_end=5,
        ),
    )
    approved_policy = _policy()
    plan_expires_at_utc = "2026-12-02T12:15:00Z"
    approved_digest = retention_candidate_plan_sha256(
        approved_policy, candidate, segments, plan_expires_at_utc,
        current_anchor=current_anchor, next_anchor=next_anchor,
    )

    with pytest.raises(ValueError, match="current retention plan digest"):
        prepare_retention_deletion_intent(
            _policy(revision=2), candidate,
            deletion_id="delete-stale-policy", actor="operator-01",
            approval_reference="change-approval-stale",
            approved_plan_sha256=approved_digest,
            current_anchor=current_anchor, next_anchor=next_anchor,
            plan_expires_at_utc=plan_expires_at_utc,
            requested_at_utc="2026-12-02T12:00:00Z",
            segments=segments, now_utc=now,
        )

    changed_next_anchor = RetentionAnchorIdentity(
        anchor_id="anchor-next-changed", generation=4, sha256="5" * 64,
        previous_anchor_sha256=current_anchor.sha256,
        verification_evidence_sha256="6" * 64,
    )
    with pytest.raises(ValueError, match="current retention plan digest"):
        prepare_retention_deletion_intent(
            approved_policy, candidate, deletion_id="delete-stale-anchor",
            actor="operator-01", approval_reference="change-approval-stale-anchor",
            approved_plan_sha256=approved_digest,
            current_anchor=current_anchor, next_anchor=changed_next_anchor,
            plan_expires_at_utc=plan_expires_at_utc,
            requested_at_utc="2026-12-02T12:00:00Z",
            segments=segments, now_utc=now,
        )

    changed_segments = (
        segments[0],
        RetentionSegmentRef(
            kind="decision_trace", segment_id="trace-1", sha256="e" * 64,
            sequence_start=1, sequence_end=5,
        ),
    )
    with pytest.raises(ValueError, match="current retention plan digest"):
        prepare_retention_deletion_intent(
            approved_policy, candidate,
            deletion_id="delete-stale-segment", actor="operator-01",
            approval_reference="change-approval-stale-segment",
            approved_plan_sha256=approved_digest,
            current_anchor=current_anchor, next_anchor=next_anchor,
            plan_expires_at_utc=plan_expires_at_utc,
            requested_at_utc="2026-12-02T12:00:00Z",
            segments=changed_segments, now_utc=now,
        )


def test_retention_approval_expires_and_expiry_is_bound_to_digest() -> None:
    from d2d.core.retention_audit import RetentionSegmentRef
    from d2d.core.retention_policy import prepare_retention_deletion_intent

    now = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
    candidate = _candidate(now)
    current_anchor, next_anchor = _anchor_pair()
    segments = (
        RetentionSegmentRef(
            kind="evidence", segment_id="evidence-1", sha256="c" * 64,
            sequence_start=1, sequence_end=10,
        ),
        RetentionSegmentRef(
            kind="decision_trace", segment_id="trace-1", sha256="d" * 64,
            sequence_start=1, sequence_end=5,
        ),
    )
    policy = _policy()
    expires = "2026-12-02T12:15:00Z"
    approved = retention_candidate_plan_sha256(
        policy, candidate, segments, expires,
        current_anchor=current_anchor, next_anchor=next_anchor,
    )

    with pytest.raises(ValueError, match="approval does not match"):
        prepare_retention_deletion_intent(
            policy, candidate, deletion_id="delete-changed-expiry",
            actor="operator-01", approval_reference="change-approval-expiry",
            approved_plan_sha256=approved,
            current_anchor=current_anchor, next_anchor=next_anchor,
            plan_expires_at_utc="2026-12-02T12:20:00Z",
            requested_at_utc="2026-12-02T12:00:00Z",
            segments=segments, now_utc=now,
        )

    expired_now = datetime(2026, 12, 2, 12, 16, tzinfo=UTC)
    with pytest.raises(ValueError, match="plan has expired"):
        prepare_retention_deletion_intent(
            policy, candidate, deletion_id="delete-expired-plan",
            actor="operator-01", approval_reference="change-approval-expired",
            approved_plan_sha256=approved,
            current_anchor=current_anchor, next_anchor=next_anchor,
            plan_expires_at_utc=expires,
            requested_at_utc="2026-12-02T12:00:00Z",
            segments=segments, now_utc=expired_now,
        )

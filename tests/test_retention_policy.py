from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from d2d.core.retention_policy import (
    RETENTION_POLICY_SCHEMA_VERSION,
    RetentionCandidate,
    RetentionCopyEvidence,
    RetentionPolicy,
    assess_retention_candidate,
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

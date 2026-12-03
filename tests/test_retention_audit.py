from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from d2d.core.retention_audit import (
    RetentionDeletionCompletion,
    RetentionDeletionIntent,
    RetentionDeletionJournal,
    RetentionSegmentRef,
    RetentionSurvivingCopy,
)


def _intent() -> RetentionDeletionIntent:
    return RetentionDeletionIntent(
        deletion_id="delete-pair-001",
        pair_id="pair-001",
        policy_id="retention-policy",
        policy_revision=4,
        policy_sha256="a" * 64,
        actor="operator-01",
        requested_at_utc="2026-12-03T10:00:00Z",
        segments=(
            RetentionSegmentRef(
                kind="evidence",
                segment_id="evidence-001",
                sha256="b" * 64,
                sequence_start=1,
                sequence_end=50,
            ),
            RetentionSegmentRef(
                kind="decision_trace",
                segment_id="trace-001",
                sha256="c" * 64,
                sequence_start=1,
                sequence_end=20,
            ),
        ),
        surviving_copies=(
            RetentionSurvivingCopy(
                copy_id="copy-a",
                failure_domain="host-a",
                verification_sha256="d" * 64,
            ),
            RetentionSurvivingCopy(
                copy_id="copy-b",
                failure_domain="host-b",
                verification_sha256="e" * 64,
            ),
        ),
    )


def test_intent_is_durable_idempotent_and_recoverable_as_pending(tmp_path: Path) -> None:
    journal = RetentionDeletionJournal(tmp_path / "retention.sqlite")
    try:
        first = journal.record_intent(_intent())
        repeated = journal.record_intent(_intent())
        assert first == repeated
        assert journal.pending_deletion_ids() == ("delete-pair-001",)
        report = journal.verify()
        assert report.valid is True
        assert report.records_checked == 1
        assert report.pending_deletion_ids == ("delete-pair-001",)
    finally:
        journal.close()


def test_completion_must_match_durable_intent_and_is_idempotent(tmp_path: Path) -> None:
    journal = RetentionDeletionJournal(tmp_path / "retention.sqlite")
    completion = RetentionDeletionCompletion(
        deletion_id="delete-pair-001",
        completed_at_utc="2026-12-03T10:05:00Z",
        deleted_segment_ids=("evidence-001", "trace-001"),
    )
    try:
        with pytest.raises(ValueError, match="no durable intent"):
            journal.record_completion(completion)
        journal.record_intent(_intent())
        first = journal.record_completion(completion)
        repeated = journal.record_completion(completion)
        assert first == repeated
        assert journal.pending_deletion_ids() == ()
        report = journal.verify()
        assert report.valid is True
        assert report.records_checked == 2
        assert report.pending_deletion_ids == ()
    finally:
        journal.close()


def test_completion_rejects_partial_or_extra_segment_sets(tmp_path: Path) -> None:
    journal = RetentionDeletionJournal(tmp_path / "retention.sqlite")
    try:
        journal.record_intent(_intent())
        with pytest.raises(ValueError, match="does not match"):
            journal.record_completion(RetentionDeletionCompletion(
                deletion_id="delete-pair-001",
                completed_at_utc="2026-12-03T10:05:00Z",
                deleted_segment_ids=("evidence-001",),
            ))
        assert journal.pending_deletion_ids() == ("delete-pair-001",)
    finally:
        journal.close()


def test_idempotency_key_cannot_be_reused_with_different_intent(tmp_path: Path) -> None:
    journal = RetentionDeletionJournal(tmp_path / "retention.sqlite")
    try:
        journal.record_intent(_intent())
        changed = RetentionDeletionIntent(
            **{
                **_intent().__dict__,
                "actor": "different-operator",
            }
        )
        with pytest.raises(ValueError, match="different audit content"):
            journal.record_intent(changed)
    finally:
        journal.close()


def test_audit_rows_are_append_only(tmp_path: Path) -> None:
    journal = RetentionDeletionJournal(tmp_path / "retention.sqlite")
    try:
        journal.record_intent(_intent())
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            journal._connection.execute(
                "UPDATE retention_audit SET payload_json = '{}' WHERE sequence = 1"
            )
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            journal._connection.execute("DELETE FROM retention_audit WHERE sequence = 1")
    finally:
        journal.close()


def test_intent_requires_both_segment_kinds_and_distinct_surviving_domains() -> None:
    intent = _intent()
    with pytest.raises(ValueError, match="both evidence and decision-trace"):
        RetentionDeletionIntent(
            **{
                "deletion_id": intent.deletion_id,
                "pair_id": intent.pair_id,
                "policy_id": intent.policy_id,
                "policy_revision": intent.policy_revision,
                "policy_sha256": intent.policy_sha256,
                "actor": intent.actor,
                "requested_at_utc": intent.requested_at_utc,
                "segments": (intent.segments[0],),
                "surviving_copies": intent.surviving_copies,
            }
        )
    with pytest.raises(ValueError, match="distinct failure domains"):
        RetentionDeletionIntent(
            deletion_id=intent.deletion_id,
            pair_id=intent.pair_id,
            policy_id=intent.policy_id,
            policy_revision=intent.policy_revision,
            policy_sha256=intent.policy_sha256,
            actor=intent.actor,
            requested_at_utc=intent.requested_at_utc,
            segments=intent.segments,
            surviving_copies=(
                intent.surviving_copies[0],
                RetentionSurvivingCopy(
                    copy_id="copy-c",
                    failure_domain="host-a",
                    verification_sha256="f" * 64,
                ),
            ),
        )


def test_intent_rejects_invalid_sequence_ranges_and_timestamps() -> None:
    with pytest.raises(ValueError, match="sequence range"):
        RetentionSegmentRef(
            kind="evidence",
            segment_id="segment",
            sha256="a" * 64,
            sequence_start=10,
            sequence_end=9,
        )
    with pytest.raises(ValueError, match="must use UTC"):
        RetentionDeletionCompletion(
            deletion_id="delete-pair-001",
            completed_at_utc="2026-12-03T10:05:00+02:00",
            deleted_segment_ids=("evidence-001",),
        )

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import replace
from pathlib import Path

import pytest

from d2d.core.retention_audit import (
    RetentionAnchorIdentity,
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
        plan_sha256="f" * 64,
        current_anchor=RetentionAnchorIdentity(
            anchor_id="anchor-current", generation=3, sha256="1" * 64,
            previous_anchor_sha256="0" * 64, verification_evidence_sha256="2" * 64,
        ),
        next_anchor=RetentionAnchorIdentity(
            anchor_id="anchor-next", generation=4, sha256="3" * 64,
            previous_anchor_sha256="1" * 64, verification_evidence_sha256="4" * 64,
        ),
        actor="operator-01",
        approval_reference="change-approval-2026-001",
        requested_at_utc="2026-12-03T10:00:00Z",
        plan_expires_at_utc="2026-12-03T10:15:00Z",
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
                verified_at_utc="2026-12-03T09:55:00Z",
            ),
            RetentionSurvivingCopy(
                copy_id="copy-b",
                failure_domain="host-b",
                verification_sha256="e" * 64,
                verified_at_utc="2026-12-03T09:50:00Z",
            ),
        ),
    )

def test_intent_requires_a_contiguous_next_anchor() -> None:
    intent = _intent()
    invalid_next = RetentionAnchorIdentity(
        anchor_id="anchor-next-invalid",
        generation=intent.current_anchor.generation + 2,
        sha256="5" * 64,
        previous_anchor_sha256=intent.current_anchor.sha256,
        verification_evidence_sha256="6" * 64,
    )
    with pytest.raises(ValueError, match="next anchor generation"):
        replace(intent, next_anchor=invalid_next)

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
        assert journal.load_intent("delete-pair-001") == _intent()
        assert journal.pending_intents() == (_intent(),)
    finally:
        journal.close()

def test_legacy_intent_remains_auditable_but_cannot_be_completed(tmp_path: Path) -> None:
    path = tmp_path / "legacy-retention.sqlite"
    journal = RetentionDeletionJournal(path)
    legacy_payload: dict[str, object] = {
        "pair_id": "pair-001", "policy_id": "retention-policy", "policy_revision": 4,
        "policy_sha256": "a" * 64, "plan_sha256": "f" * 64, "actor": "operator-01",
        "approval_reference": "change-approval-2026-001",
        "requested_at_utc": "2026-12-03T10:00:00Z",
        "plan_expires_at_utc": "2026-12-03T10:15:00Z",
        "segments": [
            {"kind": "evidence", "segment_id": "evidence-001", "sha256": "b" * 64,
             "sequence_start": 1, "sequence_end": 50},
            {"kind": "decision_trace", "segment_id": "trace-001", "sha256": "c" * 64,
             "sequence_start": 1, "sequence_end": 20},
        ],
        "surviving_copies": [
            {"copy_id": "copy-a", "failure_domain": "host-a", "verification_sha256": "d" * 64},
            {"copy_id": "copy-b", "failure_domain": "host-b", "verification_sha256": "e" * 64},
        ],
    }
    journal.close()
    payload_json = json.dumps(
        legacy_payload, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False,
    )
    previous_hash = "0" * 64
    digest_payload = {
        "sequence": 1,
        "deletion_id": "legacy-delete-001",
        "event_type": "intent",
        "payload": legacy_payload,
        "previous_hash": previous_hash,
    }
    entry_hash = hashlib.sha256(
        json.dumps(
            digest_payload, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False,
        ).encode("utf-8")
    ).hexdigest()
    connection = sqlite3.connect(path)
    try:
        connection.execute(
            "INSERT INTO retention_audit("
            "sequence, deletion_id, event_type, payload_json, previous_hash, entry_hash"
            ") VALUES (?, ?, ?, ?, ?, ?)",
            (1, "legacy-delete-001", "intent", payload_json, previous_hash, entry_hash),
        )
        connection.commit()
    finally:
        connection.close()

    journal = RetentionDeletionJournal(path)
    try:
        report = journal.verify()
        assert report.valid
        assert report.pending_deletion_ids == ("legacy-delete-001",)
        with pytest.raises(ValueError, match="restart-safe copy evidence timestamps"):
            journal.record_completion(
                RetentionDeletionCompletion(
                    deletion_id="legacy-delete-001",
                    completed_at_utc="2026-12-03T10:01:00Z",
                    deleted_segment_ids=("evidence-001", "trace-001"),
                )
            )
        assert journal.pending_deletion_ids() == ("legacy-delete-001",)
    finally:
        journal.close()

def test_v2_pending_intent_remains_auditable_but_requires_reapproval(tmp_path: Path) -> None:
    path = tmp_path / "legacy-v2-retention.sqlite"
    intent = _intent()
    legacy_payload: dict[str, object] = {
        "pair_id": intent.pair_id,
        "policy_id": intent.policy_id,
        "policy_revision": intent.policy_revision,
        "policy_sha256": intent.policy_sha256,
        "plan_sha256": intent.plan_sha256,
        "payload_schema_version": 2,
        "current_anchor": intent.current_anchor.to_document(),
        "next_anchor": intent.next_anchor.to_document(),
        "actor": intent.actor,
        "approval_reference": intent.approval_reference,
        "requested_at_utc": intent.requested_at_utc,
        "plan_expires_at_utc": intent.plan_expires_at_utc,
        "segments": [
            {
                "kind": item.kind,
                "segment_id": item.segment_id,
                "sha256": item.sha256,
                "sequence_start": item.sequence_start,
                "sequence_end": item.sequence_end,
            }
            for item in intent.segments
        ],
        "surviving_copies": [
            {
                "copy_id": item.copy_id,
                "failure_domain": item.failure_domain,
                "verification_sha256": item.verification_sha256,
            }
            for item in intent.surviving_copies
        ],
    }
    journal = RetentionDeletionJournal(path)
    journal.close()
    payload_json = json.dumps(
        legacy_payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    previous_hash = "0" * 64
    digest_payload = {
        "sequence": 1,
        "deletion_id": "legacy-v2-delete-001",
        "event_type": "intent",
        "payload": legacy_payload,
        "previous_hash": previous_hash,
    }
    entry_hash = hashlib.sha256(
        json.dumps(
            digest_payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    ).hexdigest()
    connection = sqlite3.connect(path)
    try:
        connection.execute(
            "INSERT INTO retention_audit("
            "sequence, deletion_id, event_type, payload_json, previous_hash, entry_hash"
            ") VALUES (?, ?, ?, ?, ?, ?)",
            (1, "legacy-v2-delete-001", "intent", payload_json, previous_hash, entry_hash),
        )
        connection.commit()
    finally:
        connection.close()

    journal = RetentionDeletionJournal(path)
    try:
        report = journal.verify()
        assert report.valid is True
        assert report.pending_deletion_ids == ("legacy-v2-delete-001",)
        with pytest.raises(ValueError, match="legacy pending intent cannot be rehydrated safely"):
            journal.load_intent("legacy-v2-delete-001")
        with pytest.raises(ValueError, match="legacy pending intent cannot be rehydrated safely"):
            journal.pending_intents()
        with pytest.raises(ValueError, match="restart-safe copy evidence timestamps"):
            journal.record_completion(
                RetentionDeletionCompletion(
                    deletion_id="legacy-v2-delete-001",
                    completed_at_utc="2026-12-03T10:01:00Z",
                    deleted_segment_ids=("evidence-001", "trace-001"),
                )
            )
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
        changed = replace(_intent(), actor="different-operator")
        with pytest.raises(ValueError, match="different audit content"):
            journal.record_intent(changed)
    finally:
        journal.close()

def test_audit_rows_are_append_only(tmp_path: Path) -> None:
    journal = RetentionDeletionJournal(tmp_path / "retention.sqlite")
    try:
        journal.record_intent(_intent())
        connection = sqlite3.connect(tmp_path / "retention.sqlite")
        try:
            with pytest.raises(sqlite3.IntegrityError, match="append-only"):
                connection.execute(
                    "UPDATE retention_audit SET payload_json = '{}' WHERE sequence = 1"
                )
            with pytest.raises(sqlite3.IntegrityError, match="append-only"):
                connection.execute("DELETE FROM retention_audit WHERE sequence = 1")
        finally:
            connection.close()
    finally:
        journal.close()

def test_intent_requires_both_segment_kinds_and_distinct_surviving_domains() -> None:
    intent = _intent()
    with pytest.raises(ValueError, match="include evidence and decision-trace"):
        replace(intent, segments=(intent.segments[0],))
    with pytest.raises(ValueError, match="distinct failure domains"):
        replace(
            intent,
            surviving_copies=(
                intent.surviving_copies[0],
                RetentionSurvivingCopy(
                    copy_id="copy-c",
                    failure_domain="host-a",
                    verification_sha256="f" * 64,
                    verified_at_utc="2026-12-03T10:00:00Z",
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

def test_pending_intent_survives_close_and_reopen(tmp_path: Path) -> None:
    path = tmp_path / "retention.sqlite"
    first = RetentionDeletionJournal(path)
    first.record_intent(_intent())
    first.close()

    recovered = RetentionDeletionJournal(path)
    try:
        assert recovered.pending_deletion_ids() == ("delete-pair-001",)
        report = recovered.verify()
        assert report.valid is True
        assert report.records_checked == 1
        assert report.pending_deletion_ids == ("delete-pair-001",)
        assert recovered.load_intent("delete-pair-001") == _intent()
        assert recovered.pending_intents() == (_intent(),)
    finally:
        recovered.close()

def test_verify_detects_payload_tampering_after_trigger_removal(tmp_path: Path) -> None:
    path = tmp_path / "retention.sqlite"
    journal = RetentionDeletionJournal(path)
    try:
        journal.record_intent(_intent())
        connection = sqlite3.connect(path)
        try:
            connection.execute("DROP TRIGGER retention_audit_no_update")
            connection.execute(
                "UPDATE retention_audit SET payload_json = '{}' WHERE sequence = 1"
            )
            connection.commit()
        finally:
            connection.close()

        report = journal.verify()
        assert report.valid is False
        assert report.error == "retention audit hash chain mismatch"
    finally:
        journal.close()

def test_completion_audit_publication_failure_rolls_back_and_keeps_intent_pending(
    tmp_path: Path,
) -> None:
    path = tmp_path / "retention.sqlite"
    journal = RetentionDeletionJournal(path)
    completion = RetentionDeletionCompletion(
        deletion_id="delete-pair-001",
        completed_at_utc="2026-12-03T10:05:00Z",
        deleted_segment_ids=("evidence-001", "trace-001"),
    )
    try:
        journal.record_intent(_intent())
        connection = sqlite3.connect(path)
        try:
            connection.execute(
                """
                CREATE TRIGGER reject_completion_insert
                BEFORE INSERT ON retention_audit
                WHEN NEW.event_type = 'completion'
                BEGIN SELECT RAISE(ABORT, 'simulated audit publication failure'); END
                """
            )
        finally:
            connection.close()
        with pytest.raises(sqlite3.IntegrityError, match="simulated audit publication failure"):
            journal.record_completion(completion)
        assert journal.pending_deletion_ids() == ("delete-pair-001",)
        report = journal.verify()
        assert report.valid is True
        assert report.records_checked == 1
    finally:
        journal.close()

def test_intent_audit_publication_failure_leaves_no_partial_record(tmp_path: Path) -> None:
    path = tmp_path / "retention.sqlite"
    journal = RetentionDeletionJournal(path)
    try:
        connection = sqlite3.connect(path)
        try:
            connection.execute(
                """
                CREATE TRIGGER reject_intent_insert
                BEFORE INSERT ON retention_audit
                WHEN NEW.event_type = 'intent'
                BEGIN SELECT RAISE(ABORT, 'simulated audit publication failure'); END
                """
            )
        finally:
            connection.close()
        with pytest.raises(sqlite3.IntegrityError, match="simulated audit publication failure"):
            journal.record_intent(_intent())
        assert journal.pending_deletion_ids() == ()
        report = journal.verify()
        assert report.valid is True
        assert report.records_checked == 0
    finally:
        journal.close()

def test_intent_disk_full_rolls_back_without_publishing_a_pending_record(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    journal = RetentionDeletionJournal(tmp_path / "retention.sqlite")

    def fail_append(
        deletion_id: str, event_type: str, payload: dict[str, object]
    ) -> int:
        raise sqlite3.OperationalError("database or disk is full")

    try:
        monkeypatch.setattr(journal, "_append", fail_append)
        with pytest.raises(sqlite3.OperationalError, match="disk is full"):
            journal.record_intent(_intent())
        assert journal.pending_deletion_ids() == ()
        report = journal.verify()
        assert report.valid is True
        assert report.records_checked == 0
    finally:
        journal.close()

def test_completion_disk_full_keeps_the_durable_intent_pending(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    journal = RetentionDeletionJournal(tmp_path / "retention.sqlite")
    completion = RetentionDeletionCompletion(
        deletion_id="delete-pair-001",
        completed_at_utc="2026-12-03T10:05:00Z",
        deleted_segment_ids=("evidence-001", "trace-001"),
    )
    append_method_name = "_append"
    original_append = getattr(journal, append_method_name)

    def fail_completion(
        deletion_id: str, event_type: str, payload: dict[str, object]
    ) -> int:
        if event_type == "completion":
            raise sqlite3.OperationalError("database or disk is full")
        return original_append(deletion_id, event_type, payload)

    try:
        journal.record_intent(_intent())
        monkeypatch.setattr(journal, "_append", fail_completion)
        with pytest.raises(sqlite3.OperationalError, match="disk is full"):
            journal.record_completion(completion)
        assert journal.pending_deletion_ids() == ("delete-pair-001",)
        report = journal.verify()
        assert report.valid is True
        assert report.records_checked == 1
    finally:
        journal.close()

def test_audit_journal_permission_denial_fails_before_creating_a_database(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import d2d.core.retention_audit as retention_audit

    path = tmp_path / "unavailable" / "retention.sqlite"

    def deny_open(*args: object, **kwargs: object) -> sqlite3.Connection:
        raise PermissionError("simulated audit storage permission denial")

    monkeypatch.setattr(retention_audit.sqlite3, "connect", deny_open)
    with pytest.raises(PermissionError, match="permission denial"):
        RetentionDeletionJournal(path)
    assert not path.exists()

def test_completion_idempotency_survives_close_and_reopen(tmp_path: Path) -> None:
    path = tmp_path / "retention.sqlite"
    completion = RetentionDeletionCompletion(
        deletion_id="delete-pair-001",
        completed_at_utc="2026-12-03T10:05:00Z",
        deleted_segment_ids=("evidence-001", "trace-001"),
    )
    first = RetentionDeletionJournal(path)
    try:
        first.record_intent(_intent())
        assert first.record_completion(completion) == 2
    finally:
        first.close()

    recovered = RetentionDeletionJournal(path)
    try:
        # A retry after a process restart must return the original audit sequence.
        assert recovered.record_completion(completion) == 2
        assert recovered.pending_deletion_ids() == ()
        report = recovered.verify()
        assert report.valid is True
        assert report.records_checked == 2

        # The idempotency key cannot be reused to rewrite the completion event.
        conflicting = replace(completion, completed_at_utc="2026-12-03T10:06:00Z")
        with pytest.raises(ValueError, match="different audit content"):
            recovered.record_completion(conflicting)
        assert recovered.pending_deletion_ids() == ()
        assert recovered.verify().valid is True
    finally:
        recovered.close()

def test_intent_rejects_expiry_not_after_request() -> None:
    with pytest.raises(ValueError, match="expiry must be after"):
        replace(_intent(), plan_expires_at_utc="2026-12-03T10:00:00Z")

def test_completion_timestamp_cannot_precede_durable_intent(tmp_path: Path) -> None:
    journal = RetentionDeletionJournal(tmp_path / "retention.sqlite")
    try:
        journal.record_intent(_intent())
        completion = RetentionDeletionCompletion(
            deletion_id="delete-pair-001",
            completed_at_utc="2026-12-03T09:59:59Z",
            deleted_segment_ids=("evidence-001", "trace-001"),
        )
        with pytest.raises(ValueError, match="precedes durable intent"):
            journal.record_completion(completion)
        assert journal.pending_deletion_ids() == ("delete-pair-001",)
        report = journal.verify()
        assert report.valid is True
        assert report.records_checked == 1
    finally:
        journal.close()

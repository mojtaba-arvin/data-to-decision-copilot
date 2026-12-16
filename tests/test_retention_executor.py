from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from d2d.core.retention_audit import (
    RetentionAnchorIdentity,
    RetentionDeletionCompletion,
    RetentionDeletionIntent,
    RetentionDeletionJournal,
    RetentionSegmentRef,
)
from d2d.core.retention_executor import RetentionDeletionExecutor
from d2d.core.retention_policy import (
    RETENTION_POLICY_SCHEMA_VERSION,
    RetentionCandidate,
    RetentionCopyEvidence,
    RetentionPolicy,
    prepare_retention_deletion_intent,
    retention_candidate_plan_sha256,
)


def _setup(
    tmp_path: Path,
) -> tuple[
    datetime,
    Path,
    RetentionPolicy,
    RetentionCandidate,
    RetentionDeletionIntent,
    RetentionDeletionJournal,
    RetentionDeletionExecutor,
    dict[str, tuple[Path, Path]],
]:
    now = datetime(2026, 12, 15, 4, 0, tzinfo=UTC)
    root = tmp_path / "archive"
    root.mkdir()
    policy = RetentionPolicy.from_document({
        "schema_version": RETENTION_POLICY_SCHEMA_VERSION,
        "policy_id": "policy-auto",
        "revision": 1,
        "minimum_age_seconds": 0,
        "minimum_verified_copies": 2,
        "verification_max_age_seconds": 3600,
        "require_distinct_failure_domains": True,
        "automatic_deletion_enabled": True,
        "legal_hold_pair_ids": [],
    })
    candidate = RetentionCandidate(
        pair_id="pair-001",
        created_at_utc=(now - timedelta(days=2)).isoformat(),
        evidence_segment_ids=("evidence-1",),
        decision_trace_segment_ids=("trace-1",),
        anchor_verified=True,
        dependencies_verified=True,
        legal_hold=False,
        surviving_copies=(
            RetentionCopyEvidence(
                copy_id="copy-a", failure_domain="host-a",
                verification_evidence_sha256="a" * 64,
                verified_at_utc=(now - timedelta(minutes=5)).isoformat(),
            ),
            RetentionCopyEvidence(
                copy_id="copy-b", failure_domain="host-b",
                verification_evidence_sha256="b" * 64,
                verified_at_utc=(now - timedelta(minutes=10)).isoformat(),
            ),
        ),
    )
    evidence = root / "evidence-1.sqlite"
    trace = root / "trace-1.sqlite"
    evidence.write_bytes(b"evidence-segment")
    trace.write_bytes(b"decision-trace-segment")
    evidence_manifest = root / "evidence-1.manifest.json"
    trace_manifest = root / "trace-1.manifest.json"
    evidence_manifest.write_text('{"segment_id":"evidence-1"}', encoding="utf-8")
    trace_manifest.write_text('{"segment_id":"trace-1"}', encoding="utf-8")
    segments = (
        RetentionSegmentRef(
            kind="evidence", segment_id="evidence-1",
            sha256=hashlib.sha256(evidence.read_bytes()).hexdigest(),
            sequence_start=1, sequence_end=10,
        ),
        RetentionSegmentRef(
            kind="decision_trace", segment_id="trace-1",
            sha256=hashlib.sha256(trace.read_bytes()).hexdigest(),
            sequence_start=1, sequence_end=5,
        ),
    )
    current = RetentionAnchorIdentity(
        anchor_id="anchor-current", generation=3, sha256="c" * 64,
        previous_anchor_sha256="b" * 64, verification_evidence_sha256="d" * 64,
    )
    next_anchor = RetentionAnchorIdentity(
        anchor_id="anchor-next", generation=4, sha256="e" * 64,
        previous_anchor_sha256=current.sha256, verification_evidence_sha256="f" * 64,
    )
    expires = (now + timedelta(minutes=10)).isoformat().replace("+00:00", "Z")
    approved = retention_candidate_plan_sha256(
        policy, candidate, segments, expires,
        current_anchor=current, next_anchor=next_anchor,
    )
    intent = prepare_retention_deletion_intent(
        policy, candidate,
        deletion_id="delete-pair-001",
        actor="retention-policy",
        approval_reference="policy-auto-revision-1",
        approved_plan_sha256=approved,
        plan_expires_at_utc=expires,
        requested_at_utc=now.isoformat().replace("+00:00", "Z"),
        segments=segments,
        current_anchor=current,
        next_anchor=next_anchor,
        now_utc=now,
    )
    journal = RetentionDeletionJournal(tmp_path / "retention.sqlite")
    paths = {
        "evidence-1": (evidence, evidence_manifest),
        "trace-1": (trace, trace_manifest),
    }
    executor = RetentionDeletionExecutor(
        journal=journal,
        archive_root=root,
        resolve_segment_files=lambda segment: paths[segment.segment_id],
        verify_deletion_evidence=lambda _intent: True,
        verify_surviving_copies=lambda _intent: True,
        verify_retained_prefix=lambda _intent: True,
    )
    return now, root, policy, candidate, intent, journal, executor, paths


def test_policy_enabled_executor_deletes_exact_complete_pair_and_audits(tmp_path: Path) -> None:
    now, _root, policy, candidate, intent, journal, executor, paths = _setup(tmp_path)
    try:
        result = executor.execute(policy, candidate, intent, now_utc=now)
        assert set(result.deleted_segment_ids) == {"evidence-1", "trace-1"}
        assert all(not path.exists() for files in paths.values() for path in files)
        assert journal.pending_deletion_ids() == ()
        assert journal.verify().valid is True
        assert journal.has_event(intent.deletion_id, "completion")
    finally:
        journal.close()


def test_completed_deletion_retry_remains_idempotent_after_expiry_and_policy_change(
    tmp_path: Path,
) -> None:
    now, _root, policy, candidate, intent, journal, executor, _paths = _setup(tmp_path)
    try:
        first = executor.execute(policy, candidate, intent, now_utc=now)
        assert first.already_completed is False

        disabled = RetentionPolicy.from_document({
            **policy.to_document(),
            "automatic_deletion_enabled": False,
        })
        retry = executor.execute(
            disabled,
            candidate,
            intent,
            now_utc=now + timedelta(minutes=20),
        )
        assert retry.already_completed is True
        assert retry.deleted_segment_ids == first.deleted_segment_ids
        assert journal.pending_deletion_ids() == ()
        assert journal.verify().valid is True
    finally:
        journal.close()


def test_disabled_policy_never_deletes_files(tmp_path: Path) -> None:
    now, _root, policy, candidate, intent, journal, executor, paths = _setup(tmp_path)
    disabled = RetentionPolicy.from_document({
        **policy.to_document(), "automatic_deletion_enabled": False,
    })
    try:
        with pytest.raises(ValueError, match="disabled by policy"):
            executor.execute(disabled, candidate, intent, now_utc=now)
        assert all(path.exists() for files in paths.values() for path in files)
        assert journal.pending_deletion_ids() == ()
    finally:
        journal.close()


def test_failed_surviving_copy_verification_retains_all_archive_files(tmp_path: Path) -> None:
    now, _root, policy, candidate, intent, journal, _executor, paths = _setup(tmp_path)
    executor = RetentionDeletionExecutor(
        journal=journal,
        archive_root=tmp_path / "archive",
        resolve_segment_files=lambda segment: paths[segment.segment_id],
        verify_deletion_evidence=lambda _intent: True,
        verify_surviving_copies=lambda _intent: False,
        verify_retained_prefix=lambda _intent: True,
    )
    try:
        with pytest.raises(RuntimeError, match="surviving-copy verification failed"):
            executor.execute(policy, candidate, intent, now_utc=now)
        assert all(path.exists() for files in paths.values() for path in files)
        assert journal.pending_deletion_ids() == ()
    finally:
        journal.close()


def test_failed_predelete_retained_prefix_verification_retains_all_archive_files(
    tmp_path: Path,
) -> None:
    now, _root, policy, candidate, intent, journal, _executor, paths = _setup(tmp_path)
    executor = RetentionDeletionExecutor(
        journal=journal,
        archive_root=tmp_path / "archive",
        resolve_segment_files=lambda segment: paths[segment.segment_id],
        verify_deletion_evidence=lambda _intent: True,
        verify_surviving_copies=lambda _intent: True,
        verify_retained_prefix=lambda _intent: False,
    )
    try:
        with pytest.raises(RuntimeError, match="retained-prefix verification failed before deletion"):
            executor.execute(policy, candidate, intent, now_utc=now)
        assert all(path.exists() for files in paths.values() for path in files)
        assert journal.pending_deletion_ids() == ()
        assert journal.has_event(intent.deletion_id, "intent") is False
        assert journal.verify().valid is True
    finally:
        journal.close()


def test_interrupted_pair_deletion_recovers_from_durable_intent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    now, _root, policy, candidate, intent, journal, executor, paths = _setup(tmp_path)
    original_unlink = Path.unlink

    def interrupt_trace_delete(path: Path, *, missing_ok: bool = False) -> None:
        if path.name == "trace-1.sqlite":
            raise OSError("simulated crash during paired archive deletion")
        original_unlink(path, missing_ok=missing_ok)

    try:
        monkeypatch.setattr(Path, "unlink", interrupt_trace_delete)
        with pytest.raises(OSError, match="simulated crash"):
            executor.execute(policy, candidate, intent, now_utc=now)
        assert journal.pending_deletion_ids() == (intent.deletion_id,)
        assert not paths["evidence-1"][0].exists()
        assert paths["trace-1"][0].exists()

        monkeypatch.setattr(Path, "unlink", original_unlink)
        result = executor.execute(policy, candidate, intent, now_utc=now)
        assert result.already_completed is False
        assert journal.pending_deletion_ids() == ()
        assert all(not path.exists() for files in paths.values() for path in files)
        assert journal.verify().valid is True
    finally:
        journal.close()


def test_interrupted_manifest_first_unlink_recovers_without_broken_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    now, _root, policy, candidate, intent, journal, executor, paths = _setup(tmp_path)
    original_unlink = Path.unlink

    def interrupt_before_database_unlink(path: Path, *, missing_ok: bool = False) -> None:
        if path == paths["evidence-1"][0]:
            # The manifest must already be absent before its database is removed.
            assert not paths["evidence-1"][1].exists()
            raise OSError("simulated crash after manifest unlink")
        original_unlink(path, missing_ok=missing_ok)

    try:
        monkeypatch.setattr(Path, "unlink", interrupt_before_database_unlink)
        with pytest.raises(OSError, match="after manifest unlink"):
            executor.execute(policy, candidate, intent, now_utc=now)

        assert journal.pending_deletion_ids() == (intent.deletion_id,)
        assert paths["evidence-1"][0].exists()
        assert not paths["evidence-1"][1].exists()
        assert all(path.exists() for path in paths["trace-1"])

        monkeypatch.setattr(Path, "unlink", original_unlink)
        result = executor.execute(policy, candidate, intent, now_utc=now)

        assert result.already_completed is False
        assert journal.pending_deletion_ids() == ()
        assert all(not path.exists() for files in paths.values() for path in files)
        assert journal.has_event(intent.deletion_id, "completion") is True
        assert journal.verify().valid is True
    finally:
        journal.close()


def test_segment_path_escape_is_rejected_before_intent_or_deletion(tmp_path: Path) -> None:
    now, _root, policy, candidate, intent, journal, _executor, paths = _setup(tmp_path)
    outside = tmp_path / "outside.sqlite"
    outside.write_bytes(b"outside")
    executor = RetentionDeletionExecutor(
        journal=journal,
        archive_root=tmp_path / "archive",
        resolve_segment_files=lambda segment: (
            (outside, paths[segment.segment_id][1])
            if segment.segment_id == "evidence-1"
            else paths[segment.segment_id]
        ),
        verify_deletion_evidence=lambda _intent: True,
        verify_surviving_copies=lambda _intent: True,
        verify_retained_prefix=lambda _intent: True,
    )
    try:
        with pytest.raises(ValueError, match="escapes archive_root"):
            executor.execute(policy, candidate, intent, now_utc=now)
        assert outside.exists()
        assert journal.pending_deletion_ids() == ()
    finally:
        journal.close()


def test_expired_approval_plan_retains_archive_and_does_not_record_intent(tmp_path: Path) -> None:
    _now, _root, policy, candidate, intent, journal, executor, paths = _setup(tmp_path)
    expired_now = datetime.fromisoformat(
        intent.plan_expires_at_utc.replace("Z", "+00:00")
    ) + timedelta(seconds=1)

    try:
        with pytest.raises(ValueError, match="approval plan has expired"):
            executor.execute(policy, candidate, intent, now_utc=expired_now)

        assert all(path.exists() for files in paths.values() for path in files)
        assert journal.pending_deletion_ids() == ()
        assert journal.has_event(intent.deletion_id, "intent") is False
        assert journal.verify().valid is True
    finally:
        journal.close()


def test_reconciles_deleted_pair_when_completion_audit_write_was_interrupted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    now, _root, policy, candidate, intent, journal, executor, paths = _setup(tmp_path)
    original_record_completion = journal.record_completion

    def interrupt_completion(completion: RetentionDeletionCompletion) -> None:
        raise OSError("simulated crash before completion audit")

    try:
        monkeypatch.setattr(journal, "record_completion", interrupt_completion)
        with pytest.raises(OSError, match="before completion audit"):
            executor.execute(policy, candidate, intent, now_utc=now)

        assert journal.pending_deletion_ids() == (intent.deletion_id,)
        assert all(not path.exists() for files in paths.values() for path in files)
        assert journal.verify().valid is True

        monkeypatch.setattr(journal, "record_completion", original_record_completion)
        result = executor.execute(policy, candidate, intent, now_utc=now)

        assert result.already_completed is False
        assert journal.pending_deletion_ids() == ()
        assert journal.has_event(intent.deletion_id, "completion") is True
        assert journal.verify().valid is True
    finally:
        journal.close()



def test_reconciles_pending_deletion_when_retained_prefix_verification_is_interrupted(
    tmp_path: Path,
) -> None:
    now, _root, policy, candidate, intent, journal, _executor, paths = _setup(tmp_path)
    prefix_checks = 0

    def interrupt_prefix_verification(_intent: RetentionDeletionIntent) -> bool:
        nonlocal prefix_checks
        prefix_checks += 1
        return prefix_checks != 2

    executor = RetentionDeletionExecutor(
        journal=journal,
        archive_root=tmp_path / "archive",
        resolve_segment_files=lambda segment: paths[segment.segment_id],
        verify_deletion_evidence=lambda _intent: True,
        verify_surviving_copies=lambda _intent: True,
        verify_retained_prefix=interrupt_prefix_verification,
    )

    try:
        with pytest.raises(RuntimeError, match="retained-prefix verification failed"):
            executor.execute(policy, candidate, intent, now_utc=now)

        assert prefix_checks == 2
        assert all(not path.exists() for files in paths.values() for path in files)
        assert journal.pending_deletion_ids() == (intent.deletion_id,)
        assert journal.has_event(intent.deletion_id, "completion") is False
        assert journal.verify().valid is True

        result = executor.execute(policy, candidate, intent, now_utc=now)

        assert result.already_completed is False
        assert prefix_checks == 4
        assert journal.pending_deletion_ids() == ()
        assert journal.has_event(intent.deletion_id, "completion") is True
        assert journal.verify().valid is True
    finally:
        journal.close()

from __future__ import annotations

import hashlib
import json
import os
import shutil
import socket
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

import d2d.core.retention_runner as retention_runner_module
import d2d.core.retention_runtime as retention_runtime_module
from d2d.core.archive_copy_verification import COPY_VERIFIER_VERSION, verify_archive_copies
from d2d.core.archive_signatures import ArchiveTrustStore, TrustedArchiveKey
from d2d.core.contracts import Confidence, Decision, DecisionClaim
from d2d.core.decision_trace import create_decision_trace
from d2d.core.decision_trace_store import SQLiteDecisionTraceStore
from d2d.core.evidence import create_execution_evidence
from d2d.core.evidence_store import SQLiteEvidenceStore
from d2d.core.journal_chain import GENESIS
from d2d.core.journal_quiescence import canonical_json
from d2d.core.journal_rotation_coordinator import (
    load_verified_trusted_checkpoints,
    rotate_paired_journals,
)
from d2d.core.retention_anchors import (
    RetentionAnchor,
    publish_retention_anchor,
    sign_retention_anchor,
)
from d2d.core.retention_audit import RetentionDeletionJournal
from d2d.core.retention_execution import (
    LocalRetentionExecutionCoordinator,
    RetentionExecutionBlocked,
)
from d2d.core.retention_head_guard import FileRetentionAnchorHeadGuard
from d2d.core.retention_identity import local_machine_actor_id
from d2d.core.retention_policy import (
    RETENTION_POLICY_SCHEMA_VERSION_POLICY_AUTHORIZED,
    RetentionPolicy,
)
from d2d.core.retention_runner import LocalRetentionPolicyRunner
from d2d.core.sql_executor import QueryResult


class _AnchorTestProvider:
    def sign(self, key_id: str, message: bytes) -> bytes:
        return hashlib.sha512(key_id.encode("utf-8") + message).digest()

    def verify(self, public_key_pem: str, message: bytes, signature: bytes) -> bool:
        del public_key_pem
        expected = hashlib.sha512(b"anchor-key" + message).digest()
        return signature == expected


def _anchor_trust_store() -> ArchiveTrustStore:
    return ArchiveTrustStore(
        generation=1,
        previous_sha256=None,
        keys=(
            TrustedArchiveKey(
                key_id="anchor-key",
                public_key_pem="-----BEGIN PUBLIC KEY-----\\nTEST\\n-----END PUBLIC KEY-----",
                status="active",
                created_at_utc="2026-12-01T00:00:00Z",
            ),
        ),
    )


def _maintenance_ack(
    directory: Path,
    *,
    evidence: Path,
    traces: Path,
    now: datetime,
    sequence: int,
) -> Path:
    document: dict[str, object] = {
        "format_version": 1,
        "host_id": socket.gethostname(),
        "operator": "retention-e2e@example.invalid",
        "maintenance_ticket": f"CHG-RETENTION-E2E-{sequence}",
        "issued_at_utc": (now - timedelta(minutes=1)).isoformat().replace("+00:00", "Z"),
        "expires_at_utc": (now + timedelta(hours=2)).isoformat().replace("+00:00", "Z"),
        "evidence_database": str(evidence.resolve()),
        "trace_database": str(traces.resolve()),
        "known_d2d_writers_stopped": True,
        "external_sqlite_writers_stopped": True,
        "automatic_restart_disabled": True,
    }
    path = directory / f"maintenance-{sequence}.json"
    path.write_bytes(canonical_json(document) + b"\n")
    if os.name != "nt":
        path.chmod(0o600)
    return path


def _append_paired_records(
    evidence_path: Path,
    trace_path: Path,
    archive_root: Path,
    *,
    value: int,
) -> None:
    evidence_checkpoint, trace_checkpoint = load_verified_trusted_checkpoints(
        evidence_path,
        trace_path,
        archive_root,
    )
    evidence_store = SQLiteEvidenceStore(
        evidence_path,
        trusted_checkpoint=evidence_checkpoint,
    )
    evidence = create_execution_evidence(
        sql=f"SELECT {value} AS value",
        dialect="duckdb",
        result=QueryResult(
            columns=("value",),
            rows=((value,),),
            captured_rows=1,
            output_bytes=8,
            truncated=False,
        ),
        source_id="retention-e2e",
        schema_fingerprint="a" * 64,
        execution_ms=1.0,
        data_version=f"snapshot-{value}",
    )
    evidence_store.append(evidence)
    decision = Decision(
        action=f"Review item {value}",
        rationale="The test evidence requires review.",
        evidence_ids=(evidence.evidence_id,),
        confidence=Confidence.MEDIUM,
    )
    claim = DecisionClaim(
        claim_id=f"claim-retention-{value}",
        statement="The test evidence requires review.",
        evidence_ids=(evidence.evidence_id,),
    )
    trace = create_decision_trace(
        question=f"What should happen to item {value}?",
        decision=decision,
        claims=(claim,),
        planner_version="retention-e2e-planner",
        policy_version="retention-e2e-policy",
        evidence_store=evidence_store,
    )
    SQLiteDecisionTraceStore(
        trace_path,
        trusted_checkpoint=trace_checkpoint,
    ).append(trace)


def _rotate_pair(
    directory: Path,
    evidence: Path,
    traces: Path,
    archive_root: Path,
    *,
    now: datetime,
    sequence: int,
) -> Any:
    acknowledgement = _maintenance_ack(
        directory,
        evidence=evidence,
        traces=traces,
        now=now,
        sequence=sequence,
    )
    return rotate_paired_journals(
        evidence,
        traces,
        archive_root,
        acknowledgement,
        now=now,
        process_provider=lambda: [],
    )


def _initial_anchor(
    first_rotation: Any,
    *,
    verification_evidence_sha256: str,
    verified_at_utc: str,
    survivor_copies: tuple[tuple[str, str], ...],
) -> RetentionAnchor:
    assert first_rotation.published_directory is not None
    published = Path(first_rotation.published_directory)
    evidence_manifest = json.loads(
        (published / "evidence.manifest.json").read_text(encoding="utf-8")
    )
    trace_manifest = json.loads(
        (published / "trace.manifest.json").read_text(encoding="utf-8")
    )
    survivors = [
        {
            "copy_id": copy_id,
            "failure_domain": failure_domain,
            "verification_evidence_sha256": verification_evidence_sha256,
        }
        for copy_id, failure_domain in survivor_copies
    ]

    def journal_boundary(manifest: dict[str, Any]) -> dict[str, object]:
        return {
            "last_pruned_sequence": 0,
            "last_pruned_entry_sha256": GENESIS,
            "last_pruned_manifest_sha256": GENESIS,
            "first_retained_segment_id": manifest["segment_id"],
            "first_retained_first_sequence": manifest["first_sequence"],
            "first_retained_last_sequence": manifest["last_sequence"],
            "first_previous_sha256": manifest["first_previous_sha256"],
            "previous_manifest_sha256": manifest["previous_manifest_sha256"],
        }

    return RetentionAnchor(
        {
            "format_version": 1,
            "anchor_id": "a" * 32,
            "generation": 1,
            "previous_anchor_sha256": None,
            "pair_id": first_rotation.rotation_id,
            "verified_at_utc": verified_at_utc,
            "verification_evidence_sha256": verification_evidence_sha256,
            "verifier_version": COPY_VERIFIER_VERSION,
            "surviving_copies": survivors,
            "journals": {
                "evidence": journal_boundary(evidence_manifest),
                "decision_trace": journal_boundary(trace_manifest),
            },
        }
    )


def test_local_coordinator_recovers_real_rotation_after_manifest_first_crash(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime(2026, 12, 16, 3, 30, tzinfo=UTC)
    evidence_path = tmp_path / "evidence.sqlite"
    trace_path = tmp_path / "traces.sqlite"
    SQLiteEvidenceStore(evidence_path)
    SQLiteDecisionTraceStore(trace_path)
    archive_root = tmp_path / "primary-archive"
    archive_root.mkdir()

    rotations: list[Any] = []
    for index, days_ago in enumerate((3, 2, 1), start=1):
        rotation_time = now - timedelta(days=days_ago)
        _append_paired_records(
            evidence_path,
            trace_path,
            archive_root,
            value=index,
        )
        rotations.append(
            _rotate_pair(
                tmp_path,
                evidence_path,
                trace_path,
                archive_root,
                now=rotation_time,
                sequence=index,
            )
        )
    assert all(rotation.rotated for rotation in rotations)

    recovery_a = tmp_path / "recovery-a"
    recovery_b = tmp_path / "recovery-b"
    shutil.copytree(archive_root, recovery_a)
    shutil.copytree(archive_root, recovery_b)
    registry_path = tmp_path / "copy-registry.json"
    registry_document = {
        "schema_version": 1,
        "minimum_verified_copies": 2,
        "require_distinct_devices": False,
        "require_distinct_failure_domains": True,
        "copies": [
            {
                "copy_id": "primary",
                "archive_root": str(archive_root.resolve()),
                "failure_domain": "rack-primary",
                "placement_claim": "primary",
            },
            {
                "copy_id": "recovery-a",
                "archive_root": str(recovery_a.resolve()),
                "failure_domain": "rack-recovery-a",
                "placement_claim": "local",
            },
            {
                "copy_id": "recovery-b",
                "archive_root": str(recovery_b.resolve()),
                "failure_domain": "rack-recovery-b",
                "placement_claim": "local",
            },
        ],
    }
    registry_path.write_text(
        json.dumps(registry_document, sort_keys=True, separators=(",", ":")),
        encoding="utf-8",
    )
    if os.name != "nt":
        registry_path.chmod(0o600)

    copy_evidence_directory = tmp_path / "copy-evidence"
    copy_evidence_directory.mkdir()
    initial_copy_report = verify_archive_copies(
        registry_path,
        copy_evidence_directory,
        now=now,
    )
    initial_evidence_digest = hashlib.sha256(
        Path(initial_copy_report.evidence_path).read_bytes()
    ).hexdigest()

    survivor_copies = (
        ("recovery-a", "rack-recovery-a"),
        ("recovery-b", "rack-recovery-b"),
    )
    anchor = _initial_anchor(
        rotations[0],
        verification_evidence_sha256=initial_evidence_digest,
        verified_at_utc=initial_copy_report.verified_at_utc,
        survivor_copies=survivor_copies,
    )
    trust_store = _anchor_trust_store()
    provider = _AnchorTestProvider()
    trust_directory = tmp_path / "independent-trust"
    trust_directory.mkdir(mode=0o700)
    if os.name != "nt":
        trust_directory.chmod(0o700)
    head_guard = FileRetentionAnchorHeadGuard(trust_directory)
    initial_envelope = sign_retention_anchor(
        anchor,
        key_id="anchor-key",
        trust_store=trust_store,
        provider=provider,
        now=now,
    )
    publish_retention_anchor(
        initial_envelope.to_bytes(),
        trust_directory=trust_directory,
        protected_paths=[
            archive_root,
            recovery_a,
            recovery_b,
            registry_path,
            copy_evidence_directory,
        ],
        expected_head=None,
        head_guard=head_guard,
        trust_store=trust_store,
        provider=provider,
    )

    policy = RetentionPolicy.from_document(
        {
            "schema_version": RETENTION_POLICY_SCHEMA_VERSION_POLICY_AUTHORIZED,
            "policy_id": "local-retention-e2e",
            "revision": 1,
            "minimum_age_seconds": 86_400,
            "minimum_verified_copies": 2,
            "verification_max_age_seconds": 86_400 * 10,
            "require_distinct_failure_domains": True,
            "automatic_deletion_enabled": True,
            "legal_hold_pair_ids": [],
            "approval_mode": "policy_authorized",
            "trusted_machine_actor_id": local_machine_actor_id(),
        }
    )
    journal = RetentionDeletionJournal(tmp_path / "retention-audit.sqlite")
    coordinator = LocalRetentionExecutionCoordinator(
        policy=policy,
        copy_registry_path=registry_path,
        copy_evidence_directory=copy_evidence_directory,
        trust_directory=trust_directory,
        trust_store=trust_store,
        provider=provider,
        head_guard=head_guard,
        journal=journal,
        signing_key_id="anchor-key",
    )
    captured_plans: list[Any] = []
    captured_targets: dict[str, Path] = {}
    original_preview = coordinator.preview

    def capture_preview(**kwargs: Any) -> Any:
        plan = original_preview(**kwargs)
        captured_plans.append(plan)
        target_segment = plan.review.segments[0]
        database, manifest = dict(plan.review.segment_files)[target_segment.segment_id]
        captured_targets["database"] = database
        captured_targets["manifest"] = manifest
        return plan

    monkeypatch.setattr(coordinator, "preview", capture_preview)
    monkeypatch.setattr(retention_runner_module, "_now_utc", lambda: now)
    original_verify_copies = retention_runtime_module.verify_archive_copies

    def capture_copy_verification_failure(*args: Any, **kwargs: Any) -> Any:
        try:
            return original_verify_copies(*args, **kwargs)
        except (OSError, ValueError, TypeError, KeyError, RuntimeError) as exc:
            pytest.fail(f"copy verification root cause: {type(exc).__name__}: {exc}")

    monkeypatch.setattr(
        retention_runtime_module,
        "verify_archive_copies",
        capture_copy_verification_failure,
    )
    real_unlink = Path.unlink
    interrupted = False

    def interrupt_after_manifest_unlink(
        path: Path,
        *args: Any,
        **kwargs: Any,
    ) -> None:
        nonlocal interrupted
        target_database = captured_targets["database"]
        target_manifest = captured_targets["manifest"]
        if path == target_database and not interrupted:
            assert not target_manifest.exists()
            interrupted = True
            raise OSError("simulated process crash between manifest and database unlink")
        real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", interrupt_after_manifest_unlink)
    try:
        with pytest.raises(OSError, match="between manifest and database unlink"):
            LocalRetentionPolicyRunner(coordinator).run_once()
    except RetentionExecutionBlocked as exc:
        pytest.fail(f"unattended runner review blockers: {exc.blockers}")
    assert len(captured_plans) == 1
    plan = captured_plans[0]
    assert plan.review.candidate is not None
    assert plan.review.candidate.pair_id == rotations[0].rotation_id
    target_segment = plan.review.segments[0]
    target_database, target_manifest = dict(plan.review.segment_files)[
        target_segment.segment_id
    ]
    monkeypatch.undo()

    assert interrupted
    assert not target_manifest.exists()
    assert target_database.is_file()
    assert len(journal.pending_intents()) == 1

    resumed = coordinator.resume_pending(now_utc=now + timedelta(minutes=1))
    assert len(resumed) == 1
    assert set(resumed[0].deleted_segment_ids) == {
        segment.segment_id for segment in plan.review.segments
    }
    assert journal.pending_intents() == ()
    assert all(
        not path.exists()
        for _segment_id, paths in plan.review.segment_files
        for path in paths
    )
    assert all(
        (copy_root / relative).is_file()
        for copy_root in (recovery_a, recovery_b)
        for relative in (
            Path(rotations[0].published_directory).relative_to(archive_root)
            / "evidence.manifest.json",
            Path(rotations[0].published_directory).relative_to(archive_root)
            / "trace.manifest.json",
        )
    )

    next_plan = coordinator.preview(
        plan_expires_at_utc=(now + timedelta(hours=2)).isoformat().replace("+00:00", "Z"),
        now_utc=now + timedelta(minutes=2),
    )
    assert next_plan.review.candidate is not None
    assert next_plan.review.candidate.pair_id == rotations[1].rotation_id
    journal.close()

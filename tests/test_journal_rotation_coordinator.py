from __future__ import annotations

import errno
import json
import os
import socket
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

import d2d.core.journal_rotation_coordinator as rotation_module
from d2d.core.contracts import Confidence, Decision, DecisionClaim
from d2d.core.decision_trace import create_decision_trace
from d2d.core.decision_trace_store import SQLiteDecisionTraceStore
from d2d.core.evidence import create_execution_evidence
from d2d.core.evidence_store import SQLiteEvidenceStore
from d2d.core.journal_quiescence import canonical_json
from d2d.core.journal_restore import restore_paired_journals
from d2d.core.journal_rotation_coordinator import (
    load_verified_trusted_checkpoints,
    recover_paired_journal_rotations,
    rotate_paired_journals,
)
from d2d.core.sql_executor import QueryResult
from d2d.resource_usage import inspect_tenant_usage
from d2d.storage_quota import StorageAdmissionController, StorageQuotaPolicy


def _journal_pair(directory: Path) -> tuple[Path, Path]:
    evidence = directory / "evidence.sqlite"
    traces = directory / "traces.sqlite"
    SQLiteEvidenceStore(evidence)
    SQLiteDecisionTraceStore(traces)
    return evidence, traces


def _maintenance_ack(
    directory: Path,
    *,
    evidence: Path,
    traces: Path,
    now: datetime,
) -> Path:
    document: dict[str, object] = {
        "format_version": 1,
        "host_id": socket.gethostname(),
        "operator": "operator@example.invalid",
        "maintenance_ticket": "CHG-ROTATION-001",
        "issued_at_utc": (now - timedelta(minutes=1)).isoformat().replace("+00:00", "Z"),
        "expires_at_utc": (now + timedelta(hours=2)).isoformat().replace("+00:00", "Z"),
        "evidence_database": str(evidence.resolve()),
        "trace_database": str(traces.resolve()),
        "known_d2d_writers_stopped": True,
        "external_sqlite_writers_stopped": True,
        "automatic_restart_disabled": True,
    }
    path = directory / "maintenance-ack.json"
    path.write_bytes(canonical_json(document) + b"\n")
    if os.name != "nt":
        path.chmod(0o600)
    return path


def _assert_active_pair_verifies(
    evidence: Path,
    traces: Path,
    archive: Path,
) -> None:
    evidence_checkpoint, trace_checkpoint = load_verified_trusted_checkpoints(
        evidence, traces, archive
    )
    evidence_report = SQLiteEvidenceStore(
        evidence, trusted_checkpoint=evidence_checkpoint
    ).verify()
    trace_report = SQLiteDecisionTraceStore(
        traces, trusted_checkpoint=trace_checkpoint
    ).verify()
    assert evidence_report.valid
    assert trace_report.valid
    assert evidence_report.records_checked == 0
    assert trace_report.records_checked == 0


def _journal_rows(path: Path, table: str) -> tuple[tuple[object, ...], ...]:
    connection = sqlite3.connect(path)
    try:
        return tuple(
            tuple(row)
            for row in connection.execute(
                f"SELECT * FROM {table} ORDER BY sequence"
            ).fetchall()
        )
    finally:
        connection.close()


def _append_trace(evidence_path: Path, trace_path: Path) -> str:
    evidence_store = SQLiteEvidenceStore(evidence_path)
    connection = sqlite3.connect(evidence_path)
    try:
        row = connection.execute(
            "SELECT evidence_id FROM evidence_journal ORDER BY sequence DESC LIMIT 1"
        ).fetchone()
    finally:
        connection.close()
    assert row is not None
    evidence_id = str(row[0])
    decision = Decision(
        action="Review replenishment",
        rationale="Observed stock is below the configured threshold.",
        evidence_ids=(evidence_id,),
        confidence=Confidence.MEDIUM,
    )
    claim = DecisionClaim(
        claim_id="claim-stock-rotation",
        statement="Observed stock is below the configured threshold.",
        evidence_ids=(evidence_id,),
    )
    trace = create_decision_trace(
        question="Which items need replenishment review?",
        decision=decision,
        claims=(claim,),
        planner_version="planner-1.2.0",
        policy_version="inventory-policy-3",
        evidence_store=evidence_store,
    )
    SQLiteDecisionTraceStore(trace_path).append(trace)
    return trace.trace_sha256


def _append_evidence(
    path: Path,
    *,
    trusted_checkpoint: tuple[int, str] | None = None,
    source_id: str = "warehouse",
    data_version: str = "snapshot-42",
) -> str:
    store = SQLiteEvidenceStore(path, trusted_checkpoint=trusted_checkpoint)
    evidence = create_execution_evidence(
        sql="SELECT 7 AS value",
        dialect="duckdb",
        result=QueryResult(
            columns=("value",),
            rows=((7,),),
            captured_rows=1,
            output_bytes=8,
            truncated=False,
        ),
        source_id=source_id,
        schema_fingerprint="a" * 64,
        execution_ms=1.0,
        data_version=data_version,
    )
    store.append(evidence)
    report = store.verify()
    assert report.valid
    connection = sqlite3.connect(path)
    try:
        row = connection.execute(
            "SELECT entry_sha256 FROM evidence_journal ORDER BY sequence DESC LIMIT 1"
        ).fetchone()
    finally:
        connection.close()
    assert row is not None
    return str(row[0])


def test_paired_rotation_publishes_verified_segments_and_empty_active_journals(
    tmp_path: Path,
) -> None:
    now = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
    evidence, traces = _journal_pair(tmp_path)
    expected_head = _append_evidence(evidence)
    acknowledgement = _maintenance_ack(
        tmp_path, evidence=evidence, traces=traces, now=now
    )
    archive = tmp_path / "archive"

    report = rotate_paired_journals(
        evidence,
        traces,
        archive,
        acknowledgement,
        now=now,
        process_provider=lambda: [],
    )

    assert report.rotated
    assert report.phase == "completed"
    assert report.evidence_checkpoint == (1, expected_head)
    assert report.trace_checkpoint == (0, "0" * 64)
    assert report.next_action == "done"
    assert report.published_directory is not None
    published_directory = Path(report.published_directory)
    evidence_manifest = json.loads(
        (published_directory / "evidence.manifest.json").read_text(encoding="utf-8")
    )
    prepared_event = json.loads(
        (published_directory.parent / "rotation-intent.jsonl")
        .read_text(encoding="utf-8").splitlines()[0]
    )
    assert evidence_manifest["format_version"] == 3
    assert evidence_manifest["rotation_id"] == report.rotation_id
    assert evidence_manifest["created_at_utc"] == prepared_event["created_at_utc"]
    assert evidence_manifest["created_at_utc"] == "2026-12-01T08:00:00Z"
    _assert_active_pair_verifies(evidence, traces, archive)

    restored = restore_paired_journals(archive, archive, tmp_path / "restored")
    assert restored.evidence_records_restored == 1
    assert restored.evidence_head_sha256 == expected_head
    assert restored.trace_records_restored == 0
    assert restored.traces_evidence_checked == 0


def test_paired_rotation_uses_one_durable_provenance_for_both_segments(
    tmp_path: Path,
) -> None:
    now = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
    evidence, traces = _journal_pair(tmp_path)
    _append_evidence(evidence)
    _append_trace(evidence, traces)
    acknowledgement = _maintenance_ack(
        tmp_path, evidence=evidence, traces=traces, now=now
    )
    archive = tmp_path / "archive"

    report = rotate_paired_journals(
        evidence,
        traces,
        archive,
        acknowledgement,
        now=now,
        process_provider=lambda: [],
    )
    assert report.published_directory is not None
    published_directory = Path(report.published_directory)
    evidence_manifest = json.loads(
        (published_directory / "evidence.manifest.json").read_text(encoding="utf-8")
    )
    trace_manifest = json.loads(
        (published_directory / "trace.manifest.json").read_text(encoding="utf-8")
    )
    prepared_event = json.loads(
        (published_directory.parent / "rotation-intent.jsonl")
        .read_text(encoding="utf-8").splitlines()[0]
    )

    assert evidence_manifest["format_version"] == 3
    assert trace_manifest["format_version"] == 3
    assert evidence_manifest["rotation_id"] == trace_manifest["rotation_id"]
    assert evidence_manifest["rotation_id"] == prepared_event["rotation_id"]
    assert evidence_manifest["created_at_utc"] == trace_manifest["created_at_utc"]
    assert evidence_manifest["created_at_utc"] == prepared_event["created_at_utc"]
    _assert_active_pair_verifies(evidence, traces, archive)


def test_paired_rotation_advances_verified_archive_chain_across_cycles(
    tmp_path: Path,
) -> None:
    now = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
    evidence, traces = _journal_pair(tmp_path)
    first_head = _append_evidence(evidence)
    acknowledgement = _maintenance_ack(
        tmp_path, evidence=evidence, traces=traces, now=now
    )
    archive = tmp_path / "archive"

    first = rotate_paired_journals(
        evidence,
        traces,
        archive,
        acknowledgement,
        now=now,
        process_provider=lambda: [],
    )
    assert first.evidence_checkpoint == (1, first_head)
    evidence_checkpoint, _ = load_verified_trusted_checkpoints(
        evidence, traces, archive
    )
    second_head = _append_evidence(
        evidence,
        trusted_checkpoint=evidence_checkpoint,
        source_id="warehouse-next",
        data_version="snapshot-43",
    )

    second = rotate_paired_journals(
        evidence,
        traces,
        archive,
        acknowledgement,
        now=now,
        process_provider=lambda: [],
    )

    assert second.rotated
    assert second.phase == "completed"
    assert second.evidence_checkpoint == (2, second_head)
    assert second.trace_checkpoint == (0, "0" * 64)
    _assert_active_pair_verifies(evidence, traces, archive)
    restored = restore_paired_journals(archive, archive, tmp_path / "restored")
    assert restored.evidence_records_restored == 2
    assert restored.evidence_head_sha256 == second_head
    assert restored.trace_records_restored == 0


@pytest.mark.parametrize(
    "crash_point",
    [
        "after_prepared",
        "after_snapshot",
        "after_segments_directory_published",
        "after_segments_published",
        "after_evidence_replaced",
        "after_trace_replaced",
    ],
)
def test_paired_rotation_recovers_idempotently_from_each_durable_boundary(
    tmp_path: Path,
    crash_point: str,
) -> None:
    now = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
    evidence, traces = _journal_pair(tmp_path)
    expected_head = _append_evidence(evidence)
    _append_trace(evidence, traces)
    acknowledgement = _maintenance_ack(
        tmp_path, evidence=evidence, traces=traces, now=now
    )
    archive = tmp_path / "archive"
    injected = False

    def fail_once(point: str) -> None:
        nonlocal injected
        if point == crash_point and not injected:
            injected = True
            raise RuntimeError(f"simulated interruption at {point}")

    with pytest.raises(RuntimeError, match="simulated interruption"):
        rotate_paired_journals(
            evidence,
            traces,
            archive,
            acknowledgement,
            now=now,
            process_provider=lambda: [],
            fault_injector=fail_once,
        )
    assert injected

    recovered = recover_paired_journal_rotations(
        evidence,
        traces,
        archive,
        acknowledgement,
        now=now,
        process_provider=lambda: [],
    )

    assert len(recovered) == 1
    assert recovered[0].phase == "completed"
    assert recovered[0].evidence_checkpoint == (1, expected_head)
    assert recovered[0].trace_checkpoint[0] == 1
    assert recovered[0].next_action == "done"
    _assert_active_pair_verifies(evidence, traces, archive)
    assert recover_paired_journal_rotations(
        evidence,
        traces,
        archive,
        acknowledgement,
        now=now,
        process_provider=lambda: [],
    ) == ()



def test_paired_rotation_recovers_after_archive_manifest_disk_full(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
    evidence, traces = _journal_pair(tmp_path)
    expected_head = _append_evidence(evidence)
    acknowledgement = _maintenance_ack(
        tmp_path, evidence=evidence, traces=traces, now=now
    )
    archive = tmp_path / "archive"
    original_rows = (
        _journal_rows(evidence, "evidence_journal"),
        _journal_rows(traces, "decision_trace_journal"),
    )
    original_fsync = rotation_module.fsync_file
    failed = False

    def fail_manifest_once(path: Path) -> None:
        nonlocal failed
        if path.name == "evidence.manifest.json" and not failed:
            failed = True
            raise OSError(errno.ENOSPC, "simulated archive disk full")
        original_fsync(path)

    monkeypatch.setattr(rotation_module, "fsync_file", fail_manifest_once)
    with pytest.raises(OSError, match="simulated archive disk full"):
        rotate_paired_journals(
            evidence,
            traces,
            archive,
            acknowledgement,
            now=now,
            process_provider=lambda: [],
        )
    assert failed
    assert (
        _journal_rows(evidence, "evidence_journal"),
        _journal_rows(traces, "decision_trace_journal"),
    ) == original_rows

    monkeypatch.setattr(rotation_module, "fsync_file", original_fsync)
    recovered = recover_paired_journal_rotations(
        evidence,
        traces,
        archive,
        acknowledgement,
        now=now,
        process_provider=lambda: [],
    )
    assert len(recovered) == 1
    assert recovered[0].phase == "completed"
    assert recovered[0].evidence_checkpoint == (1, expected_head)
    _assert_active_pair_verifies(evidence, traces, archive)


@pytest.mark.skipif(os.name == "nt", reason="POSIX archive-root mode bits")
def test_paired_rotation_refuses_group_or_other_writable_archive_root(
    tmp_path: Path,
) -> None:
    now = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
    evidence, traces = _journal_pair(tmp_path)
    _append_evidence(evidence)
    acknowledgement = _maintenance_ack(
        tmp_path, evidence=evidence, traces=traces, now=now
    )
    archive = tmp_path / "archive"
    archive.mkdir(mode=0o700)
    archive.chmod(0o777)
    original_bytes = (evidence.read_bytes(), traces.read_bytes())

    with pytest.raises(PermissionError, match="group/other writable"):
        rotate_paired_journals(
            evidence,
            traces,
            archive,
            acknowledgement,
            now=now,
            process_provider=lambda: [],
        )

    assert (evidence.read_bytes(), traces.read_bytes()) == original_bytes


def test_paired_rotation_preserves_wal_mode_for_both_active_journals(
    tmp_path: Path,
) -> None:
    now = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
    evidence, traces = _journal_pair(tmp_path)
    for path in (evidence, traces):
        connection = sqlite3.connect(path)
        try:
            mode = connection.execute("PRAGMA journal_mode=WAL").fetchone()
            assert mode is not None and str(mode[0]).lower() == "wal"
        finally:
            connection.close()
    _append_evidence(evidence)
    acknowledgement = _maintenance_ack(
        tmp_path, evidence=evidence, traces=traces, now=now
    )

    rotate_paired_journals(
        evidence,
        traces,
        tmp_path / "archive",
        acknowledgement,
        now=now,
        process_provider=lambda: [],
    )

    for path in (evidence, traces):
        connection = sqlite3.connect(path)
        try:
            mode = connection.execute("PRAGMA journal_mode").fetchone()
            assert mode is not None and str(mode[0]).lower() == "wal"
        finally:
            connection.close()
        assert not Path(f"{path}-wal").exists()
        assert not Path(f"{path}-shm").exists()
    _assert_active_pair_verifies(evidence, traces, tmp_path / "archive")


def test_paired_rotation_is_noop_when_both_journals_are_at_verified_genesis(
    tmp_path: Path,
) -> None:
    now = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
    evidence, traces = _journal_pair(tmp_path)
    acknowledgement = _maintenance_ack(
        tmp_path, evidence=evidence, traces=traces, now=now
    )

    archive = tmp_path / "archive"
    report = rotate_paired_journals(
        evidence,
        traces,
        archive,
        acknowledgement,
        now=now,
    )

    assert not report.rotated
    assert report.phase == "no_changes"
    assert report.next_action == "done"
    assert not list(archive.glob("rotation-*"))
    assert recover_paired_journal_rotations(
        evidence,
        traces,
        archive,
        acknowledgement,
        now=now,
    ) == ()



def _rotation_quota(
    limit: int,
) -> tuple[StorageAdmissionController, dict[str, str | Path]]:
    policy = StorageQuotaPolicy.from_document({
        "schema_version": 1,
        "default_limit_bytes": limit,
        "tenant_limits": {},
    })
    artifacts: dict[str, str | Path] = {
        "evidence_journal": "evidence.sqlite",
        "decision_trace_journal": "traces.sqlite",
        "journal_archives": "archive",
    }
    return StorageAdmissionController(policy), artifacts


def test_paired_rotation_reserves_and_verifies_archive_bytes(tmp_path: Path) -> None:
    now = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
    evidence, traces = _journal_pair(tmp_path)
    _append_evidence(evidence)
    acknowledgement = _maintenance_ack(
        tmp_path, evidence=evidence, traces=traces, now=now
    )
    archive = tmp_path / "archive"
    archive.mkdir()
    controller, artifacts = _rotation_quota(64 * 1024 * 1024)
    before = inspect_tenant_usage(tmp_path, artifacts)["total_logical_bytes"]
    reservation = controller.reserve("tenant-a", tmp_path, artifacts, 0)

    with reservation:
        report = rotate_paired_journals(
            evidence,
            traces,
            archive,
            acknowledgement,
            now=now,
            process_provider=lambda: [],
            storage_reservation=reservation,
        )

    after = inspect_tenant_usage(tmp_path, artifacts)["total_logical_bytes"]
    assert report.rotated
    assert after > before
    assert after <= 64 * 1024 * 1024
    assert controller.reserved_bytes("tenant-a") == 0


def test_paired_rotation_quota_denial_leaves_no_partial_rotation(
    tmp_path: Path,
) -> None:
    now = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
    evidence, traces = _journal_pair(tmp_path)
    _append_evidence(evidence)
    acknowledgement = _maintenance_ack(
        tmp_path, evidence=evidence, traces=traces, now=now
    )
    archive = tmp_path / "archive"
    archive.mkdir()
    _, artifacts = _rotation_quota(64 * 1024 * 1024)
    used = inspect_tenant_usage(tmp_path, artifacts)["total_logical_bytes"]
    requested = evidence.stat().st_size + traces.stat().st_size + (1 << 20)
    controller, artifacts = _rotation_quota(used + requested - 1)
    reservation = controller.reserve("tenant-a", tmp_path, artifacts, 0)

    with pytest.raises(ValueError, match="tenant storage quota exceeded"), reservation:
        rotate_paired_journals(
            evidence,
            traces,
            archive,
            acknowledgement,
            now=now,
            process_provider=lambda: [],
            storage_reservation=reservation,
        )

    assert list(archive.iterdir()) == []
    assert controller.reserved_bytes("tenant-a") == 0


def test_paired_rotation_without_changes_does_not_consume_quota(
    tmp_path: Path,
) -> None:
    now = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
    evidence, traces = _journal_pair(tmp_path)
    acknowledgement = _maintenance_ack(
        tmp_path, evidence=evidence, traces=traces, now=now
    )
    archive = tmp_path / "archive"
    archive.mkdir()
    controller, artifacts = _rotation_quota(1)
    reservation = controller.reserve("tenant-a", tmp_path, artifacts, 0)

    with reservation:
        report = rotate_paired_journals(
            evidence,
            traces,
            archive,
            acknowledgement,
            now=now,
            process_provider=lambda: [],
            storage_reservation=reservation,
        )

    assert not report.rotated
    assert report.phase == "no_changes"
    assert list(archive.iterdir()) == []
    assert controller.reserved_bytes("tenant-a") == 0



def test_pending_rotation_recovery_rechecks_quota_before_unpublished_segments(
    tmp_path: Path,
) -> None:
    now = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
    evidence, traces = _journal_pair(tmp_path)
    _append_evidence(evidence)
    acknowledgement = _maintenance_ack(
        tmp_path, evidence=evidence, traces=traces, now=now
    )
    archive = tmp_path / "archive"
    archive.mkdir()
    injected = False

    def stop_after_intent(point: str) -> None:
        nonlocal injected
        if point == "after_prepared" and not injected:
            injected = True
            raise RuntimeError("simulated stop after durable intent")

    with pytest.raises(RuntimeError, match="simulated stop"):
        rotate_paired_journals(
            evidence,
            traces,
            archive,
            acknowledgement,
            now=now,
            process_provider=lambda: [],
            fault_injector=stop_after_intent,
        )
    assert injected
    rotation_directories = list(archive.glob("rotation-*"))
    assert len(rotation_directories) == 1
    rotation_directory = rotation_directories[0]
    assert (rotation_directory / "rotation-intent.jsonl").is_file()

    _, artifacts = _rotation_quota(64 * 1024 * 1024)
    used = inspect_tenant_usage(tmp_path, artifacts)["total_logical_bytes"]
    requested = evidence.stat().st_size + traces.stat().st_size + (1 << 20)
    denied_controller, artifacts = _rotation_quota(used + requested - 1)
    denied_reservation = denied_controller.reserve(
        "tenant-a", tmp_path, artifacts, 0
    )
    with pytest.raises(ValueError, match="tenant storage quota exceeded"), denied_reservation:
        recover_paired_journal_rotations(
            evidence,
            traces,
            archive,
            acknowledgement,
            now=now,
            process_provider=lambda: [],
            storage_reservation=denied_reservation,
        )
    assert not (rotation_directory / "segments").exists()
    assert not (rotation_directory / ".segments-staging").exists()
    assert denied_controller.reserved_bytes("tenant-a") == 0

    allowed_controller, artifacts = _rotation_quota(64 * 1024 * 1024)
    allowed_reservation = allowed_controller.reserve(
        "tenant-a", tmp_path, artifacts, 0
    )
    with allowed_reservation:
        recovered = recover_paired_journal_rotations(
            evidence,
            traces,
            archive,
            acknowledgement,
            now=now,
            process_provider=lambda: [],
            storage_reservation=allowed_reservation,
        )
    assert len(recovered) == 1
    assert recovered[0].phase == "completed"
    assert (rotation_directory / "segments").is_dir()
    assert allowed_controller.reserved_bytes("tenant-a") == 0

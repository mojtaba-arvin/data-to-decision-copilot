import os
from pathlib import Path

import pytest

from d2d.core.contracts import Confidence, Decision, DecisionClaim
from d2d.core.decision_trace import create_decision_trace
from d2d.core.decision_trace_store import SQLiteDecisionTraceStore
from d2d.core.evidence import create_execution_evidence
from d2d.core.evidence_store import SQLiteEvidenceStore
from d2d.core.journal_restore import (
    backup_paired_journals,
    restore_paired_journals,
    verify_paired_journal_archives,
)
from d2d.core.sql_executor import QueryResult


def _empty_journal_pair(directory: Path) -> tuple[Path, Path]:
    evidence = directory / "evidence.sqlite"
    traces = directory / "traces.sqlite"
    SQLiteEvidenceStore(evidence)
    SQLiteDecisionTraceStore(traces)
    return evidence, traces


def test_paired_backup_and_restore_round_trip_empty_genesis_journals(
    tmp_path: Path,
) -> None:
    evidence, traces = _empty_journal_pair(tmp_path)
    archive = tmp_path / "archive"

    backup = backup_paired_journals(evidence, traces, archive)
    restored = restore_paired_journals(
        archive / "evidence",
        archive / "traces",
        tmp_path / "restored",
    )

    assert backup.evidence_records == 0
    assert backup.trace_records == 0
    assert backup.traces_evidence_checked == 0
    assert restored.evidence_records_restored == 0
    assert restored.trace_records_restored == 0
    assert SQLiteEvidenceStore(tmp_path / "restored" / "evidence.sqlite").verify().valid
    assert SQLiteDecisionTraceStore(tmp_path / "restored" / "decision-traces.sqlite").verify().valid


def test_paired_backup_manifest_fsync_failure_does_not_publish_or_leave_staging(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    evidence, traces = _empty_journal_pair(tmp_path)
    destination = tmp_path / "backup-fsync-failure"

    def fail_manifest_fsync(path: Path) -> None:
        if path.name == "segment-000001.manifest.json":
            raise OSError("simulated backup manifest fsync failure")
        descriptor = os.open(path, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)

    monkeypatch.setattr("d2d.core.journal_restore._fsync_file", fail_manifest_fsync)

    with pytest.raises(OSError, match="backup manifest fsync failure"):
        backup_paired_journals(evidence, traces, destination)

    assert not destination.exists()
    assert not list(tmp_path.glob(".backup-fsync-failure.backup-*"))


def test_paired_backup_no_replace_race_preserves_operator_destination(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    evidence, traces = _empty_journal_pair(tmp_path)
    destination = tmp_path / "backup-race"

    def race_with_operator_directory(source: Path, target: Path) -> None:
        target.mkdir()
        (target / "operator.txt").write_text("preserve", encoding="utf-8")
        raise FileExistsError(target)

    monkeypatch.setattr(
        "d2d.core.journal_restore._rename_directory_no_replace",
        race_with_operator_directory,
    )

    with pytest.raises(FileExistsError):
        backup_paired_journals(evidence, traces, destination)

    assert (destination / "operator.txt").read_text(encoding="utf-8") == "preserve"
    assert not list(tmp_path.glob(".backup-race.backup-*"))


def test_paired_backup_parent_fsync_failure_keeps_complete_published_bundle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    evidence, traces = _empty_journal_pair(tmp_path)
    destination = tmp_path / "backup-parent-fsync-failure"
    def fail_parent_fsync(path: Path) -> None:
        if path == destination.parent:
            raise OSError("simulated backup parent directory fsync failure")
        if os.name == "nt":
            return
        descriptor = os.open(path, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)

    monkeypatch.setattr("d2d.core.journal_restore._fsync_directory", fail_parent_fsync)

    with pytest.raises(OSError, match="backup parent directory fsync failure"):
        backup_paired_journals(evidence, traces, destination)

    assert (destination / "evidence" / "segment-000001.sqlite").is_file()
    assert (destination / "evidence" / "segment-000001.manifest.json").is_file()
    assert (destination / "traces" / "segment-000001.sqlite").is_file()
    assert (destination / "traces" / "segment-000001.manifest.json").is_file()
    assert not list(tmp_path.glob(".backup-parent-fsync-failure.backup-*"))



def test_paired_archive_verification_is_read_only_and_checks_both_genesis_chains(
    tmp_path: Path,
) -> None:
    evidence, traces = _empty_journal_pair(tmp_path)
    archive = tmp_path / "archive"
    backup_paired_journals(evidence, traces, archive)
    before = {
        path.relative_to(archive): path.read_bytes()
        for path in archive.rglob("*")
        if path.is_file()
    }

    report = verify_paired_journal_archives(archive / "evidence", archive / "traces")

    after = {
        path.relative_to(archive): path.read_bytes()
        for path in archive.rglob("*")
        if path.is_file()
    }
    assert report.evidence_segments_checked == 1
    assert report.evidence_records_verified == 0
    assert report.trace_segments_checked == 1
    assert report.trace_records_verified == 0
    assert report.traces_evidence_checked == 0
    assert report.evidence_head_sha256 == "0" * 64
    assert report.trace_head_sha256 == "0" * 64
    assert report.evidence_manifest_sha256
    assert report.trace_manifest_sha256
    shared_root_report = verify_paired_journal_archives(archive, archive)
    assert shared_root_report.evidence_manifest_sha256 == report.evidence_manifest_sha256
    assert shared_root_report.trace_manifest_sha256 == report.trace_manifest_sha256
    assert after == before



def test_paired_archive_verification_checks_nonempty_cross_journal_history(
    tmp_path: Path,
) -> None:
    evidence_path = tmp_path / "live-evidence.sqlite"
    trace_path = tmp_path / "live-traces.sqlite"
    evidence_store = SQLiteEvidenceStore(evidence_path)
    trace_store = SQLiteDecisionTraceStore(trace_path)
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
        source_id="warehouse",
        schema_fingerprint="a" * 64,
        execution_ms=1.0,
        data_version="snapshot-42",
    )
    evidence_store.append(evidence)
    decision = Decision(
        action="Review replenishment",
        rationale="Observed stock is below the configured threshold.",
        evidence_ids=(evidence.evidence_id,),
        confidence=Confidence.MEDIUM,
    )
    claim = DecisionClaim(
        claim_id="claim-stock-7",
        statement="Observed stock is below the configured threshold.",
        evidence_ids=(evidence.evidence_id,),
    )
    trace = create_decision_trace(
        question="Which items need replenishment review?",
        decision=decision,
        claims=(claim,),
        planner_version="planner-1.2.0",
        policy_version="inventory-policy-3",
        evidence_store=evidence_store,
    )
    trace_store.append(trace)

    archive = tmp_path / "nonempty-archive"
    backup_paired_journals(evidence_path, trace_path, archive)
    before = {
        path.relative_to(archive): path.read_bytes()
        for path in archive.rglob("*")
        if path.is_file()
    }

    report = verify_paired_journal_archives(
        archive / "evidence",
        archive / "traces",
    )

    after = {
        path.relative_to(archive): path.read_bytes()
        for path in archive.rglob("*")
        if path.is_file()
    }
    assert report.evidence_segments_checked == 1
    assert report.evidence_records_verified == 1
    assert report.trace_segments_checked == 1
    assert report.trace_records_verified == 1
    assert report.traces_evidence_checked == 1
    assert report.evidence_head_sha256 != "0" * 64
    assert report.trace_head_sha256 != "0" * 64
    assert after == before

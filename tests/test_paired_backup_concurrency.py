"""Deterministic concurrency regressions for paired journal snapshots."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from d2d.core.contracts import (
    Confidence,
    Decision,
    DecisionClaim,
    DecisionTrace,
    Evidence,
)
from d2d.core.decision_trace import create_decision_trace
from d2d.core.decision_trace_store import SQLiteDecisionTraceStore
from d2d.core.evidence import create_execution_evidence
from d2d.core.evidence_store import SQLiteEvidenceStore
from d2d.core.journal_restore import backup_paired_journals, restore_paired_journals
from d2d.core.sql_executor import QueryResult
import d2d.core.journal_restore as journal_restore


def make_evidence(value: int) -> Evidence:
    return create_execution_evidence(
        sql=f"SELECT {value} AS value",
        dialect="duckdb",
        result=QueryResult(
            columns=("value",),
            rows=((value,),),
            captured_rows=1,
            output_bytes=20,
            truncated=False,
        ),
        source_id="warehouse",
        schema_fingerprint="a" * 64,
        execution_ms=1.0,
        data_version="snapshot-42",
    )


def make_trace(evidence_store: SQLiteEvidenceStore, value: int) -> DecisionTrace:
    evidence = make_evidence(value)
    evidence_store.append(evidence)
    decision = Decision(
        action="Review replenishment",
        rationale="Observed stock is below the configured threshold.",
        evidence_ids=(evidence.evidence_id,),
        confidence=Confidence.MEDIUM,
    )
    claim = DecisionClaim(
        claim_id=f"claim-stock-{value}",
        statement="Observed stock is below the configured threshold.",
        evidence_ids=(evidence.evidence_id,),
    )
    return create_decision_trace(
        question="Which items need replenishment review?",
        decision=decision,
        claims=(claim,),
        planner_version="planner-1.2.0",
        policy_version="inventory-policy-3",
        evidence_store=evidence_store,
    )


def test_paired_backup_rejects_concurrent_cross_snapshot_append(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    evidence_path = tmp_path / "live-evidence.sqlite"
    trace_path = tmp_path / "live-traces.sqlite"
    evidence_store = SQLiteEvidenceStore(evidence_path)
    trace_store = SQLiteDecisionTraceStore(trace_path)
    trace_store.append(make_trace(evidence_store, 1))
    destination = tmp_path / "must-not-publish"

    original_backup = SQLiteDecisionTraceStore.backup

    def append_referencing_trace_between_snapshots(
        store: SQLiteDecisionTraceStore,
        snapshot_path: str | Path,
    ):
        # The Evidence online backup has completed. Run a real writer on another
        # thread and wait for its commit before taking the Trace online backup.
        def concurrent_writer() -> None:
            live_evidence = SQLiteEvidenceStore(evidence_path)
            trace = make_trace(live_evidence, 2)
            SQLiteDecisionTraceStore(trace_path).append(trace)

        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(concurrent_writer).result(timeout=10)
        return original_backup(store, snapshot_path)

    monkeypatch.setattr(
        SQLiteDecisionTraceStore,
        "backup",
        append_referencing_trace_between_snapshots,
    )

    with pytest.raises(
        ValueError,
        match="paired journal backup failed trace/evidence verification",
    ):
        backup_paired_journals(evidence_path, trace_path, destination)

    assert not destination.exists()
    assert list(tmp_path.glob(".must-not-publish.backup-*")) == []
    live_evidence = SQLiteEvidenceStore(evidence_path)
    live_traces = SQLiteDecisionTraceStore(trace_path)
    assert live_evidence.count() == 2
    assert live_evidence.verify().valid
    assert live_traces.count() == 2
    assert live_traces.verify(evidence_store=live_evidence).valid


def test_paired_backup_publishes_a_consistent_older_restore_point_during_append(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    evidence_path = tmp_path / "live-evidence.sqlite"
    trace_path = tmp_path / "live-traces.sqlite"
    evidence_store = SQLiteEvidenceStore(evidence_path)
    trace_store = SQLiteDecisionTraceStore(trace_path)
    original_trace = make_trace(evidence_store, 10)
    trace_store.append(original_trace)
    destination = tmp_path / "consistent-backup"

    original_backup = SQLiteDecisionTraceStore.backup

    def append_unreferenced_evidence_between_snapshots(
        store: SQLiteDecisionTraceStore,
        snapshot_path: str | Path,
    ):
        # The Evidence snapshot is already fixed. A later Evidence-only append
        # must not make the older Evidence + Trace pair internally inconsistent.
        def concurrent_writer() -> None:
            SQLiteEvidenceStore(evidence_path).append(make_evidence(11))

        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(concurrent_writer).result(timeout=10)
        return original_backup(store, snapshot_path)

    monkeypatch.setattr(
        SQLiteDecisionTraceStore,
        "backup",
        append_unreferenced_evidence_between_snapshots,
    )

    report = backup_paired_journals(evidence_path, trace_path, destination)
    assert report.evidence_records == 1
    assert report.trace_records == 1
    assert report.traces_evidence_checked == 1
    assert SQLiteEvidenceStore(evidence_path).count() == 2

    restored_directory = tmp_path / "restored-consistent-pair"
    restored = restore_paired_journals(
        destination / "evidence",
        destination / "traces",
        restored_directory,
    )
    restored_evidence = SQLiteEvidenceStore(restored_directory / "evidence.sqlite")
    restored_traces = SQLiteDecisionTraceStore(
        restored_directory / "decision-traces.sqlite"
    )
    assert restored.evidence_records_restored == 1
    assert restored.trace_records_restored == 1
    assert restored.traces_evidence_checked == 1
    assert restored_evidence.count() == 1
    assert restored_traces.count() == 1
    assert restored_evidence.verify().valid
    assert restored_traces.verify(evidence_store=restored_evidence).valid
    assert restored_traces.replay(
        original_trace.trace_id,
        evidence_store=restored_evidence,
        expected_schema_fingerprints={"warehouse": "a" * 64},
    ) == original_trace

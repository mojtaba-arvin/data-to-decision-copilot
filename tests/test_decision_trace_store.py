import hashlib
import json
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import pytest

import d2d.core.journal_restore as journal_restore
from d2d.cli import main
from d2d.core.contracts import (
    Confidence,
    Decision,
    DecisionAssumption,
    DecisionClaim,
    DecisionTrace,
    Evidence,
)
from d2d.core.decision_trace import (
    create_decision_trace,
    metric_result_claim_id,
    parse_metric_result_claim_id,
)
from d2d.core.decision_trace_store import SQLiteDecisionTraceStore
from d2d.core.evidence import create_execution_evidence
from d2d.core.evidence_store import SQLiteEvidenceStore
from d2d.core.journal_chain import GENESIS, restore_archive_chain
from d2d.core.journal_restore import restore_paired_journals
from d2d.core.sql_executor import QueryResult


def make_evidence(value: int = 7) -> Evidence:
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


def make_trace(evidence_store: SQLiteEvidenceStore, value: int = 7) -> DecisionTrace:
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


def test_trace_persists_and_replays_after_store_reopen(tmp_path: Path):
    evidence_store = SQLiteEvidenceStore(tmp_path / "evidence.sqlite")
    trace = make_trace(evidence_store)
    path = tmp_path / "traces.sqlite"

    assert SQLiteDecisionTraceStore(path).append(trace) == 1
    reopened = SQLiteDecisionTraceStore(path)
    assert reopened.get(trace.trace_id) == trace
    replayed = reopened.replay(
        trace.trace_id,
        evidence_store=evidence_store,
        expected_schema_fingerprints={"warehouse": "a" * 64},
    )
    assert replayed == trace
    report = reopened.verify(evidence_store=evidence_store)
    assert report.valid
    assert report.records_checked == 1
    assert report.evidence_checked == 1


def test_trace_journal_persists_metric_result_and_query_plan_references(tmp_path: Path):
    evidence_store = SQLiteEvidenceStore(tmp_path / "evidence.sqlite")
    evidence = create_execution_evidence(
        sql="SELECT 7 AS value",
        dialect="duckdb",
        result=QueryResult(
            columns=("value",),
            rows=((7,),),
            captured_rows=1,
            output_bytes=20,
            truncated=False,
        ),
        source_id="warehouse",
        schema_fingerprint="a" * 64,
        query_plan_sha256="b" * 64,
        execution_ms=1.0,
    )
    evidence_store.append(evidence)
    decision = Decision(
        action="Review replenishment",
        rationale="A versioned metric result supports the review.",
        evidence_ids=(evidence.evidence_id,),
        confidence=Confidence.MEDIUM,
    )
    claim = DecisionClaim(
        claim_id=metric_result_claim_id("inventory.stock-level", "1.2.0", "c" * 64),
        statement="The approved stock metric is below threshold.",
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
    path = tmp_path / "traces.sqlite"
    assert SQLiteDecisionTraceStore(path).append(trace) == 1
    reopened = SQLiteDecisionTraceStore(path)
    restored = reopened.get(trace.trace_id)
    assert restored == trace
    assert restored is not None
    assert evidence.query_plan_sha256 == "b" * 64
    assert restored.evidence[0].query_sha256 == evidence.query_sha256
    metric_reference = parse_metric_result_claim_id(restored.claims[0].claim_id)
    assert metric_reference is not None
    assert metric_reference.result_sha256 == "c" * 64
    assert reopened.replay(trace.trace_id, evidence_store=evidence_store) == trace
    assert reopened.verify(evidence_store=evidence_store).valid


def test_duplicate_trace_ids_are_rejected_atomically(tmp_path: Path):
    evidence_store = SQLiteEvidenceStore(tmp_path / "evidence.sqlite")
    trace = make_trace(evidence_store)
    store = SQLiteDecisionTraceStore(tmp_path / "traces.sqlite")
    store.append(trace)

    with pytest.raises(sqlite3.IntegrityError):
        store.append(trace)

    assert store.count() == 1
    assert store.verify().valid


def test_trace_journal_blocks_update_and_delete(tmp_path: Path):
    evidence_store = SQLiteEvidenceStore(tmp_path / "evidence.sqlite")
    trace = make_trace(evidence_store)
    store = SQLiteDecisionTraceStore(tmp_path / "traces.sqlite")
    store.append(trace)

    with closing(sqlite3.connect(store.path)) as connection:
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            connection.execute(
                "UPDATE decision_trace_journal SET payload = '{}' WHERE sequence = 1"
            )
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            connection.execute("DELETE FROM decision_trace_journal WHERE sequence = 1")


def test_concurrent_trace_appends_get_unique_ordered_sequences(tmp_path: Path):
    evidence_store = SQLiteEvidenceStore(tmp_path / "evidence.sqlite")
    traces = [make_trace(evidence_store, value) for value in range(1, 9)]
    store = SQLiteDecisionTraceStore(tmp_path / "traces.sqlite")

    with ThreadPoolExecutor(max_workers=8) as pool:
        sequences = list(pool.map(store.append, traces))

    assert sorted(sequences) == list(range(1, 9))
    assert store.count() == 8
    assert store.verify().valid


def test_verifier_detects_persisted_payload_tampering(tmp_path: Path):
    evidence_store = SQLiteEvidenceStore(tmp_path / "evidence.sqlite")
    trace = make_trace(evidence_store)
    store = SQLiteDecisionTraceStore(tmp_path / "traces.sqlite")
    store.append(trace)

    with closing(sqlite3.connect(store.path)) as connection:
        connection.execute("DROP TRIGGER decision_trace_no_update")
        connection.execute(
            "UPDATE decision_trace_journal SET payload = replace(payload, 'Review replenishment', 'Altered action')"
        )
        connection.commit()

    report = store.verify()
    assert not report.valid
    assert report.records_checked == 0
    assert report.error == "decision trace digest mismatch"


def test_replay_fails_closed_for_stale_schema(tmp_path: Path):
    evidence_store = SQLiteEvidenceStore(tmp_path / "evidence.sqlite")
    trace = make_trace(evidence_store)
    store = SQLiteDecisionTraceStore(tmp_path / "traces.sqlite")
    store.append(trace)

    with pytest.raises(ValueError, match="stale or unknown schema"):
        store.replay(
            trace.trace_id,
            evidence_store=evidence_store,
            expected_schema_fingerprints={"warehouse": "b" * 64},
        )


def test_append_rejects_modified_in_memory_trace(tmp_path: Path):
    evidence_store = SQLiteEvidenceStore(tmp_path / "evidence.sqlite")
    trace = make_trace(evidence_store)
    modified = trace.model_copy(update={"question": "A different question"})
    store = SQLiteDecisionTraceStore(tmp_path / "traces.sqlite")

    with pytest.raises(ValueError, match="digest mismatch"):
        store.append(modified)

    assert store.count() == 0



def test_verified_backup_preserves_trace_chain(tmp_path: Path) -> None:
    from d2d.core.contracts import DecisionClaim
    from d2d.core.decision_trace import create_decision_trace
    from d2d.core.evidence import create_execution_evidence
    from d2d.core.evidence_store import SQLiteEvidenceStore
    from d2d.core.sql_executor import QueryResult

    evidence_store = SQLiteEvidenceStore(tmp_path / "evidence.sqlite")
    evidence = create_execution_evidence(
        sql="SELECT 7 AS value", dialect="duckdb",
        result=QueryResult(columns=("value",), rows=((7,),), captured_rows=1,
                           output_bytes=8, truncated=False),
        source_id="warehouse", schema_fingerprint="a" * 64, execution_ms=1.0,
    )
    evidence_store.append(evidence)
    trace = create_decision_trace(
        question="What is the observed value?",
        decision=Decision(
            action="Review value", rationale="Observed value is 7.",
            evidence_ids=(evidence.evidence_id,), confidence=Confidence.LOW,
        ),
        claims=(DecisionClaim(
            claim_id="observed-value", statement="Observed value is 7.",
            evidence_ids=(evidence.evidence_id,),
        ),),
        planner_version="test-planner-v1", policy_version="test-policy-v1",
        evidence_store=evidence_store,
    )
    source = tmp_path / "traces.sqlite"
    store = SQLiteDecisionTraceStore(source)
    store.append(trace)
    destination = tmp_path / "backups" / "traces-001.sqlite"
    report = store.backup(destination)
    assert report.records == 1
    assert SQLiteDecisionTraceStore(destination).verify().valid
    assert store.count() == 1



def test_list_verifies_journal_before_returning_trace_summaries(tmp_path: Path) -> None:
    evidence_store = SQLiteEvidenceStore(tmp_path / "list-evidence.sqlite")
    trace = make_trace(evidence_store)
    store = SQLiteDecisionTraceStore(tmp_path / "list-traces.sqlite")
    store.append(trace)
    listed = store.list(evidence_store=evidence_store)
    assert [item.trace_id for item in listed] == [trace.trace_id]
    assert store.list(limit=10, evidence_store=evidence_store)[0].evidence[0].evidence_id == trace.evidence[0].evidence_id
    with pytest.raises(ValueError, match="limit"):
        store.list(limit=0, evidence_store=evidence_store)


def test_checkpoint_aware_verifier_accepts_non_genesis_trace_segment(tmp_path: Path):
    evidence_store = SQLiteEvidenceStore(tmp_path / "segment-evidence.sqlite")
    traces = [make_trace(evidence_store, value) for value in (1, 2)]
    store = SQLiteDecisionTraceStore(tmp_path / "segment-traces.sqlite")
    store.append(traces[0])
    store.append(traces[1])
    with closing(sqlite3.connect(store.path)) as connection:
        predecessor = connection.execute(
            "SELECT entry_sha256 FROM decision_trace_journal WHERE sequence = 1"
        ).fetchone()[0]
        connection.execute("DROP TRIGGER decision_trace_no_delete")
        connection.execute("DELETE FROM decision_trace_journal WHERE sequence = 1")
        connection.commit()

    report = store.verify_segment(
        start_sequence=2, previous_sha256=predecessor, evidence_store=evidence_store
    )
    assert report.valid
    assert report.records_checked == 1
    rejected = store.verify_segment(
        start_sequence=2, previous_sha256="0" * 64, evidence_store=evidence_store
    )
    assert not rejected.valid
    assert rejected.error == "previous-entry link mismatch"


def test_checkpoint_metadata_preserves_trace_sequence_after_archived_prefix(tmp_path: Path):
    evidence_store = SQLiteEvidenceStore(tmp_path / "checkpoint-trace-evidence.sqlite")
    traces = [make_trace(evidence_store, value) for value in (1, 2, 3)]
    store = SQLiteDecisionTraceStore(tmp_path / "checkpoint-traces.sqlite")
    store.append(traces[0])
    store.append(traces[1])
    assert store.initialize_checkpoint_metadata() == (0, "0" * 64)

    with closing(sqlite3.connect(store.path)) as connection:
        head = connection.execute(
            "SELECT entry_sha256 FROM decision_trace_journal WHERE sequence = 2"
        ).fetchone()[0]
        connection.execute("DROP TRIGGER decision_trace_no_delete")
        connection.execute("DELETE FROM decision_trace_journal")
        connection.execute(
            "CREATE TRIGGER decision_trace_no_delete "
            "BEFORE DELETE ON decision_trace_journal "
            "BEGIN SELECT RAISE(ABORT, 'decision trace journal is append-only'); END"
        )
        connection.execute(
            "UPDATE trace_store_meta SET value = '2' WHERE key = 'checkpoint_sequence'"
        )
        connection.execute(
            "UPDATE trace_store_meta SET value = ? WHERE key = 'checkpoint_sha256'", (head,)
        )
        connection.commit()

    assert not store.verify().valid
    with pytest.raises(RuntimeError, match="requires a trusted archive checkpoint"):
        store.append(traces[2])

    trusted_store = SQLiteDecisionTraceStore(
        store.path, trusted_checkpoint=(2, head)
    )
    assert trusted_store.verify().valid
    assert trusted_store.append(traces[2]) == 3
    assert trusted_store.verify().valid
    assert trusted_store.count() == 1


def test_trace_checkpoint_metadata_initialization_refuses_invalid_journal(tmp_path: Path):
    evidence_store = SQLiteEvidenceStore(tmp_path / "invalid-trace-evidence.sqlite")
    trace = make_trace(evidence_store)
    store = SQLiteDecisionTraceStore(tmp_path / "invalid-checkpoint-traces.sqlite")
    store.append(trace)
    with closing(sqlite3.connect(store.path)) as connection:
        connection.execute("DROP TRIGGER decision_trace_no_update")
        connection.execute(
            "UPDATE decision_trace_journal SET payload = '{}' WHERE sequence = 1"
        )
        connection.commit()

    with pytest.raises(ValueError, match="invalid journal"):
        store.initialize_checkpoint_metadata()
    with closing(sqlite3.connect(store.path)) as connection:
        keys = connection.execute(
            "SELECT COUNT(*) FROM trace_store_meta WHERE key LIKE 'checkpoint_%'"
        ).fetchone()[0]
    assert keys == 0



def _write_trace_segment_manifest(
    database: Path,
    manifest: Path,
    *,
    segment_id: str,
    previous_entry: str,
    previous_manifest: str,
) -> tuple[str, str]:
    with sqlite3.connect(database) as connection:
        rows = connection.execute(
            "SELECT sequence, previous_sha256, entry_sha256 "
            "FROM decision_trace_journal ORDER BY sequence"
        ).fetchall()
    payload = {
        "format_version": 2,
        "journal_kind": "decision_trace",
        "database_file": database.name,
        "schema_version": 1,
        "segment_id": segment_id,
        "first_sequence": int(rows[0][0]),
        "last_sequence": int(rows[-1][0]),
        "records": len(rows),
        "first_previous_sha256": previous_entry,
        "first_entry_sha256": str(rows[0][2]),
        "last_entry_sha256": str(rows[-1][2]),
        "previous_manifest_sha256": previous_manifest,
        "database_bytes": database.stat().st_size,
        "database_sha256": hashlib.sha256(database.read_bytes()).hexdigest(),
    }
    canonical = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    digest = hashlib.sha256(canonical).hexdigest()
    manifest.write_bytes(
        json.dumps(
            {**payload, "manifest_sha256": digest},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
        + b"\n"
    )
    return digest, str(rows[-1][2])


def test_restores_real_decision_trace_chain_and_replays_against_evidence(
    tmp_path: Path,
):
    archive = tmp_path / "trace-archive"
    archive.mkdir()
    evidence_store = SQLiteEvidenceStore(tmp_path / "evidence.sqlite")

    first_live = SQLiteDecisionTraceStore(tmp_path / "first-traces.sqlite")
    first_traces = [make_trace(evidence_store, value) for value in (1, 2)]
    for trace in first_traces:
        first_live.append(trace)
    first_live.initialize_checkpoint_metadata()
    first_database = archive / "trace-segment-1.sqlite"
    first_live.backup(first_database)
    first_manifest = archive / "trace-segment-1.manifest.json"
    first_manifest_hash, first_head = _write_trace_segment_manifest(
        first_database,
        first_manifest,
        segment_id="decision-trace-1",
        previous_entry=GENESIS,
        previous_manifest=GENESIS,
    )

    second_path = tmp_path / "second-traces.sqlite"
    SQLiteDecisionTraceStore(second_path)
    with sqlite3.connect(second_path) as connection:
        connection.executemany(
            "INSERT INTO trace_store_meta(key, value) VALUES (?, ?)",
            [
                ("checkpoint_schema_version", "1"),
                ("checkpoint_sequence", "2"),
                ("checkpoint_sha256", first_head),
            ],
        )
    second_live = SQLiteDecisionTraceStore(
        second_path, trusted_checkpoint=(2, first_head)
    )
    second_traces = [make_trace(evidence_store, value) for value in (3, 4)]
    for trace in second_traces:
        second_live.append(trace)
    second_database = archive / "trace-segment-2.sqlite"
    second_live.backup(second_database)
    second_manifest = archive / "trace-segment-2.manifest.json"
    _write_trace_segment_manifest(
        second_database,
        second_manifest,
        segment_id="decision-trace-2",
        previous_entry=first_head,
        previous_manifest=first_manifest_hash,
    )

    def verify_trace_segment(path: Path, start: int, previous: str):
        store = SQLiteDecisionTraceStore(
            path, trusted_checkpoint=(start - 1, previous)
        )
        return store.verify_segment(
            start_sequence=start, previous_sha256=previous
        )

    destination = tmp_path / "restored-decision-traces.sqlite"
    report = restore_archive_chain(
        [(first_database, first_manifest), (second_database, second_manifest)],
        destination,
        journal_kind="decision_trace",
        schema_version=1,
        verify_segment=verify_trace_segment,
    )

    assert report.records_restored == 4
    assert report.last_sequence == 4
    restored = SQLiteDecisionTraceStore(destination)
    verification = restored.verify(
        evidence_store=evidence_store,
        expected_schema_fingerprints={"warehouse": "a" * 64},
    )
    assert verification.valid
    assert verification.records_checked == 4
    assert verification.evidence_checked == 4
    for trace in first_traces + second_traces:
        assert restored.replay(
            trace.trace_id,
            evidence_store=evidence_store,
            expected_schema_fingerprints={"warehouse": "a" * 64},
        ) == trace



def _write_evidence_segment_manifest(
    database: Path,
    manifest: Path,
    *,
    segment_id: str,
    previous_entry: str,
    previous_manifest: str,
) -> tuple[str, str]:
    with sqlite3.connect(database) as connection:
        rows = connection.execute(
            "SELECT sequence, previous_sha256, entry_sha256 "
            "FROM evidence_journal ORDER BY sequence"
        ).fetchall()
    payload = {
        "format_version": 2,
        "journal_kind": "evidence",
        "database_file": database.name,
        "schema_version": 1,
        "segment_id": segment_id,
        "first_sequence": int(rows[0][0]),
        "last_sequence": int(rows[-1][0]),
        "records": len(rows),
        "first_previous_sha256": previous_entry,
        "first_entry_sha256": str(rows[0][2]),
        "last_entry_sha256": str(rows[-1][2]),
        "previous_manifest_sha256": previous_manifest,
        "database_bytes": database.stat().st_size,
        "database_sha256": hashlib.sha256(database.read_bytes()).hexdigest(),
    }
    canonical = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    digest = hashlib.sha256(canonical).hexdigest()
    manifest.write_bytes(
        json.dumps(
            {**payload, "manifest_sha256": digest},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
        + b"\n"
    )
    return digest, str(rows[-1][2])


def test_restores_paired_journals_and_replays_traces_against_restored_evidence(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
):
    archive = tmp_path / "paired-archive"
    evidence_archive = archive / "evidence"
    trace_archive = archive / "traces"
    evidence_archive.mkdir(parents=True)
    trace_archive.mkdir(parents=True)

    first_evidence = SQLiteEvidenceStore(tmp_path / "first-evidence.sqlite")
    first_traces = SQLiteDecisionTraceStore(tmp_path / "first-traces.sqlite")
    first_trace_records = [make_trace(first_evidence, value) for value in (11, 12)]
    for trace in first_trace_records:
        first_traces.append(trace)
    first_evidence.initialize_checkpoint_metadata()
    first_traces.initialize_checkpoint_metadata()

    evidence_one = evidence_archive / "segment-1.sqlite"
    first_evidence.backup(evidence_one)
    evidence_one_manifest = evidence_archive / "segment-1.manifest.json"
    evidence_one_digest, evidence_one_head = _write_evidence_segment_manifest(
        evidence_one,
        evidence_one_manifest,
        segment_id="paired-evidence-1",
        previous_entry=GENESIS,
        previous_manifest=GENESIS,
    )
    trace_one = trace_archive / "segment-1.sqlite"
    first_traces.backup(trace_one)
    trace_one_manifest = trace_archive / "segment-1.manifest.json"
    trace_one_digest, trace_one_head = _write_trace_segment_manifest(
        trace_one,
        trace_one_manifest,
        segment_id="paired-traces-1",
        previous_entry=GENESIS,
        previous_manifest=GENESIS,
    )

    second_evidence_path = tmp_path / "second-evidence.sqlite"
    SQLiteEvidenceStore(second_evidence_path)
    with sqlite3.connect(second_evidence_path) as connection:
        connection.executemany(
            "INSERT INTO journal_meta(key, value) VALUES (?, ?)",
            [
                ("checkpoint_schema_version", "1"),
                ("checkpoint_sequence", "2"),
                ("checkpoint_sha256", evidence_one_head),
            ],
        )
    second_evidence = SQLiteEvidenceStore(
        second_evidence_path, trusted_checkpoint=(2, evidence_one_head)
    )

    second_trace_path = tmp_path / "second-traces.sqlite"
    SQLiteDecisionTraceStore(second_trace_path)
    with sqlite3.connect(second_trace_path) as connection:
        connection.executemany(
            "INSERT INTO trace_store_meta(key, value) VALUES (?, ?)",
            [
                ("checkpoint_schema_version", "1"),
                ("checkpoint_sequence", "2"),
                ("checkpoint_sha256", trace_one_head),
            ],
        )
    second_traces = SQLiteDecisionTraceStore(
        second_trace_path, trusted_checkpoint=(2, trace_one_head)
    )
    second_trace_records = [make_trace(second_evidence, value) for value in (13, 14)]
    for trace in second_trace_records:
        second_traces.append(trace)

    evidence_two = evidence_archive / "segment-2.sqlite"
    second_evidence.backup(evidence_two)
    evidence_two_manifest = evidence_archive / "segment-2.manifest.json"
    _write_evidence_segment_manifest(
        evidence_two,
        evidence_two_manifest,
        segment_id="paired-evidence-2",
        previous_entry=evidence_one_head,
        previous_manifest=evidence_one_digest,
    )
    trace_two = trace_archive / "segment-2.sqlite"
    second_traces.backup(trace_two)
    trace_two_manifest = trace_archive / "segment-2.manifest.json"
    _write_trace_segment_manifest(
        trace_two,
        trace_two_manifest,
        segment_id="paired-traces-2",
        previous_entry=trace_one_head,
        previous_manifest=trace_one_digest,
    )

    restored_directory = tmp_path / "restored-pair"
    exit_code = main([
        "journal", "restore",
        "--evidence-archive", str(evidence_archive),
        "--trace-archive", str(trace_archive),
        "--output", str(restored_directory),
    ])
    assert exit_code == 0
    report = json.loads(capsys.readouterr().out)
    restored_evidence_path = restored_directory / "evidence.sqlite"
    restored_trace_path = restored_directory / "decision-traces.sqlite"
    restored_evidence = SQLiteEvidenceStore(restored_evidence_path)
    restored_traces = SQLiteDecisionTraceStore(restored_trace_path)
    assert report["evidence_records_restored"] == 4
    assert report["trace_records_restored"] == 4
    assert report["traces_evidence_checked"] == 4
    verification = restored_traces.verify(
        evidence_store=restored_evidence,
        expected_schema_fingerprints={"warehouse": "a" * 64},
    )
    assert verification.valid
    assert verification.records_checked == 4
    assert verification.evidence_checked == 4
    with pytest.raises(FileExistsError):
        restore_paired_journals(evidence_archive, trace_archive, restored_directory)

    unpublished = tmp_path / "unpublished-pair"

    def fail_publish(source: Path, destination: Path) -> None:
        raise PermissionError("injected atomic publication failure")

    monkeypatch.setattr(journal_restore, "_rename_directory_no_replace", fail_publish)
    with pytest.raises(PermissionError, match="injected atomic publication failure"):
        restore_paired_journals(evidence_archive, trace_archive, unpublished)
    assert not unpublished.exists()

    for trace in first_trace_records + second_trace_records:
        assert restored_traces.replay(
            trace.trace_id,
            evidence_store=restored_evidence,
            expected_schema_fingerprints={"warehouse": "a" * 64},
        ) == trace



def test_journal_backup_cli_creates_restoreable_paired_archive(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    evidence_path = tmp_path / "source-evidence.sqlite"
    trace_path = tmp_path / "source-traces.sqlite"
    evidence_store = SQLiteEvidenceStore(evidence_path)
    trace_store = SQLiteDecisionTraceStore(trace_path)
    trace = make_trace(evidence_store, 21)
    trace_store.append(trace)

    archive = tmp_path / "operator-backup"
    backup_exit = main([
        "journal", "backup",
        "--evidence-db", str(evidence_path),
        "--trace-db", str(trace_path),
        "--output", str(archive),
    ])
    assert backup_exit == 0
    backup_report = json.loads(capsys.readouterr().out)
    assert backup_report["evidence_records"] == 1
    assert backup_report["trace_records"] == 1
    assert backup_report["traces_evidence_checked"] == 1

    restored_directory = tmp_path / "operator-restore"
    restore_exit = main([
        "journal", "restore",
        "--evidence-archive", str(archive / "evidence"),
        "--trace-archive", str(archive / "traces"),
        "--output", str(restored_directory),
    ])
    assert restore_exit == 0
    capsys.readouterr()
    restored_evidence = SQLiteEvidenceStore(restored_directory / "evidence.sqlite")
    restored_traces = SQLiteDecisionTraceStore(
        restored_directory / "decision-traces.sqlite"
    )
    verification = restored_traces.verify(evidence_store=restored_evidence)
    assert verification.valid
    assert verification.records_checked == 1
    assert verification.evidence_checked == 1
    assert restored_traces.replay(
        trace.trace_id,
        evidence_store=restored_evidence,
        expected_schema_fingerprints={"warehouse": "a" * 64},
    ) == trace


def test_journal_backup_and_restore_support_empty_trace_genesis(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    evidence_path = tmp_path / "empty-trace-evidence.sqlite"
    trace_path = tmp_path / "empty-trace-traces.sqlite"
    evidence_store = SQLiteEvidenceStore(evidence_path)
    evidence_store.append(make_evidence(31))
    SQLiteDecisionTraceStore(trace_path)

    archive = tmp_path / "empty-trace-backup"
    assert main([
        "journal", "backup",
        "--evidence-db", str(evidence_path),
        "--trace-db", str(trace_path),
        "--output", str(archive),
    ]) == 0
    backup_report = json.loads(capsys.readouterr().out)
    assert backup_report["evidence_records"] == 1
    assert backup_report["trace_records"] == 0

    restored_directory = tmp_path / "empty-trace-restore"
    assert main([
        "journal", "restore",
        "--evidence-archive", str(archive / "evidence"),
        "--trace-archive", str(archive / "traces"),
        "--output", str(restored_directory),
    ]) == 0
    capsys.readouterr()
    restored_evidence = SQLiteEvidenceStore(restored_directory / "evidence.sqlite")
    restored_traces = SQLiteDecisionTraceStore(
        restored_directory / "decision-traces.sqlite"
    )
    assert restored_evidence.verify().valid
    assert restored_traces.verify(evidence_store=restored_evidence).valid
    assert restored_traces.count() == 0



def test_paired_backup_rejects_cross_snapshot_evidence_reference_skew(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    evidence_path = tmp_path / "live-evidence.sqlite"
    trace_path = tmp_path / "live-traces.sqlite"
    evidence_store = SQLiteEvidenceStore(evidence_path)
    SQLiteDecisionTraceStore(trace_path)
    destination = tmp_path / "must-not-publish"

    original_backup = SQLiteDecisionTraceStore.backup
    writer_thread: threading.Thread | None = None

    def append_trace_after_evidence_snapshot(
        store: SQLiteDecisionTraceStore,
        snapshot_path: str | Path,
    ):
        # Paired backup holds both cooperative writer locks. A normal SDK
        # writer must wait until the consistent pair has been published.
        def concurrent_writer() -> None:
            live_evidence = SQLiteEvidenceStore(evidence_path)
            trace = make_trace(live_evidence, 909)
            SQLiteDecisionTraceStore(trace_path).append(trace)

        nonlocal writer_thread
        writer_thread = threading.Thread(target=concurrent_writer)
        writer_thread.start()
        return original_backup(store, snapshot_path)

    monkeypatch.setattr(
        SQLiteDecisionTraceStore,
        "backup",
        append_trace_after_evidence_snapshot,
    )

    report = journal_restore.backup_paired_journals(
        evidence_path, trace_path, destination
    )
    assert writer_thread is not None
    writer_thread.join(timeout=2)
    assert not writer_thread.is_alive()

    assert destination.is_dir()
    assert report.evidence_records == 0
    assert report.trace_records == 0
    assert evidence_store.verify().valid
    assert SQLiteDecisionTraceStore(trace_path).verify().valid
    assert SQLiteEvidenceStore(evidence_path).count() == 1



@pytest.mark.parametrize("failure", ["disk_full", "publish"])
def test_paired_backup_does_not_publish_after_durability_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
):
    evidence_path = tmp_path / "failure-evidence.sqlite"
    trace_path = tmp_path / "failure-traces.sqlite"
    evidence_store = SQLiteEvidenceStore(evidence_path)
    trace_store = SQLiteDecisionTraceStore(trace_path)
    trace_store.append(make_trace(evidence_store, 910))
    destination = tmp_path / "unpublished-backup"

    if failure == "disk_full":
        def fail_fsync(path: Path) -> None:
            raise OSError(28, "injected disk full")

        monkeypatch.setattr(journal_restore, "_fsync_file", fail_fsync)
    else:
        def fail_publish(source: Path, target: Path) -> None:
            raise PermissionError("injected atomic publication failure")

        monkeypatch.setattr(journal_restore, "_rename_directory_no_replace", fail_publish)

    with pytest.raises(OSError):
        journal_restore.backup_paired_journals(
            evidence_path, trace_path, destination
        )

    assert not destination.exists()
    assert list(tmp_path.glob(".unpublished-backup.backup-*")) == []
    assert evidence_store.verify().valid
    assert trace_store.verify(evidence_store=evidence_store).valid



def test_paired_backup_includes_committed_wal_state(
    tmp_path: Path,
):
    evidence_path = tmp_path / "wal-evidence.sqlite"
    trace_path = tmp_path / "wal-traces.sqlite"
    evidence_store = SQLiteEvidenceStore(evidence_path)
    trace_store = SQLiteDecisionTraceStore(trace_path)

    # Keep a connection open so committed writes remain in WAL sidecars while
    # the paired backup runs; the online backup API must include those commits.
    evidence_wal = sqlite3.connect(evidence_path)
    trace_wal = sqlite3.connect(trace_path)
    try:
        assert evidence_wal.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
        assert trace_wal.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
        # Hold read snapshots open so SQLite cannot checkpoint away the WAL
        # pages while the independent store connections append committed rows.
        evidence_wal.execute("BEGIN")
        evidence_wal.execute("SELECT COUNT(*) FROM evidence_journal").fetchone()
        trace_wal.execute("BEGIN")
        trace_wal.execute("SELECT COUNT(*) FROM decision_trace_journal").fetchone()

        trace = make_trace(evidence_store, 911)
        trace_store.append(trace)
        evidence_sidecar = Path(f"{evidence_path}-wal")
        trace_sidecar = Path(f"{trace_path}-wal")
        assert evidence_sidecar.is_file() and evidence_sidecar.stat().st_size > 0
        assert trace_sidecar.is_file() and trace_sidecar.stat().st_size > 0

        archive = tmp_path / "wal-backup"
        report = journal_restore.backup_paired_journals(
            evidence_path, trace_path, archive
        )
        assert report.evidence_records == 1
        assert report.trace_records == 1
        assert report.traces_evidence_checked == 1

        restored_directory = tmp_path / "wal-restored"
        restored = restore_paired_journals(
            archive / "evidence", archive / "traces", restored_directory
        )
        restored_evidence = SQLiteEvidenceStore(
            restored_directory / "evidence.sqlite"
        )
        restored_traces = SQLiteDecisionTraceStore(
            restored_directory / "decision-traces.sqlite"
        )
        assert restored.evidence_records_restored == 1
        assert restored.trace_records_restored == 1
        assert restored.traces_evidence_checked == 1
        assert restored_traces.replay(
            trace.trace_id, evidence_store=restored_evidence
        ) == trace
    finally:
        evidence_wal.close()
        trace_wal.close()


def test_paired_backup_cleans_partial_second_snapshot_and_allows_safe_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
):
    evidence_path = tmp_path / "partial-evidence.sqlite"
    trace_path = tmp_path / "partial-traces.sqlite"
    evidence_store = SQLiteEvidenceStore(evidence_path)
    trace_store = SQLiteDecisionTraceStore(trace_path)
    trace_store.append(make_trace(evidence_store, 912))
    destination = tmp_path / "partial-write-backup"
    original_backup = SQLiteDecisionTraceStore.backup

    def fail_after_partial_write(
        store: SQLiteDecisionTraceStore, snapshot_path: str | Path,
    ) -> None:
        Path(snapshot_path).write_bytes(b"partial sqlite snapshot")
        raise OSError(28, "injected ENOSPC during second snapshot write")

    monkeypatch.setattr(SQLiteDecisionTraceStore, "backup", fail_after_partial_write)
    with pytest.raises(OSError, match="ENOSPC"):
        journal_restore.backup_paired_journals(
            evidence_path, trace_path, destination
        )

    assert not destination.exists()
    assert list(tmp_path.glob(".partial-write-backup.backup-*")) == []
    assert evidence_store.verify().valid
    assert trace_store.verify(evidence_store=evidence_store).valid

    monkeypatch.setattr(SQLiteDecisionTraceStore, "backup", original_backup)
    report = journal_restore.backup_paired_journals(
        evidence_path, trace_path, destination
    )
    assert report.evidence_records == 1
    assert report.trace_records == 1
    assert report.traces_evidence_checked == 1
    restored = tmp_path / "partial-write-restored"
    restore_paired_journals(
        destination / "evidence", destination / "traces", restored
    )
    restored_evidence = SQLiteEvidenceStore(restored / "evidence.sqlite")
    restored_traces = SQLiteDecisionTraceStore(restored / "decision-traces.sqlite")
    assert restored_evidence.verify().valid
    assert restored_traces.verify(evidence_store=restored_evidence).valid


def test_paired_backup_never_overwrites_previously_valid_backup(
    tmp_path: Path,
):
    evidence_path = tmp_path / "preserve-evidence.sqlite"
    trace_path = tmp_path / "preserve-traces.sqlite"
    evidence_store = SQLiteEvidenceStore(evidence_path)
    trace_store = SQLiteDecisionTraceStore(trace_path)
    trace_store.append(make_trace(evidence_store, 913))
    destination = tmp_path / "known-good-backup"

    journal_restore.backup_paired_journals(
        evidence_path, trace_path, destination
    )
    before = {
        path.relative_to(destination).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in destination.rglob("*")
        if path.is_file()
    }
    assert before

    with pytest.raises(FileExistsError):
        journal_restore.backup_paired_journals(
            evidence_path, trace_path, destination
        )

    after = {
        path.relative_to(destination).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in destination.rglob("*")
        if path.is_file()
    }
    assert after == before
    restored = tmp_path / "known-good-restored"
    restore_paired_journals(
        destination / "evidence", destination / "traces", restored
    )
    restored_evidence = SQLiteEvidenceStore(restored / "evidence.sqlite")
    restored_traces = SQLiteDecisionTraceStore(restored / "decision-traces.sqlite")
    assert restored_evidence.verify().valid
    assert restored_traces.verify(evidence_store=restored_evidence).valid

def test_decision_trace_store_rejects_unsupported_future_schema_version(tmp_path: Path) -> None:
    path = tmp_path / "future-traces.sqlite"
    SQLiteDecisionTraceStore(path)
    with closing(sqlite3.connect(path)) as connection:
        version = connection.execute(
            "SELECT value FROM trace_store_meta WHERE key = 'schema_version'"
        ).fetchone()[0]
        assert version == "1"
        connection.execute(
            "UPDATE trace_store_meta SET value = '999' WHERE key = 'schema_version'"
        )
        connection.commit()

    with pytest.raises(RuntimeError, match="unsupported decision trace schema version: 999"):
        SQLiteDecisionTraceStore(path)

    with closing(sqlite3.connect(path)) as connection:
        assert connection.execute(
            "SELECT value FROM trace_store_meta WHERE key = 'schema_version'"
        ).fetchone()[0] == "999"


def test_decision_trace_store_rejects_missing_schema_metadata_without_repair(
    tmp_path: Path,
) -> None:
    path = tmp_path / "unversioned-traces.sqlite"
    SQLiteDecisionTraceStore(path)
    with closing(sqlite3.connect(path)) as connection:
        connection.execute(
            "DELETE FROM trace_store_meta WHERE key = 'schema_version'"
        )
        connection.commit()

    with pytest.raises(
        RuntimeError,
        match="decision trace schema version metadata is missing or incomplete",
    ):
        SQLiteDecisionTraceStore(path)

    with closing(sqlite3.connect(path)) as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM trace_store_meta WHERE key = 'schema_version'"
        ).fetchone()[0] == 0



def test_decision_trace_store_rejects_missing_append_only_trigger_without_repair(
    tmp_path: Path,
) -> None:
    path = tmp_path / "missing-trigger-traces.sqlite"
    SQLiteDecisionTraceStore(path)
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("DROP TRIGGER decision_trace_no_delete")
        connection.commit()

    with pytest.raises(RuntimeError, match="append-only triggers are missing"):
        SQLiteDecisionTraceStore(path)

    with closing(sqlite3.connect(path)) as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM sqlite_master "
            "WHERE type = 'trigger' AND name = 'decision_trace_no_delete'"
        ).fetchone()[0] == 0



def test_decision_trace_store_rejects_malformed_table_columns_without_repair(
    tmp_path: Path,
) -> None:
    path = tmp_path / "malformed-traces.sqlite"
    SQLiteDecisionTraceStore(path)
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("ALTER TABLE decision_trace_journal DROP COLUMN entry_sha256")
        connection.commit()

    with pytest.raises(RuntimeError, match="decision trace schema mismatch: decision_trace_journal"):
        SQLiteDecisionTraceStore(path)

    with closing(sqlite3.connect(path)) as connection:
        columns = {
            str(row[1])
            for row in connection.execute("PRAGMA table_info(decision_trace_journal)")
        }
    assert "entry_sha256" not in columns


def test_trace_replay_rejects_changed_planner_and_policy_versions(tmp_path: Path):
    evidence_store = SQLiteEvidenceStore(tmp_path / "evidence.sqlite")
    trace = make_trace(evidence_store)
    trace_store = SQLiteDecisionTraceStore(tmp_path / "traces.sqlite")
    trace_store.append(trace)

    with pytest.raises(ValueError, match="planner version mismatch"):
        trace_store.replay(
            trace.trace_id,
            evidence_store=evidence_store,
            expected_planner_version="planner-2.0.0",
        )
    with pytest.raises(ValueError, match="policy version mismatch"):
        trace_store.replay(
            trace.trace_id,
            evidence_store=evidence_store,
            expected_policy_version="inventory-policy-4",
        )


def test_trace_extensions_round_trip_without_changing_legacy_payload(tmp_path: Path):
    evidence_store = SQLiteEvidenceStore(tmp_path / "evidence.sqlite")
    base = make_trace(evidence_store)
    decision = base.decision.model_copy(
        update={"constraints": ("Never write to the source system.",)}
    )
    assumption = DecisionAssumption(
        assumption_id="supplier-lead-time",
        statement="Supplier lead time remains within the planning window.",
        confidence=Confidence.MEDIUM,
    )
    trace = create_decision_trace(
        question=base.question,
        decision=decision,
        claims=base.claims,
        assumptions=(assumption,),
        planner_version=base.planner_version,
        policy_version=base.policy_version,
        evidence_store=evidence_store,
    )
    path = tmp_path / "traces.sqlite"
    store = SQLiteDecisionTraceStore(path)
    store.append(trace)

    with closing(sqlite3.connect(path)) as connection:
        payload = json.loads(
            connection.execute(
                "SELECT payload FROM decision_trace_journal WHERE trace_id = ?",
                (trace.trace_id,),
            ).fetchone()[0]
        )
        assert "assumptions" not in payload
        assert "constraints" not in payload["decision"]
        assert connection.execute(
            "SELECT COUNT(*) FROM decision_trace_extensions WHERE trace_id = ?",
            (trace.trace_id,),
        ).fetchone()[0] == 1

    loaded = store.get(trace.trace_id)
    assert loaded is not None
    assert loaded.assumptions == (assumption,)
    assert loaded.decision.constraints == ("Never write to the source system.",)
    assert store.verify(evidence_store=evidence_store).valid


def test_trace_extension_tampering_is_detected(tmp_path: Path):
    evidence_store = SQLiteEvidenceStore(tmp_path / "evidence.sqlite")
    base = make_trace(evidence_store)
    assumption = DecisionAssumption(
        assumption_id="supplier-lead-time",
        statement="Supplier lead time remains within the planning window.",
    )
    trace = create_decision_trace(
        question=base.question,
        decision=base.decision,
        claims=base.claims,
        assumptions=(assumption,),
        planner_version=base.planner_version,
        policy_version=base.policy_version,
        evidence_store=evidence_store,
    )
    path = tmp_path / "traces.sqlite"
    store = SQLiteDecisionTraceStore(path)
    store.append(trace)

    with closing(sqlite3.connect(path)) as connection:
        connection.execute("DROP TRIGGER decision_trace_extensions_no_update")
        connection.execute(
            "UPDATE decision_trace_extensions SET payload = replace(payload, 'planning window', 'new window')"
        )
        connection.commit()

    report = store.verify(evidence_store=evidence_store)
    assert not report.valid
    assert "extension digest mismatch" in (report.error or "")


def test_trace_extension_schema_migration_backfills_legacy_records(tmp_path: Path):
    evidence_store = SQLiteEvidenceStore(tmp_path / "evidence.sqlite")
    trace = make_trace(evidence_store)
    path = tmp_path / "legacy-traces.sqlite"
    store = SQLiteDecisionTraceStore(path)
    store.append(trace)

    with closing(sqlite3.connect(path)) as connection:
        connection.execute("DROP TRIGGER decision_trace_extensions_no_update")
        connection.execute("DROP TRIGGER decision_trace_extensions_no_delete")
        connection.execute("DROP TABLE decision_trace_extensions")
        connection.execute(
            "DELETE FROM trace_store_meta WHERE key IN "
            "('extensions_schema_version', 'extensions_checkpoint_sequence')"
        )
        connection.commit()

    migrated = SQLiteDecisionTraceStore(path)
    loaded = migrated.get(trace.trace_id)
    assert loaded is not None
    assert loaded.assumptions == ()
    assert loaded.decision.constraints == ()
    assert migrated.verify(evidence_store=evidence_store).valid


def test_trace_store_rejects_missing_extension_trigger_without_repair(tmp_path: Path):
    path = tmp_path / "missing-extension-trigger.sqlite"
    SQLiteDecisionTraceStore(path)
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("DROP TRIGGER decision_trace_extensions_no_delete")
        connection.commit()

    with pytest.raises(RuntimeError, match="extension append-only triggers are missing"):
        SQLiteDecisionTraceStore(path)


def test_trace_store_detects_missing_extension_record(tmp_path: Path):
    evidence_store = SQLiteEvidenceStore(tmp_path / "evidence.sqlite")
    trace = make_trace(evidence_store)
    path = tmp_path / "missing-extension.sqlite"
    store = SQLiteDecisionTraceStore(path)
    store.append(trace)

    with closing(sqlite3.connect(path)) as connection:
        connection.execute("DROP TRIGGER decision_trace_extensions_no_delete")
        connection.execute(
            "DELETE FROM decision_trace_extensions WHERE trace_id = ?",
            (trace.trace_id,),
        )
        connection.commit()

    report = store.verify(evidence_store=evidence_store)
    assert not report.valid
    assert "extension is missing" in (report.error or "")


def test_trace_store_backfills_traces_appended_by_legacy_writer_after_rollback(
    tmp_path: Path,
):
    evidence_store = SQLiteEvidenceStore(tmp_path / "evidence.sqlite")
    first = make_trace(evidence_store, value=7)
    second = make_trace(evidence_store, value=9)
    path = tmp_path / "rollback-traces.sqlite"
    store = SQLiteDecisionTraceStore(path)
    store.append(first)

    legacy_payload = second.model_dump(mode="json", exclude={"trace_sha256"})
    legacy_payload["decision"].pop("constraints", None)
    legacy_payload.pop("assumptions", None)
    payload = json.dumps(
        legacy_payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
        allow_nan=False,
    )
    record_hash = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    with closing(sqlite3.connect(path)) as connection:
        previous = connection.execute(
            "SELECT entry_sha256 FROM decision_trace_journal ORDER BY sequence DESC LIMIT 1"
        ).fetchone()[0]
        entry_hash = hashlib.sha256(
            json.dumps(
                {
                    "schema_version": 1,
                    "sequence": 2,
                    "trace_id": second.trace_id,
                    "record_sha256": record_hash,
                    "previous_sha256": previous,
                },
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                default=str,
                allow_nan=False,
            ).encode("utf-8")
        ).hexdigest()
        connection.execute(
            """
            INSERT INTO decision_trace_journal
            (sequence, trace_id, payload, record_sha256, previous_sha256, entry_sha256)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (2, second.trace_id, payload, record_hash, previous, entry_hash),
        )
        connection.commit()

    reopened = SQLiteDecisionTraceStore(path)
    loaded = reopened.get(second.trace_id)
    assert loaded is not None
    assert loaded.assumptions == ()
    assert loaded.decision.constraints == ()
    assert reopened.verify(evidence_store=evidence_store).valid

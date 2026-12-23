import os
import sqlite3
import stat
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import pytest

from d2d.core.contracts import Evidence
from d2d.core.evidence import create_execution_evidence
from d2d.core.evidence_store import SQLiteEvidenceStore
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
        source_id="test-source",
        schema_fingerprint="d" * 64,
        execution_ms=1.0,
    )


def test_legacy_evidence_serialization_omits_absent_query_plan_digest():
    item = make_evidence()
    legacy_payload = item.model_dump(mode="json")
    assert "query_plan_sha256" not in legacy_payload
    reloaded = Evidence.model_validate(legacy_payload)
    assert reloaded.model_dump(mode="json") == legacy_payload


def test_query_plan_digest_is_bound_into_evidence_journal(tmp_path: Path):
    item = create_execution_evidence(
        sql="SELECT 7 AS value",
        dialect="duckdb",
        result=QueryResult(
            columns=("value",),
            rows=((7,),),
            captured_rows=1,
            output_bytes=20,
            truncated=False,
        ),
        source_id="test-source",
        schema_fingerprint="d" * 64,
        query_plan_sha256="f" * 64,
        execution_ms=1.0,
    )
    store = SQLiteEvidenceStore(tmp_path / "evidence-with-plan.sqlite")
    assert store.append(item) == 1
    saved = store.get(item.evidence_id)
    assert saved is not None
    assert saved.query_plan_sha256 == "f" * 64
    assert "query_plan_sha256" not in saved.model_dump(mode="json")
    assert "d2d-query-plan-sha256:" in saved.sql
    assert store.verify().valid


def test_append_round_trip_and_verify(tmp_path: Path):
    store = SQLiteEvidenceStore(tmp_path / "evidence.sqlite")
    item = make_evidence()
    assert store.append(item) == 1
    assert store.get(item.evidence_id) == item
    assert store.count() == 1
    assert store.verify().valid


def test_duplicate_ids_are_rejected_atomically(tmp_path: Path):
    store = SQLiteEvidenceStore(tmp_path / "evidence.sqlite")
    item = make_evidence()
    store.append(item)
    with pytest.raises(sqlite3.IntegrityError):
        store.append(item)
    assert store.count() == 1
    assert store.verify().valid


def test_update_and_delete_are_blocked(tmp_path: Path):
    store = SQLiteEvidenceStore(tmp_path / "evidence.sqlite")
    store.append(make_evidence())
    with closing(sqlite3.connect(store.path)) as connection:
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            connection.execute("UPDATE evidence_journal SET payload = '{}' WHERE sequence = 1")
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            connection.execute("DELETE FROM evidence_journal WHERE sequence = 1")


def test_concurrent_appends_receive_unique_ordered_sequences(tmp_path: Path):
    store = SQLiteEvidenceStore(tmp_path / "evidence.sqlite")
    items = [make_evidence(index) for index in range(1, 9)]
    with ThreadPoolExecutor(max_workers=8) as pool:
        sequences = list(pool.map(store.append, items))
    assert sorted(sequences) == list(range(1, 9))
    assert store.count() == 8
    assert store.verify().valid


def test_verifier_detects_payload_tampering(tmp_path: Path):
    store = SQLiteEvidenceStore(tmp_path / "evidence.sqlite")
    store.append(make_evidence())
    with sqlite3.connect(store.path) as connection:
        connection.execute("DROP TRIGGER evidence_no_update")
        connection.execute(
            "UPDATE evidence_journal SET payload = replace(payload, 'SELECT 7', 'SELECT 8')"
        )
        connection.commit()
    report = store.verify()
    assert not report.valid
    assert report.records_checked == 0
    assert report.error in {
        "invalid evidence: evidence query digest does not match SQL",
        "record digest mismatch",
    }



def test_verified_backup_preserves_evidence_chain_and_never_overwrites(tmp_path: Path) -> None:
    from d2d.core.evidence import create_execution_evidence
    from d2d.core.sql_executor import QueryResult

    source = tmp_path / "evidence.sqlite"
    store = SQLiteEvidenceStore(source)
    evidence = create_execution_evidence(
        sql="SELECT 7 AS value", dialect="duckdb",
        result=QueryResult(columns=("value",), rows=((7,),), captured_rows=1,
                           output_bytes=8, truncated=False),
        source_id="warehouse", schema_fingerprint="a" * 64, execution_ms=1.0,
    )
    store.append(evidence)
    destination = tmp_path / "backups" / "evidence-001.sqlite"
    report = store.backup(destination)
    assert report.records == 1
    assert report.bytes == destination.stat().st_size
    assert len(report.sha256) == 64
    assert store.count() == 1
    assert SQLiteEvidenceStore(destination).verify().valid
    with pytest.raises(FileExistsError):
        store.backup(destination)



def test_verified_backup_fsyncs_snapshot_and_publication_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = SQLiteEvidenceStore(tmp_path / "evidence.sqlite")
    store.append(make_evidence())
    destination = tmp_path / "backups" / "evidence-durable.sqlite"
    original_fsync = os.fsync
    synced_modes: list[int] = []

    def recording_fsync(descriptor: int) -> None:
        synced_modes.append(os.fstat(descriptor).st_mode)
        original_fsync(descriptor)

    monkeypatch.setattr(os, "fsync", recording_fsync)
    report = store.backup(destination)

    assert report.path == str(destination.resolve())
    assert any(stat.S_ISREG(mode) for mode in synced_modes)
    assert any(stat.S_ISDIR(mode) for mode in synced_modes)
    assert SQLiteEvidenceStore(destination).verify().valid


def test_checkpoint_aware_verifier_accepts_non_genesis_segment(tmp_path: Path):
    store = SQLiteEvidenceStore(tmp_path / "evidence.sqlite")
    store.append(make_evidence(1))
    store.append(make_evidence(2))
    with closing(sqlite3.connect(store.path)) as connection:
        predecessor = connection.execute(
            "SELECT entry_sha256 FROM evidence_journal WHERE sequence = 1"
        ).fetchone()[0]
        connection.execute("DROP TRIGGER evidence_no_delete")
        connection.execute("DELETE FROM evidence_journal WHERE sequence = 1")
        connection.commit()

    assert store.verify_segment(start_sequence=2, previous_sha256=predecessor).valid
    rejected = store.verify_segment(start_sequence=2, previous_sha256="0" * 64)
    assert not rejected.valid
    assert rejected.error == "previous-entry link mismatch"


def test_checkpoint_metadata_preserves_sequence_after_archived_prefix(tmp_path: Path):
    store = SQLiteEvidenceStore(tmp_path / "checkpoint-evidence.sqlite")
    store.append(make_evidence(1))
    store.append(make_evidence(2))
    assert store.initialize_checkpoint_metadata() == (0, "0" * 64)

    with closing(sqlite3.connect(store.path)) as connection:
        head = connection.execute(
            "SELECT entry_sha256 FROM evidence_journal WHERE sequence = 2"
        ).fetchone()[0]
        connection.execute("DROP TRIGGER evidence_no_delete")
        connection.execute("DELETE FROM evidence_journal")
        connection.execute(
            "CREATE TRIGGER evidence_no_delete BEFORE DELETE ON evidence_journal "
            "BEGIN SELECT RAISE(ABORT, 'evidence journal is append-only'); END"
        )
        connection.execute(
            "UPDATE journal_meta SET value = '2' WHERE key = 'checkpoint_sequence'"
        )
        connection.execute(
            "UPDATE journal_meta SET value = ? WHERE key = 'checkpoint_sha256'", (head,)
        )
        connection.commit()

    assert not store.verify().valid
    with pytest.raises(RuntimeError, match="requires a trusted archive checkpoint"):
        store.append(make_evidence(3))

    trusted_store = SQLiteEvidenceStore(
        store.path, trusted_checkpoint=(2, head)
    )
    assert trusted_store.verify().valid
    assert trusted_store.append(make_evidence(3)) == 3
    assert trusted_store.verify().valid
    assert trusted_store.count() == 1


def test_checkpoint_metadata_initialization_refuses_invalid_journal(tmp_path: Path):
    store = SQLiteEvidenceStore(tmp_path / "invalid-checkpoint-evidence.sqlite")
    store.append(make_evidence())
    with closing(sqlite3.connect(store.path)) as connection:
        connection.execute("DROP TRIGGER evidence_no_update")
        connection.execute(
            "UPDATE evidence_journal SET payload = '{}' WHERE sequence = 1"
        )
        connection.commit()

    with pytest.raises(ValueError, match="invalid journal"):
        store.initialize_checkpoint_metadata()
    with closing(sqlite3.connect(store.path)) as connection:
        keys = connection.execute(
            "SELECT COUNT(*) FROM journal_meta WHERE key LIKE 'checkpoint_%'"
        ).fetchone()[0]
    assert keys == 0

def test_evidence_store_rejects_unsupported_future_schema_version(tmp_path: Path) -> None:
    path = tmp_path / "future-evidence.sqlite"
    SQLiteEvidenceStore(path)
    with closing(sqlite3.connect(path)) as connection:
        version = connection.execute(
            "SELECT value FROM journal_meta WHERE key = 'schema_version'"
        ).fetchone()[0]
        assert version == "1"
        connection.execute(
            "UPDATE journal_meta SET value = '999' WHERE key = 'schema_version'"
        )
        connection.commit()

    with pytest.raises(RuntimeError, match="unsupported evidence journal schema version: 999"):
        SQLiteEvidenceStore(path)

    with closing(sqlite3.connect(path)) as connection:
        assert connection.execute(
            "SELECT value FROM journal_meta WHERE key = 'schema_version'"
        ).fetchone()[0] == "999"


def test_evidence_store_rejects_missing_schema_metadata_without_repair(
    tmp_path: Path,
) -> None:
    path = tmp_path / "unversioned-evidence.sqlite"
    SQLiteEvidenceStore(path).append(make_evidence())
    with closing(sqlite3.connect(path)) as connection:
        connection.execute(
            "DELETE FROM journal_meta WHERE key = 'schema_version'"
        )
        connection.commit()

    with pytest.raises(
        RuntimeError,
        match="evidence journal schema version metadata is missing or incomplete",
    ):
        SQLiteEvidenceStore(path)

    with closing(sqlite3.connect(path)) as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM evidence_journal"
        ).fetchone()[0] == 1
        assert connection.execute(
            "SELECT COUNT(*) FROM journal_meta WHERE key = 'schema_version'"
        ).fetchone()[0] == 0



def test_evidence_store_rejects_missing_append_only_trigger_without_repair(
    tmp_path: Path,
) -> None:
    path = tmp_path / "missing-trigger-evidence.sqlite"
    SQLiteEvidenceStore(path).append(make_evidence())
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("DROP TRIGGER evidence_no_delete")
        connection.commit()

    with pytest.raises(RuntimeError, match="append-only triggers are missing"):
        SQLiteEvidenceStore(path)

    with closing(sqlite3.connect(path)) as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM sqlite_master "
            "WHERE type = 'trigger' AND name = 'evidence_no_delete'"
        ).fetchone()[0] == 0



def test_evidence_store_rejects_malformed_table_columns_without_repair(
    tmp_path: Path,
) -> None:
    path = tmp_path / "malformed-evidence.sqlite"
    SQLiteEvidenceStore(path)
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("ALTER TABLE evidence_journal DROP COLUMN entry_sha256")
        connection.commit()

    with pytest.raises(RuntimeError, match="evidence journal schema mismatch: evidence_journal"):
        SQLiteEvidenceStore(path)

    with closing(sqlite3.connect(path)) as connection:
        columns = {
            str(row[1]) for row in connection.execute("PRAGMA table_info(evidence_journal)")
        }
    assert "entry_sha256" not in columns

import hashlib
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from d2d.query_history import (
    QueryHistoryItem,
    SQLiteQueryHistoryStore,
    verify_history_database,
)


def item(index: int) -> QueryHistoryItem:
    return QueryHistoryItem(
        question=f"count rows in table_{index}",
        evidence_id=f"evidence-{index}",
        evidence_sequence=index,
        schema_fingerprint=f"{index:064x}",
        planner_reference=f"planner@1#{index}",
        created_at=f"2026-11-22T00:00:{index:02d}+00:00",
    )


def test_query_history_survives_restart_with_explicit_retention(tmp_path: Path) -> None:
    path = tmp_path / "history.sqlite"
    first = SQLiteQueryHistoryStore(path, max_records=2)
    first.append(item(1))
    first.append(item(2))
    first.append(item(3))
    first.close()

    reopened = SQLiteQueryHistoryStore(path, max_records=2)
    try:
        records = reopened.list(limit=2)
        assert [record.evidence_id for record in records] == ["evidence-3", "evidence-2"]
    finally:
        reopened.close()


def test_query_history_rejects_out_of_bound_history_limit(tmp_path: Path) -> None:
    store = SQLiteQueryHistoryStore(tmp_path / "history.sqlite", max_records=2)
    try:
        with pytest.raises(ValueError, match="retention bound"):
            store.list(limit=3)
    finally:
        store.close()


def test_query_history_retains_all_records_by_default(tmp_path: Path) -> None:
    store = SQLiteQueryHistoryStore(tmp_path / "unbounded-history.sqlite")
    try:
        for index in range(1, 1_002):
            store.append(item(index))
        records = store.list(limit=1_000)
        assert len(records) == 1_000
        assert records[0].evidence_id == "evidence-1001"
        assert records[-1].evidence_id == "evidence-2"
        assert store.max_records is None
    finally:
        store.close()


def test_query_history_rejects_invalid_opt_in_retention(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="max_records"):
        SQLiteQueryHistoryStore(tmp_path / "invalid-history.sqlite", max_records=0)


def test_query_history_backup_is_verified_and_independent(tmp_path: Path) -> None:
    source_path = tmp_path / "history.sqlite"
    backup_path = tmp_path / "backup" / "history.sqlite"
    store = SQLiteQueryHistoryStore(source_path)
    try:
        store.append(item(1))
        store.append(item(2))
        verification = store.verify()
        assert verification.valid
        assert verification.records_checked == 2

        report = store.backup(backup_path)
        assert report.records == 2
        assert report.bytes == backup_path.stat().st_size
        assert report.sha256 == hashlib.sha256(backup_path.read_bytes()).hexdigest()
        assert {path.name for path in backup_path.parent.iterdir()} == {"history.sqlite"}

        store.append(item(3))
        restored = SQLiteQueryHistoryStore(backup_path)
        try:
            assert [record.evidence_id for record in restored.list(limit=10)] == [
                "evidence-2", "evidence-1",
            ]
            assert restored.verify().valid
        finally:
            restored.close()
    finally:
        store.close()


def test_query_history_backup_refuses_overwrite(tmp_path: Path) -> None:
    store = SQLiteQueryHistoryStore(tmp_path / "history.sqlite")
    destination = tmp_path / "backup.sqlite"
    destination.write_bytes(b"operator data")
    try:
        with pytest.raises(FileExistsError):
            store.backup(destination)
        assert destination.read_bytes() == b"operator data"
    finally:
        store.close()


def test_query_history_verification_detects_schema_corruption(tmp_path: Path) -> None:
    path = tmp_path / "history.sqlite"
    store = SQLiteQueryHistoryStore(path)
    store.append(item(1))
    try:
        with sqlite3.connect(path) as connection:
            connection.execute("DROP TABLE query_history")

        report = store.verify()
        assert not report.valid
        assert report.error == "query-history table is missing"
    finally:
        store.close()


def _assert_no_backup_staging_files(directory: Path, destination: Path) -> None:
    assert not list(directory.glob(f".{destination.name}.*.backup-tmp"))


def test_query_history_backup_cleans_up_interrupted_snapshot_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import d2d.query_history as query_history

    store = SQLiteQueryHistoryStore(tmp_path / "history.sqlite")
    store.append(item(1))
    destination = tmp_path / "backup.sqlite"
    original_connect = sqlite3.connect

    def fail_staging_connect(database: str | Path, *args: Any, **kwargs: Any) -> sqlite3.Connection:
        if str(database).endswith(".backup-tmp"):
            raise sqlite3.OperationalError("injected interrupted snapshot write")
        return original_connect(database, *args, **kwargs)

    monkeypatch.setattr(query_history.sqlite3, "connect", fail_staging_connect)
    try:
        with pytest.raises(sqlite3.OperationalError, match="interrupted"):
            store.backup(destination)
        assert not destination.exists()
        _assert_no_backup_staging_files(tmp_path, destination)
    finally:
        store.close()


def test_query_history_backup_rejects_corrupt_staged_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import d2d.query_history as query_history

    store = SQLiteQueryHistoryStore(tmp_path / "history.sqlite")
    store.append(item(1))
    destination = tmp_path / "backup.sqlite"
    original_verify = query_history.__dict__["_verify_history_database"]

    def reject_staged_snapshot(path: Path) -> query_history.QueryHistoryVerificationReport:
        if path.name.endswith(".backup-tmp"):
            return query_history.QueryHistoryVerificationReport(
                False, 0, "injected snapshot corruption"
            )
        return original_verify(path)

    monkeypatch.setattr(query_history, "_verify_history_database", reject_staged_snapshot)
    try:
        with pytest.raises(ValueError, match="injected snapshot corruption"):
            store.backup(destination)
        assert not destination.exists()
        _assert_no_backup_staging_files(tmp_path, destination)
    finally:
        store.close()


def test_query_history_backup_cleans_up_atomic_publication_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import d2d.query_history as query_history

    store = SQLiteQueryHistoryStore(tmp_path / "history.sqlite")
    store.append(item(1))
    destination = tmp_path / "backup.sqlite"

    def fail_link(source: str | Path, target: str | Path) -> None:
        raise OSError("injected atomic publication failure")

    monkeypatch.setattr(query_history.os, "link", fail_link)
    try:
        with pytest.raises(OSError, match="atomic publication"):
            store.backup(destination)
        assert not destination.exists()
        _assert_no_backup_staging_files(tmp_path, destination)
    finally:
        store.close()


def test_query_history_backup_rolls_back_when_directory_fsync_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import d2d.query_history as query_history

    store = SQLiteQueryHistoryStore(tmp_path / "history.sqlite")
    store.append(item(1))
    destination = tmp_path / "backup.sqlite"
    original_fsync = query_history.os.fsync
    calls = 0

    def fail_publication_fsync(descriptor: int) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("injected directory fsync failure")
        original_fsync(descriptor)

    monkeypatch.setattr(query_history.os, "fsync", fail_publication_fsync)
    try:
        with pytest.raises(OSError, match="directory fsync"):
            store.backup(destination)
        assert calls >= 3  # file fsync, failed directory fsync, rollback fsync
        assert not destination.exists()
        _assert_no_backup_staging_files(tmp_path, destination)
    finally:
        store.close()


def test_query_history_snapshot_is_a_stable_point_in_time_copy(tmp_path: Path) -> None:
    source_path = tmp_path / "history.sqlite"
    destination = tmp_path / "backup.sqlite"
    store = SQLiteQueryHistoryStore(source_path)
    try:
        store.append(item(1))
        report = store.backup(destination)
        store.append(item(2))

        restored = SQLiteQueryHistoryStore(destination)
        try:
            records = restored.list(limit=10)
            assert [record.evidence_id for record in records] == ["evidence-1"]
            assert restored.verify().valid
            assert report.records == 1
        finally:
            restored.close()

        assert store.verify().records_checked == 2
    finally:
        store.close()

def test_query_history_additive_baseline_migrates_unversioned_database(
    tmp_path: Path,
) -> None:
    path = tmp_path / "legacy-history.sqlite"
    with sqlite3.connect(path) as connection:
        connection.execute(
            """
            CREATE TABLE query_history (
                sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                question TEXT NOT NULL,
                evidence_id TEXT NOT NULL,
                evidence_sequence INTEGER NOT NULL,
                schema_fingerprint TEXT NOT NULL,
                planner_reference TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            INSERT INTO query_history (
                question, evidence_id, evidence_sequence, schema_fingerprint,
                planner_reference, created_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            ("count rows", "evidence-1", 1, "a" * 64, "planner@1", "2026-11-30T00:00:00Z"),
        )

    store = SQLiteQueryHistoryStore(path)
    try:
        assert [record.evidence_id for record in store.list(limit=10)] == ["evidence-1"]
        assert store.verify().valid
        with sqlite3.connect(path) as connection:
            version = connection.execute(
                "SELECT value FROM query_history_meta WHERE key = 'schema_version'"
            ).fetchone()[0]
        assert version == "1"
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 1
    finally:
        store.close()


def test_query_history_rejects_reserved_schema_view_without_migration(
    tmp_path: Path,
) -> None:
    path = tmp_path / "reserved-schema-view.sqlite"
    with sqlite3.connect(path) as connection:
        connection.execute(
            """
            CREATE TABLE query_history (
                sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                question TEXT NOT NULL,
                evidence_id TEXT NOT NULL,
                evidence_sequence INTEGER NOT NULL,
                schema_fingerprint TEXT NOT NULL,
                planner_reference TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """INSERT INTO query_history (
                question, evidence_id, evidence_sequence, schema_fingerprint,
                planner_reference, created_at
            ) VALUES (?, ?, ?, ?, ?, ?)""",
            ("count rows", "evidence-1", 1, "a" * 64, "planner@1", "2026-11-30T00:00:00Z"),
        )
        connection.execute(
            "CREATE VIEW query_history_meta AS SELECT 'sentinel' AS key, 'preserve' AS value"
        )

    report = verify_history_database(path)
    assert not report.valid
    assert report.error == "query-history schema object type mismatch: query_history_meta"
    with pytest.raises(
        RuntimeError,
        match="query-history schema object type mismatch: query_history_meta",
    ):
        SQLiteQueryHistoryStore(path)

    with sqlite3.connect(path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 0
        assert connection.execute(
            "SELECT evidence_id FROM query_history ORDER BY sequence"
        ).fetchall() == [("evidence-1",)]
        assert connection.execute(
            "SELECT type FROM sqlite_master WHERE name = 'query_history_meta'"
        ).fetchone()[0] == "view"
        assert connection.execute("SELECT key, value FROM query_history_meta").fetchone() == (
            "sentinel", "preserve"
        )


def test_query_history_rejects_unsupported_future_schema_without_repair(
    tmp_path: Path,
) -> None:
    path = tmp_path / "future-history.sqlite"
    store = SQLiteQueryHistoryStore(path)
    store.append(item(1))
    store.close()
    with sqlite3.connect(path) as connection:
        connection.execute(
            "UPDATE query_history_meta SET value = '999' WHERE key = 'schema_version'"
        )

    with pytest.raises(RuntimeError, match="unsupported query-history schema version: 999"):
        SQLiteQueryHistoryStore(path)

    with sqlite3.connect(path) as connection:
        version = connection.execute(
            "SELECT value FROM query_history_meta WHERE key = 'schema_version'"
        ).fetchone()[0]
        count = connection.execute("SELECT COUNT(*) FROM query_history").fetchone()[0]
        user_version = connection.execute("PRAGMA user_version").fetchone()[0]
    assert version == "999"
    assert user_version == 1
    assert count == 1


def test_query_history_rejects_incomplete_schema_metadata(tmp_path: Path) -> None:
    path = tmp_path / "incomplete-history.sqlite"
    store = SQLiteQueryHistoryStore(path)
    store.close()
    with sqlite3.connect(path) as connection:
        connection.execute("DELETE FROM query_history_meta")

    with pytest.raises(RuntimeError, match="schema version metadata is missing"):
        SQLiteQueryHistoryStore(path)



def test_query_history_rejects_removed_version_metadata_without_repair(
    tmp_path: Path,
) -> None:
    path = tmp_path / "removed-history-metadata.sqlite"
    store = SQLiteQueryHistoryStore(path)
    store.close()
    with sqlite3.connect(path) as connection:
        connection.execute("DROP TABLE query_history_meta")

    with pytest.raises(RuntimeError, match="metadata is missing or inconsistent"):
        SQLiteQueryHistoryStore(path)

    with sqlite3.connect(path) as connection:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        assert "query_history_meta" not in tables
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 1

def test_query_history_rejects_missing_history_table_without_repair(
    tmp_path: Path,
) -> None:
    path = tmp_path / "missing-history-table.sqlite"
    store = SQLiteQueryHistoryStore(path)
    store.close()
    with sqlite3.connect(path) as connection:
        connection.execute("DROP TABLE query_history")

    report = verify_history_database(path)
    assert not report.valid
    assert report.error == "query-history table is missing"
    with pytest.raises(RuntimeError, match="query-history table is missing"):
        SQLiteQueryHistoryStore(path)

    with sqlite3.connect(path) as connection:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
    assert "query_history" not in tables
    assert "query_history_meta" in tables


def test_query_history_rejects_malformed_history_columns_without_repair(
    tmp_path: Path,
) -> None:
    path = tmp_path / "malformed-history-table.sqlite"
    store = SQLiteQueryHistoryStore(path)
    store.close()
    with sqlite3.connect(path) as connection:
        connection.execute("DROP TABLE query_history")
        connection.execute(
            """
            CREATE TABLE query_history (
                sequence INTEGER PRIMARY KEY,
                question TEXT NOT NULL
            )
            """
        )

    report = verify_history_database(path)
    assert not report.valid
    assert report.error == "query-history schema mismatch"
    with pytest.raises(RuntimeError, match="query-history schema mismatch"):
        SQLiteQueryHistoryStore(path)

    with sqlite3.connect(path) as connection:
        columns = {
            row[1] for row in connection.execute("PRAGMA table_info(query_history)")
        }
    assert columns == {"sequence", "question"}


def test_query_history_rejects_malformed_metadata_columns_without_repair(
    tmp_path: Path,
) -> None:
    path = tmp_path / "malformed-history-metadata.sqlite"
    store = SQLiteQueryHistoryStore(path)
    store.close()
    with sqlite3.connect(path) as connection:
        connection.execute("DROP TABLE query_history_meta")
        connection.execute(
            """
            CREATE TABLE query_history_meta (
                key TEXT PRIMARY KEY,
                value INTEGER NOT NULL
            )
            """
        )
        connection.execute(
            "INSERT INTO query_history_meta(key, value) VALUES (?, ?)",
            ("schema_version", 1),
        )

    report = verify_history_database(path)
    assert not report.valid
    assert report.error == "query-history schema metadata mismatch"
    with pytest.raises(RuntimeError, match="query-history schema metadata mismatch"):
        SQLiteQueryHistoryStore(path)

    with sqlite3.connect(path) as connection:
        value_type = connection.execute(
            "PRAGMA table_info(query_history_meta)"
        ).fetchall()[1][2]
    assert value_type == "INTEGER"


def test_query_history_verifier_detects_user_version_mismatch(
    tmp_path: Path,
) -> None:
    path = tmp_path / "mismatched-user-version.sqlite"
    store = SQLiteQueryHistoryStore(path)
    store.append(item(1))
    with sqlite3.connect(path) as connection:
        connection.execute("PRAGMA user_version = 999")

    report = store.verify()
    assert not report.valid
    assert report.error == "query-history SQLite user_version mismatch"
    store.close()


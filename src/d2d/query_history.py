"""SQLite-backed question history with opt-in pruning; result rows are never stored."""
from __future__ import annotations

import hashlib
import os
import sqlite3
import tempfile
from contextlib import closing, suppress
from dataclasses import asdict, dataclass
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from d2d.protocols import AdapterCapabilities

QUERY_HISTORY_SCHEMA_VERSION = 1

_QUERY_HISTORY_TABLE_SCHEMA = (
    ("sequence", "INTEGER", 0, 1),
    ("question", "TEXT", 1, 0),
    ("evidence_id", "TEXT", 1, 0),
    ("evidence_sequence", "INTEGER", 1, 0),
    ("schema_fingerprint", "TEXT", 1, 0),
    ("planner_reference", "TEXT", 1, 0),
    ("created_at", "TEXT", 1, 0),
)
_QUERY_HISTORY_META_TABLE_SCHEMA = (
    ("key", "TEXT", 0, 1),
    ("value", "TEXT", 1, 0),
)
_QUERY_HISTORY_TABLES = frozenset({"query_history", "query_history_meta"})


def _application_table_names(connection: sqlite3.Connection) -> set[str]:
    return {
        str(row[0])
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        )
        if not str(row[0]).startswith("sqlite_")
    }


def _table_signature(
    connection: sqlite3.Connection, table_name: str
) -> tuple[tuple[str, str, int, int], ...]:
    return tuple(
        (str(row[1]), str(row[2]).upper(), int(row[3]), int(row[5]))
        for row in connection.execute(f"PRAGMA table_info({table_name})")
    )


def _query_history_schema_error(
    connection: sqlite3.Connection, *, allow_legacy: bool = False
) -> str | None:
    reserved_objects = connection.execute(
        "SELECT name FROM sqlite_master WHERE name IN (?, ?) AND type != 'table'",
        tuple(sorted(_QUERY_HISTORY_TABLES)),
    ).fetchall()
    if reserved_objects:
        return f"query-history schema object type mismatch: {reserved_objects[0][0]}"
    tables = _application_table_names(connection)
    if "query_history" not in tables:
        return "query-history table is missing"
    if _table_signature(connection, "query_history") != _QUERY_HISTORY_TABLE_SCHEMA:
        return "query-history schema mismatch"
    if "query_history_meta" not in tables:
        if allow_legacy and tables == {"query_history"}:
            return None
        return "query-history schema version metadata is missing or inconsistent"
    if frozenset(tables) != _QUERY_HISTORY_TABLES:
        return "query-history schema tables mismatch"
    if (
        _table_signature(connection, "query_history_meta")
        != _QUERY_HISTORY_META_TABLE_SCHEMA
    ):
        return "query-history schema metadata mismatch"
    return None


@dataclass(frozen=True, slots=True)
class QueryHistoryVerificationReport:
    """Structural and SQLite integrity result for a query-history database."""

    valid: bool
    records_checked: int
    error: str | None = None


@dataclass(frozen=True, slots=True)
class QueryHistoryBackupReport:
    """Identity and integrity metadata for an immutable query-history snapshot."""

    path: str
    records: int
    bytes: int
    sha256: str


@dataclass(frozen=True, slots=True)
class QueryHistoryItem:
    question: str
    evidence_id: str
    evidence_sequence: int
    schema_fingerprint: str
    planner_reference: str
    created_at: str

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


def _verify_history_database(path: Path) -> QueryHistoryVerificationReport:
    try:
        with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as connection:
            integrity = connection.execute("PRAGMA integrity_check").fetchone()
            if integrity is None or integrity[0] != "ok":
                return QueryHistoryVerificationReport(
                    False, 0, "SQLite integrity_check failed"
                )
            schema_error = _query_history_schema_error(connection)
            if schema_error is not None:
                return QueryHistoryVerificationReport(False, 0, schema_error)
            version_row = connection.execute(
                "SELECT value FROM query_history_meta WHERE key = 'schema_version'"
            ).fetchone()
            if version_row is None:
                return QueryHistoryVerificationReport(
                    False, 0, "query-history schema version metadata is missing"
                )
            if str(version_row[0]) != str(QUERY_HISTORY_SCHEMA_VERSION):
                return QueryHistoryVerificationReport(
                    False, 0, f"unsupported query-history schema version: {version_row[0]}"
                )
            user_version = connection.execute("PRAGMA user_version").fetchone()
            if user_version is None or int(user_version[0]) != QUERY_HISTORY_SCHEMA_VERSION:
                return QueryHistoryVerificationReport(
                    False, 0, "query-history SQLite user_version mismatch"
                )
            count = connection.execute("SELECT COUNT(*) FROM query_history").fetchone()
            return QueryHistoryVerificationReport(True, int(count[0]))
    except (OSError, sqlite3.DatabaseError) as exc:
        return QueryHistoryVerificationReport(False, 0, f"query-history verification failed: {exc}")


class SQLiteQueryHistoryStore:
    """Persist query metadata without copying potentially sensitive result rows."""

    def __init__(self, path: str | Path, *, max_records: int | None = None) -> None:
        if max_records is not None and max_records < 1:
            raise ValueError("max_records must be positive when configured")
        self.path = str(path)
        self._max_records = max_records
        self._lock = Lock()
        self._connection = sqlite3.connect(
            str(path), timeout=5.0, check_same_thread=False, isolation_level=None,
        )
        self._connection.row_factory = sqlite3.Row
        self._connection.execute("PRAGMA busy_timeout = 5000")
        self._connection.execute("PRAGMA synchronous = FULL")
        try:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                tables = _application_table_names(self._connection)
                sqlite_user_version = int(
                    self._connection.execute("PRAGMA user_version").fetchone()[0]
                )
                if not tables:
                    if sqlite_user_version != 0:
                        raise RuntimeError(
                            "query-history schema version metadata is missing or inconsistent"
                        )
                    self._connection.execute(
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
                    self._connection.execute(
                        """
                        CREATE TABLE query_history_meta (
                            key TEXT PRIMARY KEY,
                            value TEXT NOT NULL
                        )
                        """
                    )
                    self._connection.execute(
                        "INSERT INTO query_history_meta(key, value) VALUES (?, ?)",
                        ("schema_version", str(QUERY_HISTORY_SCHEMA_VERSION)),
                    )
                    self._connection.execute("PRAGMA user_version = 1")
                else:
                    schema_error = _query_history_schema_error(
                        self._connection, allow_legacy=True
                    )
                    if schema_error is not None:
                        raise RuntimeError(schema_error)
                    if "query_history_meta" not in tables:
                        if sqlite_user_version != 0:
                            raise RuntimeError(
                                "query-history schema version metadata is missing or inconsistent"
                            )
                        # Additive 0 -> 1 baseline migration; existing history rows are untouched.
                        self._connection.execute(
                            """
                            CREATE TABLE query_history_meta (
                                key TEXT PRIMARY KEY,
                                value TEXT NOT NULL
                            )
                            """
                        )
                        self._connection.execute(
                            "INSERT INTO query_history_meta(key, value) VALUES (?, ?)",
                            ("schema_version", str(QUERY_HISTORY_SCHEMA_VERSION)),
                        )
                        self._connection.execute("PRAGMA user_version = 1")
                    else:
                        version_row = self._connection.execute(
                            "SELECT value FROM query_history_meta WHERE key = 'schema_version'"
                        ).fetchone()
                        if version_row is None:
                            raise RuntimeError(
                                "query-history schema version metadata is missing"
                            )
                        if str(version_row[0]) != str(QUERY_HISTORY_SCHEMA_VERSION):
                            raise RuntimeError(
                                f"unsupported query-history schema version: {version_row[0]}"
                            )
                        if sqlite_user_version != QUERY_HISTORY_SCHEMA_VERSION:
                            raise RuntimeError("query-history SQLite user_version mismatch")
                self._connection.execute("COMMIT")
            except Exception:
                if self._connection.in_transaction:
                    self._connection.execute("ROLLBACK")
                raise
            self._connection.execute("PRAGMA journal_mode = WAL")
        except Exception:
            self._connection.close()
            raise

    @property
    def max_records(self) -> int | None:
        """Return the configured opt-in automatic retention limit."""
        return self._max_records

    @property
    def capabilities(self) -> AdapterCapabilities:
        """Declare boundedness only when history retention is explicitly capped."""
        from d2d.protocols import AdapterCapabilities

        in_memory = self.path == ":memory:"
        return AdapterCapabilities(
            adapter_id="d2d.sqlite-query-history-store",
            version="1",
            tenant_scoping=False,
            transactional_writes=True,
            durable_append=True,
            bounded_execution=self._max_records is not None,
            isolation_scope="connection" if in_memory else "database_file",
            limitations=(
                "The store does not authenticate tenant identity; a database path is not isolation.",
                "History growth is unbounded unless max_records is configured.",
            ),
        )

    def append(self, item: QueryHistoryItem) -> None:
        with self._lock:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                self._connection.execute(
                    """
                    INSERT INTO query_history (
                        question, evidence_id, evidence_sequence,
                        schema_fingerprint, planner_reference, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        item.question, item.evidence_id, item.evidence_sequence,
                        item.schema_fingerprint, item.planner_reference, item.created_at,
                    ),
                )
                if self._max_records is not None:
                    self._connection.execute(
                        """
                        DELETE FROM query_history
                        WHERE sequence NOT IN (
                            SELECT sequence FROM query_history
                            ORDER BY sequence DESC LIMIT ?
                        )
                        """,
                        (self._max_records,),
                    )
                self._connection.execute("COMMIT")
            except Exception:
                self._connection.execute("ROLLBACK")
                raise

    def list(self, *, limit: int = 100) -> list[QueryHistoryItem]:
        if limit < 1 or limit > 1_000:
            raise ValueError("history limit must be between 1 and 1000")
        if self._max_records is not None and limit > self._max_records:
            raise ValueError("history limit cannot exceed the configured retention bound")
        with self._lock:
            rows = self._connection.execute(
                """
                SELECT question, evidence_id, evidence_sequence,
                       schema_fingerprint, planner_reference, created_at
                FROM query_history ORDER BY sequence DESC LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [QueryHistoryItem(**dict(row)) for row in rows]

    def verify(self) -> QueryHistoryVerificationReport:
        """Check SQLite integrity and the exact supported query-history schema."""
        with self._lock:
            return _verify_history_database(Path(self.path))

    def backup(self, destination: str | Path) -> QueryHistoryBackupReport:
        """Create a consistent, verified SQLite snapshot without pruning source rows."""
        if self.path == ":memory:":
            raise ValueError("in-memory query history cannot be backed up by path")
        source = Path(self.path).resolve(strict=True)
        supplied_target = Path(destination)
        if supplied_target.is_symlink():
            raise FileExistsError(f"backup destination already exists: {supplied_target}")
        target = supplied_target.resolve(strict=False)
        if source == target:
            raise ValueError("backup destination must differ from query history")
        if target.exists():
            raise FileExistsError(f"backup destination already exists: {target}")
        target.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{target.name}.", suffix=".backup-tmp", dir=target.parent
        )
        os.close(descriptor)
        temporary = Path(temporary_name)
        try:
            with self._lock, closing(sqlite3.connect(temporary)) as backup_connection:
                self._connection.backup(backup_connection)
                backup_connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                mode = backup_connection.execute("PRAGMA journal_mode = DELETE").fetchone()
                if mode is None or mode[0] != "delete":
                    raise ValueError("could not finalize query-history backup snapshot")
            report = _verify_history_database(temporary)
            if not report.valid:
                raise ValueError(f"query-history backup verification failed: {report.error}")
            digest = hashlib.sha256()
            with temporary.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
            file_descriptor = os.open(temporary, os.O_RDONLY)
            try:
                os.fsync(file_descriptor)
            finally:
                os.close(file_descriptor)
            os.link(temporary, target)
            if os.name != "nt":
                try:
                    directory_descriptor = os.open(
                        target.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
                    )
                    try:
                        os.fsync(directory_descriptor)
                    finally:
                        os.close(directory_descriptor)
                except OSError:
                    # A failed directory fsync means publication durability is
                    # unknown. Remove the visible destination and best-effort
                    # persist that rollback before reporting failure.
                    with suppress(OSError):
                        target.unlink(missing_ok=True)
                    try:
                        rollback_descriptor = os.open(
                            target.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
                        )
                        try:
                            os.fsync(rollback_descriptor)
                        finally:
                            os.close(rollback_descriptor)
                    except OSError:
                        pass
                    raise
            return QueryHistoryBackupReport(
                path=str(target),
                records=report.records_checked,
                bytes=target.stat().st_size,
                sha256=digest.hexdigest(),
            )
        finally:
            temporary.unlink(missing_ok=True)
            Path(f"{temporary}-wal").unlink(missing_ok=True)
            Path(f"{temporary}-shm").unlink(missing_ok=True)

    def close(self) -> None:
        with self._lock:
            self._connection.close()


def verify_history_database(path: str | Path) -> QueryHistoryVerificationReport:
    """Verify an existing query-history database without creating or changing tables."""
    return _verify_history_database(Path(path))

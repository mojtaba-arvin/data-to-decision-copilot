"""SQLite-backed append-only persistence and verification for decision traces."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from d2d.core.contracts import DecisionAssumption, DecisionTrace
from d2d.core.decision_trace import decision_trace_digest, verify_decision_trace
from d2d.core.journal_backup import JournalBackupReport, create_verified_backup
from d2d.core.journal_lock import journal_write_lock
from d2d.protocols import AdapterCapabilities, EvidenceReader

SCHEMA_VERSION = 1
GENESIS = "0" * 64


def _canonical(value: Any) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
        allow_nan=False,
    ).encode("utf-8")


def _read_checkpoint(connection: sqlite3.Connection) -> tuple[int, str]:
    rows = connection.execute(
        "SELECT key, value FROM trace_store_meta WHERE key IN "
        "('checkpoint_schema_version', 'checkpoint_sequence', 'checkpoint_sha256')"
    ).fetchall()
    metadata = {str(row["key"]): str(row["value"]) for row in rows}
    expected = {"checkpoint_schema_version", "checkpoint_sequence", "checkpoint_sha256"}
    if not metadata:
        return 0, GENESIS
    if set(metadata) != expected or metadata["checkpoint_schema_version"] != "1":
        raise RuntimeError("invalid or unsupported decision trace checkpoint metadata")
    try:
        sequence = int(metadata["checkpoint_sequence"])
        digest = metadata["checkpoint_sha256"]
        if sequence < 0 or len(digest) != 64:
            raise ValueError
        if any(character not in "0123456789abcdef" for character in digest):
            raise ValueError
    except ValueError as exc:
        raise RuntimeError("invalid decision trace checkpoint") from exc
    if sequence == 0 and digest != GENESIS:
        raise RuntimeError("genesis checkpoint hash mismatch")
    return sequence, digest


def _trace_payload(trace: DecisionTrace) -> dict[str, Any]:
    payload = trace.model_dump(mode="json", exclude={"trace_sha256"})
    payload["decision"].pop("constraints", None)
    payload.pop("assumptions", None)
    return payload


def _parse_trace_payload(payload: str) -> tuple[DecisionTrace, bool]:
    """Parse current or legacy journal payloads without rewriting immutable bytes."""
    value = json.loads(payload)
    if not isinstance(value, dict):
        raise ValueError("decision trace payload must be a JSON object")
    legacy = "trace_sha256" not in value
    if legacy:
        value = {**value, "trace_sha256": hashlib.sha256(_canonical(value)).hexdigest()}
    return DecisionTrace.model_validate(value), legacy


def _load_trace(
    payload: str,
    extension_payload: str | None,
    extension_sha256: str | None,
) -> DecisionTrace:
    trace, legacy = _parse_trace_payload(payload)
    if extension_payload is None and extension_sha256 is None:
        if legacy:
            return trace
        raise ValueError(f"decision trace extension is missing: {trace.trace_id}")
    return _attach_extension(trace, extension_payload, extension_sha256)


class DecisionTraceExtension(BaseModel):
    """Versioned context stored beside, not inside, the legacy-compatible trace payload."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: int = Field(default=1, ge=1, le=1)
    trace_id: str = Field(min_length=1, max_length=80)
    trace_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    assumptions: tuple[DecisionAssumption, ...] = Field(default=(), max_length=20)
    constraints: tuple[str, ...] = Field(default=(), max_length=20)


def _trace_digest(trace: DecisionTrace) -> str:
    return hashlib.sha256(_canonical(_trace_payload(trace))).hexdigest()


def _make_extension(trace: DecisionTrace) -> DecisionTraceExtension:
    return DecisionTraceExtension(
        trace_id=trace.trace_id,
        trace_sha256=trace.trace_sha256,
        assumptions=trace.assumptions,
        constraints=trace.decision.constraints,
    )


def _extension_digest(extension: DecisionTraceExtension) -> str:
    return hashlib.sha256(_canonical(extension.model_dump(mode="json"))).hexdigest()


def _attach_extension(
    trace: DecisionTrace, payload: str | None, extension_sha256: str | None
) -> DecisionTrace:
    if payload is None or extension_sha256 is None:
        raise ValueError(f"decision trace extension is missing: {trace.trace_id}")
    extension = DecisionTraceExtension.model_validate_json(payload)
    if extension.trace_id != trace.trace_id or extension.trace_sha256 != trace.trace_sha256:
        raise ValueError(f"decision trace extension identity mismatch: {trace.trace_id}")
    if _extension_digest(extension) != extension_sha256:
        raise ValueError(f"decision trace extension digest mismatch: {trace.trace_id}")
    decision = trace.decision.model_copy(update={"constraints": extension.constraints})
    return trace.model_copy(update={"assumptions": extension.assumptions, "decision": decision})


@dataclass(frozen=True, slots=True)
class TraceStoreVerificationReport:
    """Integrity and optional evidence-verification result for a trace journal."""

    valid: bool
    records_checked: int
    evidence_checked: int = 0
    error: str | None = None


class SQLiteDecisionTraceStore:
    """Durable local trace journal with transactional order and a SHA-256 hash chain.

    The store is append-only under ordinary SQL operations. As with the evidence
    journal, database-owner access can remove triggers or rewrite the whole file;
    independent anchoring/signing is outside this adapter's trust boundary.
    """

    def __init__(
        self,
        path: str | Path,
        *,
        trusted_checkpoint: tuple[int, str] | None = None,
    ) -> None:
        self.path = str(path)
        self.trusted_checkpoint = trusted_checkpoint
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as connection:
            existing_tables = {
                str(row[0])
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
            if existing_tables:
                required_tables = {"trace_store_meta", "decision_trace_journal"}
                if not required_tables.issubset(existing_tables):
                    raise RuntimeError("decision trace schema is incomplete")
                expected_columns = {
                    "trace_store_meta": {"key", "value"},
                    "decision_trace_journal": {
                        "sequence", "trace_id", "payload", "record_sha256",
                        "previous_sha256", "entry_sha256",
                    },
                }
                for table, expected in expected_columns.items():
                    actual = {
                        str(row["name"])
                        for row in connection.execute(f"PRAGMA table_info({table})")
                    }
                    if actual != expected:
                        raise RuntimeError(f"decision trace schema mismatch: {table}")
                triggers = {
                    str(row[0])
                    for row in connection.execute(
                        "SELECT name FROM sqlite_master WHERE type = 'trigger'"
                    )
                }
                if not {
                    "decision_trace_no_update", "decision_trace_no_delete"
                }.issubset(triggers):
                    raise RuntimeError("decision trace append-only triggers are missing")
                existing_version = connection.execute(
                    "SELECT value FROM trace_store_meta WHERE key = 'schema_version'"
                ).fetchone()
                if existing_version is None:
                    raise RuntimeError(
                        "decision trace schema version metadata is missing or incomplete"
                    )
                if existing_version["value"] != str(SCHEMA_VERSION):
                    raise RuntimeError(
                        "unsupported decision trace schema version: "
                        f"{existing_version['value']}"
                    )
            else:
                connection.execute("BEGIN IMMEDIATE")
                try:
                    connection.execute(
                        """
                        CREATE TABLE trace_store_meta (
                            key TEXT PRIMARY KEY,
                            value TEXT NOT NULL
                        )
                        """
                    )
                    connection.execute(
                        """
                        CREATE TABLE decision_trace_journal (
                            sequence INTEGER PRIMARY KEY,
                            trace_id TEXT NOT NULL UNIQUE,
                            payload TEXT NOT NULL,
                            record_sha256 TEXT NOT NULL,
                            previous_sha256 TEXT NOT NULL,
                            entry_sha256 TEXT NOT NULL
                        )
                        """
                    )
                    connection.execute(
                        """
                        CREATE TRIGGER decision_trace_no_update
                        BEFORE UPDATE ON decision_trace_journal
                        BEGIN SELECT RAISE(ABORT, 'decision trace journal is append-only'); END
                        """
                    )
                    connection.execute(
                        """
                        CREATE TRIGGER decision_trace_no_delete
                        BEFORE DELETE ON decision_trace_journal
                        BEGIN SELECT RAISE(ABORT, 'decision trace journal is append-only'); END
                        """
                    )
                    connection.execute(
                        "INSERT INTO trace_store_meta(key, value) VALUES (?, ?)",
                        ("schema_version", str(SCHEMA_VERSION)),
                    )
                    connection.commit()
                except Exception:
                    connection.rollback()
                    raise
            self._ensure_extension_schema(connection)

    def _ensure_extension_schema(self, connection: sqlite3.Connection) -> None:
        table_exists = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' "
            "AND name = 'decision_trace_extensions'"
        ).fetchone() is not None
        version = connection.execute(
            "SELECT value FROM trace_store_meta WHERE key = 'extensions_schema_version'"
        ).fetchone()
        if version is not None:
            if version["value"] != "1" or not table_exists:
                raise RuntimeError("unsupported or incomplete decision trace extension schema")
            expected_columns = {"trace_id", "payload", "extension_sha256"}
            actual_columns = {
                str(row["name"])
                for row in connection.execute("PRAGMA table_info(decision_trace_extensions)")
            }
            if actual_columns != expected_columns:
                raise RuntimeError("decision trace extension schema mismatch")
            triggers = {
                str(row[0])
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'trigger'"
                )
            }
            if not {
                "decision_trace_extensions_no_update",
                "decision_trace_extensions_no_delete",
            }.issubset(triggers):
                raise RuntimeError("decision trace extension append-only triggers are missing")
            checkpoint_row = connection.execute(
                "SELECT value FROM trace_store_meta "
                "WHERE key = 'extensions_checkpoint_sequence'"
            ).fetchone()
            if checkpoint_row is None:
                raise RuntimeError("decision trace extension checkpoint metadata is missing")
            try:
                checkpoint = int(checkpoint_row["value"])
            except (TypeError, ValueError) as exc:
                raise RuntimeError("decision trace extension checkpoint is invalid") from exc
            latest_row = connection.execute(
                "SELECT COALESCE(MAX(sequence), 0) AS latest FROM decision_trace_journal"
            ).fetchone()
            latest_journal_sequence = int(latest_row["latest"])
            trace_checkpoint_sequence, _ = _read_checkpoint(connection)
            latest = max(latest_journal_sequence, trace_checkpoint_sequence)
            if checkpoint < 0 or latest < checkpoint:
                raise RuntimeError("decision trace extension checkpoint is ahead of the journal")
            if latest > checkpoint:
                connection.execute("BEGIN IMMEDIATE")
                try:
                    rows = connection.execute(
                        """
                        SELECT sequence, trace_id, payload FROM decision_trace_journal
                        WHERE sequence > ? ORDER BY sequence
                        """,
                        (checkpoint,),
                    ).fetchall()
                    for row in rows:
                        existing = connection.execute(
                            "SELECT 1 FROM decision_trace_extensions WHERE trace_id = ?",
                            (row["trace_id"],),
                        ).fetchone()
                        if existing is None:
                            trace, _legacy = _parse_trace_payload(row["payload"])
                            extension = _make_extension(trace)
                            payload = _canonical(extension.model_dump(mode="json")).decode("utf-8")
                            connection.execute(
                                """
                                INSERT INTO decision_trace_extensions
                                (trace_id, payload, extension_sha256) VALUES (?, ?, ?)
                                """,
                                (extension.trace_id, payload, _extension_digest(extension)),
                            )
                    connection.execute(
                        "UPDATE trace_store_meta SET value = ? "
                        "WHERE key = 'extensions_checkpoint_sequence'",
                        (str(latest),),
                    )
                    connection.commit()
                except Exception:
                    connection.rollback()
                    raise
            return
        if table_exists:
            raise RuntimeError("decision trace extension schema metadata is missing")

        connection.execute(
            """
            CREATE TABLE decision_trace_extensions (
                trace_id TEXT PRIMARY KEY,
                payload TEXT NOT NULL,
                extension_sha256 TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            CREATE TRIGGER decision_trace_extensions_no_update
            BEFORE UPDATE ON decision_trace_extensions
            BEGIN SELECT RAISE(ABORT, 'decision trace extensions are append-only'); END
            """
        )
        connection.execute(
            """
            CREATE TRIGGER decision_trace_extensions_no_delete
            BEFORE DELETE ON decision_trace_extensions
            BEGIN SELECT RAISE(ABORT, 'decision trace extensions are append-only'); END
            """
        )
        connection.execute("BEGIN IMMEDIATE")
        try:
            rows = connection.execute(
                "SELECT payload FROM decision_trace_journal ORDER BY sequence"
            ).fetchall()
            for row in rows:
                trace, _legacy = _parse_trace_payload(row["payload"])
                extension = _make_extension(trace)
                payload = _canonical(extension.model_dump(mode="json")).decode("utf-8")
                connection.execute(
                    """
                    INSERT INTO decision_trace_extensions
                    (trace_id, payload, extension_sha256) VALUES (?, ?, ?)
                    """,
                    (extension.trace_id, payload, _extension_digest(extension)),
                )
            latest_row = connection.execute(
                "SELECT COALESCE(MAX(sequence), 0) AS latest FROM decision_trace_journal"
            ).fetchone()
            trace_checkpoint_sequence, _ = _read_checkpoint(connection)
            latest = max(int(latest_row["latest"]), trace_checkpoint_sequence)
            connection.execute(
                "INSERT INTO trace_store_meta(key, value) VALUES (?, ?)",
                ("extensions_schema_version", "1"),
            )
            connection.execute(
                "INSERT INTO trace_store_meta(key, value) VALUES (?, ?)",
                ("extensions_checkpoint_sequence", str(latest)),
            )
            connection.commit()
        except Exception:
            connection.rollback()
            raise

    @property
    def capabilities(self) -> AdapterCapabilities:
        """Declare transactional durable trace append without native tenant enforcement."""
        in_memory = self.path == ":memory:"
        return AdapterCapabilities(
            adapter_id="d2d.sqlite-decision-trace-store",
            version="1",
            tenant_scoping=False,
            transactional_writes=True,
            durable_append=True,
            isolation_scope="connection" if in_memory else "database_file",
            limitations=(
                "The store does not authenticate tenant identity; a database path is not isolation.",
                "Full trace verification is proportional to retained journal size.",
            ),
        )

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=10.0, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 10000")
        connection.execute("PRAGMA synchronous = FULL")
        return connection

    def initialize_checkpoint_metadata(self) -> tuple[int, str]:
        """Initialize checkpoint metadata while excluding concurrent append/rotation."""
        with journal_write_lock(self.path):
            return self._initialize_checkpoint_metadata_unlocked()

    def initialize_checkpoint_metadata_unlocked(self) -> tuple[int, str]:
        """Initialize metadata when the caller already holds this journal's writer lock."""
        return self._initialize_checkpoint_metadata_unlocked()

    def _initialize_checkpoint_metadata_unlocked(self) -> tuple[int, str]:
        """Install additive checkpoint metadata without changing trace records.

        Existing databases remain genesis-anchored until a future verified rotation
        atomically advances this checkpoint. This method never deletes or rewrites rows.
        """
        with closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                report = self.verify()
                if not report.valid:
                    raise ValueError(
                        "cannot initialize checkpoint metadata on an invalid journal: "
                        f"{report.error}"
                    )
                sequence, digest = _read_checkpoint(connection)
                connection.execute(
                    "INSERT OR IGNORE INTO trace_store_meta(key, value) VALUES (?, ?)",
                    ("checkpoint_schema_version", "1"),
                )
                connection.execute(
                    "INSERT OR IGNORE INTO trace_store_meta(key, value) VALUES (?, ?)",
                    ("checkpoint_sequence", str(sequence)),
                )
                connection.execute(
                    "INSERT OR IGNORE INTO trace_store_meta(key, value) VALUES (?, ?)",
                    ("checkpoint_sha256", digest),
                )
                _read_checkpoint(connection)
                connection.commit()
                return sequence, digest
            except Exception:
                connection.rollback()
                raise

    def append(self, trace: DecisionTrace) -> int:
        """Append one journal record while holding the cross-process rotation lock."""
        with journal_write_lock(self.path):
            return self._append_unlocked(trace)

    def _append_unlocked(self, trace: DecisionTrace) -> int:
        """Append a self-consistent trace atomically and return its sequence."""
        if _trace_digest(trace) != trace.trace_sha256:
            raise ValueError("decision trace digest mismatch")
        payload_data = trace.model_dump(mode="json")
        # Persist the digest alongside the legacy-compatible base payload so
        # readers can validate the record before attaching versioned extensions.
        payload_data["decision"].pop("constraints", None)
        payload_data.pop("assumptions", None)
        payload = _canonical(payload_data).decode("utf-8")
        record_hash = hashlib.sha256(payload.encode("utf-8")).hexdigest()
        with closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            checkpoint_sequence, checkpoint_hash = _read_checkpoint(connection)
            if checkpoint_sequence > 0 and self.trusted_checkpoint != (
                checkpoint_sequence, checkpoint_hash
            ):
                raise RuntimeError(
                    "non-genesis decision trace checkpoint requires a trusted archive checkpoint"
                )
            if self.trusted_checkpoint is not None and self.trusted_checkpoint != (
                checkpoint_sequence, checkpoint_hash
            ):
                raise RuntimeError(
                    "trusted decision trace checkpoint does not match journal metadata"
                )
            first = connection.execute(
                "SELECT sequence, previous_sha256 FROM decision_trace_journal "
                "ORDER BY sequence ASC LIMIT 1"
            ).fetchone()
            if first is not None and (
                int(first["sequence"]) != checkpoint_sequence + 1
                or str(first["previous_sha256"]) != checkpoint_hash
            ):
                raise RuntimeError(
                    "decision trace checkpoint does not match first stored record"
                )
            last = connection.execute(
                "SELECT sequence, entry_sha256 FROM decision_trace_journal "
                "ORDER BY sequence DESC LIMIT 1"
            ).fetchone()
            sequence = (
                checkpoint_sequence + 1 if last is None else int(last["sequence"]) + 1
            )
            previous = checkpoint_hash if last is None else str(last["entry_sha256"])
            entry_hash = hashlib.sha256(
                _canonical(
                    {
                        "schema_version": SCHEMA_VERSION,
                        "sequence": sequence,
                        "trace_id": trace.trace_id,
                        "record_sha256": record_hash,
                        "previous_sha256": previous,
                    }
                )
            ).hexdigest()
            connection.execute(
                """
                INSERT INTO decision_trace_journal
                (sequence, trace_id, payload, record_sha256, previous_sha256, entry_sha256)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (sequence, trace.trace_id, payload, record_hash, previous, entry_hash),
            )
            extension = _make_extension(trace)
            extension_payload = _canonical(extension.model_dump(mode="json")).decode("utf-8")
            connection.execute(
                """
                INSERT INTO decision_trace_extensions (trace_id, payload, extension_sha256)
                VALUES (?, ?, ?)
                """,
                (trace.trace_id, extension_payload, _extension_digest(extension)),
            )
            connection.execute(
                "UPDATE trace_store_meta SET value = ? "
                "WHERE key = 'extensions_checkpoint_sequence'",
                (str(sequence),),
            )
            connection.commit()
        return sequence

    def get(self, trace_id: str) -> DecisionTrace | None:
        """Load a persisted trace by its stable identifier."""
        with closing(self._connect()) as connection:
            row = connection.execute(
                """
                SELECT journal.payload, extension.payload AS extension_payload,
                       extension.extension_sha256
                FROM decision_trace_journal AS journal
                LEFT JOIN decision_trace_extensions AS extension
                  ON extension.trace_id = journal.trace_id
                WHERE journal.trace_id = ?
                """,
                (trace_id,),
            ).fetchone()
        if row is None:
            return None
        trace = DecisionTrace.model_validate_json(row["payload"])
        return _attach_extension(trace, row["extension_payload"], row["extension_sha256"])

    def count(self) -> int:
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT COUNT(*) AS total FROM decision_trace_journal"
            ).fetchone()
        return int(row["total"])

    def list(
        self, *, limit: int = 100, evidence_store: EvidenceReader | None = None,
    ) -> list[DecisionTrace]:
        """List newest traces only after verifying the complete journal chain."""
        if not 1 <= limit <= 1_000:
            raise ValueError("trace list limit must be between 1 and 1000")
        report = self.verify(evidence_store=evidence_store)
        if not report.valid:
            raise ValueError(f"decision trace journal verification failed: {report.error}")
        with closing(self._connect()) as connection:
            rows = connection.execute(
                """
                SELECT journal.payload, extension.payload AS extension_payload,
                       extension.extension_sha256
                FROM decision_trace_journal AS journal
                LEFT JOIN decision_trace_extensions AS extension
                  ON extension.trace_id = journal.trace_id
                ORDER BY journal.sequence DESC LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [
            _attach_extension(
                DecisionTrace.model_validate_json(row["payload"]),
                row["extension_payload"],
                row["extension_sha256"],
            )
            for row in rows
        ]

    def backup(self, destination: str | Path) -> JournalBackupReport:
        """Create a verified, atomic snapshot without modifying the live trace journal."""
        report = self.verify()
        if not report.valid:
            raise ValueError(f"cannot back up an invalid decision trace journal: {report.error}")
        return create_verified_backup(
            self.path, destination,
            verify=lambda path: SQLiteDecisionTraceStore(
                path, trusted_checkpoint=self.trusted_checkpoint
            ).verify(),
            table_name="decision_trace_journal",
        )

    def verify(
        self,
        *,
        evidence_store: EvidenceReader | None = None,
        expected_schema_fingerprints: dict[str, str] | None = None,
        expected_planner_version: str | None = None,
        expected_policy_version: str | None = None,
    ) -> TraceStoreVerificationReport:
        """Verify the active decision-trace journal from its predecessor checkpoint."""
        with closing(self._connect()) as connection:
            checkpoint_sequence, checkpoint_hash = _read_checkpoint(connection)
            if checkpoint_sequence > 0 and self.trusted_checkpoint != (
                checkpoint_sequence, checkpoint_hash
            ):
                return TraceStoreVerificationReport(
                    False, 0, 0,
                    "non-genesis checkpoint requires a trusted archive checkpoint",
                )
            if self.trusted_checkpoint is not None and self.trusted_checkpoint != (
                checkpoint_sequence, checkpoint_hash
            ):
                return TraceStoreVerificationReport(
                    False, 0, 0, "trusted checkpoint does not match journal metadata"
                )
            count = int(
                connection.execute("SELECT COUNT(*) FROM decision_trace_journal").fetchone()[0]
            )
        if count == 0 and checkpoint_sequence > 0:
            return TraceStoreVerificationReport(True, 0, 0)
        return self.verify_segment(
            start_sequence=checkpoint_sequence + 1,
            previous_sha256=checkpoint_hash,
            evidence_store=evidence_store,
            expected_schema_fingerprints=expected_schema_fingerprints,
            expected_planner_version=expected_planner_version,
            expected_policy_version=expected_policy_version,
        )

    def verify_segment(
        self,
        *,
        start_sequence: int,
        previous_sha256: str,
        evidence_store: EvidenceReader | None = None,
        expected_schema_fingerprints: dict[str, str] | None = None,
        expected_planner_version: str | None = None,
        expected_policy_version: str | None = None,
    ) -> TraceStoreVerificationReport:
        """Verify a trace segment against an explicit predecessor checkpoint.

        Supplying an evidence store additionally verifies each trace's evidence
        references. The checkpoint itself must be authenticated by the archive
        chain verifier or another trusted anchor.
        """
        if start_sequence < 1:
            raise ValueError("start_sequence must be positive")
        if len(previous_sha256) != 64:
            raise ValueError("previous_sha256 must be a SHA-256 digest")
        try:
            int(previous_sha256, 16)
        except ValueError as exc:
            raise ValueError("previous_sha256 must be a SHA-256 digest") from exc

        with closing(self._connect()) as connection:
            rows = connection.execute(
                """
                SELECT journal.sequence, journal.trace_id, journal.payload,
                       journal.record_sha256, journal.previous_sha256, journal.entry_sha256,
                       extension.payload AS extension_payload, extension.extension_sha256
                FROM decision_trace_journal AS journal
                LEFT JOIN decision_trace_extensions AS extension
                  ON extension.trace_id = journal.trace_id
                ORDER BY journal.sequence
                """
            ).fetchall()
            orphan_extensions = 0
            if start_sequence == 1 and previous_sha256 == GENESIS:
                orphan_extensions = int(
                    connection.execute(
                        """
                        SELECT COUNT(*) FROM decision_trace_extensions AS extension
                        LEFT JOIN decision_trace_journal AS journal
                          ON journal.trace_id = extension.trace_id
                        WHERE journal.trace_id IS NULL
                        """
                    ).fetchone()[0]
                )

        if orphan_extensions:
            return TraceStoreVerificationReport(
                False, 0, 0, "orphan decision trace extension records"
            )
        if not rows:
            if start_sequence == 1 and previous_sha256 == GENESIS:
                return TraceStoreVerificationReport(True, 0, 0)
            return TraceStoreVerificationReport(False, 0, 0, "journal segment must not be empty")

        previous = previous_sha256
        evidence_checked = 0
        for expected, row in enumerate(rows, start=start_sequence):
            if row["sequence"] != expected:
                return TraceStoreVerificationReport(
                    False, expected - start_sequence, evidence_checked, "non-contiguous sequence"
                )
            if row["previous_sha256"] != previous:
                return TraceStoreVerificationReport(
                    False, expected - start_sequence, evidence_checked, "previous-entry link mismatch"
                )
            try:
                trace = DecisionTrace.model_validate_json(row["payload"])
            except (ValueError, TypeError) as exc:
                return TraceStoreVerificationReport(
                    False, expected - start_sequence, evidence_checked, f"invalid trace: {exc}"
                )
            if trace.trace_id != row["trace_id"]:
                return TraceStoreVerificationReport(
                    False, expected - start_sequence, evidence_checked, "trace ID mismatch"
                )
            if _trace_digest(trace) != trace.trace_sha256:
                return TraceStoreVerificationReport(
                    False, expected - start_sequence, evidence_checked, "decision trace digest mismatch"
                )
            record_hash = hashlib.sha256(row["payload"].encode("utf-8")).hexdigest()
            if record_hash != row["record_sha256"]:
                return TraceStoreVerificationReport(
                    False, expected - start_sequence, evidence_checked, "record digest mismatch"
                )
            entry_hash = hashlib.sha256(
                _canonical(
                    {
                        "schema_version": SCHEMA_VERSION,
                        "sequence": expected,
                        "trace_id": trace.trace_id,
                        "record_sha256": record_hash,
                        "previous_sha256": previous,
                    }
                )
            ).hexdigest()
            if entry_hash != row["entry_sha256"]:
                return TraceStoreVerificationReport(
                    False, expected - start_sequence, evidence_checked, "entry digest mismatch"
                )
            if expected_planner_version is not None and trace.planner_version != expected_planner_version:
                return TraceStoreVerificationReport(
                    False, expected - start_sequence + 1, evidence_checked,
                    f"trace {trace.trace_id}: planner version mismatch",
                )
            if expected_policy_version is not None and trace.policy_version != expected_policy_version:
                return TraceStoreVerificationReport(
                    False, expected - start_sequence + 1, evidence_checked,
                    f"trace {trace.trace_id}: policy version mismatch",
                )
            if evidence_store is not None:
                report = verify_decision_trace(
                    trace,
                    evidence_store=evidence_store,
                    expected_schema_fingerprints=expected_schema_fingerprints,
                    expected_planner_version=expected_planner_version,
                    expected_policy_version=expected_policy_version,
                )
                if not report.valid:
                    return TraceStoreVerificationReport(
                        False, expected - start_sequence + 1,
                        evidence_checked + report.evidence_checked,
                        f"trace {trace.trace_id}: {report.error}",
                    )
                evidence_checked += report.evidence_checked
            previous = entry_hash

        return TraceStoreVerificationReport(True, len(rows), evidence_checked)
    def replay(
        self,
        trace_id: str,
        *,
        evidence_store: EvidenceReader,
        expected_schema_fingerprints: dict[str, str] | None = None,
        expected_planner_version: str | None = None,
        expected_policy_version: str | None = None,
    ) -> DecisionTrace:
        """Retrieve and verify a historical trace without re-running its SQL or planner."""
        trace = self.get(trace_id)
        if trace is None:
            raise KeyError(f"decision trace not found: {trace_id}")
        report = self.verify(
            evidence_store=evidence_store,
            expected_schema_fingerprints=expected_schema_fingerprints,
        )
        if not report.valid:
            raise ValueError(f"decision trace replay verification failed: {report.error}")
        if expected_planner_version is not None and trace.planner_version != expected_planner_version:
            raise ValueError("decision trace replay verification failed: planner version mismatch")
        if expected_policy_version is not None and trace.policy_version != expected_policy_version:
            raise ValueError("decision trace replay verification failed: policy version mismatch")
        return trace


def read_trace_checkpoint(connection: sqlite3.Connection) -> tuple[int, str]:
    """Read the persisted checkpoint without initializing or mutating metadata."""
    return _read_checkpoint(connection)

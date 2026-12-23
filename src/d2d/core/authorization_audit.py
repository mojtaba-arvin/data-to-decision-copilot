from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from d2d.core.journal_lock import journal_write_lock

AUTHORIZATION_AUDIT_SCHEMA_VERSION = 1
AUTHORIZATION_POLICY_VERSION = "d2d-engine-authz-v1"
_AUTHORIZATION_AUDIT_GENESIS_HASH = "0" * 64
_AUTHORIZATION_AUDIT_TABLE = "authorization_audit_records"
_AUTHORIZATION_AUDIT_META_TABLE = "authorization_audit_meta"
_AUTHORIZATION_AUDIT_TRIGGERS = frozenset(
    {
        "authorization_audit_no_update",
        "authorization_audit_no_delete",
    }
)
_AUTHORIZATION_RESOURCES = frozenset(
    {"service", "catalog", "history", "evidence", "trace", "query", "decision"}
)
_AUTHORIZATION_REASON_CODES = frozenset(
    {
        "context_untrusted",
        "tenant_mismatch",
        "budget_exceeds_policy",
        "capability_missing",
        "capability_granted",
    }
)
_SAFE_IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_SAFE_ACTION = re.compile(r"^[a-z][a-z0-9:_-]{0,63}$")
_SAFE_POLICY_VERSION = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")


def _canonical_json(value: object) -> str:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )


@dataclass(frozen=True)
class AuthorizationAuditEvent:
    """A privacy-safe Engine authorization decision; never contains request data or credentials."""

    tenant_id: str
    subject_id: str | None
    presented_tenant_id: str | None
    resource: str
    action: str
    decision: Literal["allow", "deny"]
    reason_code: str
    policy_version: str = AUTHORIZATION_POLICY_VERSION
    event_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    occurred_at_utc: datetime = field(default_factory=lambda: datetime.now(UTC))

    def __post_init__(self) -> None:
        for field_name in ("tenant_id", "subject_id", "presented_tenant_id"):
            value = getattr(self, field_name)
            if value is not None and not _SAFE_IDENTIFIER.fullmatch(value):
                raise ValueError(f"{field_name} must be an opaque safe identifier")
        if self.resource not in _AUTHORIZATION_RESOURCES:
            raise ValueError("resource is not an audited Engine resource")
        if not _SAFE_ACTION.fullmatch(self.action):
            raise ValueError("action must be a bounded capability identifier")
        if self.decision not in {"allow", "deny"}:
            raise ValueError("decision must be allow or deny")
        if self.reason_code not in _AUTHORIZATION_REASON_CODES:
            raise ValueError("reason_code is not recognized")
        if not _SAFE_POLICY_VERSION.fullmatch(self.policy_version):
            raise ValueError("policy_version must be a bounded version identifier")
        try:
            uuid.UUID(self.event_id)
        except (ValueError, AttributeError) as exc:
            raise ValueError("event_id must be a UUID") from exc
        if (
            self.occurred_at_utc.tzinfo is None
            or self.occurred_at_utc.utcoffset() is None
            or self.occurred_at_utc.utcoffset().total_seconds() != 0
        ):
            raise ValueError("occurred_at_utc must be timezone-aware UTC")

    def to_document(self) -> dict[str, object]:
        return {
            "event_id": self.event_id,
            "occurred_at_utc": self.occurred_at_utc.isoformat().replace("+00:00", "Z"),
            "tenant_id": self.tenant_id,
            "subject_id": self.subject_id,
            "presented_tenant_id": self.presented_tenant_id,
            "resource": self.resource,
            "action": self.action,
            "decision": self.decision,
            "reason_code": self.reason_code,
            "policy_version": self.policy_version,
        }

    @classmethod
    def from_document(cls, document: dict[str, object]) -> AuthorizationAuditEvent:
        expected = {
            "event_id",
            "occurred_at_utc",
            "tenant_id",
            "subject_id",
            "presented_tenant_id",
            "resource",
            "action",
            "decision",
            "reason_code",
            "policy_version",
        }
        if set(document) != expected:
            raise ValueError("authorization audit event has an unexpected schema")
        timestamp = str(document["occurred_at_utc"])
        occurred_at = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        return cls(
            event_id=str(document["event_id"]),
            occurred_at_utc=occurred_at,
            tenant_id=str(document["tenant_id"]),
            subject_id=(
                None if document["subject_id"] is None else str(document["subject_id"])
            ),
            presented_tenant_id=(
                None
                if document["presented_tenant_id"] is None
                else str(document["presented_tenant_id"])
            ),
            resource=str(document["resource"]),
            action=str(document["action"]),
            decision=str(document["decision"]),  # type: ignore[arg-type]
            reason_code=str(document["reason_code"]),
            policy_version=str(document["policy_version"]),
        )


@dataclass(frozen=True)
class AuthorizationAuditRecord:
    sequence: int
    event: AuthorizationAuditEvent
    previous_hash: str
    entry_hash: str


@dataclass(frozen=True)
class AuthorizationAuditReport:
    valid: bool
    records_checked: int
    last_hash: str
    error: str | None = None


class AuthorizationAuditJournal:
    """Host-owned append-only hash-chain journal stored in the tenant Evidence SQLite DB."""

    def __init__(self, path: str | Path) -> None:
        raw_path = str(path)
        if not raw_path or raw_path == ":memory:":
            raise ValueError("authorization audit requires a persistent SQLite path")
        candidate = Path(path).expanduser()
        if candidate.is_symlink():
            raise ValueError("authorization audit path must not be a symlink")
        candidate.parent.mkdir(parents=True, exist_ok=True)
        if not candidate.parent.is_dir():
            raise ValueError("authorization audit parent must be a directory")
        if candidate.exists() and not candidate.is_file():
            raise ValueError("authorization audit path must be a regular file")
        self.path = candidate.resolve()
        self._initialize()
        if self.path.exists():
            os.chmod(self.path, 0o600)
        report = self.verify()
        if not report.valid:
            raise ValueError(f"authorization audit journal integrity check failed: {report.error}")

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(str(self.path), timeout=30, isolation_level=None)
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA synchronous=FULL")
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=30000")
        return connection

    def _initialize(self) -> None:
        with journal_write_lock(self.path):
            connection = self._connect()
            try:
                tables = {
                    str(row[0])
                    for row in connection.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    )
                }
                audit_tables = {
                    _AUTHORIZATION_AUDIT_TABLE,
                    _AUTHORIZATION_AUDIT_META_TABLE,
                }
                present = audit_tables.intersection(tables)
                if not present:
                    connection.executescript(
                        f"""
                        CREATE TABLE {_AUTHORIZATION_AUDIT_META_TABLE} (
                            key TEXT PRIMARY KEY,
                            value TEXT NOT NULL
                        );
                        CREATE TABLE {_AUTHORIZATION_AUDIT_TABLE} (
                            sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                            event_id TEXT NOT NULL UNIQUE,
                            payload_json TEXT NOT NULL,
                            previous_hash TEXT NOT NULL,
                            entry_hash TEXT NOT NULL
                        );
                        CREATE TRIGGER authorization_audit_no_update
                        BEFORE UPDATE ON {_AUTHORIZATION_AUDIT_TABLE}
                        BEGIN
                            SELECT RAISE(ABORT, 'authorization audit is append-only');
                        END;
                        CREATE TRIGGER authorization_audit_no_delete
                        BEFORE DELETE ON {_AUTHORIZATION_AUDIT_TABLE}
                        BEGIN
                            SELECT RAISE(ABORT, 'authorization audit is append-only');
                        END;
                        """
                    )
                    connection.execute(
                        f"INSERT INTO {_AUTHORIZATION_AUDIT_META_TABLE}(key, value) VALUES (?, ?)",
                        ("schema_version", str(AUTHORIZATION_AUDIT_SCHEMA_VERSION)),
                    )
                elif present != audit_tables:
                    raise ValueError("authorization audit journal schema is incomplete")

                meta_columns = [
                    str(row[1])
                    for row in connection.execute(
                        f"PRAGMA table_info({_AUTHORIZATION_AUDIT_META_TABLE})"
                    )
                ]
                record_columns = [
                    str(row[1])
                    for row in connection.execute(
                        f"PRAGMA table_info({_AUTHORIZATION_AUDIT_TABLE})"
                    )
                ]
                if meta_columns != ["key", "value"] or record_columns != [
                    "sequence",
                    "event_id",
                    "payload_json",
                    "previous_hash",
                    "entry_hash",
                ]:
                    raise ValueError("authorization audit journal schema is incompatible")
                version = connection.execute(
                    f"SELECT value FROM {_AUTHORIZATION_AUDIT_META_TABLE} WHERE key = ?",
                    ("schema_version",),
                ).fetchone()
                if version is None or version[0] != str(AUTHORIZATION_AUDIT_SCHEMA_VERSION):
                    raise ValueError("authorization audit journal schema version is unsupported")
                triggers = {
                    str(row[0])
                    for row in connection.execute(
                        "SELECT name FROM sqlite_master WHERE type='trigger'"
                    )
                }
                if not _AUTHORIZATION_AUDIT_TRIGGERS.issubset(triggers):
                    raise ValueError("authorization audit append-only triggers are missing")
            finally:
                connection.close()

    def append(self, event: AuthorizationAuditEvent) -> AuthorizationAuditRecord:
        if not isinstance(event, AuthorizationAuditEvent):
            raise TypeError("event must be an AuthorizationAuditEvent")
        with journal_write_lock(self.path):
            connection = self._connect()
            try:
                connection.execute("BEGIN IMMEDIATE")
                existing = connection.execute(
                    f"SELECT sequence, payload_json, previous_hash, entry_hash "
                    f"FROM {_AUTHORIZATION_AUDIT_TABLE} WHERE event_id = ?",
                    (event.event_id,),
                ).fetchone()
                if existing is not None:
                    sequence, payload_json, previous_hash, entry_hash = existing
                    document = json.loads(str(payload_json))
                    if document.get("event") != event.to_document():
                        raise ValueError("authorization audit event_id was reused with different content")
                    connection.commit()
                    return AuthorizationAuditRecord(
                        sequence=int(sequence),
                        event=event,
                        previous_hash=str(previous_hash),
                        entry_hash=str(entry_hash),
                    )

                last = connection.execute(
                    f"SELECT sequence, entry_hash FROM {_AUTHORIZATION_AUDIT_TABLE} "
                    "ORDER BY sequence DESC LIMIT 1"
                ).fetchone()
                sequence = 1 if last is None else int(last[0]) + 1
                previous_hash = (
                    _AUTHORIZATION_AUDIT_GENESIS_HASH if last is None else str(last[1])
                )
                document = {
                    "schema_version": AUTHORIZATION_AUDIT_SCHEMA_VERSION,
                    "sequence": sequence,
                    "previous_hash": previous_hash,
                    "event": event.to_document(),
                }
                payload_json = _canonical_json(document)
                entry_hash = hashlib.sha256(payload_json.encode("utf-8")).hexdigest()
                connection.execute(
                    f"INSERT INTO {_AUTHORIZATION_AUDIT_TABLE} "
                    "(sequence, event_id, payload_json, previous_hash, entry_hash) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (sequence, event.event_id, payload_json, previous_hash, entry_hash),
                )
                connection.commit()
                return AuthorizationAuditRecord(
                    sequence=sequence,
                    event=event,
                    previous_hash=previous_hash,
                    entry_hash=entry_hash,
                )
            except Exception:
                connection.rollback()
                raise
            finally:
                connection.close()

    def records(self) -> tuple[AuthorizationAuditRecord, ...]:
        with journal_write_lock(self.path):
            connection = self._connect()
            try:
                rows = connection.execute(
                    f"SELECT sequence, payload_json, previous_hash, entry_hash "
                    f"FROM {_AUTHORIZATION_AUDIT_TABLE} ORDER BY sequence"
                ).fetchall()
            finally:
                connection.close()
        records: list[AuthorizationAuditRecord] = []
        for sequence, payload_json, previous_hash, entry_hash in rows:
            document = json.loads(str(payload_json))
            event = AuthorizationAuditEvent.from_document(document["event"])
            records.append(
                AuthorizationAuditRecord(
                    sequence=int(sequence),
                    event=event,
                    previous_hash=str(previous_hash),
                    entry_hash=str(entry_hash),
                )
            )
        return tuple(records)

    def verify(self) -> AuthorizationAuditReport:
        return self.verify_path(self.path)

    @classmethod
    def verify_path(cls, path: str | Path) -> AuthorizationAuditReport:
        candidate = Path(path)
        if not candidate.exists():
            return AuthorizationAuditReport(
                valid=True,
                records_checked=0,
                last_hash=_AUTHORIZATION_AUDIT_GENESIS_HASH,
            )
        if candidate.is_symlink() or not candidate.is_file():
            return AuthorizationAuditReport(
                valid=False,
                records_checked=0,
                last_hash=_AUTHORIZATION_AUDIT_GENESIS_HASH,
                error="authorization audit path is not a regular file",
            )
        try:
            with journal_write_lock(candidate):
                connection = sqlite3.connect(str(candidate), timeout=30)
                try:
                    tables = {
                        str(row[0])
                        for row in connection.execute(
                            "SELECT name FROM sqlite_master WHERE type='table'"
                        )
                    }
                    audit_tables = {
                        _AUTHORIZATION_AUDIT_TABLE,
                        _AUTHORIZATION_AUDIT_META_TABLE,
                    }
                    present = audit_tables.intersection(tables)
                    if not present:
                        return AuthorizationAuditReport(
                            valid=True,
                            records_checked=0,
                            last_hash=_AUTHORIZATION_AUDIT_GENESIS_HASH,
                        )
                    if present != audit_tables:
                        raise ValueError("authorization audit journal schema is incomplete")
                    version = connection.execute(
                        f"SELECT value FROM {_AUTHORIZATION_AUDIT_META_TABLE} WHERE key = ?",
                        ("schema_version",),
                    ).fetchone()
                    if version is None or version[0] != str(AUTHORIZATION_AUDIT_SCHEMA_VERSION):
                        raise ValueError("authorization audit schema version is unsupported")
                    meta_columns = [
                        str(row[1])
                        for row in connection.execute(
                            f"PRAGMA table_info({_AUTHORIZATION_AUDIT_META_TABLE})"
                        )
                    ]
                    record_columns = [
                        str(row[1])
                        for row in connection.execute(
                            f"PRAGMA table_info({_AUTHORIZATION_AUDIT_TABLE})"
                        )
                    ]
                    if meta_columns != ["key", "value"] or record_columns != [
                        "sequence",
                        "event_id",
                        "payload_json",
                        "previous_hash",
                        "entry_hash",
                    ]:
                        raise ValueError("authorization audit journal schema is incompatible")
                    trigger_rows = connection.execute(
                        "SELECT name, sql FROM sqlite_master WHERE type='trigger'"
                    ).fetchall()
                    trigger_sql = {
                        str(name): re.sub(r"\\s+", " ", str(sql).lower())
                        for name, sql in trigger_rows
                    }
                    if not _AUTHORIZATION_AUDIT_TRIGGERS.issubset(trigger_sql):
                        raise ValueError("authorization audit append-only triggers are missing")
                    if (
                        "before update on authorization_audit_records" not in trigger_sql["authorization_audit_no_update"]
                        or "raise(abort" not in trigger_sql["authorization_audit_no_update"]
                        or "before delete on authorization_audit_records" not in trigger_sql["authorization_audit_no_delete"]
                        or "raise(abort" not in trigger_sql["authorization_audit_no_delete"]
                    ):
                        raise ValueError("authorization audit append-only trigger definitions are invalid")
                    rows = connection.execute(
                        f"SELECT sequence, event_id, payload_json, previous_hash, entry_hash "
                        f"FROM {_AUTHORIZATION_AUDIT_TABLE} ORDER BY sequence"
                    ).fetchall()
                finally:
                    connection.close()

            previous_hash = _AUTHORIZATION_AUDIT_GENESIS_HASH
            expected_sequence = 1
            for sequence, event_id, payload_json, stored_previous, entry_hash in rows:
                document = json.loads(str(payload_json))
                if set(document) != {"schema_version", "sequence", "previous_hash", "event"}:
                    raise ValueError("authorization audit envelope schema is invalid")
                if document["schema_version"] != AUTHORIZATION_AUDIT_SCHEMA_VERSION:
                    raise ValueError("authorization audit record schema version is unsupported")
                if int(sequence) != expected_sequence or int(document["sequence"]) != expected_sequence:
                    raise ValueError("authorization audit sequence is discontinuous")
                if str(stored_previous) != previous_hash or document["previous_hash"] != previous_hash:
                    raise ValueError("authorization audit hash chain is discontinuous")
                event = AuthorizationAuditEvent.from_document(document["event"])
                if event.event_id != str(event_id):
                    raise ValueError("authorization audit event identity does not match")
                canonical = _canonical_json(document)
                if canonical != str(payload_json):
                    raise ValueError("authorization audit payload is not canonical")
                expected_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
                if expected_hash != str(entry_hash):
                    raise ValueError("authorization audit record hash does not match")
                previous_hash = expected_hash
                expected_sequence += 1
            return AuthorizationAuditReport(
                valid=True,
                records_checked=len(rows),
                last_hash=previous_hash,
            )
        except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, json.JSONDecodeError) as exc:
            return AuthorizationAuditReport(
                valid=False,
                records_checked=0,
                last_hash=_AUTHORIZATION_AUDIT_GENESIS_HASH,
                error=str(exc),
            )

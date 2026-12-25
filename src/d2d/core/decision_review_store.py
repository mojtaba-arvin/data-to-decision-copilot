"""Append-only, hash-chained decision review events."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

GENESIS = "0" * 64
SCHEMA_VERSION = 1


class DecisionReviewEvent(BaseModel):
    """Immutable host-attributed review action; it never mutates its DecisionTrace."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    event_id: str = Field(min_length=1, max_length=80)
    trace_id: str = Field(min_length=1, max_length=80)
    tenant_id: str = Field(min_length=1, max_length=200)
    reviewer_id: str = Field(min_length=1, max_length=200)
    status: str = Field(pattern=r"^(approved|rejected|needs_changes|withdrawn)$")
    comment: str | None = Field(default=None, max_length=2_000)
    re_evaluation_conditions: tuple[str, ...] = Field(default=(), max_length=8)
    created_at: datetime
    previous_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    event_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def validate_event(self) -> DecisionReviewEvent:
        if self.created_at.tzinfo is None:
            raise ValueError("review event timestamp must be timezone-aware")
        if self.comment is not None and not self.comment.strip():
            raise ValueError("review comment must be non-empty when supplied")
        if any(not item.strip() or len(item) > 500 for item in self.re_evaluation_conditions):
            raise ValueError("re-evaluation conditions must be non-empty and bounded")
        if len(set(self.re_evaluation_conditions)) != len(self.re_evaluation_conditions):
            raise ValueError("re-evaluation conditions must be unique")
        return self


def _canonical(value: Any) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        default=str, allow_nan=False,
    ).encode("utf-8")


def _event_payload(event: DecisionReviewEvent) -> dict[str, Any]:
    return event.model_dump(mode="json", exclude={"event_sha256"})


def _event_digest(event: DecisionReviewEvent) -> str:
    return hashlib.sha256(_canonical(_event_payload(event))).hexdigest()


@dataclass(frozen=True, slots=True)
class DecisionReviewVerification:
    valid: bool
    events_checked: int
    error: str | None = None


class SQLiteDecisionReviewStore:
    """Tenant-scoped append-only review history with a verifiable SHA-256 chain."""

    def __init__(self, path: str | Path, *, tenant_id: str) -> None:
        if not tenant_id.strip():
            raise ValueError("review store tenant ID must be non-empty")
        self.path = str(path)
        self.tenant_id = tenant_id
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as connection:
            tables = {
                str(row[0])
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
            if not {
                "trace_store_meta",
                "decision_trace_journal",
                "decision_trace_extensions",
            }.issubset(tables):
                raise RuntimeError(
                    "decision review journal must share an initialized decision trace database"
                )
            connection.execute(
                """CREATE TABLE IF NOT EXISTS decision_review_meta (
                    key TEXT PRIMARY KEY, value TEXT NOT NULL
                )"""
            )
            connection.execute(
                """CREATE TABLE IF NOT EXISTS decision_review_events (
                    sequence INTEGER PRIMARY KEY,
                    event_id TEXT NOT NULL UNIQUE,
                    trace_id TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    previous_sha256 TEXT NOT NULL,
                    event_sha256 TEXT NOT NULL
                )"""
            )
            connection.execute(
                """INSERT OR IGNORE INTO decision_review_meta(key, value)
                   VALUES ('schema_version', ?)""",
                (str(SCHEMA_VERSION),),
            )
            connection.execute(
                """INSERT OR IGNORE INTO decision_review_meta(key, value)
                   VALUES ('tenant_id', ?)""",
                (tenant_id,),
            )
            metadata = {
                str(row["key"]): str(row["value"])
                for row in connection.execute(
                    "SELECT key, value FROM decision_review_meta"
                ).fetchall()
            }
            if metadata.get("schema_version") != str(SCHEMA_VERSION):
                raise RuntimeError("unsupported decision review schema version")
            if metadata.get("tenant_id") != tenant_id:
                raise RuntimeError("decision review store belongs to a different tenant")
            connection.execute(
                """CREATE TRIGGER IF NOT EXISTS decision_review_no_update
                   BEFORE UPDATE ON decision_review_events
                   BEGIN SELECT RAISE(ABORT, 'decision review history is append-only'); END"""
            )
            connection.execute(
                """CREATE TRIGGER IF NOT EXISTS decision_review_no_delete
                   BEFORE DELETE ON decision_review_events
                   BEGIN SELECT RAISE(ABORT, 'decision review history is append-only'); END"""
            )

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=10.0, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 10000")
        connection.execute("PRAGMA synchronous = FULL")
        return connection

    def append(
        self, *, trace_id: str, tenant_id: str, reviewer_id: str, status: str,
        created_at: datetime, comment: str | None = None,
        re_evaluation_conditions: tuple[str, ...] = (),
    ) -> DecisionReviewEvent:
        """Append one review event; reviewer identity must come from the trusted host."""
        if tenant_id != self.tenant_id:
            raise PermissionError("review event tenant does not match the review store scope")
        with closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                previous = connection.execute(
                    "SELECT event_sha256 FROM decision_review_events ORDER BY sequence DESC LIMIT 1"
                ).fetchone()
                previous_sha256 = str(previous["event_sha256"]) if previous else GENESIS
                event = DecisionReviewEvent(
                    event_id=str(uuid.uuid4()),
                    trace_id=trace_id,
                    tenant_id=tenant_id,
                    reviewer_id=reviewer_id,
                    status=status,
                    comment=comment,
                    re_evaluation_conditions=re_evaluation_conditions,
                    created_at=created_at,
                    previous_sha256=previous_sha256,
                    event_sha256="0" * 64,
                )
                event = event.model_copy(update={"event_sha256": _event_digest(event)})
                sequence = connection.execute(
                    "SELECT COALESCE(MAX(sequence), 0) + 1 AS next FROM decision_review_events"
                ).fetchone()["next"]
                connection.execute(
                    """INSERT INTO decision_review_events
                       (sequence, event_id, trace_id, payload, previous_sha256, event_sha256)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (
                        sequence, event.event_id, event.trace_id,
                        _canonical(event.model_dump(mode="json")).decode("utf-8"),
                        event.previous_sha256, event.event_sha256,
                    ),
                )
                connection.commit()
                return event
            except Exception:
                connection.rollback()
                raise

    def list_for_trace(self, trace_id: str) -> tuple[DecisionReviewEvent, ...]:
        report = self.verify()
        if not report.valid:
            raise ValueError(f"decision review history verification failed: {report.error}")
        with closing(self._connect()) as connection:
            rows = connection.execute(
                "SELECT payload FROM decision_review_events WHERE trace_id = ? ORDER BY sequence",
                (trace_id,),
            ).fetchall()
        return tuple(DecisionReviewEvent.model_validate_json(row["payload"]) for row in rows)

    def current_status(self, trace_id: str) -> str | None:
        events = self.list_for_trace(trace_id)
        return events[-1].status if events else None

    def verify(self) -> DecisionReviewVerification:
        with closing(self._connect()) as connection:
            rows = connection.execute(
                """SELECT sequence, event_id, trace_id, payload, previous_sha256, event_sha256
                   FROM decision_review_events ORDER BY sequence"""
            ).fetchall()
        previous = GENESIS
        for expected_sequence, row in enumerate(rows, start=1):
            try:
                if row["sequence"] != expected_sequence:
                    raise ValueError("review event sequence is not contiguous")
                event = DecisionReviewEvent.model_validate_json(row["payload"])
                if event.event_id != row["event_id"] or event.trace_id != row["trace_id"]:
                    raise ValueError("review event identity mismatch")
                if event.tenant_id != self.tenant_id:
                    raise ValueError("review event tenant scope mismatch")
                if event.previous_sha256 != previous or row["previous_sha256"] != previous:
                    raise ValueError("review event chain predecessor mismatch")
                digest = _event_digest(event)
                if event.event_sha256 != digest or row["event_sha256"] != digest:
                    raise ValueError("review event digest mismatch")
                previous = digest
            except Exception as exc:
                return DecisionReviewVerification(False, expected_sequence - 1, str(exc))
        return DecisionReviewVerification(True, len(rows))


__all__ = [
    "DecisionReviewEvent",
    "DecisionReviewVerification",
    "SQLiteDecisionReviewStore",
]

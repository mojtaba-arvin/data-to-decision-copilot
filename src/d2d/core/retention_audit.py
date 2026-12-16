"""Durable, append-only audit journal for policy-governed retention deletion.

The journal records exact deletion intent and verified completion. The executor
is a separate component; this journal remains the durable audit source of truth.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Lock
from typing import Literal, cast

from d2d.core.journal_lock import journal_write_lock

RETENTION_AUDIT_SCHEMA_VERSION = 1
RETENTION_INTENT_PAYLOAD_SCHEMA_VERSION = 3
_GENESIS = "0" * 64
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


def _utc(value: str, field: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{field} must be an ISO-8601 UTC timestamp") from exc
    if parsed.tzinfo is None or parsed.utcoffset() != timedelta(0):
        raise ValueError(f"{field} must use UTC")
    return parsed.astimezone(UTC)


def _identifier(value: str, field: str) -> None:
    if not _ID.fullmatch(value):
        raise ValueError(f"{field} is invalid")


def _digest(value: str, field: str) -> None:
    if not _SHA256.fullmatch(value):
        raise ValueError(f"{field} must be a lowercase SHA-256 digest")


def _canonical(value: object) -> str:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


@dataclass(frozen=True, slots=True)
class RetentionSegmentRef:
    """Immutable archive segment identity and covered sequence range."""

    kind: Literal["evidence", "decision_trace"]
    segment_id: str
    sha256: str
    sequence_start: int
    sequence_end: int

    def __post_init__(self) -> None:
        if self.kind not in {"evidence", "decision_trace"}:
            raise ValueError("segment kind is unsupported")
        _identifier(self.segment_id, "segment_id")
        _digest(self.sha256, "segment sha256")
        if self.sequence_start < 1 or self.sequence_end < self.sequence_start:
            raise ValueError("segment sequence range is invalid")


@dataclass(frozen=True, slots=True)
class RetentionSurvivingCopy:
    """One independently verified surviving copy reference."""

    copy_id: str
    failure_domain: str
    verification_sha256: str
    verified_at_utc: str

    def __post_init__(self) -> None:
        _identifier(self.copy_id, "copy_id")
        _identifier(self.failure_domain, "failure_domain")
        _digest(self.verification_sha256, "verification_sha256")
        _utc(self.verified_at_utc, "surviving copy verified_at_utc")


@dataclass(frozen=True, slots=True)
class RetentionAnchorIdentity:
    """Metadata identity for an independently verified retained-prefix anchor.

    This value object validates shape and chain succession only. Callers must
    construct it from the upstream anchor verifier's evidence; it does not
    authenticate the source evidence or read the independent guard.
    """

    anchor_id: str
    generation: int
    sha256: str
    previous_anchor_sha256: str | None
    verification_evidence_sha256: str

    def __post_init__(self) -> None:
        _identifier(self.anchor_id, "anchor_id")
        if (
            isinstance(self.generation, bool)
            or self.generation < 1
        ):
            raise ValueError("anchor generation must be a positive integer")
        _digest(self.sha256, "anchor sha256")
        if self.previous_anchor_sha256 is not None:
            _digest(self.previous_anchor_sha256, "previous_anchor_sha256")
        _digest(self.verification_evidence_sha256, "anchor verification evidence sha256")

    def to_document(self) -> dict[str, object]:
        return {
            "anchor_id": self.anchor_id,
            "generation": self.generation,
            "sha256": self.sha256,
            "previous_anchor_sha256": self.previous_anchor_sha256,
            "verification_evidence_sha256": self.verification_evidence_sha256,
        }

    @classmethod
    def from_document(cls, document: object) -> RetentionAnchorIdentity:
        expected = {
            "anchor_id", "generation", "sha256", "previous_anchor_sha256",
            "verification_evidence_sha256",
        }
        if not isinstance(document, dict):
            raise ValueError("retention anchor identity fields are incomplete or unexpected")
        document = cast(dict[str, object], document)
        if set(document) != expected:
            raise ValueError("retention anchor identity fields are incomplete or unexpected")
        if not isinstance(document["anchor_id"], str):
            raise ValueError("anchor_id is invalid")
        if (
            isinstance(document["generation"], bool)
            or not isinstance(document["generation"], int)
        ):
            raise ValueError("anchor generation must be a positive integer")
        if not isinstance(document["sha256"], str):
            raise ValueError("anchor sha256 must be a lowercase SHA-256 digest")
        previous = document["previous_anchor_sha256"]
        if previous is not None and not isinstance(previous, str):
            raise ValueError("previous_anchor_sha256 must be a digest or null")
        if not isinstance(document["verification_evidence_sha256"], str):
            raise ValueError("anchor verification evidence sha256 is invalid")
        return cls(
            anchor_id=document["anchor_id"],
            generation=document["generation"],
            sha256=document["sha256"],
            previous_anchor_sha256=previous,
            verification_evidence_sha256=document["verification_evidence_sha256"],
        )

    def validate_successor(self, next_anchor: RetentionAnchorIdentity) -> None:
        if next_anchor.generation != self.generation + 1:
            raise ValueError("next anchor generation must advance by exactly one")
        if next_anchor.previous_anchor_sha256 != self.sha256:
            raise ValueError("next anchor must extend the current anchor digest")
        if next_anchor.anchor_id == self.anchor_id:
            raise ValueError("next anchor ID must differ from the current anchor ID")


@dataclass(frozen=True, slots=True)
class RetentionDeletionIntent:
    """Operator-authorized intent; recording it does not delete anything."""

    deletion_id: str
    pair_id: str
    policy_id: str
    policy_revision: int
    policy_sha256: str
    plan_sha256: str
    current_anchor: RetentionAnchorIdentity
    next_anchor: RetentionAnchorIdentity
    actor: str
    approval_reference: str
    requested_at_utc: str
    plan_expires_at_utc: str
    segments: tuple[RetentionSegmentRef, ...]
    surviving_copies: tuple[RetentionSurvivingCopy, ...]

    def __post_init__(self) -> None:
        for field, value in (
            ("deletion_id", self.deletion_id),
            ("pair_id", self.pair_id),
            ("policy_id", self.policy_id),
            ("actor", self.actor),
            ("approval_reference", self.approval_reference),
        ):
            _identifier(value, field)
        if self.policy_revision < 1:
            raise ValueError("policy_revision must be positive")
        _digest(self.policy_sha256, "policy_sha256")
        _digest(self.plan_sha256, "plan_sha256")
        self.current_anchor.validate_successor(self.next_anchor)
        requested = _utc(self.requested_at_utc, "requested_at_utc")
        expires = _utc(self.plan_expires_at_utc, "plan_expires_at_utc")
        if expires <= requested:
            raise ValueError("plan expiry must be after the request timestamp")
        if not self.segments:
            raise ValueError("deletion intent must include complete archive segments")
        if {item.kind for item in self.segments} != {"evidence", "decision_trace"}:
            raise ValueError("deletion intent must include evidence and decision-trace segments")
        segment_ids = [item.segment_id for item in self.segments]
        if len(segment_ids) != len(set(segment_ids)):
            raise ValueError("deletion intent segment IDs must be unique")
        if len(self.surviving_copies) < 2:
            raise ValueError("at least two verified surviving copies are required")
        copy_ids = [item.copy_id for item in self.surviving_copies]
        if len(copy_ids) != len(set(copy_ids)):
            raise ValueError("surviving copy IDs must be unique")
        failure_domains = [item.failure_domain for item in self.surviving_copies]
        if len(failure_domains) != len(set(failure_domains)):
            raise ValueError("surviving copies must use distinct failure domains")


@dataclass(frozen=True, slots=True)
class RetentionDeletionCompletion:
    """Post-operation record for an externally completed deletion."""

    deletion_id: str
    completed_at_utc: str
    deleted_segment_ids: tuple[str, ...]

    def __post_init__(self) -> None:
        _identifier(self.deletion_id, "deletion_id")
        _utc(self.completed_at_utc, "completed_at_utc")
        if not self.deleted_segment_ids:
            raise ValueError("completion must identify deleted segments")
        for item in self.deleted_segment_ids:
            _identifier(item, "deleted_segment_id")
        if len(self.deleted_segment_ids) != len(set(self.deleted_segment_ids)):
            raise ValueError("deleted segment IDs must be unique")


@dataclass(frozen=True, slots=True)
class RetentionAuditReport:
    valid: bool
    records_checked: int
    pending_deletion_ids: tuple[str, ...]
    error: str | None = None


class RetentionDeletionJournal:
    """SQLite append-only intent/completion journal with a tamper-evident hash chain.

    The journal is an audit primitive only. It intentionally exposes no file
    deletion method and treats an intent without completion as pending work.
    """

    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        self._lock = Lock()
        self._connection = sqlite3.connect(
            self.path, timeout=5.0, check_same_thread=False, isolation_level=None
        )
        self._connection.row_factory = sqlite3.Row
        self._connection.execute("PRAGMA busy_timeout = 5000")
        self._connection.execute("PRAGMA journal_mode = WAL")
        self._connection.execute("PRAGMA synchronous = FULL")
        self._initialize()

    def _initialize(self) -> None:
        self._connection.execute("BEGIN IMMEDIATE")
        try:
            self._connection.execute(
                """CREATE TABLE IF NOT EXISTS retention_audit_meta (
                    key TEXT PRIMARY KEY, value TEXT NOT NULL
                )"""
            )
            self._connection.execute(
                """CREATE TABLE IF NOT EXISTS retention_audit (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    deletion_id TEXT NOT NULL,
                    event_type TEXT NOT NULL CHECK(event_type IN ('intent', 'completion')),
                    payload_json TEXT NOT NULL,
                    previous_hash TEXT NOT NULL,
                    entry_hash TEXT NOT NULL,
                    UNIQUE(deletion_id, event_type)
                )"""
            )
            version = self._connection.execute(
                "SELECT value FROM retention_audit_meta WHERE key = 'schema_version'"
            ).fetchone()
            if version is None:
                self._connection.execute(
                    "INSERT INTO retention_audit_meta(key, value) VALUES ('schema_version', ?)",
                    (str(RETENTION_AUDIT_SCHEMA_VERSION),),
                )
            elif str(version["value"]) != str(RETENTION_AUDIT_SCHEMA_VERSION):
                raise RuntimeError("unsupported retention audit schema version")
            self._connection.execute(
                """CREATE TRIGGER IF NOT EXISTS retention_audit_no_update
                BEFORE UPDATE ON retention_audit
                BEGIN SELECT RAISE(ABORT, 'retention audit is append-only'); END"""
            )
            self._connection.execute(
                """CREATE TRIGGER IF NOT EXISTS retention_audit_no_delete
                BEFORE DELETE ON retention_audit
                BEGIN SELECT RAISE(ABORT, 'retention audit is append-only'); END"""
            )
            self._connection.execute("COMMIT")
        except Exception:
            if self._connection.in_transaction:
                self._connection.execute("ROLLBACK")
            self._connection.close()
            raise

    def _append(self, deletion_id: str, event_type: str, payload: dict[str, object]) -> int:
        payload_json = _canonical(payload)
        existing = self._connection.execute(
            "SELECT sequence, payload_json FROM retention_audit "
            "WHERE deletion_id = ? AND event_type = ?",
            (deletion_id, event_type),
        ).fetchone()
        if existing is not None:
            if str(existing["payload_json"]) != payload_json:
                raise ValueError("idempotency key already exists with different audit content")
            return int(existing["sequence"])
        previous = self._connection.execute(
            "SELECT entry_hash FROM retention_audit ORDER BY sequence DESC LIMIT 1"
        ).fetchone()
        previous_hash = _GENESIS if previous is None else str(previous["entry_hash"])
        sequence = int(
            self._connection.execute(
                "SELECT COALESCE(MAX(sequence), 0) + 1 AS next_sequence FROM retention_audit"
            ).fetchone()["next_sequence"]
        )
        digest_payload = {
            "sequence": sequence,
            "deletion_id": deletion_id,
            "event_type": event_type,
            "payload": payload,
            "previous_hash": previous_hash,
        }
        entry_hash = hashlib.sha256(_canonical(digest_payload).encode("utf-8")).hexdigest()
        self._connection.execute(
            """INSERT INTO retention_audit(
                sequence, deletion_id, event_type, payload_json, previous_hash, entry_hash
            ) VALUES (?, ?, ?, ?, ?, ?)""",
            (sequence, deletion_id, event_type, payload_json, previous_hash, entry_hash),
        )
        return sequence

    def record_intent(self, intent: RetentionDeletionIntent) -> int:
        """Append or idempotently retrieve one deletion intent."""
        payload: dict[str, object] = {
            "pair_id": intent.pair_id,
            "policy_id": intent.policy_id,
            "policy_revision": intent.policy_revision,
            "policy_sha256": intent.policy_sha256,
            "plan_sha256": intent.plan_sha256,
            "payload_schema_version": RETENTION_INTENT_PAYLOAD_SCHEMA_VERSION,
            "current_anchor": intent.current_anchor.to_document(),
            "next_anchor": intent.next_anchor.to_document(),
            "actor": intent.actor,
            "approval_reference": intent.approval_reference,
            "requested_at_utc": intent.requested_at_utc,
            "plan_expires_at_utc": intent.plan_expires_at_utc,
            "segments": [
                {
                    "kind": item.kind,
                    "segment_id": item.segment_id,
                    "sha256": item.sha256,
                    "sequence_start": item.sequence_start,
                    "sequence_end": item.sequence_end,
                }
                for item in intent.segments
            ],
            "surviving_copies": [
                {
                    "copy_id": item.copy_id,
                    "failure_domain": item.failure_domain,
                    "verification_sha256": item.verification_sha256,
                    "verified_at_utc": item.verified_at_utc,
                }
                for item in intent.surviving_copies
            ],
        }
        with self._lock, journal_write_lock(self.path):
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                sequence = self._append(intent.deletion_id, "intent", payload)
                self._connection.execute("COMMIT")
                return sequence
            except Exception:
                if self._connection.in_transaction:
                    self._connection.execute("ROLLBACK")
                raise

    def record_completion(self, completion: RetentionDeletionCompletion) -> int:
        """Record completed external deletion only when it exactly matches an intent."""
        with self._lock, journal_write_lock(self.path):
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                row = self._connection.execute(
                    "SELECT payload_json FROM retention_audit "
                    "WHERE deletion_id = ? AND event_type = 'intent'",
                    (completion.deletion_id,),
                ).fetchone()
                if row is None:
                    raise ValueError("deletion completion has no durable intent")
                intent_payload = json.loads(str(row["payload_json"]))
                payload_version = intent_payload.get("payload_schema_version", 1)
                if (
                    isinstance(payload_version, bool)
                    or not isinstance(payload_version, int)
                    or payload_version != RETENTION_INTENT_PAYLOAD_SCHEMA_VERSION
                ):
                    raise ValueError("legacy retention intent lacks restart-safe copy evidence timestamps")
                requested_at = _utc(
                    str(intent_payload["requested_at_utc"]), "requested_at_utc"
                )
                completed_at = _utc(completion.completed_at_utc, "completed_at_utc")
                if completed_at < requested_at:
                    raise ValueError("completion timestamp precedes durable intent")
                expected = sorted(item["segment_id"] for item in intent_payload["segments"])
                actual = sorted(completion.deleted_segment_ids)
                if actual != expected:
                    raise ValueError("completion segment set does not match the durable intent")
                payload: dict[str, object] = {
                    "completed_at_utc": completion.completed_at_utc,
                    "deleted_segment_ids": list(completion.deleted_segment_ids),
                }
                sequence = self._append(completion.deletion_id, "completion", payload)
                self._connection.execute("COMMIT")
                return sequence
            except Exception:
                if self._connection.in_transaction:
                    self._connection.execute("ROLLBACK")
                raise

    def has_event(self, deletion_id: str, event_type: Literal["intent", "completion"]) -> bool:
        """Return whether one exact audit event is already durable."""
        _identifier(deletion_id, "deletion_id")
        if event_type not in {"intent", "completion"}:
            raise ValueError("retention audit event type is unsupported")
        with self._lock:
            row = self._connection.execute(
                "SELECT 1 FROM retention_audit WHERE deletion_id = ? AND event_type = ?",
                (deletion_id, event_type),
            ).fetchone()
        return row is not None

    def pending_deletion_ids(self) -> tuple[str, ...]:
        """Return intents that have no matching completion event."""
        with self._lock:
            rows = self._connection.execute(
                """SELECT intent.deletion_id
                FROM retention_audit AS intent
                LEFT JOIN retention_audit AS completion
                  ON completion.deletion_id = intent.deletion_id
                 AND completion.event_type = 'completion'
                WHERE intent.event_type = 'intent' AND completion.sequence IS NULL
                ORDER BY intent.sequence"""
            ).fetchall()
        return tuple(str(row["deletion_id"]) for row in rows)

    def _intent_from_payload(
        self,
        deletion_id: str,
        payload: object,
    ) -> RetentionDeletionIntent:
        if not isinstance(payload, dict):
            raise ValueError("retention intent payload must be an object")
        document = cast(dict[str, object], payload)
        payload_version = document.get("payload_schema_version", 1)
        if (
            isinstance(payload_version, bool)
            or not isinstance(payload_version, int)
            or payload_version != RETENTION_INTENT_PAYLOAD_SCHEMA_VERSION
        ):
            raise ValueError(
                "legacy pending intent cannot be rehydrated safely; re-approval is required"
            )
        expected_fields = {
            "pair_id",
            "policy_id",
            "policy_revision",
            "policy_sha256",
            "plan_sha256",
            "payload_schema_version",
            "current_anchor",
            "next_anchor",
            "actor",
            "approval_reference",
            "requested_at_utc",
            "plan_expires_at_utc",
            "segments",
            "surviving_copies",
        }
        if set(document) != expected_fields:
            raise ValueError("retention intent payload fields are incomplete or unexpected")
        def required_text(value: object, field: str) -> str:
            if not isinstance(value, str):
                raise ValueError(f"retention intent {field} must be a string")
            return value

        revision = document["policy_revision"]
        if isinstance(revision, bool) or not isinstance(revision, int):
            raise ValueError("retention intent policy_revision must be an integer")

        raw_segments = document["segments"]
        if not isinstance(raw_segments, list):
            raise ValueError("retention intent segment list is invalid")
        segments: list[RetentionSegmentRef] = []
        for raw_segment in cast(list[object], raw_segments):
            if not isinstance(raw_segment, dict):
                raise ValueError("retention intent segment entry is invalid")
            item = cast(dict[str, object], raw_segment)
            kind = required_text(item.get("kind"), "segment kind")
            if kind not in {"evidence", "decision_trace"}:
                raise ValueError("retention intent segment kind is unsupported")
            sequence_start = item.get("sequence_start")
            sequence_end = item.get("sequence_end")
            if (
                isinstance(sequence_start, bool)
                or not isinstance(sequence_start, int)
                or isinstance(sequence_end, bool)
                or not isinstance(sequence_end, int)
            ):
                raise ValueError("retention intent segment sequence range is invalid")
            segments.append(
                RetentionSegmentRef(
                    kind=cast(Literal["evidence", "decision_trace"], kind),
                    segment_id=required_text(item.get("segment_id"), "segment_id"),
                    sha256=required_text(item.get("sha256"), "segment sha256"),
                    sequence_start=sequence_start,
                    sequence_end=sequence_end,
                )
            )

        raw_copies = document["surviving_copies"]
        if not isinstance(raw_copies, list):
            raise ValueError("retention intent surviving-copy list is invalid")
        copies: list[RetentionSurvivingCopy] = []
        for raw_copy in cast(list[object], raw_copies):
            if not isinstance(raw_copy, dict):
                raise ValueError("retention intent surviving-copy entry is invalid")
            item = cast(dict[str, object], raw_copy)
            copies.append(
                RetentionSurvivingCopy(
                    copy_id=required_text(item.get("copy_id"), "copy_id"),
                    failure_domain=required_text(item.get("failure_domain"), "failure_domain"),
                    verification_sha256=required_text(
                        item.get("verification_sha256"),
                        "verification_sha256",
                    ),
                    verified_at_utc=required_text(
                        item.get("verified_at_utc"),
                        "verified_at_utc",
                    ),
                )
            )

        return RetentionDeletionIntent(
            deletion_id=deletion_id,
            pair_id=required_text(document["pair_id"], "pair_id"),
            policy_id=required_text(document["policy_id"], "policy_id"),
            policy_revision=revision,
            policy_sha256=required_text(document["policy_sha256"], "policy_sha256"),
            plan_sha256=required_text(document["plan_sha256"], "plan_sha256"),
            current_anchor=RetentionAnchorIdentity.from_document(document["current_anchor"]),
            next_anchor=RetentionAnchorIdentity.from_document(document["next_anchor"]),
            actor=required_text(document["actor"], "actor"),
            approval_reference=required_text(document["approval_reference"], "approval_reference"),
            requested_at_utc=required_text(document["requested_at_utc"], "requested_at_utc"),
            plan_expires_at_utc=required_text(
                document["plan_expires_at_utc"],
                "plan_expires_at_utc",
            ),
            segments=tuple(segments),
            surviving_copies=tuple(copies),
        )

    def load_intent(self, deletion_id: str) -> RetentionDeletionIntent:
        """Load one exact, restart-recoverable v3 intent after verifying the journal."""
        _identifier(deletion_id, "deletion_id")
        report = self.verify()
        if not report.valid:
            raise ValueError(report.error or "retention audit journal verification failed")
        with self._lock:
            row = self._connection.execute(
                "SELECT payload_json FROM retention_audit "
                "WHERE deletion_id = ? AND event_type = 'intent'",
                (deletion_id,),
            ).fetchone()
        if row is None:
            raise KeyError(f"retention deletion intent not found: {deletion_id}")
        try:
            payload = json.loads(str(row["payload_json"]))
        except json.JSONDecodeError as exc:
            raise ValueError("retention intent payload is not valid JSON") from exc
        return self._intent_from_payload(deletion_id, payload)

    def pending_intents(self) -> tuple[RetentionDeletionIntent, ...]:
        """Load all pending v3 intents; legacy pending payloads fail closed."""
        report = self.verify()
        if not report.valid:
            raise ValueError(report.error or "retention audit journal verification failed")
        if not report.pending_deletion_ids:
            return ()
        with self._lock:
            rows = self._connection.execute(
                "SELECT deletion_id, payload_json FROM retention_audit "
                "WHERE event_type = 'intent' ORDER BY sequence"
            ).fetchall()
        payloads = {
            str(row["deletion_id"]): json.loads(str(row["payload_json"]))
            for row in rows
        }
        return tuple(
            self._intent_from_payload(deletion_id, payloads[deletion_id])
            for deletion_id in report.pending_deletion_ids
        )

    def verify(self) -> RetentionAuditReport:
        """Verify SQLite integrity, schema version, event pairing, and hash chain."""
        with self._lock:
            try:
                integrity = self._connection.execute("PRAGMA integrity_check").fetchone()
                if integrity is None or integrity[0] != "ok":
                    return RetentionAuditReport(False, 0, (), "SQLite integrity_check failed")
                version = self._connection.execute(
                    "SELECT value FROM retention_audit_meta WHERE key = 'schema_version'"
                ).fetchone()
                if version is None or str(version["value"]) != str(RETENTION_AUDIT_SCHEMA_VERSION):
                    return RetentionAuditReport(False, 0, (), "retention audit schema version mismatch")
                rows = self._connection.execute(
                    "SELECT sequence, deletion_id, event_type, payload_json, previous_hash, entry_hash "
                    "FROM retention_audit ORDER BY sequence"
                ).fetchall()
                previous_hash = _GENESIS
                intents: dict[str, dict[str, object]] = {}
                completions: set[str] = set()
                for expected_sequence, row in enumerate(rows, start=1):
                    payload = cast(dict[str, object], json.loads(str(row["payload_json"])))
                    if int(row["sequence"]) != expected_sequence:
                        raise ValueError("retention audit sequence is not contiguous")
                    if str(row["previous_hash"]) != previous_hash:
                        raise ValueError("retention audit previous hash mismatch")
                    event_type = str(row["event_type"])
                    deletion_id = str(row["deletion_id"])
                    if event_type == "intent":
                        payload_version = payload.get("payload_schema_version", 1)
                        if (
                            isinstance(payload_version, bool)
                            or not isinstance(payload_version, int)
                        ):
                            raise ValueError("retention intent payload schema version is invalid")
                        if payload_version == 1:
                            if "current_anchor" in payload or "next_anchor" in payload:
                                raise ValueError(
                                    "legacy retention intent has partial anchor identity binding"
                                )
                        elif payload_version in {2, RETENTION_INTENT_PAYLOAD_SCHEMA_VERSION}:
                            current_anchor = RetentionAnchorIdentity.from_document(
                                payload.get("current_anchor")
                            )
                            next_anchor = RetentionAnchorIdentity.from_document(
                                payload.get("next_anchor")
                            )
                            current_anchor.validate_successor(next_anchor)
                            raw_copies = payload.get("surviving_copies")
                            if not isinstance(raw_copies, list) or len(cast(list[object], raw_copies)) < 2:
                                raise ValueError("retention intent surviving-copy list is invalid")
                            seen_copy_ids: set[str] = set()
                            seen_failure_domains: set[str] = set()
                            for raw_copy_value in cast(list[object], raw_copies):
                                if not isinstance(raw_copy_value, dict):
                                    raise ValueError("retention intent surviving-copy entry is invalid")
                                raw_copy = cast(dict[str, object], raw_copy_value)
                                copy_id = raw_copy.get("copy_id")
                                failure_domain = raw_copy.get("failure_domain")
                                verification_sha256 = raw_copy.get("verification_sha256")
                                if (
                                    not isinstance(copy_id, str)
                                    or not isinstance(failure_domain, str)
                                    or not isinstance(verification_sha256, str)
                                ):
                                    raise ValueError("retention intent surviving-copy identity is invalid")
                                _identifier(copy_id, "copy_id")
                                _identifier(failure_domain, "failure_domain")
                                _digest(verification_sha256, "verification_sha256")
                                if copy_id in seen_copy_ids or failure_domain in seen_failure_domains:
                                    raise ValueError("retention intent surviving copies are not independent")
                                seen_copy_ids.add(copy_id)
                                seen_failure_domains.add(failure_domain)
                                if payload_version == RETENTION_INTENT_PAYLOAD_SCHEMA_VERSION:
                                    verified_at = raw_copy.get("verified_at_utc")
                                    if not isinstance(verified_at, str):
                                        raise ValueError("retention intent copy verification timestamp is missing")
                                    _utc(verified_at, "surviving copy verified_at_utc")
                                elif "verified_at_utc" in raw_copy:
                                    raise ValueError("legacy retention intent contains unexpected copy timestamp")
                        else:
                            raise ValueError("unsupported retention intent payload schema version")
                        intents[deletion_id] = payload
                    elif event_type == "completion":
                        if deletion_id not in intents:
                            raise ValueError("retention completion has no preceding intent")
                        raw_segments = intents[deletion_id].get("segments")
                        if not isinstance(raw_segments, list):
                            raise ValueError("retention intent segment list is invalid")
                        segment_rows = cast(list[dict[str, object]], raw_segments)
                        expected = sorted(str(item["segment_id"]) for item in segment_rows)
                        raw_deleted = payload.get("deleted_segment_ids")
                        if not isinstance(raw_deleted, list):
                            raise ValueError("retention completion segment list is invalid")
                        requested_at = _utc(
                            str(intents[deletion_id]["requested_at_utc"]), "requested_at_utc"
                        )
                        completed_at = _utc(
                            str(payload["completed_at_utc"]), "completed_at_utc"
                        )
                        if completed_at < requested_at:
                            raise ValueError("retention completion timestamp precedes intent")
                        deleted_values = cast(list[object], raw_deleted)
                        actual = sorted(str(item) for item in deleted_values)
                        if actual != expected:
                            raise ValueError("retention completion segment set mismatch")
                        completions.add(deletion_id)
                    else:
                        raise ValueError("unknown retention audit event type")
                    digest_payload = {
                        "sequence": expected_sequence,
                        "deletion_id": deletion_id,
                        "event_type": event_type,
                        "payload": payload,
                        "previous_hash": previous_hash,
                    }
                    calculated = hashlib.sha256(
                        _canonical(digest_payload).encode("utf-8")
                    ).hexdigest()
                    if calculated != str(row["entry_hash"]):
                        raise ValueError("retention audit hash chain mismatch")
                    previous_hash = calculated
                pending = tuple(item for item in intents if item not in completions)
                return RetentionAuditReport(True, len(rows), pending)
            except (ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
                return RetentionAuditReport(False, 0, (), str(exc))

    def close(self) -> None:
        with self._lock:
            self._connection.close()


__all__ = [
    "RETENTION_AUDIT_SCHEMA_VERSION",
    "RETENTION_INTENT_PAYLOAD_SCHEMA_VERSION",
    "RetentionAnchorIdentity",
    "RetentionAuditReport",
    "RetentionDeletionCompletion",
    "RetentionDeletionIntent",
    "RetentionDeletionJournal",
    "RetentionSegmentRef",
    "RetentionSurvivingCopy",
]

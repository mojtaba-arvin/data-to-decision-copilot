"""Durable, append-only intent ledger for crash-recoverable paired journal rotation.

The ledger records the irreversible boundaries of a future rotation coordinator.
It does not create archive segments, replace databases, or advance checkpoints.
Callers must hold the paired journal writer locks while appending transitions.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal, cast
from uuid import uuid4

GENESIS = "0" * 64
_MAX_LEDGER_BYTES = 64 * 1024
_ROTATION_ID = re.compile(r"[0-9a-f]{32}\Z")
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")

RotationPhase = Literal[
    "prepared",
    "segments_published",
    "evidence_replaced",
    "trace_replaced",
    "completed",
]
_PHASES: tuple[RotationPhase, ...] = (
    "prepared",
    "segments_published",
    "evidence_replaced",
    "trace_replaced",
    "completed",
)
_EVENT_FIELDS = {
    "format_version",
    "rotation_id",
    "sequence",
    "phase",
    "created_at_utc",
    "payload",
    "previous_sha256",
    "event_sha256",
}
_PAYLOAD_FIELDS: dict[RotationPhase, set[str]] = {
    "prepared": {
        "evidence_database",
        "trace_database",
        "archive_directory",
        "evidence_checkpoint_sequence",
        "evidence_checkpoint_sha256",
        "evidence_checkpoint_manifest_sha256",
        "evidence_journal_mode",
        "trace_checkpoint_sequence",
        "trace_checkpoint_sha256",
        "trace_checkpoint_manifest_sha256",
        "trace_journal_mode",
        "evidence_source_database_sha256",
        "trace_source_database_sha256",
    },
    "segments_published": {
        "published_directory",
        "evidence_manifest_sha256",
        "trace_manifest_sha256",
        "evidence_next_checkpoint_sequence",
        "evidence_next_checkpoint_sha256",
        "trace_next_checkpoint_sequence",
        "trace_next_checkpoint_sha256",
        "evidence_replacement_path",
        "trace_replacement_path",
        "evidence_replacement_sha256",
        "trace_replacement_sha256",
    },
    "evidence_replaced": {"evidence_active_sha256"},
    "trace_replaced": {"trace_active_sha256"},
    "completed": {"evidence_active_sha256", "trace_active_sha256"},
}


@dataclass(frozen=True, slots=True)
class RotationIntentReport:
    """Verified current state of one append-only rotation intent ledger."""

    path: str
    rotation_id: str
    created_at_utc: str
    phase: RotationPhase
    sequence: int
    event_sha256: str
    payload: dict[str, Any]
    prepared_payload: dict[str, Any]
    published_payload: dict[str, Any] | None
    next_action: str


def _canonical(value: Any) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def _digest(value: object, field: str) -> str:
    if not isinstance(value, str) or not _SHA256.fullmatch(value):
        raise ValueError(f"rotation intent {field} must be a lowercase SHA-256 digest")
    return value


def _timestamp(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError("rotation intent timestamp is missing")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("rotation intent timestamp is invalid") from exc
    if parsed.tzinfo is None or parsed.utcoffset() != timedelta(0):
        raise ValueError("rotation intent timestamp must use UTC")
    return parsed.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _created_at(now: datetime | None) -> str:
    current = now or datetime.now(UTC)
    if current.tzinfo is None or current.utcoffset() != timedelta(0):
        raise ValueError("rotation intent clock must be timezone-aware UTC")
    return _timestamp(current.astimezone(UTC).isoformat().replace("+00:00", "Z"))


def _absolute_path(value: object, field: str) -> Path:
    if not isinstance(value, str) or not value:
        raise ValueError(f"rotation intent {field} must be an absolute path")
    path = Path(value)
    if not path.is_absolute():
        raise ValueError(f"rotation intent {field} must be an absolute path")
    return path.resolve(strict=False)


def _nonnegative_integer(value: object, field: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError(f"rotation intent {field} must be a non-negative integer")
    return value


def _validate_payload(phase: RotationPhase, payload: dict[str, Any]) -> None:
    if set(payload) != _PAYLOAD_FIELDS[phase]:
        raise ValueError(f"rotation intent {phase} payload fields are incomplete or unexpected")

    if phase == "prepared":
        raw_evidence = Path(str(payload["evidence_database"]))
        raw_traces = Path(str(payload["trace_database"]))
        raw_archive = Path(str(payload["archive_directory"]))
        if raw_evidence.is_symlink() or raw_traces.is_symlink():
            raise ValueError("rotation intent journal paths must not be symlinks")
        if raw_archive.is_symlink() or not raw_archive.is_dir():
            raise ValueError("rotation intent archive directory must be a real directory")
        evidence = _absolute_path(payload["evidence_database"], "evidence_database")
        traces = _absolute_path(payload["trace_database"], "trace_database")
        archive = _absolute_path(payload["archive_directory"], "archive_directory")
        if not evidence.is_file() or not traces.is_file():
            raise ValueError("rotation intent journal paths must be existing regular files")
        if evidence == traces or evidence.samefile(traces):
            raise ValueError("rotation intent Evidence and DecisionTrace paths must be distinct")
        if evidence == archive or traces == archive:
            raise ValueError("rotation intent archive directory must differ from journal paths")
        evidence_sequence = _nonnegative_integer(
            payload["evidence_checkpoint_sequence"], "evidence_checkpoint_sequence"
        )
        trace_sequence = _nonnegative_integer(
            payload["trace_checkpoint_sequence"], "trace_checkpoint_sequence"
        )
        evidence_hash = _digest(payload["evidence_checkpoint_sha256"], "evidence checkpoint")
        _digest(
            payload["evidence_checkpoint_manifest_sha256"],
            "Evidence checkpoint manifest",
        )
        trace_hash = _digest(payload["trace_checkpoint_sha256"], "trace checkpoint")
        _digest(
            payload["trace_checkpoint_manifest_sha256"],
            "DecisionTrace checkpoint manifest",
        )
        if payload["evidence_journal_mode"] not in {"delete", "wal"}:
            raise ValueError("Evidence journal mode must be DELETE or WAL")
        if payload["trace_journal_mode"] not in {"delete", "wal"}:
            raise ValueError("DecisionTrace journal mode must be DELETE or WAL")
        if evidence_sequence == 0 and evidence_hash != GENESIS:
            raise ValueError("genesis Evidence checkpoint must use the genesis hash")
        if trace_sequence == 0 and trace_hash != GENESIS:
            raise ValueError("genesis DecisionTrace checkpoint must use the genesis hash")
        _digest(payload["evidence_source_database_sha256"], "source Evidence database")
        _digest(payload["trace_source_database_sha256"], "source DecisionTrace database")
    elif phase == "segments_published":
        raw_published = Path(str(payload["published_directory"]))
        if raw_published.is_symlink():
            raise ValueError("published rotation segment directory must not be a symlink")
        published = _absolute_path(payload["published_directory"], "published_directory")
        _digest(payload["evidence_manifest_sha256"], "Evidence manifest")
        _digest(payload["trace_manifest_sha256"], "DecisionTrace manifest")
        evidence_sequence = _nonnegative_integer(
            payload["evidence_next_checkpoint_sequence"],
            "evidence_next_checkpoint_sequence",
        )
        trace_sequence = _nonnegative_integer(
            payload["trace_next_checkpoint_sequence"],
            "trace_next_checkpoint_sequence",
        )
        _digest(payload["evidence_next_checkpoint_sha256"], "Evidence next checkpoint")
        _digest(payload["trace_next_checkpoint_sha256"], "DecisionTrace next checkpoint")
        if evidence_sequence < 0 or trace_sequence < 0:
            raise ValueError("published rotation checkpoint sequences cannot be negative")
        if not published.exists() or not published.is_dir():
            raise ValueError("published rotation segment directory must exist")
        evidence_replacement = Path(str(payload["evidence_replacement_path"]))
        trace_replacement = Path(str(payload["trace_replacement_path"]))
        if (
            evidence_replacement.is_symlink()
            or trace_replacement.is_symlink()
            or not evidence_replacement.is_file()
            or not trace_replacement.is_file()
        ):
            raise ValueError("published active database replacements must be regular files")
        if (
            evidence_replacement.resolve(strict=True).parent != published
            or trace_replacement.resolve(strict=True).parent != published
            or evidence_replacement.samefile(trace_replacement)
        ):
            raise ValueError(
                "published active database replacements must be distinct files inside the segment directory"
            )
        _digest(payload["evidence_replacement_sha256"], "replacement Evidence database")
        _digest(payload["trace_replacement_sha256"], "replacement DecisionTrace database")
    elif phase == "evidence_replaced":
        _digest(payload["evidence_active_sha256"], "replacement Evidence database")
    elif phase == "trace_replaced":
        _digest(payload["trace_active_sha256"], "replacement DecisionTrace database")
    elif phase == "completed":
        _digest(payload["evidence_active_sha256"], "completed Evidence database")
        _digest(payload["trace_active_sha256"], "completed DecisionTrace database")


def _next_action(phase: RotationPhase) -> str:
    return {
        "prepared": "publish_segments",
        "segments_published": "replace_evidence",
        "evidence_replaced": "replace_trace",
        "trace_replaced": "complete",
        "completed": "done",
    }[phase]


def _event(
    *,
    rotation_id: str,
    sequence: int,
    phase: RotationPhase,
    payload: dict[str, Any],
    previous_sha256: str,
    created_at_utc: str,
) -> dict[str, Any]:
    document: dict[str, Any] = {
        "format_version": 1,
        "rotation_id": rotation_id,
        "sequence": sequence,
        "phase": phase,
        "created_at_utc": created_at_utc,
        "payload": payload,
        "previous_sha256": previous_sha256,
    }
    document["event_sha256"] = hashlib.sha256(_canonical(document)).hexdigest()
    return document


def _write_all(descriptor: int, data: bytes) -> None:
    remaining = memoryview(data)
    while remaining:
        written = os.write(descriptor, remaining)
        if written <= 0:
            raise OSError("short write while persisting rotation intent")
        remaining = remaining[written:]


def _sync_parent(path: Path) -> None:
    if os.name == "nt":
        return
    descriptor = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _read_bytes(path: Path) -> bytes:
    if path.is_symlink():
        raise ValueError("rotation intent ledger must not be a symlink")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    descriptor = os.open(path, flags)
    try:
        metadata = os.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
            raise ValueError("rotation intent ledger must be a single-link regular file")
        if os.name != "nt" and (
            metadata.st_uid != os.geteuid() or stat.S_IMODE(metadata.st_mode) & 0o077
        ):
            raise PermissionError("rotation intent ledger must be user-owned and mode 0600 or stricter")
        if metadata.st_size > _MAX_LEDGER_BYTES:
            raise ValueError("rotation intent ledger exceeds the size limit")
        chunks: list[bytes] = []
        total = 0
        while chunk := os.read(descriptor, min(8192, _MAX_LEDGER_BYTES + 1 - total)):
            chunks.append(chunk)
            total += len(chunk)
            if total > _MAX_LEDGER_BYTES:
                raise ValueError("rotation intent ledger exceeds the size limit")
        return b"".join(chunks)
    finally:
        os.close(descriptor)


def _parse_events(path: Path) -> list[dict[str, Any]]:
    raw = _read_bytes(path)
    if not raw or not raw.endswith(b"\n"):
        raise ValueError("rotation intent ledger has an incomplete final event")
    lines = raw[:-1].split(b"\n")
    events: list[dict[str, Any]] = []
    previous = GENESIS
    rotation_id: str | None = None

    for expected_sequence, line in enumerate(lines, start=1):
        try:
            parsed = json.loads(line)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("rotation intent ledger contains invalid JSON") from exc
        if not isinstance(parsed, dict):
            raise ValueError("rotation intent event must be a JSON object")
        document = cast(dict[str, Any], parsed)
        if set(document) != _EVENT_FIELDS:
            raise ValueError("rotation intent event fields do not match format version 1")
        if line != _canonical(document):
            raise ValueError("rotation intent event is not canonical JSON")
        if (
            not isinstance(document["format_version"], int)
            or isinstance(document["format_version"], bool)
            or document["format_version"] != 1
        ):
            raise ValueError("unsupported rotation intent format version")
        event_id = document["rotation_id"]
        if not isinstance(event_id, str) or not _ROTATION_ID.fullmatch(event_id):
            raise ValueError("rotation intent ID is invalid")
        if rotation_id is None:
            rotation_id = event_id
        elif event_id != rotation_id:
            raise ValueError("rotation intent ID changed within the ledger")
        sequence = document["sequence"]
        if (
            not isinstance(sequence, int)
            or isinstance(sequence, bool)
            or sequence != expected_sequence
        ):
            raise ValueError("rotation intent event sequence is not contiguous")
        phase = document["phase"]
        if not isinstance(phase, str) or phase not in _PHASES:
            raise ValueError("rotation intent phase is unsupported")
        _timestamp(document["created_at_utc"])
        payload = document["payload"]
        if not isinstance(payload, dict):
            raise ValueError("rotation intent payload must be an object")
        payload_data = cast(dict[str, Any], payload)
        _validate_payload(phase, payload_data)
        if _digest(document["previous_sha256"], "previous event hash") != previous:
            raise ValueError("rotation intent event chain is broken")
        claimed = _digest(document["event_sha256"], "event hash")
        unsigned = {key: value for key, value in document.items() if key != "event_sha256"}
        actual = hashlib.sha256(_canonical(unsigned)).hexdigest()
        if claimed != actual:
            raise ValueError("rotation intent event digest mismatch")
        if events:
            if len(events) >= len(_PHASES):
                raise ValueError("rotation intent ledger contains too many transitions")
            expected_phase = _PHASES[len(events)]
            if phase != expected_phase:
                raise ValueError("rotation intent phase transition is invalid")
            prepared_payload = cast(dict[str, Any], events[0]["payload"])
            published_payload = (
                cast(dict[str, Any], events[1]["payload"]) if len(events) > 1 else None
            )
            _validate_transition_payload(
                prepared_payload, phase, payload_data, published_payload
            )
        elif phase != "prepared":
            raise ValueError("rotation intent ledger must start with prepared")
        previous = claimed
        events.append(document)

    if len(events) > len(_PHASES):
        raise ValueError("rotation intent ledger contains too many transitions")
    if rotation_id is None:
        raise ValueError("rotation intent ledger is empty")
    prepared = events[0]["payload"]
    archive = _absolute_path(prepared["archive_directory"], "archive_directory")
    if path.resolve(strict=False).parent != archive:
        raise ValueError("rotation intent ledger must live in its archive directory")
    evidence_path = _absolute_path(prepared["evidence_database"], "evidence_database")
    trace_path = _absolute_path(prepared["trace_database"], "trace_database")
    if events[-1]["phase"] != "completed":
        _ensure_no_sqlite_sidecars(evidence_path)
        _ensure_no_sqlite_sidecars(trace_path)
        evidence_active_digest = _file_sha256(evidence_path)
        trace_active_digest = _file_sha256(trace_path)
        if len(events) == 1:
            if evidence_active_digest != prepared["evidence_source_database_sha256"]:
                raise ValueError("prepared Evidence database no longer matches its source digest")
            if trace_active_digest != prepared["trace_source_database_sha256"]:
                raise ValueError("prepared DecisionTrace database no longer matches its source digest")
        else:
            published = events[1]["payload"]
            evidence_replacement = published["evidence_replacement_sha256"]
            trace_replacement = published["trace_replacement_sha256"]
            if evidence_active_digest not in {
                prepared["evidence_source_database_sha256"],
                evidence_replacement,
            }:
                raise ValueError(
                    "active Evidence database matches neither source nor published replacement"
                )
            if trace_active_digest not in {
                prepared["trace_source_database_sha256"],
                trace_replacement,
            }:
                raise ValueError(
                    "active DecisionTrace database matches neither source nor published replacement"
                )
            if len(events) >= 3 and evidence_active_digest != evidence_replacement:
                raise ValueError("Evidence replacement event has no matching active database")
            if len(events) >= 4 and trace_active_digest != trace_replacement:
                raise ValueError("DecisionTrace replacement event has no matching active database")
    return events


def _file_sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _ensure_no_sqlite_sidecars(path: Path) -> None:
    for suffix in ("-wal", "-shm"):
        if Path(f"{path}{suffix}").exists():
            raise ValueError(
                "rotation requires closed journals with no SQLite WAL/SHM sidecars"
            )


def _validate_transition_payload(
    prepared: dict[str, Any],
    phase: RotationPhase,
    payload: dict[str, Any],
    published_payload: dict[str, Any] | None = None,
) -> None:
    if phase == "segments_published":
        for kind, journal_kind in (
            ("evidence", "evidence"),
            ("trace", "decision_trace"),
        ):
            next_sequence = payload[f"{kind}_next_checkpoint_sequence"]
            prior_sequence = prepared[f"{kind}_checkpoint_sequence"]
            next_hash = payload[f"{kind}_next_checkpoint_sha256"]
            prior_hash = prepared[f"{kind}_checkpoint_sha256"]
            next_manifest = payload[f"{kind}_manifest_sha256"]
            prior_manifest = prepared[f"{kind}_checkpoint_manifest_sha256"]
            if next_sequence < prior_sequence:
                raise ValueError(f"{kind} rotation checkpoint cannot move backwards")

            published = _absolute_path(payload["published_directory"], "published_directory")
            manifests: list[dict[str, Any]] = []
            for manifest_path in published.glob("*.manifest.json"):
                if manifest_path.is_symlink() or not manifest_path.is_file():
                    raise ValueError("published rotation manifest must be a regular file")
                try:
                    document = json.loads(manifest_path.read_bytes())
                except (OSError, json.JSONDecodeError) as exc:
                    raise ValueError("published rotation manifest is malformed") from exc
                if not isinstance(document, dict):
                    raise ValueError("published rotation manifest must be a JSON object")
                manifest_document = cast(dict[str, Any], document)
                if manifest_document.get("journal_kind") == journal_kind:
                    manifests.append(manifest_document)

            if next_sequence > prior_sequence:
                if len(manifests) != 1:
                    raise ValueError(f"{kind} checkpoint advance requires exactly one new segment manifest")
                manifest = manifests[0]
                if (
                    manifest.get("manifest_sha256") != next_manifest
                    or manifest.get("previous_manifest_sha256") != prior_manifest
                    or manifest.get("first_sequence") != prior_sequence + 1
                    or manifest.get("last_sequence") != next_sequence
                    or manifest.get("first_previous_sha256") != prior_hash
                    or manifest.get("last_entry_sha256") != next_hash
                    or manifest.get("records") != next_sequence - prior_sequence
                ):
                    raise ValueError(f"{kind} published segment does not match its rotation checkpoints")
            elif next_hash != prior_hash:
                raise ValueError(f"{kind} unchanged checkpoint must preserve its entry hash")
            elif next_manifest == prior_manifest:
                if manifests:
                    raise ValueError(f"{kind} unchanged checkpoint must not publish a new segment")
            else:
                if not (
                    prior_sequence == 0
                    and prior_hash == GENESIS
                    and prior_manifest == GENESIS
                    and next_hash == GENESIS
                    and len(manifests) == 1
                ):
                    raise ValueError(f"{kind} unchanged checkpoint has an unexpected manifest advance")
                manifest = manifests[0]
                if (
                    manifest.get("manifest_sha256") != next_manifest
                    or manifest.get("previous_manifest_sha256") != GENESIS
                    or manifest.get("first_sequence") != 1
                    or manifest.get("last_sequence") != 0
                    or manifest.get("records") != 0
                    or manifest.get("first_previous_sha256") != GENESIS
                    or manifest.get("last_entry_sha256") != GENESIS
                ):
                    raise ValueError(f"{kind} empty genesis manifest is malformed")
        archive = _absolute_path(prepared["archive_directory"], "archive_directory")
        if published.parent != archive:
            raise ValueError(
                "published rotation segments must be inside the archive directory as a direct child"
            )
        evidence_path = Path(str(payload["evidence_replacement_path"]))
        trace_path = Path(str(payload["trace_replacement_path"]))
        evidence_active_path = Path(str(prepared["evidence_database"]))
        trace_active_path = Path(str(prepared["trace_database"]))
        if (
            evidence_path.samefile(evidence_active_path)
            or evidence_path.samefile(trace_active_path)
            or trace_path.samefile(evidence_active_path)
            or trace_path.samefile(trace_active_path)
        ):
            raise ValueError("published replacements must not alias active journal databases")
        if _file_sha256(evidence_path) != payload["evidence_replacement_sha256"]:
            raise ValueError("published Evidence replacement database digest mismatch")
        if _file_sha256(trace_path) != payload["trace_replacement_sha256"]:
            raise ValueError("published DecisionTrace replacement database digest mismatch")
    elif phase == "evidence_replaced":
        if published_payload is None:
            raise ValueError("Evidence replacement phase requires published segments")
        expected = published_payload["evidence_replacement_sha256"]
        if payload["evidence_active_sha256"] != expected:
            raise ValueError("active Evidence digest does not match the published replacement")
    elif phase == "trace_replaced":
        if published_payload is None:
            raise ValueError("DecisionTrace replacement phase requires published segments")
        expected = published_payload["trace_replacement_sha256"]
        if payload["trace_active_sha256"] != expected:
            raise ValueError("active DecisionTrace digest does not match the published replacement")
    elif phase == "completed":
        if published_payload is None:
            raise ValueError("completed rotation requires published segments")
        if payload["evidence_active_sha256"] != published_payload["evidence_replacement_sha256"]:
            raise ValueError("completed Evidence digest does not match the published replacement")
        if payload["trace_active_sha256"] != published_payload["trace_replacement_sha256"]:
            raise ValueError("completed DecisionTrace digest does not match the published replacement")


class RotationIntentLog:
    """Append-only, hash-chained state record for one paired journal rotation."""

    @staticmethod
    def create(
        path: str | Path,
        *,
        prepared: dict[str, Any],
        rotation_id: str | None = None,
        now: datetime | None = None,
    ) -> RotationIntentReport:
        target = Path(path)
        if target.exists() or target.is_symlink():
            raise FileExistsError("rotation intent ledger already exists")
        if not target.parent.is_dir():
            raise ValueError("rotation intent archive directory must already exist")
        if rotation_id is None:
            rotation_id = uuid4().hex
        if not _ROTATION_ID.fullmatch(rotation_id):
            raise ValueError("rotation intent ID must be 32 lowercase hexadecimal characters")
        _validate_payload("prepared", prepared)
        evidence_path = _absolute_path(prepared["evidence_database"], "evidence_database")
        trace_path = _absolute_path(prepared["trace_database"], "trace_database")
        _ensure_no_sqlite_sidecars(evidence_path)
        _ensure_no_sqlite_sidecars(trace_path)
        if _file_sha256(evidence_path) != prepared["evidence_source_database_sha256"]:
            raise ValueError("prepared Evidence database digest does not match the active file")
        if _file_sha256(trace_path) != prepared["trace_source_database_sha256"]:
            raise ValueError("prepared DecisionTrace database digest does not match the active file")
        archive = _absolute_path(prepared["archive_directory"], "archive_directory")
        if target.resolve(strict=False).parent != archive:
            raise ValueError("rotation intent ledger must live in its archive directory")
        timestamp = _created_at(now)
        event = _event(
            rotation_id=rotation_id,
            sequence=1,
            phase="prepared",
            payload=prepared,
            previous_sha256=GENESIS,
            created_at_utc=timestamp,
        )
        event_bytes = _canonical(event) + b"\n"
        if len(event_bytes) > _MAX_LEDGER_BYTES:
            raise ValueError("rotation intent event exceeds the size limit")
        if os.name == "nt":
            temporary = target.with_name(f".{target.name}.{uuid4().hex}.tmp")
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
            descriptor = os.open(temporary, flags, 0o600)
            try:
                _write_all(descriptor, event_bytes)
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
            try:
                import ctypes

                win_dll = ctypes.WinDLL
                kernel32 = win_dll("kernel32", use_last_error=True)
                move_file = kernel32.MoveFileExW
                move_file.argtypes = [
                    ctypes.c_wchar_p,
                    ctypes.c_wchar_p,
                    ctypes.c_uint32,
                ]
                move_file.restype = ctypes.c_int
                if not move_file(str(temporary), str(target), 0x00000008):
                    error = ctypes.get_last_error()
                    if error in {80, 183}:
                        raise FileExistsError(error, os.strerror(error), str(target))
                    raise OSError(error, os.strerror(error), str(target))
            finally:
                if temporary.exists():
                    temporary.unlink()
        else:
            flags = (
                os.O_WRONLY
                | os.O_CREAT
                | os.O_EXCL
                | getattr(os, "O_NOFOLLOW", 0)
            )
            descriptor = os.open(target, flags, 0o600)
            try:
                _write_all(descriptor, event_bytes)
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
            _sync_parent(target)
        return RotationIntentLog.read(target)

    @staticmethod
    def append(
        path: str | Path,
        phase: RotationPhase,
        payload: dict[str, Any],
        *,
        now: datetime | None = None,
    ) -> RotationIntentReport:
        target = Path(path)
        events = _parse_events(target)
        current = events[-1]
        if phase == current["phase"]:
            if payload == current["payload"]:
                return RotationIntentLog.read(target)
            raise ValueError("rotation intent phase was already recorded with different data")
        expected_index = len(events)
        if expected_index >= len(_PHASES) or phase != _PHASES[expected_index]:
            raise ValueError("rotation intent phase transition is invalid")
        _validate_payload(phase, payload)
        published_payload = events[1]["payload"] if len(events) > 1 else None
        prepared_payload = events[0]["payload"]
        if phase == "evidence_replaced":
            if published_payload is None:
                raise ValueError("Evidence replacement phase requires published segments")
            active_path = Path(str(prepared_payload["evidence_database"]))
            if _file_sha256(active_path) != published_payload["evidence_replacement_sha256"]:
                raise ValueError("Evidence active database is not yet the published replacement")
        elif phase == "trace_replaced":
            if published_payload is None:
                raise ValueError("DecisionTrace replacement phase requires published segments")
            active_path = Path(str(prepared_payload["trace_database"]))
            if _file_sha256(active_path) != published_payload["trace_replacement_sha256"]:
                raise ValueError("DecisionTrace active database is not yet the published replacement")
        elif phase == "completed":
            if published_payload is None:
                raise ValueError("completed rotation requires published segments")
            evidence_path = Path(str(prepared_payload["evidence_database"]))
            trace_path = Path(str(prepared_payload["trace_database"]))
            if _file_sha256(evidence_path) != published_payload["evidence_replacement_sha256"]:
                raise ValueError("Evidence active database is not yet replaced")
            if _file_sha256(trace_path) != published_payload["trace_replacement_sha256"]:
                raise ValueError("DecisionTrace active database is not yet replaced")
        _validate_transition_payload(
            prepared_payload, phase, payload, published_payload
        )
        event = _event(
            rotation_id=current["rotation_id"],
            sequence=len(events) + 1,
            phase=phase,
            payload=payload,
            previous_sha256=current["event_sha256"],
            created_at_utc=_created_at(now),
        )
        flags = (
            os.O_WRONLY
            | os.O_APPEND
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_BINARY", 0)
        )
        descriptor = os.open(target, flags)
        try:
            metadata = os.fstat(descriptor)
            if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
                raise ValueError("rotation intent ledger must be a single-link regular file")
            if metadata.st_size + len(_canonical(event)) + 1 > _MAX_LEDGER_BYTES:
                raise ValueError("rotation intent ledger exceeds the size limit")
            _write_all(descriptor, _canonical(event) + b"\n")
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        return RotationIntentLog.read(target)

    @staticmethod
    def read(path: str | Path) -> RotationIntentReport:
        target = Path(path)
        events = _parse_events(target)
        current = events[-1]
        phase = cast(RotationPhase, current["phase"])
        prepared_payload = dict(events[0]["payload"])
        published_payload = dict(events[1]["payload"]) if len(events) > 1 else None
        next_action = _next_action(phase)
        if phase == "segments_published" and published_payload is not None:
            evidence_active = Path(str(prepared_payload["evidence_database"]))
            if (
                _file_sha256(evidence_active)
                == published_payload["evidence_replacement_sha256"]
            ):
                next_action = "record_evidence_replaced"
        elif phase == "evidence_replaced" and published_payload is not None:
            trace_active = Path(str(prepared_payload["trace_database"]))
            if _file_sha256(trace_active) == published_payload["trace_replacement_sha256"]:
                next_action = "record_trace_replaced"
        return RotationIntentReport(
            path=str(target.resolve()),
            rotation_id=current["rotation_id"],
            created_at_utc=str(events[0]["created_at_utc"]),
            phase=phase,
            sequence=current["sequence"],
            event_sha256=current["event_sha256"],
            payload=dict(current["payload"]),
            prepared_payload=prepared_payload,
            published_payload=published_payload,
            next_action=next_action,
        )

"""Fail-closed operator acknowledgement and process preflight for journal rotation."""
from __future__ import annotations

import json
import os
import shlex
import socket
import stat
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

_ACK_FIELDS = {
    "format_version",
    "host_id",
    "operator",
    "maintenance_ticket",
    "issued_at_utc",
    "expires_at_utc",
    "evidence_database",
    "trace_database",
    "known_d2d_writers_stopped",
    "external_sqlite_writers_stopped",
    "automatic_restart_disabled",
}
_MAX_ACK_BYTES = 16 * 1024
_MAX_ACK_LIFETIME = timedelta(hours=8)


@dataclass(frozen=True, slots=True)
class JournalQuiescenceReport:
    """Validated operator attestation and host process scan result."""

    host_id: str
    operator: str
    maintenance_ticket: str
    expires_at_utc: str
    evidence_database: str
    trace_database: str
    active_writer_pids: tuple[int, ...]


def canonical_json(value: Any) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def _parse_utc(value: object, field: str) -> datetime:
    if not isinstance(value, str) or not value:
        raise ValueError(f"quiescence acknowledgement {field} must be an ISO-8601 UTC timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"quiescence acknowledgement {field} is invalid") from exc
    if parsed.tzinfo is None or parsed.utcoffset() != timedelta(0):
        raise ValueError(f"quiescence acknowledgement {field} must use UTC")
    return parsed.astimezone(UTC)


def _host_processes() -> list[tuple[int, str]]:
    """Return PID/command pairs without logging or exposing command-line contents."""
    if os.name == "nt":
        command = [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            "Get-CimInstance Win32_Process | Select-Object ProcessId,CommandLine | ConvertTo-Json -Compress",
        ]
        result = subprocess.run(
            command, capture_output=True, text=True, timeout=5, check=True
        )
        parsed = json.loads(result.stdout or "[]")
        rows = parsed if isinstance(parsed, list) else [parsed]
        return [
            (int(row["ProcessId"]), str(row.get("CommandLine") or ""))
            for row in rows
            if isinstance(row, dict) and row.get("ProcessId") is not None
        ]

    result = subprocess.run(
        ["ps", "-axo", "pid=,command="],
        capture_output=True,
        text=True,
        timeout=5,
        check=True,
    )
    processes: list[tuple[int, str]] = []
    for line in result.stdout.splitlines():
        fields = line.strip().split(maxsplit=1)
        if len(fields) == 2:
            try:
                processes.append((int(fields[0]), fields[1]))
            except ValueError:
                continue
    return processes


def is_d2d_writer_command(command_line: str) -> bool:
    try:
        tokens = shlex.split(command_line, posix=os.name != "nt")
    except ValueError:
        # A malformed command line containing the product executable is
        # conservatively treated as a possible writer.
        return "d2d" in command_line.lower()
    normalized = [
        token.strip('"').strip("'").replace("\\", "/").rsplit("/", maxsplit=1)[-1].lower()
        for token in tokens
    ]
    for index, token in enumerate(normalized):
        if token in {"d2d", "d2d.exe"} and any(
            value in {"serve", "query", "mcp"} for value in normalized[index + 1 :]
        ):
            return True
        if (
            token == "d2d.cli"
            and index + 1 < len(normalized)
            and normalized[index + 1] in {"serve", "query", "mcp"}
        ):
            return True
    return False


def validate_journal_quiescence(
    acknowledgement_path: str | Path,
    evidence_database: str | Path,
    trace_database: str | Path,
    *,
    now: datetime | None = None,
    process_provider: Callable[[], list[tuple[int, str]]] = _host_processes,
) -> JournalQuiescenceReport:
    """Validate a host-bound maintenance attestation and reject active D2D writers.

    This is a preflight, not a lock. A rotation coordinator must still hold both
    journal advisory locks throughout snapshot, publication, checkpoint transition,
    and recovery. The operator must prevent service restart for the full window.
    """
    supplied_ack = Path(acknowledgement_path)
    if supplied_ack.is_symlink() or not supplied_ack.is_file():
        raise ValueError("quiescence acknowledgement must be a regular, non-symlink file")
    metadata = supplied_ack.stat()
    if metadata.st_size > _MAX_ACK_BYTES:
        raise ValueError("quiescence acknowledgement exceeds the size limit")
    if os.name != "nt":
        if metadata.st_uid != os.geteuid():
            raise PermissionError("quiescence acknowledgement must be owned by the invoking user")
        if stat.S_IMODE(metadata.st_mode) & 0o077:
            raise PermissionError("quiescence acknowledgement must not be accessible by group or others")

    raw = supplied_ack.read_bytes()
    try:
        document: Any = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("quiescence acknowledgement must be valid UTF-8 JSON") from exc
    if not isinstance(document, dict) or not all(isinstance(key, str) for key in document):
        raise ValueError("quiescence acknowledgement must be a JSON object with string keys")
    document = cast(dict[str, object], document)
    if set(document) != _ACK_FIELDS:
        raise ValueError("quiescence acknowledgement fields do not match format version 1")
    if raw != canonical_json(document) + b"\n":
        raise ValueError("quiescence acknowledgement must use canonical JSON")
    format_version = document.get("format_version")
    if not isinstance(format_version, int) or isinstance(format_version, bool) or format_version != 1:
        raise ValueError("unsupported quiescence acknowledgement format version")

    host_id = document.get("host_id")
    operator = document.get("operator")
    ticket = document.get("maintenance_ticket")
    if not isinstance(host_id, str) or not host_id.strip():
        raise ValueError("quiescence acknowledgement requires a host identity")
    if not isinstance(operator, str) or not operator.strip():
        raise ValueError("quiescence acknowledgement requires an operator identity")
    if not isinstance(ticket, str) or not ticket.strip():
        raise ValueError("quiescence acknowledgement requires a maintenance ticket")
    if host_id != socket.gethostname():
        raise ValueError("quiescence acknowledgement belongs to a different host")
    for field in (
        "known_d2d_writers_stopped",
        "external_sqlite_writers_stopped",
        "automatic_restart_disabled",
    ):
        if document.get(field) is not True:
            raise ValueError(f"quiescence acknowledgement must confirm {field}")

    issued = _parse_utc(document.get("issued_at_utc"), "issued_at_utc")
    expires = _parse_utc(document.get("expires_at_utc"), "expires_at_utc")
    current = now or datetime.now(UTC)
    if current.tzinfo is None or current.utcoffset() != timedelta(0):
        raise ValueError("preflight clock must be timezone-aware UTC")
    current = current.astimezone(UTC)
    if issued > current + timedelta(seconds=30):
        raise ValueError("quiescence acknowledgement issue time is in the future")
    if expires <= current:
        raise ValueError("quiescence acknowledgement has expired")
    if expires <= issued or expires - issued > _MAX_ACK_LIFETIME:
        raise ValueError("quiescence acknowledgement validity must be positive and at most eight hours")

    database_paths: list[str] = []
    for supplied, field in (
        (evidence_database, "evidence_database"),
        (trace_database, "trace_database"),
    ):
        path = Path(supplied)
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"{field} must be an existing regular, non-symlink file")
        database_paths.append(str(path.resolve(strict=True)))
        if document.get(field) != database_paths[-1]:
            raise ValueError(f"quiescence acknowledgement {field} does not match the requested database")

    try:
        processes = process_provider()
    except (OSError, subprocess.SubprocessError, ValueError, json.JSONDecodeError) as exc:
        raise RuntimeError("cannot enumerate host processes; refusing journal quiescence preflight") from exc
    active = tuple(
        sorted(
            pid for pid, command in processes
            if pid != os.getpid() and is_d2d_writer_command(command)
        )
    )
    if active:
        raise RuntimeError(
            "active Data-to-Decision writer processes detected; stop them before rotation "
            f"(PIDs: {', '.join(str(pid) for pid in active)})"
        )

    return JournalQuiescenceReport(
        host_id=host_id,
        operator=operator,
        maintenance_ticket=ticket,
        expires_at_utc=expires.isoformat().replace("+00:00", "Z"),
        evidence_database=database_paths[0],
        trace_database=database_paths[1],
        active_writer_pids=active,
    )

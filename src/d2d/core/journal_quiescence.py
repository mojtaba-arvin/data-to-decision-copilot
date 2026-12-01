"""Fail-closed operator acknowledgement and process preflight for journal rotation."""
from __future__ import annotations

import json
import os
import re
import shlex
import socket
import stat
import subprocess
from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

from d2d.core.journal_lock import paired_journal_write_lock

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


@dataclass(frozen=True, slots=True)
class WindowsAclEntry:
    """One explicit Windows file-system access rule, identified by SID."""

    sid: str
    rights: int
    access_type: str
    inherited: bool


@dataclass(frozen=True, slots=True)
class WindowsAclSnapshot:
    """DACL facts needed to validate a maintenance acknowledgement."""

    owner_sid: str
    current_user_sid: str
    protected: bool
    regular_file: bool
    entries: tuple[WindowsAclEntry, ...]


_WINDOWS_ADMINISTRATORS_SID = "S-1-5-32-544"
# Only the minimum file read rights are allowed for a designated service reader.
_WINDOWS_READ_ONLY_RIGHTS = 1 | 8 | 128 | 131072 | 1048576
_WINDOWS_SID_PATTERN = re.compile(r"S-1-(?:[0-9]+-)*[0-9]+\Z")
_WINDOWS_ACL_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$currentPath = [IO.Path]::GetFullPath($env:D2D_ACK_PATH)
while ($currentPath) {
    $item = Get-Item -LiteralPath $currentPath -Force
    if ($item.PSIsContainer -and $currentPath -eq [IO.Path]::GetFullPath($env:D2D_ACK_PATH)) {
        throw 'Acknowledgement must be a regular non-reparse-point file.'
    }
    if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
        throw 'Acknowledgement path must not contain a reparse point.'
    }
    $parentPath = Split-Path -Parent $currentPath
    if (-not $parentPath -or $parentPath -eq $currentPath) { break }
    $currentPath = $parentPath
}
$acl = [System.IO.File]::GetAccessControl($env:D2D_ACK_PATH)
$ownerSid = $acl.GetOwner([System.Security.Principal.SecurityIdentifier]).Value
$identity = [System.Security.Principal.WindowsIdentity]::GetCurrent()
$currentSid = $identity.User.Value
$entries = @($acl.GetAccessRules($true, $true, [System.Security.Principal.SecurityIdentifier]) | ForEach-Object {
    [pscustomobject]@{
        Sid = $_.IdentityReference.Value
        Rights = [int]$_.FileSystemRights
        AccessType = $_.AccessControlType.ToString()
        Inherited = [bool]$_.IsInherited
    }
})
[pscustomobject]@{
    OwnerSid = $ownerSid
    CurrentUserSid = $currentSid
    Protected = [bool]$acl.AreAccessRulesProtected
    RegularFile = $true
    Entries = $entries
} | ConvertTo-Json -Compress -Depth 5
"""


def validate_windows_acl_snapshot(
    snapshot: WindowsAclSnapshot, reader_sids: Sequence[str]
) -> None:
    """Reject acknowledgement DACLs broader than the operator/admin/reader set."""
    if not snapshot.regular_file:
        raise PermissionError("Windows acknowledgement must be a regular non-reparse-point file")
    if not _WINDOWS_SID_PATTERN.fullmatch(snapshot.owner_sid):
        raise PermissionError("Windows acknowledgement owner SID is invalid")
    if not _WINDOWS_SID_PATTERN.fullmatch(snapshot.current_user_sid):
        raise PermissionError("Windows acknowledgement invoking-user SID is invalid")
    if snapshot.owner_sid not in {snapshot.current_user_sid, _WINDOWS_ADMINISTRATORS_SID}:
        raise PermissionError("Windows acknowledgement owner does not match the invoking operator")
    if not snapshot.protected:
        raise PermissionError("Windows acknowledgement DACL must be protected from inheritance")
    if not reader_sids:
        raise PermissionError("Windows preflight requires at least one explicit acknowledgement reader SID")

    readers = set(reader_sids)
    if any(not _WINDOWS_SID_PATTERN.fullmatch(sid) for sid in readers):
        raise ValueError("acknowledgement reader identities must be Windows SIDs")
    if not any(
        entry.sid == snapshot.current_user_sid
        and entry.access_type == "Allow"
        and not entry.inherited
        and entry.rights & ~_WINDOWS_READ_ONLY_RIGHTS
        for entry in snapshot.entries
    ):
        raise PermissionError("Windows acknowledgement must grant the invoking operator explicit write access")
    if (
        snapshot.owner_sid in readers
        or snapshot.current_user_sid in readers
        or _WINDOWS_ADMINISTRATORS_SID in readers
    ):
        raise ValueError("acknowledgement reader SID must be distinct from the operator and Administrators")

    allowed = {
        snapshot.owner_sid,
        snapshot.current_user_sid,
        _WINDOWS_ADMINISTRATORS_SID,
        *readers,
    }
    for entry in snapshot.entries:
        if entry.inherited:
            raise PermissionError("Windows acknowledgement must not contain inherited access rules")
        if entry.sid not in allowed:
            raise PermissionError("Windows acknowledgement DACL grants access to an unapproved SID")
        if entry.access_type != "Allow":
            raise PermissionError("Windows acknowledgement DACL contains a deny rule")
        if entry.sid in readers and entry.rights & ~_WINDOWS_READ_ONLY_RIGHTS:
            raise PermissionError("Windows acknowledgement reader SID has write or administrative rights")


def inspect_windows_acknowledgement_acl(path: Path) -> WindowsAclSnapshot:
    """Read Windows owner/DACL facts without interpolating paths into PowerShell."""
    environment = os.environ.copy()
    environment["D2D_ACK_PATH"] = os.path.abspath(path)
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _WINDOWS_ACL_SCRIPT],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
            env=environment,
        )
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "PowerShell returned an error").replace(
                environment["D2D_ACK_PATH"], "<acknowledgement>"
            )
            raise PermissionError(
                "cannot inspect Windows acknowledgement ACL; refusing preflight: "
                + detail.strip()[:400]
            )
        parsed: object = json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
        raise PermissionError("cannot inspect Windows acknowledgement ACL; refusing preflight") from exc
    if not isinstance(parsed, dict):
        raise PermissionError("Windows acknowledgement ACL inspection returned an invalid result")
    document = cast(dict[str, object], parsed)
    owner_sid = document.get("OwnerSid")
    current_sid = document.get("CurrentUserSid")
    protected = document.get("Protected")
    regular_file = document.get("RegularFile")
    raw_entries = document.get("Entries")
    if (
        not isinstance(owner_sid, str)
        or not isinstance(current_sid, str)
        or not isinstance(protected, bool)
        or not isinstance(regular_file, bool)
        or not isinstance(raw_entries, list)
    ):
        raise PermissionError("Windows acknowledgement ACL inspection returned incomplete data")
    entries: list[WindowsAclEntry] = []
    for raw_entry in cast(list[object], raw_entries):
        if not isinstance(raw_entry, dict):
            raise PermissionError("Windows acknowledgement ACL contains a malformed access rule")
        entry = cast(dict[str, object], raw_entry)
        sid = entry.get("Sid")
        rights = entry.get("Rights")
        access_type = entry.get("AccessType")
        inherited = entry.get("Inherited")
        if (
            not isinstance(sid, str)
            or not isinstance(rights, int)
            or isinstance(rights, bool)
            or not isinstance(access_type, str)
            or not isinstance(inherited, bool)
        ):
            raise PermissionError("Windows acknowledgement ACL contains a malformed access rule")
        entries.append(WindowsAclEntry(sid, rights, access_type, inherited))
    return WindowsAclSnapshot(
        owner_sid, current_sid, protected, regular_file, tuple(entries)
    )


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
    acknowledgement_reader_sids: Sequence[str] = (),
    windows_acl_provider: Callable[[Path], WindowsAclSnapshot] = inspect_windows_acknowledgement_acl,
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
        if acknowledgement_reader_sids:
            raise ValueError("Windows acknowledgement reader SIDs are only valid on Windows")
        if metadata.st_uid != os.geteuid():
            raise PermissionError("quiescence acknowledgement must be owned by the invoking user")
        if stat.S_IMODE(metadata.st_mode) & 0o077:
            raise PermissionError("quiescence acknowledgement must not be accessible by group or others")
    else:
        validate_windows_acl_snapshot(windows_acl_provider(supplied_ack), acknowledgement_reader_sids)

    raw = supplied_ack.read_bytes()
    try:
        document: object = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("quiescence acknowledgement must be valid UTF-8 JSON") from exc
    if not isinstance(document, dict):
        raise ValueError("quiescence acknowledgement must be a JSON object")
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
    if database_paths[0] == database_paths[1]:
        raise ValueError("evidence and trace databases must be distinct")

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



@contextmanager
def locked_journal_quiescence(
    acknowledgement_path: str | Path,
    evidence_database: str | Path,
    trace_database: str | Path,
    *,
    now: datetime | None = None,
    process_provider: Callable[[], list[tuple[int, str]]] = _host_processes,
    acknowledgement_reader_sids: Sequence[str] = (),
    windows_acl_provider: Callable[[Path], WindowsAclSnapshot] = inspect_windows_acknowledgement_acl,
) -> Generator[JournalQuiescenceReport]:
    """Validate quiescence while holding both SDK writer locks through the caller's work.

    The caller must keep this context open through snapshot creation, independent
    verification, durable publication, checkpoint transitions, and recovery.
    This does not stop non-cooperating SQLite clients or prevent service restarts;
    the operator attestation remains mandatory. The helper itself never rotates
    or mutates either journal.
    """
    with paired_journal_write_lock((evidence_database, trace_database)):
        report = validate_journal_quiescence(
            acknowledgement_path,
            evidence_database,
            trace_database,
            now=now,
            process_provider=process_provider,
            acknowledgement_reader_sids=acknowledgement_reader_sids,
            windows_acl_provider=windows_acl_provider,
        )
        yield report

"""Read-only operator diagnostics for local storage capacity."""
from __future__ import annotations

import errno
import shutil
import sqlite3
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast


def inspect_storage(
    paths: Mapping[str, str | Path],
    *,
    warning_free_percent: float = 15.0,
    critical_free_percent: float = 5.0,
) -> dict[str, Any]:
    """Report filesystem capacity for configured data paths without modifying them."""
    if not 0 <= critical_free_percent < warning_free_percent <= 100:
        raise ValueError(
            "storage thresholds must satisfy 0 <= critical < warning <= 100"
        )
    if not paths:
        raise ValueError("at least one storage path must be provided")

    filesystems: list[dict[str, object]] = []
    statuses: list[str] = []
    for name, raw_path in paths.items():
        path = Path(raw_path).expanduser().resolve()
        probe = path if path.is_dir() else path.parent
        while not probe.exists() and probe != probe.parent:
            probe = probe.parent
        if not probe.is_dir():
            probe = probe.parent
        try:
            usage = shutil.disk_usage(probe)
        except OSError:
            status = "unavailable"
            item: dict[str, object] = {
                "name": name,
                "path": str(path),
                "filesystem_path": str(probe),
                "status": status,
            }
        else:
            free_percent = (usage.free / usage.total * 100) if usage.total else 0.0
            if free_percent <= critical_free_percent:
                status = "critical"
            elif free_percent <= warning_free_percent:
                status = "warning"
            else:
                status = "ok"
            item = {
                "name": name,
                "path": str(path),
                "filesystem_path": str(probe),
                "total_bytes": usage.total,
                "free_bytes": usage.free,
                "free_percent": round(free_percent, 2),
                "status": status,
            }
        statuses.append(status)
        filesystems.append(item)

    overall = (
        "critical" if "critical" in statuses
        else "unavailable" if "unavailable" in statuses
        else "warning" if "warning" in statuses
        else "ok"
    )
    return {
        "status": overall,
        "thresholds": {
            "warning_free_percent": warning_free_percent,
            "critical_free_percent": critical_free_percent,
        },
        "filesystems": filesystems,
    }


class StoragePressureMonitor:
    """Emit storage-pressure transitions with recovery hysteresis.

    The monitor keeps only in-memory state. It never writes to, prunes, or
    otherwise mutates application data.
    """

    def __init__(
        self,
        *,
        warning_free_percent: float = 15.0,
        critical_free_percent: float = 5.0,
        recovery_margin_percent: float = 2.0,
    ) -> None:
        if not 0 <= critical_free_percent < warning_free_percent <= 100:
            raise ValueError(
                "storage thresholds must satisfy 0 <= critical < warning <= 100"
            )
        if not 0 <= recovery_margin_percent < 100 - warning_free_percent:
            raise ValueError("recovery margin must be non-negative and leave room below 100")
        self.warning_free_percent = warning_free_percent
        self.critical_free_percent = critical_free_percent
        self.recovery_margin_percent = recovery_margin_percent
        self._states: dict[str, str] = {}

    def observe(self, report: Mapping[str, Any]) -> list[dict[str, object]]:
        """Return redacted state-transition events for one storage sample."""
        events: list[dict[str, object]] = []
        filesystems_raw = report.get("filesystems", [])
        if not isinstance(filesystems_raw, list):
            raise ValueError("storage report filesystems must be a list")
        filesystems = cast(list[object], filesystems_raw)
        for raw_item in filesystems:
            if not isinstance(raw_item, Mapping):
                continue
            item = cast(Mapping[str, object], raw_item)
            name = str(item.get("name", "unknown"))
            observed = str(item.get("status", "unavailable"))
            if observed not in {"ok", "warning", "critical", "unavailable"}:
                observed = "unavailable"
            previous = self._states.get(name)
            free_raw = item.get("free_percent")
            free_percent = float(free_raw) if isinstance(free_raw, (int, float)) else None

            if observed == "unavailable" or free_percent is None:
                current = "unavailable"
            elif previous == "critical":
                current = (
                    "critical" if free_percent <= self.critical_free_percent + self.recovery_margin_percent
                    else "warning" if free_percent <= self.warning_free_percent + self.recovery_margin_percent
                    else "ok"
                )
            elif previous == "warning":
                current = (
                    "critical" if free_percent <= self.critical_free_percent
                    else "warning" if free_percent <= self.warning_free_percent + self.recovery_margin_percent
                    else "ok"
                )
            else:
                current = (
                    "critical" if free_percent <= self.critical_free_percent
                    else "warning" if free_percent <= self.warning_free_percent
                    else "ok"
                )

            self._states[name] = current
            if previous == current or (previous is None and current == "ok"):
                continue
            event_code = {
                "critical": "storage_pressure_critical",
                "warning": "storage_pressure_warning",
                "unavailable": "storage_probe_unavailable",
                "ok": "storage_pressure_recovered",
            }[current]
            event: dict[str, object] = {
                "event": event_code,
                "filesystem": name,
                "status": current,
            }
            if previous is not None:
                event["previous_status"] = previous
            if free_percent is not None:
                event["free_percent"] = round(free_percent, 2)
            events.append(event)
        return events


def classify_journal_error(exc: BaseException) -> str:
    """Map SQLite/filesystem failures to stable, non-sensitive operator states."""
    code = getattr(exc, "sqlite_errorcode", None)
    if isinstance(code, int):
        primary = code & 0xFF
        if primary in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}:
            return "transient_busy"
        if primary == sqlite3.SQLITE_FULL:
            return "storage_full"
        if primary == sqlite3.SQLITE_CANTOPEN:
            return "unavailable"
    if isinstance(exc, OSError):
        if exc.errno == errno.ENOSPC:
            return "storage_full"
        if exc.errno in {errno.EACCES, errno.EROFS, errno.ENOENT}:
            return "unavailable"
    message = str(exc).lower()
    if "locked" in message or "busy" in message:
        return "transient_busy"
    if "full" in message or "no space left" in message:
        return "storage_full"
    if "unable to open" in message or "permission denied" in message:
        return "unavailable"
    return "integrity_failure"


def inspect_journal_integrity(
    paths: Mapping[str, str | Path],
) -> dict[str, object]:
    """Run periodic read-only SQLite structural checks; never create or modify a journal.

    This bounded-scope probe checks SQLite page integrity and required table
    presence. It deliberately does not walk the application hash chain; full
    cryptographic verification remains an explicit journal operation.
    """
    expected_tables = {
        "evidence_journal": "evidence_journal",
        "decision_trace_journal": "decision_trace_journal",
        "query_history": "query_history",
    }
    journals: list[dict[str, object]] = []
    statuses: list[str] = []
    for name, raw_path in paths.items():
        path = Path(raw_path).expanduser()
        if not path.is_file():
            status = "unavailable"
        else:
            try:
                uri = f"{path.resolve().as_uri()}?mode=ro"
                with sqlite3.connect(uri, uri=True, timeout=1.0) as connection:
                    result = connection.execute("PRAGMA quick_check(1)").fetchone()
                    if result is None or result[0] != "ok":
                        status = "integrity_failure"
                    else:
                        table = expected_tables.get(name)
                        if table is None:
                            status = "unavailable"
                        else:
                            found = connection.execute(
                                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                                (table,),
                            ).fetchone()
                            status = "ok" if found is not None else "integrity_failure"
            except (OSError, sqlite3.DatabaseError) as exc:
                status = classify_journal_error(exc)
        statuses.append(status)
        journals.append({"journal": name, "status": status})
    overall = (
        "integrity_failure" if "integrity_failure" in statuses
        else "storage_full" if "storage_full" in statuses
        else "transient_busy" if "transient_busy" in statuses
        else "unavailable" if "unavailable" in statuses
        else "ok"
    )
    return {"status": overall, "journals": journals}


class JournalIntegrityMonitor:
    """Emit redacted journal-integrity state transitions."""

    def __init__(self) -> None:
        self._states: dict[str, str] = {}

    def observe(self, report: Mapping[str, Any]) -> list[dict[str, object]]:
        raw = report.get("journals", [])
        if not isinstance(raw, list):
            raise ValueError("journal integrity report journals must be a list")
        raw_items = cast(list[object], raw)
        events: list[dict[str, object]] = []
        for raw_item in raw_items:
            if not isinstance(raw_item, Mapping):
                continue
            item = cast(Mapping[str, object], raw_item)
            name = str(item.get("journal", "unknown"))
            status = str(item.get("status", "unavailable"))
            if status not in {
                "ok", "integrity_failure", "transient_busy", "storage_full", "unavailable"
            }:
                status = "unavailable"
            previous = self._states.get(name)
            self._states[name] = status
            if previous == status or (previous is None and status == "ok"):
                continue
            code = {
                "ok": (
                    "journal_integrity_recovered"
                    if previous == "integrity_failure"
                    else "journal_probe_recovered"
                ),
                "integrity_failure": "journal_integrity_failure",
                "transient_busy": "journal_storage_busy",
                "storage_full": "journal_storage_full",
                "unavailable": "journal_probe_unavailable",
            }[status]
            event: dict[str, object] = {
                "event": code,
                "journal": name,
                "status": status,
            }
            if previous is not None:
                event["previous_status"] = previous
            events.append(event)
        return events

"""Read-only operator diagnostics for local storage capacity."""
from __future__ import annotations

import shutil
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

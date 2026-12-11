"""Redacted process and per-tenant runtime measurements with explicit availability labels."""
from __future__ import annotations

import os
import platform
import sys
import threading
import time
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from threading import Lock
from typing import Literal

try:
    import resource
except ImportError:  # pragma: no cover - resource is unavailable on some platforms
    resource = None  # type: ignore[assignment]

Outcome = Literal["completed", "failed", "budget_denied"]


def _measured(value: object, source: str, *, scope: str = "process") -> dict[str, object]:
    return {"value": value, "status": "measured", "source": source, "scope": scope}


def _unavailable(reason: str, *, scope: str = "process") -> dict[str, object]:
    return {"value": None, "status": "unavailable", "reason": reason, "scope": scope}


def _read_integer(path: Path) -> int | None:
    try:
        raw = path.read_text(encoding="ascii").strip()
        if raw == "max":
            return None
        return int(raw)
    except (OSError, ValueError, UnicodeDecodeError):
        return None


def _cgroup_limits() -> dict[str, object]:
    root = Path("/sys/fs/cgroup")
    cpu_limit: dict[str, object]
    memory_limit: dict[str, object]
    pid_limit: dict[str, object]

    try:
        cpu_quota, cpu_period = (root / "cpu.max").read_text(encoding="ascii").split()
        if cpu_quota == "max":
            cpu_limit = _unavailable("cgroup CPU quota is unlimited")
        else:
            quota, period = int(cpu_quota), int(cpu_period)
            if quota < 1 or period < 1:
                raise ValueError("invalid cgroup CPU quota")
            cpu_limit = _measured(round(quota / period, 3), "cgroup-v2:cpu.max")
    except (OSError, ValueError, UnicodeDecodeError):
        cpu_limit = _unavailable("cgroup-v2 CPU limit is unavailable")

    memory = _read_integer(root / "memory.max")
    memory_limit = (
        _measured(memory, "cgroup-v2:memory.max")
        if memory is not None
        else _unavailable("cgroup-v2 memory limit is unlimited or unavailable")
    )
    pids = _read_integer(root / "pids.max")
    pid_limit = (
        _measured(pids, "cgroup-v2:pids.max")
        if pids is not None
        else _unavailable("cgroup-v2 PID limit is unlimited or unavailable")
    )
    return {
        "cpu_limit_cores": cpu_limit,
        "memory_limit_bytes": memory_limit,
        "pid_limit": pid_limit,
    }


def collect_process_metrics() -> dict[str, object]:
    """Collect a point-in-time process snapshot; never inspect command lines or environment secrets."""
    pid = os.getpid()
    cpu_time = time.process_time()
    process_cpu = _measured(round(cpu_time, 6), "time.process_time")

    current_rss: dict[str, object]
    thread_count: dict[str, object]
    process_count: dict[str, object]
    peak_rss: dict[str, object]

    if sys.platform == "linux":
        try:
            page_size = os.sysconf("SC_PAGE_SIZE")
            resident_pages = int(Path("/proc/self/statm").read_text(encoding="ascii").split()[1])
            current_rss = _measured(resident_pages * page_size, "/proc/self/statm")
        except (OSError, ValueError, IndexError, UnicodeDecodeError):
            current_rss = _unavailable("Linux current RSS probe failed")

        try:
            status = Path("/proc/self/status").read_text(encoding="ascii")
            thread_line = next(line for line in status.splitlines() if line.startswith("Threads:"))
            thread_count = _measured(int(thread_line.split()[1]), "/proc/self/status:Threads")
        except (OSError, ValueError, StopIteration, IndexError, UnicodeDecodeError):
            thread_count = _unavailable("Linux thread-count probe failed")

        try:
            child_ids = Path(f"/proc/{pid}/task/{pid}/children").read_text(
                encoding="ascii"
            ).split()
            process_count = _measured(
                1 + len(child_ids),
                "/proc/self/task/<pid>/children",
                scope="process_and_direct_children",
            )
        except (OSError, ValueError, UnicodeDecodeError):
            process_count = _unavailable(
                "Linux direct-child process count is unavailable",
                scope="process_and_direct_children",
            )
    else:
        current_rss = _unavailable("current RSS requires Linux /proc")
        thread_count = _measured(
            threading.active_count(),
            "threading.active_count",
            scope="python_process",
        )
        process_count = _unavailable(
            "child process count requires Linux /proc",
            scope="process_and_direct_children",
        )

    if resource is None:
        peak_rss = _unavailable("peak RSS requires the resource module")
    else:
        try:
            peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            peak_bytes = int(peak if sys.platform == "darwin" else peak * 1024)
            peak_rss = _measured(peak_bytes, "resource.getrusage:ru_maxrss")
        except (AttributeError, OSError, ValueError):
            peak_rss = _unavailable("peak RSS probe failed")

    try:
        package_version = version("data-to-decision-copilot")
        runtime_version = _measured(package_version, "importlib.metadata")
    except PackageNotFoundError:
        runtime_version = _unavailable("package metadata is unavailable in this source checkout")

    image_digest = os.environ.get("D2D_IMAGE_DIGEST")
    if image_digest is not None and not (
        len(image_digest) == 71
        and image_digest.startswith("sha256:")
        and all(character in "0123456789abcdef" for character in image_digest[7:])
    ):
        image_digest = None
    image = (
        _measured(image_digest, "D2D_IMAGE_DIGEST")
        if image_digest is not None
        else _unavailable("D2D_IMAGE_DIGEST is not configured")
    )

    return {
        "schema_version": 1,
        "scope": "process",
        "pid": _measured(pid, "os.getpid"),
        "cpu_time_seconds": process_cpu,
        "cpu_percent": _unavailable(
            "CPU percentage requires two samples over a defined interval"
        ),
        "rss_current_bytes": current_rss,
        "rss_peak_bytes": peak_rss,
        "thread_count": thread_count,
        "process_count": process_count,
        "cpu_count": _measured(os.cpu_count(), "os.cpu_count"),
        "container_limits": _cgroup_limits(),
        "runtime": {
            "package_version": runtime_version,
            "python_version": _measured(platform.python_version(), "platform.python_version"),
            "platform": _measured(platform.system().lower(), "platform.system"),
            "image_digest": image,
        },
    }


class TenantRuntimeMetrics:
    """Bounded in-memory request counters for one authenticated tenant Engine."""

    def __init__(self, tenant_id: str) -> None:
        if not tenant_id or tenant_id != tenant_id.strip():
            raise ValueError("tenant_id must be a non-empty identifier")
        self._tenant_id = tenant_id
        self._lock = Lock()
        self._active_requests = 0
        self._total_requests = 0
        self._completed_requests = 0
        self._failed_requests = 0
        self._budget_denials = 0
        self._duration_count = 0
        self._duration_total_ms = 0.0
        self._duration_max_ms = 0.0

    def begin_request(self) -> None:
        with self._lock:
            self._active_requests += 1
            self._total_requests += 1

    def record_budget_denial(self) -> None:
        """Count a non-blocking admission rejection that never entered query execution."""
        with self._lock:
            self._total_requests += 1
            self._budget_denials += 1

    def finish_request(self, outcome: Outcome, duration_ms: float) -> None:
        if duration_ms < 0:
            raise ValueError("duration_ms must not be negative")
        with self._lock:
            if self._active_requests < 1:
                raise RuntimeError("runtime request accounting is unbalanced")
            self._active_requests -= 1
            if outcome == "completed":
                self._completed_requests += 1
            elif outcome == "failed":
                self._failed_requests += 1
            else:
                self._failed_requests += 1
                self._budget_denials += 1
            self._duration_count += 1
            self._duration_total_ms += duration_ms
            self._duration_max_ms = max(self._duration_max_ms, duration_ms)

    def snapshot(self) -> dict[str, object]:
        with self._lock:
            mean = (
                self._duration_total_ms / self._duration_count
                if self._duration_count
                else 0.0
            )
            return {
                "schema_version": 1,
                "status": "measured",
                "tenant_id": self._tenant_id,
                "active_requests": self._active_requests,
                "queued_requests": 0,
                "queue_policy": "non_blocking_reject",
                "total_requests": self._total_requests,
                "completed_requests": self._completed_requests,
                "failed_requests": self._failed_requests,
                "budget_denials": self._budget_denials,
                "query_duration_ms": {
                    "count": self._duration_count,
                    "total": round(self._duration_total_ms, 3),
                    "mean": round(mean, 3),
                    "max": round(self._duration_max_ms, 3),
                },
            }


__all__ = ["Outcome", "TenantRuntimeMetrics", "collect_process_metrics"]

"""Optional, read-only monitoring of redacted worker and subsystem events."""
from __future__ import annotations

import json
import logging
import math
import os
from collections.abc import Sequence
from datetime import UTC, datetime
from io import TextIOWrapper
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, BinaryIO, cast

from d2d.protocols import Clock

_WORKER_LOGGER = logging.getLogger("d2d.worker")
_worker_handler: SecureRotatingFileHandler | None = None
_MAX_EVENT_LINE_BYTES = 4096
_MAX_EVENT_COUNTER = 1_048_576
_ALLOWED_WORKER_EVENTS = {
    "query_worker_start_failed",
    "query_worker_timeout",
    "query_worker_failed",
}
_ALLOWED_SUBSYSTEM_EVENTS = {
    "provider_unavailable",
    "provider_timeout",
    "provider_malformed_response",
    "catalog_open_failed",
    "catalog_validation_failed",
    "evidence_persistence_failed",
    "decision_trace_persistence_failed",
    "query_history_persistence_failed",
    "background_task_failed",
    "authorization_denied",
    "execution_budget_exceeded",
}
_ALLOWED_SUPERVISOR_EVENTS = {
    "supervisor_start_failed", "supervisor_started", "shutdown_signal_received",
    "supervisor_force_termination_incomplete", "shutdown_forced_termination",
    "shutdown_graceful", "supervised_child_exited", "supervisor_cleanup_incomplete",
}
_SUPERVISOR_SEVERITY = {
    "supervisor_start_failed": "critical",
    "supervisor_started": "info",
    "shutdown_signal_received": "info",
    "supervisor_force_termination_incomplete": "critical",
    "shutdown_forced_termination": "critical",
    "shutdown_graceful": "info",
    "supervised_child_exited": "warning",
    "supervisor_cleanup_incomplete": "critical",
}
_SUBSYSTEM_SEVERITY = {
    "provider_unavailable": "warning",
    "provider_timeout": "warning",
    "provider_malformed_response": "critical",
    "catalog_open_failed": "critical",
    "catalog_validation_failed": "critical",
    "evidence_persistence_failed": "critical",
    "decision_trace_persistence_failed": "critical",
    "query_history_persistence_failed": "warning",
    "background_task_failed": "critical",
    "authorization_denied": "warning",
    "execution_budget_exceeded": "warning",
}
_ALLOWED_SUBSYSTEM_COMPONENTS = {
    "ollama_provider",
    "duckdb_catalog",
    "evidence_store",
    "decision_trace_store",
    "query_history_store",
    "background_task",
    "runtime_supervisor",
    "engine",
    "query_runtime",
}
_ALLOWED_FAILURES = {
    "response_limit_exceeded",
    "malformed_response",
    "invalid_response_type",
    "worker_reported_error",
    "invalid_response_schema",
    "output_limit_violation",
}
_ALLOWED_ERROR_TYPES = {
    "FileNotFoundError",
    "PermissionError",
    "OSError",
    "TimeoutError",
    "UnicodeDecodeError",
    "JSONDecodeError",
    "SQLValidationError",
    "QueryExecutionError",
    "QueryTimeoutError",
    "QueryWorkerError",
    "ValueError",
    "RuntimeError",
    "WorkerProtocolError",
    "WorkerError",
    "URLError",
    "HTTPError",
    "DuckDBConnectorError",
    "DatabaseError",
    "OperationalError",
    "IntegrityError",
    "AuthorizationError",
    "ResourceLimitError",
    "QueryBudgetExceededError",
}


class SecureRotatingFileHandler(RotatingFileHandler):
    """Rotating JSONL handler that creates and retains owner-only file permissions."""

    def _open(self) -> TextIOWrapper[Any]:
        flags = os.O_APPEND | os.O_CREAT | os.O_WRONLY
        flags |= getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(self.baseFilename, flags, 0o600)
        if hasattr(os, "fchmod"):
            os.fchmod(descriptor, 0o600)
        return cast(
            TextIOWrapper,
            os.fdopen(
                descriptor,
                self.mode,
                encoding=self.encoding,
                errors=self.errors,
            ),
        )


def _is_worker_event_log(path: Path) -> bool:
    try:
        with path.open("rb") as stream:
            first_line = stream.readline(_MAX_EVENT_LINE_BYTES + 1)
    except OSError:
        return False
    if not first_line:
        return True
    if len(first_line) > _MAX_EVENT_LINE_BYTES:
        return False
    try:
        decoded: Any = json.loads(first_line)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return False
    if not isinstance(decoded, dict):
        return False
    decoded_object = cast(dict[str, Any], decoded)
    event = decoded_object.get("event")
    return isinstance(event, str) and (event.startswith("query_worker_") or event in _ALLOWED_SUBSYSTEM_EVENTS)


def validate_worker_event_log_path(
    path: str | Path,
    *,
    protected_paths: Sequence[str | Path] = (),
) -> Path:
    """Reject worker-log paths that alias stores, directories, or non-event files."""
    requested = Path(path).expanduser()
    if requested.is_symlink():
        raise ValueError("worker event log must not be a symbolic link")
    target = requested.resolve(strict=False)
    if target.exists() and (
        not target.is_file() or not _is_worker_event_log(target)
    ):
        raise ValueError("existing worker event log is not a valid JSONL event file")
    parent = target.parent
    while not parent.exists() and parent != parent.parent:
        parent = parent.parent
    if not parent.is_dir():
        raise ValueError("worker event log parent must be a directory")

    target_key = os.path.normcase(str(target))
    for raw_protected in protected_paths:
        protected = Path(raw_protected).expanduser().resolve(strict=False)
        protected_key = os.path.normcase(str(protected))
        if (
            target_key == protected_key
            or target in protected.parents
            or protected in target.parents
        ):
            raise ValueError("worker event log path must be separate from runtime data paths")
        if target.exists() and protected.exists():
            try:
                if target.samefile(protected):
                    raise ValueError(
                        "worker event log path must not be a hard-link alias of a runtime store"
                    )
            except OSError:
                continue
    return target


def configure_worker_event_log(path: str | Path) -> Path:
    """Attach a bounded, owner-only JSONL sink for worker and subsystem events."""
    global _worker_handler

    target = validate_worker_event_log_path(path)
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)

    if _worker_handler is not None:
        if Path(_worker_handler.baseFilename) == target:
            return target
        _WORKER_LOGGER.removeHandler(_worker_handler)
        _worker_handler.close()
        _worker_handler = None

    try:
        handler = SecureRotatingFileHandler(
            str(target),
            maxBytes=1_048_576,
            backupCount=2,
            encoding="utf-8",
        )
    except OSError as exc:
        raise ValueError("worker event log cannot be opened safely") from exc
    handler.setFormatter(logging.Formatter("%(message)s"))
    _WORKER_LOGGER.setLevel(logging.INFO)
    _WORKER_LOGGER.addHandler(handler)
    _worker_handler = handler
    return target


def close_worker_event_log() -> None:
    """Close the optional worker event sink (primarily for deterministic tests)."""
    global _worker_handler
    if _worker_handler is not None:
        _WORKER_LOGGER.removeHandler(_worker_handler)
        _worker_handler.close()
        _worker_handler = None


class WorkerEventMonitor:
    """Read only new redacted operational failures from a rotating JSONL file.

    Existing files are tailed from EOF to avoid replaying old alerts. If the file
    does not exist when the monitor starts, the first created file is read from
    its beginning. Rotation and truncation are detected by file identity/size.
    """

    def __init__(self, path: str | Path) -> None:
        self._path = validate_worker_event_log_path(path)
        self._stream: BinaryIO | None = None
        self._identity: tuple[int, int] | None = None
        self._start_at_end = self._path.exists()
        self._closed = False
        if self._start_at_end:
            if not self._path.is_file():
                raise ValueError("worker event log must be a regular file")
            self._open(start_at_end=True)

    def _open(self, *, start_at_end: bool) -> None:
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(self._path, flags)
        try:
            stream = os.fdopen(descriptor, "rb")
        except BaseException:
            os.close(descriptor)
            raise
        if start_at_end:
            stream.seek(0, os.SEEK_END)
        file_stat = os.fstat(descriptor)
        self._stream = stream
        self._identity = (file_stat.st_dev, file_stat.st_ino)

    def _read_available(self) -> list[dict[str, object]]:
        if self._stream is None:
            return []
        events: list[dict[str, object]] = []
        while True:
            line = self._stream.readline(_MAX_EVENT_LINE_BYTES + 1)
            if not line:
                break
            if len(line) > _MAX_EVENT_LINE_BYTES:
                while line and not line.endswith(b"\n"):
                    line = self._stream.readline(_MAX_EVENT_LINE_BYTES + 1)
                continue
            try:
                decoded: Any = json.loads(line)
            except (UnicodeDecodeError, json.JSONDecodeError):
                continue
            if not isinstance(decoded, dict):
                continue
            event = self._normalize(cast(dict[str, Any], decoded))
            if event is not None:
                events.append(event)
        return events

    @staticmethod
    def _normalize(raw: dict[str, Any]) -> dict[str, object] | None:
        code = raw.get("event")
        if not isinstance(code, str) or (
            code not in _ALLOWED_WORKER_EVENTS
            and code not in _ALLOWED_SUBSYSTEM_EVENTS
            and code not in _ALLOWED_SUPERVISOR_EVENTS
        ):
            return None
        normalized: dict[str, object] = {"event": code}
        if code in _ALLOWED_SUPERVISOR_EVENTS:
            if raw.get("schema_version") != 1 or raw.get("component") != "runtime_supervisor":
                return None
            timestamp = raw.get("timestamp")
            if not isinstance(timestamp, str) or len(timestamp) > 40:
                return None
            try:
                parsed_timestamp = datetime.fromisoformat(timestamp)
            except ValueError:
                return None
            if parsed_timestamp.tzinfo is None:
                return None
            normalized["component"] = "runtime_supervisor"
            child_exit = raw.get("child_exit_code")
            severity = _SUPERVISOR_SEVERITY[code]
            if code == "supervised_child_exited" and child_exit == 0:
                severity = "info"
            normalized["severity"] = severity
            normalized["timestamp"] = timestamp
            error_type = raw.get("error_type")
            if isinstance(error_type, str) and error_type in _ALLOWED_ERROR_TYPES:
                normalized["error_type"] = error_type
            signal_name = raw.get("signal")
            if signal_name in {"SIGINT", "SIGTERM"}:
                normalized["signal"] = signal_name
            for key in ("child_exit_code", "supervisor_exit_code"):
                value = raw.get(key)
                if isinstance(value, int) and not isinstance(value, bool) and -255 <= value <= 255:
                    normalized[key] = value
            timeout = raw.get("shutdown_timeout_seconds")
            if (
                isinstance(timeout, (int, float))
                and not isinstance(timeout, bool)
                and math.isfinite(float(timeout))
                and 0 < float(timeout) <= 300
            ):
                normalized["shutdown_timeout_seconds"] = round(float(timeout), 3)
            return normalized
        if code in _ALLOWED_SUBSYSTEM_EVENTS:
            if raw.get("schema_version") != 1:
                return None
            component = raw.get("component")
            if not isinstance(component, str) or component not in _ALLOWED_SUBSYSTEM_COMPONENTS:
                return None
            normalized["component"] = component
            error_type = raw.get("error_type")
            if isinstance(error_type, str) and error_type in _ALLOWED_ERROR_TYPES:
                normalized["error_type"] = error_type
            normalized["severity"] = _SUBSYSTEM_SEVERITY[code]
            timestamp = raw.get("timestamp")
            if not isinstance(timestamp, str) or len(timestamp) > 40:
                return None
            try:
                parsed_timestamp = datetime.fromisoformat(timestamp)
            except ValueError:
                return None
            if parsed_timestamp.tzinfo is None:
                return None
            normalized["timestamp"] = timestamp
            return normalized

        failure = raw.get("failure")
        if isinstance(failure, str) and failure in _ALLOWED_FAILURES:
            normalized["failure"] = failure
        error_type = raw.get("error_type")
        if isinstance(error_type, str) and error_type in _ALLOWED_ERROR_TYPES:
            normalized["error_type"] = error_type

        for key in ("duration_seconds", "timeout_seconds"):
            value = raw.get(key)
            if (
                isinstance(value, (int, float))
                and not isinstance(value, bool)
                and math.isfinite(float(value))
                and 0 <= float(value) <= 3600
            ):
                normalized[key] = round(float(value), 3)
        exit_code = raw.get("exit_code")
        if (
            isinstance(exit_code, int)
            and not isinstance(exit_code, bool)
            and -255 <= exit_code <= 255
        ):
            normalized["exit_code"] = exit_code
        for key in ("response_bytes", "stderr_bytes"):
            value = raw.get(key)
            if (
                isinstance(value, int)
                and not isinstance(value, bool)
                and 0 <= value <= _MAX_EVENT_COUNTER
            ):
                normalized[key] = value
        return normalized

    def poll(self) -> list[dict[str, object]]:
        """Return new allowlisted failure events without modifying the source log."""
        if self._closed:
            return []
        if self._path.is_symlink():
            raise ValueError("worker event log must not be a symbolic link")
        if not self._path.exists():
            return []
        if not self._path.is_file():
            raise ValueError("worker event log must be a regular file")

        file_stat = self._path.stat()
        identity = (file_stat.st_dev, file_stat.st_ino)
        events: list[dict[str, object]] = []
        if self._stream is None:
            self._open(start_at_end=self._start_at_end)
            self._start_at_end = False
        elif identity != self._identity:
            events.extend(self._read_available())
            self._stream.close()
            self._open(start_at_end=False)
        elif file_stat.st_size < self._stream.tell():
            self._stream.seek(0)
        events.extend(self._read_available())
        return events

    def close(self) -> None:
        """Close the read-only event log handle."""
        if self._stream is not None:
            self._stream.close()
            self._stream = None
            self._identity = None
        self._closed = True


def emit_subsystem_event(
    event: str, *, component: str, error: BaseException, clock: Clock | None = None
) -> None:
    """Emit one bounded, versioned and redacted non-worker operational event.

    Only stable event/component codes and the exception class allowlist are
    serialized. Exception messages, paths, SQL, query text, credentials, and
    arbitrary context are deliberately excluded.
    """
    if event not in _ALLOWED_SUBSYSTEM_EVENTS:
        raise ValueError("unsupported subsystem operational event")
    if component not in _ALLOWED_SUBSYSTEM_COMPONENTS:
        raise ValueError("unsupported subsystem component")
    error_type = type(error).__name__
    payload: dict[str, object] = {
        "schema_version": 1,
        "timestamp": (clock.now() if clock is not None else datetime.now(UTC)).isoformat(),
        "event": event,
        "severity": _SUBSYSTEM_SEVERITY[event],
        "component": component,
    }
    if error_type in _ALLOWED_ERROR_TYPES:
        payload["error_type"] = error_type
    _WORKER_LOGGER.warning(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))


def emit_supervisor_event(
    event: str,
    *,
    error_type: str | None = None,
    signal_name: str | None = None,
    child_exit_code: int | None = None,
    supervisor_exit_code: int | None = None,
    shutdown_timeout_seconds: float | None = None,
) -> None:
    """Write one allowlisted supervisor lifecycle record when the optional sink is active."""
    if _worker_handler is None:
        return
    if event not in _ALLOWED_SUPERVISOR_EVENTS:
        raise ValueError("unsupported supervisor operational event")
    severity = _SUPERVISOR_SEVERITY[event]
    if event == "supervised_child_exited" and child_exit_code == 0:
        severity = "info"
    payload: dict[str, object] = {
        "schema_version": 1,
        "timestamp": datetime.now(UTC).isoformat(),
        "event": event,
        "severity": severity,
        "component": "runtime_supervisor",
    }
    if error_type in _ALLOWED_ERROR_TYPES:
        payload["error_type"] = error_type
    if signal_name in {"SIGINT", "SIGTERM"}:
        payload["signal"] = signal_name
    for key, value in (
        ("child_exit_code", child_exit_code),
        ("supervisor_exit_code", supervisor_exit_code),
    ):
        if isinstance(value, int) and not isinstance(value, bool) and -255 <= value <= 255:
            payload[key] = value
    if (
        isinstance(shutdown_timeout_seconds, (int, float))
        and not isinstance(shutdown_timeout_seconds, bool)
        and math.isfinite(float(shutdown_timeout_seconds))
        and 0 < float(shutdown_timeout_seconds) <= 300
    ):
        payload["shutdown_timeout_seconds"] = round(float(shutdown_timeout_seconds), 3)
    _WORKER_LOGGER.info(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))

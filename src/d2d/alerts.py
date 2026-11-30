"""Bounded, opt-in delivery of redacted operational state transitions."""
from __future__ import annotations

import hashlib
import json
import logging
import math
import queue
import ssl
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener

_LOG = logging.getLogger("d2d.alerts")
_ALLOWED_EVENTS = {
    "storage_pressure_warning",
    "storage_pressure_critical",
    "storage_pressure_recovered",
    "storage_probe_unavailable",
    "journal_integrity_failure",
    "journal_integrity_recovered",
    "journal_storage_busy",
    "journal_storage_full",
    "journal_probe_recovered",
    "journal_probe_unavailable",
    "query_worker_start_failed",
    "query_worker_timeout",
    "query_worker_failed",
    "provider_unavailable",
    "provider_timeout",
    "provider_malformed_response",
    "catalog_open_failed",
    "catalog_validation_failed",
    "evidence_persistence_failed",
    "decision_trace_persistence_failed",
    "query_history_persistence_failed",
    "background_task_failed",
    "supervisor_started",
    "shutdown_signal_received",
    "shutdown_graceful",
    "supervisor_start_failed",
    "supervisor_force_termination_incomplete",
    "shutdown_forced_termination",
    "supervisor_cleanup_incomplete",
    "supervised_child_exited",
}
_SEVERITY = {
    "storage_pressure_warning": "warning",
    "storage_pressure_critical": "critical",
    "storage_pressure_recovered": "info",
    "storage_probe_unavailable": "warning",
    "journal_integrity_failure": "critical",
    "journal_integrity_recovered": "info",
    "journal_storage_busy": "warning",
    "journal_storage_full": "critical",
    "journal_probe_recovered": "info",
    "journal_probe_unavailable": "warning",
    "query_worker_start_failed": "critical",
    "query_worker_timeout": "warning",
    "query_worker_failed": "critical",
    "provider_unavailable": "warning",
    "provider_timeout": "warning",
    "provider_malformed_response": "critical",
    "catalog_open_failed": "critical",
    "catalog_validation_failed": "critical",
    "evidence_persistence_failed": "critical",
    "decision_trace_persistence_failed": "critical",
    "query_history_persistence_failed": "warning",
    "background_task_failed": "critical",
    "supervisor_started": "info",
    "shutdown_signal_received": "info",
    "shutdown_graceful": "info",
    "supervisor_start_failed": "critical",
    "supervisor_force_termination_incomplete": "critical",
    "shutdown_forced_termination": "critical",
    "supervisor_cleanup_incomplete": "critical",
    "supervised_child_exited": "warning",
}
_MAX_PAYLOAD_BYTES = 4096
_WORKER_FAILURES = {
    "response_limit_exceeded",
    "malformed_response",
    "invalid_response_type",
    "worker_reported_error",
    "invalid_response_schema",
    "output_limit_violation",
}
_WORKER_ERROR_TYPES = {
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
}


def create_verified_alert_ssl_context() -> ssl.SSLContext:
    """Create the platform default client context with certificate verification."""
    return ssl.create_default_context()


def deliver_with_retry(send: Callable[[], None], *, retries: int) -> bool:
    """Run a bounded delivery callback with capped exponential backoff."""
    if not 0 <= retries <= 3:
        raise ValueError("alert retries must be between 0 and 3")
    for attempt in range(retries + 1):
        try:
            send()
            return True
        except (HTTPError, URLError, TimeoutError, OSError) as exc:
            if attempt >= retries:
                _LOG.warning(
                    "Operational alert delivery failed (%s)", type(exc).__name__
                )
                return False
            time.sleep(min(0.25 * (2**attempt), 1.0))
    return False


class NoRedirectHandler(HTTPRedirectHandler):
    def redirect_request(
        self, req: Request, fp: Any, code: int, msg: str, headers: Any, newurl: str
    ) -> None:
        return None


def build_alert_payload(event: dict[str, object]) -> dict[str, object]:
    """Build the deliberately small, redacted webhook payload."""
    code = event.get("event")
    if not isinstance(code, str) or code not in _ALLOWED_EVENTS:
        raise ValueError("unsupported operational alert event")
    context: dict[str, object] = {}
    component = event.get("component")
    if isinstance(component, str) and component in {
        "ollama_provider", "duckdb_catalog", "evidence_store",
        "decision_trace_store", "query_history_store", "background_task",
        "runtime_supervisor",
    }:
        context["component"] = component
    filesystem = event.get("filesystem")
    if isinstance(filesystem, str) and filesystem and len(filesystem) <= 64:
        context["filesystem"] = filesystem
    journal = event.get("journal")
    if isinstance(journal, str) and journal and len(journal) <= 64:
        context["journal"] = journal
    for key in ("status", "previous_status"):
        value = event.get(key)
        if isinstance(value, str) and value in {
            "ok",
            "warning",
            "critical",
            "unavailable",
            "integrity_failure",
            "transient_busy",
            "storage_full",
        }:
            context[key] = value
    free_percent = event.get("free_percent")
    if (
        isinstance(free_percent, (int, float))
        and not isinstance(free_percent, bool)
        and 0 <= float(free_percent) <= 100
    ):
        context["free_percent"] = round(float(free_percent), 2)
    failure = event.get("failure")
    if isinstance(failure, str) and failure in _WORKER_FAILURES:
        context["failure"] = failure
    error_type = event.get("error_type")
    if isinstance(error_type, str) and error_type in _WORKER_ERROR_TYPES:
        context["error_type"] = error_type
    for key in ("duration_seconds", "timeout_seconds"):
        value = event.get(key)
        if (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(float(value))
            and 0 <= float(value) <= 3600
        ):
            context[key] = round(float(value), 3)
    exit_code = event.get("exit_code")
    if isinstance(exit_code, int) and not isinstance(exit_code, bool) and -255 <= exit_code <= 255:
        context["exit_code"] = exit_code
    for key in ("child_exit_code", "supervisor_exit_code"):
        value = event.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and -255 <= value <= 255:
            context[key] = value
    signal_name = event.get("signal")
    if signal_name in {"SIGINT", "SIGTERM"}:
        context["signal"] = signal_name
    shutdown_timeout = event.get("shutdown_timeout_seconds")
    if (
        isinstance(shutdown_timeout, (int, float))
        and not isinstance(shutdown_timeout, bool)
        and math.isfinite(float(shutdown_timeout))
        and 0 < float(shutdown_timeout) <= 300
    ):
        context["shutdown_timeout_seconds"] = round(float(shutdown_timeout), 3)
    for key in ("response_bytes", "stderr_bytes"):
        value = event.get(key)
        if (
            isinstance(value, int)
            and not isinstance(value, bool)
            and 0 <= value <= 1_048_576
        ):
            context[key] = value
    severity = _SEVERITY[code]
    if code == "supervised_child_exited" and event.get("child_exit_code") == 0:
        severity = "info"
    payload: dict[str, object] = {
        "event": code,
        "severity": severity,
        "timestamp": datetime.now(UTC).isoformat(),
        "context": context,
    }
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(encoded) > _MAX_PAYLOAD_BYTES:
        raise ValueError("operational alert payload exceeds the configured size limit")
    return payload


class RedactedAlertDispatcher:
    """Deliver allowlisted event fields asynchronously with strict resource bounds.

    The destination is an explicit HTTPS URL whose hostname must be in the
    operator-supplied allowlist. TLS certificate verification remains enabled.
    Delivery failure is logged locally and never changes journal state.
    """

    def __init__(
        self,
        destination: str,
        *,
        allowed_hosts: tuple[str, ...],
        bearer_token: str | None = None,
        timeout_seconds: float = 3.0,
        retries: int = 2,
        queue_size: int = 100,
        deduplication_window_seconds: float = 30.0,
        deduplication_cache_size: int = 1024,
    ) -> None:
        parsed = urlsplit(destination)
        host = (parsed.hostname or "").lower()
        allowed = {item.strip().lower() for item in allowed_hosts if item.strip()}
        if (
            parsed.scheme != "https"
            or not host
            or host not in allowed
            or parsed.username is not None
            or parsed.password is not None
            or parsed.fragment
        ):
            raise ValueError("alert destination must be HTTPS and match an allowed hostname")
        if not math.isfinite(timeout_seconds) or not 0.1 <= timeout_seconds <= 10.0:
            raise ValueError("alert timeout must be finite and between 0.1 and 10 seconds")
        if not 0 <= retries <= 3:
            raise ValueError("alert retries must be between 0 and 3")
        if queue_size < 1 or queue_size > 1000:
            raise ValueError("alert queue size must be between 1 and 1000")
        if (
            not math.isfinite(deduplication_window_seconds)
            or not 0 <= deduplication_window_seconds <= 3600
        ):
            raise ValueError("alert deduplication window must be finite and between 0 and 3600 seconds")
        if not 1 <= deduplication_cache_size <= 10_000:
            raise ValueError("alert deduplication cache size must be between 1 and 10000")
        if bearer_token is not None and (len(bearer_token) < 16 or "\n" in bearer_token):
            raise ValueError("alert bearer token must be at least 16 characters")
        self._destination = destination
        self._token = bearer_token
        self._timeout = timeout_seconds
        self._retries = retries
        self._deduplication_window = deduplication_window_seconds
        self._recent_events: OrderedDict[str, float] = OrderedDict()
        self._deduplication_cache_size = deduplication_cache_size
        self._deduplication_lock = threading.Lock()
        self._queue: queue.Queue[dict[str, object]] = queue.Queue(maxsize=queue_size)
        self._closed = False
        self._stop_requested = threading.Event()
        self._opener = build_opener(
            NoRedirectHandler(),
            HTTPSHandler(context=create_verified_alert_ssl_context()),
        )
        self._thread = threading.Thread(
            target=self._run, name="d2d-alert-delivery", daemon=True
        )
        self._thread.start()

    def submit(self, event: dict[str, object]) -> bool:
        """Queue one redacted event; return False rather than blocking when full."""
        if self._closed:
            return False
        payload = build_alert_payload(event)
        fingerprint = hashlib.sha256(
            json.dumps(
                {
                    "event": payload["event"],
                    "severity": payload["severity"],
                    "context": payload["context"],
                },
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        now = time.monotonic()
        if self._deduplication_window > 0:
            with self._deduplication_lock:
                while self._recent_events:
                    oldest_key, oldest_at = next(iter(self._recent_events.items()))
                    if now - oldest_at <= self._deduplication_window:
                        break
                    self._recent_events.pop(oldest_key)
                previous = self._recent_events.get(fingerprint)
                if previous is not None and now - previous <= self._deduplication_window:
                    _LOG.info("Operational alert event deduplicated (%s)", payload["event"])
                    return False
                self._recent_events[fingerprint] = now
                self._recent_events.move_to_end(fingerprint)
                while len(self._recent_events) > self._deduplication_cache_size:
                    self._recent_events.popitem(last=False)
        try:
            self._queue.put_nowait(payload)
        except queue.Full:
            if self._deduplication_window > 0:
                with self._deduplication_lock:
                    self._recent_events.pop(fingerprint, None)
            _LOG.warning("Operational alert queue is full; event dropped")
            return False
        return True

    def deliver(self, payload: dict[str, object]) -> bool:
        """Deliver one already-redacted payload using verified HTTPS and bounded retries."""
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
        headers = {"Content-Type": "application/json"}
        if self._token is not None:
            headers["Authorization"] = f"Bearer {self._token}"
        request = Request(self._destination, data=body, headers=headers, method="POST")

        def send() -> None:
            with self._opener.open(request, timeout=self._timeout) as response:
                if not 200 <= response.status < 300:
                    raise OSError("alert endpoint returned a non-success status")

        return deliver_with_retry(send, retries=self._retries)

    def _run(self) -> None:
        while True:
            try:
                item = self._queue.get(timeout=0.1)
            except queue.Empty:
                if self._stop_requested.is_set():
                    return
                continue
            try:
                self.deliver(item)
            finally:
                self._queue.task_done()

    def wait_for_idle(self, *, timeout_seconds: float = 2.0) -> bool:
        """Wait for queued work to finish; intended for deterministic operator tests."""
        deadline = time.monotonic() + max(0.0, timeout_seconds)
        while self._queue.unfinished_tasks and time.monotonic() < deadline:
            time.sleep(0.01)
        return self._queue.unfinished_tasks == 0

    def wait_closed(self, *, timeout_seconds: float = 1.0) -> bool:
        """Wait for the delivery worker to exit after close has been requested."""
        if not math.isfinite(timeout_seconds) or not 0 <= timeout_seconds <= 10:
            raise ValueError("alert worker wait timeout must be between 0 and 10 seconds")
        self._thread.join(timeout_seconds)
        return not self._thread.is_alive()

    def close(self, *, drain_timeout_seconds: float = 2.0) -> None:
        """Bound shutdown; pending in-memory events are dropped after the deadline."""
        if self._closed:
            return
        self._closed = True
        deadline = time.monotonic() + max(0.0, drain_timeout_seconds)
        while self._queue.unfinished_tasks and time.monotonic() < deadline:
            time.sleep(0.02)
        if self._queue.unfinished_tasks:
            _LOG.warning("Operational alert queue did not drain before shutdown; dropping pending events")
            while True:
                try:
                    self._queue.get_nowait()
                except queue.Empty:
                    break
                else:
                    self._queue.task_done()
        self._stop_requested.set()
        self._thread.join(timeout=min(0.2, max(0.0, deadline - time.monotonic())))
        if self._thread.is_alive():
            _LOG.warning("Operational alert worker exceeded shutdown drain deadline")

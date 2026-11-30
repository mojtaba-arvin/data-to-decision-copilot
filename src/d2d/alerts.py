"""Bounded, opt-in delivery of redacted operational state transitions."""
from __future__ import annotations

import json
import logging
import queue
import threading
import time
from datetime import UTC, datetime
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

_LOG = logging.getLogger("d2d.alerts")
_ALLOWED_EVENTS = {
    "storage_pressure_warning",
    "storage_pressure_critical",
    "storage_pressure_recovered",
    "storage_probe_unavailable",
    "journal_integrity_failure",
    "journal_probe_recovered",
    "journal_probe_unavailable",
}
_SEVERITY = {
    "storage_pressure_warning": "warning",
    "storage_pressure_critical": "critical",
    "storage_pressure_recovered": "info",
    "storage_probe_unavailable": "warning",
    "journal_integrity_failure": "critical",
    "journal_probe_recovered": "info",
    "journal_probe_unavailable": "warning",
}
_STOP = object()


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
        if not 0.1 <= timeout_seconds <= 10.0:
            raise ValueError("alert timeout must be between 0.1 and 10 seconds")
        if not 0 <= retries <= 3:
            raise ValueError("alert retries must be between 0 and 3")
        if queue_size < 1 or queue_size > 1000:
            raise ValueError("alert queue size must be between 1 and 1000")
        if bearer_token is not None and (len(bearer_token) < 16 or "\n" in bearer_token):
            raise ValueError("alert bearer token must be at least 16 characters")
        self._destination = destination
        self._token = bearer_token
        self._timeout = timeout_seconds
        self._retries = retries
        self._queue: queue.Queue[dict[str, Any] | object] = queue.Queue(maxsize=queue_size)
        self._closed = False
        self._thread = threading.Thread(
            target=self._run, name="d2d-alert-delivery", daemon=True
        )
        self._thread.start()

    @staticmethod
    def _payload(event: dict[str, object]) -> dict[str, object]:
        code = event.get("event")
        if not isinstance(code, str) or code not in _ALLOWED_EVENTS:
            raise ValueError("unsupported operational alert event")
        context: dict[str, object] = {}
        filesystem = event.get("filesystem")
        if isinstance(filesystem, str) and filesystem and len(filesystem) <= 64:
            context["filesystem"] = filesystem
        for key in ("status", "previous_status"):
            value = event.get(key)
            if isinstance(value, str) and value in {
                "ok", "warning", "critical", "unavailable"
            }:
                context[key] = value
        free_percent = event.get("free_percent")
        if isinstance(free_percent, (int, float)) and not isinstance(free_percent, bool):
            if 0 <= float(free_percent) <= 100:
                context["free_percent"] = round(float(free_percent), 2)
        return {
            "event": code,
            "severity": _SEVERITY[code],
            "timestamp": datetime.now(UTC).isoformat(),
            "context": context,
        }

    def submit(self, event: dict[str, object]) -> bool:
        """Queue one redacted event; return False rather than blocking when full."""
        if self._closed:
            return False
        payload = self._payload(event)
        try:
            self._queue.put_nowait(payload)
        except queue.Full:
            _LOG.warning("Operational alert queue is full; event dropped")
            return False
        return True

    def _deliver(self, payload: dict[str, Any]) -> bool:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
        headers = {"Content-Type": "application/json"}
        if self._token is not None:
            headers["Authorization"] = f"Bearer {self._token}"
        request = Request(self._destination, data=body, headers=headers, method="POST")
        for attempt in range(self._retries + 1):
            try:
                with urlopen(request, timeout=self._timeout) as response:
                    if 200 <= response.status < 300:
                        return True
                    raise OSError("alert endpoint returned a non-success status")
            except (HTTPError, URLError, TimeoutError, OSError) as exc:
                if attempt >= self._retries:
                    _LOG.warning("Operational alert delivery failed (%s)", type(exc).__name__)
                    return False
                time.sleep(min(0.25 * (2**attempt), 1.0))
        return False

    def _run(self) -> None:
        while True:
            item = self._queue.get()
            try:
                if item is _STOP:
                    return
                if isinstance(item, dict):
                    self._deliver(item)
            finally:
                self._queue.task_done()

    def close(self, *, drain_timeout_seconds: float = 2.0) -> None:
        """Bound shutdown; undelivered events are retained only in memory and dropped."""
        if self._closed:
            return
        self._closed = True
        deadline = time.monotonic() + max(0.0, drain_timeout_seconds)
        while self._queue.unfinished_tasks and time.monotonic() < deadline:
            time.sleep(0.02)
        try:
            self._queue.put_nowait(_STOP)
        except queue.Full:
            _LOG.warning("Operational alert queue did not drain before shutdown")
            return
        self._thread.join(timeout=max(0.0, deadline - time.monotonic()))
        if self._thread.is_alive():
            _LOG.warning("Operational alert worker exceeded shutdown drain deadline")

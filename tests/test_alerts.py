from __future__ import annotations

import json
import ssl
import threading
from typing import Any
from urllib.request import HTTPSHandler

import pytest

from d2d.alerts import RedactedAlertDispatcher, build_alert_payload


class FakeResponse:
    status = 202

    def __enter__(self) -> FakeResponse:
        return self

    def __exit__(self, *args: object) -> None:
        return None


def test_alert_destination_requires_explicit_https_host_allowlist() -> None:
    with pytest.raises(ValueError, match="HTTPS"):
        RedactedAlertDispatcher(
            "http://alerts.example.test/hook",
            allowed_hosts=("alerts.example.test",),
        )
    with pytest.raises(ValueError, match="allowed hostname"):
        RedactedAlertDispatcher(
            "https://attacker.example.test/hook",
            allowed_hosts=("alerts.example.test",),
        )


def test_alert_payload_contains_only_allowlisted_redacted_fields() -> None:
    payload = build_alert_payload(
        {
            "event": "storage_pressure_critical",
            "filesystem": "evidence_journal",
            "status": "critical",
            "previous_status": "warning",
            "free_percent": 2.345,
            "path": "/private/customer/data",
            "query": "SELECT secret",
            "token": "do-not-send",
            "exception": "private error",
        }
    )
    assert payload["event"] == "storage_pressure_critical"
    assert payload["severity"] == "critical"
    context = payload["context"]
    assert context == {
        "filesystem": "evidence_journal",
        "status": "critical",
        "previous_status": "warning",
        "free_percent": 2.35,
    }
    assert "path" not in json.dumps(payload)
    assert "SELECT secret" not in json.dumps(payload)
    assert "do-not-send" not in json.dumps(payload)


def test_alert_payload_rejects_unknown_event() -> None:
    with pytest.raises(ValueError, match="unsupported"):
        build_alert_payload({"event": "arbitrary_user_supplied_event"})


def test_alert_delivery_uses_tls_destination_and_bearer_header(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from d2d import alerts

    captured: dict[str, Any] = {}

    class FakeOpener:
        def open(self, request: Any, *, timeout: float) -> FakeResponse:
            captured["url"] = request.full_url
            captured["authorization"] = request.get_header("Authorization")
            captured["timeout"] = timeout
            captured["body"] = json.loads(request.data)
            return FakeResponse()

    def fake_build_opener(*handlers: Any) -> FakeOpener:
        return FakeOpener()

    monkeypatch.setattr(alerts, "build_opener", fake_build_opener)
    dispatcher = RedactedAlertDispatcher(
        "https://alerts.example.test/hook",
        allowed_hosts=("alerts.example.test",),
        bearer_token="x" * 32,
    )
    try:
        assert dispatcher.submit(
            {"event": "storage_pressure_warning", "filesystem": "catalog", "status": "warning"}
        )
        assert dispatcher.wait_for_idle()
    finally:
        dispatcher.close()
    assert captured["url"] == "https://alerts.example.test/hook"
    assert captured["authorization"] == "Bearer " + "x" * 32
    assert captured["timeout"] == 3.0
    assert captured["body"]["event"] == "storage_pressure_warning"
    assert captured["body"]["context"] == {"filesystem": "catalog", "status": "warning"}


def test_alert_configuration_bounds_timeout_retries_and_queue() -> None:
    with pytest.raises(ValueError, match="timeout"):
        RedactedAlertDispatcher(
            "https://alerts.example.test/hook",
            allowed_hosts=("alerts.example.test",),
            timeout_seconds=30,
        )
    with pytest.raises(ValueError, match="timeout"):
        RedactedAlertDispatcher(
            "https://alerts.example.test/hook",
            allowed_hosts=("alerts.example.test",),
            timeout_seconds=float("nan"),
        )
    with pytest.raises(ValueError, match="retries"):
        RedactedAlertDispatcher(
            "https://alerts.example.test/hook",
            allowed_hosts=("alerts.example.test",),
            retries=4,
        )
    with pytest.raises(ValueError, match="queue"):
        RedactedAlertDispatcher(
            "https://alerts.example.test/hook",
            allowed_hosts=("alerts.example.test",),
            queue_size=0,
        )
    with pytest.raises(ValueError, match="deduplication window"):
        RedactedAlertDispatcher(
            "https://alerts.example.test/hook",
            allowed_hosts=("alerts.example.test",),
            deduplication_window_seconds=float("inf"),
        )
    with pytest.raises(ValueError, match="deduplication cache"):
        RedactedAlertDispatcher(
            "https://alerts.example.test/hook",
            allowed_hosts=("alerts.example.test",),
            deduplication_cache_size=0,
        )


def test_redirect_handler_refuses_redirects() -> None:
    from urllib.request import Request

    from d2d.alerts import NoRedirectHandler

    handler = NoRedirectHandler()
    assert handler.redirect_request(
        Request("https://alerts.example.test/"),
        object(),
        302,
        "Found",
        {},
        "https://evil.example/",
    ) is None



def test_journal_alerts_include_actionable_status_and_logical_name() -> None:
    payload = build_alert_payload(
        {
            "event": "journal_storage_full",
            "journal": "decision_trace_journal",
            "status": "storage_full",
            "previous_status": "ok",
            "path": "/private/operator/trace.sqlite",
        }
    )
    assert payload["severity"] == "critical"
    assert payload["context"] == {
        "journal": "decision_trace_journal",
        "status": "storage_full",
        "previous_status": "ok",
    }
    assert len(json.dumps(payload).encode("utf-8")) <= 4096
    assert "/private/operator/trace.sqlite" not in json.dumps(payload)


def test_alert_opener_explicitly_requires_verified_tls() -> None:
    dispatcher = RedactedAlertDispatcher(
        "https://alerts.example.test/hook",
        allowed_hosts=("alerts.example.test",),
    )
    try:
        handler = next(
            item for item in dispatcher._opener.handlers
            if isinstance(item, HTTPSHandler)
        )
        assert handler._context.verify_mode == ssl.CERT_REQUIRED
        assert handler._context.check_hostname
    finally:
        dispatcher.close()


def test_alert_delivery_retries_with_bounded_attempt_count(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from d2d import alerts

    attempts = 0

    class RetryOpener:
        def open(self, _request: Any, *, timeout: float) -> FakeResponse:
            nonlocal attempts
            attempts += 1
            if attempts < 3:
                raise OSError("private destination failure")
            return FakeResponse()

    monkeypatch.setattr(alerts, "build_opener", lambda *_handlers: RetryOpener())
    monkeypatch.setattr(alerts.time, "sleep", lambda _seconds: None)
    dispatcher = RedactedAlertDispatcher(
        "https://alerts.example.test/hook",
        allowed_hosts=("alerts.example.test",),
        retries=2,
    )
    try:
        assert dispatcher._deliver(
            build_alert_payload(
                {"event": "storage_pressure_warning", "filesystem": "catalog"}
            )
        )
    finally:
        dispatcher.close()
    assert attempts == 3


def test_alert_dispatcher_deduplicates_repeated_state_transitions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    delivered: list[dict[str, object]] = []
    dispatcher = RedactedAlertDispatcher(
        "https://alerts.example.test/hook",
        allowed_hosts=("alerts.example.test",),
        retries=0,
        deduplication_window_seconds=30,
    )
    monkeypatch.setattr(
        dispatcher, "_deliver", lambda payload: delivered.append(payload) is None
    )
    try:
        event = {
            "event": "storage_pressure_warning",
            "filesystem": "catalog",
            "status": "warning",
        }
        assert dispatcher.submit(event)
        assert dispatcher.wait_for_idle()
        assert not dispatcher.submit(event)
        assert dispatcher.submit(
            {
                "event": "storage_pressure_critical",
                "filesystem": "catalog",
                "status": "critical",
            }
        )
        assert dispatcher.wait_for_idle()
    finally:
        dispatcher.close()
    assert [item["event"] for item in delivered] == [
        "storage_pressure_warning",
        "storage_pressure_critical",
    ]


def test_alert_queue_saturation_is_nonblocking_and_does_not_poison_deduplication(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entered = threading.Event()
    release = threading.Event()
    delivered: list[str] = []
    dispatcher = RedactedAlertDispatcher(
        "https://alerts.example.test/hook",
        allowed_hosts=("alerts.example.test",),
        retries=0,
        queue_size=1,
    )

    def blocked_delivery(payload: dict[str, object]) -> bool:
        entered.set()
        release.wait(timeout=2)
        context = payload.get("context")
        if isinstance(context, dict):
            delivered.append(str(context.get("filesystem", "missing")))
        else:
            delivered.append("missing")
        return True

    monkeypatch.setattr(dispatcher, "_deliver", blocked_delivery)
    caplog.set_level("WARNING", logger="d2d.alerts")
    try:
        assert dispatcher.submit(
            {"event": "storage_pressure_warning", "filesystem": "first"}
        )
        assert entered.wait(timeout=1)
        assert dispatcher.submit(
            {"event": "storage_pressure_warning", "filesystem": "second"}
        )
        assert not dispatcher.submit(
            {"event": "storage_pressure_warning", "filesystem": "third"}
        )
        assert "queue is full" in caplog.text
        release.set()
        assert dispatcher.wait_for_idle(timeout_seconds=2)
        assert dispatcher.submit(
            {"event": "storage_pressure_warning", "filesystem": "third"}
        )
        assert dispatcher.wait_for_idle(timeout_seconds=2)
    finally:
        release.set()
        dispatcher.close()
    assert delivered == ["first", "second", "third"]


def test_alert_shutdown_bounds_drain_and_reports_worker_overrun(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entered = threading.Event()
    release = threading.Event()
    dispatcher = RedactedAlertDispatcher(
        "https://alerts.example.test/hook",
        allowed_hosts=("alerts.example.test",),
        retries=0,
        queue_size=2,
    )

    def blocked_delivery(_payload: dict[str, object]) -> bool:
        entered.set()
        release.wait(timeout=2)
        return True

    monkeypatch.setattr(dispatcher, "_deliver", blocked_delivery)
    caplog.set_level("WARNING", logger="d2d.alerts")
    assert dispatcher.submit(
        {"event": "storage_pressure_warning", "filesystem": "first"}
    )
    assert entered.wait(timeout=1)
    assert dispatcher.submit(
        {"event": "storage_pressure_warning", "filesystem": "second"}
    )

    dispatcher.close(drain_timeout_seconds=0)
    assert "queue did not drain" in caplog.text
    assert "worker exceeded shutdown drain deadline" in caplog.text
    assert not dispatcher.submit(
        {"event": "storage_pressure_warning", "filesystem": "third"}
    )

    release.set()
    dispatcher._thread.join(timeout=1)
    assert not dispatcher._thread.is_alive()

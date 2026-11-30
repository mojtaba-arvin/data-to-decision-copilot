from __future__ import annotations

import json
from typing import Any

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
        RedactedAlertDispatcher._payload({"event": "arbitrary_user_supplied_event"})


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

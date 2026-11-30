from __future__ import annotations

import json
from typing import Any

import pytest

from d2d.diagnostics import StoragePressureMonitor


def report(status: str, free_percent: float | None = None) -> dict[str, Any]:
    filesystem: dict[str, Any] = {"name": "evidence_journal", "status": status}
    if free_percent is not None:
        filesystem["free_percent"] = free_percent
    filesystem["path"] = "/private/operator/path"
    return {"status": status, "filesystems": [filesystem]}


def test_storage_monitor_emits_warning_once_and_uses_recovery_hysteresis() -> None:
    monitor = StoragePressureMonitor(
        warning_free_percent=15.0,
        critical_free_percent=5.0,
        recovery_margin_percent=2.0,
    )

    first = monitor.observe(report("warning", 10.0))
    assert first == [{
        "event": "storage_pressure_warning",
        "filesystem": "evidence_journal",
        "status": "warning",
        "free_percent": 10.0,
    }]
    assert monitor.observe(report("ok", 16.0)) == []
    recovered = monitor.observe(report("ok", 18.0))
    assert recovered[0]["event"] == "storage_pressure_recovered"
    assert recovered[0]["previous_status"] == "warning"


def test_storage_monitor_escalates_and_recovers_critical_pressure() -> None:
    monitor = StoragePressureMonitor()
    assert monitor.observe(report("critical", 4.0))[0]["status"] == "critical"
    assert monitor.observe(report("warning", 6.0)) == []
    warning = monitor.observe(report("warning", 8.0))
    assert warning[0]["status"] == "warning"
    assert warning[0]["previous_status"] == "critical"
    assert monitor.observe(report("ok", 18.0))[0]["event"] == "storage_pressure_recovered"


def test_storage_monitor_reports_unavailable_and_recovery() -> None:
    monitor = StoragePressureMonitor()
    unavailable = monitor.observe(report("unavailable"))
    assert unavailable[0]["event"] == "storage_probe_unavailable"
    recovered = monitor.observe(report("ok", 80.0))
    assert recovered[0]["event"] == "storage_pressure_recovered"


def test_storage_monitor_does_not_expose_filesystem_paths() -> None:
    monitor = StoragePressureMonitor()
    event = monitor.observe(report("critical", 1.0))[0]
    assert "/private/operator/path" not in json.dumps(event)


@pytest.mark.parametrize(
    ("warning", "critical", "margin"),
    [(5.0, 5.0, 2.0), (10.0, 15.0, 2.0), (15.0, 5.0, -1.0), (99.0, 5.0, 2.0)],
)
def test_storage_monitor_rejects_invalid_thresholds(
    warning: float, critical: float, margin: float
) -> None:
    with pytest.raises(ValueError):
        StoragePressureMonitor(
            warning_free_percent=warning,
            critical_free_percent=critical,
            recovery_margin_percent=margin,
        )


def test_doctor_watch_emits_transition_events_and_stops_cleanly(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import d2d.cli

    samples = iter([
        {"status": "warning", "filesystems": [
            {"name": "evidence_journal", "status": "warning", "free_percent": 10.0}
        ]},
    ])

    def fake_inspect_storage(*_args: object, **_kwargs: object) -> dict[str, Any]:
        return next(samples)

    monkeypatch.setattr(d2d.cli, "inspect_storage", fake_inspect_storage)

    def stop_watch(_interval: float) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(d2d.cli.time, "sleep", stop_watch)
    assert d2d.cli.main(["doctor", "--watch", "--interval-seconds", "1"]) == 0
    output = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert output[0]["event"] == "storage_monitor_started"
    assert output[1]["event"] == "storage_pressure_warning"
    assert output[-1]["event"] == "storage_monitor_stopped"


def test_storage_monitor_treats_unknown_probe_status_as_unavailable() -> None:
    monitor = StoragePressureMonitor()
    events = monitor.observe(report("unexpected_state"))
    assert events[0]["event"] == "storage_probe_unavailable"


@pytest.mark.parametrize("interval", ["nan", "inf", "0"])
def test_doctor_watch_rejects_non_finite_or_non_positive_interval(interval: str) -> None:
    from d2d.cli import main

    with pytest.raises(ValueError, match="finite value greater than zero"):
        main(["doctor", "--watch", "--interval-seconds", interval])


def test_storage_monitor_uses_measured_capacity_not_untrusted_status() -> None:
    monitor = StoragePressureMonitor()
    sample = report("ok", 1.0)
    events = monitor.observe(sample)
    assert events[0]["status"] == "critical"

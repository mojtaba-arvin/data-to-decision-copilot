from __future__ import annotations

import json
from typing import Any, cast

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
    def fake_inspect_journal_integrity(_paths: object) -> dict[str, object]:
        return {
            "status": "ok",
            "journals": [
                {"journal": name, "status": "ok"}
                for name in ("evidence_journal", "decision_trace_journal", "query_history")
            ],
        }

    monkeypatch.setattr(
        d2d.cli, "inspect_journal_integrity", fake_inspect_journal_integrity
    )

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

def test_journal_integrity_probe_is_read_only_and_reports_valid_stores(tmp_path: Any) -> None:
    import sqlite3

    from d2d.diagnostics import inspect_journal_integrity

    evidence = tmp_path / "evidence.sqlite"
    trace = tmp_path / "trace.sqlite"
    history = tmp_path / "history.sqlite"
    for path, table in (
        (evidence, "evidence_journal"),
        (trace, "decision_trace_journal"),
        (history, "query_history"),
    ):
        with sqlite3.connect(path) as connection:
            connection.execute(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY)")
    before = {path: path.read_bytes() for path in (evidence, trace, history)}
    report = inspect_journal_integrity({
        "evidence_journal": evidence,
        "decision_trace_journal": trace,
        "query_history": history,
    })
    assert report["status"] == "ok"
    journals = cast(list[dict[str, object]], report["journals"])
    assert all(item["status"] == "ok" for item in journals)
    assert {path: path.read_bytes() for path in before} == before


def test_journal_integrity_probe_classifies_corruption_without_leaking_paths(tmp_path: Any) -> None:
    from d2d.diagnostics import inspect_journal_integrity

    corrupt = tmp_path / "private-path" / "corrupt.sqlite"
    corrupt.parent.mkdir()
    corrupt.write_bytes(b"not a sqlite database")
    report = inspect_journal_integrity({"evidence_journal": corrupt})
    assert report["status"] == "integrity_failure"
    assert report["journals"] == [{
        "journal": "evidence_journal",
        "status": "integrity_failure",
    }]
    assert str(corrupt) not in str(report)


def test_journal_integrity_monitor_emits_only_state_transitions() -> None:
    from d2d.diagnostics import JournalIntegrityMonitor

    monitor = JournalIntegrityMonitor()
    sample = {"journals": [{"journal": "evidence_journal", "status": "transient_busy"}]}
    first = monitor.observe(sample)
    assert first[0]["event"] == "journal_storage_busy"
    assert monitor.observe(sample) == []
    recovered = monitor.observe({
        "journals": [{"journal": "evidence_journal", "status": "ok"}]
    })
    assert recovered[0]["event"] == "journal_probe_recovered"


def test_doctor_watch_rejects_invalid_integrity_interval() -> None:
    from d2d.cli import main

    with pytest.raises(ValueError, match="journal integrity interval"):
        main(["doctor", "--watch", "--integrity-interval-seconds", "0"])


def test_journal_error_classifier_separates_busy_and_storage_full() -> None:
    import sqlite3

    from d2d.diagnostics import classify_journal_error

    assert classify_journal_error(sqlite3.OperationalError("database is locked")) == "transient_busy"
    assert classify_journal_error(sqlite3.OperationalError("database is busy")) == "transient_busy"
    assert classify_journal_error(OSError(28, "No space left on device")) == "storage_full"
    assert (
        classify_journal_error(
            sqlite3.DatabaseError("database disk image is malformed")
        )
        == "integrity_failure"
    )

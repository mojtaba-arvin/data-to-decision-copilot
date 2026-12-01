from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

import pytest

from d2d.core.decision_trace_store import SQLiteDecisionTraceStore
from d2d.core.evidence_store import SQLiteEvidenceStore
from d2d.operational_events import (
    WorkerEventMonitor,
    close_worker_event_log,
    configure_worker_event_log,
    emit_subsystem_event,
    validate_worker_event_log_path,
)


def _line(event: dict[str, object]) -> bytes:
    return (json.dumps(event, separators=(",", ":")) + "\n").encode("utf-8")


def test_configure_worker_event_log_creates_owner_only_rotating_jsonl(
    tmp_path: Path,
) -> None:
    path = tmp_path / "events.jsonl"
    logger = logging.getLogger("d2d.worker")
    previous_level = logger.level
    try:
        assert configure_worker_event_log(path) == path.resolve()
        logger.info(json.dumps({
            "event": "query_worker_timeout",
            "duration_seconds": 2.5,
            "timeout_seconds": 2.0,
        }))
        for handler in logger.handlers:
            handler.flush()
        assert path.is_file()
        assert json.loads(path.read_text(encoding="utf-8"))["event"] == "query_worker_timeout"
        if os.name == "posix":
            assert path.stat().st_mode & 0o777 == 0o600
    finally:
        close_worker_event_log()
        logger.setLevel(previous_level)


def test_worker_event_monitor_tails_only_allowlisted_failure_fields(
    tmp_path: Path,
) -> None:
    path = tmp_path / "events.jsonl"
    path.write_bytes(_line({"event": "query_worker_started"}))
    monitor = WorkerEventMonitor(path)
    try:
        with path.open("ab") as stream:
            stream.write(_line({
                "event": "query_worker_timeout",
                "duration_seconds": 3.12549,
                "timeout_seconds": 3.0,
                "sql": "SELECT private_customer_data",
                "catalog_path": "/private/customer/catalog.duckdb",
                "stderr": "bearer-secret",
            }))
            stream.write(_line({
                "event": "query_worker_finished",
                "outcome": "success",
            }))
            stream.write(_line({
                "event": "query_worker_failed",
                "failure": "malformed_response",
                "error_type": "JSONDecodeError",
                "response_bytes": 128,
                "stderr_bytes": 32,
                "raw_message": "private",
            }))
        before = path.read_bytes()
        events = monitor.poll()
        assert monitor.poll() == []
        after = path.read_bytes()
    finally:
        monitor.close()

    assert before == after
    assert events == [
        {
            "event": "query_worker_timeout",
            "duration_seconds": 3.125,
            "timeout_seconds": 3.0,
        },
        {
            "event": "query_worker_failed",
            "failure": "malformed_response",
            "error_type": "JSONDecodeError",
            "response_bytes": 128,
            "stderr_bytes": 32,
        },
    ]



def test_worker_event_monitor_reads_first_file_created_after_start(
    tmp_path: Path,
) -> None:
    path = tmp_path / "events.jsonl"
    monitor = WorkerEventMonitor(path)
    try:
        path.write_bytes(_line({
            "event": "query_worker_start_failed",
            "error_type": "FileNotFoundError",
        }))
        events = monitor.poll()
    finally:
        monitor.close()
    assert events == [
        {"event": "query_worker_start_failed", "error_type": "FileNotFoundError"}
    ]


def test_worker_event_monitor_reads_old_tail_and_new_file_after_rotation(
    tmp_path: Path,
) -> None:
    path = tmp_path / "events.jsonl"
    rotated = tmp_path / "events.jsonl.1"
    path.write_bytes(_line({"event": "query_worker_started"}))
    monitor = WorkerEventMonitor(path)
    try:
        with path.open("ab") as stream:
            stream.write(_line({
                "event": "query_worker_failed",
                "failure": "response_limit_exceeded",
                "response_bytes": 1000,
            }))
        path.replace(rotated)
        path.write_bytes(_line({
            "event": "query_worker_start_failed",
            "error_type": "PermissionError",
        }))
        events = monitor.poll()
    finally:
        monitor.close()

    assert [event["event"] for event in events] == [
        "query_worker_failed",
        "query_worker_start_failed",
    ]


def test_worker_event_monitor_skips_oversized_and_malformed_lines(
    tmp_path: Path,
) -> None:
    path = tmp_path / "events.jsonl"
    path.touch()
    monitor = WorkerEventMonitor(path)
    try:
        with path.open("ab") as stream:
            stream.write(_line({
                "event": "query_worker_failed",
                "raw": "x" * 5000,
            }))
            stream.write(b"not-json\n")
            stream.write(_line({"event": "query_worker_timeout", "timeout_seconds": 2.0}))
        events = monitor.poll()
    finally:
        monitor.close()
    assert events == [{"event": "query_worker_timeout", "timeout_seconds": 2.0}]


@pytest.mark.skipif(os.name != "posix", reason="symlink behavior is platform-dependent")
def test_worker_event_log_rejects_symbolic_links(tmp_path: Path) -> None:
    target = tmp_path / "target.jsonl"
    target.touch()
    link = tmp_path / "events.jsonl"
    link.symlink_to(target)

    with pytest.raises(ValueError, match="symbolic link"):
        configure_worker_event_log(link)
    with pytest.raises(ValueError, match="symbolic link"):
        WorkerEventMonitor(link)


def test_doctor_watch_reads_worker_failures_without_leaking_raw_fields(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    import d2d.cli

    event_log = tmp_path / "worker-events.jsonl"
    evidence_db = tmp_path / "evidence.sqlite"
    trace_db = tmp_path / "traces.sqlite"
    SQLiteEvidenceStore(evidence_db)
    SQLiteDecisionTraceStore(trace_db)
    wrote_event = False

    def fake_inspect_storage(*_args: object, **_kwargs: object) -> dict[str, Any]:
        nonlocal wrote_event
        if not wrote_event:
            event_log.write_bytes(_line({
                "event": "query_worker_timeout",
                "timeout_seconds": 3.0,
                "duration_seconds": 3.0,
                "sql": "SELECT customer_secret",
                "catalog_path": "/private/customer/catalog.duckdb",
            }))
            wrote_event = True
        return {
            "status": "ok",
            "filesystems": [
                {"name": "catalog", "status": "ok", "free_percent": 90.0}
            ],
        }

    def fake_integrity(_paths: object) -> dict[str, object]:
        return {
            "status": "ok",
            "journals": [
                {"journal": name, "status": "ok"}
                for name in (
                    "evidence_journal",
                    "decision_trace_journal",
                    "query_history",
                )
            ],
        }

    def stop_watch(_interval: float) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(d2d.cli, "inspect_storage", fake_inspect_storage)
    monkeypatch.setattr(d2d.cli, "inspect_journal_integrity", fake_integrity)
    monkeypatch.setattr(d2d.cli.time, "sleep", stop_watch)

    assert d2d.cli.main([
        "doctor",
        "--watch",
        "--interval-seconds",
        "1",
        "--evidence-db",
        str(evidence_db),
        "--trace-db",
        str(trace_db),
        "--worker-event-log",
        str(event_log),
        "--worker-event-interval-seconds",
        "0.1",
    ]) == 0
    output = capsys.readouterr().out
    assert '"event":"query_worker_timeout"' in output
    assert "customer_secret" not in output
    assert "/private/customer" not in output



def test_worker_event_log_rejects_runtime_path_aliases(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    path.touch()
    with pytest.raises(ValueError, match="separate from runtime data paths"):
        validate_worker_event_log_path(path, protected_paths=[path])

    alias = tmp_path / "alias.jsonl"
    path.write_bytes(_line({"event": "query_worker_timeout"}))
    os.link(path, alias)
    with pytest.raises(ValueError, match="hard-link alias"):
        validate_worker_event_log_path(alias, protected_paths=[path])


def test_worker_event_log_rejects_existing_non_event_file(tmp_path: Path) -> None:
    path = tmp_path / "not-a-log"
    path.write_text("arbitrary content", encoding="utf-8")
    with pytest.raises(ValueError, match="valid JSONL event file"):
        configure_worker_event_log(path)


def test_subsystem_event_monitor_emits_versioned_redacted_provider_failure(
    tmp_path: Path,
) -> None:
    path = tmp_path / "events.jsonl"
    logger = logging.getLogger("d2d.worker")
    configure_worker_event_log(path)
    monitor = WorkerEventMonitor(path)
    try:
        emit_subsystem_event(
            "provider_unavailable",
            component="ollama_provider",
            error=OSError("private endpoint /home/customer/token=secret"),
        )
        for handler in logger.handlers:
            handler.flush()
        events = monitor.poll()
        raw = path.read_text(encoding="utf-8")
    finally:
        monitor.close()
        close_worker_event_log()

    assert len(events) == 1
    assert events[0]["event"] == "provider_unavailable"
    assert events[0]["component"] == "ollama_provider"
    assert events[0]["error_type"] == "OSError"
    assert events[0]["severity"] == "warning"
    assert isinstance(events[0]["timestamp"], str)
    assert "private endpoint" not in raw
    assert "/home/customer" not in raw
    assert "token=secret" not in raw
    record = json.loads(raw)
    assert record["schema_version"] == 1
    assert record["event"] == "provider_unavailable"
    assert record["timestamp"]


def test_ollama_provider_failure_is_reported_without_url_or_error_text(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from urllib.error import URLError
    from urllib.request import Request

    from d2d.core.model_planning import StructuredGenerationRequest
    from d2d.core.ollama_provider import OllamaProviderError, OllamaStructuredPlanProvider

    path = tmp_path / "events.jsonl"
    configure_worker_event_log(path)
    monitor = WorkerEventMonitor(path)

    def offline(_request: Request, timeout: float) -> None:
        raise URLError("https://private.example/token=secret")

    monkeypatch.setattr("d2d.core.ollama_provider.urlopen", offline)
    provider = OllamaStructuredPlanProvider(model="qwen3:8b")
    request = StructuredGenerationRequest(
        system_prompt="Return JSON only.",
        user_prompt="Count rows.",
        response_schema={"type": "object"},
        max_output_bytes=4096,
    )
    try:
        with pytest.raises(OllamaProviderError):
            provider.generate(request)
        for handler in logging.getLogger("d2d.worker").handlers:
            handler.flush()
        events = monitor.poll()
        raw = path.read_text(encoding="utf-8")
    finally:
        monitor.close()
        close_worker_event_log()

    assert len(events) == 1
    assert events[0]["event"] == "provider_unavailable"
    assert events[0]["component"] == "ollama_provider"
    assert events[0]["severity"] == "warning"
    assert "private.example" not in raw
    assert "token=secret" not in raw


def test_catalog_open_failure_is_reported_without_database_path(tmp_path: Path) -> None:
    from d2d.connectors.duckdb import DuckDBConnector, DuckDBConnectorError

    path = tmp_path / "missing-parent" / "private-customer-catalog.duckdb"
    event_path = tmp_path / "events.jsonl"
    configure_worker_event_log(event_path)
    monitor = WorkerEventMonitor(event_path)
    try:
        with pytest.raises(DuckDBConnectorError):
            DuckDBConnector(path).open()
        for handler in logging.getLogger("d2d.worker").handlers:
            handler.flush()
        events = monitor.poll()
        raw = event_path.read_text(encoding="utf-8")
    finally:
        monitor.close()
        close_worker_event_log()

    assert len(events) == 1
    assert events[0]["event"] == "catalog_open_failed"
    assert events[0]["component"] == "duckdb_catalog"
    assert events[0]["severity"] == "critical"
    assert str(path) not in raw


@pytest.mark.parametrize(
    ("failure", "response_body", "expected_event"),
    [
        (TimeoutError("private timeout detail"), None, "provider_timeout"),
        (None, b"not-json private-response", "provider_malformed_response"),
    ],
)
def test_ollama_timeout_and_malformed_response_emit_failure_events(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    failure: TimeoutError | None,
    response_body: bytes | None,
    expected_event: str,
) -> None:
    from urllib.request import Request

    from d2d.core.model_planning import StructuredGenerationRequest
    from d2d.core.ollama_provider import OllamaProviderError, OllamaStructuredPlanProvider

    class FakeResponse:
        def __enter__(self) -> FakeResponse:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def read(self, _size: int = -1) -> bytes:
            return response_body or b""

    def fake_urlopen(_request: Request, timeout: float) -> FakeResponse:
        if failure is not None:
            raise failure
        return FakeResponse()

    event_path = tmp_path / "events.jsonl"
    configure_worker_event_log(event_path)
    monitor = WorkerEventMonitor(event_path)
    monkeypatch.setattr("d2d.core.ollama_provider.urlopen", fake_urlopen)
    provider = OllamaStructuredPlanProvider(model="qwen3:8b")
    request = StructuredGenerationRequest(
        system_prompt="Return JSON only.",
        user_prompt="Count rows.",
        response_schema={"type": "object"},
        max_output_bytes=4096,
    )
    try:
        with pytest.raises(OllamaProviderError):
            provider.generate(request)
        for handler in logging.getLogger("d2d.worker").handlers:
            handler.flush()
        events = monitor.poll()
        raw = event_path.read_text(encoding="utf-8")
    finally:
        monitor.close()
        close_worker_event_log()

    assert len(events) == 1
    assert events[0]["event"] == expected_event
    assert events[0]["component"] == "ollama_provider"
    assert events[0]["severity"] == (
        "warning" if expected_event == "provider_timeout" else "critical"
    )
    assert "private timeout detail" not in raw
    assert "private-response" not in raw


def test_subsystem_monitor_rejects_unknown_schema_component_and_timestamp(
    tmp_path: Path,
) -> None:
    path = tmp_path / "events.jsonl"
    monitor = WorkerEventMonitor(path)
    invalid: list[dict[str, object]] = [
        {
            "event": "provider_unavailable",
            "schema_version": 2,
            "timestamp": "2026-11-30T00:00:00+00:00",
            "component": "ollama_provider",
        },
        {
            "event": "provider_unavailable",
            "schema_version": 1,
            "timestamp": "2026-11-30T00:00:00+00:00",
            "component": "unrecognized_component",
        },
        {
            "event": "provider_unavailable",
            "schema_version": 1,
            "timestamp": "2026-11-30T00:00:00",
            "component": "ollama_provider",
        },
    ]
    try:
        path.write_bytes(b"".join(_line(event) for event in invalid))
        before = path.read_bytes()
        assert monitor.poll() == []
        assert path.read_bytes() == before
    finally:
        monitor.close()



def test_supervisor_events_are_normalized_and_redacted(tmp_path: Path) -> None:
    from d2d.operational_events import emit_supervisor_event

    path = tmp_path / "events.jsonl"
    configure_worker_event_log(path)
    monitor = WorkerEventMonitor(path)
    try:
        emit_supervisor_event(
            "shutdown_forced_termination",
            signal_name="SIGTERM",
            child_exit_code=-9,
            supervisor_exit_code=124,
            shutdown_timeout_seconds=20.0,
        )
        for handler in logging.getLogger("d2d.worker").handlers:
            handler.flush()
        events = monitor.poll()
        raw = path.read_text(encoding="utf-8")
    finally:
        monitor.close()
        close_worker_event_log()

    assert len(events) == 1
    assert events[0]["event"] == "shutdown_forced_termination"
    assert events[0]["component"] == "runtime_supervisor"
    assert events[0]["severity"] == "critical"
    assert events[0]["signal"] == "SIGTERM"
    assert events[0]["child_exit_code"] == -9
    assert events[0]["supervisor_exit_code"] == 124
    assert events[0]["shutdown_timeout_seconds"] == 20.0
    assert "private" not in raw

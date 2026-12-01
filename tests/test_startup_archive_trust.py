from __future__ import annotations

import hashlib
import os
import socket
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import duckdb
import pytest

import d2d.application as application
import d2d.cli as cli
from d2d.core.decision_trace_store import SQLiteDecisionTraceStore
from d2d.core.evidence import create_execution_evidence
from d2d.core.evidence_store import SQLiteEvidenceStore
from d2d.core.journal_quiescence import canonical_json
from d2d.core.journal_rotation import RotationIntentLog
from d2d.core.journal_rotation_coordinator import (
    load_verified_trusted_checkpoints,
    rotate_paired_journals,
)
from d2d.core.sql_executor import QueryResult


def _maintenance_ack(
    directory: Path,
    *,
    evidence: Path,
    traces: Path,
    now: datetime,
) -> Path:
    document: dict[str, object] = {
        "format_version": 1,
        "host_id": socket.gethostname(),
        "operator": "operator@example.invalid",
        "maintenance_ticket": "CHG-STARTUP-TRUST-001",
        "issued_at_utc": (now - timedelta(minutes=1))
        .isoformat()
        .replace("+00:00", "Z"),
        "expires_at_utc": (now + timedelta(hours=2)).isoformat().replace("+00:00", "Z"),
        "evidence_database": str(evidence.resolve()),
        "trace_database": str(traces.resolve()),
        "known_d2d_writers_stopped": True,
        "external_sqlite_writers_stopped": True,
        "automatic_restart_disabled": True,
    }
    path = directory / "maintenance-ack.json"
    path.write_bytes(canonical_json(document) + b"\n")
    if os.name != "nt":
        path.chmod(0o600)
    return path


def _rotated_runtime(directory: Path) -> tuple[Path, Path, Path, Path, Path]:
    catalog = directory / "analytics.duckdb"
    connection = duckdb.connect(str(catalog))
    connection.execute("CREATE TABLE orders (id INTEGER, amount DOUBLE)")
    connection.execute("INSERT INTO orders VALUES (1, 12.5)")
    connection.close()

    evidence = directory / "evidence.sqlite"
    traces = directory / "traces.sqlite"
    evidence_store = SQLiteEvidenceStore(evidence)
    evidence_store.append(
        create_execution_evidence(
            sql="SELECT COUNT(*) AS order_count FROM orders",
            dialect="duckdb",
            result=QueryResult(
                columns=("order_count",),
                rows=((1,),),
                captured_rows=1,
                output_bytes=8,
                truncated=False,
            ),
            source_id="analytics-catalog",
            schema_fingerprint="a" * 64,
            execution_ms=1.0,
            data_version="snapshot-1",
        )
    )
    SQLiteDecisionTraceStore(traces)
    now = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
    acknowledgement = _maintenance_ack(
        directory, evidence=evidence, traces=traces, now=now
    )
    archive = directory / "journal-archive"
    rotate_paired_journals(
        evidence,
        traces,
        archive,
        acknowledgement,
        now=now,
        process_provider=lambda: [],
    )
    return catalog, evidence, traces, archive, acknowledgement


def test_build_service_requires_archive_for_non_genesis_checkpoints(
    tmp_path: Path,
) -> None:
    catalog, evidence, traces, _archive, _ack = _rotated_runtime(tmp_path)

    with pytest.raises(RuntimeError, match="non-genesis active checkpoints"):
        application.build_service(
            catalog_path=str(catalog),
            evidence_path=str(evidence),
            history_path=str(tmp_path / "history.sqlite"),
            trace_path=str(traces),
        )



def test_build_service_rejects_one_sided_journal_pair_without_bootstrapping_peer(
    tmp_path: Path,
) -> None:
    catalog = tmp_path / "analytics.duckdb"
    connection = duckdb.connect(str(catalog))
    connection.execute("CREATE TABLE orders (id INTEGER)")
    connection.close()
    evidence = tmp_path / "evidence.sqlite"
    traces = tmp_path / "traces.sqlite"
    SQLiteEvidenceStore(evidence)

    with pytest.raises(RuntimeError, match="refusing one-sided bootstrap"):
        application.build_service(
            catalog_path=str(catalog),
            evidence_path=str(evidence),
            history_path=str(tmp_path / "history.sqlite"),
            trace_path=str(traces),
        )

    assert evidence.is_file()
    assert not traces.exists()

def test_build_service_passes_verified_archive_checkpoints_to_both_stores(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    catalog, evidence, traces, archive, _ack = _rotated_runtime(tmp_path)
    expected_evidence, expected_trace = load_verified_trusted_checkpoints(
        evidence, traces, archive
    )
    evidence_checkpoints: list[tuple[int, str] | None] = []
    trace_checkpoints: list[tuple[int, str] | None] = []
    original_evidence_store = application.SQLiteEvidenceStore
    original_trace_store = application.SQLiteDecisionTraceStore

    def capture_evidence_store(*args: Any, **kwargs: Any) -> SQLiteEvidenceStore:
        evidence_checkpoints.append(kwargs.get("trusted_checkpoint"))
        return original_evidence_store(*args, **kwargs)

    def capture_trace_store(*args: Any, **kwargs: Any) -> SQLiteDecisionTraceStore:
        trace_checkpoints.append(kwargs.get("trusted_checkpoint"))
        return original_trace_store(*args, **kwargs)

    monkeypatch.setattr(application, "SQLiteEvidenceStore", capture_evidence_store)
    monkeypatch.setattr(application, "SQLiteDecisionTraceStore", capture_trace_store)

    service = application.build_service(
        catalog_path=str(catalog),
        evidence_path=str(evidence),
        history_path=str(tmp_path / "history.sqlite"),
        trace_path=str(traces),
        journal_archive_dir=archive,
    )
    try:
        assert evidence_checkpoints[-1] == expected_evidence
        assert trace_checkpoints[-1] == expected_trace
    finally:
        service.close()


def test_build_service_fails_closed_on_tampered_archive_segment(
    tmp_path: Path,
) -> None:
    catalog, evidence, traces, archive, _ack = _rotated_runtime(tmp_path)
    segment = next(archive.rglob("evidence-segment.sqlite"))
    damaged = bytearray(segment.read_bytes())
    damaged[-1] ^= 0x01
    segment.write_bytes(damaged)

    with pytest.raises((RuntimeError, ValueError), match="manifest|digest|segment"):
        application.build_service(
            catalog_path=str(catalog),
            evidence_path=str(evidence),
            history_path=str(tmp_path / "history.sqlite"),
            trace_path=str(traces),
            journal_archive_dir=archive,
        )



def test_build_service_fails_closed_on_incomplete_rotation_intent(
    tmp_path: Path,
) -> None:
    catalog, evidence, traces, archive, _ack = _rotated_runtime(tmp_path)
    completed_intent = next(archive.glob("rotation-*/rotation-intent.jsonl"))
    completed_report = RotationIntentLog.read(completed_intent)
    pending_directory = archive / "rotation-incomplete"
    pending_directory.mkdir()
    pending_intent = pending_directory / "rotation-intent.jsonl"
    prepared = dict(completed_report.prepared_payload)
    prepared["archive_directory"] = str(pending_directory.resolve())
    prepared["evidence_source_database_sha256"] = hashlib.sha256(
        evidence.read_bytes()
    ).hexdigest()
    prepared["trace_source_database_sha256"] = hashlib.sha256(
        traces.read_bytes()
    ).hexdigest()
    RotationIntentLog.create(pending_intent, prepared=prepared)

    with pytest.raises(RuntimeError, match="interrupted journal rotation requires operator recovery"):
        application.build_service(
            catalog_path=str(catalog),
            evidence_path=str(evidence),
            history_path=str(tmp_path / "history.sqlite"),
            trace_path=str(traces),
            journal_archive_dir=archive,
        )


def test_doctor_watch_rejects_one_sided_journal_pair(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    evidence = tmp_path / "evidence.sqlite"
    SQLiteEvidenceStore(evidence)
    started: list[bool] = []

    def fake_inspect_storage(*args: Any, **kwargs: Any) -> dict[str, Any]:
        started.append(True)
        return {"status": "ok", "filesystems": []}

    def fake_integrity(*args: Any, **kwargs: Any) -> dict[str, Any]:
        return {"status": "ok", "journals": []}

    def stop_watch(_interval: float) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "inspect_storage", fake_inspect_storage)
    monkeypatch.setattr(cli, "inspect_journal_integrity", fake_integrity)
    monkeypatch.setattr(cli.time, "sleep", stop_watch)
    with pytest.raises(RuntimeError, match="both Evidence and DecisionTrace journals"):
        cli.main(
            [
                "doctor",
                "--watch",
                "--evidence-db",
                str(evidence),
                "--trace-db",
                str(tmp_path / "missing-traces.sqlite"),
            ]
        )
    assert started == []

def test_doctor_watch_verifies_archive_before_starting_monitor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _catalog, evidence, traces, archive, _ack = _rotated_runtime(tmp_path)
    started: list[bool] = []

    def fake_inspect_storage(*args: Any, **kwargs: Any) -> dict[str, Any]:
        started.append(True)
        return {"status": "ok", "filesystems": []}

    def fake_integrity(*args: Any, **kwargs: Any) -> dict[str, Any]:
        return {"status": "ok", "journals": []}

    def stop_watch(_interval: float) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "inspect_storage", fake_inspect_storage)
    monkeypatch.setattr(cli, "inspect_journal_integrity", fake_integrity)
    monkeypatch.setattr(cli.time, "sleep", stop_watch)

    assert cli.main(
        [
            "doctor",
            "--watch",
            "--evidence-db",
            str(evidence),
            "--trace-db",
            str(traces),
            "--journal-archive-dir",
            str(archive),
        ]
    ) == 0
    assert started == [True]

    started.clear()
    with pytest.raises(RuntimeError, match="non-genesis active checkpoints"):
        cli.main(
            [
                "doctor",
                "--watch",
                "--evidence-db",
                str(evidence),
                "--trace-db",
                str(traces),
            ]
        )
    assert started == []

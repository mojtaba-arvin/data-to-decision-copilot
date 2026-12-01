from __future__ import annotations

import json
import os
import socket
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event, Thread

import pytest

from d2d.cli import main
from d2d.core.journal_lock import paired_journal_write_lock
from d2d.core.journal_quiescence import (
    JournalQuiescenceReport,
    WindowsAclEntry,
    WindowsAclSnapshot,
    canonical_json,
    inspect_windows_acknowledgement_acl,
    is_d2d_writer_command,
    locked_journal_quiescence,
    validate_journal_quiescence,
    validate_windows_acl_snapshot,
)


def _acknowledgement(
    directory: Path,
    *,
    evidence: Path,
    traces: Path,
    now: datetime,
    **overrides: object,
) -> Path:
    document: dict[str, object] = {
        "format_version": 1,
        "host_id": socket.gethostname(),
        "operator": "operator@example.invalid",
        "maintenance_ticket": "CHG-2026-1201",
        "issued_at_utc": (now - timedelta(minutes=1)).isoformat().replace("+00:00", "Z"),
        "expires_at_utc": (now + timedelta(hours=2)).isoformat().replace("+00:00", "Z"),
        "evidence_database": str(evidence.resolve()),
        "trace_database": str(traces.resolve()),
        "known_d2d_writers_stopped": True,
        "external_sqlite_writers_stopped": True,
        "automatic_restart_disabled": True,
    }
    document.update(overrides)
    path = directory / "maintenance-ack.json"
    path.write_bytes(canonical_json(document) + b"\n")
    if os.name != "nt":
        path.chmod(0o600)
    return path


def _databases(directory: Path) -> tuple[Path, Path]:
    evidence = directory / "evidence.sqlite"
    traces = directory / "traces.sqlite"
    evidence.touch()
    traces.touch()
    return evidence, traces


def test_valid_acknowledgement_and_empty_process_scan_pass(tmp_path: Path) -> None:
    now = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
    evidence, traces = _databases(tmp_path)
    acknowledgement = _acknowledgement(
        tmp_path, evidence=evidence, traces=traces, now=now
    )

    report = validate_journal_quiescence(
        acknowledgement,
        evidence,
        traces,
        now=now,
        process_provider=lambda: [],
    )

    assert report.operator == "operator@example.invalid"
    assert report.maintenance_ticket == "CHG-2026-1201"
    assert report.active_writer_pids == ()
    assert report.evidence_database == str(evidence.resolve())


def test_preflight_refuses_active_d2d_writer_even_with_valid_ack(tmp_path: Path) -> None:
    now = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
    evidence, traces = _databases(tmp_path)
    acknowledgement = _acknowledgement(
        tmp_path, evidence=evidence, traces=traces, now=now
    )

    with pytest.raises(RuntimeError, match="active Data-to-Decision writer processes"):
        validate_journal_quiescence(
            acknowledgement,
            evidence,
            traces,
            now=now,
            process_provider=lambda: [(12345, "/opt/d2d/venv/bin/d2d serve --port 8765")],
        )


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("external_sqlite_writers_stopped", False, "external_sqlite_writers_stopped"),
        ("automatic_restart_disabled", False, "automatic_restart_disabled"),
        ("known_d2d_writers_stopped", False, "known_d2d_writers_stopped"),
    ],
)
def test_preflight_requires_all_operator_quiescence_confirmations(
    tmp_path: Path, field: str, value: object, message: str
) -> None:
    now = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
    evidence, traces = _databases(tmp_path)
    acknowledgement = _acknowledgement(
        tmp_path, evidence=evidence, traces=traces, now=now, **{field: value}
    )

    with pytest.raises(ValueError, match=message):
        validate_journal_quiescence(
            acknowledgement, evidence, traces, now=now, process_provider=lambda: []
        )


def test_preflight_rejects_expired_or_wrong_host_acknowledgement(tmp_path: Path) -> None:
    now = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
    evidence, traces = _databases(tmp_path)
    expired = _acknowledgement(
        tmp_path,
        evidence=evidence,
        traces=traces,
        now=now,
        expires_at_utc=(now - timedelta(seconds=1)).isoformat().replace("+00:00", "Z"),
    )
    with pytest.raises(ValueError, match="has expired"):
        validate_journal_quiescence(
            expired, evidence, traces, now=now, process_provider=lambda: []
        )

    wrong_host = _acknowledgement(
        tmp_path, evidence=evidence, traces=traces, now=now, host_id="another-host"
    )
    with pytest.raises(ValueError, match="different host"):
        validate_journal_quiescence(
            wrong_host, evidence, traces, now=now, process_provider=lambda: []
        )


def test_preflight_rejects_database_path_mismatch_and_process_scan_failure(
    tmp_path: Path,
) -> None:
    now = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
    evidence, traces = _databases(tmp_path)
    other = tmp_path / "other.sqlite"
    other.touch()
    acknowledgement = _acknowledgement(
        tmp_path, evidence=evidence, traces=traces, now=now
    )

    with pytest.raises(ValueError, match="evidence_database does not match"):
        validate_journal_quiescence(
            acknowledgement, other, traces, now=now, process_provider=lambda: []
        )
    with pytest.raises(RuntimeError, match="cannot enumerate host processes"):
        validate_journal_quiescence(
            acknowledgement,
            evidence,
            traces,
            now=now,
            process_provider=lambda: (_ for _ in ()).throw(OSError("ps unavailable")),
        )


def test_writer_command_detection_is_conservative_and_ignores_monitor() -> None:
    assert is_d2d_writer_command("d2d serve --host 127.0.0.1")
    assert is_d2d_writer_command("python -m d2d query --question test")
    assert is_d2d_writer_command("python -m d2d.cli mcp")
    assert is_d2d_writer_command('"C:\\Program Files\\d2d\\venv\\Scripts\\d2d.exe" serve')
    assert not is_d2d_writer_command("d2d doctor --watch")
    assert not is_d2d_writer_command("python unrelated_script.py")


def test_journal_preflight_cli_emits_sanitized_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    evidence, traces = _databases(tmp_path)
    acknowledgement = tmp_path / "ack.json"
    acknowledgement.write_text("placeholder", encoding="utf-8")
    expected = JournalQuiescenceReport(
        host_id="test-host",
        operator="operator",
        maintenance_ticket="CHG-1",
        expires_at_utc="2026-12-01T10:00:00Z",
        evidence_database=str(evidence.resolve()),
        trace_database=str(traces.resolve()),
        active_writer_pids=(),
    )
    def fake_validate(
        acknowledgement_path: str | Path,
        evidence_database: str | Path,
        trace_database: str | Path,
        *,
        acknowledgement_reader_sids: tuple[str, ...] = (),
    ) -> JournalQuiescenceReport:
        assert acknowledgement_path == acknowledgement
        assert evidence_database == evidence
        assert trace_database == traces
        assert acknowledgement_reader_sids == []
        return expected

    monkeypatch.setattr("d2d.cli.validate_journal_quiescence", fake_validate)

    result = main([
        "journal",
        "preflight",
        "--evidence-db", str(evidence),
        "--trace-db", str(traces),
        "--acknowledgement", str(acknowledgement),
    ])

    assert result == 0
    output = json.loads(capsys.readouterr().out)
    assert output["maintenance_ticket"] == "CHG-1"
    assert output["active_writer_pids"] == []


def test_preflight_rejects_boolean_format_version(tmp_path: Path) -> None:
    now = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
    evidence, traces = _databases(tmp_path)
    acknowledgement = _acknowledgement(
        tmp_path, evidence=evidence, traces=traces, now=now, format_version=True
    )

    with pytest.raises(ValueError, match="format version"):
        validate_journal_quiescence(
            acknowledgement, evidence, traces, now=now, process_provider=lambda: []
        )


def _windows_acl_snapshot(
    entries: tuple[WindowsAclEntry, ...],
    *,
    owner_sid: str = "S-1-5-21-100",
    current_user_sid: str = "S-1-5-21-100",
    protected: bool = True,
    regular_file: bool = True,
) -> WindowsAclSnapshot:
    return WindowsAclSnapshot(
        owner_sid=owner_sid,
        current_user_sid=current_user_sid,
        protected=protected,
        regular_file=regular_file,
        entries=entries,
    )


def test_windows_acknowledgement_acl_accepts_only_operator_admin_and_readers() -> None:
    reader_sid = "S-1-5-21-200"
    snapshot = _windows_acl_snapshot(
        (
            WindowsAclEntry("S-1-5-21-100", 2032127, "Allow", False),
            WindowsAclEntry("S-1-5-32-544", 2032127, "Allow", False),
            WindowsAclEntry(reader_sid, 1 | 8 | 128 | 131072 | 1048576, "Allow", False),
        )
    )

    validate_windows_acl_snapshot(snapshot, [reader_sid])


@pytest.mark.parametrize(
    ("snapshot", "readers", "message"),
    [
        (
            _windows_acl_snapshot((
                WindowsAclEntry("S-1-5-21-100", 2032127, "Allow", False),
                WindowsAclEntry("S-1-5-21-999", 1, "Allow", False),
            )),
            ["S-1-5-21-200"],
            "unapproved SID",
        ),
        (
            _windows_acl_snapshot((
                WindowsAclEntry("S-1-5-21-100", 2032127, "Allow", False),
                WindowsAclEntry("S-1-5-21-200", 2032127, "Allow", False),
            )),
            ["S-1-5-21-200"],
            "write or administrative rights",
        ),
        (
            _windows_acl_snapshot((
                WindowsAclEntry("S-1-5-21-100", 2032127, "Allow", False),
                WindowsAclEntry("S-1-5-21-200", 1, "Allow", True),
            )),
            ["S-1-5-21-200"],
            "inherited access rules",
        ),
        (
            _windows_acl_snapshot(
                (), owner_sid="S-1-5-21-999", current_user_sid="S-1-5-21-100"
            ),
            ["S-1-5-21-200"],
            "owner does not match the invoking operator",
        ),
        (
            _windows_acl_snapshot((), regular_file=False),
            ["S-1-5-21-200"],
            "regular non-reparse-point file",
        ),
        (
            _windows_acl_snapshot((), protected=False),
            ["S-1-5-21-200"],
            "protected from inheritance",
        ),
    ],
)
def test_windows_acknowledgement_acl_rejects_unsafe_snapshots(
    snapshot: WindowsAclSnapshot, readers: list[str], message: str
) -> None:
    with pytest.raises(PermissionError, match=message):
        validate_windows_acl_snapshot(snapshot, readers)


def test_windows_acknowledgement_acl_accepts_elevated_administrator_owner() -> None:
    reader_sid = "S-1-5-18"
    snapshot = _windows_acl_snapshot(
        (
            WindowsAclEntry("S-1-5-21-100", 2032127, "Allow", False),
            WindowsAclEntry("S-1-5-32-544", 2032127, "Allow", False),
            WindowsAclEntry(reader_sid, 1 | 8 | 128 | 131072 | 1048576, "Allow", False),
        ),
        owner_sid="S-1-5-32-544",
    )

    validate_windows_acl_snapshot(snapshot, [reader_sid])


def test_windows_acknowledgement_acl_requires_valid_reader_sid() -> None:
    with pytest.raises(ValueError, match="Windows SIDs"):
        validate_windows_acl_snapshot(_windows_acl_snapshot(()), ["d2d-monitor"])


def test_windows_acl_inspection_failure_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    
    acknowledgement = tmp_path / "ack.json"
    acknowledgement.write_text("{}", encoding="utf-8")

    def fail_inspection(*args: object, **kwargs: object) -> None:
        raise OSError("ACL inspection unavailable")

    monkeypatch.setattr("d2d.core.journal_quiescence.subprocess.run", fail_inspection)
    with pytest.raises(PermissionError, match="cannot inspect Windows acknowledgement ACL"):
        inspect_windows_acknowledgement_acl(acknowledgement)


def test_preflight_rejects_symlink_acknowledgement(tmp_path: Path) -> None:
    evidence, traces = _databases(tmp_path)
    real_ack = tmp_path / "real-ack.json"
    real_ack.write_text("{}", encoding="utf-8")
    link = tmp_path / "ack-link.json"
    link.symlink_to(real_ack)

    with pytest.raises(ValueError, match="regular, non-symlink file"):
        validate_journal_quiescence(
            link, evidence, traces, process_provider=lambda: []
        )



def test_locked_preflight_holds_both_writer_locks_until_context_exits(
    tmp_path: Path,
) -> None:
    now = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
    evidence, traces = _databases(tmp_path)
    acknowledgement = _acknowledgement(
        tmp_path, evidence=evidence, traces=traces, now=now
    )
    attempting = Event()
    acquired = Event()

    def competing_writer() -> None:
        attempting.set()
        with paired_journal_write_lock((evidence, traces)):
            acquired.set()

    writer = Thread(target=competing_writer, daemon=True)
    with locked_journal_quiescence(
        acknowledgement,
        evidence,
        traces,
        now=now,
        process_provider=lambda: [],
    ) as report:
        assert report.active_writer_pids == ()
        writer.start()
        assert attempting.wait(timeout=1)
        assert not acquired.wait(timeout=0.1)

    assert acquired.wait(timeout=1)
    writer.join(timeout=1)
    assert not writer.is_alive()



def test_preflight_rejects_aliased_evidence_and_trace_paths(tmp_path: Path) -> None:
    now = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
    evidence, _traces = _databases(tmp_path)
    acknowledgement = _acknowledgement(
        tmp_path, evidence=evidence, traces=evidence, now=now
    )

    with pytest.raises(ValueError, match="must be distinct"):
        validate_journal_quiescence(
            acknowledgement,
            evidence,
            evidence,
            now=now,
            process_provider=lambda: [],
        )

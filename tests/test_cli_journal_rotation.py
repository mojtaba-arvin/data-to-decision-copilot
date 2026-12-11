from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

import d2d.cli
from d2d.cli import main
from d2d.core.journal_rotation_coordinator import PairedRotationReport


def _report() -> PairedRotationReport:
    return PairedRotationReport(
        rotated=True,
        rotation_id="rotation-001",
        phase="completed",
        evidence_checkpoint=(1, "a" * 64),
        trace_checkpoint=(0, "0" * 64),
        evidence_manifest_sha256="b" * 64,
        trace_manifest_sha256="c" * 64,
        published_directory="/var/lib/d2d/archive/rotation-001/segments",
        next_action="done",
    )


def test_cli_journal_rotate_forwards_paths_and_windows_reader_sids(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    captured: dict[str, object] = {}

    def fake_rotate(*args: object, **kwargs: Any) -> PairedRotationReport:
        captured["args"] = args
        captured["kwargs"] = kwargs
        return _report()

    monkeypatch.setattr(d2d.cli, "rotate_paired_journals", fake_rotate)

    exit_code = main(
        [
            "journal",
            "rotate",
            "--evidence-db",
            "evidence.sqlite",
            "--trace-db",
            "traces.sqlite",
            "--archive-dir",
            "archive",
            "--acknowledgement",
            "maintenance-ack.json",
            "--ack-reader-sid",
            "S-1-5-19",
        ]
    )

    output = capsys.readouterr()
    assert exit_code == 0
    assert captured["args"] == (
        Path("evidence.sqlite"),
        Path("traces.sqlite"),
        Path("archive"),
        Path("maintenance-ack.json"),
    )
    assert captured["kwargs"] == {"acknowledgement_reader_sids": ["S-1-5-19"]}
    assert json.loads(output.out)["phase"] == "completed"
    assert output.err == ""


def test_cli_journal_recover_emits_json_array_and_forwards_reader_sids(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    captured: dict[str, object] = {}

    def fake_recover(*args: object, **kwargs: Any) -> tuple[PairedRotationReport, ...]:
        captured["args"] = args
        captured["kwargs"] = kwargs
        return (_report(),)

    monkeypatch.setattr(d2d.cli, "recover_paired_journal_rotations", fake_recover)

    exit_code = main(
        [
            "journal",
            "recover",
            "--archive-dir",
            "archive",
            "--acknowledgement",
            "maintenance-ack.json",
            "--ack-reader-sid",
            "S-1-5-19",
        ]
    )

    output = capsys.readouterr()
    assert exit_code == 0
    assert captured["args"] == (
        Path("d2d-evidence.sqlite"),
        Path("d2d-traces.sqlite"),
        Path("archive"),
        Path("maintenance-ack.json"),
    )
    assert captured["kwargs"] == {"acknowledgement_reader_sids": ["S-1-5-19"]}
    assert json.loads(output.out)[0]["phase"] == "completed"
    assert output.err == ""



def test_cli_journal_rotate_uses_tenant_registry_quota_and_process_lock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = tmp_path / "tenant-store"
    root.mkdir(mode=0o700)
    tenant_dir = root / "tenant-a"
    tenant_dir.mkdir(mode=0o700)
    recovery = tenant_dir / "recovery"
    recovery.mkdir(mode=0o700)
    archive = tenant_dir / "archives"
    archive.mkdir(mode=0o700)
    catalog = tenant_dir / "catalog.duckdb"
    evidence = tenant_dir / "evidence.sqlite"
    traces = tenant_dir / "decision-traces.sqlite"
    history = tenant_dir / "query-history.sqlite"
    for path in (catalog, evidence, traces, history):
        path.write_bytes(b"database")
    config = tmp_path / "tenants.json"
    config.write_text(
        json.dumps({
            "schema_version": 1,
            "storage_root": str(root),
            "tenants": [{
                "tenant_id": "tenant-a",
                "catalog": "tenant-a/catalog.duckdb",
                "evidence": "tenant-a/evidence.sqlite",
                "decision_trace": "tenant-a/decision-traces.sqlite",
                "query_history": "tenant-a/query-history.sqlite",
                "recovery_root": "tenant-a/recovery",
                "journal_archive_root": "tenant-a/archives",
            }],
        }),
        encoding="utf-8",
    )
    config.chmod(0o600)
    policy = tmp_path / "quota.json"
    policy.write_text(
        json.dumps({
            "schema_version": 1,
            "default_limit_bytes": 8 * 1024 * 1024,
            "tenant_limits": {},
        }),
        encoding="utf-8",
    )
    policy.chmod(0o600)
    captured: dict[str, object] = {}

    def fake_rotate(*args: object, **kwargs: Any) -> PairedRotationReport:
        from d2d.tenant_runtime import TenantProcessLock

        captured["args"] = args
        captured["kwargs"] = kwargs
        with pytest.raises(RuntimeError, match="another D2D process"):
            TenantProcessLock(root)
        return _report()

    monkeypatch.setattr(d2d.cli, "rotate_paired_journals", fake_rotate)
    assert main([
        "journal", "rotate",
        "--tenant-resources", str(config),
        "--tenant-id", "tenant-a",
        "--quota-policy", str(policy),
        "--archive-dir", str(archive),
        "--acknowledgement", str(tmp_path / "maintenance-ack.json"),
    ]) == 0
    output = capsys.readouterr()
    assert output.err == ""
    assert json.loads(output.out)["phase"] == "completed"
    assert captured["args"] == (
        evidence,
        traces,
        archive,
        tmp_path / "maintenance-ack.json",
    )
    kwargs = captured["kwargs"]
    assert isinstance(kwargs, dict)
    assert kwargs["acknowledgement_reader_sids"] == []
    assert isinstance(kwargs["storage_reservation"], d2d.cli.StorageReservation)
    from d2d.tenant_runtime import TenantProcessLock

    with TenantProcessLock(root):
        pass

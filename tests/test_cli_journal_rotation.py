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

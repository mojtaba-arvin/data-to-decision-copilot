from __future__ import annotations

import json
from pathlib import Path

import pytest

import d2d.cli
from d2d.cli import main
from d2d.core.archive_copy_verification import ArchiveCopyVerificationReport


def test_cli_archive_copy_verification_forwards_paths_and_emits_report(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    captured: dict[str, Path] = {}
    report = ArchiveCopyVerificationReport(
        verification_id="verification-001",
        evidence_path=str(tmp_path / "verification.json"),
        verified_at_utc="2026-12-01T00:00:00Z",
        copies_verified=2,
        segments_verified=4,
        evidence_records_written=4,
    )

    def fake_verify(registry: Path, evidence_directory: Path) -> ArchiveCopyVerificationReport:
        captured["registry"] = registry
        captured["evidence_directory"] = evidence_directory
        return report

    monkeypatch.setattr(d2d.cli, "verify_archive_copies", fake_verify)

    exit_code = main(
        [
            "journal",
            "copies",
            "verify",
            "--registry",
            str(tmp_path / "registry.json"),
            "--evidence-dir",
            str(tmp_path / "verification-evidence"),
        ]
    )

    output = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert captured == {
        "registry": tmp_path / "registry.json",
        "evidence_directory": tmp_path / "verification-evidence",
    }
    assert output == {
        "verification_id": "verification-001",
        "evidence_path": str(tmp_path / "verification.json"),
        "verified_at_utc": "2026-12-01T00:00:00Z",
        "copies_verified": 2,
        "segments_verified": 4,
        "evidence_records_written": 4,
    }

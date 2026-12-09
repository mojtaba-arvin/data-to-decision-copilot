from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from d2d.resource_usage import inspect_tenant_usage


def test_usage_reports_file_and_directory_bytes_without_mutating_data(tmp_path: Path) -> None:
    root = tmp_path / "tenant"
    root.mkdir()
    catalog = root / "catalog.duckdb"
    catalog.write_bytes(b"catalog")
    archives = root / "archives"
    archives.mkdir()
    (archives / "segment.bin").write_bytes(b"archive-data")

    report = inspect_tenant_usage(root, {
        "catalog": "catalog.duckdb",
        "archives": "archives",
        "recovery": "recovery",
    })

    assert report["schema_version"] == 1
    assert report["measurement"] == "logical_file_bytes"
    assert report["total_logical_bytes"] == len(b"catalog") + len(b"archive-data")
    assert report["total_regular_files"] == 2
    assert report["artifacts"][2]["exists"] is False
    assert catalog.read_bytes() == b"catalog"


@pytest.mark.parametrize("relative", ["../outside", "/etc/passwd", ".", ""])
def test_usage_rejects_paths_outside_or_equal_to_tenant_root(
    tmp_path: Path, relative: str
) -> None:
    root = tmp_path / "tenant"
    root.mkdir()
    with pytest.raises(ValueError):
        inspect_tenant_usage(root, {"catalog": relative})


def test_usage_refuses_symlinked_artifact_and_nested_symlink(tmp_path: Path) -> None:
    root = tmp_path / "tenant"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.write_bytes(b"secret")
    (root / "catalog.duckdb").symlink_to(outside)

    with pytest.raises(ValueError, match="symlink"):
        inspect_tenant_usage(root, {"catalog": "catalog.duckdb"})

    (root / "catalog.duckdb").unlink()
    archives = root / "archives"
    archives.mkdir()
    (archives / "escape").symlink_to(outside)
    with pytest.raises(ValueError, match="symlink"):
        inspect_tenant_usage(root, {"archives": "archives"})


def test_usage_rejects_non_regular_entries(tmp_path: Path) -> None:
    root = tmp_path / "tenant"
    root.mkdir()
    artifacts = root / "artifacts"
    artifacts.mkdir()
    os.mkfifo(artifacts / "pipe")
    with pytest.raises(ValueError, match="non-regular"):
        inspect_tenant_usage(root, {"artifacts": "artifacts"})


def test_usage_cli_emits_machine_readable_report(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from d2d.cli import main

    root = tmp_path / "tenant"
    root.mkdir()
    (root / "analytics.duckdb").write_bytes(b"demo")
    assert main(["usage", "--root", str(root)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["total_logical_bytes"] == 4
    assert {item["artifact"] for item in report["artifacts"]} == {
        "catalog", "evidence_journal", "query_history",
        "decision_trace_journal", "journal_archives", "recovery_bundles",
    }

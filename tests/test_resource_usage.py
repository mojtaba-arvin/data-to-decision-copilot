from __future__ import annotations

import pytest

from d2d.resource_usage import inspect_tenant_usage


def test_usage_reports_file_and_directory_bytes_without_mutating_data(tmp_path):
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
def test_usage_rejects_paths_outside_or_equal_to_tenant_root(tmp_path, relative):
    root = tmp_path / "tenant"
    root.mkdir()
    with pytest.raises(ValueError):
        inspect_tenant_usage(root, {"catalog": relative})


def test_usage_refuses_symlinked_artifact_and_nested_symlink(tmp_path):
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


def test_usage_rejects_non_regular_entries(tmp_path):
    root = tmp_path / "tenant"
    root.mkdir()
    artifacts = root / "artifacts"
    artifacts.mkdir()
    fifo = artifacts / "pipe"
    import os
    os.mkfifo(fifo)
    with pytest.raises(ValueError, match="non-regular"):
        inspect_tenant_usage(root, {"artifacts": "artifacts"})

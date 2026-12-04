from __future__ import annotations

import json
import os
import sys
from argparse import Namespace
from dataclasses import dataclass
from pathlib import Path

import pytest

from d2d.cli import (
    _tenant_object_key,
    _tenant_resource_paths,
    _tenant_scoped_path,
    build_parser,
    main,
)


@dataclass
class _Report:
    status: str = "ok"


@pytest.fixture
def tenant_registry(tmp_path: Path) -> tuple[Path, Path, Path, Path]:
    if sys.platform != "linux":
        pytest.skip("tenant resource mode requires Linux ownership and permission guarantees")
    root = tmp_path / "tenant-store"
    root.mkdir(mode=0o700)
    root.chmod(0o700)
    tenant_dir = root / "tenant-a"
    tenant_dir.mkdir(mode=0o700)
    recovery = tenant_dir / "recovery"
    recovery.mkdir(mode=0o700)
    archives = tenant_dir / "archives"
    archives.mkdir(mode=0o700)
    catalog = tenant_dir / "catalog.duckdb"
    catalog.write_bytes(b"catalog")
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
    return config, root, recovery, catalog


def test_tenant_registry_resolves_all_recovery_sources_from_one_mapping(
    tenant_registry: tuple[Path, Path, Path, Path],
) -> None:
    config, _, recovery, catalog = tenant_registry
    paths = _tenant_resource_paths(
        Namespace(tenant_resources=config, tenant_id="tenant-a")
    )
    assert paths is not None
    assert paths.catalog == catalog
    assert paths.evidence == catalog.parent / "evidence.sqlite"
    assert paths.decision_trace == catalog.parent / "decision-traces.sqlite"
    assert paths.query_history == catalog.parent / "query-history.sqlite"
    assert paths.recovery_root == recovery


def test_tenant_recovery_destination_must_remain_under_recovery_root(
    tenant_registry: tuple[Path, Path, Path, Path],
    tmp_path: Path,
) -> None:
    _, _, recovery, _ = tenant_registry
    destination = recovery / "backup-001"
    assert _tenant_scoped_path(recovery, destination, "recovery output") == destination
    with pytest.raises(ValueError, match="beneath the selected tenant recovery root"):
        _tenant_scoped_path(recovery, tmp_path / "other-tenant", "recovery output")
    with pytest.raises(ValueError, match="parent-directory components"):
        _tenant_scoped_path(recovery, recovery / ".." / "other-tenant", "recovery output")


def test_tenant_recovery_paths_reject_symlink_components(
    tenant_registry: tuple[Path, Path, Path, Path],
    tmp_path: Path,
) -> None:
    _, _, recovery, _ = tenant_registry
    outside = tmp_path / "outside"
    outside.mkdir()
    link = recovery / "linked"
    link.symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match="symlink components"):
        _tenant_scoped_path(recovery, link / "backup", "recovery output")


def test_tenant_offhost_object_key_is_confined_to_tenant_prefix() -> None:
    assert _tenant_object_key("tenant-a/archive/backup.age", "tenant-a") == (
        "tenant-a/archive/backup.age"
    )
    for key in (
        "tenant-b/archive/backup.age",
        "/tenant-a/archive/backup.age",
        "tenant-a/../tenant-b/backup.age",
        "tenant-a//backup.age",
        "tenant-a\\backup.age",
    ):
        with pytest.raises(ValueError, match="tenant-id-prefixed"):
            _tenant_object_key(key, "tenant-a")


def test_tenant_id_without_registry_is_rejected_before_recovery(
    tmp_path: Path,
) -> None:
    with pytest.raises(ValueError, match="requires --tenant-resources"):
        main([
            "recovery", "restore",
            "--bundle", str(tmp_path / "bundle"),
            "--output", str(tmp_path / "restore"),
            "--tenant-id", "tenant-a",
        ])


def test_tenant_registry_backup_derives_source_paths_and_constrains_output(
    tenant_registry: tuple[Path, Path, Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import d2d.cli

    config, _, recovery, catalog = tenant_registry
    captured: dict[str, object] = {}

    def fake_backup(**kwargs: object) -> _Report:
        captured.update(kwargs)
        return _Report()

    monkeypatch.setattr(d2d.cli, "backup_runtime", fake_backup)
    output = recovery / "backup-001"
    assert main([
        "recovery", "backup",
        "--tenant-resources", str(config),
        "--tenant-id", "tenant-a",
        "--output", str(output),
    ]) == 0
    capsys.readouterr()
    assert captured["catalog"] == catalog
    assert captured["evidence_db"] == catalog.parent / "evidence.sqlite"
    assert captured["trace_db"] == catalog.parent / "decision-traces.sqlite"
    assert captured["history_db"] == catalog.parent / "query-history.sqlite"
    assert captured["output"] == output
    assert captured["tenant_id"] == "tenant-a"


def test_tenant_registry_rejects_explicit_source_path_overrides(
    tenant_registry: tuple[Path, Path, Path, Path],
) -> None:
    config, _, recovery, catalog = tenant_registry
    with pytest.raises(ValueError, match="cannot be combined with explicit source paths"):
        main([
            "recovery", "backup",
            "--tenant-resources", str(config),
            "--tenant-id", "tenant-a",
            "--catalog", str(catalog),
            "--output", str(recovery / "backup-001"),
        ])


def test_tenant_offhost_upload_derives_paths_and_requires_tenant_prefix(
    tenant_registry: tuple[Path, Path, Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import d2d.cli

    config, _, _, catalog = tenant_registry
    captured: dict[str, object] = {}

    def fake_upload(**kwargs: object) -> _Report:
        captured.update(kwargs)
        return _Report()

    monkeypatch.setattr(d2d.cli, "upload_runtime_archive", fake_upload)
    assert main([
        "offhost", "upload",
        "--tenant-resources", str(config),
        "--tenant-id", "tenant-a",
        "--bucket", "archive-bucket",
        "--object-key", "tenant-a/archives/backup.age",
        "--recipient", "age1publicrecipient",
    ]) == 0
    capsys.readouterr()
    assert captured["catalog"] == catalog
    assert captured["tenant_id"] == "tenant-a"
    assert captured["object_key"] == "tenant-a/archives/backup.age"


def test_tenant_offhost_restore_cannot_write_outside_recovery_root(
    tenant_registry: tuple[Path, Path, Path, Path],
    tmp_path: Path,
) -> None:
    config, _, _, _ = tenant_registry
    with pytest.raises(ValueError, match="beneath the selected tenant recovery root"):
        main([
            "offhost", "restore",
            "--tenant-resources", str(config),
            "--tenant-id", "tenant-a",
            "--bucket", "archive-bucket",
            "--object-key", "tenant-a/archives/backup.age",
            "--version-id", "exact-version",
            "--identity-file", str(tmp_path / "identity.txt"),
            "--output", str(tmp_path / "outside-restore"),
        ])


def test_tenant_recovery_restore_requires_bundle_inside_recovery_root(
    tenant_registry: tuple[Path, Path, Path, Path],
    tmp_path: Path,
) -> None:
    config, _, _, _ = tenant_registry
    outside_bundle = tmp_path / "other-tenant-bundle"
    outside_bundle.mkdir()
    with pytest.raises(ValueError, match="beneath the selected tenant recovery root"):
        main([
            "recovery", "restore",
            "--tenant-resources", str(config),
            "--tenant-id", "tenant-a",
            "--bundle", str(outside_bundle),
            "--output", str(tmp_path / "restore"),
        ])


def test_recovery_and_offhost_parsers_expose_tenant_registry_flag() -> None:
    backup = build_parser().parse_args([
        "recovery", "backup",
        "--tenant-resources", "/etc/d2d/tenants.json",
        "--tenant-id", "tenant-a",
        "--output", "/var/lib/d2d/tenants/tenant-a/recovery/backup",
    ])
    upload = build_parser().parse_args([
        "offhost", "upload",
        "--tenant-resources", "/etc/d2d/tenants.json",
        "--tenant-id", "tenant-a",
        "--bucket", "archive-bucket",
        "--object-key", "tenant-a/archive/backup.age",
        "--recipient", "age1publicrecipient",
    ])
    assert backup.tenant_resources == Path("/etc/d2d/tenants.json")
    assert upload.tenant_resources == Path("/etc/d2d/tenants.json")

from __future__ import annotations

import json
import sys
from argparse import Namespace
from dataclasses import dataclass
from pathlib import Path

import pytest

from d2d.cli import (
    build_parser,
    main,
    resolve_tenant_resource_paths,
    tenant_object_key,
    tenant_scoped_path,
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
    paths = resolve_tenant_resource_paths(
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
    assert tenant_scoped_path(recovery, destination, "recovery output") == destination
    with pytest.raises(ValueError, match="beneath the selected tenant recovery root"):
        tenant_scoped_path(recovery, tmp_path / "other-tenant", "recovery output")
    with pytest.raises(ValueError, match="parent-directory components"):
        tenant_scoped_path(recovery, recovery / ".." / "other-tenant", "recovery output")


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
        tenant_scoped_path(recovery, link / "backup", "recovery output")


def test_tenant_offhost_object_key_is_confined_to_tenant_prefix() -> None:
    assert tenant_object_key("tenant-a/archive/backup.age", "tenant-a") == (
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
            tenant_object_key(key, "tenant-a")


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



def test_recovery_quota_policy_requires_tenant_registry(
    tmp_path: Path,
) -> None:
    policy = tmp_path / "quota.json"
    policy.write_text(
        json.dumps({
            "schema_version": 1,
            "default_limit_bytes": 1024,
            "tenant_limits": {},
        }),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="requires tenant-registry recovery"):
        main([
            "recovery", "backup",
            "--catalog", str(tmp_path / "catalog.duckdb"),
            "--evidence-db", str(tmp_path / "evidence.sqlite"),
            "--trace-db", str(tmp_path / "trace.sqlite"),
            "--history-db", str(tmp_path / "history.sqlite"),
            "--output", str(tmp_path / "backup"),
            "--quota-policy", str(policy),
        ])


def test_tenant_recovery_quota_holds_process_lock_until_publication(
    tenant_registry: tuple[Path, Path, Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    import d2d.cli
    from d2d.tenant_runtime import TenantProcessLock

    config, root, recovery, catalog = tenant_registry
    for name in ("evidence.sqlite", "decision-traces.sqlite", "query-history.sqlite"):
        (catalog.parent / name).write_bytes(b"database")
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

    def fake_backup(**kwargs: object) -> _Report:
        captured.update(kwargs)
        with pytest.raises(RuntimeError, match="another D2D process"):
            TenantProcessLock(root)
        return _Report()

    monkeypatch.setattr(d2d.cli, "backup_runtime", fake_backup)
    assert main([
        "recovery", "backup",
        "--tenant-resources", str(config),
        "--tenant-id", "tenant-a",
        "--quota-policy", str(policy),
        "--output", str(recovery / "backup-locked"),
    ]) == 0
    capsys.readouterr()
    assert isinstance(captured["storage_reservation"], d2d.cli.StorageReservation)
    with TenantProcessLock(root):
        pass


def test_tenant_recovery_quota_denial_happens_before_backup(
    tenant_registry: tuple[Path, Path, Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import d2d.cli

    config, _, recovery, catalog = tenant_registry
    for name in ("evidence.sqlite", "decision-traces.sqlite", "query-history.sqlite"):
        (catalog.parent / name).write_bytes(b"database")
    policy = tmp_path / "quota-too-small.json"
    policy.write_text(
        json.dumps({
            "schema_version": 1,
            "default_limit_bytes": 1024,
            "tenant_limits": {},
        }),
        encoding="utf-8",
    )
    policy.chmod(0o600)
    called = False

    def fake_backup(**kwargs: object) -> _Report:
        nonlocal called
        called = True
        return _Report()

    monkeypatch.setattr(d2d.cli, "backup_runtime", fake_backup)
    with pytest.raises(ValueError, match="quota exceeded"):
        main([
            "recovery", "backup",
            "--tenant-resources", str(config),
            "--tenant-id", "tenant-a",
            "--quota-policy", str(policy),
            "--output", str(recovery / "backup-denied"),
        ])
    assert not called



def test_tenant_ingest_uses_registered_catalog_and_quota_policy(
    tenant_registry: tuple[Path, Path, Path, Path],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config, _, _, catalog = tenant_registry
    catalog.unlink()
    source_root = tmp_path / "input"
    source_root.mkdir()
    (source_root / "orders.csv").write_text(
        "order_id,amount\n1,10.5\n2,20.0\n",
        encoding="utf-8",
    )
    policy = tmp_path / "quota.json"
    policy.write_text(
        json.dumps({
            "schema_version": 1,
            "default_limit_bytes": 64 * 1024 * 1024,
            "tenant_limits": {},
        }),
        encoding="utf-8",
    )
    policy.chmod(0o600)

    assert main([
        "ingest",
        "--root", str(source_root),
        "--file", "orders.csv",
        "--output", str(catalog),
        "--i-am-authorized-to-process-inputs",
        "--tenant-resources", str(config),
        "--tenant-id", "tenant-a",
        "--quota-policy", str(policy),
    ]) == 0

    output = capsys.readouterr()
    assert output.err == ""
    assert json.loads(output.out)["status"] == "imported"
    assert catalog.is_file()
    assert catalog.with_name(catalog.name + ".provenance.json").is_file()


def test_tenant_ingest_rejects_output_outside_registered_catalog(
    tenant_registry: tuple[Path, Path, Path, Path],
    tmp_path: Path,
) -> None:
    config, _, _, catalog = tenant_registry
    source_root = tmp_path / "input"
    source_root.mkdir()
    (source_root / "orders.csv").write_text(
        "order_id,amount\n1,10.5\n",
        encoding="utf-8",
    )
    policy = tmp_path / "quota.json"
    policy.write_text(
        json.dumps({
            "schema_version": 1,
            "default_limit_bytes": 64 * 1024 * 1024,
            "tenant_limits": {},
        }),
        encoding="utf-8",
    )
    policy.chmod(0o600)

    with pytest.raises(ValueError, match="exactly match the selected tenant catalog"):
        main([
            "ingest",
            "--root", str(source_root),
            "--file", "orders.csv",
            "--output", str(tmp_path / "unregistered.duckdb"),
            "--i-am-authorized-to-process-inputs",
            "--tenant-resources", str(config),
            "--tenant-id", "tenant-a",
            "--quota-policy", str(policy),
        ])
    assert catalog.is_file()



def test_tenant_quota_report_exposes_limit_usage_reservations_and_remaining(
    tenant_registry: tuple[Path, Path, Path, Path],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config, root, _, catalog = tenant_registry
    policy = tmp_path / "quota.json"
    policy.write_text(
        json.dumps({
            "schema_version": 1,
            "default_limit_bytes": 1024,
            "tenant_limits": {},
        }),
        encoding="utf-8",
    )
    policy.chmod(0o600)

    assert main([
        "quota",
        "--tenant-resources", str(config),
        "--tenant-id", "tenant-a",
        "--quota-policy", str(policy),
    ]) == 0

    output = capsys.readouterr()
    report = json.loads(output.out)
    used = catalog.stat().st_size
    assert output.err == ""
    assert report["tenant_id"] == "tenant-a"
    assert report["limit_bytes"] == 1024
    assert report["used_bytes"] == used
    assert report["reserved_bytes"] == 0
    assert report["remaining_bytes"] == 1024 - used
    assert report["over_quota"] is False
    assert "tenant_root" not in report
    assert "artifacts" not in report
    with TenantProcessLock(root):
        pass


def test_tenant_quota_report_requires_exclusive_tenant_process_lock(
    tenant_registry: tuple[Path, Path, Path, Path],
    tmp_path: Path,
) -> None:
    from d2d.tenant_runtime import TenantProcessLock

    config, root, _, _ = tenant_registry
    policy = tmp_path / "quota.json"
    policy.write_text(
        json.dumps({
            "schema_version": 1,
            "default_limit_bytes": 1024,
            "tenant_limits": {},
        }),
        encoding="utf-8",
    )
    policy.chmod(0o600)

    with TenantProcessLock(root):
        with pytest.raises(RuntimeError, match="another D2D process"):
            main([
                "quota",
                "--tenant-resources", str(config),
                "--tenant-id", "tenant-a",
                "--quota-policy", str(policy),
            ])

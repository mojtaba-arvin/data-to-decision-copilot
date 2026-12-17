from __future__ import annotations

import asyncio
import json
import os
import select
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import cast

import pytest

from d2d.tenant_runtime import TenantResourceRegistry, TenantServicePool, TenantStorePaths

pytestmark = pytest.mark.skipif(
    sys.platform != "linux", reason="tenant resource mode currently supports Linux only"
)

def _document(root: Path, tenants: list[dict[str, str]] | None = None) -> dict[str, object]:
    return {
        "schema_version": 1,
        "storage_root": str(root),
        "tenants": tenants
        or [
            {
                "tenant_id": "tenant-a",
                "catalog": "tenant-a/catalog.duckdb",
                "evidence": "tenant-a/evidence.sqlite",
                "decision_trace": "tenant-a/decision-trace.sqlite",
                "query_history": "tenant-a/query-history.sqlite",
                "recovery_root": "tenant-a/recovery",
                "journal_archive_root": "tenant-a/journal-archives",
            },
            {
                "tenant_id": "tenant-b",
                "catalog": "tenant-b/catalog.duckdb",
                "evidence": "tenant-b/evidence.sqlite",
                "decision_trace": "tenant-b/decision-trace.sqlite",
                "query_history": "tenant-b/query-history.sqlite",
                "recovery_root": "tenant-b/recovery",
                "journal_archive_root": "tenant-b/journal-archives",
            },
        ],
    }

def _root(tmp_path: Path) -> Path:
    root = tmp_path.resolve() / "tenant-data"
    root.mkdir(mode=0o700)
    if os.name != "nt":
        root.chmod(0o700)
    for tenant_id in ("tenant-a", "tenant-b"):
        tenant_root = root / tenant_id
        tenant_root.mkdir(mode=0o700)
        (tenant_root / "recovery").mkdir(mode=0o700)
        (tenant_root / "journal-archives").mkdir(mode=0o700)
        (tenant_root / "catalog.duckdb").write_bytes(b"catalog-fixture")
    return root

def test_registry_resolves_explicit_immutable_tenant_paths(tmp_path: Path) -> None:
    root = _root(tmp_path)
    registry = TenantResourceRegistry.from_document(_document(root))

    assert registry.tenant_ids == ("tenant-a", "tenant-b")
    tenant_a = registry.resolve("tenant-a")
    tenant_b = registry.resolve("tenant-b")
    assert tenant_a.catalog == root / "tenant-a/catalog.duckdb"
    assert tenant_a.evidence != tenant_b.evidence
    assert tenant_a.recovery_root != tenant_b.recovery_root
    assert tenant_a.journal_archive_root != tenant_b.journal_archive_root
    with pytest.raises((AttributeError, TypeError)):
        registry.tenant_ids = ("tenant-c",)  # type: ignore[misc]
    with pytest.raises(AttributeError):
        registry.storage_root = tmp_path  # type: ignore[misc]

def test_registry_has_no_default_tenant_fallback(tmp_path: Path) -> None:
    registry = TenantResourceRegistry.from_document(_document(_root(tmp_path)))

    with pytest.raises(ValueError, match="no explicit resource mapping"):
        registry.resolve("tenant-unknown")

@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("schema_version", True),
        ("schema_version", 2),
    ],
)
def test_registry_rejects_unsupported_schema(tmp_path: Path, field: str, value: object) -> None:
    document = _document(_root(tmp_path))
    document[field] = value

    with pytest.raises(ValueError):
        TenantResourceRegistry.from_document(document)

def test_registry_rejects_path_traversal(tmp_path: Path) -> None:
    root = _root(tmp_path)
    tenants = cast(list[dict[str, str]], _document(root)["tenants"])
    tenants[0]["catalog"] = "../outside.duckdb"

    with pytest.raises(ValueError, match="safe relative path"):
        TenantResourceRegistry.from_document(_document(root, tenants))

def test_registry_rejects_shared_store_paths_between_tenants(tmp_path: Path) -> None:
    root = _root(tmp_path)
    tenants = cast(list[dict[str, str]], _document(root)["tenants"])
    tenants[1]["evidence"] = tenants[0]["evidence"]

    with pytest.raises(ValueError, match="resource path collision"):
        TenantResourceRegistry.from_document(_document(root, tenants))

def test_registry_rejects_overlapping_resource_paths(tmp_path: Path) -> None:
    root = _root(tmp_path)
    tenants = cast(list[dict[str, str]], _document(root)["tenants"])
    tenants[0]["recovery_root"] = "tenant-a"

    with pytest.raises(ValueError, match="overlapping resource paths"):
        TenantResourceRegistry.from_document(_document(root, tenants))

def test_registry_rejects_symlink_components(tmp_path: Path) -> None:
    root = _root(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    shutil.rmtree(root / "tenant-a")
    (root / "tenant-a").symlink_to(outside, target_is_directory=True)

    with pytest.raises(ValueError, match="symlink"):
        TenantResourceRegistry.from_document(_document(root))

def test_registry_rejects_duplicate_json_keys(tmp_path: Path) -> None:
    root = _root(tmp_path)
    raw = json.dumps(_document(root))
    raw = raw[:-1] + ',"schema_version":1}'

    with pytest.raises(ValueError, match="duplicate JSON key"):
        TenantResourceRegistry.from_json(raw)

def test_registry_rejects_oversized_json(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="64 KiB"):
        TenantResourceRegistry.from_json(" " * 65_537)


def test_registry_file_requires_owner_only_regular_file(tmp_path: Path) -> None:
    root = _root(tmp_path)
    config = tmp_path / "tenants.json"
    config.write_text(json.dumps(_document(root)), encoding="utf-8")
    if os.name == "posix":
        config.chmod(0o600)
    registry = TenantResourceRegistry.from_file(config)
    assert registry.tenant_ids == ("tenant-a", "tenant-b")

def test_registry_rechecks_symlink_replacement_on_resolve(tmp_path: Path) -> None:
    root = _root(tmp_path)
    registry = TenantResourceRegistry.from_document(_document(root))
    outside = tmp_path / "outside"
    outside.mkdir()
    shutil.rmtree(root / "tenant-a")
    (root / "tenant-a").symlink_to(outside, target_is_directory=True)

    with pytest.raises(ValueError, match="symlink"):
        registry.resolve("tenant-a")



def test_registry_rechecks_hard_link_replacement_on_resolve(tmp_path: Path) -> None:
    root = _root(tmp_path)
    registry = TenantResourceRegistry.from_document(_document(root))
    source = root / "tenant-a/evidence.sqlite"
    target = root / "tenant-b/evidence.sqlite"
    source.write_bytes(b"tenant-a-evidence")
    os.link(source, target)

    with pytest.raises(ValueError, match="hard-linked resource collision"):
        registry.resolve("tenant-a")

def test_registry_rechecks_missing_recovery_root_on_resolve(tmp_path: Path) -> None:
    root = _root(tmp_path)
    registry = TenantResourceRegistry.from_document(_document(root))
    shutil.rmtree(root / "tenant-a/recovery")

    with pytest.raises(ValueError, match="must remain an existing directory"):
        registry.resolve("tenant-a")

def test_registry_rechecks_storage_root_permissions_on_resolve(tmp_path: Path) -> None:
    root = _root(tmp_path)
    registry = TenantResourceRegistry.from_document(_document(root))
    root.chmod(0o755)

    try:
        with pytest.raises(PermissionError, match="storage_root"):
            registry.resolve("tenant-a")
    finally:
        root.chmod(0o700)

def test_registry_rejects_more_than_32_tenants(tmp_path: Path) -> None:
    root = _root(tmp_path)
    tenants = cast(list[dict[str, str]], _document(root)["tenants"])
    tenants.extend(
        {
            "tenant_id": f"tenant-{index}",
            "catalog": f"tenant-{index}/catalog.duckdb",
            "evidence": f"tenant-{index}/evidence.sqlite",
            "decision_trace": f"tenant-{index}/decision-trace.sqlite",
            "query_history": f"tenant-{index}/query-history.sqlite",
            "recovery_root": f"tenant-{index}/recovery",
            "journal_archive_root": f"tenant-{index}/journal-archives",
        }
        for index in range(3, 34)
    )
    with pytest.raises(ValueError, match="32"):
        TenantResourceRegistry.from_document(_document(root, tenants))

def test_tenant_service_pool_uses_distinct_store_paths_and_closes_all(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from d2d import application
    from d2d.tenant_runtime import TenantServicePool

    root = _root(tmp_path)
    registry = TenantResourceRegistry.from_document(_document(root))
    created: list[dict[str, object]] = []

    class FakeService:
        def __init__(self, options: dict[str, object]) -> None:
            self.options = options
            self.closed = False

        def close(self) -> None:
            self.closed = True

    created_services: list[FakeService] = []

    def fake_build_service(**kwargs: object) -> FakeService:
        created.append(dict(kwargs))
        service = FakeService(dict(kwargs))
        created_services.append(service)
        return service

    monkeypatch.setattr(application, "build_service", fake_build_service)
    pool = TenantServicePool(registry)
    pool.validate_all()
    assert len(created) == 2
    assert created[0]["catalog_path"] != created[1]["catalog_path"]
    assert created[0]["evidence_path"] != created[1]["evidence_path"]
    assert created[0]["trace_path"] != created[1]["trace_path"]
    assert created[0]["history_path"] != created[1]["history_path"]
    assert created[0]["journal_archive_dir"] != created[1]["journal_archive_dir"]
    assert pool.resolve("tenant-a") is pool.resolve("tenant-a")
    with pytest.raises(ValueError, match="no explicit resource mapping"):
        pool.resolve("tenant-unknown")
    pool.close()
    assert all(service.closed for service in created_services)
    with pytest.raises(RuntimeError, match="closed"):
        pool.resolve("tenant-a")

def test_registry_rejects_hard_linked_store_files(tmp_path: Path) -> None:
    root = _root(tmp_path)
    source = root / "tenant-a/evidence.sqlite"
    source.write_bytes(b"tenant-a")
    os.link(source, root / "tenant-b/evidence.sqlite")
    tenants = cast(list[dict[str, str]], _document(root)["tenants"])
    with pytest.raises(ValueError, match="hard-linked resource collision"):
        TenantResourceRegistry.from_document(_document(root, tenants))

def test_tenant_service_pool_excludes_a_second_local_process_owner(tmp_path: Path) -> None:
    from d2d.tenant_runtime import TenantServicePool

    root = _root(tmp_path)
    registry = TenantResourceRegistry.from_document(_document(root))
    first = TenantServicePool(registry)
    lock_path = root / ".d2d-process-owner.lock"
    assert lock_path.is_file()
    assert lock_path.stat().st_mode & 0o777 == 0o600

    try:
        with pytest.raises(RuntimeError, match="another D2D process already owns"):
            TenantServicePool(registry)
    finally:
        first.close()

    second = TenantServicePool(registry)
    second.close()

def test_tenant_service_pool_rejects_symlinked_process_lock(tmp_path: Path) -> None:
    from d2d.tenant_runtime import TenantServicePool

    root = _root(tmp_path)
    outside = tmp_path / "outside-lock"
    outside.write_text("", encoding="utf-8")
    (root / ".d2d-process-owner.lock").symlink_to(outside)

    registry = TenantResourceRegistry.from_document(_document(root))
    with pytest.raises(PermissionError, match="could not be opened safely"):
        TenantServicePool(registry)


def test_tenant_service_pool_rejects_hardlinked_process_lock(tmp_path: Path) -> None:
    from d2d.tenant_runtime import TenantServicePool

    root = _root(tmp_path)
    outside = tmp_path / "outside-process-lock"
    outside.write_text("", encoding="utf-8")
    outside.chmod(0o600)
    os.link(outside, root / ".d2d-process-owner.lock")

    registry = TenantResourceRegistry.from_document(_document(root))
    with pytest.raises(PermissionError, match="mode-0600 regular file"):
        TenantServicePool(registry)

def test_registry_reserves_runtime_process_lock_path(tmp_path: Path) -> None:
    root = _root(tmp_path)
    tenants = cast(list[dict[str, str]], _document(root)["tenants"])
    tenants[0]["evidence"] = ".d2d-process-owner.lock"
    with pytest.raises(ValueError, match="resource path collision"):
        TenantResourceRegistry.from_document(_document(root, tenants))

def test_tenant_process_lock_is_released_after_owner_process_is_killed(
    tmp_path: Path,
) -> None:
    root = _root(tmp_path)
    config = tmp_path / "tenants.json"
    config.write_text(json.dumps(_document(root)), encoding="utf-8")
    config.chmod(0o600)
    registry = TenantResourceRegistry.from_file(config)
    child = (
        "import signal, sys; "
        "from pathlib import Path; "
        "from d2d.tenant_runtime import TenantResourceRegistry, TenantServicePool; "
        "TenantServicePool(TenantResourceRegistry.from_file(Path(sys.argv[1]))); "
        "print('acquired', flush=True); signal.pause()"
    )
    env = os.environ.copy()
    import_paths = [os.getcwd(), *(item for item in sys.path if item)]
    if env.get("PYTHONPATH"):
        import_paths.append(env["PYTHONPATH"])
    env["PYTHONPATH"] = os.pathsep.join(import_paths)
    process = subprocess.Popen(
        [sys.executable, "-c", child, str(config)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    try:
        assert process.stdout is not None
        ready, _, _ = select.select([process.stdout], [], [], 5)
        assert ready, "child process did not acquire the tenant owner lock"
        assert process.stdout.readline().strip() == "acquired"
        with pytest.raises(RuntimeError, match="another D2D process already owns"):
            TenantServicePool(registry)
        process.kill()
        process.wait(timeout=5)
        replacement = TenantServicePool(registry)
        replacement.close()
    finally:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=5)


def test_tenant_services_keep_persisted_evidence_history_and_traces_separate(
    tmp_path: Path,
) -> None:
    import duckdb

    root = _root(tmp_path)
    for tenant_id in ("tenant-a", "tenant-b"):
        catalog = root / tenant_id / "catalog.duckdb"
        catalog.unlink()
        with duckdb.connect(str(catalog)) as connection:
            connection.execute("CREATE TABLE sales (amount DOUBLE)")
            connection.execute("INSERT INTO sales VALUES (10.0), (20.0)")

    pool = TenantServicePool(TenantResourceRegistry.from_document(_document(root)))
    try:
        pool.validate_all()
        tenant_a = pool.resolve("tenant-a")
        tenant_b = pool.resolve("tenant-b")

        result = asyncio.run(tenant_a.query("count rows in sales"))
        evidence_id = str(result["evidence_id"])
        assert tenant_a.get_evidence(evidence_id) is not None
        assert tenant_b.get_evidence(evidence_id) is None
        assert len(tenant_a.history()) == 1
        assert tenant_b.history() == []

        decision = tenant_a.decide(
            question=str(result["question"]),
            evidence_id=evidence_id,
            decision={
                "action": "Review the observed sales baseline",
                "rationale": "Use the persisted query evidence for manual review.",
                "evidence_ids": [evidence_id],
                "confidence": "medium",
                "alternatives": [
                    {
                        "action": "Keep the current approach",
                        "trade_off": "A demand change could remain undetected.",
                    }
                ],
                "reversal_conditions": [
                    "Reconsider when a later observed sales result differs."
                ],
            },
            claims=[
                {
                    "claim_id": "sales-count",
                    "statement": "The sales query returned a count of 2.",
                    "evidence_ids": [evidence_id],
                    "kind": "fact",
                }
            ],
        )
        trace_payload = cast(dict[str, object], decision["trace"])
        trace_id = str(trace_payload["trace_id"])
        assert tenant_a.trace(trace_id) is not None
        assert tenant_b.trace(trace_id) is None
        assert len(tenant_a.traces()) == 1
        assert tenant_b.traces() == []
    finally:
        pool.close()

def test_concurrent_tenant_queries_keep_evidence_and_history_separate(
    tmp_path: Path,
) -> None:
    import duckdb

    root = _root(tmp_path)
    for tenant_id in ("tenant-a", "tenant-b"):
        catalog = root / tenant_id / "catalog.duckdb"
        catalog.unlink()
        with duckdb.connect(str(catalog)) as connection:
            connection.execute("CREATE TABLE sales (amount DOUBLE)")
            connection.execute("INSERT INTO sales VALUES (10.0), (20.0)")

    pool = TenantServicePool(TenantResourceRegistry.from_document(_document(root)))
    try:
        pool.validate_all()
        tenant_a = pool.resolve("tenant-a")
        tenant_b = pool.resolve("tenant-b")

        with ThreadPoolExecutor(max_workers=2) as executor:
            future_a = executor.submit(
                lambda: asyncio.run(tenant_a.query("count rows in sales"))
            )
            future_b = executor.submit(
                lambda: asyncio.run(tenant_b.query("count rows in sales"))
            )
            result_a = future_a.result(timeout=30)
            result_b = future_b.result(timeout=30)

        evidence_a = str(result_a["evidence_id"])
        evidence_b = str(result_b["evidence_id"])
        assert result_a["rows"] == [[2]]
        assert result_b["rows"] == [[2]]
        assert evidence_a != evidence_b
        assert tenant_a.get_evidence(evidence_a) is not None
        assert tenant_b.get_evidence(evidence_b) is not None
        assert tenant_a.get_evidence(evidence_b) is None
        assert tenant_b.get_evidence(evidence_a) is None
        assert [item["evidence_id"] for item in tenant_a.history()] == [evidence_a]
        assert [item["evidence_id"] for item in tenant_b.history()] == [evidence_b]
    finally:
        pool.close()

def test_concurrent_tenant_backups_keep_restore_identity_separate(
    tmp_path: Path,
) -> None:
    import duckdb

    from d2d.core.runtime_recovery import backup_runtime, restore_runtime

    root = _root(tmp_path)
    for tenant_id in ("tenant-a", "tenant-b"):
        catalog = root / tenant_id / "catalog.duckdb"
        catalog.unlink()
        with duckdb.connect(str(catalog)) as connection:
            connection.execute("CREATE TABLE sales (amount DOUBLE)")
            connection.execute("INSERT INTO sales VALUES (10.0), (20.0)")

    registry = TenantResourceRegistry.from_document(_document(root))
    pool = TenantServicePool(registry)
    try:
        pool.validate_all()
        tenant_a = pool.resolve("tenant-a")
        tenant_b = pool.resolve("tenant-b")
        asyncio.run(tenant_a.query("count rows in sales"))
        asyncio.run(tenant_b.query("count rows in sales"))
    finally:
        pool.close()

    paths_a = registry.resolve("tenant-a")
    paths_b = registry.resolve("tenant-b")

    def backup(paths: TenantStorePaths, tenant_id: str):
        return backup_runtime(
            catalog=paths.catalog,
            evidence_db=paths.evidence,
            trace_db=paths.decision_trace,
            history_db=paths.query_history,
            output=paths.recovery_root / "backup-001",
            tenant_id=tenant_id,
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        future_a = executor.submit(backup, paths_a, "tenant-a")
        future_b = executor.submit(backup, paths_b, "tenant-b")
        report_a = future_a.result(timeout=60)
        report_b = future_b.result(timeout=60)

    bundle_a = paths_a.recovery_root / "backup-001"
    bundle_b = paths_b.recovery_root / "backup-001"
    manifest_a = json.loads((bundle_a / "manifest.json").read_text(encoding="utf-8"))
    manifest_b = json.loads((bundle_b / "manifest.json").read_text(encoding="utf-8"))
    assert report_a.tenant_id == "tenant-a"
    assert report_b.tenant_id == "tenant-b"
    assert manifest_a["tenant_id"] == "tenant-a"
    assert manifest_b["tenant_id"] == "tenant-b"
    assert manifest_a["journal_heads"]["evidence"]["records"] == 1
    assert manifest_b["journal_heads"]["evidence"]["records"] == 1
    assert manifest_a["journal_heads"]["query_history"]["records"] == 1
    assert manifest_b["journal_heads"]["query_history"]["records"] == 1

    with pytest.raises(
        ValueError, match="recovery bundle tenant identity does not match"
    ):
        restore_runtime(bundle_a, tmp_path / "restore-as-tenant-b", tenant_id="tenant-b")

    restored_a = restore_runtime(
        bundle_a,
        tmp_path / "restore-as-tenant-a",
        tenant_id="tenant-a",
    )
    assert restored_a.tenant_id == "tenant-a"

def test_concurrent_tenant_archives_preserve_restore_identity(tmp_path: Path) -> None:
    import duckdb

    from d2d.core.offhost_archive import pack_runtime_bundle, unpack_runtime_bundle
    from d2d.core.runtime_recovery import backup_runtime, restore_runtime

    root = _root(tmp_path)
    for tenant_id in ("tenant-a", "tenant-b"):
        catalog = root / tenant_id / "catalog.duckdb"
        catalog.unlink()
        with duckdb.connect(str(catalog)) as connection:
            connection.execute("CREATE TABLE sales (amount DOUBLE)")
            connection.execute("INSERT INTO sales VALUES (10.0), (20.0)")

    registry = TenantResourceRegistry.from_document(_document(root))
    pool = TenantServicePool(registry)
    try:
        pool.validate_all()
        asyncio.run(pool.resolve("tenant-a").query("count rows in sales"))
        asyncio.run(pool.resolve("tenant-b").query("count rows in sales"))
    finally:
        pool.close()

    paths_a = registry.resolve("tenant-a")
    paths_b = registry.resolve("tenant-b")

    def backup(paths: TenantStorePaths, tenant_id: str):
        return backup_runtime(
            catalog=paths.catalog,
            evidence_db=paths.evidence,
            trace_db=paths.decision_trace,
            history_db=paths.query_history,
            output=paths.recovery_root / "backup-001",
            tenant_id=tenant_id,
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        backup_a = executor.submit(backup, paths_a, "tenant-a")
        backup_b = executor.submit(backup, paths_b, "tenant-b")
        backup_a.result(timeout=60)
        backup_b.result(timeout=60)

    bundle_a = paths_a.recovery_root / "backup-001"
    bundle_b = paths_b.recovery_root / "backup-001"
    archive_a = tmp_path / "tenant-a-runtime.tar"
    archive_b = tmp_path / "tenant-b-runtime.tar"
    with ThreadPoolExecutor(max_workers=2) as executor:
        archive_a_future = executor.submit(pack_runtime_bundle, bundle_a, archive_a)
        archive_b_future = executor.submit(pack_runtime_bundle, bundle_b, archive_b)
        archive_a_future.result(timeout=60)
        archive_b_future.result(timeout=60)

    unpacked_a = tmp_path / "tenant-a-unpacked"
    unpacked_b = tmp_path / "tenant-b-unpacked"
    with ThreadPoolExecutor(max_workers=2) as executor:
        unpack_a_future = executor.submit(unpack_runtime_bundle, archive_a, unpacked_a)
        unpack_b_future = executor.submit(unpack_runtime_bundle, archive_b, unpacked_b)
        unpack_a_future.result(timeout=60)
        unpack_b_future.result(timeout=60)

    manifest_a = json.loads((unpacked_a / "manifest.json").read_text(encoding="utf-8"))
    manifest_b = json.loads((unpacked_b / "manifest.json").read_text(encoding="utf-8"))
    assert manifest_a["tenant_id"] == "tenant-a"
    assert manifest_b["tenant_id"] == "tenant-b"
    assert manifest_a["journal_heads"]["evidence"]["records"] == 1
    assert manifest_b["journal_heads"]["evidence"]["records"] == 1
    assert manifest_a["journal_heads"]["query_history"]["records"] == 1
    assert manifest_b["journal_heads"]["query_history"]["records"] == 1

    with pytest.raises(ValueError, match="recovery bundle tenant identity does not match"):
        restore_runtime(
            unpacked_a,
            tmp_path / "tenant-a-as-tenant-b",
            tenant_id="tenant-b",
        )
    restored_a = restore_runtime(
        unpacked_a,
        tmp_path / "tenant-a-restored",
        tenant_id="tenant-a",
    )
    restored_b = restore_runtime(
        unpacked_b,
        tmp_path / "tenant-b-restored",
        tenant_id="tenant-b",
    )
    assert restored_a.tenant_id == "tenant-a"
    assert restored_b.tenant_id == "tenant-b"



def test_registry_can_resolve_missing_catalog_only_for_provisioning(
    tmp_path: Path,
) -> None:
    root = _root(tmp_path)
    (root / "tenant-a" / "catalog.duckdb").unlink()
    registry = TenantResourceRegistry.from_document(_document(root))

    with pytest.raises(ValueError, match="catalog must remain an existing"):
        registry.resolve("tenant-a")

    paths = registry.resolve("tenant-a", allow_missing_catalog=True)
    assert paths.catalog == root / "tenant-a" / "catalog.duckdb"
    assert not paths.catalog.exists()

    (root / "tenant-a" / "catalog.duckdb").symlink_to(
        root / "tenant-b" / "catalog.duckdb"
    )
    with pytest.raises(ValueError, match="symlink"):
        registry.resolve("tenant-a", allow_missing_catalog=True)



def test_registry_reserves_catalog_provenance_sidecar_path(tmp_path: Path) -> None:
    root = _root(tmp_path)
    tenants = cast(list[dict[str, str]], _document(root)["tenants"])
    tenants[1]["evidence"] = "tenant-a/catalog.duckdb.provenance.json"
    registry = TenantResourceRegistry.from_document(_document(root, tenants))

    with pytest.raises(ValueError, match="provenance path collides"):
        registry.resolve("tenant-a")


def test_tenant_service_pool_postgres_profile_uses_registry_tenant_ids(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from d2d import application

    root = _root(tmp_path)
    registry = TenantResourceRegistry.from_document(_document(root))
    created: list[dict[str, object]] = []
    services: list[object] = []

    class FakeService:
        def __init__(self) -> None:
            self.closed = False

        def close(self) -> None:
            self.closed = True

    def fake_build_service(**kwargs: object) -> FakeService:
        created.append(dict(kwargs))
        service = FakeService()
        services.append(service)
        return service

    monkeypatch.setattr(application, "build_service", fake_build_service)
    pool = TenantServicePool(
        registry,
        storage_backend="postgres",
        postgres_dsn="postgresql://test.invalid/d2d",
        postgres_lease_seconds=45,
    )
    pool.validate_all()

    assert {item["postgres_tenant_id"] for item in created} == {"tenant-a", "tenant-b"}
    assert all(item["storage_backend"] == "postgres" for item in created)
    assert all(item["postgres_dsn"] == "postgresql://test.invalid/d2d" for item in created)
    assert all(item["postgres_lease_seconds"] == 45 for item in created)
    assert pool.storage_usage_summary("tenant-a") == {
        "status": "unavailable",
        "measurement": "postgresql_logical_bytes",
        "storage_backend": "postgres",
        "reason": "postgresql_database_size_reporting_not_supported",
    }

    pool.close()
    assert all(cast(FakeService, service).closed for service in services)


def test_tenant_service_pool_postgres_profile_requires_dsn(tmp_path: Path) -> None:
    registry = TenantResourceRegistry.from_document(_document(_root(tmp_path)))

    with pytest.raises(ValueError, match="server-side DSN"):
        TenantServicePool(registry, storage_backend="postgres")

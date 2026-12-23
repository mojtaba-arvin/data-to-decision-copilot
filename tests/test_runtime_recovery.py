from __future__ import annotations

import errno
import hashlib
import json
from pathlib import Path

import pytest

import d2d.core.runtime_recovery as runtime_recovery
from d2d.connectors.duckdb import DuckDBConnector
from d2d.core.decision_trace_store import SQLiteDecisionTraceStore
from d2d.core.evidence_store import SQLiteEvidenceStore
from d2d.core.runtime_recovery import backup_runtime, restore_runtime
from d2d.demo import create_demo_catalog
from d2d.query_history import QueryHistoryItem, SQLiteQueryHistoryStore
from d2d.resource_usage import inspect_tenant_usage
from d2d.storage_quota import StorageAdmissionController, StorageQuotaPolicy


def _runtime(tmp_path: Path) -> dict[str, Path]:
    catalog = tmp_path / "catalog.duckdb"
    create_demo_catalog(catalog)
    evidence = tmp_path / "evidence.sqlite"
    trace = tmp_path / "traces.sqlite"
    history = tmp_path / "history.sqlite"
    SQLiteEvidenceStore(evidence)
    SQLiteDecisionTraceStore(trace)
    store = SQLiteQueryHistoryStore(history)
    store.append(
        QueryHistoryItem(
            question="count rows in orders",
            evidence_id="evidence-demo",
            evidence_sequence=1,
            schema_fingerprint="a" * 64,
            planner_reference="rules@1",
            created_at="2026-11-28T00:00:00+00:00",
        )
    )
    store.close()
    return {
        "catalog": catalog,
        "evidence": evidence,
        "trace": trace,
        "history": history,
    }


def test_full_runtime_backup_restore_verifies_all_four_databases(tmp_path: Path) -> None:
    sources = _runtime(tmp_path)
    bundle = tmp_path / "backup"
    restored = tmp_path / "restored"

    backup = backup_runtime(
        catalog=sources["catalog"],
        evidence_db=sources["evidence"],
        trace_db=sources["trace"],
        history_db=sources["history"],
        output=bundle,
        provider="rules",
    )
    assert {item.name for item in bundle.iterdir()} == {
        "manifest.json",
        "catalog.duckdb",
        "evidence.sqlite",
        "decision-traces.sqlite",
        "query-history.sqlite",
    }
    assert not list(bundle.glob("*.rotation.lock"))
    result = restore_runtime(bundle, restored)

    assert backup.artifacts_verified == 4
    assert result.artifacts_verified == 4
    assert result.catalog_schema_fingerprint == backup.catalog_schema_fingerprint
    assert result.evidence_head_sha256 == backup.evidence_head_sha256
    assert result.decision_trace_head_sha256 == backup.decision_trace_head_sha256
    assert result.query_history_records == 1
    assert result.provider == "rules"
    assert {path.name for path in restored.iterdir()} == {
        "catalog.duckdb",
        "evidence.sqlite",
        "decision-traces.sqlite",
        "query-history.sqlite",
    }
    history = SQLiteQueryHistoryStore(restored / "query-history.sqlite")
    try:
        assert history.list(limit=1)[0].question == "count rows in orders"
    finally:
        history.close()



def test_tenant_backup_restore_uses_logical_schema_when_catalog_is_renamed(
    tmp_path: Path,
) -> None:
    sources = _runtime(tmp_path)
    renamed_catalog = tmp_path / "analytics.duckdb"
    sources["catalog"].rename(renamed_catalog)
    sources["catalog"] = renamed_catalog
    bundle = tmp_path / "backup"
    restored = tmp_path / "restored"

    backup = backup_runtime(
        catalog=sources["catalog"],
        evidence_db=sources["evidence"],
        trace_db=sources["trace"],
        history_db=sources["history"],
        output=bundle,
        provider="rules",
        tenant_id="tenant-a",
    )
    result = restore_runtime(bundle, restored, tenant_id="tenant-a")

    assert backup.format_version == 2
    assert result.catalog_schema_fingerprint == backup.catalog_schema_fingerprint


def test_legacy_unscoped_bundle_accepts_filename_bound_v1_fingerprint(
    tmp_path: Path,
) -> None:
    sources = _runtime(tmp_path)
    bundle = tmp_path / "backup"
    restored = tmp_path / "restored"
    backup_runtime(
        catalog=sources["catalog"],
        evidence_db=sources["evidence"],
        trace_db=sources["trace"],
        history_db=sources["history"],
        output=bundle,
        provider="rules",
    )

    manifest_path = bundle / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    with DuckDBConnector(bundle / "catalog.duckdb") as connector:
        manifest["catalog_schema_fingerprint"] = connector.snapshot().fingerprint
    digest_payload = {
        key: value for key, value in manifest.items() if key != "manifest_sha256"
    }
    canonical = json.dumps(
        digest_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    manifest["manifest_sha256"] = hashlib.sha256(canonical).hexdigest()
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )

    result = restore_runtime(bundle, restored)
    assert result.artifacts_verified == 4

def test_runtime_bundle_manifest_excludes_secrets_and_is_canonical(tmp_path: Path) -> None:
    sources = _runtime(tmp_path)
    bundle = tmp_path / "backup"
    backup_runtime(
        catalog=sources["catalog"],
        evidence_db=sources["evidence"],
        trace_db=sources["trace"],
        history_db=sources["history"],
        output=bundle,
        provider="ollama",
        model="qwen3:8b",
    )
    raw = (bundle / "manifest.json").read_text(encoding="utf-8")
    manifest = json.loads(raw)
    assert manifest["runtime"] == {
        "provider": "ollama",
        "model": "qwen3:8b",
        "history_max_records": None,
    }
    assert "token" not in raw.lower()
    assert "secret" not in raw.lower()
    assert "private_key" not in raw.lower()


def test_restore_rejects_tampered_artifact_without_publishing(tmp_path: Path) -> None:
    sources = _runtime(tmp_path)
    bundle = tmp_path / "backup"
    backup_runtime(
        catalog=sources["catalog"],
        evidence_db=sources["evidence"],
        trace_db=sources["trace"],
        history_db=sources["history"],
        output=bundle,
    )
    with (bundle / "query-history.sqlite").open("ab") as stream:
        stream.write(b"tamper")

    destination = tmp_path / "must-not-exist"
    with pytest.raises(ValueError, match="digest or size mismatch"):
        restore_runtime(bundle, destination)
    assert not destination.exists()


def test_backup_and_restore_refuse_existing_destinations(tmp_path: Path) -> None:
    sources = _runtime(tmp_path)
    bundle = tmp_path / "backup"
    bundle.mkdir()
    with pytest.raises(FileExistsError):
        backup_runtime(
            catalog=sources["catalog"],
            evidence_db=sources["evidence"],
            trace_db=sources["trace"],
            history_db=sources["history"],
            output=bundle,
        )

    restore_target = tmp_path / "existing"
    restore_target.mkdir()
    with pytest.raises(FileExistsError):
        restore_runtime(bundle, restore_target)


def test_backup_rejects_malformed_sqlite_schema_without_repairing_it(tmp_path: Path) -> None:
    import sqlite3

    sources = _runtime(tmp_path)
    with sqlite3.connect(sources["history"]) as connection:
        connection.execute("DROP TABLE query_history")
    destination = tmp_path / "must-not-publish"
    with pytest.raises(ValueError, match="source query-history verification failed"):
        backup_runtime(
            catalog=sources["catalog"],
            evidence_db=sources["evidence"],
            trace_db=sources["trace"],
            history_db=sources["history"],
            output=destination,
        )
    assert not destination.exists()
    with sqlite3.connect(sources["history"]) as connection:
        columns = connection.execute("PRAGMA table_info(query_history)").fetchall()
    assert columns == []


def test_tenant_bound_runtime_bundle_requires_matching_restore_identity(
    tmp_path: Path,
) -> None:
    sources = _runtime(tmp_path)
    bundle = tmp_path / "tenant-a-backup"
    backup = backup_runtime(
        catalog=sources["catalog"],
        evidence_db=sources["evidence"],
        trace_db=sources["trace"],
        history_db=sources["history"],
        output=bundle,
        tenant_id="tenant-a",
    )

    manifest = json.loads((bundle / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["format_version"] == 2
    assert manifest["tenant_id"] == "tenant-a"
    assert backup.tenant_id == "tenant-a"
    assert backup.format_version == 2

    with pytest.raises(ValueError, match="tenant identity"):
        restore_runtime(bundle, tmp_path / "missing-identity")
    with pytest.raises(ValueError, match="tenant identity"):
        restore_runtime(bundle, tmp_path / "wrong-tenant", tenant_id="tenant-b")

    restored = restore_runtime(
        bundle, tmp_path / "tenant-a-restored", tenant_id="tenant-a"
    )
    assert restored.tenant_id == "tenant-a"


def test_legacy_unscoped_bundle_cannot_be_restored_into_tenant_target(
    tmp_path: Path,
) -> None:
    sources = _runtime(tmp_path)
    bundle = tmp_path / "legacy-backup"
    backup_runtime(
        catalog=sources["catalog"],
        evidence_db=sources["evidence"],
        trace_db=sources["trace"],
        history_db=sources["history"],
        output=bundle,
    )

    manifest = json.loads((bundle / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["format_version"] == 1
    assert "tenant_id" not in manifest
    with pytest.raises(ValueError, match="legacy unscoped"):
        restore_runtime(bundle, tmp_path / "tenant-restore", tenant_id="tenant-a")



def _tenant_quota_context(
    tmp_path: Path, sources: dict[str, Path], limit: int
) -> tuple[StorageAdmissionController, dict[str, str | Path], Path]:
    recovery_root = tmp_path / "recovery"
    archive_root = tmp_path / "archives"
    recovery_root.mkdir()
    archive_root.mkdir()
    artifacts: dict[str, str | Path] = {
        "catalog": sources["catalog"].name,
        "evidence_journal": sources["evidence"].name,
        "decision_trace_journal": sources["trace"].name,
        "query_history": sources["history"].name,
        "recovery_bundles": recovery_root.name,
        "journal_archives": archive_root.name,
    }
    policy = StorageQuotaPolicy.from_document({
        "schema_version": 1,
        "default_limit_bytes": limit,
        "tenant_limits": {},
    })
    return StorageAdmissionController(policy), artifacts, recovery_root


def test_recovery_backup_reserves_and_accounts_for_published_bundle(tmp_path: Path) -> None:
    sources = _runtime(tmp_path)
    usage_root = tmp_path
    controller, artifacts, recovery_root = _tenant_quota_context(
        tmp_path, sources, 64 * 1024 * 1024
    )
    before = inspect_tenant_usage(usage_root, artifacts)["total_logical_bytes"]
    requested = sum(path.stat().st_size for path in sources.values()) + (1 << 20)
    reservation = controller.reserve("tenant-a", usage_root, artifacts, requested)
    destination = recovery_root / "backup-001"

    with reservation:
        report = backup_runtime(
            catalog=sources["catalog"],
            evidence_db=sources["evidence"],
            trace_db=sources["trace"],
            history_db=sources["history"],
            output=destination,
            tenant_id="tenant-a",
            storage_reservation=reservation,
        )

    after = inspect_tenant_usage(usage_root, artifacts)["total_logical_bytes"]
    assert report.destination == str(destination)
    assert destination.is_dir()
    assert after > before
    assert after <= 64 * 1024 * 1024
    assert controller.reserved_bytes("tenant-a") == 0


def test_recovery_backup_rejects_bundle_larger_than_reservation_before_publish(
    tmp_path: Path,
) -> None:
    sources = _runtime(tmp_path)
    usage_root = tmp_path
    controller, artifacts, recovery_root = _tenant_quota_context(
        tmp_path, sources, 64 * 1024 * 1024
    )
    before = inspect_tenant_usage(usage_root, artifacts)["total_logical_bytes"]
    reservation = controller.reserve("tenant-a", usage_root, artifacts, 1)
    destination = recovery_root / "must-not-publish"

    with pytest.raises(ValueError, match="exceeded its reserved tenant storage"), reservation:
        backup_runtime(
            catalog=sources["catalog"],
            evidence_db=sources["evidence"],
            trace_db=sources["trace"],
            history_db=sources["history"],
            output=destination,
            tenant_id="tenant-a",
            storage_reservation=reservation,
        )

    assert not destination.exists()
    assert inspect_tenant_usage(usage_root, artifacts)["total_logical_bytes"] == before
    assert controller.reserved_bytes("tenant-a") == 0



def test_recovery_backup_disk_full_before_publish_releases_quota(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sources = _runtime(tmp_path)
    controller, artifacts, recovery_root = _tenant_quota_context(
        tmp_path, sources, 64 * 1024 * 1024
    )
    before = inspect_tenant_usage(tmp_path, artifacts)["total_logical_bytes"]
    requested = sum(path.stat().st_size for path in sources.values()) + (1 << 20)
    reservation = controller.reserve("tenant-a", tmp_path, artifacts, requested)
    destination = recovery_root / "disk-full"

    def fail_publish(source: Path, target: Path) -> None:
        raise OSError(errno.ENOSPC, "simulated recovery disk full")

    monkeypatch.setattr(runtime_recovery, "rename_directory_no_replace", fail_publish)
    with pytest.raises(OSError, match="simulated recovery disk full"), reservation:
        backup_runtime(
            catalog=sources["catalog"],
            evidence_db=sources["evidence"],
            trace_db=sources["trace"],
            history_db=sources["history"],
            output=destination,
            tenant_id="tenant-a",
            storage_reservation=reservation,
        )

    assert not destination.exists()
    assert list(recovery_root.iterdir()) == []
    assert inspect_tenant_usage(tmp_path, artifacts)["total_logical_bytes"] == before
    assert controller.reserved_bytes("tenant-a") == 0

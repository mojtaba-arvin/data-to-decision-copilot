from __future__ import annotations

import json
import os
from pathlib import Path
from typing import cast

import pytest

from d2d.tenant_runtime import TenantResourceRegistry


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
            },
            {
                "tenant_id": "tenant-b",
                "catalog": "tenant-b/catalog.duckdb",
                "evidence": "tenant-b/evidence.sqlite",
                "decision_trace": "tenant-b/decision-trace.sqlite",
                "query_history": "tenant-b/query-history.sqlite",
                "recovery_root": "tenant-b/recovery",
            },
        ],
    }


def _root(tmp_path: Path) -> Path:
    root = tmp_path.resolve() / "tenant-data"
    root.mkdir(mode=0o700)
    if os.name != "nt":
        root.chmod(0o700)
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
    tenants = _document(root)["tenants"]
    assert isinstance(tenants, list)
    tenants[1]["evidence"] = tenants[0]["evidence"]

    with pytest.raises(ValueError, match="resource path collision"):
        TenantResourceRegistry.from_document(_document(root, tenants))


def test_registry_rejects_overlapping_resource_paths(tmp_path: Path) -> None:
    root = _root(tmp_path)
    tenants = _document(root)["tenants"]
    assert isinstance(tenants, list)
    tenants[0]["recovery_root"] = "tenant-a"

    with pytest.raises(ValueError, match="overlapping resource paths"):
        TenantResourceRegistry.from_document(_document(root, tenants))


def test_registry_rejects_symlink_components(tmp_path: Path) -> None:
    root = _root(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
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

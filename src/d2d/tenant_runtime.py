"""Validated operator-managed tenant resource mappings.

This module validates resource ownership metadata only. It does not construct
services, open catalogs, or claim runtime isolation; callers must keep the
single-tenant identity guard enabled until every interface and store uses these
mappings end to end.
"""
from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, cast

TENANT_RESOURCE_SCHEMA_VERSION = 1
_TENANT_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_MAX_CONFIG_BYTES = 65_536
_TENANT_FIELDS = frozenset(
    {
        "tenant_id",
        "catalog",
        "evidence",
        "decision_trace",
        "query_history",
        "recovery_root",
    }
)


def _mapping(value: object, field: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{field} must be an object")
    return cast(dict[str, Any], value)


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("tenant resource configuration contains a duplicate JSON key")
        result[key] = value
    return result


def _tenant_id(value: object) -> str:
    if not isinstance(value, str) or not _TENANT_ID.fullmatch(value):
        raise ValueError("tenant_id is invalid")
    return value


def _absolute_storage_root(value: object) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("storage_root must be an absolute directory path")
    supplied = Path(value)
    if not supplied.is_absolute():
        raise ValueError("storage_root must be an absolute directory path")
    for component in reversed((*supplied.parents, supplied)):
        if component.is_symlink():
            raise ValueError("storage_root must not contain symlink components")
    if not supplied.exists() or not supplied.is_dir():
        raise ValueError("storage_root must be an existing directory")
    resolved = supplied.resolve(strict=True)
    metadata = resolved.stat()
    if os.name != "nt" and metadata.st_mode & 0o022:
        raise PermissionError("storage_root must not be group/other writable")
    return resolved


def _resource_path(root: Path, value: object, field: str, *, directory: bool) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a non-empty relative path")
    relative = Path(value)
    if relative.is_absolute() or not relative.parts or any(
        part in {"", ".", ".."} for part in relative.parts
    ):
        raise ValueError(f"{field} must be a safe relative path beneath storage_root")
    candidate = root / relative
    for component in reversed((*candidate.parents, candidate)):
        if component.is_symlink():
            raise ValueError(f"{field} must not contain symlink components")
    resolved = candidate.resolve(strict=False)
    if not resolved.is_relative_to(root):
        raise ValueError(f"{field} escapes storage_root")
    if resolved.exists():
        if directory and not resolved.is_dir():
            raise ValueError(f"{field} must resolve to a directory")
        if not directory and not resolved.is_file():
            raise ValueError(f"{field} must resolve to a regular file")
    return resolved


@dataclass(frozen=True, slots=True)
class TenantStorePaths:
    """Immutable resource paths explicitly assigned to one tenant."""

    tenant_id: str
    catalog: Path
    evidence: Path
    decision_trace: Path
    query_history: Path
    recovery_root: Path


@dataclass(frozen=True, slots=True, init=False)
class TenantResourceRegistry:
    """Immutable, collision-free map of tenant IDs to explicit resource paths.

    This registry is not an authentication mechanism and does not by itself
    isolate runtime objects. It is a validated configuration primitive for the
    later service-factory and request-routing integration.
    """

    storage_root: Path
    _tenants: Mapping[str, TenantStorePaths]

    def __init__(
        self,
        *,
        storage_root: Path,
        tenants: Mapping[str, TenantStorePaths],
    ) -> None:
        object.__setattr__(self, "storage_root", storage_root)
        object.__setattr__(self, "_tenants", MappingProxyType(dict(tenants)))

    @classmethod
    def from_document(cls, document: object) -> TenantResourceRegistry:
        value = _mapping(document, "tenant resource configuration")
        if frozenset(value) != frozenset({"schema_version", "storage_root", "tenants"}):
            raise ValueError("tenant resource configuration fields are incomplete or unexpected")
        version = value["schema_version"]
        if isinstance(version, bool) or not isinstance(version, int):
            raise ValueError("tenant resource schema_version is invalid")
        if version != TENANT_RESOURCE_SCHEMA_VERSION:
            raise ValueError("unsupported tenant resource schema_version")

        root = _absolute_storage_root(value["storage_root"])
        raw_tenants = value["tenants"]
        if not isinstance(raw_tenants, list) or not raw_tenants:
            raise ValueError("tenants must be a non-empty array")

        tenants: dict[str, TenantStorePaths] = {}
        all_paths: dict[Path, str] = {}
        for index, raw in enumerate(cast(list[object], raw_tenants)):
            item = _mapping(raw, f"tenants[{index}]")
            if frozenset(item) != _TENANT_FIELDS:
                raise ValueError(f"tenants[{index}] fields are incomplete or unexpected")
            tenant_id = _tenant_id(item["tenant_id"])
            if tenant_id in tenants:
                raise ValueError("tenant IDs must be unique")
            paths = TenantStorePaths(
                tenant_id=tenant_id,
                catalog=_resource_path(root, item["catalog"], "catalog", directory=False),
                evidence=_resource_path(root, item["evidence"], "evidence", directory=False),
                decision_trace=_resource_path(
                    root, item["decision_trace"], "decision_trace", directory=False
                ),
                query_history=_resource_path(
                    root, item["query_history"], "query_history", directory=False
                ),
                recovery_root=_resource_path(
                    root, item["recovery_root"], "recovery_root", directory=True
                ),
            )
            for field in ("catalog", "evidence", "decision_trace", "query_history", "recovery_root"):
                path = getattr(paths, field)
                if path in all_paths:
                    raise ValueError(
                        f"resource path collision between {all_paths[path]} and {tenant_id}.{field}"
                    )
                for existing, owner in all_paths.items():
                    if path in existing.parents or existing in path.parents:
                        raise ValueError(
                            f"overlapping resource paths between {owner} and {tenant_id}.{field}"
                        )
                all_paths[path] = f"{tenant_id}.{field}"
            tenants[tenant_id] = paths

        return cls(storage_root=root, tenants=tenants)

    @classmethod
    def from_json(cls, raw: str) -> TenantResourceRegistry:
        if len(raw.encode("utf-8")) > _MAX_CONFIG_BYTES:
            raise ValueError("tenant resource configuration exceeds the 64 KiB size limit")
        try:
            document: object = json.loads(raw, object_pairs_hook=_unique_object)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise ValueError("tenant resource configuration must be valid JSON") from exc
        return cls.from_document(document)

    @property
    def tenant_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._tenants))

    def resolve(self, tenant_id: str) -> TenantStorePaths:
        """Resolve only an explicitly configured tenant; there is no fallback."""
        key = _tenant_id(tenant_id)
        try:
            return self._tenants[key]
        except KeyError as exc:
            raise ValueError("tenant has no explicit resource mapping") from exc

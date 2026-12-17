"""Linux tenant resource mapping and isolated REST runtime ownership.

The registry validates owner-protected paths; TenantServicePool constructs
one independent service/store set per tenant. Browser, MCP, Windows, and
multi-replica tenant routing remain outside this module's supported boundary.
"""
from __future__ import annotations

import importlib
import json
import os
import re
import stat
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from threading import RLock
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, cast

from d2d.protocols import AdapterCapabilities

if TYPE_CHECKING:
    from d2d.application import CopilotService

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
        "journal_archive_root",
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
    if sys.platform != "linux":
        raise PermissionError("tenant resource mode currently requires Linux ownership and permission guarantees")
    resolved = supplied.resolve(strict=True)
    metadata = resolved.stat()
    if metadata.st_uid != os.getuid() or (metadata.st_mode & 0o777) != 0o700:
        raise PermissionError("storage_root must be owned by the service user and inaccessible to group/other users")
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
    journal_archive_root: Path


@dataclass(frozen=True, slots=True, init=False)
class TenantResourceRegistry:
    """Immutable, collision-free map of tenant IDs to explicit resource paths.

    This registry is not an authentication mechanism. It maps explicit tenant
    IDs to distinct store paths; TenantServicePool owns the runtime objects.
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
        raw_tenants_value = value["tenants"]
        if not isinstance(raw_tenants_value, list):
            raise ValueError("tenants must be a non-empty array with at most 32 entries")
        raw_tenants = cast(list[object], raw_tenants_value)
        if not raw_tenants or len(raw_tenants) > 32:
            raise ValueError("tenants must be a non-empty array with at most 32 entries")

        tenants: dict[str, TenantStorePaths] = {}
        all_paths: dict[Path, str] = {
            root / ".d2d-process-owner.lock": "runtime process ownership lock"
        }
        all_file_inodes: dict[tuple[int, int], str] = {}
        for index, raw in enumerate(raw_tenants):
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
                journal_archive_root=_resource_path(
                    root, item["journal_archive_root"], "journal_archive_root", directory=True
                ),
            )
            for field in ("catalog", "evidence", "decision_trace", "query_history", "recovery_root", "journal_archive_root"):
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
                if field not in {"recovery_root", "journal_archive_root"} and path.exists():
                    metadata = path.stat()
                    inode = (metadata.st_dev, metadata.st_ino)
                    owner = all_file_inodes.get(inode)
                    if owner is not None:
                        raise ValueError(
                            f"hard-linked resource collision between {owner} and {tenant_id}.{field}"
                        )
                    all_file_inodes[inode] = f"{tenant_id}.{field}"
            tenants[tenant_id] = paths

        return cls(storage_root=root, tenants=tenants)

    @classmethod
    def from_file(cls, path: str | Path) -> TenantResourceRegistry:
        """Read a bounded owner-protected registry without following symlinks."""
        supplied = Path(path)
        descriptor: int | None = None
        try:
            before = supplied.lstat()
            if stat.S_ISLNK(before.st_mode) or not stat.S_ISREG(before.st_mode):
                raise ValueError("tenant resource configuration must be a regular non-symlink file")
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
            descriptor = os.open(supplied, flags)
            opened = os.fstat(descriptor)
            if (before.st_dev, before.st_ino) != (opened.st_dev, opened.st_ino):
                raise ValueError("tenant resource configuration changed while it was opened")
            if opened.st_size > _MAX_CONFIG_BYTES:
                raise ValueError("tenant resource configuration exceeds the 64 KiB size limit")
            if os.name == "posix" and (
                opened.st_uid != os.getuid() or opened.st_mode & 0o077
            ):
                raise PermissionError(
                    "tenant resource configuration must be service-owned and mode 0600 or stricter"
                )
            with os.fdopen(descriptor, "rb") as stream:
                descriptor = None
                content = stream.read(_MAX_CONFIG_BYTES + 1)
            if len(content) > _MAX_CONFIG_BYTES:
                raise ValueError("tenant resource configuration exceeds the 64 KiB size limit")
            raw = content.decode("utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise ValueError("tenant resource configuration could not be read safely") from exc
        finally:
            if descriptor is not None:
                os.close(descriptor)
        return cls.from_json(raw)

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

    def resolve(
        self, tenant_id: str, *, allow_missing_catalog: bool = False
    ) -> TenantStorePaths:
        """Resolve a tenant and re-check path safety; provisioning may allow a missing catalog."""
        key = _tenant_id(tenant_id)
        try:
            paths = self._tenants[key]
        except KeyError as exc:
            raise ValueError("tenant has no explicit resource mapping") from exc
        root = _absolute_storage_root(str(self.storage_root))
        inode_owners: dict[tuple[int, int], str] = {}
        for owner_tenant, owner_paths in self._tenants.items():
            for field in ("catalog", "evidence", "decision_trace", "query_history",
                          "recovery_root", "journal_archive_root"):
                path = getattr(owner_paths, field)
                for component in reversed((*path.parents, path)):
                    if component.is_symlink():
                        raise ValueError(f"{owner_tenant}.{field} path became a symlink")
                resolved = path.resolve(strict=False)
                if not resolved.is_relative_to(root):
                    raise ValueError(f"{owner_tenant}.{field} path escapes storage_root")
                if field in {"recovery_root", "journal_archive_root"}:
                    if not resolved.is_dir():
                        raise ValueError(f"{owner_tenant}.{field} must remain an existing directory")
                elif field == "catalog":
                    if not resolved.is_file() and not (
                        allow_missing_catalog and not resolved.exists()
                    ):
                        raise ValueError(f"{owner_tenant}.catalog must remain an existing regular file")
                elif resolved.exists() and not resolved.is_file():
                    raise ValueError(f"{owner_tenant}.{field} must resolve to a regular file")
                if field not in {"recovery_root", "journal_archive_root"} and resolved.exists():
                    metadata = resolved.stat()
                    inode = (metadata.st_dev, metadata.st_ino)
                    previous_owner = inode_owners.get(inode)
                    current_owner = f"{owner_tenant}.{field}"
                    if previous_owner is not None and previous_owner != current_owner:
                        raise ValueError(
                            f"hard-linked resource collision between {previous_owner} and {current_owner}"
                        )
                    inode_owners[inode] = current_owner

            provenance_path = owner_paths.catalog.with_name(
                owner_paths.catalog.name + ".provenance.json"
            )
            for component in reversed((*provenance_path.parents, provenance_path)):
                if component.is_symlink():
                    raise ValueError(
                        f"{owner_tenant}.catalog provenance path became a symlink"
                    )
            resolved_provenance = provenance_path.resolve(strict=False)
            if not resolved_provenance.is_relative_to(root):
                raise ValueError(
                    f"{owner_tenant}.catalog provenance path escapes storage_root"
                )
            for other_tenant, other_paths in self._tenants.items():
                for field in (
                    "catalog",
                    "evidence",
                    "decision_trace",
                    "query_history",
                    "recovery_root",
                    "journal_archive_root",
                ):
                    if resolved_provenance == getattr(other_paths, field).resolve(
                        strict=False
                    ):
                        raise ValueError(
                            f"{owner_tenant}.catalog provenance path collides with "
                            f"{other_tenant}.{field}"
                        )
            if resolved_provenance.exists():
                if not resolved_provenance.is_file():
                    raise ValueError(
                        f"{owner_tenant}.catalog provenance must be a regular file"
                    )
                metadata = resolved_provenance.stat()
                inode = (metadata.st_dev, metadata.st_ino)
                previous_owner = inode_owners.get(inode)
                current_owner = f"{owner_tenant}.catalog_provenance"
                if previous_owner is not None and previous_owner != current_owner:
                    raise ValueError(
                        f"hard-linked resource collision between {previous_owner} "
                        f"and {current_owner}"
                    )
                inode_owners[inode] = current_owner
        return paths


class TenantProcessLock:
    """Hold one Linux-kernel advisory lock for a tenant storage root.

    This rejects a second local process on filesystems with working flock
    semantics. It is not a distributed lease or a cross-host fencing token.
    """

    def __init__(self, storage_root: Path) -> None:
        if sys.platform != "linux":
            raise PermissionError("tenant process ownership currently requires Linux flock semantics")
        self._fcntl = cast(Any, importlib.import_module("fcntl"))
        lock_path = storage_root / ".d2d-process-owner.lock"
        flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
        try:
            descriptor = os.open(lock_path, flags, 0o600)
        except OSError as exc:
            raise PermissionError("tenant process ownership lock could not be opened safely") from exc
        try:
            metadata = os.fstat(descriptor)
            if (
                not stat.S_ISREG(metadata.st_mode)
                or metadata.st_uid != os.getuid()
                or (metadata.st_mode & 0o077) != 0
                or metadata.st_nlink != 1
            ):
                raise PermissionError(
                    "tenant process ownership lock must be a service-owned, mode-0600 regular file"
                )
            try:
                self._fcntl.flock(descriptor, self._fcntl.LOCK_EX | self._fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise RuntimeError(
                    "another D2D process already owns this tenant storage root"
                ) from exc
        except Exception:
            os.close(descriptor)
            raise
        self._descriptor: int | None = descriptor

    def close(self) -> None:
        descriptor = self._descriptor
        if descriptor is None:
            return
        self._descriptor = None
        try:
            self._fcntl.flock(descriptor, self._fcntl.LOCK_UN)
        finally:
            os.close(descriptor)

    def __enter__(self) -> TenantProcessLock:
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.close()


class TenantServicePool:
    """Own one independent CopilotService and store set per configured tenant.

    Runtime objects are never shared between tenant IDs. The pool uses a local
    process-owner lock to exclude a second process on the same host/storage root;
    it is not a distributed or cross-host coordination mechanism.
    """

    def __init__(
        self,
        registry: TenantResourceRegistry,
        *,
        provider: str = "rules",
        model: str = "qwen3:8b",
        history_max_records: int | None = None,
        ollama_timeout_seconds: float = 30.0,
        isolated_worker: bool = False,
        sandbox_image: str | None = None,
        storage_backend: str = "sqlite",
        postgres_dsn: str | None = None,
        postgres_lease_seconds: int = 30,
    ) -> None:
        if storage_backend not in {"sqlite", "postgres"}:
            raise ValueError("storage_backend must be 'sqlite' or 'postgres'")
        if storage_backend == "postgres":
            if not isinstance(postgres_dsn, str) or not postgres_dsn.strip():
                raise ValueError("PostgreSQL tenant pool requires a non-empty server-side DSN")
            lease_seconds_value: object = postgres_lease_seconds
            if (
                isinstance(lease_seconds_value, bool)
                or not isinstance(lease_seconds_value, int)
                or not 1 <= lease_seconds_value <= 3600
            ):
                raise ValueError("PostgreSQL lease seconds must be an integer between 1 and 3600")
        elif postgres_dsn is not None:
            raise ValueError("PostgreSQL DSN requires storage_backend='postgres'")
        self._registry = registry
        self._storage_backend = storage_backend
        self._postgres_dsn = postgres_dsn
        self._postgres_lease_seconds = postgres_lease_seconds
        self._provider = provider
        self._model = model
        self._history_max_records = history_max_records
        self._ollama_timeout_seconds = ollama_timeout_seconds
        self._isolated_worker = isolated_worker
        self._sandbox_image = sandbox_image
        self._lock = RLock()
        self._services: dict[str, CopilotService] = {}
        self._closed = False
        root = _absolute_storage_root(str(registry.storage_root))
        self._process_lock = TenantProcessLock(root)

    @property
    def tenant_ids(self) -> tuple[str, ...]:
        return self._registry.tenant_ids

    @property
    def capabilities(self) -> AdapterCapabilities:
        """Declare the process-local tenant boundary provided by this pool."""
        limitations = [
            "Tenant routing is enforced by authenticated Engine contexts within one process.",
            "The pool's local process-owner lock remains mandatory; multi-replica/active-active is not supported (see #276).",
        ]
        if self._storage_backend == "postgres":
            limitations.append(
                "PostgreSQL fences Evidence, DecisionTrace, and Query History only; the DuckDB catalog and artifact publication are not covered."
            )
        else:
            limitations.append("Underlying DuckDB and SQLite adapters are not independently tenant-scoped.")
        return AdapterCapabilities(
            adapter_id="d2d.tenant-service-pool",
            version="1",
            tenant_scoping=True,
            bounded_execution=True,
            isolation_scope="process",
            limitations=tuple(limitations),
        )

    def resolve(self, tenant_id: str) -> CopilotService:
        """Return the service whose catalog and journals all belong to tenant_id."""
        with self._lock:
            if self._closed:
                raise RuntimeError("tenant service pool is closed")
            key = _tenant_id(tenant_id)
            if key in self._services:
                return self._services[key]
            paths = self._registry.resolve(key)
            from d2d.application import build_service

            service = build_service(
                catalog_path=str(paths.catalog),
                evidence_path=str(paths.evidence),
                trace_path=str(paths.decision_trace),
                history_path=str(paths.query_history),
                journal_archive_dir=paths.journal_archive_root,
                storage_backend=self._storage_backend,
                postgres_dsn=self._postgres_dsn,
                postgres_tenant_id=key if self._storage_backend == "postgres" else None,
                postgres_lease_seconds=self._postgres_lease_seconds,
                provider=self._provider,
                model=self._model,
                history_max_records=self._history_max_records,
                ollama_timeout_seconds=self._ollama_timeout_seconds,
                isolated_worker=self._isolated_worker,
                sandbox_image=self._sandbox_image,
            )
            self._services[key] = service
            return service

    def storage_usage_summary(self, tenant_id: str) -> dict[str, object]:
        """Return path-redacted logical storage measurements for one tenant."""
        with self._lock:
            if self._closed:
                raise RuntimeError("tenant service pool is closed")
            try:
                paths = self._registry.resolve(_tenant_id(tenant_id))
            except (OSError, ValueError):
                return {
                    "status": "unavailable",
                    "measurement": "logical_file_bytes",
                    "reason": "tenant_resource_mapping_unavailable",
                }
            if self._storage_backend == "postgres":
                return {
                    "status": "unavailable",
                    "measurement": "postgresql_logical_bytes",
                    "storage_backend": "postgres",
                    "reason": "postgresql_database_size_reporting_not_supported",
                }
            root = self._registry.storage_root
        from d2d.resource_usage import inspect_tenant_usage

        artifacts: dict[str, str | Path] = {
            "catalog": paths.catalog.relative_to(root),
            "catalog_provenance": paths.catalog.with_name(
                paths.catalog.name + ".provenance.json"
            ).relative_to(root),
            "evidence_journal": paths.evidence.relative_to(root),
            "decision_trace_journal": paths.decision_trace.relative_to(root),
            "query_history": paths.query_history.relative_to(root),
            "recovery_bundles": paths.recovery_root.relative_to(root),
            "journal_archives": paths.journal_archive_root.relative_to(root),
        }
        try:
            usage = inspect_tenant_usage(root, artifacts)
        except (OSError, ValueError):
            return {
                "status": "unavailable",
                "measurement": "logical_file_bytes",
                "reason": "tenant_storage_measurement_failed",
            }
        return {
            "status": "measured",
            "measurement": "logical_file_bytes",
            "total_logical_bytes": usage["total_logical_bytes"],
            "total_regular_files": usage["total_regular_files"],
            "limitations": [
                "Logical file lengths; allocated blocks and filesystem metadata are excluded.",
                "This is a point-in-time measurement, not a physical capacity reservation.",
            ],
        }

    def validate_all(self) -> None:
        """Open every configured tenant before accepting traffic; fail startup closed."""
        for tenant_id in self.tenant_ids:
            self.resolve(tenant_id)

    def close(self) -> None:
        """Close all tenant services without leaving one tenant's store open."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            services = tuple(self._services.values())
            self._services.clear()
        errors: list[Exception] = []
        try:
            for service in services:
                try:
                    service.close()
                except Exception as exc:
                    errors.append(exc)
        finally:
            self._process_lock.close()
        if errors:
            raise RuntimeError("one or more tenant services failed to close") from errors[0]

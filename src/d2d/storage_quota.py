"""Fail-closed, process-local admission control for tenant storage writes.

The controller coordinates callers in one process. It is not a filesystem-wide
reservation and must only be used with the supported single-process tenant
storage topology.
"""
from __future__ import annotations

import json
import os
import re
import stat
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from types import MappingProxyType
from typing import Any, cast

from d2d.resource_usage import inspect_tenant_usage

_MAX_BYTES = (1 << 63) - 1
_TENANT_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")


def _positive_bytes(value: object, field: str, *, allow_zero: bool = False) -> int:
    minimum = 0 if allow_zero else 1
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or value < minimum
        or value > _MAX_BYTES
    ):
        qualifier = "non-negative" if allow_zero else "positive"
        raise ValueError(f"{field} must be a {qualifier} integer")
    return value


@dataclass(frozen=True, slots=True)
class StorageQuotaPolicy:
    """Versioned logical-byte ceilings, with an optional per-tenant override."""

    default_limit_bytes: int
    tenant_limits: Mapping[str, int]

    def __post_init__(self) -> None:
        _positive_bytes(self.default_limit_bytes, "default_limit_bytes")
        normalized: dict[str, int] = {}
        for tenant_id, limit in self.tenant_limits.items():
            if not _TENANT_ID.fullmatch(tenant_id):
                raise ValueError("tenant_limits contains an invalid tenant ID")
            normalized[tenant_id] = _positive_bytes(
                limit, f"tenant_limits.{tenant_id}"
            )
        object.__setattr__(self, "tenant_limits", MappingProxyType(normalized))

    @classmethod
    def from_file(cls, path: str | Path) -> StorageQuotaPolicy:
        """Load a bounded owner-controlled JSON policy with duplicate-key rejection."""
        policy_path = Path(path).expanduser()
        if policy_path.is_symlink() or not policy_path.is_file():
            raise ValueError("quota policy must be an existing non-symlink regular file")
        metadata = policy_path.stat()
        if os.name == "posix" and stat.S_IMODE(metadata.st_mode) & 0o077:
            raise ValueError("quota policy file must be owner-only (mode 0600)")
        if metadata.st_size > 64 * 1024:
            raise ValueError("quota policy file must not exceed 64 KiB")

        def reject_duplicate_keys(
            pairs: list[tuple[str, object]],
        ) -> dict[str, object]:
            document: dict[str, object] = {}
            for key, value in pairs:
                if key in document:
                    raise ValueError(f"duplicate quota policy JSON key: {key}")
                document[key] = value
            return document

        document = json.loads(
            policy_path.read_text(encoding="utf-8"),
            object_pairs_hook=reject_duplicate_keys,
        )
        return cls.from_document(document)

    @classmethod
    def from_document(cls, document: object) -> StorageQuotaPolicy:
        if not isinstance(document, dict):
            raise ValueError("storage quota policy must be an object")
        fields = cast(dict[str, object], document)
        if set(fields) != {"schema_version", "default_limit_bytes", "tenant_limits"}:
            raise ValueError("storage quota policy fields are incomplete or unexpected")
        version = fields["schema_version"]
        if isinstance(version, bool) or not isinstance(version, int) or version != 1:
            raise ValueError("unsupported storage quota policy schema_version")
        default_limit = _positive_bytes(
            fields["default_limit_bytes"], "default_limit_bytes"
        )
        raw_limits = fields["tenant_limits"]
        if not isinstance(raw_limits, dict):
            raise ValueError("tenant_limits must be an object")
        limits: dict[str, int] = {}
        for raw_tenant_id, limit in cast(dict[object, object], raw_limits).items():
            if not isinstance(raw_tenant_id, str) or not _TENANT_ID.fullmatch(raw_tenant_id):
                raise ValueError("tenant_limits contains an invalid tenant ID")
            limits[raw_tenant_id] = _positive_bytes(
                limit, f"tenant_limits.{raw_tenant_id}"
            )
        return cls(default_limit_bytes=default_limit, tenant_limits=limits)

    def limit_for(self, tenant_id: str) -> int:
        if not _TENANT_ID.fullmatch(tenant_id):
            raise ValueError("tenant_id is invalid")
        return self.tenant_limits.get(tenant_id, self.default_limit_bytes)


class StorageQuotaExceededError(ValueError):
    """A requested write or staged artifact exceeds its tenant storage reservation."""


class StorageReservation:
    """One idempotently releasable reservation held by an admission controller."""

    def __init__(
        self,
        controller: StorageAdmissionController,
        tenant_id: str,
        root: str | Path,
        artifacts: dict[str, str | Path],
        amount: int,
    ) -> None:
        self._controller = controller
        self._tenant_id = tenant_id
        self._root = root
        self._artifacts = dict(artifacts)
        self.amount_bytes = amount
        self._released = False
        self._lock = Lock()

    def extend(self, additional_bytes: int) -> None:
        """Atomically increase this reservation after a write is proven necessary."""
        amount = _positive_bytes(additional_bytes, "additional_bytes", allow_zero=True)
        with self._lock:
            if self._released:
                raise RuntimeError("cannot extend a released storage reservation")
            self._controller.extend_reservation(
                self._tenant_id, self._root, self._artifacts, amount
            )
            self.amount_bytes += amount

    def ensure_covers(self, actual_bytes: int, operation: str) -> None:
        """Fail before publication when staged bytes exceed this reservation."""
        actual = _positive_bytes(actual_bytes, "actual_bytes", allow_zero=True)
        with self._lock:
            if self._released:
                raise RuntimeError("cannot verify a released storage reservation")
            if actual > self.amount_bytes:
                raise StorageQuotaExceededError(
                    f"{operation} exceeded its reserved tenant storage "
                    f"(reserved_bytes={self.amount_bytes}, actual_bytes={actual})"
                )

    def release(self) -> None:
        """Release capacity after a failed or completed publication."""
        with self._lock:
            if self._released:
                return
            self._controller.release_reservation(self._tenant_id, self.amount_bytes)
            self._released = True

    def __enter__(self) -> StorageReservation:
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.release()


class StorageAdmissionController:
    """Reserve tenant storage capacity against measured usage and in-process writers.

    The caller must reserve before staging/publishing a write, then release the
    reservation only after a successful publication or a fully rolled-back
    failure. The next admission measures committed bytes again. This is not a
    cross-process or filesystem-wide quota.
    """

    def __init__(self, policy: StorageQuotaPolicy) -> None:
        self._policy = policy
        self._lock = Lock()
        self._reserved: dict[str, int] = {}

    def reserve(
        self,
        tenant_id: str,
        root: str | Path,
        artifacts: dict[str, str | Path],
        requested_bytes: int,
    ) -> StorageReservation:
        amount = _positive_bytes(requested_bytes, "requested_bytes", allow_zero=True)
        limit = self._policy.limit_for(tenant_id)
        with self._lock:
            reserved = self._reserved.get(tenant_id, 0)
            if amount:
                report: dict[str, Any] = inspect_tenant_usage(root, artifacts)
                used = report["total_logical_bytes"]
                remaining = limit - used - reserved
                if amount > remaining:
                    raise StorageQuotaExceededError(
                        "tenant storage quota exceeded "
                        f"(limit_bytes={limit}, used_bytes={used}, "
                        f"reserved_bytes={reserved}, requested_bytes={amount}, "
                        f"remaining_bytes={max(0, remaining)})"
                    )
            self._reserved[tenant_id] = reserved + amount
        return StorageReservation(self, tenant_id, root, artifacts, amount)

    def extend_reservation(
        self,
        tenant_id: str,
        root: str | Path,
        artifacts: dict[str, str | Path],
        amount: int,
    ) -> None:
        if amount == 0:
            return
        limit = self._policy.limit_for(tenant_id)
        with self._lock:
            report: dict[str, Any] = inspect_tenant_usage(root, artifacts)
            used = report["total_logical_bytes"]
            reserved = self._reserved.get(tenant_id, 0)
            remaining = limit - used - reserved
            if amount > remaining:
                raise StorageQuotaExceededError(
                    "tenant storage quota exceeded "
                    f"(limit_bytes={limit}, used_bytes={used}, "
                    f"reserved_bytes={reserved}, requested_bytes={amount}, "
                    f"remaining_bytes={max(0, remaining)})"
                )
            self._reserved[tenant_id] = reserved + amount

    def release_reservation(self, tenant_id: str, amount: int) -> None:
        with self._lock:
            current = self._reserved.get(tenant_id, 0)
            if amount > current:
                raise RuntimeError("storage reservation accounting is inconsistent")
            remaining = current - amount
            if remaining:
                self._reserved[tenant_id] = remaining
            else:
                self._reserved.pop(tenant_id, None)

    def reserved_bytes(self, tenant_id: str) -> int:
        """Return in-process outstanding reservations for one tenant."""
        self._policy.limit_for(tenant_id)
        with self._lock:
            return self._reserved.get(tenant_id, 0)


__all__ = [
    "StorageAdmissionController",
    "StorageQuotaPolicy",
    "StorageQuotaExceededError",
    "StorageReservation",
]

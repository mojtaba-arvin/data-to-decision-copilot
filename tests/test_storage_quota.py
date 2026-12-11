from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest

from d2d.storage_quota import StorageAdmissionController, StorageQuotaPolicy, StorageReservation


def policy(limit: int = 10) -> StorageQuotaPolicy:
    return StorageQuotaPolicy.from_document({
        "schema_version": 1,
        "default_limit_bytes": limit,
        "tenant_limits": {"tenant-a": limit},
    })


@pytest.mark.parametrize("value", [True, 0, -1, 1.5, "10", 1 << 64])
def test_quota_policy_rejects_invalid_limits(value: object) -> None:
    with pytest.raises(ValueError):
        StorageQuotaPolicy.from_document({
            "schema_version": 1,
            "default_limit_bytes": value,
            "tenant_limits": {},
        })


def test_quota_policy_rejects_non_integer_schema_version() -> None:
    with pytest.raises(ValueError, match="schema_version"):
        StorageQuotaPolicy.from_document({
            "schema_version": 1.0,
            "default_limit_bytes": 10,
            "tenant_limits": {},
        })


def test_quota_policy_rejects_unknown_fields_and_invalid_tenant_ids() -> None:
    with pytest.raises(ValueError, match="fields"):
        StorageQuotaPolicy.from_document({
            "schema_version": 1,
            "default_limit_bytes": 10,
            "tenant_limits": {},
            "enabled": True,
        })
    with pytest.raises(ValueError, match="tenant ID"):
        StorageQuotaPolicy.from_document({
            "schema_version": 1,
            "default_limit_bytes": 10,
            "tenant_limits": {"../outside": 5},
        })
    with pytest.raises(ValueError, match="tenant ID"):
        StorageQuotaPolicy.from_document({
            "schema_version": 1,
            "default_limit_bytes": 10,
            "tenant_limits": {1: 5},
        })


def test_admission_accepts_at_limit_and_denies_above_limit(tmp_path: Path) -> None:
    root = tmp_path / "tenant"
    root.mkdir()
    (root / "catalog.duckdb").write_bytes(b"1234")
    controller = StorageAdmissionController(policy(10))

    reservation = controller.reserve(
        "tenant-a", root, {"catalog": "catalog.duckdb"}, 6
    )
    assert controller.reserved_bytes("tenant-a") == 6
    with pytest.raises(ValueError, match="remaining_bytes=0"):
        controller.reserve("tenant-a", root, {"catalog": "catalog.duckdb"}, 1)
    reservation.release()
    reservation.release()
    assert controller.reserved_bytes("tenant-a") == 0


def test_admission_counts_existing_usage_and_reservations(tmp_path: Path) -> None:
    root = tmp_path / "tenant"
    root.mkdir()
    (root / "catalog.duckdb").write_bytes(b"123")
    controller = StorageAdmissionController(policy(10))
    first = controller.reserve("tenant-a", root, {"catalog": "catalog.duckdb"}, 4)
    second = controller.reserve("tenant-a", root, {"catalog": "catalog.duckdb"}, 3)
    with pytest.raises(ValueError, match="remaining_bytes=0"):
        controller.reserve("tenant-a", root, {"catalog": "catalog.duckdb"}, 1)
    first.release()
    second.release()


def test_concurrent_reservations_never_exceed_limit(tmp_path: Path) -> None:
    root = tmp_path / "tenant"
    root.mkdir()
    controller = StorageAdmissionController(policy(10))
    barrier = Barrier(8)
    reservations: list[StorageReservation] = []

    def attempt(_: int) -> bool:
        barrier.wait()
        try:
            reservation = controller.reserve("tenant-a", root, {}, 2)
        except ValueError:
            return False
        reservations.append(reservation)
        return True

    with ThreadPoolExecutor(max_workers=8) as pool:
        accepted = list(pool.map(attempt, range(8)))
    assert sum(accepted) == 5
    assert controller.reserved_bytes("tenant-a") == 10
    for reservation in reservations:
        reservation.release()
    assert controller.reserved_bytes("tenant-a") == 0


def test_measurement_failure_fails_closed(tmp_path: Path) -> None:
    root = tmp_path / "tenant"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.write_bytes(b"private")
    (root / "escape").symlink_to(outside)
    controller = StorageAdmissionController(policy(100))
    with pytest.raises(ValueError, match="symlink"):
        controller.reserve("tenant-a", root, {"archive": "escape"}, 1)


def test_tenants_have_independent_reservations(tmp_path: Path) -> None:
    root = tmp_path / "tenant"
    root.mkdir()
    controller = StorageAdmissionController(policy(5))
    a = controller.reserve("tenant-a", root, {}, 5)
    b = controller.reserve("tenant-b", root, {}, 5)
    assert controller.reserved_bytes("tenant-a") == 5
    assert controller.reserved_bytes("tenant-b") == 5
    a.release()
    b.release()



def test_quota_policy_file_requires_owner_only_bounded_unique_json(
    tmp_path: Path,
) -> None:
    policy_path = tmp_path / "quota.json"
    policy_path.write_text(
        '{"schema_version":1,"default_limit_bytes":10,"tenant_limits":{}}',
        encoding="utf-8",
    )
    if os.name == "posix":
        policy_path.chmod(0o644)
        with pytest.raises(ValueError, match="owner-only"):
            StorageQuotaPolicy.from_file(policy_path)

    policy_path.chmod(0o600)
    assert StorageQuotaPolicy.from_file(policy_path).default_limit_bytes == 10

    policy_path.write_text(
        '{"schema_version":1,"default_limit_bytes":10,'
        '"default_limit_bytes":20,"tenant_limits":{}}',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="duplicate quota policy JSON key"):
        StorageQuotaPolicy.from_file(policy_path)



def test_admission_accepts_requests_below_the_tenant_limit(
    tmp_path: Path,
) -> None:
    root = tmp_path / "tenant"
    root.mkdir()
    controller = StorageAdmissionController(policy(10))

    reservation = controller.reserve("tenant-a", root, {}, 9)
    assert controller.reserved_bytes("tenant-a") == 9
    reservation.release()
    assert controller.reserved_bytes("tenant-a") == 0

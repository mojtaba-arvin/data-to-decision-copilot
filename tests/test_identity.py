from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from d2d.identity import (
    IdentityConfigurationError,
    IdentityRegistry,
    token_sha256,
)


def _document(*, tenant: str = "tenant-a", active: bool = True) -> str:
    return json.dumps({
        "version": 1,
        "principals": [{
            "principal_id": "operator-1",
            "tenant_id": tenant,
            "token_sha256": token_sha256("a" * 40),
            "roles": ["schema:read", "query:execute"],
            "active": active,
        }],
    })


def test_authenticates_hashed_token_and_exposes_only_principal_metadata() -> None:
    registry = IdentityRegistry.from_json(_document())
    principal = registry.authenticate("a" * 40)
    assert principal is not None
    assert principal.principal_id == "operator-1"
    assert principal.tenant_id == "tenant-a"
    assert principal.roles == frozenset({"schema:read", "query:execute"})
    assert registry.authenticate("b" * 40) is None
    assert registry.authenticate(None) is None


def test_revoked_principal_is_not_authenticated() -> None:
    registry = IdentityRegistry.from_json(_document(active=False))
    assert registry.authenticate("a" * 40) is None


def test_registry_preserves_explicit_multiple_tenant_membership() -> None:
    first = json.loads(_document())
    second = json.loads(_document(tenant="tenant-b"))
    second["principals"][0]["principal_id"] = "operator-2"
    second["principals"][0]["token_sha256"] = token_sha256("b" * 40)
    first["principals"].extend(second["principals"])
    registry = IdentityRegistry.from_json(json.dumps(first))
    assert registry.tenant_ids == ("tenant-a", "tenant-b")
    tenant_a = registry.authenticate("a" * 40)
    tenant_b = registry.authenticate("b" * 40)
    assert tenant_a is not None and tenant_a.tenant_id == "tenant-a"
    assert tenant_b is not None and tenant_b.tenant_id == "tenant-b"


def _bad_version(data: Any) -> None:
    data.update(version=2)


def _unknown_top_level(data: Any) -> None:
    data.update(extra=True)


def _unknown_principal_field(data: Any) -> None:
    data["principals"][0].update(unknown=True)


def _unknown_role(data: Any) -> None:
    data["principals"][0].update(roles=["admin"])


def _bad_digest(data: Any) -> None:
    data["principals"][0].update(token_sha256="not-a-digest")


@pytest.mark.parametrize("mutate", [
    _bad_version, _unknown_top_level, _unknown_principal_field, _unknown_role, _bad_digest,
])
def test_rejects_malformed_registry(mutate: Callable[[Any], None]) -> None:
    data = json.loads(_document())
    mutate(data)
    with pytest.raises(IdentityConfigurationError):
        IdentityRegistry.from_json(json.dumps(data))


def test_rejects_duplicate_principal_and_digest() -> None:
    data = json.loads(_document())
    data["principals"].append(dict(data["principals"][0]))
    with pytest.raises(IdentityConfigurationError, match="unique"):
        IdentityRegistry.from_json(json.dumps(data))


@pytest.mark.skipif(os.name == "nt", reason="Windows ACL verification is not implemented")
def test_loads_owner_only_registry_file(tmp_path: Path) -> None:
    path = tmp_path / "identities.json"
    path.write_text(_document(), encoding="utf-8")
    if os.name == "posix":
        path.chmod(0o600)
    registry = IdentityRegistry.from_file(path)
    assert registry.authenticate("a" * 40) is not None


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission check")
def test_rejects_group_or_world_readable_registry(tmp_path: Path) -> None:
    path = tmp_path / "identities.json"
    path.write_text(_document(), encoding="utf-8")
    path.chmod(0o644)
    with pytest.raises(IdentityConfigurationError, match="permissions"):
        IdentityRegistry.from_file(path)


def test_token_digest_helper_requires_strong_token() -> None:
    with pytest.raises(ValueError, match="32"):
        token_sha256("short")


@pytest.mark.skipif(os.name != "posix", reason="POSIX symlink fixture")
def test_rejects_symlink_registry_file(tmp_path: Path) -> None:
    target = tmp_path / "target.json"
    target.write_text(_document(), encoding="utf-8")
    target.chmod(0o600)
    link = tmp_path / "identities.json"
    link.symlink_to(target)
    with pytest.raises(IdentityConfigurationError, match="symlink"):
        IdentityRegistry.from_file(link)


@pytest.mark.skipif(os.name != "nt", reason="Windows ACL boundary")
def test_rejects_identity_registry_file_until_windows_acl_verification_exists(
    tmp_path: Path,
) -> None:
    path = tmp_path / "identities.json"
    path.write_text(_document(), encoding="utf-8")
    with pytest.raises(IdentityConfigurationError, match="Windows identity-file ACL"):
        IdentityRegistry.from_file(path)

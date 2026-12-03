"""Principal authentication and route authorization for explicit tenant IDs.

The registry stores token digests, never bearer credentials. Multi-tenant use
is safe only when the caller also supplies a fully tenant-scoped runtime router.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Final, cast

_MAX_REGISTRY_BYTES: Final = 65_536
_DIGEST_RE: Final = re.compile(r"^[0-9a-f]{64}$")
_ID_RE: Final = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._:-]{0,127}$")
_ALLOWED_ROLES: Final = frozenset({
    "service:read",
    "schema:read",
    "query:execute",
    "history:read",
    "trace:read",
    "decision:submit",
})
_REQUIRED_FIELDS: Final = frozenset({
    "principal_id", "tenant_id", "token_sha256", "roles", "active",
})


@dataclass(frozen=True, slots=True)
class Principal:
    """Authenticated caller identity and its explicit route permissions."""

    principal_id: str
    tenant_id: str
    roles: frozenset[str]


class IdentityConfigurationError(ValueError):
    """Raised when an identity registry is malformed or unsafe."""


class IdentityRegistry:
    """Immutable registry of hashed bearer credentials and explicit tenant bindings."""

    def __init__(self, entries: tuple[tuple[str, Principal, bool], ...]) -> None:
        self._entries = entries

    @classmethod
    def from_json(cls, raw: str) -> IdentityRegistry:
        try:
            document: object = json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise IdentityConfigurationError("identity registry must be valid JSON") from exc
        if not isinstance(document, dict):
            raise IdentityConfigurationError("identity registry has an invalid top-level shape")
        document = cast(dict[str, object], document)
        if set(document) != {"version", "principals"}:
            raise IdentityConfigurationError("identity registry has an invalid top-level shape")
        version = document["version"]
        if isinstance(version, bool) or not isinstance(version, int) or version != 1:
            raise IdentityConfigurationError("unsupported identity registry version")
        values = document["principals"]
        if not isinstance(values, list) or not values:
            raise IdentityConfigurationError("identity registry must contain principals")
        principal_values = cast(list[object], values)

        entries: list[tuple[str, Principal, bool]] = []
        principal_ids: set[str] = set()
        token_digests: set[str] = set()
        for item in principal_values:
            if not isinstance(item, dict):
                raise IdentityConfigurationError("principal entry has an invalid shape")
            value = cast(dict[str, object], item)
            if frozenset(value) != _REQUIRED_FIELDS:
                raise IdentityConfigurationError("principal entry has an invalid shape")
            principal_id = value["principal_id"]
            tenant_id = value["tenant_id"]
            digest = value["token_sha256"]
            roles = value["roles"]
            active = value["active"]
            if not isinstance(principal_id, str) or not _ID_RE.fullmatch(principal_id):
                raise IdentityConfigurationError("principal_id is invalid")
            if not isinstance(tenant_id, str) or not _ID_RE.fullmatch(tenant_id):
                raise IdentityConfigurationError("tenant_id is invalid")
            if not isinstance(digest, str) or not _DIGEST_RE.fullmatch(digest):
                raise IdentityConfigurationError("token_sha256 must be a lowercase SHA-256 digest")
            if not isinstance(roles, list) or not roles:
                raise IdentityConfigurationError("principal roles are invalid")
            role_values = cast(list[object], roles)
            if any(not isinstance(role, str) or role not in _ALLOWED_ROLES for role in role_values):
                raise IdentityConfigurationError("principal roles are invalid")
            typed_roles = cast(list[str], role_values)
            if len(set(typed_roles)) != len(typed_roles):
                raise IdentityConfigurationError("principal roles must be unique")
            if not isinstance(active, bool):
                raise IdentityConfigurationError("principal active flag must be boolean")
            if principal_id in principal_ids or digest in token_digests:
                raise IdentityConfigurationError("principal IDs and token digests must be unique")
            principal_ids.add(principal_id)
            token_digests.add(digest)
            entries.append((
                digest,
                Principal(principal_id, tenant_id, frozenset(typed_roles)),
                active,
            ))
        return cls(tuple(entries))

    @property
    def tenant_ids(self) -> tuple[str, ...]:
        """Return the immutable set of tenant IDs represented by active or inactive entries."""
        return tuple(sorted({principal.tenant_id for _, principal, _ in self._entries}))

    @property
    def tenant_id(self) -> str:
        """Return the sole configured tenant ID for single-tenant Engine binding."""
        tenant_ids = self.tenant_ids
        if len(tenant_ids) != 1:
            raise ValueError("identity registry contains multiple tenants")
        return tenant_ids[0]

    def authenticate(self, bearer_token: str | None) -> Principal | None:
        """Authenticate without revealing which configured digest matched."""
        if bearer_token is None or not bearer_token:
            return None
        candidate = hashlib.sha256(bearer_token.encode("utf-8")).hexdigest()
        matched: Principal | None = None
        for digest, principal, active in self._entries:
            equal = hmac.compare_digest(candidate, digest)
            if equal and active:
                matched = principal
        return matched

    @classmethod
    def from_file(cls, path: str | Path) -> IdentityRegistry:
        """Load a bounded, regular, non-symlink registry file."""
        registry_path = Path(path)
        if os.name == "nt":
            raise IdentityConfigurationError(
                "Windows identity-file ACL verification is not implemented; registry-file mode fails closed"
            )
        descriptor: int | None = None
        try:
            path_stat = registry_path.lstat()
            if stat.S_ISLNK(path_stat.st_mode):
                raise IdentityConfigurationError("identity registry must not be a symlink")
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
            descriptor = os.open(registry_path, flags)
            file_stat = os.fstat(descriptor)
            if (file_stat.st_dev, file_stat.st_ino) != (path_stat.st_dev, path_stat.st_ino):
                raise IdentityConfigurationError("identity registry changed while it was opened")
            if not stat.S_ISREG(file_stat.st_mode):
                raise IdentityConfigurationError("identity registry must be a regular non-symlink file")
            if file_stat.st_size > _MAX_REGISTRY_BYTES:
                raise IdentityConfigurationError("identity registry exceeds the size limit")
            if os.name == "posix":
                if file_stat.st_mode & 0o077:
                    raise IdentityConfigurationError(
                        "identity registry permissions must not grant group or other access"
                    )
                if file_stat.st_uid != os.getuid():
                    raise IdentityConfigurationError(
                        "identity registry must be owned by the service user"
                    )
            with os.fdopen(descriptor, "rb") as stream:
                descriptor = None
                content = stream.read(_MAX_REGISTRY_BYTES + 1)
            if len(content) > _MAX_REGISTRY_BYTES:
                raise IdentityConfigurationError("identity registry exceeds the size limit")
            raw = content.decode("utf-8")
        except IdentityConfigurationError:
            raise
        except (OSError, UnicodeDecodeError) as exc:
            raise IdentityConfigurationError("identity registry could not be read") from exc
        finally:
            if descriptor is not None:
                os.close(descriptor)
        return cls.from_json(raw)


def token_sha256(token: str) -> str:
    """Return the digest to place in the registry; never log the token."""
    if len(token) < 32:
        raise ValueError("identity bearer token must contain at least 32 characters")
    return hashlib.sha256(token.encode("utf-8")).hexdigest()

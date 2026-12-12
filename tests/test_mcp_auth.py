from __future__ import annotations

import hashlib
import os
import sqlite3
import stat
from pathlib import Path

import pytest

from d2d.host.auth import LocalAuthStore, LocalUser
from d2d.host.mcp_auth import (
    MCPAuthError,
    MCPAuthStore,
)


class Clock:
    def __init__(self, value: int = 1_800_000_000) -> None:
        self.value = value

    def __call__(self) -> float:
        return float(self.value)

    def advance(self, seconds: int) -> None:
        self.value += seconds


def _stores(
    tmp_path: Path,
    *,
    tenant_id: str = "tenant-a",
    clock: Clock | None = None,
) -> tuple[LocalAuthStore, MCPAuthStore, LocalUser]:
    root = tmp_path / tenant_id
    root.mkdir(mode=0o700)
    auth_store = LocalAuthStore(
        root / "auth.sqlite",
        tenant_id=tenant_id,
        clock=clock or Clock(),
    )
    user = auth_store.create_first_admin("first-admin", "bootstrap-password-123")
    mcp_store = MCPAuthStore(
        root / "mcp-auth.sqlite",
        tenant_id=tenant_id,
        clock=clock or Clock(),
    )
    return auth_store, mcp_store, user


def test_client_credentials_and_resource_bound_access_token(tmp_path: Path) -> None:
    auth_store, mcp_store, user = _stores(tmp_path)
    client = mcp_store.create_client(
        auth_store,
        owner_user_id=user.user_id,
        scopes=("mcp:connect", "query:execute", "history:read"),
    )

    assert client.client_secret not in repr(client)
    authenticated = mcp_store.authenticate_client(
        auth_store,
        client_id=client.client_id,
        client_secret=client.client_secret,
    )
    assert authenticated is not None
    assert authenticated.owner_user_id == user.user_id

    issued = mcp_store.issue_access_token(
        auth_store,
        client_id=client.client_id,
        client_secret=client.client_secret,
        resource="http://127.0.0.1:8766/mcp",
        scopes=("mcp:connect", "query:execute"),
    )
    assert issued.access_token not in repr(issued)
    verified = mcp_store.verify_access_token(
        auth_store,
        token=issued.access_token,
        resource="http://127.0.0.1:8766/mcp",
    )
    assert verified is not None
    assert verified.subject == user.user_id
    assert verified.tenant_id == "tenant-a"
    assert verified.scopes == ("mcp:connect", "query:execute")
    assert verified.resource == "http://127.0.0.1:8766/mcp"

    assert (
        mcp_store.verify_access_token(
            auth_store,
            token=issued.access_token,
            resource="https://attacker.example/mcp",
        )
        is None
    )


def test_discovery_scope_request_is_narrowed_to_client_grant(tmp_path: Path) -> None:
    auth_store, mcp_store, user = _stores(tmp_path)
    client = mcp_store.create_client(
        auth_store,
        owner_user_id=user.user_id,
        scopes=("mcp:connect", "query:execute"),
    )

    issued = mcp_store.issue_access_token(
        auth_store,
        client_id=client.client_id,
        client_secret=client.client_secret,
        resource="http://127.0.0.1:8766/mcp",
        scopes=("mcp:connect", "query:execute", "trace:read"),
    )

    assert issued.scopes == ("mcp:connect", "query:execute")
    verified = mcp_store.verify_access_token(
        auth_store,
        token=issued.access_token,
        resource=issued.resource,
    )
    assert verified is not None
    assert verified.scopes == ("mcp:connect", "query:execute")


def test_access_token_expiry_and_client_revocation(tmp_path: Path) -> None:
    clock = Clock()
    root = tmp_path / "tenant-a"
    root.mkdir(mode=0o700)
    auth_store = LocalAuthStore(root / "auth.sqlite", tenant_id="tenant-a", clock=clock)
    user = auth_store.create_first_admin("first-admin", "bootstrap-password-123")
    mcp_store = MCPAuthStore(root / "mcp-auth.sqlite", tenant_id="tenant-a", clock=clock)
    client = mcp_store.create_client(
        auth_store,
        owner_user_id=user.user_id,
        scopes=("mcp:connect", "query:execute"),
    )
    issued = mcp_store.issue_access_token(
        auth_store,
        client_id=client.client_id,
        client_secret=client.client_secret,
        resource="http://127.0.0.1:8766/mcp",
        ttl_seconds=60,
    )
    assert mcp_store.verify_access_token(
        auth_store,
        token=issued.access_token,
        resource=issued.resource,
    )

    clock.advance(61)
    assert (
        mcp_store.verify_access_token(
            auth_store,
            token=issued.access_token,
            resource=issued.resource,
        )
        is None
    )
    assert mcp_store.revoke_client(client_id=client.client_id) is True
    assert mcp_store.authenticate_client(
        auth_store,
        client_id=client.client_id,
        client_secret=client.client_secret,
    ) is None


def test_revoked_internal_sessions_are_pruned_after_retention(tmp_path: Path) -> None:
    clock = Clock()
    auth_store, _mcp_store, user = _stores(tmp_path, clock=clock)
    session = auth_store.create_session(user.user_id)
    assert auth_store.revoke_session(session.session_token)

    clock.advance(24 * 60 * 60 + 1)
    auth_store.create_session(user.user_id)

    with sqlite3.connect(auth_store.path) as connection:
        rows = connection.execute(
            "SELECT revoked_at FROM sessions"
        ).fetchall()
    assert rows == [(None,)]


def test_user_mutation_invalidates_client_and_tokens(tmp_path: Path) -> None:
    clock = Clock()
    auth_store, mcp_store, _admin = _stores(tmp_path, clock=clock)
    user = auth_store.create_user(
        "analyst",
        "analyst-password-123",
        roles=("analyst",),
    )
    client = mcp_store.create_client(
        auth_store,
        owner_user_id=user.user_id,
        scopes=("mcp:connect", "query:execute"),
    )
    issued = mcp_store.issue_access_token(
        auth_store,
        client_id=client.client_id,
        client_secret=client.client_secret,
        resource="http://127.0.0.1:8766/mcp",
    )

    clock.advance(1)
    auth_store.update_user_roles(user.user_id, ("viewer",))
    assert mcp_store.authenticate_client(
        auth_store,
        client_id=client.client_id,
        client_secret=client.client_secret,
    ) is None
    assert (
        mcp_store.verify_access_token(
            auth_store,
            token=issued.access_token,
            resource=issued.resource,
        )
        is None
    )


def test_client_creation_rejects_unknown_tool_scopes(tmp_path: Path) -> None:
    auth_store, mcp_store, user = _stores(tmp_path)
    with pytest.raises(MCPAuthError, match="scope is not supported"):
        mcp_store.create_client(
            auth_store,
            owner_user_id=user.user_id,
            scopes=("mcp:connect", "unknown:execute"),
        )


def test_client_secrets_and_access_tokens_are_stored_only_as_digests(tmp_path: Path) -> None:
    auth_store, mcp_store, user = _stores(tmp_path)
    client = mcp_store.create_client(
        auth_store,
        owner_user_id=user.user_id,
        scopes=("mcp:connect", "query:execute"),
    )
    issued = mcp_store.issue_access_token(
        auth_store,
        client_id=client.client_id,
        client_secret=client.client_secret,
        resource="https://mcp.example.test/mcp",
    )

    with sqlite3.connect(mcp_store.path) as connection:
        stored_secret = connection.execute(
            "SELECT client_secret_sha256 FROM mcp_clients WHERE client_id = ?",
            (client.client_id,),
        ).fetchone()[0]
        stored_token = connection.execute(
            "SELECT token_sha256 FROM mcp_access_tokens WHERE client_id = ?",
            (client.client_id,),
        ).fetchone()[0]
    assert stored_secret == hashlib.sha256(client.client_secret.encode()).hexdigest()
    assert stored_token == hashlib.sha256(issued.access_token.encode()).hexdigest()
    assert client.client_secret not in stored_secret
    assert issued.access_token not in stored_token


def test_user_disable_and_reenable_does_not_restore_old_client(tmp_path: Path) -> None:
    clock = Clock()
    auth_store, mcp_store, _admin = _stores(tmp_path, clock=clock)
    user = auth_store.create_user(
        "analyst",
        "analyst-password-123",
        roles=("analyst",),
    )
    client = mcp_store.create_client(
        auth_store,
        owner_user_id=user.user_id,
        scopes=("mcp:connect", "query:execute"),
    )

    original_updated_at = user.updated_at
    disabled = auth_store.disable_user(user.user_id)
    assert disabled.updated_at > original_updated_at
    enabled = auth_store.enable_user(user.user_id)
    assert enabled.updated_at > disabled.updated_at
    assert mcp_store.authenticate_client(
        auth_store,
        client_id=client.client_id,
        client_secret=client.client_secret,
    ) is None


def test_password_reset_invalidates_client_credentials_even_with_same_clock(tmp_path: Path) -> None:
    clock = Clock()
    auth_store, mcp_store, _admin = _stores(tmp_path, clock=clock)
    user = auth_store.create_user(
        "analyst",
        "analyst-password-123",
        roles=("analyst",),
    )
    client = mcp_store.create_client(
        auth_store,
        owner_user_id=user.user_id,
        scopes=("mcp:connect", "query:execute"),
    )

    auth_store.reset_password(user.user_id, "new-analyst-password-456")
    assert mcp_store.authenticate_client(
        auth_store,
        client_id=client.client_id,
        client_secret=client.client_secret,
    ) is None


def test_secret_rotation_revokes_previous_access_tokens(tmp_path: Path) -> None:
    auth_store, mcp_store, user = _stores(tmp_path)
    client = mcp_store.create_client(
        auth_store,
        owner_user_id=user.user_id,
        scopes=("mcp:connect", "query:execute"),
    )
    issued = mcp_store.issue_access_token(
        auth_store,
        client_id=client.client_id,
        client_secret=client.client_secret,
        resource="http://127.0.0.1:8766/mcp",
    )

    rotated = mcp_store.rotate_client_secret(auth_store, client_id=client.client_id)
    assert rotated.client_secret != client.client_secret
    assert mcp_store.authenticate_client(
        auth_store,
        client_id=client.client_id,
        client_secret=client.client_secret,
    ) is None
    assert mcp_store.authenticate_client(
        auth_store,
        client_id=client.client_id,
        client_secret=rotated.client_secret,
    ) is not None
    assert (
        mcp_store.verify_access_token(
            auth_store,
            token=issued.access_token,
            resource=issued.resource,
        )
        is None
    )


def test_client_creation_rejects_cross_tenant_owner(tmp_path: Path) -> None:
    auth_store, _, user = _stores(tmp_path, tenant_id="tenant-a")
    other_root = tmp_path / "tenant-b"
    other_root.mkdir(mode=0o700)
    other_store = MCPAuthStore(other_root / "mcp-auth.sqlite", tenant_id="tenant-b")
    with pytest.raises(MCPAuthError, match="active user in this tenant"):
        other_store.create_client(
            auth_store,
            owner_user_id=user.user_id,
            scopes=("mcp:connect", "query:execute"),
        )


def test_cross_tenant_client_revocation_preserves_other_tenant_tokens(tmp_path: Path) -> None:
    clock = Clock()
    auth_store, tenant_a_store, user = _stores(tmp_path, clock=clock)
    client = tenant_a_store.create_client(
        auth_store,
        owner_user_id=user.user_id,
        scopes=("mcp:connect", "query:execute"),
    )
    issued = tenant_a_store.issue_access_token(
        auth_store,
        client_id=client.client_id,
        client_secret=client.client_secret,
        resource="http://127.0.0.1:8766/mcp",
    )

    tenant_b_store = MCPAuthStore(
        tenant_a_store.path,
        tenant_id="tenant-b",
        clock=clock,
    )
    assert tenant_b_store.revoke_client(client_id=client.client_id) is False
    assert tenant_a_store.verify_access_token(
        auth_store,
        token=issued.access_token,
        resource=issued.resource,
    ) is not None


def test_client_listing_never_exposes_secrets(tmp_path: Path) -> None:
    auth_store, mcp_store, user = _stores(tmp_path)
    client = mcp_store.create_client(
        auth_store,
        owner_user_id=user.user_id,
        scopes=("mcp:connect", "query:execute"),
    )
    listed = mcp_store.list_clients(auth_store)
    assert len(listed) == 1
    assert listed[0].client_id == client.client_id
    assert client.client_secret not in repr(listed[0])


def test_mcp_credential_database_is_private(tmp_path: Path) -> None:
    root = tmp_path / "tenant-a"
    root.mkdir(mode=0o700)
    store = MCPAuthStore(root / "mcp-auth.sqlite", tenant_id="tenant-a")
    mode = stat.S_IMODE(store.path.stat().st_mode)
    assert mode == 0o600
    assert store.path.stat().st_uid == os.geteuid()

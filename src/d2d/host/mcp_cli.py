"""Operator CLI for local MCP client credentials and the Streamable HTTP host."""

from __future__ import annotations

import json
import logging
import sys
from importlib.util import find_spec
from pathlib import Path
from typing import Any

from d2d.host.auth import LocalAuthStore, LocalUser
from d2d.host.mcp_auth import MCPAuthStore
from d2d.host.paths import resolve_tenant_path, validate_tenant_root

logger = logging.getLogger("d2d.host.mcp")


def run_mcp_command(args: Any) -> int:
    if args.mcp_action in {"client-create", "client-revoke", "client-rotate"}:
        logging.basicConfig(level=logging.INFO, format="%(message)s")
    if args.mcp_action == "serve":
        return _serve(args)
    if args.mcp_action == "client-create":
        return _client_create(args)
    if args.mcp_action == "client-list":
        return _client_list(args)
    if args.mcp_action == "client-revoke":
        return _client_revoke(args)
    if args.mcp_action == "client-rotate":
        return _client_rotate(args)
    raise ValueError("unsupported MCP host action")


def _open_stores(args: Any) -> tuple[LocalAuthStore, MCPAuthStore]:
    root = validate_tenant_root(
        args.tenant_root,
        (Path(args.auth_db), Path(args.mcp_auth_db)),
    )
    auth_db = resolve_tenant_path(root, Path(args.auth_db))
    mcp_auth_db = resolve_tenant_path(root, Path(args.mcp_auth_db))
    auth_store = LocalAuthStore(auth_db, tenant_id=args.tenant_id)
    if not auth_store.is_bootstrapped():
        raise RuntimeError("run d2d host bootstrap before provisioning or serving MCP clients")
    mcp_auth_store = MCPAuthStore(mcp_auth_db, tenant_id=args.tenant_id)
    return auth_store, mcp_auth_store


def _find_owner(auth_store: LocalAuthStore, username: str) -> LocalUser:
    matches = [user for user in auth_store.list_users() if user.username == username]
    if len(matches) != 1 or not matches[0].active:
        raise ValueError("MCP client owner must be one active local user")
    return matches[0]


def _client_create(args: Any) -> int:
    auth_store, mcp_auth_store = _open_stores(args)
    owner = _find_owner(auth_store, args.owner)
    if not 1 <= args.expires_in_days <= 365:
        raise ValueError("--expires-in-days must be between 1 and 365")
    credentials = mcp_auth_store.create_client(
        auth_store,
        owner_user_id=owner.user_id,
        scopes=tuple(args.scope),
        expires_in_seconds=args.expires_in_days * 24 * 60 * 60,
    )
    logger.info(
        "mcp.operator.client_created client_id=%s owner=%s tenant_id=%s scopes=%s expires_at=%d",
        credentials.client_id,
        owner.user_id,
        credentials.tenant_id,
        " ".join(credentials.scopes),
        credentials.expires_at,
    )
    print(
        json.dumps(
            {
                "client_id": credentials.client_id,
                "client_secret": credentials.client_secret,
                "owner": owner.username,
                "owner_user_id": credentials.owner_user_id,
                "tenant_id": credentials.tenant_id,
                "scopes": list(credentials.scopes),
                "created_at": credentials.created_at,
                "expires_at": credentials.expires_at,
                "secret_displayed_once": True,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def _client_list(args: Any) -> int:
    auth_store, mcp_auth_store = _open_stores(args)
    owner_user_id = _find_owner(auth_store, args.owner).user_id if args.owner else None
    clients = mcp_auth_store.list_clients(auth_store, owner_user_id=owner_user_id)
    print(
        json.dumps(
            [
                {
                    "client_id": client.client_id,
                    "owner_user_id": client.owner_user_id,
                    "tenant_id": client.tenant_id,
                    "scopes": list(client.scopes),
                    "created_at": client.created_at,
                    "expires_at": client.expires_at,
                    "active": client.active,
                }
                for client in clients
            ],
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def _client_revoke(args: Any) -> int:
    _, mcp_auth_store = _open_stores(args)
    revoked = mcp_auth_store.revoke_client(client_id=args.client_id)
    print(json.dumps({"client_id": args.client_id, "revoked": revoked}, indent=2))
    return 0 if revoked else 1


def _client_rotate(args: Any) -> int:
    auth_store, mcp_auth_store = _open_stores(args)
    credentials = mcp_auth_store.rotate_client_secret(
        auth_store,
        client_id=args.client_id,
    )
    logger.info(
        "mcp.operator.client_secret_rotated client_id=%s owner=%s tenant_id=%s",
        credentials.client_id,
        credentials.owner_user_id,
        credentials.tenant_id,
    )
    print(
        json.dumps(
            {
                "client_id": credentials.client_id,
                "client_secret": credentials.client_secret,
                "owner_user_id": credentials.owner_user_id,
                "tenant_id": credentials.tenant_id,
                "scopes": list(credentials.scopes),
                "expires_at": credentials.expires_at,
                "secret_displayed_once": True,
                "previous_access_tokens_revoked": True,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def _serve(args: Any) -> int:
    if sys.platform != "linux":
        raise RuntimeError("d2d host mcp serve requires Linux host deployment")
    if args.host == "127.0.0.1":
        if args.allow_container_bind:
            raise ValueError("--allow-container-bind requires --host 0.0.0.0")
    elif args.host == "0.0.0.0":
        if not args.allow_container_bind:
            raise ValueError("non-loopback MCP binds require --allow-container-bind")
        if args.public_url is None:
            raise ValueError("container binds require an explicit --public-url")
    else:
        raise ValueError("the MCP listener supports only loopback or explicit container binds")
    if isinstance(args.port, bool) or not 1 <= args.port <= 65535:
        raise ValueError("port must be between 1 and 65535")
    auth_store, mcp_auth_store = _open_stores(args)
    if find_spec("mcp") is None:
        raise RuntimeError("install the optional MCP dependencies with pip install '.[mcp]'")
    from d2d.host.mcp_server import run_mcp_server

    run_mcp_server(
        auth_store=auth_store,
        mcp_auth_store=mcp_auth_store,
        browser_origin=args.browser_origin,
        browser_public_origin=args.browser_public_origin,
        public_url=args.public_url or "http://127.0.0.1:8766",
        bind_host=args.host,
        port=args.port,
        allow_container_bind=args.allow_container_bind,
    )
    return 0

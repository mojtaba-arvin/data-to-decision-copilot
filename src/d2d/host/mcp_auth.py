"""Local OAuth client credentials and access-token storage for the MCP host."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import stat
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from d2d.host.auth import (
    LocalAuthStore,
    LocalUser,
    UserNotFoundError,
    capabilities_for_roles,
)

_SCHEMA_VERSION = 1
_MAX_CLIENT_ID_LENGTH = 128
_MAX_SECRET_LENGTH = 256
_MAX_TOKEN_LENGTH = 512
_DEFAULT_ACCESS_TOKEN_TTL_SECONDS = 900
_MAX_ACCESS_TOKEN_TTL_SECONDS = 3600
_DEFAULT_CLIENT_TTL_SECONDS = 90 * 24 * 60 * 60
_MAX_CLIENT_TTL_SECONDS = 365 * 24 * 60 * 60
MCP_SCOPES = (
    "mcp:connect",
    "query:execute",
    "schema:read",
    "history:read",
    "evidence:read",
    "evidence:verify",
    "trace:read",
    "trace:verify",
    "service:read",
    "decision:submit",
)
_MCP_CONNECT_SCOPE = "mcp:connect"


class MCPAuthError(ValueError):
    """Raised when an MCP client or token request violates local policy."""


class MCPClientAuthenticationError(MCPAuthError):
    """Raised when OAuth client authentication fails."""


@dataclass(frozen=True)
class MCPClientCredentials:
    client_id: str
    client_secret: str = field(repr=False)
    owner_user_id: str
    tenant_id: str
    scopes: tuple[str, ...]
    created_at: int
    expires_at: int


@dataclass(frozen=True)
class MCPClientRecord:
    client_id: str
    owner_user_id: str
    tenant_id: str
    scopes: tuple[str, ...]
    created_at: int
    expires_at: int
    active: bool


@dataclass(frozen=True)
class MCPAccessTokenCredentials:
    access_token: str = field(repr=False)
    token_type: str
    client_id: str
    subject: str
    tenant_id: str
    scopes: tuple[str, ...]
    resource: str
    created_at: int
    expires_at: int


@dataclass(frozen=True)
class VerifiedMCPAccessToken:
    token: str = field(repr=False)
    client_id: str
    subject: str
    tenant_id: str
    scopes: tuple[str, ...]
    resource: str
    expires_at: int


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _normalize_scopes(scopes: Sequence[object]) -> tuple[str, ...]:
    if isinstance(scopes, (str, bytes)):
        raise MCPAuthError("scopes must be a sequence of scope names")
    normalized: set[str] = set()
    for scope in scopes:
        if (
            not isinstance(scope, str)
            or not scope
            or len(scope) > 96
            or any(character.isspace() for character in scope)
            or not all(
                character in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789:._-"
                for character in scope
            )
        ):
            raise MCPAuthError("scope name is invalid")
        if scope not in MCP_SCOPES:
            raise MCPAuthError("scope is not supported by the MCP host")
        normalized.add(scope)
        if len(normalized) > 32:
            raise MCPAuthError("at most 32 MCP scopes may be requested")
    if not normalized or _MCP_CONNECT_SCOPE not in normalized:
        raise MCPAuthError("mcp:connect scope is required")
    return tuple(sorted(normalized))


class MCPAuthStore:
    """Private SQLite store for pre-provisioned OAuth clients and bearer tokens.

    User state remains authoritative in LocalAuthStore. Each client/token records
    the owner's updated_at value; password or role changes, disable/enable cycles,
    and other user mutations invalidate previously issued MCP credentials.
    """

    def __init__(
        self,
        path: str | Path,
        *,
        tenant_id: str,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.path = Path(path).expanduser().absolute()
        self.tenant_id = tenant_id
        self._clock = clock
        self._prepare_path()
        self._initialize_schema()

    def _now(self) -> int:
        return int(self._clock())

    def _prepare_path(self) -> None:
        parent = self.path.parent
        try:
            parent_stat = parent.stat(follow_symlinks=False)
            resolved_parent = parent.resolve(strict=True)
        except OSError as exc:
            raise MCPAuthError("MCP credential database parent is unavailable") from exc
        if (
            resolved_parent != parent
            or not stat.S_ISDIR(parent_stat.st_mode)
            or parent_stat.st_uid != os.geteuid()
            or parent_stat.st_mode & 0o022
        ):
            raise MCPAuthError(
                "MCP credential database parent must be service-owned and not group/other writable"
            )
        try:
            file_stat = self.path.lstat()
        except FileNotFoundError:
            flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0)
            try:
                descriptor = os.open(self.path, flags, 0o600)
            except OSError as exc:
                raise MCPAuthError("MCP credential database could not be created securely") from exc
            else:
                os.close(descriptor)
            return
        except OSError as exc:
            raise MCPAuthError("MCP credential database is unavailable") from exc
        if (
            not stat.S_ISREG(file_stat.st_mode)
            or file_stat.st_uid != os.geteuid()
            or stat.S_IMODE(file_stat.st_mode) != 0o600
        ):
            raise MCPAuthError(
                "MCP credential database must be a private service-owned regular file"
            )

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=5.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 5000")
        connection.execute("PRAGMA synchronous = FULL")
        return connection

    def _initialize_schema(self) -> None:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                "CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS mcp_clients (
                    client_id TEXT PRIMARY KEY,
                    client_secret_sha256 TEXT NOT NULL,
                    owner_user_id TEXT NOT NULL,
                    owner_updated_at INTEGER NOT NULL,
                    tenant_id TEXT NOT NULL,
                    scopes_json TEXT NOT NULL,
                    created_at INTEGER NOT NULL,
                    expires_at INTEGER NOT NULL,
                    active INTEGER NOT NULL CHECK(active IN (0, 1)),
                    revoked_at INTEGER
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS mcp_access_tokens (
                    token_sha256 TEXT PRIMARY KEY,
                    client_id TEXT NOT NULL REFERENCES mcp_clients(client_id),
                    owner_user_id TEXT NOT NULL,
                    owner_updated_at INTEGER NOT NULL,
                    tenant_id TEXT NOT NULL,
                    scopes_json TEXT NOT NULL,
                    resource TEXT NOT NULL,
                    created_at INTEGER NOT NULL,
                    expires_at INTEGER NOT NULL,
                    revoked_at INTEGER
                )
                """
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS mcp_access_tokens_client_idx "
                "ON mcp_access_tokens(client_id)"
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS mcp_access_tokens_expiry_idx "
                "ON mcp_access_tokens(expires_at)"
            )
            connection.execute(
                "INSERT OR IGNORE INTO metadata(key, value) VALUES('schema_version', ?)",
                (str(_SCHEMA_VERSION),),
            )
            row = connection.execute(
                "SELECT value FROM metadata WHERE key = 'schema_version'"
            ).fetchone()
            if row is None or int(row["value"]) != _SCHEMA_VERSION:
                connection.rollback()
                raise MCPAuthError("MCP credential database schema version is unsupported")
            connection.commit()
        try:
            self.path.chmod(0o600)
        except OSError as exc:
            raise MCPAuthError("MCP credential database permissions could not be secured") from exc

    def _load_active_owner(
        self,
        auth_store: LocalAuthStore,
        owner_user_id: str,
        owner_updated_at: int | None = None,
    ) -> LocalUser | None:
        try:
            user = auth_store.get_user(owner_user_id)
        except UserNotFoundError:
            return None
        if (
            not user.active
            or user.tenant_id != self.tenant_id
            or auth_store.tenant_id != self.tenant_id
            or (owner_updated_at is not None and user.updated_at != owner_updated_at)
        ):
            return None
        return user

    def create_client(
        self,
        auth_store: LocalAuthStore,
        *,
        owner_user_id: str,
        scopes: Sequence[str],
        expires_in_seconds: int = _DEFAULT_CLIENT_TTL_SECONDS,
    ) -> MCPClientCredentials:
        if expires_in_seconds < 60 or expires_in_seconds > _MAX_CLIENT_TTL_SECONDS:
            raise MCPAuthError("MCP client expiry must be between 60 seconds and 365 days")
        owner = self._load_active_owner(auth_store, owner_user_id)
        if owner is None:
            raise MCPAuthError("MCP client owner must be an active user in this tenant")
        normalized_scopes = _normalize_scopes(scopes)
        allowed_scopes = set(capabilities_for_roles(owner.roles)) | {_MCP_CONNECT_SCOPE}
        if not set(normalized_scopes).issubset(allowed_scopes):
            raise MCPAuthError("MCP client scopes exceed the owner's current role capabilities")

        client_id = "d2d_mcp_" + secrets.token_urlsafe(18)
        client_secret = "d2d_secret_" + secrets.token_urlsafe(32)
        now = self._now()
        expires_at = now + expires_in_seconds
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            active_clients = int(
                connection.execute(
                    "SELECT COUNT(*) FROM mcp_clients WHERE tenant_id = ? AND active = 1 AND revoked_at IS NULL AND expires_at > ?",
                    (self.tenant_id, now),
                ).fetchone()[0]
            )
            if active_clients >= 256:
                raise MCPAuthError("tenant MCP client limit has been reached")
            connection.execute(
                """
                INSERT INTO mcp_clients(
                    client_id, client_secret_sha256, owner_user_id, owner_updated_at,
                    tenant_id, scopes_json, created_at, expires_at, active, revoked_at
                ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, 1, NULL)
                """,
                (
                    client_id,
                    _digest(client_secret),
                    owner.user_id,
                    owner.updated_at,
                    self.tenant_id,
                    json.dumps(normalized_scopes, separators=(",", ":")),
                    now,
                    expires_at,
                ),
            )
            connection.commit()
        return MCPClientCredentials(
            client_id=client_id,
            client_secret=client_secret,
            owner_user_id=owner.user_id,
            tenant_id=self.tenant_id,
            scopes=normalized_scopes,
            created_at=now,
            expires_at=expires_at,
        )

    def authenticate_client(
        self,
        auth_store: LocalAuthStore,
        *,
        client_id: str,
        client_secret: str,
    ) -> MCPClientRecord | None:
        if (
            not client_id
            or len(client_id) > _MAX_CLIENT_ID_LENGTH
            or not client_secret
            or len(client_secret) > _MAX_SECRET_LENGTH
        ):
            return None
        now = self._now()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM mcp_clients WHERE client_id = ?", (client_id,)
            ).fetchone()
        if (
            row is None
            or not bool(row["active"])
            or row["revoked_at"] is not None
            or int(row["expires_at"]) <= now
            or not hmac.compare_digest(str(row["client_secret_sha256"]), _digest(client_secret))
        ):
            return None
        owner = self._load_active_owner(
            auth_store, str(row["owner_user_id"]), int(row["owner_updated_at"])
        )
        if owner is None or str(row["tenant_id"]) != self.tenant_id:
            return None
        return MCPClientRecord(
            client_id=str(row["client_id"]),
            owner_user_id=owner.user_id,
            tenant_id=self.tenant_id,
            scopes=tuple(json.loads(str(row["scopes_json"]))),
            created_at=int(row["created_at"]),
            expires_at=int(row["expires_at"]),
            active=True,
        )

    def issue_access_token(
        self,
        auth_store: LocalAuthStore,
        *,
        client_id: str,
        client_secret: str,
        resource: str,
        scopes: Sequence[str] | None = None,
        ttl_seconds: int = _DEFAULT_ACCESS_TOKEN_TTL_SECONDS,
    ) -> MCPAccessTokenCredentials:
        client = self.authenticate_client(
            auth_store, client_id=client_id, client_secret=client_secret
        )
        if client is None:
            raise MCPClientAuthenticationError("OAuth client authentication failed")
        if ttl_seconds < 60 or ttl_seconds > _MAX_ACCESS_TOKEN_TTL_SECONDS:
            raise MCPAuthError("access-token lifetime must be between 60 and 3600 seconds")
        if not resource or len(resource) > 2048:
            raise MCPAuthError("resource indicator is invalid")
        owner = self._load_active_owner(auth_store, client.owner_user_id)
        if owner is None:
            raise MCPClientAuthenticationError("OAuth client authentication failed")
        requested_scopes = client.scopes if scopes is None else _normalize_scopes(scopes)
        if _MCP_CONNECT_SCOPE not in requested_scopes:
            raise MCPAuthError("mcp:connect scope is required")
        # Discovery advertises the host's supported scopes, not a client's private
        # grant. OAuth permits the authorization server to return a narrower grant.
        # Intersect the request with both the provisioned client grant and the
        # owner's current role capabilities; never widen either boundary.
        client_scopes = set(client.scopes)
        allowed_scopes = set(capabilities_for_roles(owner.roles)) | {_MCP_CONNECT_SCOPE}
        granted_scopes = tuple(
            scope
            for scope in requested_scopes
            if scope in client_scopes and scope in allowed_scopes
        )
        if _MCP_CONNECT_SCOPE not in granted_scopes:
            raise MCPAuthError("client is not provisioned for mcp:connect")

        token = "d2d_access_" + secrets.token_urlsafe(32)
        now = self._now()
        expires_at = now + ttl_seconds
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                "DELETE FROM mcp_access_tokens WHERE expires_at <= ? OR revoked_at <= ?",
                (now, now - 24 * 60 * 60),
            )
            active_tokens = int(
                connection.execute(
                    """
                    SELECT COUNT(*) FROM mcp_access_tokens
                    WHERE client_id = ? AND revoked_at IS NULL AND expires_at > ?
                    """,
                    (client.client_id, now),
                ).fetchone()[0]
            )
            if active_tokens >= 100:
                raise MCPAuthError("client access-token limit has been reached")
            connection.execute(
                """
                INSERT INTO mcp_access_tokens(
                    token_sha256, client_id, owner_user_id, owner_updated_at, tenant_id,
                    scopes_json, resource, created_at, expires_at, revoked_at
                ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
                """,
                (
                    _digest(token),
                    client.client_id,
                    owner.user_id,
                    owner.updated_at,
                    self.tenant_id,
                    json.dumps(granted_scopes, separators=(",", ":")),
                    resource,
                    now,
                    expires_at,
                ),
            )
            connection.commit()
        return MCPAccessTokenCredentials(
            access_token=token,
            token_type="Bearer",
            client_id=client.client_id,
            subject=owner.user_id,
            tenant_id=self.tenant_id,
            scopes=granted_scopes,
            resource=resource,
            created_at=now,
            expires_at=expires_at,
        )

    def verify_access_token(
        self,
        auth_store: LocalAuthStore,
        *,
        token: str,
        resource: str,
    ) -> VerifiedMCPAccessToken | None:
        if not token or len(token) > _MAX_TOKEN_LENGTH or not resource:
            return None
        now = self._now()
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT tokens.*, clients.active AS client_active,
                       clients.expires_at AS client_expires_at,
                       clients.revoked_at AS client_revoked_at,
                       clients.owner_user_id AS client_owner_user_id,
                       clients.owner_updated_at AS client_owner_updated_at,
                       clients.tenant_id AS client_tenant_id,
                       clients.scopes_json AS client_scopes_json
                FROM mcp_access_tokens AS tokens
                JOIN mcp_clients AS clients ON clients.client_id = tokens.client_id
                WHERE tokens.token_sha256 = ?
                """,
                (_digest(token),),
            ).fetchone()
        if (
            row is None
            or row["revoked_at"] is not None
            or row["client_revoked_at"] is not None
            or not bool(row["client_active"])
            or int(row["expires_at"]) <= now
            or int(row["client_expires_at"]) <= now
            or str(row["resource"]) != resource
            or str(row["tenant_id"]) != self.tenant_id
            or str(row["client_tenant_id"]) != self.tenant_id
            or str(row["owner_user_id"]) != str(row["client_owner_user_id"])
            or int(row["owner_updated_at"]) != int(row["client_owner_updated_at"])
        ):
            return None
        owner = self._load_active_owner(
            auth_store, str(row["owner_user_id"]), int(row["owner_updated_at"])
        )
        if owner is None:
            return None
        scopes = tuple(json.loads(str(row["scopes_json"])))
        allowed_scopes = set(capabilities_for_roles(owner.roles)) | {_MCP_CONNECT_SCOPE}
        client_scopes = set(json.loads(str(row["client_scopes_json"])))
        if (
            _MCP_CONNECT_SCOPE not in scopes
            or not set(scopes).issubset(client_scopes)
            or not set(scopes).issubset(allowed_scopes)
        ):
            return None
        return VerifiedMCPAccessToken(
            token=token,
            client_id=str(row["client_id"]),
            subject=owner.user_id,
            tenant_id=self.tenant_id,
            scopes=scopes,
            resource=resource,
            expires_at=int(row["expires_at"]),
        )

    def revoke_access_token(self, *, token: str, client_id: str) -> bool:
        if not token or len(token) > _MAX_TOKEN_LENGTH or not client_id:
            return False
        with self._connect() as connection:
            cursor = connection.execute(
                """
                DELETE FROM mcp_access_tokens
                WHERE token_sha256 = ? AND client_id = ?
                  AND EXISTS (
                      SELECT 1 FROM mcp_clients
                      WHERE mcp_clients.client_id = mcp_access_tokens.client_id
                        AND mcp_clients.tenant_id = ?
                  )
                """,
                (_digest(token), client_id, self.tenant_id),
            )
        return cursor.rowcount == 1

    def revoke_client(self, *, client_id: str) -> bool:
        if not client_id or len(client_id) > _MAX_CLIENT_ID_LENGTH:
            return False
        now = self._now()
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            cursor = connection.execute(
                """
                UPDATE mcp_clients SET active = 0, revoked_at = ?
                WHERE client_id = ? AND tenant_id = ? AND active = 1
                """,
                (now, client_id, self.tenant_id),
            )
            connection.execute(
                "DELETE FROM mcp_access_tokens WHERE client_id = ? AND tenant_id = ?",
                (client_id, self.tenant_id),
            )
            connection.commit()
        return cursor.rowcount == 1

    def rotate_client_secret(
        self,
        auth_store: LocalAuthStore,
        *,
        client_id: str,
    ) -> MCPClientCredentials:
        now = self._now()
        client_secret = "d2d_secret_" + secrets.token_urlsafe(32)
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM mcp_clients WHERE client_id = ?", (client_id,)
            ).fetchone()
            if (
                row is None
                or not bool(row["active"])
                or row["revoked_at"] is not None
                or int(row["expires_at"]) <= now
                or str(row["tenant_id"]) != self.tenant_id
            ):
                connection.rollback()
                raise MCPAuthError("active MCP client does not exist")
            owner = self._load_active_owner(
                auth_store, str(row["owner_user_id"]), int(row["owner_updated_at"])
            )
            if owner is None:
                connection.rollback()
                raise MCPAuthError("active MCP client owner does not exist")
            cursor = connection.execute(
                """
                UPDATE mcp_clients SET client_secret_sha256 = ?
                WHERE client_id = ? AND active = 1 AND revoked_at IS NULL
                """,
                (_digest(client_secret), client_id),
            )
            if cursor.rowcount != 1:
                connection.rollback()
                raise MCPAuthError("active MCP client does not exist")
            connection.execute(
                "DELETE FROM mcp_access_tokens WHERE client_id = ?",
                (client_id,),
            )
            connection.commit()
        return MCPClientCredentials(
            client_id=str(row["client_id"]),
            client_secret=client_secret,
            owner_user_id=owner.user_id,
            tenant_id=self.tenant_id,
            scopes=tuple(json.loads(str(row["scopes_json"]))),
            created_at=int(row["created_at"]),
            expires_at=int(row["expires_at"]),
        )

    def get_client(
        self,
        auth_store: LocalAuthStore,
        *,
        client_id: str,
    ) -> MCPClientRecord | None:
        if not client_id or len(client_id) > _MAX_CLIENT_ID_LENGTH:
            return None
        now = self._now()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM mcp_clients WHERE client_id = ?", (client_id,)
            ).fetchone()
        if (
            row is None
            or not bool(row["active"])
            or row["revoked_at"] is not None
            or int(row["expires_at"]) <= now
            or str(row["tenant_id"]) != self.tenant_id
        ):
            return None
        owner = self._load_active_owner(
            auth_store, str(row["owner_user_id"]), int(row["owner_updated_at"])
        )
        if owner is None:
            return None
        return MCPClientRecord(
            client_id=str(row["client_id"]),
            owner_user_id=owner.user_id,
            tenant_id=self.tenant_id,
            scopes=tuple(json.loads(str(row["scopes_json"]))),
            created_at=int(row["created_at"]),
            expires_at=int(row["expires_at"]),
            active=True,
        )

    def list_clients(
        self,
        auth_store: LocalAuthStore,
        *,
        owner_user_id: str | None = None,
    ) -> tuple[MCPClientRecord, ...]:
        query = "SELECT * FROM mcp_clients WHERE tenant_id = ?"
        parameters: tuple[object, ...] = (self.tenant_id,)
        if owner_user_id is not None:
            query += " AND owner_user_id = ?"
            parameters += (owner_user_id,)
        query += " ORDER BY created_at DESC"
        with self._connect() as connection:
            rows = connection.execute(query, parameters).fetchall()
        records: list[MCPClientRecord] = []
        for row in rows:
            owner = self._load_active_owner(
                auth_store, str(row["owner_user_id"]), int(row["owner_updated_at"])
            )
            records.append(
                MCPClientRecord(
                    client_id=str(row["client_id"]),
                    owner_user_id=str(row["owner_user_id"]),
                    tenant_id=str(row["tenant_id"]),
                    scopes=tuple(json.loads(str(row["scopes_json"]))),
                    created_at=int(row["created_at"]),
                    expires_at=int(row["expires_at"]),
                    active=(
                        bool(row["active"])
                        and row["revoked_at"] is None
                        and int(row["expires_at"]) > self._now()
                        and owner is not None
                    ),
                )
            )
        return tuple(records)

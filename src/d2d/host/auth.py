"""Local credential, browser-session, and CSRF-token storage.

The store is single-tenant by construction: every user is bound to the tenant
provided when the store is created. Passwords use scrypt; browser session and
CSRF values are opaque random tokens whose SHA-256 digests are stored in SQLite.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import stat
import threading
import time
from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

_SCRYPT_N = 1 << 15
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_DKLEN = 32
_SCRYPT_MAXMEM = 64 * 1024 * 1024
_SCRYPT_SALT_BYTES = 16
_SESSION_TOKEN_BYTES = 32
_CSRF_TOKEN_BYTES = 32
_LOGIN_NONCE_BYTES = 32
_DEFAULT_SESSION_TTL = 8 * 60 * 60
_MAX_SESSION_TTL = 24 * 60 * 60
_DEFAULT_LOGIN_NONCE_TTL = 5 * 60
_MIN_PASSWORD_BYTES = 12
_MAX_PASSWORD_BYTES = 1024
_USERNAME_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{2,63}")
_TENANT_PATTERN = re.compile(r"[a-z0-9][a-z0-9_-]{0,62}")
_ALLOWED_ROLES = frozenset({"admin", "analyst", "viewer"})

_ROLE_CAPABILITIES: dict[str, frozenset[str]] = {
    "admin": frozenset(
        {
            "service:read",
            "schema:read",
            "query:execute",
            "history:read",
            "evidence:read",
            "evidence:verify",
            "trace:read",
            "trace:verify",
            "decision:submit",
        }
    ),
    "analyst": frozenset(
        {
            "service:read",
            "schema:read",
            "query:execute",
            "history:read",
            "evidence:read",
            "trace:read",
        }
    ),
    "viewer": frozenset(
        {
            "service:read",
            "schema:read",
            "history:read",
            "evidence:read",
            "trace:read",
        }
    ),
}


class HostAuthError(RuntimeError):
    """Base error for local host authentication operations."""


class HostAuthConfigurationError(HostAuthError):
    """Raised when the credential database cannot be used safely."""


class BootstrapAlreadyCompletedError(HostAuthError):
    """Raised when first-admin bootstrap has already been completed."""


class UserAlreadyExistsError(HostAuthError):
    """Raised when a normalized username is already registered."""


class UserNotFoundError(HostAuthError):
    """Raised when a requested local user does not exist."""


class PasswordPolicyError(ValueError):
    """Raised when a new password does not meet the local policy."""


class LoginRateLimitedError(HostAuthError):
    """Raised when a username/client pair is temporarily rate limited."""


class LastActiveAdminError(HostAuthError):
    """Raised when an operation would leave the host without an active admin."""


@dataclass(frozen=True)
class LocalUser:
    user_id: str
    username: str
    tenant_id: str
    roles: tuple[str, ...]
    active: bool
    created_at: int
    updated_at: int


@dataclass(frozen=True)
class SessionCredentials:
    session_token: str
    csrf_token: str
    expires_at: int


@dataclass(frozen=True)
class AuthenticatedSession:
    user: LocalUser
    expires_at: int


class _LoginRateLimiter:
    """Process-local limiter; no plaintext username or client address is retained."""

    def __init__(
        self,
        *,
        max_attempts: int,
        window_seconds: int,
        lockout_seconds: int,
    ) -> None:
        self._max_attempts = max_attempts
        self._window_seconds = window_seconds
        self._lockout_seconds = lockout_seconds
        self._attempts: dict[str, list[int]] = {}
        self._blocked_until: dict[str, int] = {}
        self._lock = threading.Lock()

    def _prune(self, key: str, now: int) -> list[int]:
        attempts = self._attempts.get(key, [])
        cutoff = now - self._window_seconds
        while attempts and attempts[0] <= cutoff:
            attempts.pop(0)
        if not attempts:
            self._attempts.pop(key, None)
        return attempts

    def allow(self, key: str, now: int) -> bool:
        with self._lock:
            self._prune(key, now)
            blocked_until = self._blocked_until.get(key, 0)
            if blocked_until <= now:
                self._blocked_until.pop(key, None)
                return True
            return False

    def failed(self, key: str, now: int) -> None:
        with self._lock:
            attempts = self._prune(key, now)
            attempts.append(now)
            self._attempts[key] = attempts
            if len(attempts) >= self._max_attempts:
                self._blocked_until[key] = now + self._lockout_seconds

    def succeeded(self, key: str) -> None:
        with self._lock:
            self._attempts.pop(key, None)
            self._blocked_until.pop(key, None)


def capabilities_for_roles(roles: Sequence[str]) -> frozenset[str]:
    """Return the union of Engine capabilities granted by local host roles."""
    capabilities: set[str] = set()
    for role in roles:
        if role not in _ROLE_CAPABILITIES:
            raise ValueError("unsupported local host role")
        capabilities.update(_ROLE_CAPABILITIES[role])
    return frozenset(capabilities)


def _normalize_username(username: str) -> tuple[str, str]:
    display = username.strip()
    if not _USERNAME_PATTERN.fullmatch(display):
        raise ValueError("username must be 3-64 ASCII letters, digits, '.', '_' or '-'")
    return display, display.casefold()


def _validate_roles(roles: Sequence[str]) -> tuple[str, ...]:
    normalized = tuple(sorted(set(roles)))
    if not normalized or any(role not in _ALLOWED_ROLES for role in normalized):
        raise ValueError("roles must contain one or more supported local host roles")
    return normalized


def _password_bytes(password: str) -> bytes:
    encoded = password.encode("utf-8")
    if len(encoded) < _MIN_PASSWORD_BYTES:
        raise PasswordPolicyError("password must contain at least 12 UTF-8 bytes")
    if b"\x00" in encoded:
        raise PasswordPolicyError("password must not contain NUL bytes")
    if len(encoded) > _MAX_PASSWORD_BYTES:
        raise PasswordPolicyError("password exceeds the 1024-byte limit")
    return encoded


def _derive_password_hash(
    password: bytes,
    salt: bytes,
    *,
    n: int = _SCRYPT_N,
    r: int = _SCRYPT_R,
    p: int = _SCRYPT_P,
) -> bytes:
    return hashlib.scrypt(
        password,
        salt=salt,
        n=n,
        r=r,
        p=p,
        dklen=_SCRYPT_DKLEN,
        maxmem=_SCRYPT_MAXMEM,
    )


def _token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class LocalAuthStore:
    """Private SQLite store for one tenant's local browser-host identities."""

    def __init__(
        self,
        database_path: str | Path,
        *,
        tenant_id: str,
        session_ttl_seconds: int = _DEFAULT_SESSION_TTL,
        login_nonce_ttl_seconds: int = _DEFAULT_LOGIN_NONCE_TTL,
        max_login_attempts: int = 5,
        login_window_seconds: int = 300,
        lockout_seconds: int = 300,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if not _TENANT_PATTERN.fullmatch(tenant_id):
            raise ValueError("tenant_id must be a normalized local tenant identifier")
        if not 300 <= session_ttl_seconds <= _MAX_SESSION_TTL:
            raise ValueError("session TTL must be between 5 minutes and 24 hours")
        if not 30 <= login_nonce_ttl_seconds <= 900:
            raise ValueError("login nonce TTL must be between 30 and 900 seconds")
        if max_login_attempts < 1 or login_window_seconds < 1 or lockout_seconds < 1:
            raise ValueError("login rate-limit settings must be positive")

        self.path = Path(database_path).expanduser().absolute()
        self.tenant_id = tenant_id
        self.session_ttl_seconds = session_ttl_seconds
        self.login_nonce_ttl_seconds = login_nonce_ttl_seconds
        self._clock = clock
        self._rate_limiter = _LoginRateLimiter(
            max_attempts=max_login_attempts,
            window_seconds=login_window_seconds,
            lockout_seconds=lockout_seconds,
        )
        self._prepare_database_path()
        self._initialize_schema()

    def _now(self) -> int:
        return int(self._clock())

    def _prepare_database_path(self) -> None:
        if os.name == "nt" or not hasattr(os, "getuid"):
            raise HostAuthConfigurationError(
                "local host credentials require POSIX ownership and mode verification"
            )

        try:
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o750)
            parent_info = self.path.parent.lstat()
        except OSError as exc:
            raise HostAuthConfigurationError(
                "credential database directory is unavailable"
            ) from exc

        if (
            not stat.S_ISDIR(parent_info.st_mode)
            or stat.S_ISLNK(parent_info.st_mode)
            or parent_info.st_uid != os.getuid()
            or stat.S_IMODE(parent_info.st_mode) & 0o022
        ):
            raise HostAuthConfigurationError(
                "credential database directory must be owned by the service user "
                "and not group/other writable"
            )

        try:
            file_info = self.path.lstat()
        except FileNotFoundError:
            flags = os.O_CREAT | os.O_EXCL | os.O_RDWR
            flags |= getattr(os, "O_NOFOLLOW", 0)
            try:
                descriptor = os.open(self.path, flags, 0o600)
                os.close(descriptor)
                os.chmod(self.path, 0o600)
                file_info = self.path.lstat()
            except OSError as exc:
                raise HostAuthConfigurationError(
                    "credential database file could not be created safely"
                ) from exc
        except OSError as exc:
            raise HostAuthConfigurationError(
                "credential database file cannot be inspected"
            ) from exc

        if (
            not stat.S_ISREG(file_info.st_mode)
            or stat.S_ISLNK(file_info.st_mode)
            or file_info.st_uid != os.getuid()
            or stat.S_IMODE(file_info.st_mode) & 0o077
        ):
            raise HostAuthConfigurationError(
                "credential database must be a service-owned regular file with mode 0600"
            )

    @contextmanager
    def _connect(self) -> Generator[sqlite3.Connection]:
        connection: sqlite3.Connection | None = None
        try:
            connection = sqlite3.connect(
                self.path,
                timeout=1.0,
                isolation_level=None,
            )
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("PRAGMA journal_mode=DELETE")
            connection.execute("PRAGMA synchronous=FULL")
        except sqlite3.Error as exc:
            if connection is not None:
                connection.close()
            raise HostAuthConfigurationError(
                "credential database connection failed"
            ) from exc

        try:
            yield connection
        finally:
            connection.close()

    def _initialize_schema(self) -> None:
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS metadata (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS users (
                    user_id TEXT PRIMARY KEY,
                    username TEXT NOT NULL,
                    username_key TEXT NOT NULL UNIQUE,
                    tenant_id TEXT NOT NULL,
                    roles_json TEXT NOT NULL,
                    password_salt BLOB NOT NULL,
                    password_hash BLOB NOT NULL,
                    password_n INTEGER NOT NULL,
                    password_r INTEGER NOT NULL,
                    password_p INTEGER NOT NULL,
                    active INTEGER NOT NULL CHECK(active IN (0, 1)),
                    created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sessions (
                    token_sha256 TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL REFERENCES users(user_id),
                    csrf_sha256 TEXT NOT NULL,
                    created_at INTEGER NOT NULL,
                    expires_at INTEGER NOT NULL,
                    revoked_at INTEGER
                );
                CREATE INDEX IF NOT EXISTS sessions_user_id_idx
                    ON sessions(user_id);
                CREATE TABLE IF NOT EXISTS login_nonces (
                    token_sha256 TEXT PRIMARY KEY,
                    expires_at INTEGER NOT NULL
                );
                """
            )
            row = connection.execute(
                "SELECT value FROM metadata WHERE key = 'schema_version'"
            ).fetchone()
            if row is None:
                connection.execute(
                    "INSERT INTO metadata(key, value) VALUES('schema_version', '1')"
                )
            elif row["value"] != "1":
                raise HostAuthConfigurationError(
                    "unsupported credential database schema version"
                )
        try:
            os.chmod(self.path, 0o600)
        except OSError as exc:
            raise HostAuthConfigurationError(
                "credential database permissions could not be enforced"
            ) from exc

    @staticmethod
    def _user_from_row(row: sqlite3.Row) -> LocalUser:
        try:
            roles = tuple(json.loads(row["roles_json"]))
        except (TypeError, ValueError) as exc:
            raise HostAuthConfigurationError(
                "credential database contains invalid role data"
            ) from exc
        return LocalUser(
            user_id=str(row["user_id"]),
            username=str(row["username"]),
            tenant_id=str(row["tenant_id"]),
            roles=roles,
            active=bool(row["active"]),
            created_at=int(row["created_at"]),
            updated_at=int(row["updated_at"]),
        )

    def _insert_user(
        self,
        connection: sqlite3.Connection,
        *,
        username: str,
        username_key: str,
        password: str,
        roles: tuple[str, ...],
    ) -> LocalUser:
        salt = secrets.token_bytes(_SCRYPT_SALT_BYTES)
        password_hash = _derive_password_hash(_password_bytes(password), salt)
        now = self._now()
        user_id = secrets.token_urlsafe(18)
        connection.execute(
            """
            INSERT INTO users(
                user_id, username, username_key, tenant_id, roles_json,
                password_salt, password_hash, password_n, password_r, password_p,
                active, created_at, updated_at
            ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
            """,
            (
                user_id,
                username,
                username_key,
                self.tenant_id,
                json.dumps(roles, separators=(",", ":")),
                salt,
                password_hash,
                _SCRYPT_N,
                _SCRYPT_R,
                _SCRYPT_P,
                now,
                now,
            ),
        )
        return LocalUser(
            user_id=user_id,
            username=username,
            tenant_id=self.tenant_id,
            roles=roles,
            active=True,
            created_at=now,
            updated_at=now,
        )

    def is_bootstrapped(self) -> bool:
        with self._connect() as connection:
            row = connection.execute("SELECT COUNT(*) AS count FROM users").fetchone()
            return bool(row and int(row["count"]) > 0)

    def create_first_admin(self, username: str, password: str) -> LocalUser:
        display, username_key = _normalize_username(username)
        roles = ("admin",)
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            count = int(
                connection.execute("SELECT COUNT(*) FROM users").fetchone()[0]
            )
            if count:
                connection.rollback()
                raise BootstrapAlreadyCompletedError(
                    "first-admin bootstrap has already been completed"
                )
            try:
                user = self._insert_user(
                    connection,
                    username=display,
                    username_key=username_key,
                    password=password,
                    roles=roles,
                )
                connection.commit()
                return user
            except sqlite3.IntegrityError as exc:
                connection.rollback()
                raise UserAlreadyExistsError(
                    "normalized username is already registered"
                ) from exc
            except Exception:
                connection.rollback()
                raise

    def create_user(
        self,
        username: str,
        password: str,
        *,
        roles: Sequence[str] = ("analyst",),
    ) -> LocalUser:
        display, username_key = _normalize_username(username)
        normalized_roles = _validate_roles(roles)
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            admin = connection.execute(
                """
                SELECT 1 FROM users
                WHERE active = 1 AND instr(roles_json, '"admin"') > 0
                LIMIT 1
                """
            ).fetchone()
            if admin is None:
                connection.rollback()
                raise BootstrapAlreadyCompletedError(
                    "first-admin bootstrap must complete before adding users"
                )
            try:
                user = self._insert_user(
                    connection,
                    username=display,
                    username_key=username_key,
                    password=password,
                    roles=normalized_roles,
                )
                connection.commit()
                return user
            except sqlite3.IntegrityError as exc:
                connection.rollback()
                raise UserAlreadyExistsError(
                    "normalized username is already registered"
                ) from exc
            except Exception:
                connection.rollback()
                raise

    def get_user(self, user_id: str) -> LocalUser:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM users WHERE user_id = ?", (user_id,)
            ).fetchone()
        if row is None:
            raise UserNotFoundError("local user does not exist")
        return self._user_from_row(row)

    def list_users(self) -> tuple[LocalUser, ...]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM users ORDER BY username_key"
            ).fetchall()
        return tuple(self._user_from_row(row) for row in rows)

    def authenticate_password(
        self,
        username: str,
        password: str,
        *,
        client_key: str = "local",
    ) -> LocalUser | None:
        try:
            _, username_key = _normalize_username(username)
        except ValueError:
            username_key = hashlib.sha256(
                str(username)[:256].encode("utf-8", errors="replace")
            ).hexdigest()

        client = str(client_key)[:256] or "unknown"
        limiter_key = hashlib.sha256(
            f"{username_key}\0{client}".encode()
        ).hexdigest()
        now = self._now()
        if not self._rate_limiter.allow(limiter_key, now):
            raise LoginRateLimitedError("login temporarily unavailable")

        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM users WHERE username_key = ?", (username_key,)
            ).fetchone()

        try:
            supplied = password.encode("utf-8")
        except (AttributeError, UnicodeEncodeError):
            supplied = b""
        if len(supplied) > _MAX_PASSWORD_BYTES:
            supplied = b"\x00" * (_MAX_PASSWORD_BYTES + 1)

        if row is None:
            salt = bytes(_SCRYPT_SALT_BYTES)
            expected = bytes(_SCRYPT_DKLEN)
            n, r, p = _SCRYPT_N, _SCRYPT_R, _SCRYPT_P
            active = False
        else:
            salt = bytes(row["password_salt"])
            expected = bytes(row["password_hash"])
            n, r, p = int(row["password_n"]), int(row["password_r"]), int(row["password_p"])
            active = bool(row["active"])

        if n < (1 << 14) or n > (1 << 18) or r != 8 or p != 1:
            raise HostAuthConfigurationError(
                "credential database contains unsupported password parameters"
            )
        candidate = _derive_password_hash(supplied, salt, n=n, r=r, p=p)
        valid = hmac.compare_digest(candidate, expected)
        if row is None or not active or not valid:
            self._rate_limiter.failed(limiter_key, now)
            return None

        self._rate_limiter.succeeded(limiter_key)
        return self._user_from_row(row)

    def create_login_nonce(self) -> str:
        nonce = secrets.token_urlsafe(_LOGIN_NONCE_BYTES)
        now = self._now()
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("DELETE FROM login_nonces WHERE expires_at <= ?", (now,))
            connection.execute(
                "INSERT INTO login_nonces(token_sha256, expires_at) VALUES(?, ?)",
                (_token_digest(nonce), now + self.login_nonce_ttl_seconds),
            )
            connection.commit()
        return nonce

    def consume_login_nonce(self, nonce: str) -> bool:
        if not nonce or len(nonce) > 256:
            return False
        now = self._now()
        digest = _token_digest(nonce)
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT expires_at FROM login_nonces WHERE token_sha256 = ?",
                (digest,),
            ).fetchone()
            connection.execute(
                "DELETE FROM login_nonces WHERE token_sha256 = ?", (digest,)
            )
            connection.commit()
        return row is not None and int(row["expires_at"]) > now

    def create_session(
        self,
        user_id: str,
        *,
        ttl_seconds: int | None = None,
    ) -> SessionCredentials:
        effective_ttl = self.session_ttl_seconds if ttl_seconds is None else ttl_seconds
        if (
            isinstance(effective_ttl, bool)
            or not isinstance(effective_ttl, int)
            or not 60 <= effective_ttl <= self.session_ttl_seconds
        ):
            raise ValueError("session TTL must be between 60 seconds and the configured maximum")
        now = self._now()
        session_token = secrets.token_urlsafe(_SESSION_TOKEN_BYTES)
        csrf_token = secrets.token_urlsafe(_CSRF_TOKEN_BYTES)
        expires_at = now + effective_ttl
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            user = connection.execute(
                "SELECT active FROM users WHERE user_id = ?", (user_id,)
            ).fetchone()
            if user is None or not bool(user["active"]):
                connection.rollback()
                raise UserNotFoundError("active local user does not exist")
            connection.execute(
                "DELETE FROM sessions WHERE expires_at <= ? OR revoked_at <= ?",
                (now, now - 24 * 60 * 60),
            )
            connection.execute(
                """
                INSERT INTO sessions(
                    token_sha256, user_id, csrf_sha256, created_at, expires_at, revoked_at
                ) VALUES(?, ?, ?, ?, ?, NULL)
                """,
                (
                    _token_digest(session_token),
                    user_id,
                    _token_digest(csrf_token),
                    now,
                    expires_at,
                ),
            )
            connection.commit()
        return SessionCredentials(
            session_token=session_token,
            csrf_token=csrf_token,
            expires_at=expires_at,
        )

    def authenticate_session(self, session_token: str | None) -> AuthenticatedSession | None:
        if not session_token or len(session_token) > 256:
            return None
        now = self._now()
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT users.*, sessions.expires_at
                FROM sessions
                JOIN users ON users.user_id = sessions.user_id
                WHERE sessions.token_sha256 = ?
                  AND sessions.revoked_at IS NULL
                """,
                (_token_digest(session_token),),
            ).fetchone()
            if row is None:
                return None
            if int(row["expires_at"]) <= now or not bool(row["active"]):
                connection.execute(
                    "DELETE FROM sessions WHERE token_sha256 = ?",
                    (_token_digest(session_token),),
                )
                return None
        return AuthenticatedSession(
            user=self._user_from_row(row),
            expires_at=int(row["expires_at"]),
        )

    def verify_csrf(self, session_token: str, csrf_token: str) -> bool:
        if (
            not session_token
            or not csrf_token
            or len(session_token) > 256
            or len(csrf_token) > 256
        ):
            return False
        now = self._now()
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT csrf_sha256 FROM sessions
                WHERE token_sha256 = ? AND revoked_at IS NULL AND expires_at > ?
                """,
                (_token_digest(session_token), now),
            ).fetchone()
        return row is not None and hmac.compare_digest(
            str(row["csrf_sha256"]), _token_digest(csrf_token)
        )

    def rotate_csrf(self, session_token: str) -> str | None:
        if not session_token or len(session_token) > 256:
            return None
        now = self._now()
        csrf_token = secrets.token_urlsafe(_CSRF_TOKEN_BYTES)
        with self._connect() as connection:
            cursor = connection.execute(
                """
                UPDATE sessions SET csrf_sha256 = ?
                WHERE token_sha256 = ? AND revoked_at IS NULL AND expires_at > ?
                """,
                (_token_digest(csrf_token), _token_digest(session_token), now),
            )
        return csrf_token if cursor.rowcount == 1 else None

    def revoke_session(self, session_token: str) -> bool:
        if not session_token or len(session_token) > 256:
            return False
        with self._connect() as connection:
            cursor = connection.execute(
                """
                UPDATE sessions SET revoked_at = ?
                WHERE token_sha256 = ? AND revoked_at IS NULL
                """,
                (self._now(), _token_digest(session_token)),
            )
        return cursor.rowcount == 1

    def revoke_user_sessions(self, user_id: str) -> int:
        with self._connect() as connection:
            cursor = connection.execute(
                """
                UPDATE sessions SET revoked_at = ?
                WHERE user_id = ? AND revoked_at IS NULL
                """,
                (self._now(), user_id),
            )
        return int(cursor.rowcount)

    def change_password(
        self,
        user_id: str,
        current_password: str,
        new_password: str,
    ) -> bool:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM users WHERE user_id = ?", (user_id,)
            ).fetchone()
            if row is None or not bool(row["active"]):
                connection.rollback()
                return False
            try:
                supplied = current_password.encode("utf-8")
            except (AttributeError, UnicodeEncodeError):
                supplied = b""
            if len(supplied) > _MAX_PASSWORD_BYTES:
                supplied = b""
            n, r, p = (
                int(row["password_n"]),
                int(row["password_r"]),
                int(row["password_p"]),
            )
            if n < (1 << 14) or n > (1 << 18) or r != 8 or p != 1:
                connection.rollback()
                raise HostAuthConfigurationError(
                    "credential database contains unsupported password parameters"
                )
            candidate = _derive_password_hash(
                supplied,
                bytes(row["password_salt"]),
                n=n,
                r=r,
                p=p,
            )
            if not hmac.compare_digest(candidate, bytes(row["password_hash"])):
                connection.rollback()
                return False
            salt = secrets.token_bytes(_SCRYPT_SALT_BYTES)
            password_hash = _derive_password_hash(_password_bytes(new_password), salt)
            now = self._now()
            connection.execute(
                """
                UPDATE users
                SET password_salt = ?, password_hash = ?, password_n = ?,
                    password_r = ?, password_p = ?, updated_at = max(?, updated_at + 1)
                WHERE user_id = ?
                """,
                (salt, password_hash, _SCRYPT_N, _SCRYPT_R, _SCRYPT_P, now, user_id),
            )
            connection.execute(
                "UPDATE sessions SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL",
                (now, user_id),
            )
            connection.commit()
        return True

    def reset_password(self, user_id: str, new_password: str) -> None:
        salt = secrets.token_bytes(_SCRYPT_SALT_BYTES)
        password_hash = _derive_password_hash(_password_bytes(new_password), salt)
        now = self._now()
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            cursor = connection.execute(
                """
                UPDATE users
                SET password_salt = ?, password_hash = ?, password_n = ?,
                    password_r = ?, password_p = ?, updated_at = max(?, updated_at + 1)
                WHERE user_id = ?
                """,
                (salt, password_hash, _SCRYPT_N, _SCRYPT_R, _SCRYPT_P, now, user_id),
            )
            if cursor.rowcount != 1:
                connection.rollback()
                raise UserNotFoundError("local user does not exist")
            connection.execute(
                "UPDATE sessions SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL",
                (now, user_id),
            )
            connection.commit()

    def disable_user(self, user_id: str) -> LocalUser:
        now = self._now()
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM users WHERE user_id = ?", (user_id,)
            ).fetchone()
            if row is None:
                connection.rollback()
                raise UserNotFoundError("local user does not exist")
            roles = tuple(json.loads(row["roles_json"]))
            if bool(row["active"]) and "admin" in roles:
                active_admins = int(
                    connection.execute(
                        """
                        SELECT COUNT(*) FROM users
                        WHERE active = 1 AND instr(roles_json, '"admin"') > 0
                        """
                    ).fetchone()[0]
                )
                if active_admins <= 1:
                    connection.rollback()
                    raise LastActiveAdminError(
                        "the last active administrator cannot be disabled"
                    )
            connection.execute(
                "UPDATE users SET active = 0, updated_at = max(?, updated_at + 1) WHERE user_id = ?",
                (now, user_id),
            )
            connection.execute(
                "UPDATE sessions SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL",
                (now, user_id),
            )
            connection.commit()
        return self.get_user(user_id)

    def enable_user(self, user_id: str) -> LocalUser:
        now = self._now()
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE users SET active = 1, updated_at = max(?, updated_at + 1) WHERE user_id = ?",
                (now, user_id),
            )
        if cursor.rowcount != 1:
            raise UserNotFoundError("local user does not exist")
        return self.get_user(user_id)

    def update_user_roles(
        self,
        user_id: str,
        roles: Sequence[str],
    ) -> LocalUser:
        normalized_roles = _validate_roles(roles)
        now = self._now()
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM users WHERE user_id = ?", (user_id,)
            ).fetchone()
            if row is None:
                connection.rollback()
                raise UserNotFoundError("local user does not exist")
            old_roles = tuple(json.loads(row["roles_json"]))
            if bool(row["active"]) and "admin" in old_roles and "admin" not in normalized_roles:
                active_admins = int(
                    connection.execute(
                        """
                        SELECT COUNT(*) FROM users
                        WHERE active = 1 AND instr(roles_json, '"admin"') > 0
                        """
                    ).fetchone()[0]
                )
                if active_admins <= 1:
                    connection.rollback()
                    raise LastActiveAdminError(
                        "the last active administrator cannot lose admin role"
                    )
            connection.execute(
                "UPDATE users SET roles_json = ?, updated_at = max(?, updated_at + 1) WHERE user_id = ?",
                (json.dumps(normalized_roles, separators=(",", ":")), now, user_id),
            )
            connection.execute(
                "UPDATE sessions SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL",
                (now, user_id),
            )
            connection.commit()
        return self.get_user(user_id)

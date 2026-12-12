from __future__ import annotations

import stat
from pathlib import Path

import pytest

from d2d.host import (
    BootstrapAlreadyCompletedError,
    HostAuthConfigurationError,
    LastActiveAdminError,
    LocalAuthStore,
    LoginRateLimitedError,
    PasswordPolicyError,
    UserAlreadyExistsError,
    capabilities_for_roles,
)


class FakeClock:
    def __init__(self) -> None:
        self.value = 1_800_000_000

    def __call__(self) -> float:
        return float(self.value)

    def advance(self, seconds: int) -> None:
        self.value += seconds


def make_store(
    tmp_path: Path,
    *,
    clock: FakeClock | None = None,
    session_ttl_seconds: int = 8 * 60 * 60,
) -> LocalAuthStore:
    return LocalAuthStore(
        tmp_path / "host-auth.sqlite",
        tenant_id="local",
        clock=clock or FakeClock(),
        session_ttl_seconds=session_ttl_seconds,
    )


def test_first_admin_bootstrap_is_one_time_and_users_are_tenant_bound(
    tmp_path: Path,
) -> None:
    store = make_store(tmp_path)
    assert not store.is_bootstrapped()

    admin = store.create_first_admin("Owner", "correct-horse-battery-42")
    analyst = store.create_user(
        "Analyst",
        "different-password-phrase",
        roles=("analyst",),
    )

    assert store.is_bootstrapped()
    assert admin.roles == ("admin",)
    assert analyst.roles == ("analyst",)
    assert admin.tenant_id == analyst.tenant_id == "local"
    assert [user.username for user in store.list_users()] == ["Analyst", "Owner"]
    with pytest.raises(BootstrapAlreadyCompletedError):
        store.create_first_admin("SecondOwner", "another-secure-password")


def test_passwords_are_scrypt_hashed_and_database_file_is_private(
    tmp_path: Path,
) -> None:
    password = "correct-horse-battery-42"
    store = make_store(tmp_path)
    store.create_first_admin("Owner", password)

    raw = store.path.read_bytes()
    assert password.encode() not in raw
    assert stat.S_IMODE(store.path.stat().st_mode) == 0o600
    assert store.authenticate_password("owner", password, client_key="127.0.0.1")
    assert store.authenticate_password("owner", "incorrect-password", client_key="127.0.0.1") is None
    assert store.authenticate_password("owner", "x" * 1025, client_key="127.0.0.1") is None
    with pytest.raises(PasswordPolicyError):
        store.create_user("NulPassword", "valid-prefix-\x00-suffix")


def test_username_normalization_prevents_duplicate_accounts(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.create_first_admin("Owner", "correct-horse-battery-42")

    with pytest.raises(UserAlreadyExistsError):
        store.create_user("owner", "different-password-phrase")


def test_login_nonce_is_one_time_and_expires(tmp_path: Path) -> None:
    clock = FakeClock()
    store = make_store(tmp_path, clock=clock)
    nonce = store.create_login_nonce()

    assert store.consume_login_nonce(nonce)
    assert not store.consume_login_nonce(nonce)

    expired = store.create_login_nonce()
    clock.advance(301)
    assert not store.consume_login_nonce(expired)


def test_session_and_csrf_tokens_are_opaque_rotatable_and_revocable(
    tmp_path: Path,
) -> None:
    store = make_store(tmp_path)
    admin = store.create_first_admin("Owner", "correct-horse-battery-42")
    credentials = store.create_session(admin.user_id)

    session = store.authenticate_session(credentials.session_token)
    assert session is not None
    assert session.user.user_id == admin.user_id
    assert store.verify_csrf(credentials.session_token, credentials.csrf_token)

    rotated = store.rotate_csrf(credentials.session_token)
    assert rotated is not None
    assert not store.verify_csrf(credentials.session_token, credentials.csrf_token)
    assert store.verify_csrf(credentials.session_token, rotated)

    assert store.revoke_session(credentials.session_token)
    assert store.authenticate_session(credentials.session_token) is None
    assert not store.verify_csrf(credentials.session_token, rotated)


def test_expired_session_is_rejected(tmp_path: Path) -> None:
    clock = FakeClock()
    store = make_store(tmp_path, clock=clock, session_ttl_seconds=300)
    admin = store.create_first_admin("Owner", "correct-horse-battery-42")
    credentials = store.create_session(admin.user_id)

    clock.advance(301)

    assert store.authenticate_session(credentials.session_token) is None


def test_login_rate_limit_is_applied_per_username_and_client(
    tmp_path: Path,
) -> None:
    clock = FakeClock()
    store = make_store(tmp_path, clock=clock)
    store.create_first_admin("Owner", "correct-horse-battery-42")

    for _ in range(5):
        assert store.authenticate_password(
            "Owner",
            "incorrect-password",
            client_key="127.0.0.1",
        ) is None

    with pytest.raises(LoginRateLimitedError):
        store.authenticate_password(
            "Owner",
            "correct-horse-battery-42",
            client_key="127.0.0.1",
        )

    clock.advance(301)
    assert store.authenticate_password(
        "Owner",
        "correct-horse-battery-42",
        client_key="127.0.0.1",
    ) is not None


def test_password_change_revokes_existing_sessions(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    admin = store.create_first_admin("Owner", "correct-horse-battery-42")
    credentials = store.create_session(admin.user_id)

    assert store.change_password(
        admin.user_id,
        "correct-horse-battery-42",
        "new-secure-password-phrase",
    )
    assert store.authenticate_session(credentials.session_token) is None
    assert store.authenticate_password("Owner", "correct-horse-battery-42") is None
    assert store.authenticate_password("Owner", "new-secure-password-phrase") is not None


def test_disable_and_role_change_revoke_sessions_and_preserve_last_admin(
    tmp_path: Path,
) -> None:
    store = make_store(tmp_path)
    first = store.create_first_admin("Owner", "correct-horse-battery-42")
    with pytest.raises(LastActiveAdminError):
        store.disable_user(first.user_id)

    second = store.create_user(
        "SecondOwner",
        "another-secure-password",
        roles=("admin",),
    )
    credentials = store.create_session(first.user_id)
    disabled = store.disable_user(first.user_id)

    assert not disabled.active
    assert store.authenticate_session(credentials.session_token) is None
    with pytest.raises(LastActiveAdminError):
        store.update_user_roles(second.user_id, ("analyst",))


def test_admin_password_reset_revokes_all_user_sessions(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    admin = store.create_first_admin("Owner", "correct-horse-battery-42")
    analyst = store.create_user("Analyst", "different-password-phrase")
    credentials = store.create_session(analyst.user_id)

    store.reset_password(analyst.user_id, "reset-password-phrase-2026")

    assert store.authenticate_session(credentials.session_token) is None
    assert store.authenticate_password("Analyst", "different-password-phrase") is None
    assert store.authenticate_password("Analyst", "reset-password-phrase-2026") is not None
    assert store.get_user(admin.user_id).active


def test_roles_map_to_engine_capabilities() -> None:
    admin = capabilities_for_roles(("admin",))
    viewer = capabilities_for_roles(("viewer",))

    assert "decision:submit" in admin
    assert "evidence:verify" in admin
    assert "trace:verify" in admin
    assert "evidence:read" in viewer
    assert "query:execute" in admin
    assert "query:execute" not in viewer
    with pytest.raises(ValueError):
        capabilities_for_roles(("unknown",))


def test_password_and_username_policies_fail_closed(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    with pytest.raises(PasswordPolicyError):
        store.create_first_admin("Owner", "short")
    with pytest.raises(ValueError):
        store.create_first_admin("not a username", "correct-horse-battery-42")
    with pytest.raises(ValueError):
        LocalAuthStore(tmp_path / "other.sqlite", tenant_id="../outside")


def test_database_rejects_symlinks_and_insecure_permissions(tmp_path: Path) -> None:
    target = tmp_path / "target.sqlite"
    target.write_bytes(b"not-a-database")
    link = tmp_path / "linked.sqlite"
    link.symlink_to(target)
    with pytest.raises(HostAuthConfigurationError):
        LocalAuthStore(link, tenant_id="local")

    shared = tmp_path / "shared"
    shared.mkdir(mode=0o777)
    shared.chmod(0o777)
    with pytest.raises(HostAuthConfigurationError):
        LocalAuthStore(shared / "host-auth.sqlite", tenant_id="local")

    readable = tmp_path / "readable.sqlite"
    readable.write_bytes(b"")
    readable.chmod(0o640)
    with pytest.raises(HostAuthConfigurationError):
        LocalAuthStore(readable, tenant_id="local")

"""Optional first-party reference-host primitives.

This package deliberately has no web-framework dependency. The ASGI adapter is
an optional layer built on these standard-library authentication primitives.
"""

from d2d.host.auth import (
    AuthenticatedSession,
    BootstrapAlreadyCompletedError,
    HostAuthConfigurationError,
    HostAuthError,
    LastActiveAdminError,
    LocalAuthStore,
    LocalUser,
    LoginRateLimitedError,
    PasswordPolicyError,
    SessionCredentials,
    UserAlreadyExistsError,
    UserNotFoundError,
    capabilities_for_roles,
)

__all__ = [
    "AuthenticatedSession",
    "BootstrapAlreadyCompletedError",
    "HostAuthConfigurationError",
    "HostAuthError",
    "LastActiveAdminError",
    "LocalAuthStore",
    "LocalUser",
    "LoginRateLimitedError",
    "PasswordPolicyError",
    "SessionCredentials",
    "UserAlreadyExistsError",
    "UserNotFoundError",
    "capabilities_for_roles",
]

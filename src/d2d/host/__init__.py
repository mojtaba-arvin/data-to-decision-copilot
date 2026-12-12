"""Optional first-party reference-host primitives.

This package deliberately has no web-framework dependency. The browser HTTP adapter
is built on these standard-library authentication primitives.
"""

from d2d.host.http import ReferenceHostHTTPServer, create_reference_server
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
    "ReferenceHostHTTPServer",
    "SessionCredentials",
    "UserAlreadyExistsError",
    "UserNotFoundError",
    "capabilities_for_roles",
    "create_reference_server",
]

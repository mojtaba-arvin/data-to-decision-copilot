"""Optional first-party reference-host primitives.

This package deliberately has no web-framework dependency. The browser HTTP adapter is provided separately by d2d.host.http.
"""

from d2d.core.decision_review_store import (
    DecisionReviewEvent,
    DecisionReviewVerification,
    SQLiteDecisionReviewStore,
)
from d2d.host.decision_review import record_decision_review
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
    "DecisionReviewEvent",
    "DecisionReviewVerification",
    "SQLiteDecisionReviewStore",
    "record_decision_review",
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

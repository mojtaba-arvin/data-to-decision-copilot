"""Host-authenticated decision review entry point."""
from __future__ import annotations

from d2d.core.decision_review_store import DecisionReviewEvent, SQLiteDecisionReviewStore
from d2d.core.decision_trace_store import SQLiteDecisionTraceStore
from d2d.host.auth import AuthenticatedSession
from d2d.protocols import Clock
from d2d.runtime_services import SystemClock


def record_decision_review(
    *,
    session: AuthenticatedSession,
    trace_id: str,
    status: str,
    review_store: SQLiteDecisionReviewStore,
    trace_store: SQLiteDecisionTraceStore,
    comment: str | None = None,
    re_evaluation_conditions: tuple[str, ...] = (),
    clock: Clock | None = None,
) -> DecisionReviewEvent:
    """Record a review using only the identity established by the authenticated host.

    This function is a host boundary, not a way for Engine callers to assert their
    own reviewer ID. Only an active administrator session may review a trace.
    The supplied trace store must already be scoped to the authenticated tenant.
    """
    now = (clock or SystemClock()).now()
    if not session.user.active or int(now.timestamp()) >= session.expires_at:
        raise PermissionError("an active authenticated session is required")
    if "admin" not in session.user.roles:
        raise PermissionError("the authenticated host role cannot review decisions")
    if review_store.path != trace_store.path:
        raise ValueError("review history must share the trace database to inherit its backup boundary")
    if trace_store.get(trace_id) is None:
        raise ValueError("decision trace does not exist in the authenticated tenant scope")
    return review_store.append(
        trace_id=trace_id,
        tenant_id=session.user.tenant_id,
        reviewer_id=session.user.user_id,
        status=status,
        created_at=now,
        comment=comment,
        re_evaluation_conditions=re_evaluation_conditions,
    )


__all__ = ["record_decision_review"]

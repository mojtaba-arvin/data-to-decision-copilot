"""Bounded in-flight query admission for authenticated REST principals."""
from __future__ import annotations

from threading import BoundedSemaphore, Lock


class PrincipalQueryLimiter:
    """Apply a fixed in-flight query ceiling independently to each principal.

    Callers must pass an identity obtained from the authenticated registry, not
    a request-supplied principal identifier. Entries are retained for the
    limiter lifetime; with an immutable registry their cardinality is bounded
    by the configured principal count.
    """

    def __init__(self, *, max_concurrent: int = 2) -> None:
        if isinstance(max_concurrent, bool) or not 1 <= max_concurrent <= 32:
            raise ValueError("max_concurrent must be between 1 and 32")
        self._max_concurrent = max_concurrent
        self._lock = Lock()
        self._slots: dict[str, BoundedSemaphore] = {}

    def _slot(self, principal_id: str) -> BoundedSemaphore:
        if not principal_id or principal_id != principal_id.strip():
            raise ValueError("principal_id must be a non-empty authenticated identifier")
        with self._lock:
            slot = self._slots.get(principal_id)
            if slot is None:
                slot = BoundedSemaphore(self._max_concurrent)
                self._slots[principal_id] = slot
            return slot

    def acquire(self, principal_id: str) -> bool:
        """Acquire one non-blocking slot; return false when this principal is at capacity."""
        return self._slot(principal_id).acquire(blocking=False)

    def release(self, principal_id: str) -> None:
        """Release a slot previously acquired for this principal."""
        self._slot(principal_id).release()

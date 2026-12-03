"""Default clock and operational event-sink adapters for public protocols."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from d2d.operational_events import emit_subsystem_event
from d2d.protocols import Clock, EventSink


@dataclass(frozen=True, slots=True)
class SystemClock:
    """Production clock returning timezone-aware UTC timestamps."""

    def now(self) -> datetime:
        return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class LoggingEventSink:
    """Default redacted logging adapter for allowlisted operational failures."""

    clock: Clock

    def emit(self, event: str, *, component: str, error: BaseException) -> None:
        emit_subsystem_event(event, component=component, error=error, clock=self.clock)


@dataclass(frozen=True, slots=True)
class NoOpEventSink:
    """Explicit sink for embedders that do not need operational event emission."""

    def emit(self, event: str, *, component: str, error: BaseException) -> None:
        return None


__all__ = ["LoggingEventSink", "NoOpEventSink", "SystemClock"]

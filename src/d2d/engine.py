"""Stable, Python-first public Engine facade.

The 0.x facade currently supports a local, single-tenant DuckDB deployment.
It deliberately imports the application runtime lazily so importing d2d does
not load FastAPI, MCP, browser UI, or model-provider integrations.
"""
from __future__ import annotations

import asyncio
import math
import time
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING, Any, Literal, cast

from d2d.core.authorization_audit import (
    AUTHORIZATION_POLICY_VERSION,
    AuthorizationAuditEvent,
    AuthorizationAuditJournal,
)
from d2d.core.contracts import Decision, DecisionClaim, DecisionTrace, Evidence
from d2d.core.query_planning import QueryBudgetExceededError
from d2d.protocols import EventSink
from d2d.runtime_metrics import Outcome, TenantRuntimeMetrics
from d2d.runtime_services import LoggingEventSink, SystemClock

if TYPE_CHECKING:
    from d2d.application import CopilotService


class EngineError(RuntimeError):
    """Base class for stable public Engine errors."""


class AuthorizationError(PermissionError):
    """Raised when an execution context lacks a required capability."""


class ResourceLimitError(EngineError):
    """Raised when a host-supplied execution budget is exhausted."""


class EngineClosedError(EngineError):
    """Raised when an operation is attempted after Engine.close()."""


class UnsupportedBackendError(EngineError):
    """Raised when the requested backend is not supported by this release."""


class EngineCapability(StrEnum):
    """Capabilities checked by the public Engine boundary."""

    QUERY_EXECUTE = "query:execute"
    SERVICE_READ = "service:read"
    SCHEMA_READ = "schema:read"
    HISTORY_READ = "history:read"
    EVIDENCE_READ = "evidence:read"
    EVIDENCE_VERIFY = "evidence:verify"
    TRACE_READ = "trace:read"
    TRACE_VERIFY = "trace:verify"
    DECISION_SUBMIT = "decision:submit"


_CAPABILITY_RESOURCE = {
    EngineCapability.QUERY_EXECUTE: "query",
    EngineCapability.SERVICE_READ: "service",
    EngineCapability.SCHEMA_READ: "catalog",
    EngineCapability.HISTORY_READ: "history",
    EngineCapability.EVIDENCE_READ: "evidence",
    EngineCapability.EVIDENCE_VERIFY: "evidence",
    EngineCapability.TRACE_READ: "trace",
    EngineCapability.TRACE_VERIFY: "trace",
    EngineCapability.DECISION_SUBMIT: "decision",
}


@dataclass(frozen=True, slots=True)
class ExecutionBudget:
    """Immutable per-subject limits; EngineConfig supplies the hard ceiling."""

    max_concurrent_requests: int = 1
    max_execution_seconds: float = 30.0
    max_rows: int = 1_000
    max_output_bytes: int = 1_000_000

    def __post_init__(self) -> None:
        for name, value in (
            ("max_concurrent_requests", self.max_concurrent_requests),
            ("max_rows", self.max_rows),
            ("max_output_bytes", self.max_output_bytes),
        ):
            if isinstance(value, bool) or value < 1:
                raise ValueError(f"{name} must be a positive integer")
        if (
            isinstance(self.max_execution_seconds, bool)
            or not math.isfinite(self.max_execution_seconds)
            or self.max_execution_seconds <= 0
        ):
            raise ValueError("max_execution_seconds must be finite and positive")


@dataclass(frozen=True, slots=True)
class ExecutionContext:
    """Trusted host-supplied capability context.

    The host authenticates the principal and constructs this value from its
    trusted principal record, never from request-body identity fields. The
    context binds a subject, one tenant, least-privilege capabilities and a
    bounded resource budget. It is not a cryptographic identity token and
    cannot isolate malicious code in the same Python process. Each Engine
    instance is bound to one tenant; shared multi-tenant storage isolation is
    a separate acceptance gate.
    """

    subject_id: str
    tenant_id: str
    capabilities: frozenset[str | EngineCapability]
    budget: ExecutionBudget = ExecutionBudget()

    def __post_init__(self) -> None:
        for name, value in (("subject_id", self.subject_id), ("tenant_id", self.tenant_id)):
            if not value.strip() or len(value) > 256 or any(ord(char) < 32 for char in value):
                raise ValueError(f"{name} must be a non-empty, bounded identifier")
        normalized = frozenset(str(item) for item in self.capabilities)
        allowed = {item.value for item in EngineCapability}
        unknown = normalized - allowed
        if unknown:
            raise ValueError("capabilities contain unsupported values")
        object.__setattr__(self, "capabilities", normalized)


@dataclass(frozen=True, slots=True)
class EngineConfig:
    """Configuration for the local DuckDB Engine and its host-owned audit sidecar."""

    catalog_path: str
    backend: Literal["duckdb"] = "duckdb"
    evidence_path: str | None = None
    history_path: str | None = None
    history_max_records: int | None = None
    trace_path: str | None = None
    journal_archive_dir: str | None = None
    provider: Literal["rules", "ollama"] = "rules"
    model: str = "qwen3:8b"
    ollama_timeout_seconds: float = 30.0
    isolated_worker: bool = False
    sandbox_image: str | None = None
    tenant_id: str = "local"
    max_budget: ExecutionBudget = ExecutionBudget()
    authorization_audit_path: str | None = None

    def __post_init__(self) -> None:
        if self.backend != "duckdb":
            raise UnsupportedBackendError(
                "this release supports only the local DuckDB backend"
            )
        if not self.catalog_path or not self.catalog_path.strip():
            raise ValueError("catalog_path must not be empty")
        if not self.tenant_id.strip() or len(self.tenant_id) > 256:
            raise ValueError("tenant_id must be a non-empty, bounded identifier")
        for name, value in (("evidence_path", self.evidence_path), ("authorization_audit_path", self.authorization_audit_path), ("history_path", self.history_path), ("trace_path", self.trace_path)):
            if value is not None and not value.strip():
                raise ValueError(f"{name} must not be empty when configured")


@dataclass(frozen=True, slots=True)
class QueryRequest:
    """One natural-language, read-only analytics request."""

    question: str

    def __post_init__(self) -> None:
        if not self.question.strip():
            raise ValueError("question must not be empty")


@dataclass(frozen=True, slots=True)
class HumanProposalRequest:
    """A caller-authored proposal to be checked by the existing decision policy."""

    question: str
    evidence_id: str
    decision: Decision
    claims: tuple[DecisionClaim, ...]

    def __post_init__(self) -> None:
        if not self.question.strip() or not self.evidence_id.strip():
            raise ValueError("question and evidence_id must not be empty")
        if self.decision.evidence_ids != (self.evidence_id,):
            raise ValueError("decision must reference exactly the submitted evidence")
        if not self.claims:
            raise ValueError("at least one evidence-backed claim is required")
        if any(claim.evidence_ids != (self.evidence_id,) for claim in self.claims):
            raise ValueError("each claim must reference the submitted evidence")


@dataclass(frozen=True, slots=True)
class QueryResult:
    """Typed query output with an immutable reference to persisted evidence."""

    question: str
    columns: tuple[str, ...]
    rows: tuple[tuple[object, ...], ...]
    truncated: bool
    evidence_id: str
    evidence_sequence: int
    schema_fingerprint: str
    planner_reference: str
    prompt_sha256: str | None
    created_at: datetime


@dataclass(frozen=True, slots=True)
class IntegrityReport:
    """Stable public summary of a journal verification operation."""

    valid: bool
    records_checked: int
    evidence_checked: int = 0
    error: str | None = None
    authorization_audit_checked: int = 0


class Engine:
    """Embeddable, local analytics Engine with explicit lifecycle.

    Engine instances enforce per-subject request concurrency and resource
    budgets, but the underlying application runtime is not guaranteed to be
    safe for arbitrary concurrent use across threads or event loops. Use one
    instance per worker/task. Use aquery() from async applications;
    query() is a synchronous convenience for callers without a running event
    loop. Cancellation propagates through the async boundary, but this release
    does not guarantee interruption of an already-running native DB operation.
    """

    def __init__(
        self,
        service: CopilotService,
        *,
        tenant_id: str = "local",
        max_budget: ExecutionBudget | None = None,
        event_sink: EventSink | None = None,
        authorization_audit_journal: AuthorizationAuditJournal | None = None,
        require_authorization_audit: bool = False,
    ) -> None:
        self._service = service
        self._tenant_id = tenant_id
        self._max_budget = max_budget or ExecutionBudget()
        self._event_sink = event_sink or LoggingEventSink(SystemClock())
        audit_path = getattr(service, "authorization_audit_path", None)
        if authorization_audit_journal is None and audit_path and audit_path != ":memory:":
            authorization_audit_journal = AuthorizationAuditJournal(audit_path)
        if require_authorization_audit and authorization_audit_journal is None:
            raise ValueError("a persistent authorization audit journal is required")
        self._authorization_audit_journal = authorization_audit_journal
        self._require_authorization_audit = require_authorization_audit or authorization_audit_journal is not None
        self._subject_lock = Lock()
        self._active_by_subject: dict[str, int] = {}
        self._limits_by_subject: dict[str, int] = {}
        self._closed = False
        self._runtime_metrics = TenantRuntimeMetrics(tenant_id)

    @property
    def tenant_id(self) -> str:
        """Return the immutable tenant binding for this Engine instance."""
        return self._tenant_id

    @property
    def authorization_audit_journal(self) -> AuthorizationAuditJournal | None:
        """Return the host-owned authorization journal for verification and backup."""
        return self._authorization_audit_journal

    @classmethod
    def open(cls, config: EngineConfig, *, event_sink: EventSink | None = None) -> Engine:
        """Open an Engine using this release's supported DuckDB backend."""
        if config.backend != "duckdb":
            raise UnsupportedBackendError(
                "this release supports only the local DuckDB backend"
            )
        # Keep application orchestration and optional integrations out of the
        # import path for consumers that only import public API types.
        from d2d.application import build_service

        resolved_event_sink = event_sink or LoggingEventSink(SystemClock())

        if config.catalog_path == ":memory:":
            if config.evidence_path is None or config.history_path is None:
                raise ValueError(
                    "an in-memory catalog requires explicit evidence_path and history_path"
                )
            catalog_path = config.catalog_path
            evidence_path = config.evidence_path
            history_path = config.history_path
            default_trace_path = Path(evidence_path).with_name(
                f"{Path(evidence_path).stem}.traces.sqlite"
            )
        else:
            catalog = Path(config.catalog_path).expanduser().resolve()
            catalog_path = str(catalog)
            evidence_path = config.evidence_path or str(
                catalog.with_name(f"{catalog.stem}.evidence.sqlite")
            )
            history_path = config.history_path or str(
                catalog.with_name(f"{catalog.stem}.history.sqlite")
            )
            default_trace_path = catalog.with_name(f"{catalog.stem}.traces.sqlite")
        trace_path = config.trace_path or str(default_trace_path)
        audit_path = config.authorization_audit_path or evidence_path
        if audit_path == ":memory:":
            raise ValueError(
                "authorization_audit_path must be a persistent file for Engine.open()"
            )
        service = build_service(
            catalog_path=catalog_path,
            evidence_path=evidence_path,
            history_path=history_path,
            history_max_records=config.history_max_records,
            trace_path=trace_path,
            journal_archive_dir=config.journal_archive_dir,
            provider=config.provider,
            model=config.model,
            ollama_timeout_seconds=config.ollama_timeout_seconds,
            isolated_worker=config.isolated_worker,
            sandbox_image=config.sandbox_image,
            event_sink=resolved_event_sink,
        )
        return cls(
            service,
            tenant_id=config.tenant_id,
            max_budget=config.max_budget,
            event_sink=resolved_event_sink,
            authorization_audit_journal=AuthorizationAuditJournal(audit_path),
            require_authorization_audit=True,
        )

    async def query_payload(
        self, request: QueryRequest, *, context: ExecutionContext
    ) -> dict[str, object]:
        """Return the complete, budget-enforced response for trusted transport adapters."""
        self._ensure_open()
        self._require(context, EngineCapability.QUERY_EXECUTE)
        try:
            self._acquire_subject_slot(context)
        except ResourceLimitError:
            self._runtime_metrics.record_budget_denial()
            raise

        self._runtime_metrics.begin_request()
        outcome: Outcome = "failed"
        started = time.perf_counter()
        try:
            try:
                payload = await self._service.query(
                    request.question,
                    max_rows=context.budget.max_rows,
                    max_output_bytes=context.budget.max_output_bytes,
                    max_execution_seconds=context.budget.max_execution_seconds,
                )
            except QueryBudgetExceededError:
                outcome = "budget_denied"
                raise ResourceLimitError("execution budget exceeded") from None
            outcome = "completed"
            return payload
        finally:
            self._runtime_metrics.finish_request(
                outcome, (time.perf_counter() - started) * 1_000
            )
            self._release_subject_slot(context)

    async def aquery(
        self, request: QueryRequest, *, context: ExecutionContext
    ) -> QueryResult:
        """Execute a query asynchronously and persist its evidence."""
        payload = await self.query_payload(request, context=context)
        try:
            rows = cast(list[list[object]], payload["rows"])
            columns = cast(list[str], payload["columns"])
            return QueryResult(
                question=cast(str, payload["question"]),
                columns=tuple(columns),
                rows=tuple(tuple(row) for row in rows),
                truncated=cast(bool, payload["truncated"]),
                evidence_id=cast(str, payload["evidence_id"]),
                evidence_sequence=cast(int, payload["evidence_sequence"]),
                schema_fingerprint=cast(str, payload["schema_fingerprint"]),
                planner_reference=cast(str, payload["planner_reference"]),
                prompt_sha256=cast(str | None, payload["prompt_sha256"]),
                created_at=datetime.fromisoformat(cast(str, payload["created_at"])),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise EngineError("application runtime returned an invalid query result") from exc

    def query(
        self, request: QueryRequest, *, context: ExecutionContext
    ) -> QueryResult:
        """Execute synchronously when no event loop is already running."""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(self.aquery(request, context=context))
        raise RuntimeError(
            "Engine.query() cannot run inside an event loop; use await Engine.aquery()"
        )

    def runtime_metrics(self, *, context: ExecutionContext) -> dict[str, Any]:
        """Return counters for this tenant only; host-wide process metrics stay host-owned."""
        self._ensure_open()
        self._require(context, EngineCapability.SERVICE_READ)
        return {
            "schema_version": 1,
            "tenant_id": self._tenant_id,
            "requests": self._runtime_metrics.snapshot(),
        }

    def record_admission_denial(self) -> None:
        """Count a trusted transport's non-blocking admission rejection."""
        self._ensure_open()
        self._runtime_metrics.record_budget_denial()

    def get_evidence(
        self, evidence_id: str, *, context: ExecutionContext
    ) -> Evidence | None:
        """Retrieve an immutable evidence record by its stable ID."""
        self._ensure_open()
        self._require(context, EngineCapability.EVIDENCE_READ)
        return self._service.get_evidence(evidence_id)

    def verify_evidence(self, *, context: ExecutionContext) -> IntegrityReport:
        """Verify the complete evidence journal."""
        self._ensure_open()
        self._require(context, EngineCapability.EVIDENCE_VERIFY)
        report = self._service.verify_evidence()
        audit_report = (
            self._authorization_audit_journal.verify()
            if self._authorization_audit_journal is not None
            else None
        )
        audit_valid = audit_report is None or audit_report.valid
        return IntegrityReport(
            valid=report.valid and audit_valid,
            records_checked=report.records_checked,
            authorization_audit_checked=(
                0 if audit_report is None else audit_report.records_checked
            ),
            error=report.error or (None if audit_report is None else audit_report.error),
        )

    def submit_human_proposal_payload(
        self, request: HumanProposalRequest, *, context: ExecutionContext
    ) -> dict[str, object]:
        """Return policy metadata and trace payload for trusted transport adapters."""
        self._ensure_open()
        self._require(context, EngineCapability.DECISION_SUBMIT)
        payload = self._service.decide(
            question=request.question,
            evidence_id=request.evidence_id,
            decision=request.decision.model_dump(mode="json"),
            claims=[claim.model_dump(mode="json") for claim in request.claims],
        )
        if payload.get("proposal_origin") != "caller_supplied":
            raise EngineError("decision runtime did not confirm caller-supplied proposal origin")
        return payload

    def submit_human_proposal(
        self, request: HumanProposalRequest, *, context: ExecutionContext
    ) -> DecisionTrace:
        """Persist a caller-authored proposal after evidence and policy verification.

        This method does not synthesize recommendations. The caller supplies
        the decision and claims; the existing policy evaluates them against the
        exact query evidence before a trace can be persisted.
        """
        payload = self.submit_human_proposal_payload(request, context=context)
        try:
            return DecisionTrace.model_validate(payload["trace"])
        except (KeyError, TypeError, ValueError) as exc:
            raise EngineError("decision runtime returned an invalid trace") from exc

    def get_trace(
        self, trace_id: str, *, context: ExecutionContext
    ) -> DecisionTrace | None:
        """Retrieve a trace after verifying its journal and linked evidence."""
        self._ensure_open()
        self._require(context, EngineCapability.TRACE_READ)
        return self._service.get_trace(trace_id)

    def verify_traces(self, *, context: ExecutionContext) -> IntegrityReport:
        """Verify the trace journal and all evidence references."""
        self._ensure_open()
        self._require(context, EngineCapability.TRACE_VERIFY)
        report = self._service.verify_traces()
        return IntegrityReport(
            valid=report.valid,
            records_checked=report.records_checked,
            evidence_checked=report.evidence_checked,
            error=report.error,
        )

    def readiness(self, *, context: ExecutionContext) -> dict[str, object]:
        self._ensure_open()
        self._require(context, EngineCapability.SERVICE_READ)
        return self._service.readiness()

    def schema(self, *, context: ExecutionContext) -> dict[str, object]:
        self._ensure_open()
        self._require(context, EngineCapability.SCHEMA_READ)
        return self._service.schema()

    def history(self, *, context: ExecutionContext) -> list[dict[str, object]]:
        self._ensure_open()
        self._require(context, EngineCapability.HISTORY_READ)
        return self._service.history()

    def list_traces(self, *, context: ExecutionContext) -> list[dict[str, object]]:
        self._ensure_open()
        self._require(context, EngineCapability.TRACE_READ)
        return self._service.traces()

    def close(self) -> None:
        """Close the Engine's owned runtime resources; safe to call repeatedly."""
        if not self._closed:
            self._service.close()
            self._closed = True

    def __enter__(self) -> Engine:
        self._ensure_open()
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.close()

    def _ensure_open(self) -> None:
        if self._closed:
            raise EngineClosedError("Engine is closed")

    def _record_authorization(
        self,
        context: object,
        capability: EngineCapability,
        *,
        decision: Literal["allow", "deny"],
        reason_code: str,
    ) -> None:
        journal = self._authorization_audit_journal
        if journal is None:
            if self._require_authorization_audit:
                raise AuthorizationError("authorization audit journal is unavailable")
            return
        trusted_context = context if type(context) is ExecutionContext else None
        event = AuthorizationAuditEvent(
            tenant_id=self._tenant_id,
            subject_id=None if trusted_context is None else trusted_context.subject_id,
            presented_tenant_id=(
                None if trusted_context is None else trusted_context.tenant_id
            ),
            resource=_CAPABILITY_RESOURCE[capability],
            action=capability.value,
            decision=decision,
            reason_code=reason_code,
            policy_version=AUTHORIZATION_POLICY_VERSION,
        )
        try:
            journal.append(event)
        except Exception as exc:
            raise AuthorizationError(
                "authorization audit unavailable; request denied"
            ) from exc

    def _require(
        self, context: ExecutionContext, capability: EngineCapability
    ) -> None:
        if type(context) is not ExecutionContext:
            error = AuthorizationError("a host-constructed ExecutionContext is required")
            self._record_authorization(
                context, capability, decision="deny", reason_code="context_untrusted"
            )
            self._emit_authorization_event(error)
            raise error
        if context.tenant_id != self._tenant_id:
            error = AuthorizationError("execution context tenant does not match this Engine")
            self._record_authorization(
                context, capability, decision="deny", reason_code="tenant_mismatch"
            )
            self._emit_authorization_event(error)
            raise error
        budget = context.budget
        if (
            budget.max_concurrent_requests > self._max_budget.max_concurrent_requests
            or budget.max_execution_seconds > self._max_budget.max_execution_seconds
            or budget.max_rows > self._max_budget.max_rows
            or budget.max_output_bytes > self._max_budget.max_output_bytes
        ):
            error = AuthorizationError("execution budget exceeds Engine policy")
            self._record_authorization(
                context, capability, decision="deny", reason_code="budget_exceeds_policy"
            )
            self._emit_authorization_event(error)
            raise error
        if capability.value not in context.capabilities:
            error = AuthorizationError(
                f"execution context lacks required capability: {capability.value}"
            )
            self._record_authorization(
                context, capability, decision="deny", reason_code="capability_missing"
            )
            self._emit_authorization_event(error)
            raise error
        self._record_authorization(
            context, capability, decision="allow", reason_code="capability_granted"
        )

    def _emit_authorization_event(self, error: BaseException) -> None:
        self._event_sink.emit("authorization_denied", component="engine", error=error)

    def _emit_budget_event(self, error: BaseException) -> None:
        self._event_sink.emit("execution_budget_exceeded", component="engine", error=error)

    def _acquire_subject_slot(self, context: ExecutionContext) -> None:
        subject = context.subject_id
        requested_limit = context.budget.max_concurrent_requests
        with self._subject_lock:
            active = self._active_by_subject.get(subject, 0)
            effective_limit = min(
                requested_limit, self._limits_by_subject.get(subject, requested_limit)
            )
            if active >= effective_limit:
                error = ResourceLimitError("per-subject concurrency budget exceeded")
                self._emit_budget_event(error)
                raise error
            self._active_by_subject[subject] = active + 1
            self._limits_by_subject[subject] = effective_limit

    def _release_subject_slot(self, context: ExecutionContext) -> None:
        subject = context.subject_id
        with self._subject_lock:
            active = self._active_by_subject.get(subject, 0) - 1
            if active <= 0:
                self._active_by_subject.pop(subject, None)
                self._limits_by_subject.pop(subject, None)
            else:
                self._active_by_subject[subject] = active


__all__ = [
    "AuthorizationError",
    "Engine",
    "EngineCapability",
    "ExecutionBudget",
    "EngineClosedError",
    "EngineConfig",
    "EngineError",
    "ExecutionContext",
    "HumanProposalRequest",
    "IntegrityReport",
    "QueryRequest",
    "ResourceLimitError",
    "QueryResult",
    "UnsupportedBackendError",
]

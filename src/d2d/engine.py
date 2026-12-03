"""Stable, Python-first public Engine facade.

The 0.x facade currently supports a local, single-tenant DuckDB deployment.
It deliberately imports the application runtime lazily so importing d2d does
not load FastAPI, MCP, browser UI, or model-provider integrations.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Literal, cast

from d2d.core.contracts import Decision, DecisionClaim, DecisionTrace, Evidence

if TYPE_CHECKING:
    from d2d.application import CopilotService


class EngineError(RuntimeError):
    """Base class for stable public Engine errors."""


class AuthorizationError(PermissionError):
    """Raised when an execution context lacks a required capability."""


class EngineClosedError(EngineError):
    """Raised when an operation is attempted after Engine.close()."""


class UnsupportedBackendError(EngineError):
    """Raised when the requested backend is not supported by this release."""


class EngineCapability(StrEnum):
    """Capabilities checked by the public Engine boundary."""

    QUERY_EXECUTE = "query:execute"
    EVIDENCE_READ = "evidence:read"
    EVIDENCE_VERIFY = "evidence:verify"
    TRACE_READ = "trace:read"
    TRACE_VERIFY = "trace:verify"
    DECISION_SUBMIT = "decision:submit"


@dataclass(frozen=True, slots=True)
class ExecutionContext:
    """Trusted host-supplied principal and capability context.

    The host must authenticate the principal before constructing this object.
    This value is not proof of identity and cannot isolate malicious code in
    the same Python process. This release is single-tenant; tenant routing is
    intentionally not represented until the isolation contract is complete.
    """

    subject_id: str
    capabilities: frozenset[str | EngineCapability]
    purpose: str = "analytics"

    def __post_init__(self) -> None:
        if not self.subject_id.strip():
            raise ValueError("subject_id must not be empty")
        if not self.purpose.strip():
            raise ValueError("purpose must not be empty")
        normalized = frozenset(str(item) for item in self.capabilities)
        object.__setattr__(self, "capabilities", normalized)


@dataclass(frozen=True, slots=True)
class EngineConfig:
    """Configuration for the currently supported local DuckDB Engine."""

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

    def __post_init__(self) -> None:
        if self.backend != "duckdb":
            raise UnsupportedBackendError(
                "this release supports only the local DuckDB backend"
            )
        if not self.catalog_path or not self.catalog_path.strip():
            raise ValueError("catalog_path must not be empty")
        for name, value in (("evidence_path", self.evidence_path), ("history_path", self.history_path), ("trace_path", self.trace_path)):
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


class Engine:
    """Embeddable, local analytics Engine with explicit lifecycle.

    Engine instances are not guaranteed to be thread-safe or safe for
    concurrent calls. Use one instance per worker/task until the execution
    governance contract is implemented. Use aquery() from async applications;
    query() is a synchronous convenience for callers without a running event
    loop. Cancellation propagates through the async boundary, but this release
    does not guarantee interruption of an already-running native DB operation.
    """

    def __init__(self, service: CopilotService) -> None:
        self._service = service
        self._closed = False

    @classmethod
    def open(cls, config: EngineConfig) -> Engine:
        """Open an Engine using this release's supported DuckDB backend."""
        if config.backend != "duckdb":
            raise UnsupportedBackendError(
                "this release supports only the local DuckDB backend"
            )
        # Keep application orchestration and optional integrations out of the
        # import path for consumers that only import public API types.
        from d2d.application import build_service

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
        )
        return cls(service)

    async def aquery(
        self, request: QueryRequest, *, context: ExecutionContext
    ) -> QueryResult:
        """Execute a query asynchronously and persist its evidence."""
        self._ensure_open()
        self._require(context, EngineCapability.QUERY_EXECUTE)
        payload = await self._service.query(request.question)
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
        return IntegrityReport(
            valid=report.valid,
            records_checked=report.records_checked,
            error=report.error,
        )

    def submit_human_proposal(
        self, request: HumanProposalRequest, *, context: ExecutionContext
    ) -> DecisionTrace:
        """Persist a caller-authored proposal after evidence and policy verification.

        This method does not synthesize recommendations. The caller supplies
        the decision and claims; the existing policy evaluates them against the
        exact query evidence before a trace can be persisted.
        """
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

    @staticmethod
    def _require(
        context: ExecutionContext, capability: EngineCapability
    ) -> None:
        if not isinstance(context, ExecutionContext):
            raise TypeError("context must be an ExecutionContext")
        if capability.value not in context.capabilities:
            raise AuthorizationError(
                f"execution context lacks required capability: {capability.value}"
            )


__all__ = [
    "AuthorizationError",
    "Engine",
    "EngineCapability",
    "EngineClosedError",
    "EngineConfig",
    "EngineError",
    "ExecutionContext",
    "HumanProposalRequest",
    "IntegrityReport",
    "QueryRequest",
    "QueryResult",
    "UnsupportedBackendError",
]

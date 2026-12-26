"""Public structural contracts for source, planning, execution and journals.

Adapters implement these protocols without inheriting from framework base
classes. Importing this module does not import any concrete database, web or
model-provider integration.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol, runtime_checkable

from d2d.connectors.base import DataSource, SchemaSnapshot
from d2d.connectors.source_contracts import (
    IncrementalSource,
    SourceCapabilities,
    SourceChangeType,
    SourceCursor,
    SourceIdentity,
    SourceProvenance,
    SourceReadError,
    SourceReadErrorCode,
    SourceReadMode,
    SourceReadPage,
    SourceReadRequest,
    SourceRecordChange,
    SourceSnapshot,
    source_snapshot_digest,
)
from d2d.core.contracts import DecisionTrace, Evidence
from d2d.core.decision_contracts import DecisionPlan, PlannerIdentity, PlannerRequest, PolicyReport
from d2d.core.model_contracts import StructuredGenerationRequest
from d2d.core.query_contracts import QueryPlan
from d2d.query_history import QueryHistoryItem

AdapterIsolationScope = Literal["none", "connection", "database_file", "process", "tenant"]


@dataclass(frozen=True, slots=True)
class AdapterCapabilities:
    """Explicit, reviewable guarantees provided by one adapter or composition."""

    adapter_id: str
    version: str
    tenant_scoping: bool = False
    read_only_enforced: bool = False
    transactional_writes: bool = False
    durable_append: bool = False
    bounded_execution: bool = False
    isolation_scope: AdapterIsolationScope = "none"
    limitations: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.adapter_id.strip() or not self.version.strip():
            raise ValueError("adapter identity and version must not be empty")
        if self.tenant_scoping and self.isolation_scope not in {"process", "tenant"}:
            raise ValueError("tenant-scoped adapters must declare a process or tenant isolation scope")
        if not self.tenant_scoping and self.isolation_scope == "tenant":
            raise ValueError("tenant isolation scope requires tenant_scoping=True")
        if self.read_only_enforced and (self.transactional_writes or self.durable_append):
            raise ValueError("read-only adapters cannot declare write capabilities")


def require_adapter_capabilities(
    adapter: object,
    *,
    tenant_scoping: bool | None = None,
    read_only_enforced: bool | None = None,
    transactional_writes: bool | None = None,
    durable_append: bool | None = None,
    bounded_execution: bool | None = None,
    isolation_scope: AdapterIsolationScope | None = None,
) -> AdapterCapabilities:
    """Fail closed when an adapter does not declare every requested guarantee."""
    capabilities = getattr(adapter, "capabilities", None)
    if not isinstance(capabilities, AdapterCapabilities):
        raise TypeError("adapter must publish an AdapterCapabilities declaration")
    requirements = {
        "tenant_scoping": tenant_scoping,
        "read_only_enforced": read_only_enforced,
        "transactional_writes": transactional_writes,
        "durable_append": durable_append,
        "bounded_execution": bounded_execution,
        "isolation_scope": isolation_scope,
    }
    missing = [
        name for name, expected in requirements.items()
        if expected is not None and getattr(capabilities, name) != expected
    ]
    if missing:
        raise ValueError(
            f"{capabilities.adapter_id} does not satisfy required capabilities: "
            + ", ".join(missing)
        )
    return capabilities


@runtime_checkable
class HasAdapterCapabilities(Protocol):
    """Structural contract for adapters that publish explicit guarantees."""

    @property
    def capabilities(self) -> AdapterCapabilities: ...


@runtime_checkable
class Clock(Protocol):
    """Injectable source of timezone-aware wall-clock timestamps."""

    def now(self) -> datetime: ...


@runtime_checkable
class EventSink(Protocol):
    """Receive bounded, redacted operational failure events."""

    def emit(self, event: str, *, component: str, error: BaseException) -> None: ...


@runtime_checkable
class QueryPlannerIdentity(Protocol):
    """Immutable identity metadata for a query-planning implementation."""

    @property
    def planner_id(self) -> str: ...

    @property
    def version(self) -> str: ...

    @property
    def artifact_sha256(self) -> str: ...

    @property
    def prompt_sha256(self) -> str: ...

    @property
    def reference(self) -> str: ...


@runtime_checkable
class QueryPlanner(Protocol):
    """Translate a question and schema snapshot into a typed, fingerprint-bound plan."""

    @property
    def identity(self) -> QueryPlannerIdentity: ...

    def plan(self, question: str, snapshot: SchemaSnapshot) -> QueryPlan: ...


@runtime_checkable
class QueryExecutionResult(Protocol):
    """Backend-neutral result shape returned by a bounded query executor."""

    @property
    def columns(self) -> tuple[str, ...]: ...

    @property
    def rows(self) -> tuple[tuple[object, ...], ...]: ...

    @property
    def captured_rows(self) -> int: ...

    @property
    def output_bytes(self) -> int: ...

    @property
    def truncated(self) -> bool: ...


@runtime_checkable
class QueryExecutor(Protocol):
    """Execute a compiled, read-only query and return bounded typed results."""

    async def execute(
        self,
        sql: str,
        parameters: list[object] | tuple[object, ...] | None = None,
        *,
        dialect: str = "duckdb",
    ) -> QueryExecutionResult: ...


@runtime_checkable
class EvidenceVerification(Protocol):
    """Stable integrity fields returned by an evidence journal adapter."""

    @property
    def valid(self) -> bool: ...

    @property
    def records_checked(self) -> int: ...

    @property
    def error(self) -> str | None: ...


@runtime_checkable
class EvidenceReader(Protocol):
    """Read and verify evidence without requiring write access."""

    def get(self, evidence_id: str) -> Evidence | None: ...

    def verify(self) -> EvidenceVerification: ...


@runtime_checkable
class EvidenceStore(EvidenceReader, Protocol):
    """Append-only evidence journal used by the query runtime."""

    def append(self, evidence: Evidence) -> int: ...

    def count(self) -> int: ...


@runtime_checkable
class TraceVerification(Protocol):
    """Stable integrity fields returned by a trace journal adapter."""

    @property
    def valid(self) -> bool: ...

    @property
    def records_checked(self) -> int: ...

    @property
    def evidence_checked(self) -> int: ...

    @property
    def error(self) -> str | None: ...



@runtime_checkable
class PlannerProvider(Protocol):
    """Produce a typed decision proposal using only the verified PlannerRequest."""

    @property
    def identity(self) -> PlannerIdentity: ...

    def plan(self, request: PlannerRequest) -> DecisionPlan: ...


DecisionPlanner = PlannerProvider


@runtime_checkable
class PolicyIdentity(Protocol):
    """Immutable identity of the policy rules applied to a decision."""

    @property
    def policy_id(self) -> str: ...

    @property
    def version(self) -> str: ...

    @property
    def definition_sha256(self) -> str: ...

    @property
    def reference(self) -> str: ...


@runtime_checkable
class PolicyEngine(Protocol):
    """Evaluate a structured proposal against its linked, verified evidence."""

    @property
    def identity(self) -> PolicyIdentity: ...

    def evaluate(
        self, plan: DecisionPlan, *, evidence: tuple[Evidence, ...]
    ) -> PolicyReport: ...


@runtime_checkable
class StructuredPlanProvider(Protocol):
    """Generate bounded structured-plan text; parsing and trust remain in the caller."""

    def generate(self, request: StructuredGenerationRequest) -> str: ...


@runtime_checkable
class QueryHistoryStore(Protocol):
    """Replaceable, metadata-only query history with bounded reads."""

    @property
    def max_records(self) -> int | None: ...

    def append(self, item: QueryHistoryItem) -> None: ...

    def list(self, *, limit: int = 100) -> list[QueryHistoryItem]: ...

    def close(self) -> None: ...


@runtime_checkable
class TraceStore(Protocol):
    """Append-only decision-trace journal with evidence-aware replay."""

    def append(self, trace: DecisionTrace) -> int: ...

    def get(self, trace_id: str) -> DecisionTrace | None: ...

    def replay(
        self, trace_id: str, *, evidence_store: EvidenceReader
    ) -> DecisionTrace: ...

    def verify(
        self, *, evidence_store: EvidenceReader | None = None
    ) -> TraceVerification: ...

    def count(self) -> int: ...

    def list(
        self, *, limit: int = 100, evidence_store: EvidenceReader | None = None
    ) -> list[DecisionTrace]: ...


__all__ = [
    "AdapterCapabilities",
    "AdapterIsolationScope",
    "Clock",
    "HasAdapterCapabilities",
    "DataSource",
    "IncrementalSource",
    "SourceCapabilities",
    "SourceChangeType",
    "SourceCursor",
    "SourceIdentity",
    "SourceProvenance",
    "SourceReadError",
    "SourceReadErrorCode",
    "SourceReadMode",
    "SourceReadPage",
    "SourceReadRequest",
    "SourceRecordChange",
    "SourceSnapshot",
    "source_snapshot_digest",
    "DecisionPlan",
    "DecisionPlanner",
    "EventSink",
    "EvidenceReader",
    "EvidenceStore",
    "EvidenceVerification",
    "PlannerIdentity",
    "PlannerProvider",
    "PlannerRequest",
    "PolicyEngine",
    "PolicyIdentity",
    "PolicyReport",
    "QueryExecutionResult",
    "QueryExecutor",
    "QueryHistoryStore",
    "QueryPlan",
    "QueryPlanner",
    "QueryPlannerIdentity",
    "StructuredGenerationRequest",
    "StructuredPlanProvider",
    "TraceStore",
    "TraceVerification",
]

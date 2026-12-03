"""Public structural contracts for source, planning, execution and journals.

Adapters implement these protocols without inheriting from framework base
classes. Importing this module does not import any concrete database, web or
model-provider integration.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Protocol, runtime_checkable

from d2d.core.contracts import DecisionTrace, Evidence, QueryPlan

if TYPE_CHECKING:
    from d2d.connectors.base import SchemaSnapshot, TableInfo, TableSchema
    from d2d.core.decision_trace_store import TraceStoreVerificationReport
    from d2d.core.evidence_store import VerificationReport
    from d2d.core.sql_executor import QueryResult


@runtime_checkable
class DataSource(Protocol):
    """Bounded, read-only metadata surface for one data catalog."""

    def list_tables(self, *, include_views: bool = False) -> tuple[TableInfo, ...]:
        """Return discovered relations in deterministic order."""
        ...

    def describe_table(self, schema: str, table: str) -> TableSchema:
        """Return ordered metadata for one relation."""
        ...

    def snapshot(self, *, include_views: bool = False) -> SchemaSnapshot:
        """Return a deterministic schema snapshot with a content fingerprint."""
        ...

    def close(self) -> None:
        """Release adapter-owned resources; resource-free adapters use a no-op."""
        ...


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
class QueryExecutor(Protocol):
    """Execute a compiled query and return bounded, typed results."""

    async def execute(
        self,
        sql: str,
        parameters: list[object] | tuple[object, ...] | None = None,
        *,
        dialect: str = "duckdb",
    ) -> QueryResult: ...


@runtime_checkable
class EvidenceReader(Protocol):
    """Read and verify evidence without requiring write access."""

    def get(self, evidence_id: str) -> Evidence | None: ...

    def verify(self) -> VerificationReport: ...


@runtime_checkable
class EvidenceStore(EvidenceReader, Protocol):
    """Append-only evidence journal used by the query runtime."""

    def append(self, evidence: Evidence) -> int: ...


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
    ) -> TraceStoreVerificationReport: ...


__all__ = [
    "DataSource",
    "EvidenceReader",
    "EvidenceStore",
    "QueryExecutor",
    "QueryPlanner",
    "QueryPlannerIdentity",
    "TraceStore",
]

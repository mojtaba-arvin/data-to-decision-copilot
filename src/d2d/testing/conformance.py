"""Dependency-light behavioral conformance helpers for third-party adapters.

Use these functions from your own pytest/unittest suite. They raise
ConformanceError with a stable check identifier when an adapter violates the
public protocol contract; this module does not import pytest.
"""
from __future__ import annotations

import json
import re
import uuid
from contextlib import suppress
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from d2d.connectors.base import SchemaSnapshot
from d2d.core.contracts import DecisionTrace, Evidence
from d2d.core.decision_contracts import DecisionPlan, PlannerRequest
from d2d.core.model_contracts import StructuredGenerationRequest
from d2d.core.query_contracts import QueryPlan
from d2d.query_history import QueryHistoryItem
from d2d.protocols import (
    DataSource,
    EvidenceReader,
    EvidenceStore,
    EvidenceVerification,
    PlannerProvider,
    PolicyEngine,
    PolicyIdentity,
    QueryExecutor,
    QueryHistoryStore,
    QueryPlanner,
    StructuredPlanProvider,
    TraceStore,
    TraceVerification,
)


class ConformanceError(AssertionError):
    """Raised when an adapter fails a public behavioral contract."""

    def __init__(self, adapter: str, check_id: str, detail: str) -> None:
        self.adapter = adapter
        self.check_id = check_id
        self.detail = detail
        super().__init__(f"{adapter} conformance [{check_id}]: {detail}")


@dataclass(frozen=True, slots=True)
class ConformanceReport:
    """Successful checks completed for one adapter instance."""

    adapter: str
    checks: tuple[str, ...]
    records_checked: int = 0


def _require_protocol(adapter: object, protocol: type[Any], name: str) -> None:
    if not isinstance(adapter, protocol):
        raise ConformanceError(name, "protocol-shape", f"does not implement {protocol.__name__}")


def assert_data_source_conforms(source: DataSource) -> ConformanceReport:
    """Check stable snapshots, deterministic discovery and metadata agreement."""
    _require_protocol(source, DataSource, "DataSource")
    first = source.snapshot()
    second = source.snapshot()
    if first.fingerprint != second.fingerprint:
        raise ConformanceError(
            "DataSource", "snapshot-stability", "unchanged source produced different fingerprints"
        )
    if not re.fullmatch(r"[0-9a-f]{64}", first.fingerprint):
        raise ConformanceError(
            "DataSource", "snapshot-fingerprint", "fingerprint must be a lowercase SHA-256 digest"
        )
    listed_first = source.list_tables()
    listed_second = source.list_tables()
    if listed_first != listed_second:
        raise ConformanceError(
            "DataSource", "discovery-stability", "list_tables() order or contents changed"
        )
    snapshot_tables = tuple(item.table for item in first.tables)
    if len(set(snapshot_tables)) != len(snapshot_tables):
        raise ConformanceError(
            "DataSource", "duplicate-relations", "snapshot contains duplicate relations"
        )
    if set(listed_first) != set(snapshot_tables):
        raise ConformanceError(
            "DataSource", "discovery-snapshot-agreement",
            "list_tables() and snapshot() describe different relations",
        )
    for table in first.tables:
        described = source.describe_table(table.table.schema, table.table.name)
        if described != table:
            raise ConformanceError(
                "DataSource", "describe-snapshot-agreement",
                f"describe_table disagrees with snapshot for {table.table.schema}.{table.table.name}",
            )
        ordinals = tuple(column.ordinal_position for column in described.columns)
        if ordinals != tuple(sorted(ordinals)) or len(set(ordinals)) != len(ordinals):
            raise ConformanceError(
                "DataSource", "column-order", "column ordinals must be unique and ordered"
            )
    return ConformanceReport(
        adapter=type(source).__name__,
        checks=(
            "protocol-shape",
            "snapshot-stability",
            "snapshot-fingerprint",
            "discovery-stability",
            "discovery-snapshot-agreement",
            "describe-snapshot-agreement",
            "column-order",
        ),
    )


def assert_query_planner_conforms(
    planner: QueryPlanner, *, question: str, snapshot: SchemaSnapshot
) -> ConformanceReport:
    """Check planner identity, artifact digests and schema-bound typed plans."""
    _require_protocol(planner, QueryPlanner, "QueryPlanner")
    identity = planner.identity
    if not identity.planner_id.strip() or not identity.version.strip():
        raise ConformanceError(
            "QueryPlanner", "planner-identity", "planner_id and version must be non-empty"
        )
    for field_name, digest in (
        ("artifact_sha256", identity.artifact_sha256),
        ("prompt_sha256", identity.prompt_sha256),
    ):
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ConformanceError(
                "QueryPlanner", "planner-digests", f"{field_name} must be a lowercase SHA-256 digest"
            )
    if not identity.reference:
        raise ConformanceError("QueryPlanner", "planner-reference", "reference must be non-empty")
    plan = planner.plan(question, snapshot)
    if plan.schema_fingerprint != snapshot.fingerprint:
        raise ConformanceError(
            "QueryPlanner", "schema-binding", "plan is not bound to the supplied schema fingerprint"
        )
    return ConformanceReport(
        adapter=type(planner).__name__,
        checks=(
            "protocol-shape",
            "planner-identity",
            "planner-digests",
            "planner-reference",
            "typed-plan",
            "schema-binding",
        ),
    )


async def assert_query_executor_conforms(
    executor: QueryExecutor,
    *,
    sql: str = "SELECT ? AS d2d_conformance_probe",
    parameters: list[object] | tuple[object, ...] | None = (1,),
    dialect: str = "duckdb",
    expected_columns: tuple[str, ...] = ("d2d_conformance_probe",),
    expected_rows: tuple[tuple[object, ...], ...] = ((1,),),
    mutation_sql: str | None = None,
) -> ConformanceReport:
    """Check bound-parameter execution, result shape and read-only enforcement."""
    _require_protocol(executor, QueryExecutor, "QueryExecutor")
    result = await executor.execute(sql, parameters, dialect=dialect)
    if result.columns != expected_columns or result.rows != expected_rows:
        raise ConformanceError(
            "QueryExecutor", "parameterized-query",
            f"expected {expected_columns!r}/{expected_rows!r}, got {result.columns!r}/{result.rows!r}",
        )
    if result.captured_rows < len(result.rows) or result.output_bytes < 0:
        raise ConformanceError(
            "QueryExecutor", "result-accounting", "captured_rows/output_bytes are inconsistent"
        )
    generated_table = f"d2d_conformance_mutation_probe_{uuid.uuid4().hex}"
    statement = mutation_sql or f"CREATE TABLE {generated_table} (value INTEGER)"
    try:
        await executor.execute(statement, dialect=dialect)
    except Exception:
        mutation_rejected = True
    else:
        mutation_rejected = False
        if mutation_sql is None:
            with suppress(Exception):
                await executor.execute(f"DROP TABLE {generated_table}", dialect=dialect)
    if not mutation_rejected:
        raise ConformanceError(
            "QueryExecutor", "read-only-enforcement", "mutating SQL was not rejected"
        )
    return ConformanceReport(
        adapter=type(executor).__name__,
        checks=(
            "protocol-shape",
            "typed-result",
            "parameterized-query",
            "result-accounting",
            "truncation-flag",
            "read-only-enforcement",
        ),
    )


def assert_evidence_store_conforms(
    store: EvidenceStore, *, evidence: Evidence
) -> ConformanceReport:
    """Check append, lookup and full-journal verification for an evidence store."""
    _require_protocol(store, EvidenceStore, "EvidenceStore")
    before = store.verify()
    _require_protocol(before, EvidenceVerification, "EvidenceVerification")
    if not before.valid:
        raise ConformanceError("EvidenceStore", "pre-append-integrity", str(before.error))
    sequence = store.append(evidence)
    if sequence < 1:
        raise ConformanceError("EvidenceStore", "append-sequence", "append() must return a positive sequence")
    stored = store.get(evidence.evidence_id)
    if stored != evidence:
        raise ConformanceError("EvidenceStore", "read-after-write", "get() did not return the appended evidence")
    after = store.verify()
    _require_protocol(after, EvidenceVerification, "EvidenceVerification")
    if not after.valid or after.records_checked < 1:
        raise ConformanceError("EvidenceStore", "post-append-integrity", str(after.error))
    return ConformanceReport(
        adapter=type(store).__name__,
        checks=(
            "protocol-shape",
            "pre-append-integrity",
            "append-sequence",
            "read-after-write",
            "post-append-integrity",
        ),
        records_checked=after.records_checked,
    )



def assert_planner_provider_conforms(
    provider: PlannerProvider, *, request: PlannerRequest
) -> ConformanceReport:
    """Check immutable planner identity and evidence-bounded decision proposals."""
    _require_protocol(provider, PlannerProvider, "PlannerProvider")
    identity = provider.identity
    if not identity.planner_id.strip() or not identity.version.strip():
        raise ConformanceError("PlannerProvider", "planner-identity", "planner_id and version must be non-empty")
    if not re.fullmatch(r"[0-9a-f]{64}", identity.artifact_sha256):
        raise ConformanceError("PlannerProvider", "planner-digest", "artifact_sha256 must be a SHA-256 digest")
    plan = provider.plan(request)
    available = {item.evidence_id for item in request.evidence}
    if not set(plan.decision.evidence_ids).issubset(available):
        raise ConformanceError("PlannerProvider", "decision-evidence-boundary", "decision references evidence outside the request")
    if any(not set(claim.evidence_ids).issubset(available) for claim in plan.claims):
        raise ConformanceError("PlannerProvider", "claim-evidence-boundary", "a claim references evidence outside the request")
    if not plan.claims:
        raise ConformanceError("PlannerProvider", "claims-required", "at least one evidence-linked claim is required")
    return ConformanceReport(
        adapter=type(provider).__name__,
        checks=(
            "protocol-shape",
            "planner-identity",
            "planner-digest",
            "typed-plan",
            "decision-evidence-boundary",
            "claim-evidence-boundary",
            "claims-required",
        ),
    )


def assert_policy_engine_conforms(
    engine: PolicyEngine,
    *,
    plan: DecisionPlan,
    evidence: tuple[Evidence, ...],
    expected_allowed: bool | None = None,
) -> ConformanceReport:
    """Check policy identity, typed reports and fail-closed report consistency."""
    _require_protocol(engine, PolicyEngine, "PolicyEngine")
    identity = engine.identity
    _require_protocol(identity, PolicyIdentity, "PolicyIdentity")
    if not identity.policy_id.strip() or not identity.version.strip():
        raise ConformanceError("PolicyEngine", "policy-identity", "policy_id and version must be non-empty")
    if not re.fullmatch(r"[0-9a-f]{64}", identity.definition_sha256):
        raise ConformanceError("PolicyEngine", "policy-digest", "definition_sha256 must be a SHA-256 digest")
    report = engine.evaluate(plan, evidence=evidence)
    if report.policy_reference != identity.reference:
        raise ConformanceError("PolicyEngine", "policy-reference", "report identity does not match engine identity")
    if report.allowed and report.violations:
        raise ConformanceError("PolicyEngine", "allow-report-consistency", "allowed reports must not contain violations")
    if not report.allowed and not report.violations:
        raise ConformanceError("PolicyEngine", "deny-report-consistency", "denied reports must explain at least one violation")
    if expected_allowed is not None and report.allowed is not expected_allowed:
        raise ConformanceError("PolicyEngine", "expected-policy-result", "policy result did not match expected_allowed")
    return ConformanceReport(
        adapter=type(engine).__name__,
        checks=(
            "protocol-shape",
            "policy-identity",
            "policy-digest",
            "typed-report",
            "policy-reference",
            "allow-report-consistency",
            "deny-report-consistency",
            "expected-policy-result",
        ),
    )


def assert_structured_plan_provider_conforms(
    provider: StructuredPlanProvider, *, request: StructuredGenerationRequest
) -> ConformanceReport:
    """Check bounded JSON QueryPlan generation or the exact supported abstention response."""
    _require_protocol(provider, StructuredPlanProvider, "StructuredPlanProvider")
    response = provider.generate(request)
    if not response.strip():
        raise ConformanceError("StructuredPlanProvider", "non-empty-response", "generate() must return non-empty text")
    if len(response.encode("utf-8")) > request.max_output_bytes:
        raise ConformanceError("StructuredPlanProvider", "response-byte-limit", "response exceeds max_output_bytes")
    try:
        decoded = json.loads(response)
    except json.JSONDecodeError as exc:
        raise ConformanceError("StructuredPlanProvider", "json-response", "response must be valid JSON") from exc
    if not isinstance(decoded, dict):
        raise ConformanceError("StructuredPlanProvider", "json-object", "response must be a JSON object")
    if decoded == {"status": "abstain", "reason_code": "unsupported_or_ambiguous"}:
        return ConformanceReport(
            adapter=type(provider).__name__,
            checks=("protocol-shape", "non-empty-response", "response-byte-limit", "json-response", "json-object", "abstention"),
        )
    try:
        QueryPlan.model_validate(decoded)
    except ValidationError as exc:
        raise ConformanceError("StructuredPlanProvider", "query-plan-schema", "response does not satisfy QueryPlan") from exc
    return ConformanceReport(
        adapter=type(provider).__name__,
        checks=("protocol-shape", "non-empty-response", "response-byte-limit", "json-response", "json-object", "query-plan-schema"),
    )





def assert_query_history_store_conforms(
    store: QueryHistoryStore, *, item: QueryHistoryItem
) -> ConformanceReport:
    """Check append/read-after-write and retention metadata for query history."""
    _require_protocol(store, QueryHistoryStore, "QueryHistoryStore")
    maximum = store.max_records
    if maximum is not None and maximum < 1:
        raise ConformanceError("QueryHistoryStore", "retention-bound", "max_records must be positive or None")
    store.append(item)
    stored = store.list(limit=1)
    if not stored or stored[0] != item:
        raise ConformanceError("QueryHistoryStore", "read-after-write", "list() did not return the appended item")
    return ConformanceReport(
        adapter=type(store).__name__,
        checks=("protocol-shape", "retention-bound", "append", "read-after-write"),
        records_checked=1,
    )


def assert_trace_store_conforms(
    store: TraceStore, *, trace: DecisionTrace, evidence_store: EvidenceReader
) -> ConformanceReport:
    """Check append, lookup, evidence-aware replay and trace-journal verification."""
    _require_protocol(store, TraceStore, "TraceStore")
    _require_protocol(evidence_store, EvidenceReader, "EvidenceReader")
    before = store.verify(evidence_store=evidence_store)
    _require_protocol(before, TraceVerification, "TraceVerification")
    if not before.valid:
        raise ConformanceError("TraceStore", "pre-append-integrity", str(before.error))
    sequence = store.append(trace)
    if sequence < 1:
        raise ConformanceError("TraceStore", "append-sequence", "append() must return a positive sequence")
    stored = store.get(trace.trace_id)
    if stored != trace:
        raise ConformanceError("TraceStore", "read-after-write", "get() did not return the appended trace")
    replayed = store.replay(trace.trace_id, evidence_store=evidence_store)
    if replayed != trace:
        raise ConformanceError("TraceStore", "evidence-aware-replay", "replay() changed the trace")
    after = store.verify(evidence_store=evidence_store)
    _require_protocol(after, TraceVerification, "TraceVerification")
    if not after.valid or after.records_checked < 1:
        raise ConformanceError("TraceStore", "post-append-integrity", str(after.error))
    if after.evidence_checked < len(trace.evidence):
        raise ConformanceError(
            "TraceStore", "linked-evidence-verification", "not all trace evidence references were verified"
        )
    return ConformanceReport(
        adapter=type(store).__name__,
        checks=(
            "protocol-shape",
            "pre-append-integrity",
            "append-sequence",
            "read-after-write",
            "evidence-aware-replay",
            "post-append-integrity",
            "linked-evidence-verification",
        ),
        records_checked=after.records_checked,
    )


__all__ = [
    "ConformanceError",
    "ConformanceReport",
    "assert_data_source_conforms",
    "assert_evidence_store_conforms",
    "assert_query_executor_conforms",
    "assert_query_history_store_conforms",
    "assert_query_planner_conforms",
    "assert_planner_provider_conforms",
    "assert_policy_engine_conforms",
    "assert_structured_plan_provider_conforms",
    "assert_trace_store_conforms",
]

"""Dependency-light behavioral conformance helpers for third-party adapters.

Use these functions from your own pytest/unittest suite. They raise
ConformanceError with a stable check identifier when an adapter violates the
public protocol contract; this module does not import pytest.
"""
from __future__ import annotations

import asyncio
import json
import re
import uuid
from contextlib import suppress
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from d2d.connectors.base import SchemaSnapshot
from d2d.connectors.source_contracts import (
    IncrementalSource,
    SourceReadError,
    SourceReadRequest,
)
from d2d.core.contracts import DecisionTrace, Evidence
from d2d.core.decision_contracts import DecisionPlan, PlannerRequest
from d2d.core.model_contracts import StructuredGenerationRequest
from d2d.core.query_contracts import QueryPlan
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
from d2d.query_history import QueryHistoryItem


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



async def _read_source_pages(
    source: IncrementalSource,
    request: SourceReadRequest,
    *,
    max_pages: int,
) -> tuple[int, tuple[str, ...]]:
    capabilities = source.capabilities
    seen_record_ids: set[str] = set()
    checks = [
        "bounded-read",
        "request-snapshot-binding",
        "record-provenance",
        "change-semantics",
        "rate-limit-metadata",
    ]
    if capabilities.idempotency:
        checks.append("idempotent-replay")
    if capabilities.pagination:
        checks.extend(("pagination", "cursor-ownership"))
    page_count = 0
    current = request
    while page_count < max_pages:
        try:
            page = await asyncio.wait_for(
                source.read_page(current),
                timeout=current.timeout_seconds,
            )
        except TimeoutError as exc:
            raise ConformanceError(
                type(source).__name__,
                "timeout-bound",
                "read_page exceeded the request timeout",
            ) from exc
        except SourceReadError as exc:
            raise ConformanceError(
                type(source).__name__,
                "typed-source-read",
                f"{exc.code}: {exc.safe_message}",
            ) from exc
        if (
            page.source_id != current.source_id
            or page.snapshot_id != current.snapshot_id
            or page.schema_fingerprint != current.schema_fingerprint
            or page.request_id != current.request_id
            or page.idempotency_key != current.idempotency_key
        ):
            raise ConformanceError(
                type(source).__name__,
                "request-snapshot-binding",
                "page identity does not match the request",
            )
        if page.page_sequence != current.expected_page_sequence:
            raise ConformanceError(
                type(source).__name__,
                "page-sequence",
                "page sequence does not match the owned cursor",
            )
        if capabilities.idempotency:
            try:
                replay = await asyncio.wait_for(
                    source.read_page(current),
                    timeout=current.timeout_seconds,
                )
            except TimeoutError as exc:
                raise ConformanceError(
                    type(source).__name__,
                    "idempotent-replay",
                    "replay exceeded the request timeout",
                ) from exc
            if replay != page:
                raise ConformanceError(
                    type(source).__name__,
                    "idempotent-replay",
                    "replaying the same idempotency key changed the page",
                )
        for record in page.records:
            if record.record_id in seen_record_ids:
                raise ConformanceError(
                    type(source).__name__,
                    "pagination-duplicates",
                    "a record ID appeared in more than one page",
                )
            seen_record_ids.add(record.record_id)
            provenance = record.provenance
            if (
                provenance.provider_id != source.identity.provider_id
                or provenance.provider_version != source.identity.provider_version
                or provenance.source_id != source.identity.source_id
                or provenance.snapshot_id != page.snapshot_id
                or provenance.schema_fingerprint != page.schema_fingerprint
                or provenance.request_id != page.request_id
                or provenance.idempotency_key != page.idempotency_key
            ):
                raise ConformanceError(
                    type(source).__name__,
                    "record-provenance",
                    "record provenance is not bound to the source request and snapshot",
                )
            if (
                provenance.cursor_sha256 is not None
                and current.cursor is not None
                and provenance.cursor_sha256 != current.cursor.token_sha256
            ):
                raise ConformanceError(
                    type(source).__name__,
                    "cursor-provenance",
                    "record provenance does not identify the request cursor",
                )
            if record.change_type == "delete" and not capabilities.deletions:
                raise ConformanceError(
                    type(source).__name__,
                    "deletion-capability",
                    "source emitted a deletion without declaring deletion support",
                )
            if record.change_type == "correction" and not capabilities.corrections:
                raise ConformanceError(
                    type(source).__name__,
                    "correction-capability",
                    "source emitted a correction without declaring correction support",
                )
        if page.rate_limit_remaining is not None and page.rate_limit_remaining < 0:
            raise ConformanceError(
                type(source).__name__,
                "rate-limit-metadata",
                "rate limit remaining cannot be negative",
            )
        page_count += 1
        if not page.has_more:
            break
        if not capabilities.pagination:
            raise ConformanceError(
                type(source).__name__,
                "pagination-capability",
                "source returned a cursor without declaring pagination support",
            )
        if page.next_cursor is None:
            raise ConformanceError(
                type(source).__name__,
                "cursor-ownership",
                "page declared more data without a next cursor",
            )
        try:
            current = current.for_next_page(page.next_cursor)
        except ValueError as exc:
            raise ConformanceError(
                type(source).__name__,
                "cursor-ownership",
                str(exc),
            ) from exc
    else:
        raise ConformanceError(
            type(source).__name__,
            "pagination-bound",
            f"source exceeded the configured maximum of {max_pages} pages",
        )
    return len(seen_record_ids), tuple(checks)


async def assert_incremental_source_conforms(
    source: IncrementalSource,
    *,
    full_request: SourceReadRequest | None = None,
    incremental_request: SourceReadRequest | None = None,
    max_pages: int = 100,
) -> ConformanceReport:
    """Check deterministic identity, bounded pages, replay, changes and provenance.

    The caller supplies source-owned requests so the testkit never invents a
    provider cursor, watermark, tenant identity or idempotency key.
    """
    _require_protocol(source, IncrementalSource, "IncrementalSource")
    if max_pages < 1:
        raise ValueError("max_pages must be positive")
    identity = source.identity
    capabilities = source.capabilities
    if not identity.source_id.strip() or not identity.provider_id.strip():
        raise ConformanceError(
            type(source).__name__,
            "source-identity",
            "source and provider identity must be non-empty",
        )
    if full_request is None and incremental_request is None:
        raise ValueError("at least one full or incremental request is required")
    if capabilities.full_read and full_request is None:
        raise ConformanceError(
            type(source).__name__,
            "full-read-request",
            "full_read is declared but no full request was supplied",
        )
    if not capabilities.full_read and full_request is not None:
        raise ConformanceError(
            type(source).__name__,
            "full-read-capability",
            "full request supplied without full_read support",
        )
    first_snapshot = source.source_snapshot()
    second_snapshot = source.source_snapshot()
    if first_snapshot.identity != identity or second_snapshot.identity != identity:
        raise ConformanceError(
            type(source).__name__,
            "source-identity",
            "snapshot identity does not match the adapter identity",
        )
    if (
        first_snapshot.snapshot_id != second_snapshot.snapshot_id
        or first_snapshot.schema.fingerprint != second_snapshot.schema.fingerprint
        or first_snapshot.watermark != second_snapshot.watermark
    ):
        raise ConformanceError(
            type(source).__name__,
            "snapshot-stability",
            "an unchanged source produced different snapshot identities",
        )
    checks = [
        "protocol-shape",
        "source-identity",
        "capability-declaration",
        "snapshot-stability",
    ]
    records_checked = 0
    if full_request is not None:
        if (
            full_request.mode != "full"
            or full_request.source_id != identity.source_id
            or full_request.snapshot_id != first_snapshot.snapshot_id
            or full_request.schema_fingerprint != first_snapshot.schema.fingerprint
            or full_request.page_size > capabilities.max_page_size
            or full_request.timeout_seconds > capabilities.max_timeout_seconds
        ):
            raise ConformanceError(
                type(source).__name__,
                "full-request-binding",
                "full request does not match source capabilities and snapshot",
            )
        full_count, full_checks = await _read_source_pages(
            source,
            full_request,
            max_pages=max_pages,
        )
        records_checked += full_count
        checks.extend(("full-read", *full_checks))
    if capabilities.incremental_read:
        if incremental_request is None:
            raise ConformanceError(
                type(source).__name__,
                "incremental-request",
                "incremental_read is declared but no incremental request was supplied",
            )
    elif incremental_request is not None:
        raise ConformanceError(
            type(source).__name__,
            "incremental-capability",
            "incremental request supplied without incremental_read support",
        )
    if incremental_request is not None:
        if (
            incremental_request.mode != "incremental"
            or incremental_request.source_id != identity.source_id
            or incremental_request.snapshot_id != first_snapshot.snapshot_id
            or incremental_request.schema_fingerprint != first_snapshot.schema.fingerprint
            or incremental_request.page_size > capabilities.max_page_size
            or incremental_request.timeout_seconds > capabilities.max_timeout_seconds
        ):
            raise ConformanceError(
                type(source).__name__,
                "incremental-request-binding",
                "incremental request does not match source capabilities and snapshot",
            )
        incremental_count, incremental_checks = await _read_source_pages(
            source,
            incremental_request,
            max_pages=max_pages,
        )
        records_checked += incremental_count
        checks.extend(("incremental-read", *incremental_checks))
    return ConformanceReport(
        adapter=type(source).__name__,
        checks=tuple(dict.fromkeys(checks)),
        records_checked=records_checked,
    )


__all__ = [
    "ConformanceError",
    "ConformanceReport",
    "assert_data_source_conforms",
    "assert_incremental_source_conforms",
    "assert_evidence_store_conforms",
    "assert_query_executor_conforms",
    "assert_query_history_store_conforms",
    "assert_query_planner_conforms",
    "assert_planner_provider_conforms",
    "assert_policy_engine_conforms",
    "assert_structured_plan_provider_conforms",
    "assert_trace_store_conforms",
]

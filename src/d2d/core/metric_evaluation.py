"""Deterministic, evidence-bound evaluation for governed business metrics."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, model_validator

from d2d.connectors.base import SchemaSnapshot
from d2d.core.contracts import Evidence, EvidenceStatus
from d2d.core.data_quality import QualityAssessment, QualityStatus
from d2d.core.evidence_store import validate_evidence
from d2d.core.semantic_model import (
    MappingStatus,
    MetricAggregate,
    MetricAggregateFunction,
    MetricBinary,
    MetricBinaryOperator,
    MetricCalendar,
    MetricCoalesce,
    MetricDefinition,
    MetricExpression,
    MetricFieldRef,
    MetricFilter,
    MetricFilterOperator,
    MetricLiteral,
    MetricNullHandling,
    MetricZeroHandling,
    SemanticModel,
)


class MetricEvaluationError(ValueError):
    """Raised when metric prerequisites or deterministic evaluation cannot be satisfied."""


class MetricEvaluationLimits(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    max_rows_per_relation: int = Field(default=100_000, ge=1, le=1_000_000)
    max_output_bytes: int = Field(default=64_000_000, ge=1, le=1_000_000_000)
    max_groups: int = Field(default=10_000, ge=1, le=100_000)
    max_result_rows: int = Field(default=10_000, ge=1, le=100_000)
    max_expression_depth: int = Field(default=20, ge=1, le=64)
    max_expression_nodes: int = Field(default=100, ge=1, le=1_000)
    max_filters: int = Field(default=100, ge=0, le=1_000)


class MetricTransformationReference(BaseModel):
    """Digest reference to a host-held transformation execution record; not an external audit attestation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    mapping_id: str = Field(min_length=1, max_length=128)
    transformation_id: str = Field(min_length=1, max_length=200)
    transformation_version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    execution_record_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    source_dataset_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    output_evidence_id: str = Field(min_length=1, max_length=200)
    output_result_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class MetricSourceData(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    source_relation: str = Field(min_length=1, max_length=300)
    evidence: Evidence
    source_record_refs_permitted: bool = False
    source_record_ref_hmacs: tuple[str, ...] = Field(default=(), max_length=100_000)
    transformation_references: tuple[MetricTransformationReference, ...] = Field(
        default=(), max_length=1_000
    )

    @model_validator(mode="after")
    def validate_lineage_inputs(self) -> MetricSourceData:
        if self.source_record_ref_hmacs and not self.source_record_refs_permitted:
            raise ValueError("source record references are forbidden by the supplied policy")
        if self.source_record_ref_hmacs and len(self.source_record_ref_hmacs) != len(self.evidence.rows):
            raise ValueError("source record reference count must match captured evidence rows")
        if any(
            re.fullmatch(r"hmac-sha256:[0-9a-f]{64}", item) is None
            for item in self.source_record_ref_hmacs
        ):
            raise ValueError("source record references must be opaque HMAC-SHA256 values")
        mapping_ids = [item.mapping_id for item in self.transformation_references]
        if len(mapping_ids) != len(set(mapping_ids)):
            raise ValueError("transformation references must have unique mapping IDs")
        return self


class MetricDimensionValue(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    attribute_id: str
    value: Any = None


class MetricEntityLineage(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    canonical_entity_id: str
    mapping_id: str
    source_relation: str
    source_key: str
    canonical_key: str | None
    transformation_id: str | None = None
    transformation_version: str | None = None
    transformation_execution_record_sha256: str | None = Field(
        default=None, pattern=r"^[0-9a-f]{64}$"
    )
    transformation_reference_status: Literal["not_required", "caller_reference_unverified"]


class MetricFieldLineage(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    canonical_attribute_id: str
    mapping_id: str
    source_relation: str
    source_field: str
    source_type: str
    transformation_id: str | None = None
    transformation_version: str | None = None
    transformation_execution_record_sha256: str | None = Field(
        default=None, pattern=r"^[0-9a-f]{64}$"
    )
    transformation_reference_status: Literal["not_required", "caller_reference_unverified"]


class MetricResultRow(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    dimensions: tuple[MetricDimensionValue, ...]
    value: Decimal | None
    source_record_ref_hmacs: tuple[str, ...] = ()

    @model_validator(mode="after")
    def validate_source_record_refs(self) -> MetricResultRow:
        if any(
            re.fullmatch(r"hmac-sha256:[0-9a-f]{64}", item) is None
            for item in self.source_record_ref_hmacs
        ):
            raise ValueError("metric result source references must be opaque HMAC-SHA256 values")
        return self


class MetricResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    metric_id: str
    metric_version: str
    metric_definition_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    dataset_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    schema_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    semantic_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    semantic_model_id: str
    semantic_model_version: str
    quality_result_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    required_quality_rule_ids: tuple[str, ...]
    evidence_query_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    evidence_result_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    query_plan_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    captured_rows: int = Field(ge=0)
    output_bytes: int = Field(ge=0)
    source_id: str
    source_relation: str
    evidence_id: str
    entity_lineage: MetricEntityLineage
    field_lineage: tuple[MetricFieldLineage, ...]
    source_record_refs_permitted: bool
    source_record_ref_count: int = Field(ge=0)
    lineage_complete: bool
    missing_lineage: tuple[str, ...]
    verification_state: Literal["complete", "partial"]
    evaluated_at: datetime
    grain: str
    dimensions: tuple[str, ...]
    unit: str | None
    currency: str | None
    timezone: str | None
    calendar: MetricCalendar
    rows: tuple[MetricResultRow, ...]
    result_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def validate_lineage_state(self) -> MetricResult:
        if len(self.missing_lineage) != len(set(self.missing_lineage)):
            raise ValueError("missing lineage entries must be unique")
        if self.query_plan_sha256 is None and "query_plan_sha256" not in self.missing_lineage:
            raise ValueError("missing query-plan digest must be explicit")
        if self.query_plan_sha256 is not None and "query_plan_sha256" in self.missing_lineage:
            raise ValueError("present query-plan digest cannot be marked missing")
        if self.source_record_refs_permitted:
            if self.source_record_ref_count != self.captured_rows and "source_record_ref_hmacs" not in self.missing_lineage:
                raise ValueError("incomplete permitted source references must be explicit")
        elif self.source_record_ref_count or any(row.source_record_ref_hmacs for row in self.rows):
            raise ValueError("source record references cannot be emitted when policy forbids them")
        has_unverified_transform = any(
            item.transformation_reference_status == "caller_reference_unverified"
            for item in self.field_lineage
        ) or self.entity_lineage.transformation_reference_status == "caller_reference_unverified"
        if has_unverified_transform and "external_transformation_execution_verification" not in self.missing_lineage:
            raise ValueError("unverified transformation execution must be explicit")
        complete = not self.missing_lineage
        if self.lineage_complete != complete:
            raise ValueError("metric lineage completeness must match its missing-lineage list")
        expected_state = "complete" if complete else "partial"
        if self.verification_state != expected_state:
            raise ValueError("metric verification state must match lineage completeness")
        return self


def _metric_result_payload(result: MetricResult) -> dict[str, Any]:
    """Build the canonical payload shared by result creation and verification."""
    return {
        "metric_id": result.metric_id,
        "metric_version": result.metric_version,
        "metric_definition_sha256": result.metric_definition_sha256,
        "dataset_fingerprint": result.dataset_fingerprint,
        "schema_fingerprint": result.schema_fingerprint,
        "semantic_fingerprint": result.semantic_fingerprint,
        "semantic_model_id": result.semantic_model_id,
        "semantic_model_version": result.semantic_model_version,
        "quality_result_sha256": result.quality_result_sha256,
        "required_quality_rule_ids": result.required_quality_rule_ids,
        "evidence_query_sha256": result.evidence_query_sha256,
        "evidence_result_sha256": result.evidence_result_sha256,
        "captured_rows": result.captured_rows,
        "output_bytes": result.output_bytes,
        "source_id": result.source_id,
        "source_relation": result.source_relation,
        "evidence_id": result.evidence_id,
        "query_plan_sha256": result.query_plan_sha256,
        "entity_lineage": result.entity_lineage.model_dump(mode="json"),
        "field_lineage": [item.model_dump(mode="json") for item in result.field_lineage],
        "source_record_refs_permitted": result.source_record_refs_permitted,
        "source_record_ref_count": result.source_record_ref_count,
        "evaluated_at": result.evaluated_at.isoformat(),
        "grain": result.grain,
        "dimensions": result.dimensions,
        "unit": result.unit,
        "currency": result.currency,
        "timezone": result.timezone,
        "calendar": result.calendar.value,
        "rows": [item.model_dump(mode="json") for item in result.rows],
        "lineage_complete": result.lineage_complete,
        "missing_lineage": result.missing_lineage,
        "verification_state": result.verification_state,
    }


def _metric_result_payload_sha256(payload: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    ).hexdigest()


def metric_result_digest(result: MetricResult) -> str:
    """Return the canonical evaluator digest for an immutable MetricResult."""
    return _metric_result_payload_sha256(_metric_result_payload(result))


def metric_result_fingerprint(result: MetricResult) -> str:
    """Return a stable content/lineage fingerprint excluding evaluation time."""
    payload = _metric_result_payload(result)
    payload.pop("evaluated_at")
    return _metric_result_payload_sha256(payload)


def _expression_shape(expression: MetricExpression, depth: int = 1) -> tuple[int, int]:
    if isinstance(expression, (MetricFieldRef, MetricLiteral)):
        return depth, 1
    if isinstance(expression, MetricAggregate):
        if expression.operand is None:
            return depth, 1
        child_depth, child_nodes = _expression_shape(expression.operand, depth + 1)
        return child_depth, child_nodes + 1
    if isinstance(expression, MetricBinary):
        left_depth, left_nodes = _expression_shape(expression.left, depth + 1)
        right_depth, right_nodes = _expression_shape(expression.right, depth + 1)
        return max(left_depth, right_depth), left_nodes + right_nodes + 1
    children = [_expression_shape(item, depth + 1) for item in expression.operands]
    return max(item[0] for item in children), sum(item[1] for item in children) + 1
    raise MetricEvaluationError("unsupported metric expression node")


def _decimal(value: Any) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (Decimal, int, float)):
        raise MetricEvaluationError("metric arithmetic requires numeric values")
    try:
        rendered = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise MetricEvaluationError("metric value is not a valid decimal") from exc
    if not rendered.is_finite():
        raise MetricEvaluationError("metric values must be finite")
    return rendered


def _apply_binary(
    operator: MetricBinaryOperator,
    left: Any,
    right: Any,
    *,
    null_handling: MetricNullHandling,
    zero_handling: MetricZeroHandling,
) -> Decimal | None:
    if left is None or right is None:
        if null_handling is MetricNullHandling.ERROR:
            raise MetricEvaluationError("null operand violates metric null handling")
        if null_handling is MetricNullHandling.ZERO:
            left = Decimal(0) if left is None else left
            right = Decimal(0) if right is None else right
        else:
            return None
    left_value = _decimal(left)
    right_value = _decimal(right)
    if operator is MetricBinaryOperator.ADD:
        return left_value + right_value
    if operator is MetricBinaryOperator.SUBTRACT:
        return left_value - right_value
    if operator is MetricBinaryOperator.MULTIPLY:
        return left_value * right_value
    if operator is MetricBinaryOperator.DIVIDE:
        if right_value == 0:
            if zero_handling is MetricZeroHandling.ERROR:
                raise MetricEvaluationError("division by zero violates metric zero handling")
            if zero_handling is MetricZeroHandling.ZERO:
                return Decimal(0)
            return None
        return left_value / right_value
    raise MetricEvaluationError("unsupported metric binary operator")


def _evaluate_row_expression(
    expression: MetricExpression,
    row: tuple[Any, ...],
    column_indexes: dict[str, int],
    definition: MetricDefinition,
    depth: int,
    limits: MetricEvaluationLimits,
) -> Any:
    if depth > limits.max_expression_depth:
        raise MetricEvaluationError("metric expression depth limit exceeded")
    if isinstance(expression, MetricFieldRef):
        return row[column_indexes[expression.attribute_id]]
    if isinstance(expression, MetricLiteral):
        return expression.value
    if isinstance(expression, MetricBinary):
        return _apply_binary(
            expression.operator,
            _evaluate_row_expression(
                expression.left, row, column_indexes, definition, depth + 1, limits
            ),
            _evaluate_row_expression(
                expression.right, row, column_indexes, definition, depth + 1, limits
            ),
            null_handling=definition.null_handling,
            zero_handling=definition.zero_handling,
        )
    if isinstance(expression, MetricCoalesce):
        for operand in expression.operands:
            value = _evaluate_row_expression(
                operand, row, column_indexes, definition, depth + 1, limits
            )
            if value is not None:
                return value
        return None
    raise MetricEvaluationError("aggregate expressions cannot be nested inside aggregate operands")


def _aggregate(
    expression: MetricAggregate,
    rows: list[tuple[Any, ...]],
    column_indexes: dict[str, int],
    definition: MetricDefinition,
    limits: MetricEvaluationLimits,
    depth: int,
) -> Decimal | None:
    if expression.function is MetricAggregateFunction.COUNT_ROWS:
        return Decimal(len(rows))
    assert expression.operand is not None
    values = [
        _evaluate_row_expression(
            expression.operand, row, column_indexes, definition, depth + 1, limits
        )
        for row in rows
    ]
    if expression.function is MetricAggregateFunction.COUNT:
        return Decimal(sum(value is not None for value in values))
    if expression.function is MetricAggregateFunction.COUNT_DISTINCT:
        try:
            return Decimal(len({value for value in values if value is not None}))
        except TypeError as exc:
            raise MetricEvaluationError("count_distinct requires hashable values") from exc

    if any(value is None for value in values):
        if definition.null_handling is MetricNullHandling.ERROR:
            raise MetricEvaluationError("null aggregate input violates metric null handling")
        if definition.null_handling is MetricNullHandling.PROPAGATE:
            return None
        if definition.null_handling is MetricNullHandling.ZERO:
            values = [Decimal(0) if value is None else value for value in values]
        else:
            values = [value for value in values if value is not None]
    if not values:
        return Decimal(0) if expression.function is MetricAggregateFunction.SUM else None
    numbers = [_decimal(value) for value in values]
    if expression.function is MetricAggregateFunction.SUM:
        return sum(numbers, Decimal(0))
    if expression.function is MetricAggregateFunction.AVG:
        return sum(numbers, Decimal(0)) / Decimal(len(numbers))
    if expression.function is MetricAggregateFunction.MIN:
        return min(numbers)
    if expression.function is MetricAggregateFunction.MAX:
        return max(numbers)
    raise MetricEvaluationError("unsupported metric aggregate")


def _evaluate_group_expression(
    expression: MetricExpression,
    rows: list[tuple[Any, ...]],
    column_indexes: dict[str, int],
    definition: MetricDefinition,
    limits: MetricEvaluationLimits,
    depth: int = 1,
) -> Any:
    if depth > limits.max_expression_depth:
        raise MetricEvaluationError("metric expression depth limit exceeded")
    if isinstance(expression, MetricFieldRef):
        values = [row[column_indexes[expression.attribute_id]] for row in rows]
        if not values:
            return None
        first = values[0]
        if any(value != first for value in values[1:]):
            raise MetricEvaluationError(
                "non-aggregated metric fields must be included in the declared dimensions"
            )
        return first
    if isinstance(expression, MetricLiteral):
        return expression.value
    if isinstance(expression, MetricAggregate):
        return _aggregate(expression, rows, column_indexes, definition, limits, depth)
    if isinstance(expression, MetricBinary):
        return _apply_binary(
            expression.operator,
            _evaluate_group_expression(
                expression.left, rows, column_indexes, definition, limits, depth + 1
            ),
            _evaluate_group_expression(
                expression.right, rows, column_indexes, definition, limits, depth + 1
            ),
            null_handling=definition.null_handling,
            zero_handling=definition.zero_handling,
        )
    for operand in expression.operands:
        value = _evaluate_group_expression(
            operand, rows, column_indexes, definition, limits, depth + 1
        )
        if value is not None:
            return value
    return None


def _filter_matches(value: Any, predicate: MetricFilter) -> bool:
    operator = predicate.operator
    expected = predicate.value
    if operator is MetricFilterOperator.IS_NULL:
        return value is None
    if operator is MetricFilterOperator.NOT_NULL:
        return value is not None
    if value is None:
        return False
    try:
        if operator is MetricFilterOperator.EQ:
            return value == expected
        if operator is MetricFilterOperator.NE:
            return value != expected
        if operator is MetricFilterOperator.GT:
            return value > expected
        if operator is MetricFilterOperator.GTE:
            return value >= expected
        if operator is MetricFilterOperator.LT:
            return value < expected
        if operator is MetricFilterOperator.LTE:
            return value <= expected
        if operator is MetricFilterOperator.IN:
            if not isinstance(expected, tuple):
                raise MetricEvaluationError("in filter requires a tuple of values")
            return value in expected
        if operator is MetricFilterOperator.NOT_IN:
            if not isinstance(expected, tuple):
                raise MetricEvaluationError("not_in filter requires a tuple of values")
            return value not in expected
        if operator is MetricFilterOperator.BETWEEN:
            if not isinstance(expected, tuple) or len(expected) != 2:
                raise MetricEvaluationError("between filter requires two values")
            return expected[0] <= value <= expected[1]
    except (TypeError, ValueError) as exc:
        raise MetricEvaluationError("metric filter values are not type-compatible") from exc
    raise MetricEvaluationError("unsupported metric filter operator")


def _bucket_time(value: Any, definition: MetricDefinition) -> Any:
    if definition.calendar is MetricCalendar.RAW:
        return value
    if definition.timezone is None:
        raise MetricEvaluationError("calendar bucketing requires a declared timezone")
    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            raise MetricEvaluationError("calendar timestamp values must be timezone-aware")
        local_date = value.astimezone(ZoneInfo(definition.timezone)).date()
    elif isinstance(value, date):
        local_date = value
    else:
        raise MetricEvaluationError("calendar dimension values must be dates or timestamps")
    if definition.calendar is MetricCalendar.DAY:
        return local_date
    if definition.calendar is MetricCalendar.WEEK:
        return local_date - timedelta(days=local_date.weekday())
    if definition.calendar is MetricCalendar.ISO_WEEK:
        iso = local_date.isocalendar()
        return f"{iso.year}-W{iso.week:02d}"
    if definition.calendar is MetricCalendar.MONTH:
        return date(local_date.year, local_date.month, 1)
    if definition.calendar is MetricCalendar.QUARTER:
        return date(local_date.year, ((local_date.month - 1) // 3) * 3 + 1, 1)
    if definition.calendar is MetricCalendar.YEAR:
        return date(local_date.year, 1, 1)
    raise MetricEvaluationError("unsupported metric calendar")


def _sort_token(value: Any) -> str:
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


def _mapping_for_attribute(
    semantic_model: SemanticModel,
    definition: MetricDefinition,
    attribute_id: str,
):
    matches = [
        mapping
        for mapping in semantic_model.attribute_mappings
        if mapping.source_relation.casefold() == definition.source_relation.casefold()
        and mapping.canonical_entity_id == definition.canonical_entity_id
        and mapping.canonical_attribute_id == attribute_id
        and mapping.status is MappingStatus.APPROVED
    ]
    if len(matches) != 1:
        raise MetricEvaluationError(
            f"metric attribute mapping is missing or ambiguous: {attribute_id}"
        )
    return matches[0]


def evaluate_metric(
    definition: MetricDefinition,
    *,
    semantic_model: SemanticModel,
    snapshot: SchemaSnapshot,
    dataset_fingerprint: str,
    quality_assessment: QualityAssessment,
    source: MetricSourceData,
    evaluated_at: datetime,
    limits: MetricEvaluationLimits | None = None,
) -> MetricResult:
    """Evaluate one approved metric against exact source, mapping, quality, and evidence versions."""
    active_limits = limits or MetricEvaluationLimits()
    if evaluated_at.tzinfo is None or evaluated_at.utcoffset() is None:
        raise MetricEvaluationError("metric evaluation time must be timezone-aware")
    normalized_time = evaluated_at.astimezone(UTC)
    resolved = semantic_model.resolve_metric_definition(
        definition.metric_id, definition.version, evaluated_at=normalized_time
    )
    if resolved is None or resolved != definition:
        raise MetricEvaluationError("metric definition is unapproved, inactive, deprecated, or not registered")
    try:
        semantic_model.validate_against(snapshot, dataset_fingerprint=dataset_fingerprint)
    except ValueError as exc:
        raise MetricEvaluationError("semantic model is not valid for the supplied snapshot") from exc
    if semantic_model.source_system_id is None:
        raise MetricEvaluationError("metric evaluation requires a stable source system ID")
    if semantic_model.dataset_fingerprint != dataset_fingerprint:
        raise MetricEvaluationError("semantic model dataset fingerprint does not match the request")
    if source.source_relation.casefold() != definition.source_relation.casefold():
        raise MetricEvaluationError("metric source relation does not match its definition")

    evidence = source.evidence
    if evidence.status is not EvidenceStatus.EXECUTED:
        raise MetricEvaluationError("metric evidence was not executed")
    if evidence.truncated or not evidence.rows or evidence.row_count != len(evidence.rows):
        raise MetricEvaluationError("metric evidence is truncated, empty, or inconsistent")
    if evidence.row_count > active_limits.max_rows_per_relation:
        raise MetricEvaluationError("metric evidence exceeds the row limit")
    if evidence.output_bytes is None or evidence.output_bytes > active_limits.max_output_bytes:
        raise MetricEvaluationError("metric evidence is missing size metadata or exceeds the byte limit")
    if evidence.source_id != semantic_model.source_system_id:
        raise MetricEvaluationError("metric evidence source ID does not match the semantic model")
    if evidence.schema_fingerprint != snapshot.fingerprint:
        raise MetricEvaluationError("metric evidence schema fingerprint is stale")
    if evidence.semantic_fingerprint != semantic_model.fingerprint:
        raise MetricEvaluationError("metric evidence semantic fingerprint is stale")
    if (
        evidence.query_sha256 is None
        or re.fullmatch(r"[0-9a-f]{64}", evidence.query_sha256) is None
        or evidence.result_sha256 is None
        or re.fullmatch(r"[0-9a-f]{64}", evidence.result_sha256) is None
    ):
        raise MetricEvaluationError("metric evidence digests are missing or invalid")
    try:
        validate_evidence(evidence)
    except ValueError as exc:
        raise MetricEvaluationError(
            "metric evidence digest does not match its captured content"
        ) from exc

    if not quality_assessment.complete or quality_assessment.status in {
        QualityStatus.FAIL,
        QualityStatus.UNKNOWN,
    }:
        raise MetricEvaluationError("metric quality assessment is incomplete or failing")
    if not re.fullmatch(r"[0-9a-f]{64}", quality_assessment.result_sha256):
        raise MetricEvaluationError("metric quality assessment digest is invalid")
    quality_sources = [
        item for item in quality_assessment.sources
        if item.source_id == semantic_model.source_system_id
    ]
    if len(quality_sources) != 1:
        raise MetricEvaluationError("metric quality assessment does not bind exactly one source")
    quality_source = quality_sources[0]
    if (
        quality_source.dataset_fingerprint != dataset_fingerprint
        or quality_source.schema_fingerprint != snapshot.fingerprint
        or quality_source.semantic_fingerprint != semantic_model.fingerprint
    ):
        raise MetricEvaluationError("metric quality assessment is bound to a different snapshot")
    quality_evidence = [
        item for item in quality_source.evidence
        if item.relation.casefold() == source.source_relation.casefold()
    ]
    if len(quality_evidence) != 1:
        raise MetricEvaluationError("metric quality assessment does not bind exactly one relation evidence")
    bound_evidence = quality_evidence[0]
    if (
        bound_evidence.evidence_id != evidence.evidence_id
        or bound_evidence.query_sha256 != evidence.query_sha256
        or bound_evidence.result_sha256 != evidence.result_sha256
        or bound_evidence.captured_rows != evidence.row_count
        or bound_evidence.output_bytes != evidence.output_bytes
        or bound_evidence.truncated != evidence.truncated
    ):
        raise MetricEvaluationError("metric evidence does not match the quality-assessed evidence")
    findings = {item.rule_id: item for item in quality_assessment.findings}
    for rule_id in definition.required_quality_rule_ids:
        finding = findings.get(rule_id)
        if finding is None or finding.status is not QualityStatus.PASS:
            raise MetricEvaluationError(f"required quality rule did not pass: {rule_id}")

    if len(definition.filters) + len(definition.exclusions) > active_limits.max_filters:
        raise MetricEvaluationError("metric filter limit exceeded")
    expression_depth, expression_nodes = _expression_shape(definition.formula)
    if expression_depth > active_limits.max_expression_depth:
        raise MetricEvaluationError("metric expression depth limit exceeded")
    if expression_nodes > active_limits.max_expression_nodes:
        raise MetricEvaluationError("metric expression node limit exceeded")

    mapping_ids = {
        item.mapping_id for item in (*semantic_model.entity_mappings, *semantic_model.attribute_mappings)
    }
    required_mapping_ids = set(definition.required_mapping_ids)
    if not required_mapping_ids.issubset(mapping_ids):
        raise MetricEvaluationError("metric mapping prerequisites are no longer available")
    mappings = {
        item.mapping_id: item
        for item in (*semantic_model.entity_mappings, *semantic_model.attribute_mappings)
    }
    if any(
        mappings[mapping_id].status is not MappingStatus.APPROVED
        for mapping_id in required_mapping_ids
    ):
        raise MetricEvaluationError("metric mapping prerequisites are not approved")
    transformation_references = {
        item.mapping_id: item for item in source.transformation_references
    }
    if set(transformation_references) - required_mapping_ids:
        raise MetricEvaluationError("transformation reference names an undeclared metric mapping")
    for mapping_id in required_mapping_ids:
        mapping = mappings[mapping_id]
        reference = transformation_references.get(mapping_id)
        if mapping.transformation is None:
            if reference is not None:
                raise MetricEvaluationError("transformation reference supplied for a direct mapping")
            continue
        if (
            reference is None
            or reference.transformation_id != mapping.transformation
            or reference.transformation_version != mapping.transformation_version
            or reference.source_dataset_fingerprint != dataset_fingerprint
            or reference.output_evidence_id != evidence.evidence_id
            or reference.output_result_sha256 != evidence.result_sha256
        ):
            raise MetricEvaluationError(
                f"transformation reference is missing or mismatched for mapping: {mapping_id}"
            )

    entity_mapping = semantic_model.resolve_entity_mapping(
        definition.source_relation, definition.canonical_entity_id
    )
    if entity_mapping is None or entity_mapping.mapping_id not in required_mapping_ids:
        raise MetricEvaluationError("metric does not declare its approved source entity mapping")
    entity_reference = transformation_references.get(entity_mapping.mapping_id)
    entity_lineage = MetricEntityLineage(
        canonical_entity_id=definition.canonical_entity_id,
        mapping_id=entity_mapping.mapping_id,
        source_relation=entity_mapping.source_relation,
        source_key=entity_mapping.source_key,
        canonical_key=entity_mapping.canonical_key,
        transformation_id=entity_mapping.transformation,
        transformation_version=entity_mapping.transformation_version,
        transformation_execution_record_sha256=(
            entity_reference.execution_record_sha256 if entity_reference is not None else None
        ),
        transformation_reference_status=(
            "caller_reference_unverified" if entity_reference is not None else "not_required"
        ),
    )

    column_indexes = {
        name.casefold(): index for index, name in enumerate(evidence.columns)
    }
    attribute_indexes: dict[str, int] = {}
    attribute_mappings: dict[str, Any] = {}
    for attribute_id in definition.referenced_attribute_ids:
        mapping = _mapping_for_attribute(semantic_model, definition, attribute_id)
        if mapping.mapping_id not in required_mapping_ids:
            raise MetricEvaluationError(
                f"metric does not declare the required mapping for {attribute_id}"
            )
        index = column_indexes.get(mapping.source_field.casefold())
        if index is None:
            raise MetricEvaluationError(
                f"metric evidence is missing mapped source field: {mapping.source_field}"
            )
        attribute_indexes[attribute_id] = index
        attribute_mappings[attribute_id] = mapping

    used_mapping_ids = {entity_mapping.mapping_id} | {
        mapping.mapping_id for mapping in attribute_mappings.values()
    }
    if required_mapping_ids != used_mapping_ids:
        raise MetricEvaluationError(
            "metric must declare exactly its entity and referenced attribute mappings"
        )

    field_lineage = tuple(
        MetricFieldLineage(
            canonical_attribute_id=attribute_id,
            mapping_id=attribute_mappings[attribute_id].mapping_id,
            source_relation=attribute_mappings[attribute_id].source_relation,
            source_field=attribute_mappings[attribute_id].source_field,
            source_type=attribute_mappings[attribute_id].source_type,
            transformation_id=attribute_mappings[attribute_id].transformation,
            transformation_version=attribute_mappings[attribute_id].transformation_version,
            transformation_execution_record_sha256=(
                transformation_references[attribute_mappings[attribute_id].mapping_id].execution_record_sha256
                if attribute_mappings[attribute_id].mapping_id in transformation_references
                else None
            ),
            transformation_reference_status=(
                "caller_reference_unverified"
                if attribute_mappings[attribute_id].mapping_id in transformation_references
                else "not_required"
            ),
        )
        for attribute_id in sorted(attribute_mappings)
    )

    selected_records: list[tuple[tuple[Any, ...], str | None]] = []
    for row_index, row in enumerate(evidence.rows):
        if any(
            not _filter_matches(row[attribute_indexes[item.attribute_id]], item)
            for item in definition.filters
        ):
            continue
        if any(
            _filter_matches(row[attribute_indexes[item.predicate.attribute_id]], item.predicate)
            for item in definition.exclusions
        ):
            continue
        source_ref = (
            source.source_record_ref_hmacs[row_index]
            if source.source_record_ref_hmacs else None
        )
        selected_records.append((row, source_ref))

    groups: dict[tuple[Any, ...], list[tuple[tuple[Any, ...], str | None]]] = {}
    if not definition.dimensions:
        groups[()] = selected_records
    else:
        for row, source_ref in selected_records:
            values: list[Any] = []
            for attribute_id in definition.dimensions:
                value = row[attribute_indexes[attribute_id]]
                if attribute_id == definition.time_dimension_id:
                    value = _bucket_time(value, definition)
                values.append(value)
            key = tuple(values)
            try:
                hash(key)
            except TypeError as exc:
                raise MetricEvaluationError("metric dimension values must be hashable") from exc
            groups.setdefault(key, []).append((row, source_ref))
            if len(groups) > active_limits.max_groups:
                raise MetricEvaluationError("metric group limit exceeded")
    if len(groups) > active_limits.max_result_rows:
        raise MetricEvaluationError("metric result row limit exceeded")

    result_rows = tuple(
        MetricResultRow(
            dimensions=tuple(
                MetricDimensionValue(attribute_id=attribute_id, value=value)
                for attribute_id, value in zip(definition.dimensions, key, strict=True)
            ),
            value=_decimal_or_none(
                _evaluate_group_expression(
                    definition.formula,
                    [record[0] for record in group_records],
                    attribute_indexes,
                    definition,
                    active_limits,
                )
            ),
            source_record_ref_hmacs=tuple(
                record[1] for record in group_records if record[1] is not None
            ),
        )
        for key, group_records in sorted(
            groups.items(),
            key=lambda item: json.dumps(
                [_sort_token(value) for value in item[0]],
                ensure_ascii=False,
                separators=(",", ":"),
            ),
        )
    )
    definition_payload = definition.model_dump(mode="json")
    definition_sha = hashlib.sha256(
        json.dumps(
            definition_payload, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False,
        ).encode("utf-8")
    ).hexdigest()
    missing_lineage: list[str] = []
    if evidence.query_plan_sha256 is None:
        missing_lineage.append("query_plan_sha256")
    if source.source_record_refs_permitted and not source.source_record_ref_hmacs:
        missing_lineage.append("source_record_ref_hmacs")
    if transformation_references:
        missing_lineage.append("external_transformation_execution_verification")
    provisional = MetricResult(
        metric_id=definition.metric_id,
        metric_version=definition.version,
        metric_definition_sha256=definition_sha,
        dataset_fingerprint=dataset_fingerprint,
        schema_fingerprint=snapshot.fingerprint,
        semantic_fingerprint=semantic_model.fingerprint,
        semantic_model_id=semantic_model.model_id,
        semantic_model_version=semantic_model.version,
        quality_result_sha256=quality_assessment.result_sha256,
        required_quality_rule_ids=definition.required_quality_rule_ids,
        evidence_query_sha256=evidence.query_sha256,
        evidence_result_sha256=evidence.result_sha256,
        captured_rows=evidence.row_count,
        output_bytes=evidence.output_bytes,
        source_id=semantic_model.source_system_id,
        source_relation=definition.source_relation,
        evidence_id=evidence.evidence_id,
        query_plan_sha256=evidence.query_plan_sha256,
        entity_lineage=entity_lineage,
        field_lineage=field_lineage,
        source_record_refs_permitted=source.source_record_refs_permitted,
        source_record_ref_count=len(source.source_record_ref_hmacs),
        lineage_complete=not missing_lineage,
        missing_lineage=tuple(missing_lineage),
        verification_state="complete" if not missing_lineage else "partial",
        evaluated_at=normalized_time,
        grain=definition.grain,
        dimensions=definition.dimensions,
        unit=definition.unit,
        currency=definition.currency,
        timezone=definition.timezone,
        calendar=definition.calendar,
        rows=result_rows,
        result_sha256="0" * 64,
    )
    return provisional.model_copy(
        update={"result_sha256": metric_result_digest(provisional)}
    )


def _decimal_or_none(value: Any) -> Decimal | None:
    if value is None:
        return None
    return _decimal(value)

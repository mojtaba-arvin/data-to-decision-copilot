"""Deterministic, bounded, evidence-bound domain data-quality evaluation."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from d2d.core.contracts import Evidence, EvidenceStatus
from d2d.core.evidence_store import validate_evidence


class QualitySeverity(StrEnum):
    ERROR = "error"
    WARNING = "warning"


class QualityStatus(StrEnum):
    PASS = "pass"
    FAIL = "fail"
    WARN = "warn"
    UNKNOWN = "unknown"


class QualityRuleBase(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    rule_id: str = Field(pattern=r"^[a-z][a-z0-9_.-]{1,127}$")
    version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    severity: QualitySeverity = QualitySeverity.ERROR
    description: str = Field(min_length=1, max_length=500)
    grain: str = Field(default="row", min_length=1, max_length=128)
    remediation_guidance: str = Field(
        default="Review upstream source records and the declared rule; do not auto-correct source data.",
        min_length=1,
        max_length=500,
    )


class SourceRule(QualityRuleBase):
    source_id: str = Field(min_length=1, max_length=128)
    relation: str = Field(min_length=1, max_length=256)


class RequiredValuesRule(SourceRule):
    kind: Literal["required_values"] = "required_values"
    columns: tuple[str, ...] = Field(min_length=1)
    blank_is_missing: bool = True

    @model_validator(mode="after")
    def unique_columns(self) -> RequiredValuesRule:
        _validate_unique_names(self.columns, "required-value columns")
        return self


class UniqueKeyRule(SourceRule):
    kind: Literal["unique_key"] = "unique_key"
    columns: tuple[str, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def unique_columns(self) -> UniqueKeyRule:
        _validate_unique_names(self.columns, "unique-key columns")
        return self


class RangeRule(SourceRule):
    kind: Literal["range"] = "range"
    column: str = Field(min_length=1, max_length=256)
    minimum: Decimal | None = None
    maximum: Decimal | None = None
    minimum_inclusive: bool = True
    maximum_inclusive: bool = True
    null_is_violation: bool = False

    @model_validator(mode="after")
    def valid_bounds(self) -> RangeRule:
        if self.minimum is None and self.maximum is None:
            raise ValueError("range rule requires at least one bound")
        if self.minimum is not None and not self.minimum.is_finite():
            raise ValueError("range minimum must be finite")
        if self.maximum is not None and not self.maximum.is_finite():
            raise ValueError("range maximum must be finite")
        if self.minimum is not None and self.maximum is not None and self.minimum > self.maximum:
            raise ValueError("range minimum must not exceed maximum")
        return self


class FreshnessRule(SourceRule):
    kind: Literal["freshness"] = "freshness"
    timestamp_column: str = Field(min_length=1, max_length=256)
    max_age_seconds: int = Field(ge=0, le=31_536_000)
    max_future_skew_seconds: int = Field(default=0, ge=0, le=86_400)


class ReferentialIntegrityRule(QualityRuleBase):
    kind: Literal["referential_integrity"] = "referential_integrity"
    child_source_id: str = Field(min_length=1, max_length=128)
    child_relation: str = Field(min_length=1, max_length=256)
    child_columns: tuple[str, ...] = Field(min_length=1)
    parent_source_id: str = Field(min_length=1, max_length=128)
    parent_relation: str = Field(min_length=1, max_length=256)
    parent_columns: tuple[str, ...] = Field(min_length=1)
    required: bool = True

    @model_validator(mode="after")
    def matching_key_shapes(self) -> ReferentialIntegrityRule:
        if len(self.child_columns) != len(self.parent_columns):
            raise ValueError("referential child and parent keys must have equal width")
        _validate_unique_names(self.child_columns, "referential child columns")
        _validate_unique_names(self.parent_columns, "referential parent columns")
        return self


class TemporalGapRule(SourceRule):
    kind: Literal["temporal_gap"] = "temporal_gap"
    timestamp_column: str = Field(min_length=1, max_length=256)
    expected_interval_seconds: int = Field(gt=0, le=31_536_000)
    max_gap_seconds: int = Field(gt=0, le=31_536_000)
    group_by: tuple[str, ...] = ()

    @model_validator(mode="after")
    def valid_grouping(self) -> TemporalGapRule:
        if self.max_gap_seconds < self.expected_interval_seconds:
            raise ValueError("maximum temporal gap must be at least the expected interval")
        _validate_unique_names(self.group_by, "temporal grouping columns")
        if self.timestamp_column.casefold() in {item.casefold() for item in self.group_by}:
            raise ValueError("temporal timestamp column must not also be a grouping column")
        return self


class AllowedUnitRule(SourceRule):
    kind: Literal["allowed_unit"] = "allowed_unit"
    unit_column: str = Field(min_length=1, max_length=256)
    allowed_units: tuple[str, ...] = Field(min_length=1)
    case_sensitive: bool = False
    null_is_violation: bool = True

    @model_validator(mode="after")
    def valid_units(self) -> AllowedUnitRule:
        normalized = [
            item.strip() if self.case_sensitive else item.strip().casefold()
            for item in self.allowed_units
        ]
        if any(not item.strip() for item in self.allowed_units):
            raise ValueError("allowed units must not be empty")
        if len(normalized) != len(set(normalized)):
            raise ValueError("allowed units must be unique")
        return self


class SumConsistencyRule(SourceRule):
    kind: Literal["sum_consistency"] = "sum_consistency"
    total_column: str = Field(min_length=1, max_length=256)
    component_columns: tuple[str, ...] = Field(min_length=1)
    absolute_tolerance: Decimal = Field(default=Decimal("0"), ge=0)
    relative_tolerance: Decimal = Field(default=Decimal("0"), ge=0)

    @model_validator(mode="after")
    def unique_components(self) -> SumConsistencyRule:
        _validate_unique_names(self.component_columns, "sum component columns")
        if not self.absolute_tolerance.is_finite() or not self.relative_tolerance.is_finite():
            raise ValueError("sum tolerances must be finite")
        if self.total_column.casefold() in {item.casefold() for item in self.component_columns}:
            raise ValueError("total column must not also be a component")
        return self


class ReconciliationRule(QualityRuleBase):
    kind: Literal["reconciliation"] = "reconciliation"
    left_source_id: str = Field(min_length=1, max_length=128)
    left_relation: str = Field(min_length=1, max_length=256)
    left_key_columns: tuple[str, ...] = Field(min_length=1)
    left_value_column: str = Field(min_length=1, max_length=256)
    right_source_id: str = Field(min_length=1, max_length=128)
    right_relation: str = Field(min_length=1, max_length=256)
    right_key_columns: tuple[str, ...] = Field(min_length=1)
    right_value_column: str = Field(min_length=1, max_length=256)
    absolute_tolerance: Decimal = Field(default=Decimal("0"), ge=0)
    relative_tolerance: Decimal = Field(default=Decimal("0"), ge=0)
    require_match: bool = True

    @model_validator(mode="after")
    def matching_key_shapes(self) -> ReconciliationRule:
        if not self.absolute_tolerance.is_finite() or not self.relative_tolerance.is_finite():
            raise ValueError("reconciliation tolerances must be finite")
        if len(self.left_key_columns) != len(self.right_key_columns):
            raise ValueError("reconciliation keys must have equal width")
        _validate_unique_names(self.left_key_columns, "left reconciliation key columns")
        _validate_unique_names(self.right_key_columns, "right reconciliation key columns")
        if self.left_value_column.casefold() in {item.casefold() for item in self.left_key_columns}:
            raise ValueError("left reconciliation value column must not be a key column")
        if self.right_value_column.casefold() in {item.casefold() for item in self.right_key_columns}:
            raise ValueError("right reconciliation value column must not be a key column")
        return self


type QualityRule = Annotated[
    RequiredValuesRule
    | UniqueKeyRule
    | RangeRule
    | FreshnessRule
    | ReferentialIntegrityRule
    | TemporalGapRule
    | AllowedUnitRule
    | SumConsistencyRule
    | ReconciliationRule,
    Field(discriminator="kind"),
]


class QualityRuleSet(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    rule_set_id: str = Field(pattern=r"^[a-z][a-z0-9_.-]{1,127}$")
    version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    rules: tuple[QualityRule, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def unique_rule_ids(self) -> QualityRuleSet:
        ids = [rule.rule_id for rule in self.rules]
        if len(ids) != len(set(ids)):
            raise ValueError("quality rule IDs must be unique")
        return self


class QualityRelationData(BaseModel):
    """One bounded query result; raw rows remain input-only and are never copied to findings."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    relation: str = Field(min_length=1, max_length=256)
    evidence: Evidence


class QualitySource(BaseModel):
    """Exact source snapshot and semantic version used by one quality assessment."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_id: str = Field(min_length=1, max_length=128)
    dataset_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    schema_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    semantic_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    relations: tuple[QualityRelationData, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_evidence_bindings(self) -> QualitySource:
        names = [item.relation.casefold() for item in self.relations]
        if len(names) != len(set(names)):
            raise ValueError("quality source relation names must be unique")
        for item in self.relations:
            evidence = item.evidence
            if evidence.source_id not in (None, self.source_id):
                raise ValueError("quality evidence source ID does not match its source")
            if evidence.schema_fingerprint not in (None, self.schema_fingerprint):
                raise ValueError("quality evidence schema fingerprint does not match its source")
            if evidence.semantic_fingerprint not in (None, self.semantic_fingerprint):
                raise ValueError("quality evidence semantic fingerprint does not match its source")
        return self


class QualityLimits(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    max_rows_per_relation: int = Field(default=100_000, ge=1, le=1_000_000)
    max_total_rows: int = Field(default=500_000, ge=1, le=10_000_000)
    max_total_output_bytes: int = Field(default=64_000_000, ge=1, le=1_000_000_000)
    max_unique_keys: int = Field(default=100_000, ge=1, le=1_000_000)
    max_findings: int = Field(default=1_000, ge=1, le=10_000)
    max_rules: int = Field(default=500, ge=1, le=5_000)
    max_sources: int = Field(default=32, ge=1, le=256)
    max_relations_per_source: int = Field(default=100, ge=1, le=1_000)
    max_columns_per_relation: int = Field(default=500, ge=1, le=2_000)


class QualityEvidenceBinding(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    relation: str
    evidence_id: str
    query_sha256: str | None
    result_sha256: str | None
    status: EvidenceStatus
    captured_rows: int = Field(ge=0)
    output_bytes: int | None = Field(default=None, ge=0)
    truncated: bool


class QualitySourceBinding(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    source_id: str
    dataset_fingerprint: str
    schema_fingerprint: str
    semantic_fingerprint: str
    evidence: tuple[QualityEvidenceBinding, ...]


class QualityFinding(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    rule_id: str
    rule_version: str
    kind: str
    severity: QualitySeverity
    status: QualityStatus
    code: str
    grain: str
    remediation_guidance: str
    evidence_ids: tuple[str, ...] = ()
    source_ids: tuple[str, ...]
    relations: tuple[str, ...]
    columns: tuple[str, ...]
    affected_rows: int = Field(ge=0)
    detail: str = Field(min_length=1, max_length=500)


class QualityAssessment(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    rule_set_id: str
    rule_set_version: str
    rule_set_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    evaluated_at: datetime
    limits: QualityLimits
    sources: tuple[QualitySourceBinding, ...]
    findings: tuple[QualityFinding, ...]
    status: QualityStatus
    complete: bool
    incomplete_reason: str | None = None
    result_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class _RelationContext:
    def __init__(
        self,
        source: QualitySource,
        relation: QualityRelationData,
        column_indexes: dict[str, int],
    ) -> None:
        self.source = source
        self.relation = relation
        self.column_indexes = column_indexes
        self.rows = relation.evidence.rows


def _validate_unique_names(values: tuple[str, ...], label: str) -> None:
    normalized = [item.strip().casefold() for item in values]
    if any(not item for item in normalized) or len(normalized) != len(set(normalized)):
        raise ValueError(f"{label} must be non-empty and unique")


def _missing(value: Any, *, blank_is_missing: bool = True) -> bool:
    return value is None or (blank_is_missing and isinstance(value, str) and not value.strip())


def _decimal(value: Any) -> Decimal | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return result if result.is_finite() else None


def _timestamp(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        result = value
    elif isinstance(value, str):
        try:
            result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if result.tzinfo is None or result.utcoffset() is None:
        return None
    return result.astimezone(UTC)


def _key(row: tuple[Any, ...], indexes: tuple[int, ...]) -> tuple[Any, ...] | None:
    values = tuple(row[index] for index in indexes)
    if any(_missing(value) for value in values):
        return None
    try:
        hash(values)
    except TypeError:
        return None
    return values


def _within_tolerance(
    left: Decimal,
    right: Decimal,
    *,
    absolute: Decimal,
    relative: Decimal,
) -> bool:
    tolerance = max(absolute, relative * max(abs(left), abs(right)))
    return abs(left - right) <= tolerance


def _binding(source: QualitySource) -> QualitySourceBinding:
    evidence = tuple(
        QualityEvidenceBinding(
            relation=item.relation,
            evidence_id=item.evidence.evidence_id,
            query_sha256=item.evidence.query_sha256,
            result_sha256=item.evidence.result_sha256,
            status=item.evidence.status,
            captured_rows=item.evidence.row_count,
            output_bytes=item.evidence.output_bytes,
            truncated=item.evidence.truncated,
        )
        for item in sorted(source.relations, key=lambda value: value.relation.casefold())
    )
    return QualitySourceBinding(
        source_id=source.source_id,
        dataset_fingerprint=source.dataset_fingerprint,
        schema_fingerprint=source.schema_fingerprint,
        semantic_fingerprint=source.semantic_fingerprint,
        evidence=evidence,
    )


def _finding(
    rule: QualityRule,
    *,
    code: str,
    affected_rows: int = 0,
    detail: str,
    source_ids: tuple[str, ...],
    relations: tuple[str, ...],
    columns: tuple[str, ...],
    unknown: bool = False,
) -> QualityFinding:
    if unknown:
        status = QualityStatus.UNKNOWN
    elif affected_rows == 0:
        status = QualityStatus.PASS
    elif rule.severity is QualitySeverity.ERROR:
        status = QualityStatus.FAIL
    else:
        status = QualityStatus.WARN
    return QualityFinding(
        rule_id=rule.rule_id,
        rule_version=rule.version,
        kind=rule.kind,
        severity=rule.severity,
        status=status,
        code=code,
        grain=rule.grain,
        remediation_guidance=rule.remediation_guidance,
        source_ids=tuple(sorted(set(source_ids))),
        relations=tuple(sorted(set(relations))),
        columns=tuple(sorted(set(columns))),
        affected_rows=affected_rows,
        detail=detail,
    )


def _relation_context(
    sources: dict[str, QualitySource],
    *,
    source_id: str,
    relation_name: str,
    columns: tuple[str, ...],
    rule: QualityRule,
    limits: QualityLimits,
) -> tuple[_RelationContext | None, QualityFinding | None]:
    source = sources.get(source_id)
    if source is None:
        return None, _finding(
            rule,
            code="SOURCE_NOT_AVAILABLE",
            detail="Required source snapshot is not available.",
            source_ids=(source_id,),
            relations=(relation_name,),
            columns=columns,
            unknown=True,
        )
    relation = next(
        (item for item in source.relations if item.relation.casefold() == relation_name.casefold()),
        None,
    )
    if relation is None:
        return None, _finding(
            rule,
            code="RELATION_NOT_AVAILABLE",
            detail="Required relation evidence is not available.",
            source_ids=(source_id,),
            relations=(relation_name,),
            columns=columns,
            unknown=True,
        )
    evidence = relation.evidence
    if len(evidence.columns) > limits.max_columns_per_relation:
        code = "COLUMN_LIMIT_EXCEEDED"
    elif evidence.status is not EvidenceStatus.EXECUTED:
        code = "EVIDENCE_NOT_EXECUTED"
    elif evidence.truncated:
        code = "EVIDENCE_TRUNCATED"
    elif evidence.source_id != source_id or evidence.schema_fingerprint != source.schema_fingerprint:
        code = "EVIDENCE_SNAPSHOT_MISMATCH"
    elif evidence.semantic_fingerprint != source.semantic_fingerprint:
        code = "EVIDENCE_SEMANTIC_MISMATCH"
    elif evidence.output_bytes is None:
        code = "EVIDENCE_SIZE_UNKNOWN"
    elif (
        evidence.query_sha256 is None or len(evidence.query_sha256) != 64
        or evidence.result_sha256 is None or len(evidence.result_sha256) != 64
        or any(char not in "0123456789abcdef" for char in evidence.query_sha256)
        or any(char not in "0123456789abcdef" for char in evidence.result_sha256)
    ):
        code = "EVIDENCE_HASH_INVALID"
    elif evidence.row_count > limits.max_rows_per_relation:
        code = "ROW_LIMIT_EXCEEDED"
    elif not evidence.rows:
        code = "NO_ROWS"
    else:
        try:
            validate_evidence(evidence)
        except ValueError:
            code = "EVIDENCE_HASH_INVALID"
        else:
            code = ""
    if code:
        return None, _finding(
            rule,
            code=code,
            detail="Evidence is incomplete or does not match the declared source snapshot.",
            source_ids=(source_id,),
            relations=(relation_name,),
            columns=columns,
            unknown=True,
        )
    column_indexes: dict[str, int] = {}
    for index, name in enumerate(evidence.columns):
        normalized = name.casefold()
        if normalized in column_indexes:
            return None, _finding(
                rule,
                code="AMBIGUOUS_EVIDENCE_COLUMNS",
                detail="Evidence contains duplicate column names.",
                source_ids=(source_id,),
                relations=(relation_name,),
                columns=columns,
                unknown=True,
            )
        column_indexes[normalized] = index
    missing_columns = [name for name in columns if name.casefold() not in column_indexes]
    if missing_columns:
        return None, _finding(
            rule,
            code="COLUMN_NOT_AVAILABLE",
            detail="One or more required columns are absent from the captured evidence.",
            source_ids=(source_id,),
            relations=(relation_name,),
            columns=tuple(missing_columns),
            unknown=True,
        )
    return _RelationContext(source, relation, column_indexes), None


def _evaluate_single_source_rule(
    rule: QualityRule,
    sources: dict[str, QualitySource],
    limits: QualityLimits,
    evaluated_at: datetime,
) -> QualityFinding:
    if isinstance(rule, RequiredValuesRule) or isinstance(rule, UniqueKeyRule):
        columns = rule.columns
    elif isinstance(rule, RangeRule):
        columns = (rule.column,)
    elif isinstance(rule, FreshnessRule):
        columns = (rule.timestamp_column,)
    elif isinstance(rule, TemporalGapRule):
        columns = (rule.timestamp_column, *rule.group_by)
    elif isinstance(rule, AllowedUnitRule):
        columns = (rule.unit_column,)
    elif isinstance(rule, SumConsistencyRule):
        columns = (rule.total_column, *rule.component_columns)
    else:
        raise TypeError("unsupported single-source quality rule")
    context, failure = _relation_context(
        sources,
        source_id=rule.source_id,
        relation_name=rule.relation,
        columns=columns,
        rule=rule,
        limits=limits,
    )
    if failure is not None:
        return failure
    if context is None:
        raise RuntimeError("quality relation context was not created")
    rows = context.rows
    indexes = context.column_indexes

    if isinstance(rule, RequiredValuesRule):
        count = sum(
            1
            for row in rows
            if any(_missing(row[indexes[name.casefold()]], blank_is_missing=rule.blank_is_missing)
                   for name in rule.columns)
        )
        return _finding(
            rule, code="MISSING_VALUES", affected_rows=count,
            detail="Rows with one or more missing required values.",
            source_ids=(rule.source_id,), relations=(rule.relation,), columns=rule.columns,
        )

    if isinstance(rule, UniqueKeyRule):
        seen: set[tuple[Any, ...]] = set()
        duplicates = 0
        key_indexes = tuple(indexes[name.casefold()] for name in rule.columns)
        for row in rows:
            key = _key(row, key_indexes)
            if key is None:
                continue
            if key in seen:
                duplicates += 1
            else:
                seen.add(key)
            if len(seen) > limits.max_unique_keys:
                return _finding(
                    rule, code="UNIQUE_KEY_LIMIT_EXCEEDED",
                    detail="Unique-key evaluation exceeded its configured memory bound.",
                    source_ids=(rule.source_id,), relations=(rule.relation,),
                    columns=rule.columns, unknown=True,
                )
        return _finding(
            rule, code="DUPLICATE_KEYS", affected_rows=duplicates,
            detail="Rows repeating a previously observed non-null key.",
            source_ids=(rule.source_id,), relations=(rule.relation,), columns=rule.columns,
        )

    if isinstance(rule, RangeRule):
        index = indexes[rule.column.casefold()]
        violations = 0
        for row in rows:
            value = row[index]
            if _missing(value):
                violations += int(rule.null_is_violation)
                continue
            numeric = _decimal(value)
            if numeric is None:
                violations += 1
                continue
            below = rule.minimum is not None and (
                numeric < rule.minimum or (numeric == rule.minimum and not rule.minimum_inclusive)
            )
            above = rule.maximum is not None and (
                numeric > rule.maximum or (numeric == rule.maximum and not rule.maximum_inclusive)
            )
            violations += int(below or above)
        return _finding(
            rule, code="OUT_OF_RANGE", affected_rows=violations,
            detail="Rows with values outside the declared numeric bounds.",
            source_ids=(rule.source_id,), relations=(rule.relation,), columns=(rule.column,),
        )

    if isinstance(rule, FreshnessRule):
        index = indexes[rule.timestamp_column.casefold()]
        violations = 0
        for row in rows:
            stamp = _timestamp(row[index])
            if stamp is None:
                violations += 1
                continue
            age = (evaluated_at - stamp).total_seconds()
            if age > rule.max_age_seconds or age < -rule.max_future_skew_seconds:
                violations += 1
        return _finding(
            rule, code="STALE_OR_INVALID_TIMESTAMP", affected_rows=violations,
            detail="Rows with stale, invalid, or excessively future-dated timestamps.",
            source_ids=(rule.source_id,), relations=(rule.relation,),
            columns=(rule.timestamp_column,),
        )

    if isinstance(rule, TemporalGapRule):
        timestamp_index = indexes[rule.timestamp_column.casefold()]
        group_indexes = tuple(indexes[name.casefold()] for name in rule.group_by)
        grouped: dict[tuple[Any, ...], list[datetime]] = {}
        invalid = 0
        for row in rows:
            stamp = _timestamp(row[timestamp_index])
            group = _key(row, group_indexes)
            if group is None:
                invalid += 1
                continue
            if stamp is None:
                invalid += 1
                continue
            grouped.setdefault(group, []).append(stamp)
            if len(grouped) > limits.max_unique_keys:
                return _finding(
                    rule, code="TEMPORAL_GROUP_LIMIT_EXCEEDED",
                    detail="Temporal grouping exceeded its configured memory bound.",
                    source_ids=(rule.source_id,), relations=(rule.relation,),
                    columns=(rule.timestamp_column, *rule.group_by), unknown=True,
                )
        gaps = 0
        for stamps in grouped.values():
            ordered = sorted(stamps)
            gaps += sum(
                1
                for index in range(len(ordered) - 1)
                if (ordered[index + 1] - ordered[index]).total_seconds() > rule.max_gap_seconds
            )
        return _finding(
            rule, code="TEMPORAL_GAPS", affected_rows=invalid + gaps,
            detail="Rows with invalid timestamps or intervals exceeding the configured gap.",
            source_ids=(rule.source_id,), relations=(rule.relation,),
            columns=(rule.timestamp_column, *rule.group_by),
        )

    if isinstance(rule, AllowedUnitRule):
        index = indexes[rule.unit_column.casefold()]
        allowed = {item.strip() for item in rule.allowed_units}
        if not rule.case_sensitive:
            allowed = {item.casefold() for item in allowed}
        invalid = 0
        for row in rows:
            value = row[index]
            if _missing(value):
                invalid += int(rule.null_is_violation)
            elif not isinstance(value, str):
                invalid += 1
            else:
                candidate = value.strip() if rule.case_sensitive else value.strip().casefold()
                invalid += int(candidate not in allowed)
        return _finding(
            rule, code="INVALID_UNITS", affected_rows=invalid,
            detail="Rows with units outside the declared allowlist.",
            source_ids=(rule.source_id,), relations=(rule.relation,), columns=(rule.unit_column,),
        )

    if isinstance(rule, SumConsistencyRule):
        total_index = indexes[rule.total_column.casefold()]
        component_indexes = tuple(indexes[name.casefold()] for name in rule.component_columns)
        invalid = 0
        for row in rows:
            total = _decimal(row[total_index])
            components = [_decimal(row[index]) for index in component_indexes]
            if total is None or any(value is None for value in components):
                invalid += 1
                continue
            summed = sum((value for value in components if value is not None), Decimal(0))
            invalid += int(not _within_tolerance(
                total, summed, absolute=rule.absolute_tolerance, relative=rule.relative_tolerance
            ))
        return _finding(
            rule, code="INCONSISTENT_TOTALS", affected_rows=invalid,
            detail="Rows whose total differs from the sum of declared components.",
            source_ids=(rule.source_id,), relations=(rule.relation,),
            columns=(rule.total_column, *rule.component_columns),
        )

    raise TypeError("unsupported single-source quality rule")


def _evaluate_referential_integrity(
    rule: ReferentialIntegrityRule,
    sources: dict[str, QualitySource],
    limits: QualityLimits,
) -> QualityFinding:
    child, child_failure = _relation_context(
        sources, source_id=rule.child_source_id, relation_name=rule.child_relation,
        columns=rule.child_columns, rule=rule, limits=limits,
    )
    if child_failure is not None:
        return child_failure
    parent, parent_failure = _relation_context(
        sources, source_id=rule.parent_source_id, relation_name=rule.parent_relation,
        columns=rule.parent_columns, rule=rule, limits=limits,
    )
    if parent_failure is not None:
        return parent_failure
    if child is None or parent is None:
        raise RuntimeError("referential relation context was not created")
    child_indexes = tuple(child.column_indexes[name.casefold()] for name in rule.child_columns)
    parent_indexes = tuple(parent.column_indexes[name.casefold()] for name in rule.parent_columns)
    parent_keys: set[tuple[Any, ...]] = set()
    duplicates = 0
    for row in parent.rows:
        key = _key(row, parent_indexes)
        if key is None:
            continue
        if key in parent_keys:
            duplicates += 1
        parent_keys.add(key)
        if len(parent_keys) > limits.max_unique_keys:
            return _finding(
                rule, code="PARENT_KEY_LIMIT_EXCEEDED",
                detail="Referential evaluation exceeded its configured key bound.",
                source_ids=(rule.child_source_id, rule.parent_source_id),
                relations=(rule.child_relation, rule.parent_relation),
                columns=(*rule.child_columns, *rule.parent_columns), unknown=True,
            )
    if duplicates:
        return _finding(
            rule, code="AMBIGUOUS_PARENT_KEYS", affected_rows=duplicates,
            detail="Parent relation contains duplicate referenced keys.",
            source_ids=(rule.child_source_id, rule.parent_source_id),
            relations=(rule.child_relation, rule.parent_relation),
            columns=(*rule.child_columns, *rule.parent_columns),
        )
    missing = 0
    for row in child.rows:
        key = _key(row, child_indexes)
        if key is None:
            missing += int(rule.required)
        elif key not in parent_keys:
            missing += 1
    return _finding(
        rule, code="MISSING_REFERENCES", affected_rows=missing,
        detail="Child rows with required keys absent from the parent relation.",
        source_ids=(rule.child_source_id, rule.parent_source_id),
        relations=(rule.child_relation, rule.parent_relation),
        columns=(*rule.child_columns, *rule.parent_columns),
    )


def _evaluate_reconciliation(
    rule: ReconciliationRule,
    sources: dict[str, QualitySource],
    limits: QualityLimits,
) -> QualityFinding:
    left, left_failure = _relation_context(
        sources, source_id=rule.left_source_id, relation_name=rule.left_relation,
        columns=(*rule.left_key_columns, rule.left_value_column), rule=rule, limits=limits,
    )
    if left_failure is not None:
        return left_failure
    right, right_failure = _relation_context(
        sources, source_id=rule.right_source_id, relation_name=rule.right_relation,
        columns=(*rule.right_key_columns, rule.right_value_column), rule=rule, limits=limits,
    )
    if right_failure is not None:
        return right_failure
    if left is None or right is None:
        raise RuntimeError("reconciliation relation context was not created")
    left_indexes = tuple(left.column_indexes[name.casefold()] for name in rule.left_key_columns)
    right_indexes = tuple(right.column_indexes[name.casefold()] for name in rule.right_key_columns)
    left_value_index = left.column_indexes[rule.left_value_column.casefold()]
    right_value_index = right.column_indexes[rule.right_value_column.casefold()]

    def index_rows(
        rows: tuple[tuple[Any, ...], ...], indexes: tuple[int, ...]
    ) -> tuple[dict[tuple[Any, ...], tuple[Any, ...]], int, int]:
        indexed: dict[tuple[Any, ...], tuple[Any, ...]] = {}
        duplicates = 0
        missing_keys = 0
        for row in rows:
            key = _key(row, indexes)
            if key is None:
                missing_keys += 1
                continue
            if key in indexed:
                duplicates += 1
            else:
                indexed[key] = row
            if len(indexed) > limits.max_unique_keys:
                return {}, -1, missing_keys
        return indexed, duplicates, missing_keys

    left_rows, left_duplicates, left_missing_keys = index_rows(left.rows, left_indexes)
    right_rows, right_duplicates, right_missing_keys = index_rows(right.rows, right_indexes)
    if left_duplicates < 0 or right_duplicates < 0:
        return _finding(
            rule, code="RECONCILIATION_KEY_LIMIT_EXCEEDED",
            detail="Reconciliation exceeded its configured key bound.",
            source_ids=(rule.left_source_id, rule.right_source_id),
            relations=(rule.left_relation, rule.right_relation),
            columns=(*rule.left_key_columns, rule.left_value_column,
                     *rule.right_key_columns, rule.right_value_column), unknown=True,
        )
    if left_duplicates or right_duplicates:
        return _finding(
            rule, code="AMBIGUOUS_RECONCILIATION_KEYS",
            affected_rows=left_duplicates + right_duplicates,
            detail="One or both sources contain duplicate reconciliation keys.",
            source_ids=(rule.left_source_id, rule.right_source_id),
            relations=(rule.left_relation, rule.right_relation),
            columns=(*rule.left_key_columns, rule.left_value_column,
                     *rule.right_key_columns, rule.right_value_column), unknown=True,
        )
    missing = 0
    mismatched = 0
    for key in set(left_rows) | set(right_rows):
        left_row = left_rows.get(key)
        right_row = right_rows.get(key)
        if left_row is None or right_row is None:
            missing += 1
            continue
        left_value = _decimal(left_row[left_value_index])
        right_value = _decimal(right_row[right_value_index])
        if left_value is None or right_value is None:
            mismatched += 1
            continue
        mismatched += int(not _within_tolerance(
            left_value, right_value,
            absolute=rule.absolute_tolerance, relative=rule.relative_tolerance,
        ))
    missing += left_missing_keys + right_missing_keys
    affected = mismatched + (missing if rule.require_match else 0)
    severity = rule.severity if rule.require_match else QualitySeverity.WARNING
    finding = _finding(
        rule, code="SOURCE_RECONCILIATION",
        affected_rows=affected,
        detail="Cross-source key coverage or value reconciliation differs beyond tolerance.",
        source_ids=(rule.left_source_id, rule.right_source_id),
        relations=(rule.left_relation, rule.right_relation),
        columns=(*rule.left_key_columns, rule.left_value_column,
                 *rule.right_key_columns, rule.right_value_column),
    )
    if severity is not rule.severity and finding.affected_rows:
        return finding.model_copy(update={"severity": severity, "status": QualityStatus.WARN})
    return finding


def _evaluate_rule(
    rule: QualityRule,
    sources: dict[str, QualitySource],
    limits: QualityLimits,
    evaluated_at: datetime,
) -> QualityFinding:
    if isinstance(rule, ReferentialIntegrityRule):
        return _evaluate_referential_integrity(rule, sources, limits)
    if isinstance(rule, ReconciliationRule):
        return _evaluate_reconciliation(rule, sources, limits)
    return _evaluate_single_source_rule(rule, sources, limits, evaluated_at)


def _assessment_status(findings: tuple[QualityFinding, ...]) -> QualityStatus:
    statuses = {item.status for item in findings}
    if QualityStatus.FAIL in statuses:
        return QualityStatus.FAIL
    if QualityStatus.UNKNOWN in statuses:
        return QualityStatus.UNKNOWN
    if QualityStatus.WARN in statuses:
        return QualityStatus.WARN
    return QualityStatus.PASS


def evaluate_quality(
    rule_set: QualityRuleSet,
    sources: tuple[QualitySource, ...],
    *,
    evaluated_at: datetime,
    limits: QualityLimits | None = None,
) -> QualityAssessment:
    """Evaluate versioned rules over bounded evidence without persisting or exposing raw rows."""
    if evaluated_at.tzinfo is None or evaluated_at.utcoffset() is None:
        raise ValueError("quality evaluation time must be timezone-aware")
    active_limits = limits or QualityLimits()
    if len(rule_set.rules) > active_limits.max_rules:
        raise ValueError("quality rule set exceeds the configured rule limit")
    if len(sources) > active_limits.max_sources:
        raise ValueError("quality source count exceeds the configured source limit")
    if any(len(item.relations) > active_limits.max_relations_per_source for item in sources):
        raise ValueError("quality source exceeds the configured relation limit")
    source_ids = [item.source_id for item in sources]
    if len(source_ids) != len(set(source_ids)):
        raise ValueError("quality source IDs must be unique")
    evidence_ids = [
        relation.evidence.evidence_id
        for source in sources
        for relation in source.relations
    ]
    if len(evidence_ids) != len(set(evidence_ids)):
        raise ValueError("quality evidence IDs must be unique")
    source_map = {item.source_id: item for item in sources}
    findings: list[QualityFinding] = []
    complete = True
    incomplete_reasons: set[str] = set()
    total_rows = sum(
        relation.evidence.row_count
        for source in sources
        for relation in source.relations
    )
    total_output_bytes = sum(
        relation.evidence.output_bytes or 0
        for source in sources
        for relation in source.relations
    )
    if total_rows > active_limits.max_total_rows:
        incomplete_reasons.add("total_row_limit_exceeded")
    if total_output_bytes > active_limits.max_total_output_bytes:
        incomplete_reasons.add("total_output_bytes_limit_exceeded")
    if incomplete_reasons:
        complete = False
        findings.append(QualityFinding(
            rule_id="system.resource-limit",
            rule_version="1.0.0",
            kind="resource_limit",
            severity=QualitySeverity.ERROR,
            status=QualityStatus.UNKNOWN,
            code="TOTAL_INPUT_LIMIT_EXCEEDED",
            grain="dataset",
            remediation_guidance="Reduce captured evidence volume or revise explicit limits after review.",
            evidence_ids=tuple(sorted(
                relation.evidence.evidence_id
                for source in sources
                for relation in source.relations
            )),
            source_ids=tuple(sorted(source_ids)),
            relations=tuple(sorted(
                relation.relation
                for source in sources
                for relation in source.relations
            )),
            columns=(),
            affected_rows=total_rows,
            detail="Captured evidence exceeds aggregate resource limits; no rules were evaluated.",
        ))
    else:
        for rule in sorted(rule_set.rules, key=lambda item: item.rule_id):
            if len(findings) >= active_limits.max_findings:
                complete = False
                incomplete_reasons.add("finding_limit_exceeded")
                break
            finding = _evaluate_rule(rule, source_map, active_limits, evaluated_at.astimezone(UTC))
            relation_names = {name.casefold() for name in finding.relations}
            evidence_ids = tuple(sorted({
                relation.evidence.evidence_id
                for source_id in finding.source_ids
                for source in (source_map.get(source_id),)
                if source is not None
                for relation in source.relations
                if relation.relation.casefold() in relation_names
            }))
            findings.append(finding.model_copy(update={"evidence_ids": evidence_ids}))
            if finding.status is QualityStatus.UNKNOWN:
                complete = False
                incomplete_reasons.add("one_or_more_rules_could_not_be_evaluated")
    rendered_findings = tuple(sorted(findings, key=lambda item: item.rule_id))
    bindings = tuple(_binding(item) for item in sorted(sources, key=lambda value: value.source_id))
    normalized_time = evaluated_at.astimezone(UTC)
    status = _assessment_status(rendered_findings)
    if not complete and status is QualityStatus.PASS:
        status = QualityStatus.UNKNOWN
    rule_set_payload = rule_set.model_dump(mode="json")
    rule_set_digest = hashlib.sha256(
        json.dumps(
            rule_set_payload, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False,
        ).encode("utf-8")
    ).hexdigest()
    payload = {
        "rule_set_id": rule_set.rule_set_id,
        "rule_set_version": rule_set.version,
        "rule_set_sha256": rule_set_digest,
        "evaluated_at": normalized_time.isoformat(),
        "limits": active_limits.model_dump(mode="json"),
        "sources": [item.model_dump(mode="json") for item in bindings],
        "findings": [item.model_dump(mode="json") for item in rendered_findings],
        "status": status.value,
        "complete": complete,
        "incomplete_reason": incomplete_reason,
    }
    digest = hashlib.sha256(
        json.dumps(
            payload, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False,
        ).encode("utf-8")
    ).hexdigest()
    return QualityAssessment(
        rule_set_id=rule_set.rule_set_id,
        rule_set_version=rule_set.version,
        rule_set_sha256=rule_set_digest,
        evaluated_at=normalized_time,
        limits=active_limits,
        sources=bindings,
        findings=rendered_findings,
        status=status,
        complete=complete,
        incomplete_reason=incomplete_reason,
        result_sha256=digest,
    )

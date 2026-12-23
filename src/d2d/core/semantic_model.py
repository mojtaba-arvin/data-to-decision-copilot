"""Versioned, deterministic business semantics layered over discovered schemas."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from d2d.connectors.base import ColumnInfo, SchemaSnapshot


class RelationshipCardinality(StrEnum):
    ONE_TO_ONE = "one_to_one"
    ONE_TO_MANY = "one_to_many"
    MANY_TO_ONE = "many_to_one"
    MANY_TO_MANY = "many_to_many"


class ReferentialIntegrityExpectation(StrEnum):
    UNKNOWN = "unknown"
    OPTIONAL = "optional"
    REQUIRED = "required"


class NullBehavior(StrEnum):
    IGNORE = "ignore"
    ZERO = "zero"
    UNKNOWN = "unknown"
    ERROR = "error"


class CanonicalDataType(StrEnum):
    STRING = "string"
    INTEGER = "integer"
    DECIMAL = "decimal"
    BOOLEAN = "boolean"
    DATE = "date"
    TIMESTAMP = "timestamp"
    BINARY = "binary"
    JSON = "json"
    UNKNOWN = "unknown"


class MappingStatus(StrEnum):
    PROPOSED = "proposed"
    APPROVED = "approved"
    UNRESOLVED = "unresolved"
    REJECTED = "rejected"


class TimeRole(StrEnum):
    NONE = "none"
    EVENT_TIME = "event_time"
    INGESTION_TIME = "ingestion_time"


class SemanticName(BaseModel):
    """Locale-preserving display name; locale-neutral identifiers stay separate."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    locale: str = Field(min_length=2, max_length=35)
    value: str = Field(min_length=1, max_length=200)


class SemanticMetric(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    metric_id: str = Field(pattern=r"^[a-z][a-z0-9_.-]{1,127}$")
    names: tuple[SemanticName, ...] = Field(min_length=1)
    description: str = Field(min_length=1, max_length=2000)
    expression: str = Field(min_length=1, max_length=2000)
    synonyms: tuple[str, ...] = ()
    required_mapping_ids: tuple[str, ...] = ()
    unit: str | None = Field(default=None, max_length=64)
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    time_column: str | None = None
    null_behavior: NullBehavior = NullBehavior.UNKNOWN
    owner: str = Field(min_length=1, max_length=200)
    approved: bool = False

    @model_validator(mode="after")
    def unique_names_and_synonyms(self) -> SemanticMetric:
        locales = [name.locale.casefold() for name in self.names]
        if len(locales) != len(set(locales)):
            raise ValueError("metric names must have unique locales")
        normalized = [item.strip().casefold() for item in self.synonyms]
        if any(not item for item in normalized) or len(normalized) != len(set(normalized)):
            raise ValueError("metric synonyms must be non-empty and unique")
        if len(self.required_mapping_ids) != len(set(self.required_mapping_ids)):
            raise ValueError("required mapping identifiers must be unique")
        return self


class SemanticDimension(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    dimension_id: str = Field(pattern=r"^[a-z][a-z0-9_.-]{1,127}$")
    names: tuple[SemanticName, ...] = Field(min_length=1)
    description: str = Field(min_length=1, max_length=2000)
    expression: str = Field(min_length=1, max_length=2000)
    synonyms: tuple[str, ...] = ()
    owner: str = Field(min_length=1, max_length=200)


class SemanticAttribute(BaseModel):
    """Canonical field definition; it does not imply a source mapping is approved."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    attribute_id: str = Field(pattern=r"^[a-z][a-z0-9_.-]{1,127}$")
    names: tuple[SemanticName, ...] = Field(min_length=1)
    description: str = Field(min_length=1, max_length=2000)
    data_type: CanonicalDataType
    synonyms: tuple[str, ...] = ()
    unit: str | None = Field(default=None, max_length=64)
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    timezone: str | None = Field(default=None, min_length=1, max_length=64)
    time_role: TimeRole = TimeRole.NONE
    null_behavior: NullBehavior = NullBehavior.UNKNOWN
    required: bool = False
    approved: bool = False

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, value: str | None) -> str | None:
        if value is None:
            return value
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as exc:
            raise ValueError("canonical timezone must be a valid IANA timezone") from exc
        return value

    @model_validator(mode="after")
    def unique_names_and_synonyms(self) -> SemanticAttribute:
        locales = [name.locale.casefold() for name in self.names]
        if len(locales) != len(set(locales)):
            raise ValueError("attribute names must have unique locales")
        normalized = [item.strip().casefold() for item in self.synonyms]
        if any(not item for item in normalized) or len(normalized) != len(set(normalized)):
            raise ValueError("attribute synonyms must be non-empty and unique")
        if self.time_role != TimeRole.NONE and self.data_type != CanonicalDataType.TIMESTAMP:
            raise ValueError("time-role attributes must use the timestamp canonical type")
        if self.time_role != TimeRole.NONE and self.timezone is None:
            raise ValueError("time-role attributes require a canonical timezone")
        return self


class SemanticEntity(BaseModel):
    """Stable canonical entity identity and its declared row grain."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    entity_id: str = Field(pattern=r"^[a-z][a-z0-9_.-]{1,127}$")
    names: tuple[SemanticName, ...] = Field(min_length=1)
    description: str = Field(min_length=1, max_length=2000)
    grain: str = Field(min_length=1, max_length=200)
    attributes: tuple[SemanticAttribute, ...] = ()
    approved: bool = False

    @model_validator(mode="after")
    def unique_attributes(self) -> SemanticEntity:
        identifiers = [item.attribute_id for item in self.attributes]
        if len(identifiers) != len(set(identifiers)):
            raise ValueError("canonical attribute identifiers must be unique within an entity")
        locales = [name.locale.casefold() for name in self.names]
        if len(locales) != len(set(locales)):
            raise ValueError("entity names must have unique locales")
        return self


class SemanticEntityMapping(BaseModel):
    """Explicit source key to canonical entity identity mapping."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    mapping_id: str = Field(pattern=r"^[a-z][a-z0-9_.-]{1,127}$")
    source_relation: str = Field(min_length=1, max_length=300)
    source_key: str = Field(min_length=1, max_length=200)
    source_grain: str = Field(min_length=1, max_length=200)
    canonical_entity_id: str | None = None
    canonical_key: str | None = None
    confidence: float = Field(ge=0.0, le=1.0)
    status: MappingStatus = MappingStatus.UNRESOLVED
    transformation: str | None = Field(default=None, min_length=1, max_length=200)
    transformation_version: str | None = Field(default=None, pattern=r"^\d+\.\d+\.\d+$")

    @model_validator(mode="after")
    def validate_approval_and_transformation(self) -> SemanticEntityMapping:
        if (self.canonical_entity_id is None) != (self.canonical_key is None):
            raise ValueError("entity mapping canonical entity and key must be supplied together")
        if (self.transformation is None) != (self.transformation_version is None):
            raise ValueError("entity mapping transformations require both an ID and a version")
        if self.status == MappingStatus.APPROVED:
            if not self.canonical_entity_id or not self.canonical_key:
                raise ValueError("approved entity mappings require a canonical entity and key")
            if self.confidence <= 0:
                raise ValueError("approved entity mappings require explicit non-zero confidence")
        return self


class SemanticAttributeMapping(BaseModel):
    """Source field mapping with explicit type, unit, time, null, and grain semantics."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    mapping_id: str = Field(pattern=r"^[a-z][a-z0-9_.-]{1,127}$")
    source_relation: str = Field(min_length=1, max_length=300)
    source_field: str = Field(min_length=1, max_length=200)
    source_type: str = Field(min_length=1, max_length=200)
    source_unit: str | None = Field(default=None, max_length=64)
    source_currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    source_timezone: str | None = Field(default=None, min_length=1, max_length=64)
    source_time_role: TimeRole = TimeRole.NONE
    source_null_behavior: NullBehavior = NullBehavior.UNKNOWN
    source_grain: str = Field(min_length=1, max_length=200)
    canonical_entity_id: str | None = None
    canonical_attribute_id: str | None = None
    confidence: float = Field(ge=0.0, le=1.0)
    status: MappingStatus = MappingStatus.UNRESOLVED
    transformation: str | None = Field(default=None, min_length=1, max_length=200)
    transformation_version: str | None = Field(default=None, pattern=r"^\d+\.\d+\.\d+$")

    @field_validator("source_timezone")
    @classmethod
    def validate_source_timezone(cls, value: str | None) -> str | None:
        if value is None:
            return value
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as exc:
            raise ValueError("source timezone must be a valid IANA timezone") from exc
        return value

    @model_validator(mode="after")
    def validate_approval_and_transformation(self) -> SemanticAttributeMapping:
        if (self.canonical_entity_id is None) != (self.canonical_attribute_id is None):
            raise ValueError("attribute mapping canonical entity and attribute must be supplied together")
        if (self.transformation is None) != (self.transformation_version is None):
            raise ValueError("attribute mapping transformations require both an ID and a version")
        if self.status == MappingStatus.APPROVED:
            if not self.canonical_entity_id or not self.canonical_attribute_id:
                raise ValueError("approved attribute mappings require a canonical entity and attribute")
            if self.confidence <= 0:
                raise ValueError("approved attribute mappings require explicit non-zero confidence")
        if self.source_time_role != TimeRole.NONE and self.source_timezone is None:
            raise ValueError("time-role source fields require an explicit source timezone")
        return self


class SemanticRelationship(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    relationship_id: str = Field(pattern=r"^[a-z][a-z0-9_.-]{1,127}$")
    left_relation: str = Field(min_length=1)
    left_key: str = Field(min_length=1)
    right_relation: str = Field(min_length=1)
    right_key: str = Field(min_length=1)
    cardinality: RelationshipCardinality
    referential_integrity: ReferentialIntegrityExpectation = ReferentialIntegrityExpectation.UNKNOWN
    effective_from: datetime | None = None
    effective_to: datetime | None = None
    approved: bool = False

    @model_validator(mode="after")
    def validate_relationship_contract(self) -> SemanticRelationship:
        if (self.left_relation, self.left_key) == (self.right_relation, self.right_key):
            raise ValueError("relationship endpoints must be distinct")
        for value in (self.effective_from, self.effective_to):
            if value is not None and (value.tzinfo is None or value.utcoffset() is None):
                raise ValueError("relationship effective timestamps must be timezone-aware")
        if (
            self.effective_from is not None
            and self.effective_to is not None
            and self.effective_from >= self.effective_to
        ):
            raise ValueError("relationship effective_from must precede effective_to")
        return self


def _type_family(data_type: str) -> CanonicalDataType:
    """Map common source SQL types to a conservative, provider-neutral type family."""
    token = re.sub(r"\s*\([^)]*\)", "", data_type).strip().upper()
    if any(item in token for item in ("TIMESTAMP", "DATETIME")):
        return CanonicalDataType.TIMESTAMP
    if token.startswith("INTERVAL"):
        return CanonicalDataType.UNKNOWN
    if token == "DATE" or token.startswith("DATE "):
        return CanonicalDataType.DATE
    if any(item in token for item in ("BOOL",)):
        return CanonicalDataType.BOOLEAN
    if any(item in token for item in ("TINYINT", "SMALLINT", "INTEGER", "BIGINT", "INT")):
        return CanonicalDataType.INTEGER
    if any(item in token for item in ("DECIMAL", "NUMERIC", "DOUBLE", "FLOAT", "REAL")):
        return CanonicalDataType.DECIMAL
    if any(item in token for item in ("BINARY", "BLOB", "BYTEA", "VARBINARY")):
        return CanonicalDataType.BINARY
    if "JSON" in token:
        return CanonicalDataType.JSON
    if any(item in token for item in ("CHAR", "TEXT", "STRING", "UUID")):
        return CanonicalDataType.STRING
    return CanonicalDataType.UNKNOWN


def _types_compatible(source: CanonicalDataType, canonical: CanonicalDataType) -> bool:
    return source == canonical or (
        source == CanonicalDataType.INTEGER and canonical == CanonicalDataType.DECIMAL
    )


def _column(snapshot: SchemaSnapshot, relation: str, name: str) -> ColumnInfo | None:
    matches = [
        column
        for table in snapshot.tables
        if f"{table.table.schema}.{table.table.name}".casefold() == relation.casefold()
        for column in table.columns
        if column.name.casefold() == name.casefold()
    ]
    if len(matches) != 1:
        return None
    return matches[0]




class MetricCalendar(StrEnum):
    RAW = "raw"
    DAY = "day"
    WEEK = "week"
    ISO_WEEK = "iso_week"
    MONTH = "month"
    QUARTER = "quarter"
    YEAR = "year"


class MetricCompatibility(StrEnum):
    BACKWARD_COMPATIBLE = "backward_compatible"
    BREAKING = "breaking"
    DEPRECATED = "deprecated"
    RETIRED = "retired"


class MetricNullHandling(StrEnum):
    IGNORE = "ignore"
    ZERO = "zero"
    PROPAGATE = "propagate"
    ERROR = "error"


class MetricZeroHandling(StrEnum):
    NULL = "null"
    ZERO = "zero"
    ERROR = "error"


class MetricAggregateFunction(StrEnum):
    SUM = "sum"
    AVG = "avg"
    MIN = "min"
    MAX = "max"
    COUNT = "count"
    COUNT_DISTINCT = "count_distinct"
    COUNT_ROWS = "count_rows"


class MetricBinaryOperator(StrEnum):
    ADD = "add"
    SUBTRACT = "subtract"
    MULTIPLY = "multiply"
    DIVIDE = "divide"


class MetricFilterOperator(StrEnum):
    EQ = "eq"
    NE = "ne"
    GT = "gt"
    GTE = "gte"
    LT = "lt"
    LTE = "lte"
    IN = "in"
    NOT_IN = "not_in"
    BETWEEN = "between"
    IS_NULL = "is_null"
    NOT_NULL = "not_null"


class MetricFieldRef(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["field"] = "field"
    attribute_id: str = Field(pattern=r"^[a-z][a-z0-9_.-]{1,127}$")


class MetricLiteral(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["literal"] = "literal"
    value: Decimal | int | float | None

    @field_validator("value")
    @classmethod
    def finite_numeric_literal(cls, value: Decimal | int | float | None) -> Decimal | int | float | None:
        if isinstance(value, Decimal) and not value.is_finite():
            raise ValueError("metric numeric literals must be finite")
        if isinstance(value, float) and not (float("-inf") < value < float("inf")):
            raise ValueError("metric numeric literals must be finite")
        return value


class MetricAggregate(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["aggregate"] = "aggregate"
    function: MetricAggregateFunction
    operand: MetricExpression | None = None

    @model_validator(mode="after")
    def valid_operand(self) -> MetricAggregate:
        if self.function is MetricAggregateFunction.COUNT_ROWS and self.operand is not None:
            raise ValueError("count_rows does not accept an operand")
        if self.function is not MetricAggregateFunction.COUNT_ROWS and self.operand is None:
            raise ValueError("aggregate function requires an operand")
        if self.operand is not None and _metric_expression_contains_aggregate(self.operand):
            raise ValueError("aggregate expressions cannot be nested")
        return self


class MetricBinary(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["binary"] = "binary"
    operator: MetricBinaryOperator
    left: MetricExpression
    right: MetricExpression


class MetricCoalesce(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["coalesce"] = "coalesce"
    operands: tuple[MetricExpression, ...] = Field(min_length=2, max_length=16)


type MetricExpression = Annotated[
    MetricFieldRef | MetricLiteral | MetricAggregate | MetricBinary | MetricCoalesce,
    Field(discriminator="kind"),
]


MetricAggregate.model_rebuild()
MetricBinary.model_rebuild()
MetricCoalesce.model_rebuild()


def _metric_expression_attribute_ids(expression: MetricExpression) -> set[str]:
    if isinstance(expression, MetricFieldRef):
        return {expression.attribute_id}
    if isinstance(expression, MetricAggregate):
        return (
            _metric_expression_attribute_ids(expression.operand)
            if expression.operand is not None
            else set()
        )
    if isinstance(expression, MetricBinary):
        return (
            _metric_expression_attribute_ids(expression.left)
            | _metric_expression_attribute_ids(expression.right)
        )
    if isinstance(expression, MetricCoalesce):
        return {
            attribute_id
            for item in expression.operands
            for attribute_id in _metric_expression_attribute_ids(item)
        }
    return set()


def _metric_expression_contains_aggregate(expression: MetricExpression) -> bool:
    if isinstance(expression, MetricAggregate):
        return True
    if isinstance(expression, MetricBinary):
        return (
            _metric_expression_contains_aggregate(expression.left)
            or _metric_expression_contains_aggregate(expression.right)
        )
    if isinstance(expression, MetricCoalesce):
        return any(_metric_expression_contains_aggregate(item) for item in expression.operands)
    return False


type MetricFilterScalar = str | int | float | Decimal | bool | date | datetime
type MetricFilterValue = MetricFilterScalar | tuple[MetricFilterScalar, ...] | None


class MetricFilter(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    attribute_id: str = Field(pattern=r"^[a-z][a-z0-9_.-]{1,127}$")
    operator: MetricFilterOperator
    value: MetricFilterValue = None

    @model_validator(mode="after")
    def valid_value_shape(self) -> MetricFilter:
        if self.operator in {MetricFilterOperator.IS_NULL, MetricFilterOperator.NOT_NULL}:
            if self.value is not None:
                raise ValueError("null predicates do not accept a value")
        elif self.operator in {MetricFilterOperator.IN, MetricFilterOperator.NOT_IN}:
            if not isinstance(self.value, tuple) or not self.value:
                raise ValueError("in/not_in filters require a non-empty tuple")
        elif self.operator is MetricFilterOperator.BETWEEN:
            if not isinstance(self.value, tuple) or len(self.value) != 2:
                raise ValueError("between filters require a two-value tuple")
        elif self.value is None:
            raise ValueError("comparison filters require a non-null value")
        return self


class MetricExclusion(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    predicate: MetricFilter
    reason: str = Field(min_length=1, max_length=300)


class MetricDefinition(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    metric_id: str = Field(pattern=r"^[a-z][a-z0-9_.-]{1,127}$")
    version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    names: tuple[SemanticName, ...] = ()
    synonyms: tuple[str, ...] = ()
    owner: str = Field(min_length=1, max_length=200)
    description: str = Field(min_length=1, max_length=1_000)
    canonical_entity_id: str = Field(pattern=r"^[a-z][a-z0-9_.-]{1,127}$")
    source_relation: str = Field(min_length=1, max_length=300)
    grain: str = Field(min_length=1, max_length=128)
    formula: MetricExpression
    dimensions: tuple[str, ...] = ()
    time_dimension_id: str | None = None
    calendar: MetricCalendar = MetricCalendar.RAW
    timezone: str | None = None
    unit: str | None = Field(default=None, min_length=1, max_length=64)
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    filters: tuple[MetricFilter, ...] = ()
    exclusions: tuple[MetricExclusion, ...] = ()
    null_handling: MetricNullHandling = MetricNullHandling.IGNORE
    zero_handling: MetricZeroHandling = MetricZeroHandling.NULL
    required_mapping_ids: tuple[str, ...] = Field(min_length=1)
    required_quality_rule_ids: tuple[str, ...] = ()
    effective_from: datetime | None = None
    effective_to: datetime | None = None
    approved: bool = False
    compatibility: MetricCompatibility = MetricCompatibility.BACKWARD_COMPATIBLE
    supersedes_version: str | None = Field(default=None, pattern=r"^\d+\.\d+\.\d+$")
    deprecated_at: datetime | None = None
    deprecation_message: str | None = Field(default=None, min_length=1, max_length=500)

    @property
    def referenced_attribute_ids(self) -> tuple[str, ...]:
        attribute_ids = _metric_expression_attribute_ids(self.formula)
        attribute_ids.update(self.dimensions)
        attribute_ids.update(item.attribute_id for item in self.filters)
        attribute_ids.update(item.predicate.attribute_id for item in self.exclusions)
        if self.time_dimension_id is not None:
            attribute_ids.add(self.time_dimension_id)
        return tuple(sorted(attribute_ids))

    @model_validator(mode="after")
    def valid_metric_contract(self) -> MetricDefinition:
        name_locales = [item.locale.casefold() for item in self.names]
        if len(name_locales) != len(set(name_locales)):
            raise ValueError("metric name locales must be unique")
        normalized_synonyms = [item.casefold() for item in self.synonyms]
        if len(normalized_synonyms) != len(set(normalized_synonyms)):
            raise ValueError("metric synonyms must be unique")
        for values, label in (
            (self.dimensions, "metric dimensions"),
            (self.required_mapping_ids, "metric mapping prerequisites"),
            (self.required_quality_rule_ids, "metric quality prerequisites"),
        ):
            if len(values) != len(set(values)):
                raise ValueError(f"{label} must be unique")
        if not _metric_expression_contains_aggregate(self.formula):
            raise ValueError("metric formula must contain at least one aggregate")
        if self.approved and not self.required_quality_rule_ids:
            raise ValueError("approved metrics require at least one quality rule prerequisite")
        if self.time_dimension_id is not None and self.time_dimension_id not in self.dimensions:
            raise ValueError("time dimension must be included in metric dimensions")
        if self.calendar is not MetricCalendar.RAW and (
            self.time_dimension_id is None or self.timezone is None
        ):
            raise ValueError("calendar bucketing requires a time dimension and timezone")
        if self.timezone is not None:
            try:
                ZoneInfo(self.timezone)
            except ZoneInfoNotFoundError as exc:
                raise ValueError("metric timezone must be a valid IANA timezone") from exc
        for value, label in (
            (self.effective_from, "effective_from"),
            (self.effective_to, "effective_to"),
            (self.deprecated_at, "deprecated_at"),
        ):
            if value is not None and value.tzinfo is None:
                raise ValueError(f"metric {label} must be timezone-aware")
        if (
            self.effective_from is not None
            and self.effective_to is not None
            and self.effective_from >= self.effective_to
        ):
            raise ValueError("metric effective_from must precede effective_to")
        if self.compatibility in {MetricCompatibility.DEPRECATED, MetricCompatibility.RETIRED}:
            if self.deprecated_at is None or self.deprecation_message is None:
                raise ValueError("deprecated/retired metrics require a date and deprecation message")
        elif self.deprecated_at is not None or self.deprecation_message is not None:
            raise ValueError("deprecation metadata requires deprecated or retired compatibility")
        return self

class SemanticModel(BaseModel):
    """Immutable semantic definition and explicit source mapping bound to exact snapshots."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    model_id: str = Field(pattern=r"^[a-z][a-z0-9_.-]{1,127}$")
    version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    schema_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    source_system_id: str | None = Field(default=None, min_length=1, max_length=200)
    dataset_fingerprint: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    metrics: tuple[SemanticMetric, ...] = ()
    metric_definitions: tuple[MetricDefinition, ...] = ()
    dimensions: tuple[SemanticDimension, ...] = ()
    entities: tuple[SemanticEntity, ...] = ()
    entity_mappings: tuple[SemanticEntityMapping, ...] = ()
    attribute_mappings: tuple[SemanticAttributeMapping, ...] = ()
    relationships: tuple[SemanticRelationship, ...] = ()

    @model_validator(mode="after")
    def unique_ids_and_mapping_binding(self) -> SemanticModel:
        for label, values, attr in (
            ("metric", self.metrics, "metric_id"),
            ("dimension", self.dimensions, "dimension_id"),
            ("entity", self.entities, "entity_id"),
            ("entity mapping", self.entity_mappings, "mapping_id"),
            ("attribute mapping", self.attribute_mappings, "mapping_id"),
            ("relationship", self.relationships, "relationship_id"),
        ):
            identifiers = [getattr(item, attr) for item in values]
            if len(identifiers) != len(set(identifiers)):
                raise ValueError(f"{label} identifiers must be unique")
        metric_versions = [
            (item.metric_id, item.version) for item in self.metric_definitions
        ]
        if len(metric_versions) != len(set(metric_versions)):
            raise ValueError("metric definition ID/version pairs must be unique")
        if self.entity_mappings or self.attribute_mappings:
            if not self.source_system_id:
                raise ValueError("source mappings require a stable source_system_id")
            if not self.dataset_fingerprint:
                raise ValueError("source mappings require an exact dataset_fingerprint")
        all_mapping_ids = [
            item.mapping_id for item in (*self.entity_mappings, *self.attribute_mappings)
        ]
        if len(all_mapping_ids) != len(set(all_mapping_ids)):
            raise ValueError("entity and attribute mapping identifiers must be globally unique")
        mapping_ids = set(all_mapping_ids)
        attribute_mappings_by_id = {
            item.mapping_id: item for item in self.attribute_mappings
        }
        entity_mappings_by_source: dict[
            tuple[str, str], list[SemanticEntityMapping]
        ] = {}
        for mapping in self.entity_mappings:
            if mapping.canonical_entity_id is None:
                continue
            key = (mapping.source_relation.casefold(), mapping.canonical_entity_id)
            entity_mappings_by_source.setdefault(key, []).append(mapping)
        for metric in self.metrics:
            required = set(metric.required_mapping_ids)
            if any(item not in mapping_ids for item in required):
                raise ValueError("metric references an unknown source mapping")
            for mapping_id in required:
                attribute_mapping = attribute_mappings_by_id.get(mapping_id)
                if attribute_mapping is None:
                    continue
                if attribute_mapping.canonical_entity_id is None:
                    raise ValueError("metric attribute mapping must reference a canonical entity")
                entity_key = (
                    attribute_mapping.source_relation.casefold(),
                    attribute_mapping.canonical_entity_id,
                )
                entity_candidates = entity_mappings_by_source.get(entity_key, [])
                if len(entity_candidates) != 1:
                    raise ValueError(
                        "metric attribute mapping must have exactly one matching source entity mapping"
                    )
                if entity_candidates[0].mapping_id not in required:
                    raise ValueError(
                        "metric must declare the source entity mapping for each attribute dependency"
                    )
        entities_by_id = {item.entity_id: item for item in self.entities}
        for definition in self.metric_definitions:
            required = set(definition.required_mapping_ids)
            if not required.issubset(mapping_ids):
                raise ValueError("versioned metric references an unknown source mapping")
            entity = entities_by_id.get(definition.canonical_entity_id)
            if entity is None:
                raise ValueError("versioned metric references an unknown canonical entity")
            entity_key = (definition.source_relation.casefold(), definition.canonical_entity_id)
            entity_candidates = entity_mappings_by_source.get(entity_key, [])
            if len(entity_candidates) != 1:
                raise ValueError("versioned metric requires one unambiguous source entity mapping")
            entity_mapping = entity_candidates[0]
            if entity_mapping.mapping_id not in required:
                raise ValueError("versioned metric must declare its source entity mapping")
            if definition.approved and (
                not entity.approved or entity_mapping.status != MappingStatus.APPROVED
            ):
                raise ValueError("approved metrics require approved entity mappings")
            for attribute_id in definition.referenced_attribute_ids:
                attribute = next(
                    (item for item in entity.attributes if item.attribute_id == attribute_id),
                    None,
                )
                if attribute is None:
                    raise ValueError("versioned metric references an unknown canonical attribute")
                candidates = [
                    item for item in self.attribute_mappings
                    if item.source_relation.casefold() == definition.source_relation.casefold()
                    and item.canonical_entity_id == definition.canonical_entity_id
                    and item.canonical_attribute_id == attribute_id
                ]
                if len(candidates) != 1:
                    raise ValueError("versioned metric requires one unambiguous attribute mapping")
                mapping = candidates[0]
                if mapping.mapping_id not in required:
                    raise ValueError("versioned metric must declare every referenced attribute mapping")
                if definition.approved and (
                    not entity.approved
                    or not attribute.approved
                    or mapping.status != MappingStatus.APPROVED
                ):
                    raise ValueError("approved metrics require approved canonical attributes and mappings")
        by_source_entity_key: dict[tuple[str, str], list[SemanticEntityMapping]] = {}
        for mapping in self.entity_mappings:
            key = (mapping.source_relation.casefold(), mapping.source_key.casefold())
            by_source_entity_key.setdefault(key, []).append(mapping)
        if any(
            len(items) > 1 and any(item.status == MappingStatus.APPROVED for item in items)
            for items in by_source_entity_key.values()
        ):
            raise ValueError("ambiguous source entity keys cannot have an approved mapping")

        by_source_field: dict[tuple[str, str], list[SemanticAttributeMapping]] = {}
        for mapping in self.attribute_mappings:
            key = (mapping.source_relation.casefold(), mapping.source_field.casefold())
            by_source_field.setdefault(key, []).append(mapping)
        if any(
            len(items) > 1 and any(item.status == MappingStatus.APPROVED for item in items)
            for items in by_source_field.values()
        ):
            raise ValueError("ambiguous source fields cannot have an approved mapping")
        return self

    @property
    def fingerprint(self) -> str:
        payload = self.model_dump(mode="json", exclude_none=False)
        # Keep legacy semantic-model fingerprints stable when the mapping extension is unused.
        for key in ("source_system_id", "dataset_fingerprint", "entities", "entity_mappings", "attribute_mappings", "metric_definitions"):
            if payload.get(key) in (None, []):
                payload.pop(key, None)
        for metric in payload.get("metrics", []):
            if not metric.get("required_mapping_ids"):
                metric.pop("required_mapping_ids", None)
        for relationship in payload.get("relationships", []):
            if relationship.get("referential_integrity") == ReferentialIntegrityExpectation.UNKNOWN.value:
                relationship.pop("referential_integrity", None)
            if relationship.get("effective_from") is None:
                relationship.pop("effective_from", None)
            if relationship.get("effective_to") is None:
                relationship.pop("effective_to", None)
        canonical = json.dumps(
            payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False,
        ).encode("utf-8")
        return hashlib.sha256(canonical).hexdigest()

    def is_compatible_with(
        self, snapshot: SchemaSnapshot, *, dataset_fingerprint: str | None = None,
    ) -> bool:
        """Mappings require exact schema and dataset fingerprints; no best-effort replay."""
        if self.schema_fingerprint != snapshot.fingerprint:
            return False
        if self.entity_mappings or self.attribute_mappings:
            return (
                dataset_fingerprint is not None
                and self.dataset_fingerprint == dataset_fingerprint
            )
        return True

    def validate_against(
        self, snapshot: SchemaSnapshot, *, dataset_fingerprint: str | None = None,
    ) -> None:
        """Validate source mappings and relationship expectations against one exact snapshot."""
        if self.schema_fingerprint != snapshot.fingerprint:
            raise ValueError("semantic model schema fingerprint is stale")
        if self.entity_mappings or self.attribute_mappings:
            if dataset_fingerprint is None:
                raise ValueError("dataset fingerprint is required to validate source mappings")
            if self.dataset_fingerprint != dataset_fingerprint:
                raise ValueError("semantic model dataset fingerprint is stale")

        relations = {
            f"{table.table.schema}.{table.table.name}".casefold(): table
            for table in snapshot.tables
        }
        entities = {entity.entity_id: entity for entity in self.entities}

        for mapping in self.entity_mappings:
            table = relations.get(mapping.source_relation.casefold())
            if table is None:
                raise ValueError(f"entity mapping references an unknown relation: {mapping.mapping_id}")
            source_key = _column(snapshot, mapping.source_relation, mapping.source_key)
            if source_key is None:
                raise ValueError(f"entity mapping references an unknown source key: {mapping.mapping_id}")
            if mapping.canonical_entity_id is not None:
                entity = entities.get(mapping.canonical_entity_id)
                if entity is None:
                    raise ValueError(f"entity mapping references an unknown canonical entity: {mapping.mapping_id}")
                if mapping.status == MappingStatus.APPROVED and not entity.approved:
                    raise ValueError("approved entity mappings require an approved canonical entity")
                if mapping.canonical_key is not None:
                    canonical_key = next(
                        (item for item in entity.attributes if item.attribute_id == mapping.canonical_key),
                        None,
                    )
                    if canonical_key is None:
                        raise ValueError(f"entity mapping references an unknown canonical key: {mapping.mapping_id}")
                    if mapping.status == MappingStatus.APPROVED and not canonical_key.required:
                        raise ValueError("approved entity identity mappings require a required canonical key")
                    source_key_family = _type_family(source_key.data_type)
                    if mapping.status == MappingStatus.APPROVED and source_key_family == CanonicalDataType.UNKNOWN:
                        raise ValueError("approved entity mappings require a recognized source key type")
                    compatible = _types_compatible(source_key_family, canonical_key.data_type)
                    if (
                        mapping.status == MappingStatus.APPROVED
                        and not compatible
                        and (not mapping.transformation or not mapping.transformation_version)
                    ):
                        raise ValueError("approved entity key type mismatch requires a versioned transformation")
                if (
                    mapping.source_grain != entity.grain
                    and mapping.status == MappingStatus.APPROVED
                    and (not mapping.transformation or not mapping.transformation_version)
                ):
                    raise ValueError("approved entity grain mismatch requires a versioned transformation")
            if mapping.status == MappingStatus.APPROVED and source_key.nullable:
                raise ValueError("approved entity identity keys must be non-nullable")

        for mapping in self.attribute_mappings:
            table = relations.get(mapping.source_relation.casefold())
            if table is None:
                raise ValueError(f"attribute mapping references an unknown relation: {mapping.mapping_id}")
            source_column = _column(snapshot, mapping.source_relation, mapping.source_field)
            if source_column is None:
                raise ValueError(f"attribute mapping references an unknown source field: {mapping.mapping_id}")
            if _type_family(mapping.source_type) != _type_family(source_column.data_type):
                raise ValueError(f"attribute mapping source type drifted: {mapping.mapping_id}")
            if mapping.canonical_entity_id is None or mapping.canonical_attribute_id is None:
                if mapping.status == MappingStatus.APPROVED:
                    raise ValueError("approved attribute mappings require a canonical target")
                continue
            entity = entities.get(mapping.canonical_entity_id)
            if entity is None:
                raise ValueError(f"attribute mapping references an unknown canonical entity: {mapping.mapping_id}")
            attribute = next(
                (item for item in entity.attributes if item.attribute_id == mapping.canonical_attribute_id),
                None,
            )
            if attribute is None:
                raise ValueError(f"attribute mapping references an unknown canonical attribute: {mapping.mapping_id}")
            if mapping.status != MappingStatus.APPROVED:
                continue
            if not entity.approved or not attribute.approved:
                raise ValueError("approved attribute mappings require approved canonical definitions")

            mismatches: list[str] = []
            source_family = _type_family(source_column.data_type)
            if source_family == CanonicalDataType.UNKNOWN:
                raise ValueError("approved attribute mappings require a recognized source type")
            if attribute.unit is not None and mapping.source_unit is None:
                raise ValueError("approved unit mappings cannot infer an unknown source unit")
            if attribute.currency is not None and mapping.source_currency is None:
                raise ValueError("approved currency mappings cannot infer an unknown source currency")
            if not _types_compatible(source_family, attribute.data_type):
                mismatches.append("type")
            if mapping.source_unit != attribute.unit:
                mismatches.append("unit")
            if mapping.source_currency != attribute.currency:
                mismatches.append("currency")
            if mapping.source_timezone != attribute.timezone:
                mismatches.append("timezone")
            if mapping.source_null_behavior != attribute.null_behavior:
                mismatches.append("null semantics")
            if mapping.source_grain != entity.grain:
                mismatches.append("grain")
            if mapping.source_time_role != attribute.time_role:
                raise ValueError("event-time and ingestion-time fields are not interchangeable")
            if mismatches and (not mapping.transformation or not mapping.transformation_version):
                raise ValueError(
                    "approved attribute mapping requires a versioned transformation for: "
                    + ", ".join(mismatches)
                )
            if attribute.required and source_column.nullable:
                raise ValueError("required canonical attributes cannot map from nullable source fields")
            if (
                mapping.source_time_role != TimeRole.NONE
                and (
                    source_family != CanonicalDataType.TIMESTAMP
                    or attribute.data_type != CanonicalDataType.TIMESTAMP
                )
            ):
                raise ValueError("time-role mappings require timestamp source and canonical types")

        for relationship in self.relationships:
            left = _column(snapshot, relationship.left_relation, relationship.left_key)
            right = _column(snapshot, relationship.right_relation, relationship.right_key)
            if left is None or right is None:
                raise ValueError(f"semantic relationship references an unknown relation or key: {relationship.relationship_id}")
            left_family = _type_family(left.data_type)
            right_family = _type_family(right.data_type)
            needs_type_check = (
                relationship.approved
                or relationship.referential_integrity != ReferentialIntegrityExpectation.UNKNOWN
            )
            if needs_type_check and (
                left_family == CanonicalDataType.UNKNOWN or right_family == CanonicalDataType.UNKNOWN
            ):
                raise ValueError(f"semantic relationship key type is unknown: {relationship.relationship_id}")
            if needs_type_check and (
                not _types_compatible(left_family, right_family)
                and not _types_compatible(right_family, left_family)
            ):
                raise ValueError(f"semantic relationship key types are incompatible: {relationship.relationship_id}")
            if (
                relationship.referential_integrity == ReferentialIntegrityExpectation.REQUIRED
                and (left.nullable or right.nullable)
            ):
                raise ValueError(f"required referential relationship uses nullable keys: {relationship.relationship_id}")

    def resolve_metric(
        self, term: str, *, locale: str | None = None,
        snapshot: SchemaSnapshot | None = None, dataset_fingerprint: str | None = None,
    ) -> SemanticMetric | None:
        """Resolve a unique approved metric only when all required source mappings are usable."""
        needle = term.strip().casefold()
        if not needle:
            return None
        mappings = {
            item.mapping_id: item
            for item in (*self.entity_mappings, *self.attribute_mappings)
        }
        matches: list[SemanticMetric] = []
        for metric in self.metrics:
            if not metric.approved:
                continue
            if metric.required_mapping_ids:
                if snapshot is None or dataset_fingerprint is None:
                    continue
                try:
                    self.validate_against(snapshot, dataset_fingerprint=dataset_fingerprint)
                except ValueError:
                    continue
                required_mappings = [
                    mappings.get(mapping_id) for mapping_id in metric.required_mapping_ids
                ]
                if any(
                    mapping is None or mapping.status != MappingStatus.APPROVED
                    for mapping in required_mappings
                ):
                    continue
            localized = [
                name.value.casefold() for name in metric.names
                if locale is None or name.locale.casefold() == locale.casefold()
            ]
            aliases = [alias.casefold() for alias in metric.synonyms]
            if needle in localized or needle in aliases:
                matches.append(metric)
        return matches[0] if len(matches) == 1 else None

    def resolve_metric_definition(
        self, metric_id: str, version: str, *, evaluated_at: datetime,
    ) -> MetricDefinition | None:
        """Resolve one approved, effective metric definition by exact ID and version."""
        if evaluated_at.tzinfo is None or evaluated_at.utcoffset() is None:
            raise ValueError("metric resolution time must be timezone-aware")
        matches = [
            item for item in self.metric_definitions
            if item.metric_id == metric_id and item.version == version and item.approved
        ]
        if len(matches) != 1:
            return None
        definition = matches[0]
        if definition.effective_from is not None and evaluated_at < definition.effective_from:
            return None
        if definition.effective_to is not None and evaluated_at >= definition.effective_to:
            return None
        if definition.compatibility is MetricCompatibility.RETIRED:
            return None
        if definition.deprecated_at is not None and evaluated_at >= definition.deprecated_at:
            return None
        return definition

    def resolve_canonical_attribute(
        self, term: str, *, locale: str | None = None,
    ) -> tuple[SemanticEntity, SemanticAttribute] | None:
        """Resolve one approved canonical attribute by locale-aware name or stable synonym."""
        needle = term.strip().casefold()
        if not needle:
            return None
        locale_token = locale.casefold() if locale is not None else None
        matches: list[tuple[SemanticEntity, SemanticAttribute]] = []
        for entity in self.entities:
            if not entity.approved:
                continue
            for attribute in entity.attributes:
                if not attribute.approved:
                    continue
                names = {
                    name.value.casefold()
                    for name in attribute.names
                    if locale_token is None
                    or name.locale.casefold() == locale_token
                }
                aliases = names | {item.casefold() for item in attribute.synonyms}
                if needle in aliases:
                    matches.append((entity, attribute))
        if len(matches) != 1:
            return None
        return matches[0]

    def resolve_entity_mapping(
        self, source_relation: str, canonical_entity_id: str,
    ) -> SemanticEntityMapping | None:
        """Resolve one approved source entity/key mapping for a canonical entity."""
        relation = source_relation.strip().casefold()
        entity_id = canonical_entity_id.strip()
        if not relation or not entity_id:
            return None
        matches = [
            mapping for mapping in self.entity_mappings
            if mapping.source_relation.casefold() == relation
            and mapping.canonical_entity_id == entity_id
        ]
        if len(matches) != 1 or matches[0].status != MappingStatus.APPROVED:
            return None
        return matches[0]

    def resolve_attribute(
        self, source_relation: str, source_field: str,
    ) -> SemanticAttributeMapping | None:
        """Resolve one approved source field only when exactly one candidate exists."""
        matches = [
            item for item in self.attribute_mappings
            if item.source_relation.casefold() == source_relation.casefold()
            and item.source_field.casefold() == source_field.casefold()
        ]
        if len(matches) != 1 or matches[0].status != MappingStatus.APPROVED:
            return None
        return matches[0]

    def normalize_timestamp(
        self, source_relation: str, source_field: str, value: datetime, *,
        snapshot: SchemaSnapshot, dataset_fingerprint: str,
    ) -> datetime:
        """Convert a timestamp only after validating the exact dataset/schema mapping."""
        self.validate_against(snapshot, dataset_fingerprint=dataset_fingerprint)
        mapping = self.resolve_attribute(source_relation, source_field)
        if mapping is None:
            raise ValueError("timestamp mapping is unresolved or ambiguous")
        entity = next(
            (item for item in self.entities if item.entity_id == mapping.canonical_entity_id),
            None,
        )
        attribute = next(
            (
                item for item in entity.attributes
                if item.attribute_id == mapping.canonical_attribute_id
            ),
            None,
        ) if entity is not None else None
        if attribute is None or attribute.time_role == TimeRole.NONE:
            raise ValueError("canonical target is not a declared time attribute")
        if mapping.source_time_role != attribute.time_role:
            raise ValueError("event-time and ingestion-time fields are not interchangeable")
        if mapping.source_timezone is None or attribute.timezone is None:
            raise ValueError("timestamp normalization requires source and canonical timezones")
        if (
            mapping.source_timezone != attribute.timezone
            and (not mapping.transformation or not mapping.transformation_version)
        ):
            raise ValueError("timezone conversion requires an explicit versioned transformation")
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("timestamp value must be timezone-aware")
        source_zone = ZoneInfo(mapping.source_timezone)
        canonical_zone = ZoneInfo(attribute.timezone)
        if value.utcoffset() != value.astimezone(source_zone).utcoffset():
            raise ValueError("timestamp offset does not match the declared source timezone")
        return value.astimezone(canonical_zone)


__all__ = [
    "CanonicalDataType",
    "MappingStatus",
    "MetricAggregate",
    "MetricAggregateFunction",
    "MetricBinary",
    "MetricBinaryOperator",
    "MetricCalendar",
    "MetricCoalesce",
    "MetricCompatibility",
    "MetricDefinition",
    "MetricExclusion",
    "MetricExpression",
    "MetricFieldRef",
    "MetricFilter",
    "MetricFilterOperator",
    "MetricLiteral",
    "MetricNullHandling",
    "MetricZeroHandling",
    "NullBehavior",
    "ReferentialIntegrityExpectation",
    "RelationshipCardinality",
    "SemanticAttribute",
    "SemanticAttributeMapping",
    "SemanticDimension",
    "SemanticEntity",
    "SemanticEntityMapping",
    "SemanticMetric",
    "SemanticModel",
    "SemanticName",
    "SemanticRelationship",
    "TimeRole",
]

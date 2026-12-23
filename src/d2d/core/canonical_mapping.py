"""Versioned canonical mappings bound to exact dataset and schema snapshots."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from enum import StrEnum
from typing import TypeAlias
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, model_validator

from d2d.connectors.base import ColumnInfo, SchemaSnapshot
from d2d.core.semantic_model import NullBehavior, RelationshipCardinality


MappingCardinality: TypeAlias = RelationshipCardinality


class EntityKeyRole(StrEnum):
    PRIMARY = "primary"
    FOREIGN = "foreign"
    ALTERNATE = "alternate"


class MappingStatus(StrEnum):
    PROPOSED = "proposed"
    APPROVED = "approved"
    UNRESOLVED = "unresolved"
    REJECTED = "rejected"
    DEPRECATED = "deprecated"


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


class TimeRole(StrEnum):
    NONE = "none"
    EVENT_TIME = "event_time"
    INGESTION_TIME = "ingestion_time"


class ReferentialIntegrityExpectation(StrEnum):
    UNKNOWN = "unknown"
    OPTIONAL = "optional"
    REQUIRED = "required"


def _type_family(data_type: str) -> CanonicalDataType:
    """Normalize common SQL types conservatively without vendor-specific coercion."""
    token = re.sub(r"\s*\([^)]*\)", "", data_type).strip().upper()
    if "TIMESTAMP" in token or "DATETIME" in token:
        return CanonicalDataType.TIMESTAMP
    if token == "DATE":
        return CanonicalDataType.DATE
    if token.startswith("INTERVAL"):
        return CanonicalDataType.UNKNOWN
    if token.startswith(("BOOL",)):
        return CanonicalDataType.BOOLEAN
    if re.match(
        r"^(?:TINYINT|SMALLINT|INTEGER|BIGINT|HUGEINT|UINTEGER|UBIGINT|USMALLINT|UTINYINT|INT)(?:\b|\d|$)",
        token,
    ):
        return CanonicalDataType.INTEGER
    if token.startswith(("DECIMAL", "NUMERIC", "DOUBLE", "FLOAT", "REAL")):
        return CanonicalDataType.DECIMAL
    if token.startswith(("BINARY", "BLOB", "BYTEA", "VARBINARY")):
        return CanonicalDataType.BINARY
    if "JSON" in token:
        return CanonicalDataType.JSON
    if token.startswith(("CHAR", "CHARACTER", "NCHAR", "NVARCHAR", "TEXT", "STRING", "UUID", "VARCHAR")):
        return CanonicalDataType.STRING
    return CanonicalDataType.UNKNOWN


def _types_compatible(source: CanonicalDataType, canonical: CanonicalDataType) -> bool:
    return source == canonical or (
        source == CanonicalDataType.INTEGER and canonical == CanonicalDataType.DECIMAL
    )


def _find_column(snapshot: SchemaSnapshot, relation: str, field_name: str) -> ColumnInfo | None:
    matches = [
        column
        for table in snapshot.tables
        if f"{table.table.schema}.{table.table.name}".casefold() == relation.casefold()
        for column in table.columns
        if column.name.casefold() == field_name.casefold()
    ]
    return matches[0] if len(matches) == 1 else None


def _has_explicit_transformation(version: str) -> bool:
    return version != "identity-v1"


def _validate_timezone(value: str | None, label: str) -> None:
    if value is None:
        return
    try:
        ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError(f"{label} must be a valid IANA timezone") from exc


class EntityMapping(BaseModel):
    """Map one physical source key and grain to a stable canonical entity key."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_relation: str = Field(min_length=1, max_length=512)
    source_key: str = Field(min_length=1, max_length=256)
    source_key_type: str = Field(min_length=1, max_length=128)
    source_key_role: EntityKeyRole = EntityKeyRole.PRIMARY
    canonical_entity: str = Field(pattern=r"^[a-z][a-z0-9_.-]{1,127}$")
    canonical_key: str = Field(pattern=r"^[a-z][a-z0-9_.-]{0,127}$")
    canonical_key_type: CanonicalDataType
    source_grain: str = Field(min_length=1, max_length=256)
    canonical_grain: str = Field(min_length=1, max_length=256)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    transformation_version: str = Field(default="identity-v1", min_length=1, max_length=64)
    status: MappingStatus = MappingStatus.UNRESOLVED

    @model_validator(mode="after")
    def explicit_entity_mapping(self) -> EntityMapping:
        if self.status == MappingStatus.APPROVED:
            if self.confidence <= 0:
                raise ValueError("approved entity mappings require explicit confidence")
            source_type = _type_family(self.source_key_type)
            if source_type == CanonicalDataType.UNKNOWN or self.canonical_key_type == CanonicalDataType.UNKNOWN:
                raise ValueError("approved entity mappings require recognized key types")
            mismatches = not _types_compatible(source_type, self.canonical_key_type)
            mismatches = mismatches or self.source_grain != self.canonical_grain
            if mismatches and not _has_explicit_transformation(self.transformation_version):
                raise ValueError("entity key type or grain mismatch requires a versioned transformation")
        return self


class AttributeMapping(BaseModel):
    """Map a physical field without guessing incompatible business semantics."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_relation: str = Field(min_length=1, max_length=512)
    source_field: str = Field(min_length=1, max_length=256)
    canonical_entity: str = Field(pattern=r"^[a-z][a-z0-9_.-]{1,127}$")
    canonical_attribute: str = Field(pattern=r"^[a-z][a-z0-9_.-]{0,127}$")
    source_type: str = Field(min_length=1, max_length=128)
    canonical_type: CanonicalDataType
    source_unit: str | None = Field(default=None, min_length=1, max_length=64)
    canonical_unit: str | None = Field(default=None, min_length=1, max_length=64)
    source_currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    canonical_currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    source_timezone: str | None = Field(default=None, min_length=1, max_length=64)
    canonical_timezone: str | None = Field(default=None, min_length=1, max_length=64)
    source_time_role: TimeRole = TimeRole.NONE
    canonical_time_role: TimeRole = TimeRole.NONE
    null_semantics: NullBehavior = NullBehavior.UNKNOWN
    source_null_semantics: NullBehavior | None = None
    canonical_null_semantics: NullBehavior | None = None
    grain: str = Field(min_length=1, max_length=256)
    source_grain: str | None = Field(default=None, min_length=1, max_length=256)
    canonical_grain: str | None = Field(default=None, min_length=1, max_length=256)
    transformation_version: str = Field(default="identity-v1", min_length=1, max_length=64)
    confidence: float = Field(ge=0.0, le=1.0)
    status: MappingStatus = MappingStatus.UNRESOLVED

    @model_validator(mode="after")
    def explicit_semantic_transformation(self) -> AttributeMapping:
        for source, canonical, label in (
            (self.source_unit, self.canonical_unit, "unit"),
            (self.source_currency, self.canonical_currency, "currency"),
            (self.source_timezone, self.canonical_timezone, "timezone"),
        ):
            if (
                self.status == MappingStatus.APPROVED
                and (source is None) != (canonical is None)
            ):
                raise ValueError(f"approved source and canonical {label} must be declared together")
        _validate_timezone(self.source_timezone, "source timezone")
        _validate_timezone(self.canonical_timezone, "canonical timezone")

        if self.status == MappingStatus.APPROVED:
            if self.source_time_role != TimeRole.NONE and self.source_timezone is None:
                raise ValueError("approved source time-role fields require an explicit source timezone")
            if self.canonical_time_role != TimeRole.NONE and self.canonical_timezone is None:
                raise ValueError("approved canonical time-role fields require an explicit canonical timezone")
            if (
                self.source_time_role != TimeRole.NONE
                and _type_family(self.source_type) != CanonicalDataType.TIMESTAMP
            ):
                raise ValueError("approved source time-role fields must use a timestamp type")
            if (
                self.canonical_time_role != TimeRole.NONE
                and self.canonical_type != CanonicalDataType.TIMESTAMP
            ):
                raise ValueError("approved canonical time-role fields must use a timestamp type")

        source_null = self.source_null_semantics or self.null_semantics
        canonical_null = self.canonical_null_semantics or self.null_semantics
        source_grain = self.source_grain or self.grain
        canonical_grain = self.canonical_grain or self.grain

        if self.status == MappingStatus.APPROVED:
            if self.confidence <= 0:
                raise ValueError("approved attribute mappings require explicit confidence")
            source_type = _type_family(self.source_type)
            if source_type == CanonicalDataType.UNKNOWN or self.canonical_type == CanonicalDataType.UNKNOWN:
                raise ValueError("approved attribute mappings require recognized source and canonical types")
            if self.source_time_role != self.canonical_time_role:
                raise ValueError("event-time and ingestion-time fields are not interchangeable")
            mismatches = []
            if not _types_compatible(source_type, self.canonical_type):
                mismatches.append("data type")
            if self.source_unit != self.canonical_unit:
                mismatches.append("unit")
            if self.source_currency != self.canonical_currency:
                mismatches.append("currency")
            if self.source_timezone != self.canonical_timezone:
                mismatches.append("timezone")
            if source_null != canonical_null:
                mismatches.append("null semantics")
            if source_grain != canonical_grain:
                mismatches.append("grain")
            if mismatches and not _has_explicit_transformation(self.transformation_version):
                raise ValueError(
                    ", ".join(mismatches) + " mismatch requires an explicit versioned transformation"
                )
        return self


class CanonicalRelationship(BaseModel):
    """Declare canonical key relationships, cardinality, and integrity expectations."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    relationship_id: str = Field(pattern=r"^[a-z][a-z0-9_.-]{1,127}$")
    left_entity: str = Field(pattern=r"^[a-z][a-z0-9_.-]{1,127}$")
    left_key: str = Field(pattern=r"^[a-z][a-z0-9_.-]{0,127}$")
    right_entity: str = Field(pattern=r"^[a-z][a-z0-9_.-]{1,127}$")
    right_key: str = Field(pattern=r"^[a-z][a-z0-9_.-]{0,127}$")
    cardinality: MappingCardinality
    referential_integrity: ReferentialIntegrityExpectation = ReferentialIntegrityExpectation.UNKNOWN
    effective_from: datetime | None = None
    effective_to: datetime | None = None

    @model_validator(mode="after")
    def distinct_endpoints_and_valid_period(self) -> CanonicalRelationship:
        if (self.left_entity, self.left_key) == (self.right_entity, self.right_key):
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


class CanonicalMappingDocument(BaseModel):
    """Immutable mapping release tied to one source system, dataset, and schema snapshot."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    mapping_id: str = Field(pattern=r"^[a-z][a-z0-9_.-]{1,127}$")
    version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    source_system_id: str = Field(min_length=1, max_length=200)
    dataset_id: str = Field(min_length=1, max_length=256)
    dataset_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    schema_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    entities: tuple[EntityMapping, ...] = ()
    attributes: tuple[AttributeMapping, ...] = ()
    relationships: tuple[CanonicalRelationship, ...] = ()

    @model_validator(mode="after")
    def unique_and_consistent_mappings(self) -> CanonicalMappingDocument:
        entity_sources: dict[tuple[str, str], list[EntityMapping]] = {}
        for item in self.entities:
            key = (item.source_relation.casefold(), item.source_key.casefold())
            entity_sources.setdefault(key, []).append(item)
        if any(
            len(items) > 1 and any(item.status == MappingStatus.APPROVED for item in items)
            for items in entity_sources.values()
        ):
            raise ValueError("ambiguous source entity keys cannot have an approved mapping")

        attribute_sources: dict[tuple[str, str], list[AttributeMapping]] = {}
        for item in self.attributes:
            key = (item.source_relation.casefold(), item.source_field.casefold())
            attribute_sources.setdefault(key, []).append(item)
        if any(
            len(items) > 1 and any(item.status == MappingStatus.APPROVED for item in items)
            for items in attribute_sources.values()
        ):
            raise ValueError("ambiguous source fields cannot have an approved mapping")

        relationship_ids = [item.relationship_id for item in self.relationships]
        if len(relationship_ids) != len(set(relationship_ids)):
            raise ValueError("relationship identifiers must be unique")
        return self

    @property
    def fingerprint(self) -> str:
        payload = self.model_dump(mode="json", exclude_none=False)
        canonical = json.dumps(
            payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False,
        ).encode("utf-8")
        return hashlib.sha256(canonical).hexdigest()

    def validate_against(self, snapshot: SchemaSnapshot, *, dataset_fingerprint: str) -> None:
        """Reject stale replay and validate every approved source and relationship endpoint."""
        if dataset_fingerprint != self.dataset_fingerprint:
            raise ValueError("canonical mapping dataset fingerprint is stale")
        if snapshot.fingerprint != self.schema_fingerprint:
            raise ValueError("canonical mapping schema fingerprint is stale")

        approved_entity_keys: dict[tuple[str, str], list[tuple[EntityMapping, ColumnInfo]]] = {}
        for item in self.entities:
            source_column = _find_column(snapshot, item.source_relation, item.source_key)
            if source_column is None:
                raise ValueError("canonical entity mapping references an unknown or ambiguous source key")
            if _type_family(item.source_key_type) != _type_family(source_column.data_type):
                raise ValueError("canonical entity source key type drifted")
            if item.status == MappingStatus.APPROVED:
                if item.source_key_role != EntityKeyRole.FOREIGN and source_column.nullable:
                    raise ValueError("approved primary and alternate entity keys must be non-nullable")
                source_type = _type_family(source_column.data_type)
                if source_type == CanonicalDataType.UNKNOWN or item.canonical_key_type == CanonicalDataType.UNKNOWN:
                    raise ValueError("approved canonical entity keys require recognized types")
                entity_mismatches = not _types_compatible(source_type, item.canonical_key_type)
                entity_mismatches = entity_mismatches or item.source_grain != item.canonical_grain
                if entity_mismatches and not _has_explicit_transformation(item.transformation_version):
                    raise ValueError("approved entity key type or grain mismatch requires a versioned transformation")
                approved_entity_keys.setdefault(
                    (item.canonical_entity, item.canonical_key), []
                ).append((item, source_column))

        for item in self.attributes:
            _validate_timezone(item.source_timezone, "source timezone")
            _validate_timezone(item.canonical_timezone, "canonical timezone")
            source_column = _find_column(snapshot, item.source_relation, item.source_field)
            if source_column is None:
                raise ValueError("canonical attribute mapping references an unknown or ambiguous source field")
            if _type_family(item.source_type) != _type_family(source_column.data_type):
                raise ValueError("canonical attribute source type drifted")
            if item.status != MappingStatus.APPROVED:
                continue
            if item.source_time_role != item.canonical_time_role:
                raise ValueError("event-time and ingestion-time fields are not interchangeable")
            if item.source_time_role != TimeRole.NONE and (
                item.source_timezone is None or item.canonical_timezone is None
            ):
                raise ValueError("approved time-role mappings require source and canonical timezones")
            if item.source_time_role != TimeRole.NONE and (
                _type_family(source_column.data_type) != CanonicalDataType.TIMESTAMP
                or item.canonical_type != CanonicalDataType.TIMESTAMP
            ):
                raise ValueError("approved time-role mappings require timestamp source and canonical types")
            source_null = item.source_null_semantics or item.null_semantics
            canonical_null = item.canonical_null_semantics or item.null_semantics
            source_grain = item.source_grain or item.grain
            canonical_grain = item.canonical_grain or item.grain
            mismatches = not _types_compatible(
                _type_family(source_column.data_type), item.canonical_type,
            )
            mismatches = mismatches or item.source_unit != item.canonical_unit
            mismatches = mismatches or item.source_currency != item.canonical_currency
            mismatches = mismatches or item.source_timezone != item.canonical_timezone
            mismatches = mismatches or source_null != canonical_null
            mismatches = mismatches or source_grain != canonical_grain
            if mismatches and not _has_explicit_transformation(item.transformation_version):
                raise ValueError("approved attribute semantic mismatch requires a versioned transformation")
            if (
                (item.source_unit is None) != (item.canonical_unit is None)
                or (item.source_currency is None) != (item.canonical_currency is None)
                or (item.source_timezone is None) != (item.canonical_timezone is None)
            ):
                raise ValueError("approved unit, currency, and timezone mappings must be explicit on both sides")
            if (
                _type_family(source_column.data_type) == CanonicalDataType.UNKNOWN
                or item.canonical_type == CanonicalDataType.UNKNOWN
            ):
                raise ValueError("approved attribute mappings require recognized source and canonical types")
            entity_keys = [
                key for key in approved_entity_keys if key[0] == item.canonical_entity
            ]
            if not entity_keys:
                raise ValueError("approved attribute mapping has no approved canonical entity key")
            if _type_family(item.source_type) == CanonicalDataType.UNKNOWN:
                raise ValueError("approved attribute mapping requires a recognized source type")

        for relationship in self.relationships:
            left = approved_entity_keys.get((relationship.left_entity, relationship.left_key), [])
            right = approved_entity_keys.get((relationship.right_entity, relationship.right_key), [])
            if not left:
                raise ValueError("relationship references an unknown left canonical key")
            if not right:
                raise ValueError("relationship references an unknown right canonical key")
            for left_mapping, left_column in left:
                for right_mapping, right_column in right:
                    left_type = _type_family(left_mapping.source_key_type)
                    right_type = _type_family(right_mapping.source_key_type)
                    if (
                        not _types_compatible(left_type, right_type)
                        and not _types_compatible(right_type, left_type)
                    ):
                        raise ValueError("relationship source key types are incompatible")
                    if (
                        not _types_compatible(
                            left_mapping.canonical_key_type, right_mapping.canonical_key_type,
                        )
                        and not _types_compatible(
                            right_mapping.canonical_key_type, left_mapping.canonical_key_type,
                        )
                    ):
                        raise ValueError("relationship canonical key types are incompatible")
                    if (
                        relationship.referential_integrity == ReferentialIntegrityExpectation.REQUIRED
                        and (left_column.nullable or right_column.nullable)
                    ):
                        raise ValueError("required referential relationship uses nullable source keys")

    def resolve_attribute(self, source_relation: str, source_field: str) -> AttributeMapping | None:
        """Return only one explicitly approved mapping; ambiguous fields abstain."""
        matches = [
            item for item in self.attributes
            if item.source_relation.casefold() == source_relation.casefold()
            and item.source_field.casefold() == source_field.casefold()
        ]
        if len(matches) != 1 or matches[0].status != MappingStatus.APPROVED:
            return None
        return matches[0]

    def require_resolved_attributes(
        self, required: tuple[tuple[str, str], ...] | list[tuple[str, str]]
    ) -> tuple[AttributeMapping, ...]:
        """Prevent dependent metrics/plans from executing with unresolved fields."""
        resolved = tuple(
            self.resolve_attribute(relation, field_name)
            for relation, field_name in required
        )
        if any(item is None for item in resolved):
            raise ValueError("dependent metric uses an unresolved canonical field mapping")
        return tuple(item for item in resolved if item is not None)

    def normalize_timestamp(
        self, source_relation: str, source_field: str, value: datetime, *,
        snapshot: SchemaSnapshot, dataset_fingerprint: str,
    ) -> datetime:
        """Normalize an approved timestamp only after exact dataset/schema validation."""
        self.validate_against(snapshot, dataset_fingerprint=dataset_fingerprint)
        mapping = self.resolve_attribute(source_relation, source_field)
        if mapping is None:
            raise ValueError("timestamp mapping is unresolved or ambiguous")
        if mapping.source_time_role == TimeRole.NONE:
            raise ValueError("canonical target is not a declared time attribute")
        if mapping.source_time_role != mapping.canonical_time_role:
            raise ValueError("event-time and ingestion-time fields are not interchangeable")
        if mapping.source_timezone is None or mapping.canonical_timezone is None:
            raise ValueError("timestamp normalization requires source and canonical timezones")
        if (
            mapping.source_timezone != mapping.canonical_timezone
            and not _has_explicit_transformation(mapping.transformation_version)
        ):
            raise ValueError("timezone conversion requires an explicit versioned transformation")
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("timestamp value must be timezone-aware")
        source_zone = ZoneInfo(mapping.source_timezone)
        canonical_zone = ZoneInfo(mapping.canonical_timezone)
        if value.utcoffset() != value.astimezone(source_zone).utcoffset():
            raise ValueError("timestamp offset does not match the declared source timezone")
        return value.astimezone(canonical_zone)


__all__ = [
    "AttributeMapping",
    "CanonicalDataType",
    "CanonicalMappingDocument",
    "CanonicalRelationship",
    "EntityKeyRole",
    "EntityMapping",
    "MappingCardinality",
    "MappingStatus",
    "ReferentialIntegrityExpectation",
    "TimeRole",
]

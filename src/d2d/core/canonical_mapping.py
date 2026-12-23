"""Versioned canonical mappings bound to exact dataset and schema snapshots."""
from __future__ import annotations

import hashlib
import json
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, model_validator

from d2d.connectors.base import SchemaSnapshot


class MappingStatus(StrEnum):
    APPROVED = "approved"
    UNRESOLVED = "unresolved"
    DEPRECATED = "deprecated"


class MappingCardinality(StrEnum):
    ONE_TO_ONE = "one_to_one"
    ONE_TO_MANY = "one_to_many"
    MANY_TO_ONE = "many_to_one"
    MANY_TO_MANY = "many_to_many"


class EntityMapping(BaseModel):
    """Map one physical source key to a stable canonical entity key."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_relation: str = Field(min_length=1, max_length=512)
    source_key: str = Field(min_length=1, max_length=256)
    canonical_entity: str = Field(pattern=r"^[a-z][a-z0-9_.-]{1,127}$")
    canonical_key: str = Field(pattern=r"^[a-z][a-z0-9_.-]{0,127}$")
    status: MappingStatus = MappingStatus.UNRESOLVED


class AttributeMapping(BaseModel):
    """Map a physical field without guessing incompatible semantics."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_relation: str = Field(min_length=1, max_length=512)
    source_field: str = Field(min_length=1, max_length=256)
    canonical_entity: str = Field(pattern=r"^[a-z][a-z0-9_.-]{1,127}$")
    canonical_attribute: str = Field(pattern=r"^[a-z][a-z0-9_.-]{0,127}$")
    source_type: str = Field(min_length=1, max_length=128)
    canonical_type: str = Field(min_length=1, max_length=128)
    source_unit: str | None = Field(default=None, max_length=64)
    canonical_unit: str | None = Field(default=None, max_length=64)
    source_currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    canonical_currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    source_timezone: str | None = Field(default=None, max_length=64)
    canonical_timezone: str | None = Field(default=None, max_length=64)
    null_semantics: str = Field(min_length=1, max_length=64)
    grain: str = Field(min_length=1, max_length=256)
    transformation_version: str = Field(min_length=1, max_length=64)
    confidence: float = Field(ge=0.0, le=1.0)
    status: MappingStatus = MappingStatus.UNRESOLVED

    @model_validator(mode="after")
    def explicit_semantic_transformation(self) -> AttributeMapping:
        pairs = (
            (self.source_type, self.canonical_type, "data type"),
            (self.source_unit, self.canonical_unit, "unit"),
            (self.source_currency, self.canonical_currency, "currency"),
            (self.source_timezone, self.canonical_timezone, "timezone"),
        )
        for source, canonical, label in pairs:
            if (source is None) != (canonical is None):
                raise ValueError(f"source and canonical {label} must be declared together")
            if source != canonical and self.transformation_version == "identity-v1":
                raise ValueError(f"{label} mismatch requires an explicit transformation version")
        return self


class CanonicalRelationship(BaseModel):
    """Declare canonical key relationships and their expected cardinality."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    relationship_id: str = Field(pattern=r"^[a-z][a-z0-9_.-]{1,127}$")
    left_entity: str = Field(pattern=r"^[a-z][a-z0-9_.-]{1,127}$")
    left_key: str = Field(pattern=r"^[a-z][a-z0-9_.-]{0,127}$")
    right_entity: str = Field(pattern=r"^[a-z][a-z0-9_.-]{1,127}$")
    right_key: str = Field(pattern=r"^[a-z][a-z0-9_.-]{0,127}$")
    cardinality: MappingCardinality

    @model_validator(mode="after")
    def distinct_endpoints(self) -> CanonicalRelationship:
        if (self.left_entity, self.left_key) == (self.right_entity, self.right_key):
            raise ValueError("relationship endpoints must be distinct")
        return self


class CanonicalMappingDocument(BaseModel):
    """Immutable mapping release tied to one dataset and one schema snapshot."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    mapping_id: str = Field(pattern=r"^[a-z][a-z0-9_.-]{1,127}$")
    version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    dataset_id: str = Field(min_length=1, max_length=256)
    dataset_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    schema_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    entities: tuple[EntityMapping, ...] = ()
    attributes: tuple[AttributeMapping, ...] = ()
    relationships: tuple[CanonicalRelationship, ...] = ()

    @model_validator(mode="after")
    def unique_and_consistent_mappings(self) -> CanonicalMappingDocument:
        entity_sources = [(item.source_relation, item.source_key) for item in self.entities]
        if len(entity_sources) != len(set(entity_sources)):
            raise ValueError("source entity keys must have one mapping")
        attribute_sources = [(item.source_relation, item.source_field) for item in self.attributes]
        if len(attribute_sources) != len(set(attribute_sources)):
            raise ValueError("source fields must have one mapping; ambiguous fields stay unresolved")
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
        """Reject replay against any other dataset or schema and validate every endpoint."""
        if dataset_fingerprint != self.dataset_fingerprint:
            raise ValueError("canonical mapping dataset fingerprint is stale")
        if snapshot.fingerprint != self.schema_fingerprint:
            raise ValueError("canonical mapping schema fingerprint is stale")

        relations = {
            f"{table.table.schema}.{table.table.name}": {column.name for column in table.columns}
            for table in snapshot.tables
        }
        for item in self.entities:
            columns = relations.get(item.source_relation)
            if columns is None or item.source_key not in columns:
                raise ValueError("canonical entity mapping references an unknown source key")
        for item in self.attributes:
            columns = relations.get(item.source_relation)
            if columns is None or item.source_field not in columns:
                raise ValueError("canonical attribute mapping references an unknown source field")
            entity_keys = {
                (entity.canonical_entity, entity.canonical_key)
                for entity in self.entities
                if entity.status is MappingStatus.APPROVED
            }
            if item.status is MappingStatus.APPROVED and (
                item.canonical_entity not in {entity for entity, _ in entity_keys}
            ):
                raise ValueError("approved attribute mapping has no approved canonical entity key")
        entity_keys = {
            (item.canonical_entity, item.canonical_key)
            for item in self.entities
            if item.status is MappingStatus.APPROVED
        }
        for relationship in self.relationships:
            if (relationship.left_entity, relationship.left_key) not in entity_keys:
                raise ValueError("relationship references an unknown left canonical key")
            if (relationship.right_entity, relationship.right_key) not in entity_keys:
                raise ValueError("relationship references an unknown right canonical key")

    def resolve_attribute(self, source_relation: str, source_field: str) -> AttributeMapping | None:
        """Return only an explicitly approved mapping; unresolved fields abstain."""
        matches = [
            item for item in self.attributes
            if item.source_relation == source_relation and item.source_field == source_field
        ]
        if len(matches) != 1 or matches[0].status is not MappingStatus.APPROVED:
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


__all__ = [
    "AttributeMapping",
    "CanonicalMappingDocument",
    "CanonicalRelationship",
    "EntityMapping",
    "MappingCardinality",
    "MappingStatus",
]

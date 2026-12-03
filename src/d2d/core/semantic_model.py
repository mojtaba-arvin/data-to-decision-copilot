"""Versioned, deterministic business semantics layered over discovered schemas."""
from __future__ import annotations

import hashlib
import json
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, model_validator

from d2d.connectors.base import SchemaSnapshot


class RelationshipCardinality(StrEnum):
    ONE_TO_ONE = "one_to_one"
    ONE_TO_MANY = "one_to_many"
    MANY_TO_ONE = "many_to_one"
    MANY_TO_MANY = "many_to_many"


class NullBehavior(StrEnum):
    IGNORE = "ignore"
    ZERO = "zero"
    UNKNOWN = "unknown"
    ERROR = "error"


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
        return self


class SemanticDimension(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    dimension_id: str = Field(pattern=r"^[a-z][a-z0-9_.-]{1,127}$")
    names: tuple[SemanticName, ...] = Field(min_length=1)
    description: str = Field(min_length=1, max_length=2000)
    expression: str = Field(min_length=1, max_length=2000)
    synonyms: tuple[str, ...] = ()
    owner: str = Field(min_length=1, max_length=200)


class SemanticRelationship(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    relationship_id: str = Field(pattern=r"^[a-z][a-z0-9_.-]{1,127}$")
    left_relation: str = Field(min_length=1)
    left_key: str = Field(min_length=1)
    right_relation: str = Field(min_length=1)
    right_key: str = Field(min_length=1)
    cardinality: RelationshipCardinality
    approved: bool = False

    @model_validator(mode="after")
    def distinct_endpoints(self) -> SemanticRelationship:
        if (self.left_relation, self.left_key) == (self.right_relation, self.right_key):
            raise ValueError("relationship endpoints must be distinct")
        return self


class SemanticModel(BaseModel):
    """Immutable semantic definition bound to one exact schema snapshot."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    model_id: str = Field(pattern=r"^[a-z][a-z0-9_.-]{1,127}$")
    version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    schema_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    metrics: tuple[SemanticMetric, ...] = ()
    dimensions: tuple[SemanticDimension, ...] = ()
    relationships: tuple[SemanticRelationship, ...] = ()

    @model_validator(mode="after")
    def unique_ids(self) -> SemanticModel:
        for label, values, attr in (
            ("metric", self.metrics, "metric_id"),
            ("dimension", self.dimensions, "dimension_id"),
            ("relationship", self.relationships, "relationship_id"),
        ):
            identifiers = [getattr(item, attr) for item in values]
            if len(identifiers) != len(set(identifiers)):
                raise ValueError(f"{label} identifiers must be unique")
        return self

    @property
    def fingerprint(self) -> str:
        payload = self.model_dump(mode="json", exclude_none=False)
        canonical = json.dumps(
            payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False,
        ).encode("utf-8")
        return hashlib.sha256(canonical).hexdigest()

    def is_compatible_with(self, snapshot: SchemaSnapshot) -> bool:
        """A changed schema invalidates the semantic model; no best-effort reuse."""
        return self.schema_fingerprint == snapshot.fingerprint

    def validate_against(self, snapshot: SchemaSnapshot) -> None:
        """Validate schema binding and every declared relationship endpoint."""
        if not self.is_compatible_with(snapshot):
            raise ValueError("semantic model schema fingerprint is stale")
        relations = {
            f"{table.table.schema}.{table.table.name}": {column.name for column in table.columns}
            for table in snapshot.tables
        }
        for relationship in self.relationships:
            left = relations.get(relationship.left_relation)
            right = relations.get(relationship.right_relation)
            if left is None or right is None:
                raise ValueError(f"semantic relationship references an unknown relation: {relationship.relationship_id}")
            if relationship.left_key not in left or relationship.right_key not in right:
                raise ValueError(f"semantic relationship references an unknown key: {relationship.relationship_id}")

    def resolve_metric(self, term: str, *, locale: str | None = None) -> SemanticMetric | None:
        """Resolve only a unique approved metric; ambiguous terms deliberately abstain."""
        needle = term.strip().casefold()
        if not needle:
            return None
        matches: list[SemanticMetric] = []
        for metric in self.metrics:
            if not metric.approved:
                continue
            localized = [
                name.value.casefold() for name in metric.names
                if locale is None or name.locale.casefold() == locale.casefold()
            ]
            aliases = [alias.casefold() for alias in metric.synonyms]
            if needle in localized or needle in aliases:
                matches.append(metric)
        return matches[0] if len(matches) == 1 else None


__all__ = [
    "NullBehavior",
    "RelationshipCardinality",
    "SemanticDimension",
    "SemanticMetric",
    "SemanticModel",
    "SemanticName",
    "SemanticRelationship",
]

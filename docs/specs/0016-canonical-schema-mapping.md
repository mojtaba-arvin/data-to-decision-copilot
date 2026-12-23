# Spec 0016: canonical entity and schema mapping

## Goal

Extend the existing versioned `SemanticModel` with explicit source-to-canonical entity and attribute mappings. The mapping is descriptive, deterministic, inspectable, and bound to one exact dataset and schema snapshot. It does not add another importer, provider connector, ontology service, or arbitrary transformation runtime.

## Canonical definitions

- `SemanticEntity` gives a stable canonical entity ID, localized names, and a declared row grain.
- `SemanticAttribute` gives a stable canonical attribute ID, canonical data type, unit/currency, IANA timezone, event-time or ingestion-time role, null behavior, and whether the attribute is required.
- Entity and attribute identifiers are project-owned, locale-neutral IDs. Display names and aliases do not replace identifiers.

Canonical definitions must be explicitly approved before an approved source mapping may target them.

## Source mappings

`SemanticEntityMapping` binds a source relation/key and source grain to a canonical entity/key.

`SemanticAttributeMapping` binds a source relation/field and discovered source type to a canonical entity/attribute. It records source unit, currency, timezone, time role, null behavior, grain, confidence, mapping status, and an optional transformation identifier/version.

Mapping status is one of:

- `proposed`: a candidate that has not been approved.
- `unresolved`: insufficient or conflicting semantics; it must not be used.
- `approved`: explicitly reviewed and eligible after snapshot validation.
- `rejected`: explicitly not equivalent.

Confidence is descriptive metadata in the range 0–1. It never approves a mapping automatically. No fuzzy matching or inferred equivalence is performed.

## Validation and replay

A model containing source mappings requires both a stable `source_system_id` and a SHA-256 `dataset_fingerprint`; the existing `schema_fingerprint` remains mandatory. Replay requires the caller to supply the exact dataset fingerprint and a matching schema snapshot. A schema-only match is not sufficient.

Validation checks that source relations and fields exist, declared source types match the discovered schema family, canonical targets exist and are approved, entity keys are non-null, and relationship keys have compatible types. Required referential-integrity expectations additionally require non-null keys. These are schema-level checks: they do not claim that every row satisfies a foreign-key constraint or declared cardinality.

An approved mapping with type, unit, currency, timezone, null-semantics, or grain differences requires an explicit transformation ID and semantic version. Missing source units/currency are not inferred. Event time and ingestion time are distinct roles and cannot be mapped to one another. Timezone conversion requires valid IANA zones, an explicit versioned transformation when zones differ, and an aware input timestamp whose offset agrees with the declared source zone.

Unresolved, ambiguous, stale, or rejected mappings do not resolve. A metric that declares `required_mapping_ids` is unavailable unless every required mapping is approved and validates against the exact dataset/schema snapshot. Arbitrary SQL and executable transformation code are not accepted as mapping definitions.

## Determinism and compatibility

The semantic-model fingerprint includes canonical entities and source mappings. Empty mapping-extension fields and default relationship metadata are omitted from the fingerprint payload so legacy models that do not use this extension retain their previous fingerprint. Changing the semantic-model version or any non-default mapping definition changes the fingerprint.

## Non-goals

- No source import, file discovery, or provider-specific adapter is added.
- No universal enterprise ontology is asserted.
- No automatic mapping approval, fuzzy equivalence, or destructive correction is performed.
- Unit/currency transformation identifiers are recorded but are not executed by this mapping contract.
- Schema validation does not substitute for data-level referential-integrity profiling or domain-quality qualification; those remain separate capabilities.

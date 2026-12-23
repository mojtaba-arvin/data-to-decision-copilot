# Spec 0016: canonical entity and schema mapping

## Goal

Extend the existing `SemanticModel` with explicit, versioned source mappings. The feature must not introduce a second semantic model, importer, connector, or provider-specific adapter.

The model binds canonical business definitions to one source system and exact dataset/schema snapshot. Unknown or ambiguous equivalences remain unresolved; no fuzzy matching or automatic approval is allowed.

## Canonical definitions

A `SemanticEntity` defines stable entity identity and row grain. Its `SemanticAttribute` records canonical type, unit, currency, IANA timezone, event-time or ingestion-time role, null behavior, requiredness, and approval state.

A `SemanticMetric` may declare `required_mapping_ids`. These IDs are the explicit source-field dependencies required before that metric can be resolved or planned.

## Source mappings

An `SemanticEntityMapping` binds a physical relation/key and source grain to a canonical entity/key. It records confidence, review status, and an optional transformation ID/version pair.

A `SemanticAttributeMapping` binds a physical relation/field and discovered source type, unit, currency, timezone, time role, null behavior, and grain to a canonical entity/attribute. It records confidence, review status, and an optional transformation ID/version pair.

Mapping status is explicit: `proposed`, `approved`, `unresolved`, or `rejected`. Confidence is descriptive metadata in the range 0–1; it never approves a mapping automatically. A physical source field with multiple candidate mappings cannot have an approved mapping and resolves to no target.

A `SemanticRelationship` records physical key endpoints, cardinality, referential-integrity expectation, and optional effective period. Effective timestamps must be timezone-aware and ordered. Required referential integrity rejects nullable source keys; cardinality and referential-integrity declarations are contracts, not row-level proof.

## Snapshot binding and semantic validation

Any model containing source mappings must carry a stable `source_system_id` and exact SHA-256 `dataset_fingerprint`; the model also binds to the discovered `schema_fingerprint`. Validation rejects stale snapshots, unknown or ambiguous source fields, source-type drift, unknown canonical targets, unapproved entities/attributes, and incompatible relationship keys.

An approved mapping with type, unit, currency, timezone, null-behavior, or grain differences requires an explicit transformation ID and version. Unknown source units/currencies are not inferred. Event time and ingestion time are distinct and cannot be mapped to one another. Timezone names must be valid IANA zones; conversion requires an explicit versioned mapping and a timezone-aware input whose UTC offset agrees with the declared source zone.

## Resolution and planner enforcement

- `SemanticModel.resolve_attribute` returns a mapping only when exactly one approved source-field mapping exists.
- `SemanticModel.resolve_metric` returns a unique approved metric only when every declared `required_mapping_id` is approved and the exact dataset/schema snapshot validates.
- `RuleBasedSemanticPlanner` optionally accepts the `SemanticModel`, `source_system_id`, and `dataset_fingerprint`. When supplied, it validates the model against the exact snapshot before planning.
- Aggregate plans require the selected physical measure mapping to be approved and listed in the metric's `required_mapping_ids`. Group-by dimensions and projected fields each require one approved mapping. Missing, unresolved, ambiguous, rejected, or stale mappings fail closed before SQL execution.
- Count-only plans have no attribute dependency, so they do not require unrelated field mappings; the supplied model is still checked against the exact source/dataset/schema.

The planner identity includes the semantic-model fingerprint and source/dataset binding so that a mapping change produces a distinct planner artifact identity.

## Transformation boundary

Transformation IDs and versions describe reviewed, versioned semantics; mapping metadata does not execute arbitrary transformation code. The explicit timestamp normalization helper is limited to aware timestamp conversion between declared IANA zones after exact snapshot validation. Unit/currency transformation execution and row-level referential-integrity profiling remain separate capabilities.

## Non-goals

- No second semantic model, importer, or provider-specific adapter.
- No universal enterprise ontology is asserted.
- No fuzzy matching or automatic approval.
- No execution of arbitrary SQL or transformation expressions from mapping metadata.
- No replacement for data-quality profiling, lineage, or external dataset qualification.

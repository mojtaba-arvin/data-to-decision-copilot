# Spec 0016: canonical entity and schema mapping

## Goal

Add a versioned mapping document that connects one source system and immutable dataset/schema snapshot to canonical entity and attribute identifiers. This is a mapping contract around the existing semantic layer and query planner, not a second semantic model, importer, connector, or ontology service.

## Mapping document

`CanonicalMappingDocument` is the release boundary. It carries:

- stable mapping ID and semantic version;
- source-system ID and dataset ID;
- exact SHA-256 dataset and schema fingerprints;
- entity-key mappings, attribute mappings, and canonical relationships.

The document fingerprint is deterministic and includes all mapping definitions and review states.

## Entity and attribute mappings

An `EntityMapping` binds a physical relation/key and discovered source type to a canonical entity/key and canonical type. It records source and canonical grain, key role (`primary`, `alternate`, or `foreign`), confidence, status, and a versioned transformation identifier when a type or grain conversion is required. Primary and alternate entity keys must be non-null; foreign keys may be nullable when the relationship is optional.

An `AttributeMapping` binds a physical relation/field and discovered source type to a canonical entity/attribute and canonical type. It records source and canonical unit, currency, IANA timezone, event-time or ingestion-time role, null semantics, grain, confidence, review status, and transformation version.

Mapping status is explicit: `proposed`, `approved`, `unresolved`, `rejected`, or `deprecated`. Confidence is descriptive metadata in the range 0–1; it never approves a mapping automatically. A physical source field with multiple candidate mappings remains unresolved and does not resolve to an arbitrary target.

## Validation and replay

Validation requires the exact dataset fingerprint and a matching schema snapshot. It rejects missing or ambiguous source fields, source-type drift, unknown canonical types, unapproved entity keys, and incompatible relationship keys.

An approved mapping with type, unit, currency, timezone, null-semantics, or grain differences requires a non-identity transformation version. Unknown source units/currencies are not inferred. Event time and ingestion time are distinct and cannot be mapped to one another. Timezone names must be valid IANA zones; conversion requires an explicit versioned mapping and a timezone-aware input whose UTC offset agrees with the declared source zone.

Entity identity keys must be non-null. Relationship foreign keys may be nullable when the relationship is optional; a required referential-integrity expectation rejects nullable source keys. Relationships declare cardinality and optional effective periods. These checks are schema-level contracts, not proof that all dataset rows satisfy a foreign-key constraint or cardinality.

## Planner integration

The rule-based semantic planner validates the mapping document against the exact dataset/schema snapshot and requires every physical field used by an aggregate or projection to have one approved mapping. Missing, unresolved, ambiguous, stale, or rejected mappings fail closed before SQL execution. Count-only plans with no field dependency do not require unrelated attribute mappings.

## Transformation boundary

Transformation versions are identifiers for reviewed, versioned semantics; the mapping contract does not execute arbitrary transformation code. The explicit timestamp normalization helper is limited to aware timestamp conversion between declared IANA zones after exact snapshot validation. Unit/currency transformation execution and row-level referential-integrity profiling remain separate capabilities.

## Non-goals

- No second semantic model, importer, or provider-specific adapter.
- No universal enterprise ontology is asserted.
- No fuzzy matching or automatic approval.
- No execution of arbitrary SQL or transformation expressions from mapping metadata.
- No replacement for data-quality profiling, lineage, or external dataset qualification.

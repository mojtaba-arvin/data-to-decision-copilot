# Versioned Business Metrics — Contract

**Status:** Implementation contract for D2D-03  
**Issue:** #508  
**Scope:** Deterministic, evidence-bound evaluation of approved metric definitions over one declared source relation.

## 1. Compatibility boundary

The completed SemanticMetric metadata contract remains available for existing planner/query behavior. Governed executable metrics use the separate immutable MetricDefinition contract in SemanticModel.metric_definitions; no legacy string expression is promoted to executable SQL.

A metric is identified by the exact pair metric_id and semantic version. Resolution never silently selects a newer version:

- backward_compatible: the pinned version remains independently resolvable.
- breaking: consumers must explicitly select the new version; supersedes_version is migration metadata, not an automatic upgrade.
- deprecated: resolution is allowed only before deprecated_at; a human-readable deprecation message is required.
- retired: the version is never executable and must carry a deprecation date and message.

The definition also carries an approval state and effective interval. An unapproved, inactive, deprecated, or retired definition cannot execute.

## 2. Typed expression language

A formula is a discriminated, immutable expression tree:

- Canonical field references by attribute ID.
- Finite numeric literals.
- Aggregates: sum, avg, min, max, count, count_distinct, and count_rows.
- Arithmetic: add, subtract, multiply, and divide.
- coalesce for explicit null fallback.

Nested aggregates and arbitrary SQL/text formulas are rejected. Non-aggregated fields must be constant within a result group and must be declared as dimensions. Filters support equality/inequality, ordered comparisons, membership, ranges, and null predicates. Exclusions carry a required reason.

## 3. Source, mapping, and quality prerequisites

Version 1 evaluates one declared source relation belonging to the SemanticModel source system and dataset snapshot. Cross-source joins are intentionally not inferred; they require a separately governed join contract.

An approved definition declares:
- Its canonical entity and source relation.
- The exact approved entity and attribute mapping IDs used by the formula, dimensions, filters, and exclusions.
- At least one required quality rule ID.
- Grain, dimensions, result unit/currency, timezone, and calendar semantics.

Evaluation requires the exact schema and semantic fingerprints, source ID, dataset fingerprint, and an executed, non-truncated Evidence record. The evidence must have bounded rows/bytes and valid query/result digests. The QualityAssessment must be complete, not failing/unknown, and bound to the exact same relation evidence ID, query digest, result digest, row count, byte count, and truncation state. Every metric-required quality rule must have a PASS finding. A warning from a non-required rule may remain visible; a failed or incomplete assessment blocks the metric.

The evaluator never queries a provider, changes source data, or uses raw SQL from the metric definition.

## 4. Grain, filters, units, and time

The definition explicitly declares grain, grouping dimensions, filters, exclusions, null behavior, and division-by-zero behavior. Null handling is one of:
- ignore: omit null aggregate inputs; null arithmetic operands propagate as null.
- zero: substitute zero for null numeric inputs.
- propagate: any null aggregate input makes that aggregate null.
- error: null numeric inputs reject evaluation.

Division by zero is separately configured as null, zero, or error.

The result unit and currency are explicit metadata. Metric evaluation v1 never executes mapping transformations. A mapping that declares a transformation requires a MetricTransformationReference binding the exact mapping ID, transformation ID/version, dataset fingerprint, output Evidence ID/result digest, and a digest of the host-held execution record. The reference is caller-supplied and is not independently verified; any result using one is explicitly marked partial and cannot claim complete lineage or external audit certification. Without the exact reference, evaluation fails closed.

Calendar bucketing supports raw values, day, Monday-start week, ISO week, month, quarter, and year. Non-raw bucketing requires a declared time dimension and IANA timezone. Timestamps must be timezone-aware and are converted to the metric timezone before bucketing; naive timestamps are rejected.

## 5. Resource and determinism contract

Default evaluator bounds are:

| Limit | Default |
|---|---:|
| Rows per relation | 100,000 |
| Evidence bytes | 64,000,000 |
| Result groups | 10,000 |
| Result rows | 10,000 |
| Expression depth | 20 |
| Expression nodes | 100 |
| Filters plus exclusions | 100 |

Any exceeded bound rejects the evaluation; no partial result is returned. Results are deterministically ordered and hashed from canonical JSON.

## 6. Result provenance

Every MetricResult binds:
- Metric ID/version and metric-definition digest.
- Semantic model ID/version/fingerprint.
- Dataset and schema fingerprints.
- Quality assessment digest and required quality rule IDs.
- Source ID/relation and exact evidence ID, query/result digests, captured rows, and output bytes.
- Evaluation timestamp, grain, dimensions, unit/currency, timezone/calendar, aggregate rows, and result digest.

No raw source rows are copied into a result. Only the declared aggregate dimensions and metric values are emitted.

## 7. Acceptance fixtures

Golden tests cover typed formula validation, aggregation, filters/exclusions, grain, null and zero behavior, unit/currency metadata, timezone/calendar boundaries, exact evidence/quality binding, approved mapping prerequisites, deterministic digests, and effective/deprecation windows.

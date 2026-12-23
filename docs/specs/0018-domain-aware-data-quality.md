# Domain-aware data quality and reconciliation

**Status:** implementation in progress for Issue #507.  
**Capability:** D2D-02 — Domain-aware data quality and reconciliation.

## Scope

Provide a deterministic, read-only evaluator for versioned domain quality rules over already captured, bounded Evidence records. The evaluator does not open connectors, generate SQL, mutate source data, perform automatic correction, or decide whether a release or business decision is authorized.

The caller supplies the dataset snapshot fingerprint and the schema and semantic-model fingerprints that were used to capture each relation. The evaluator verifies the source, schema, and semantic-model fingerprints carried by each executed Evidence record. The dataset fingerprint is recorded as a caller-supplied snapshot binding; the evaluator cannot independently attest an external source's snapshot identifier.

## Versioned rule contract

A QualityRuleSet has a stable ID and semantic version. Every rule also has a stable ID and version. The current rule families are:

- Required values / missing values, including optional blank-string handling.
- Unique keys, with null keys left to the separate required-value rule.
- Numeric ranges with inclusive/exclusive bounds and explicit null handling.
- Freshness with a timezone-aware evaluation clock and bounded future skew.
- Referential integrity across explicitly named child and parent key columns.
- Temporal gaps with an expected interval, maximum gap, and optional grouping columns.
- Allowed units with an explicit allowlist and configurable case sensitivity.
- Sum consistency between a declared total and component columns.
- Cross-source reconciliation by explicitly paired key columns and absolute/relative tolerances.

The reconciliation tolerance is:

\[
\max(\text{absolute tolerance},\ \text{relative tolerance}\times\max(|left|,|right|))
\]

A duplicate parent key or duplicate reconciliation key is ambiguous and must not be silently selected. Missing source/relation/column evidence, no captured rows, non-executed evidence, truncated evidence, mismatched source/schema/semantic fingerprints, invalid evidence digests, missing evidence-size metadata, and resource-limit breaches produce UNKNOWN.

## Assessment and finding contract

An immutable QualityAssessment binds:

- Rule-set ID, version, and SHA-256 digest of the complete rule definition.
- UTC evaluation time and the exact configured resource limits.
- Source ID, dataset fingerprint, schema fingerprint, semantic-model fingerprint.
- Evidence ID, query digest, result digest, captured-row count, and truncation state for each relation.
- Machine-readable findings and a deterministic SHA-256 result digest.

Each finding includes rule ID/version, kind, severity, status, issue code, affected business grain, remediation guidance, source IDs, relation and column references, evidence IDs, affected-row count, and a short explanation. It never includes raw row values, row samples, customer names, credentials, or source identifiers beyond the declared source/relation/column references.

Overall status precedence is FAIL, then UNKNOWN, then WARN, then PASS. Complete is false whenever any rule is unknown or the finding limit prevents all rules from running. A known failure remains a failure even if another rule is incomplete.

## Resource bounds

Defaults are deliberately finite and can be tightened by the caller:

| Limit | Default |
|---|---:|
| Rows per relation | 100,000 |
| Total rows per assessment | 500,000 |
| Total captured evidence bytes | 64,000,000 |
| Unique keys / temporal groups | 100,000 |
| Findings | 1,000 |
| Rules per rule set | 500 |
| Sources per assessment | 32 |
| Relations per source | 100 |
| Columns per relation | 500 |

Exceeding a rule/source/relation configuration bound is rejected. Exceeding an evidence-processing bound, including aggregate row/byte limits, yields an incomplete UNKNOWN result rather than a partial pass.

## Safety and non-goals

- Evaluation is read-only; no correction, deletion, or rewriting of source data is attempted.
- Raw values remain in the input Evidence object and are not copied to QualityFinding or QualityAssessment.
- The evaluator does not fetch evidence itself and cannot upgrade a partial query result into a complete dataset assessment.
- A quality assessment is evidence for downstream metric/decision prerequisites; it is not itself a release approval or business decision.
- Provider-specific connectors, hosted workspaces, arbitrary SQL rules, and automatic remediation remain out of scope and require separate design/authorization.

## Verification

Synthetic tests cover each rule family, null/duplicate keys, tolerance handling, freshness and temporal gaps, missing references, cross-source mismatches, truncated/missing evidence, resource bounds, snapshot binding, deterministic digests, and the absence of raw values from findings.

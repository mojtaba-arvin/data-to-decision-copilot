# Contribution and Variance Analysis — Contract

**Status:** Implementation contract for Issue #510  
**Scope:** Deterministic, evidence-bound descriptive decomposition of metric changes across declared segments and comparison windows.

## 1. Inputs and comparability

The analysis consumes four already evaluated `MetricResult` values: baseline total, comparison total, baseline segments, and comparison segments. It does not query a source or reinterpret a metric formula.

All four results must bind the same metric ID/version and definition digest, semantic model ID/version/fingerprint, schema fingerprint, source/relation, grain, unit, currency, timezone, and calendar. Each period's total and segment results must use the same dataset snapshot. Baseline and comparison may use different snapshots.

Total results must each contain exactly one ungrouped numeric value. Segment results must use the same declared metric dimensions, contain unique segment keys, and have a non-null numeric value per segment. Partial lineage, mismatched snapshots, missing values, duplicate keys, and exceeded segment bounds fail closed.

## 2. Additive decomposition

Version 1 is limited to a SUM-like additive metric across a caller-declared set of mutually exclusive and collectively exhaustive segment dimensions. The analysis does not infer that a metric is additive or independently prove that the segments form a partition. Both are mandatory typed caller declarations (`additivity_assumption='sum'` and `partition_assumption='disjoint_exhaustive'`) and remain visible in every result. These declarations are not represented as independently verified facts.

For each segment (s):

`contribution_s = comparison_s - baseline_s`

The total change is:

`total_change = comparison_total - baseline_total`

The unexplained residual is:

`residual = total_change - sum(contribution_s)`

The residual is retained rather than silently distributed across segments. Contributions describe arithmetic association, not causal effect.

## 3. Population changes and missing data

The default population policy requires exact segment-key equality. A changed population is incomparable under that policy and produces an explicit abstained result with no segment drivers or residual claim.

An explicit `zero_fill` policy may be used only when the caller knows that an absent segment means a true zero for that period. Entered and exited segments are represented explicitly, and the result is marked partial. A present segment with a null value is never treated as zero and produces an explicit abstained result.

## 4. Baselines, uncertainty, and limitations

Relative change is emitted only for a strictly positive baseline. Zero or negative baselines produce no relative-change value; the limitation is recorded. Contribution share is omitted when total change is zero.

No statistical confidence interval or causal estimate is produced. The result carries exact metric-definition, semantic/schema, dataset snapshot, and Evidence references for both totals and both segment evaluations.

## 5. Determinism and bounds

Segment count is bounded (default 10,000; maximum 100,000), and serialized output is bounded (default 8 MB; maximum 64 MB). Segment keys are canonically serialized, drivers are deterministically ordered, and the result digest covers all outputs, assumptions, limitations, and Evidence references.

## 6. Acceptance coverage

Tests cover exact decomposition and residuals, population changes and explicit zero-fill, missing values, duplicate keys, partial lineage, schema mismatch, evidence references, and zero/negative baselines.

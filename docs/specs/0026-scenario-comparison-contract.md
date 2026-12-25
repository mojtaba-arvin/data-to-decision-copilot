# Scenario comparison contract

**Status:** Implemented  
**Contract version:** `1.0.0`  
**Schema version:** `1`  
**Canonical comparison implementation:** `src/d2d/core/scenario_comparison.py`  
**Canonical metric-result digest authority:** `src/d2d/core/metric_evaluation.py`  
**Tracking issue:** [#514](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/514)

## Purpose and boundary

Scenario comparison makes a baseline and explicit alternatives comparable using already-evaluated, versioned metric results. It preserves the assumptions, constraints, input values, uncertainty declarations, metric definitions, dataset fingerprints, semantic-model fingerprints, and evidence lineage needed to interpret the comparison.

The contract is deliberately descriptive. It does not execute source queries, evaluate unsupported constraints, infer missing assumptions, optimize, rank, or recommend a scenario. A consumer must not interpret the largest or smallest delta as an automatic decision.

## Versioned input

`ScenarioComparisonRequest` carries `schema_version=1`, a comparison ID, a semantic version, two to twelve scenarios, and up to sixteen sensitivity dimensions.

Each `Scenario` contains:

- a stable scenario ID and semantic version;
- an explicit `baseline` or `alternative` role;
- versioned inputs with a value status of `provided`, `unknown`, or `not_applicable`;
- an origin for every input: user input, source evidence, or derived; evidence references are mandatory for evidence-derived and derived inputs;
- an assumption state of `declared`, `none_declared`, or `not_assessed`; declared assumptions reuse the canonical `DecisionAssumption` contract;
- a constraint state of `assessed`, `none_declared`, or `not_assessed`; each declared constraint explicitly records support and evaluation status;
- metric observations that reference a verified `MetricResult`, select one result row, and declare uncertainty.

Exactly one scenario is the baseline. Scenario IDs, input IDs, assumption IDs, constraint IDs, and metric/dimension keys must be unique.

## Metric and evidence lineage

A metric observation embeds the immutable `MetricResult` and a row index. The evaluator's result digest is recomputed and verified before the observation is accepted. A comparison requires every scenario to provide the same metric ID, metric version, metric-definition digest, and dimension key.

Comparable metrics must also share units, currency, grain, timezone, calendar, dimensions, source schema fingerprint, and semantic-model identity, version, and fingerprint. Dataset and evidence fingerprints may differ between scenarios; those differences remain visible in the comparison output.

The output preserves each side's metric-result digest, stable result fingerprint, dataset fingerprint, and evidence-result digest. This makes the comparison traceable without copying source records or credentials into the contract.

## Assumptions, constraints, and uncertainty

Missing information is not silently converted into a positive assertion:

- `not_assessed` assumptions or constraints make the comparison partial;
- an unsupported constraint must be marked `not_evaluated`, with a rationale;
- a supported but unevaluated constraint is also explicit and makes the comparison partial;
- uncertainty is mandatory for each metric observation and must be `quantified`, `not_quantified`, or `unknown`;
- quantified uncertainty requires a finite lower/upper interval, a method, and a confidence level in `(0, 1]`.

An explicitly reviewed scenario with no assumptions or no constraints uses `none_declared`; an empty list alone is not treated as proof that the topic was reviewed.

## Comparison semantics

For every alternative and every aligned metric/dimension key, the output reports:

- baseline and alternative values;
- absolute delta: `alternative - baseline`;
- relative delta: `(alternative - baseline) / abs(baseline)`;
- an explicit `baseline_zero` state when relative delta is undefined;
- comparability status and both sides' uncertainty declarations;
- both metric-result digests and stable fingerprints, dataset fingerprints, and evidence-result digests.

A missing metric value produces `not_comparable`; partial metric lineage produces `partial`. The overall comparison is partial when assumptions or constraints were not assessed, a constraint is unsupported or unevaluated, metric lineage is partial, or a metric value is missing.

Sensitivity summaries project each requested input dimension against the observed metric values for every scenario. They do not calculate a derivative, infer causality, or choose an optimum.

## Determinism and integrity

The comparison digest is SHA-256 over canonical, sorted JSON. It includes scenario IDs and versions, inputs, assumptions, constraints, uncertainty, metric definitions, result content, evidence lineage, derived deltas, and sensitivity projections.

The stable metric-result fingerprint excludes only the evaluator timestamp and its timestamp-sensitive result digest. The full evaluator result digest remains in the output for audit. Therefore, identical scenario inputs, metric versions, metric content, and lineage produce the same comparison digest even if the same result is evaluated again at a different time.

The output model recomputes and validates its comparison digest. Changing the comparison payload without updating the digest is rejected.

## Resource limits

The executable contract enforces these limits before comparison:

| Resource | Limit |
|---|---:|
| Scenarios per comparison | 12 |
| Inputs per scenario | 64 |
| Assumptions per scenario | 20 |
| Constraints per scenario | 32 |
| Metric observations per scenario | 32 |
| Sensitivity dimensions | 16 |
| Rows per metric result | 2,000 |
| Total metric rows per comparison | 12,000 |
| Total metric output bytes | 8,000,000 |
| Serialized request bytes | 4,000,000 |
| Evidence references per declaration | 32 |

Exceeding a limit fails validation before comparison output is produced.

## Public API

The Python API is:

- `ScenarioComparisonRequest` — versioned input contract;
- `ScenarioComparison` — versioned, digest-validated output contract;
- `compare_scenarios(request)` — deterministic comparison of already-evaluated results;
- `metric_result_digest(result)` and `metric_result_fingerprint(result)` — the canonical helpers owned by `d2d.core.metric_evaluation` and reused by scenario comparison.

The contract is implemented with frozen Pydantic models and rejects unknown fields. It is not a provider connector, query engine, optimizer, or decision policy.

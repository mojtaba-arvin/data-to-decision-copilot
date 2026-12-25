# Business Metric Anomaly Monitoring — Contract

**Status:** Issue #511 implementation contract  
**Scope:** Deterministic, advisory monitoring of governed metric results. This does not monitor model/forecast drift and does not mutate source data.

## 1. Versioned baseline contract

A baseline is immutable and versioned. It binds the exact metric ID/version and definition digest, semantic and schema fingerprints, source/relation, grain, unit/currency, timezone/calendar, baseline dataset snapshot, and baseline Evidence reference.

Version 1 supports:
- **Robust MAD:** a declared center and median absolute deviation (MAD).
- **Seasonal robust MAD:** a distinct center/MAD/sample count for each explicit seasonal bucket.

The baseline carries a historical window, validity interval, minimum sample count, warning/critical robust-score thresholds, and optional absolute lower/upper bounds. A baseline with too few samples, an expired validity interval, an unknown seasonal bucket, or incompatible metric/source metadata cannot produce an anomaly decision.

## 2. Observation and no-decision rules

Each observation selects one row from an immutable `MetricResult` and supplies expected time, deadline, observed time, seasonal bucket (when required), and a separate data-quality status.

The monitor returns an explicit `no_decision` for:
- incompatible metric definition, semantic/schema fingerprint, source, grain, unit, currency, timezone, or calendar;
- incomplete metric lineage or non-passing data quality;
- observations not yet due, missing values, or late data;
- stale, unknown, or insufficient baselines;
- missing or unknown seasonal buckets.

A no-decision does not recover an existing alert. Data-quality findings remain separate from metric anomalies.

## 3. Detection and confidence

For robust MAD, the score is:

`robust_score = abs(observed - center) / (1.4826 * MAD)`

A zero MAD uses an explicit absolute tolerance; it never divides by zero. Absolute lower/upper bounds may independently trigger a critical anomaly. Warning and critical thresholds are versioned with the baseline.

Confidence is an ordinal sample-size label (low/medium/high), not a calibrated probability. No statistical confidence interval or causal interpretation is emitted.

## 4. Alert identity and lifecycle

The alert series key binds metric identity/definition and a canonical hash of the selected dimension values. The alert ID additionally binds baseline ID/version. Raw dimension values and observed metric values are not persisted in the alert store.

Lifecycle states are `open`, `acknowledged`, `suppressed`, and `recovered`. Repeated identical observation result digests are deduplicated. New anomalous snapshots increment the occurrence count and append a history event. A normal observation recovers active alerts. A new baseline version supersedes active alerts tied to the old version. Suppression has an explicit actor, reason, and expiry; after expiry a new anomaly reopens the alert.

Acknowledgement and suppression require a host-supplied actor identity. The library does not authenticate that identity; the host must pass only its verified principal.

## 5. Persistence and audit

`SQLiteMetricAlertStore` persists current alert state and an append-only SHA-256 hash-chained history. UPDATE/DELETE triggers protect history from ordinary SQL mutation; `verify()` detects record or chain tampering. The store has its own schema version and verified backup method. It stores metric/baseline/evidence IDs and digests, not raw metric values or dimension values.

The monitor and store do not write to source systems. They have no scheduler, webhook, paging-provider, or remediation dependency. A host may invoke the manager on its own schedule and separately choose whether to forward redacted events through an existing optional delivery integration.

## 6. Deterministic acceptance coverage

Tests cover robust and seasonal baselines, sample insufficiency, incompatible metadata, missing/late data, data-quality separation, zero MAD, absolute thresholds, repeated-event deduplication, baseline supersession, acknowledgement, suppression expiry, recovery, append-only history, and tamper detection.

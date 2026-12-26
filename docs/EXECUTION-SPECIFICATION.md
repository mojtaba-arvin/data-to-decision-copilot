# Data-to-Decision Copilot — Capability Execution & Architecture Specification

**Status:** Proposed execution baseline, subject to normal Issue/PR governance  
**Last reviewed:** 2026-12-23  
**Product domain:** Governed, evidence-first analytics and decision traceability

## 1. Purpose

This is the canonical product and engineering contract for the next Data-to-Decision Copilot (D2D) capability set. The roadmap, milestones, implementation Issues, public contracts, and acceptance evidence must be derived from this specification.

D2D is a Python-first, embeddable analytics and decision engine. It turns authorized data into bounded, read-only analytical results with explicit semantics, evidence, provenance, uncertainty, and decision traceability. It must not become a generic autonomous agent, an unbounded SQL proxy, a forecasting engine, or a hosted data workspace by implication.

Each capability is classified as existing foundation, extension, or open decision. A roadmap item does not establish that a feature is implemented, production-ready, causally valid, or accepted in a customer environment.

## 2. Users and workflows

Target roles are analysts, data engineers, product engineers embedding the Python Engine/CLI/REST/MCP/host interfaces, and decision owners reviewing evidence and trade-offs. These are intended roles, not claims of customer validation.

Core workflow:
1. Bring authorized local data into a private, governed catalog.
2. Discover schemas and map source-specific fields to canonical entities, dimensions, units, and time semantics.
3. Run structural and domain-aware data quality checks.
4. Define and evaluate versioned business metrics over a declared grain and population.
5. Ask a natural-language question and produce a bounded typed plan, validated read-only query, and execution-derived evidence.
6. Compare periods, segments, and contributions without confusing correlation with causation.
7. Detect anomalies against declared baselines and attach verifiable evidence.
8. Assemble a decision trace containing evidence, assumptions, alternatives, trade-offs, policy versions, and review state.
9. Compare scenarios and export a reproducible report with links to underlying evidence.

## 3. Ownership and boundaries

### D2D owns
- Generic bounded data-source and adapter protocols.
- Canonical schema mapping and versioned semantic metadata.
- General data quality, freshness, reconciliation, and schema-drift reporting.
- Business metric definitions and evaluation semantics.
- Natural-language-to-typed-query planning with deterministic validation and abstention.
- Bounded read-only execution and query result accounting.
- Generic evidence, source provenance, transformation lineage, and verification.
- Contribution/variance analysis and non-causal driver hypotheses.
- Generic anomaly monitoring and alert evidence.
- DecisionTrace contracts and scenario comparison records.
- Generic report/export interfaces.

### D2D does not own
- Domain-specific forecasting models, backtesting, lead-time calibration, or inventory optimization.
- Production scheduling, machine sequencing, warehouse transfer optimization, route planning, supplier selection, or business-specific optimization policies.
- Causal promotion lift, price elasticity, or causal attribution without a separately designed identification strategy and acceptance protocol.
- Autonomous approvals, purchase orders, payments, or mutation of source business systems.
- Authentication provider, user lifecycle, billing, secrets management, or deployment control plane; these remain host responsibilities.
- A hosted multi-user Data Workspace or broad catalog of ready-made ERP/CRM/POS/WMS/MES connectors without a separate approved architecture decision.

### Optional forecasting integration
DFK remains the independent owner of forecasts and forecast-specific metrics. D2D may ingest a versioned forecast artifact as a read-only evidence-bearing dataset and combine it with actuals/business metrics. D2D must not import DFK model code, train models, recalibrate forecasts, or require the DFK runtime. Either product remains independently usable.

## 4. Existing foundation and constraints

Reuse:
- Local CSV/Parquet intake with staged validation, provenance, private-by-default handling, no-overwrite publication, and read-only query verification (#324/#326).
- DuckDB catalog discovery/materialization and bounded read-only SQL execution.
- Versioned semantic metadata, fingerprints, ambiguity handling, and abstention boundary (#250).
- Structural DataSource, QueryPlanner, QueryExecutor, EvidenceStore, TraceStore, and QueryHistoryStore protocols plus conformance testkit.
- Immutable execution-derived Evidence, SQLite evidence journal, DecisionTrace persistence, and hash-chain verification.
- Typed query plans and constrained natural-language grammar/provider boundary.
- Host-owned identity, tenant scope, execution budgets, and current local runtime model.
- Optional PostgreSQL profile with single-owner semantics.

Runtime boundaries remain explicit: default DuckDB + SQLite is single-process; opt-in PostgreSQL remains single-owner against one primary. #451's self-contained software qualification is complete; #276 remains the separate external distributed-topology gate for any multi-replica/active-active claim. No multi-replica/active-active claim is permitted until the applicable #276 evidence passes.

The data-enablement roadmap excludes broad external connectors and hosted workspace from the current Level 1 path. This specification adds a provider-neutral connector contract/evaluation workstream, not blanket authorization for every provider.

## 5. Target architecture

### 5.1 Logical pipeline

Authorized sources → bounded intake adapter → staging/catalog → canonical schema mapping → data quality → semantic metric layer → typed query planning → read-only execution → evidence/provenance → analysis/monitoring → decision trace/scenario → report.

Cross-cutting controls:
- Host-derived principal and tenant identity; caller-provided identifiers cannot elevate scope.
- Read-only capability enforcement at both application and database layers.
- Bounded rows/bytes/time/query complexity and explicit cancellation.
- Immutable evidence and trace identities with content digests.
- Deterministic validation of all model/provider output.
- Explicit abstention when schema, semantics, authorization, or evidence are insufficient.
- Private-by-default handling and retention/deletion policy.

### 5.2 Canonical data model and schema mapping

Define stable canonical concepts without forcing all sources into one physical schema:

| Concept | Required semantics |
|---|---|
| SourceSystem | Source identity, connector type/version, authorization context, trust classification. |
| DatasetSnapshot | Immutable snapshot ID, source revision/fingerprint, schema fingerprint, extraction time, source event-time range. |
| Entity | Canonical entity type and stable source-to-canonical identity mapping. |
| AttributeMapping | Source field, canonical field, type, unit, timezone, null semantics, transformation version, confidence/status. |
| Relationship | Declared join keys, cardinality, referential integrity expectations, effective period. |
| MetricDefinition | Stable metric ID/version, formula or typed expression, grain, unit, dimensions, source requirements, effective dates. |
| QualityFinding | Rule/version, affected scope, severity, count, evidence reference, remediation guidance. |
| EvidenceRecord | Exact query/calculation, source/schema fingerprints, result digest, execution context, verification state. |
| DecisionTrace | Evidence references, claims, assumptions, alternatives, trade-offs, policy/planner versions, review lifecycle. |
| Scenario | Versioned inputs, constraints, assumptions, outputs, sensitivity, comparison lineage. |

Mapping must be explicit and inspectable. A field named quantity is not automatically equivalent to sales units, on-hand inventory, shipped quantity, or forecast demand. Units, currency, timezone, event-time meaning, and entity identity must be resolved or marked unknown.

Quality evaluation consumes already captured, bounded Evidence records. Every assessment binds the exact dataset, schema, semantic-model, rule-set, and evidence digests used; incomplete, truncated, source/schema/semantic-mismatched, or ambiguous evidence must remain unknown rather than being reported as passing. Findings contain counts and evidence references, never copied raw row values. Quality evaluation is read-only and does not auto-correct source data.

### 5.3 Business metric / semantic layer

Each metric definition includes:
- Stable ID, semantic version, display name/description, and owner.
- Formula represented as a constrained typed expression, not arbitrary SQL.
- Grain, dimensions, unit/currency, timezone/calendar, filters, null/zero handling, and exclusions.
- Required source datasets/fields and quality prerequisites.
- Effective dates and compatibility/deprecation behavior.
- Test fixtures and expected results.

Metrics are reproducible against a named dataset snapshot and semantic version. A metric result is invalid if required data quality or mapping prerequisites are unmet.

### 5.4 Evidence and provenance

Evidence preserves source system/dataset snapshot and schema fingerprints; source record identity or privacy-safe bounded reference where policy allows; event and ingestion/extraction times separately; transformation/mapping/metric versions and input digests; query/plan identity, execution limits, row/byte accounting, result digest, timestamp; and verification result with explicit missing/partial provenance.

Field-level lineage extends existing source/schema provenance. Raw records, private manifests, absolute local paths, credentials, and sensitive samples must not be copied into public Issues, CI artifacts, telemetry, or model-provider prompts.

### 5.5 Connector and incremental sync boundary

The provider-neutral v1 contract is defined in [Spec 0028](specs/0028-provider-neutral-incremental-source-contract.md) and implemented by `IncrementalSource`; it composes the existing metadata-only `DataSource` protocol with deterministic source snapshots and bounded async page reads. Define and validate this contract before any provider-specific adapter. The protocol covers:
- Capability declaration and source identity.
- Schema discovery and deterministic snapshots.
- Full/incremental reads, cursor/checkpoint ownership, and replay semantics.
- Pagination, rate limits, bounded retries, timeout/cancellation, and idempotency.
- Schema evolution, deleted/changed records, late events, and correction handling.
- Credential references supplied by the host, never stored in the Engine catalog.
- Read-only authorization, tenant scope, data minimization, and provenance.

No provider connector is assumed to exist. Any production adapter requires a separate ADR identifying user demand, exact provider/API scope, credential custody, permissions, threat model, rate limits, support matrix, tests, and maintenance owner.

## 6. Capability requirements and delivery work

### D2D-01 — Canonical entity and schema mapping
**Class:** Extension; foundational.

Add explicit source-to-canonical mappings for entity IDs, field names/types, relationships, units, currency, timezone, event time, ingestion time, and grain. Version mapping definitions and bind them to dataset/schema fingerprints.

**Acceptance:** deterministic tests cover aliases, conflicting fields, ambiguous identifiers, unit mismatch, timezone conversion, unknown fields, schema drift, and mapping-version replay. Ambiguous mappings remain unresolved rather than guessed.

### D2D-02 — Domain-aware data quality and reconciliation
**Class:** Extension.

Extend structural validation with versioned rules for required/missing values, duplicate keys, numeric ranges, freshness, referential integrity, temporal gaps, allowed units, inconsistent totals, and cross-source reconciliation. Rules are evaluated over already captured Evidence; they do not issue queries, mutate source data, or invoke provider connectors.

The immutable assessment binds dataset, schema, semantic-model, rule-set, and evidence fingerprints plus the evaluated time and resource limits. Findings contain rule/version, severity, status, affected business grain, affected-row count, remediation guidance, source/relation/column references, and evidence IDs; raw values and row samples are not copied into findings. Missing, truncated, source/schema/semantic-mismatched, ambiguous-key, or over-limit evidence returns **unknown**, never a false pass. Cross-source comparisons use explicit key columns and declared absolute/relative tolerances.

**Acceptance:** evaluation is deterministic and bounded by explicit source, relation, column, per-relation and aggregate row/byte, unique-key, and finding limits; results distinguish pass/fail/warn/unknown and report completeness; tests cover all rule families, incomplete and contradictory source data, provenance binding, privacy-safe findings, and deterministic result digests. No automatic destructive correction or release-gate decision is performed.

### D2D-03 — Versioned business metrics / semantic layer
**Class:** Extension to the completed semantic model.

Preserve the legacy SemanticMetric metadata contract and add immutable, approved MetricDefinition versions to SemanticModel.metric_definitions. Definitions use a typed expression tree (field references, finite literals, aggregates, arithmetic, and coalesce), declared grain/dimensions, filters/exclusions, unit/currency, null/zero policy, timezone/calendar, source and quality prerequisites, effective dates, and compatibility/deprecation metadata. Exact metric ID/version resolution is mandatory; no implicit upgrade or arbitrary SQL is allowed.

Version 1 evaluates one declared relation from the semantic model's source system and dataset snapshot. It does not infer cross-source joins or perform implicit unit/currency conversion. Evaluation requires approved entity/attribute mappings, a complete non-failing QualityAssessment, PASS findings for every required quality rule, and exact matching of the quality-bound Evidence ID/query/result digests, row/byte counts, and truncation state. Non-raw calendar buckets convert timezone-aware timestamps to the declared IANA timezone before bucketing.

**Acceptance:** bounded deterministic evaluation supports aggregation, arithmetic, filters/exclusions, grain/dimensions, null/zero behavior, currency/unit metadata, and calendar boundaries. Golden tests cover exact snapshot/mapping/quality/evidence binding, effective/deprecation behavior, and stable result digests. Results carry metric/semantic versions, dataset/schema/quality/evidence digests, and output digest; arbitrary SQL and partial results are rejected. See [the versioned business metrics contract](specs/0019-versioned-business-metrics.md).

### D2D-04 — Provider-neutral connector and incremental-sync contract
**Class:** Architecture/evaluation first; provider adapters require a separate ADR.

Specify source capabilities, snapshot identity, incremental cursor/checkpoint, replay/idempotency, correction/deletion semantics, pagination, rate limits, bounded retries, schema evolution, credential custody, and read-only guarantees. Reuse local file intake; do not add a generic ETL runtime or provider list by default.

**Acceptance:** protocol schema and conformance fixtures define deterministic behavior; failure/replay tests cover cursor loss, duplicate pages, late updates, schema changes, cancellation, and authorization denial. A provider adapter is not approved by this contract alone.

### D2D-05 — Contribution and root-cause analysis
**Class:** Extension.

Add bounded variance decomposition and segment/cohort contribution analysis across comparable periods. Produce ranked drivers with formula, comparison population, evidence references, uncertainty/limitations, and counterfactual status. Correlation and contribution must never be labelled causal effect.

**Acceptance:** tests verify additive decomposition where mathematically valid, residual/unexplained contribution, segment coverage, and missing-data behavior. Causal claims require a separate design and are excluded here.

### D2D-06 — Business anomaly monitoring
**Class:** Extension.

Add versioned baselines, threshold rules, severity, confidence, deduplication, alert history, acknowledgement, suppression, and evidence references. Separate a data-quality alert from a business-metric anomaly and from model/forecast drift.

**Acceptance:** fixtures cover seasonality, baseline changes, missing/late data, repeated events, acknowledgement, recovery, and threshold revisions. Alerts do not mutate source data or trigger autonomous actions.

### D2D-07 — Field-level lineage and evidence expansion
**Class:** Extension to existing evidence foundations.

Link reported metrics and claims to source snapshots, mapped fields, transformations, metric versions, query plan, result digest, and privacy-safe record references. Preserve immutable verification and replay behavior.

**Acceptance:** results trace to exact inputs and transformations; changed mappings or source snapshots invalidate incompatible lineage; redaction does not destroy reproducibility metadata.

### D2D-08 — Decision trace assumptions, alternatives, and review lifecycle
**Class:** Extension to existing DecisionTrace.

Extend trace records to include explicit assumptions, alternatives considered, constraints, trade-offs, confidence/uncertainty, policy/planner versions, approver identity supplied by the host, review status, and conditions requiring re-evaluation. Keep decision planning bounded and policy-gated.

**Acceptance:** immutable traces link each material claim to evidence or mark it as an assumption; replay detects changed evidence/policy versions; host identity is trusted only through established execution context; no autonomous approval or source-system write is introduced.

### D2D-09 — General scenario comparison
**Class:** Extension.

Define a generic scenario envelope with versioned inputs, constraints, assumptions, output metrics, sensitivity dimensions, comparison baseline, and evidence lineage. Domain algorithms remain in the relevant product or adapter.

**Acceptance:** same inputs/version produce reproducible outputs; missing assumptions are explicit; comparisons show trade-offs and uncertainty; scenarios cannot issue transactions or activate business policies.

### D2D-10 — Report and export interfaces
**Class:** Extension.

Provide structured report models and bounded export surfaces for tables, metric summaries, evidence references, decision traces, scenario comparisons, assumptions, and limitations. The implementation contract is defined in [Spec 0027](specs/0027-decision-report-exports.md): schema v1 with deterministic JSON/CSV format v1, digest-bound references, classification-aware projection, conservative text sanitization, and bounded/streamable output. PDF/document export remains excluded pending a separate dependency and privacy decision.

**Acceptance:** exports are deterministic and versioned; links/reference IDs remain valid; sensitive fields are excluded/redacted by policy; large outputs are bounded and streaming behavior is tested. Implementation candidate: PR #547; completion requires exact-head tests and main verification.

### D2D-11 — Evidence-backed natural-language analytics evaluation
**Class:** Extension to existing bounded planner.

Strengthen multilingual question handling, ambiguity resolution, typed query-plan evaluation, metric selection, safe abstention, and answer grounding. Reuse the deterministic grammar and optional provider boundary; model output remains untrusted typed data and never becomes SQL directly.

**Acceptance:** golden evaluation measures exact plan accuracy, safe rejection, evidence completeness, language preservation, and false-answer rate on synthetic fixtures; insufficient or ambiguous questions abstain; deterministic core use requires no provider/API key.

### D2D-12 — Host-bound authorization and governance hardening
**Class:** Extension; P2 cross-cutting security/governance work.

Complete tenant/resource authorization across catalog discovery, dataset snapshots, query execution, caches, evidence/trace journals, exports, and backups. Derive principal and tenant identity only from trusted host execution context and fail closed when it is absent or invalid. Add privacy-safe audit evidence for access decisions and policy versions. Define retention, deletion, redaction, and export lifecycle contracts across persisted surfaces. Secrets remain host-owned; the Engine may receive scoped secret references but never stores secret values.

**Acceptance:** adversarial tests cover forged/missing identity and cross-tenant access across every persisted/execution surface; audit events are verifiable without raw sensitive data; retention/deletion/redaction semantics are versioned and tested; secret-leak checks pass; read-only/resource limits remain enforced. The work must not imply SSO, hosted identity, multi-replica, or active/active support.

**Dependencies:** existing host execution-context and evidence foundations; D2D-01 canonical mapping and D2D-07 lineage. Keep #276 as the external distributed-topology gate; #451's self-contained software qualification is complete and does not replace target-specific physical cross-host evidence. Implementation is tracked in #517.

## 7. Priorities and milestone sequence

1. **Canonical Data & Quality Foundations:** D2D-01, D2D-02.
2. **Semantic Metrics & Governed Analytics:** D2D-03, D2D-11.
3. **Evidence, Monitoring & Decision Workflows:** D2D-05, D2D-06, D2D-07, D2D-08.
4. **Connector Contracts & Interoperability:** D2D-04, conditional on a separate provider ADR before provider-specific implementation.
5. **Scenario & Reporting Interfaces:** D2D-09, D2D-10.
6. **Authorization & Governance Hardening:** D2D-12; P2 cross-cutting security and data-lifecycle qualification.

Dependencies:
- D2D-01 precedes domain-aware quality and metric qualification.
- D2D-02 supplies quality prerequisites for D2D-03 and D2D-11.
- D2D-07 underpins D2D-05, D2D-06, D2D-08, and D2D-10.
- D2D-08 and D2D-09 consume evidence/metric contracts; they do not own domain-specific optimization.
- D2D-04 is independent of local CSV/Parquet support and must not block core Engine improvements.

Existing #234 remains the parent roadmap epic. Existing #136 is the future-release compatibility gate. #276 remains the external distributed-runtime gate; #451's self-contained software qualification is complete but does not authorize multi-replica operation. It is not silently absorbed into this analytics capability roadmap.

## 8. Non-functional requirements

- **Read-only by default:** enforce query and source authorization at both Engine and underlying data-source boundaries.
- **Tenant isolation:** derive tenant/principal identity from trusted host context; test every source, cache, journal, export, and backup boundary.
- **Bounded execution:** row/byte/time limits, cancellation, query complexity limits, and deterministic resource accounting.
- **Evidence integrity:** immutable IDs/digests, chain verification, exact source/schema/metric versions, and explicit partial provenance.
- **Privacy:** private-by-default handling; no raw customer rows, schema samples, credentials, local paths, or secrets in public artifacts or model prompts.
- **Honest analytics:** distinguish correlation, contribution, forecast, scenario, and causation; abstain when evidence is insufficient.
- **Compatibility:** version public contracts; retain the dependency-light Python Engine; optional providers and transports remain lazy/optional.
- **Performance:** measure catalog discovery, mapping, quality evaluation, query planning, execution, evidence persistence, and export independently. Set numeric targets only after representative workloads are benchmarked.
- **Availability:** do not infer multi-replica or active/active readiness from single-process or single-primary PostgreSQL evidence.

## 9. Verification and Definition of Done

A capability is **PLANNED** when specified and tracked, **IMPLEMENTED** when merged code/documentation exist, and **VERIFIED** only when exact-head tests/CI and relevant conformance/security/performance evidence pass.

A task is done only when its contract, failure modes, permissions, and data semantics are documented; unit/property/conformance/regression/integration tests pass; read-only enforcement, tenant isolation, privacy, retention, and bounded-resource behavior are tested where relevant; evidence/provenance links to exact source/schema/metric/code versions; the PR links its governing Issue and exact-head validation; new provider adapters have a separate approved ADR and conformance/security acceptance; and roadmap/specification are updated after material decisions.

## 10. Explicit open decisions

- External source systems with validated user demand and a support owner: **OPEN**.
- Any connector needing write-capable behavior: excluded by default; requires a separate security/architecture decision.
- Canonical entity vocabulary shared across first real consumer domains: **OPEN**; do not invent universal enterprise semantics.
- Numerical performance and freshness targets: **OPEN** pending representative workload measurements.
- Document/PDF export in core package or optional extra: **OPEN** pending dependency/privacy evaluation.
- Optional forecast artifact interchange with DFK: **OPEN**; file-based versioned interchange is sufficient until conformance is accepted.

## 11. Related authoritative records

- docs/data-enablement-roadmap.md
- docs/architecture/decision-log-and-execution-plan.md
- docs/architecture/canonical-contracts.md
- docs/architecture/0003-adapter-contracts-and-conformance.md
- docs/architecture/0001-python-engine-product-architecture.md
- docs/adr/0022-python-first-engine-product.md
- docs/adr/0023-host-boundaries-and-execution-context.md
- docs/adr/0026-postgresql-transactional-fencing.md
- Issues #234, #250, #324, #326, #276, #451, #136, and #517

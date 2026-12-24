> **Capability execution specification:** The canonical architecture, capability inventory, phased delivery plan, and acceptance contract for new governed-analytics work are maintained in [docs/EXECUTION-SPECIFICATION.md](EXECUTION-SPECIFICATION.md). Derive new milestones and Issues from that specification; preserve the current local-intake scope and require a separate ADR before adding provider-specific external connectors.

# Data-to-Decision Copilot Data Enablement Adoption Roadmap

**Decision:** Start with Level 1 local governed intake, not a hosted or multi-user Data Workspace.

## Current status — 2026-12-23

- The Level 1 architecture record (#326) and local CSV/Parquet importer (#324) are complete. The CLI and official Docker image support private-by-default, explicit local ingest with staged validation, provenance, no-overwrite publication, and read-only query verification (PRs #329–#331).
- The semantic model and evidence boundary in #250 is complete. A technically importable catalog remains distinct from semantically qualified business meaning.
- Host-owned identity and single-process tenant partitioning are complete in #252/#236. Browser session/MCP identity issues #237/#238 were closed as host-boundary decisions; they do not imply that the Engine core is an identity provider.
- The opt-in PostgreSQL profile now includes commit-time fenced relational writes, PostgreSQL-native paired journal rotation, and PostgreSQL backup/restore with authority-epoch recovery. It remains single-owner against one PostgreSQL primary; the default DuckDB + SQLite tenant runtime remains single-process.
- #276/#451 remain the separate cross-host/standby/failover qualification gate. Multi-replica/active-active is not supported. No hosted workspace or additional connectors are authorized by this roadmap.

## Capability execution reconciliation — 2026-12-23

The canonical capability architecture is [docs/EXECUTION-SPECIFICATION.md](EXECUTION-SPECIFICATION.md), introduced in [PR #505](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/505) and extended for authorization/governance in [PR #519](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/519). The following Issues reflect the live backlog and verified implementation state; an open Issue or PR is not treated as complete until its merge and exact-main validation are verified:

- **Milestone #2 — Canonical Data & Quality Foundations:** [#506 canonical schema mapping](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/506) is complete in merged [PR #522](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/522); [#507 domain-aware data quality](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/507) is complete in merged [PR #507](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/507). Both passed exact-main CI and Docker acceptance.
- **Milestone #3 — Semantic Metrics & Governed Analytics:** [#508 versioned business metrics](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/508) is complete in merged [PR #524](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/524). [#516 natural-language analytics evaluation](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/516) is active; [PR #525](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/525) adds safe-abstention/false-answer metrics and has green CI, but remains open because the Auto-merge action did not succeed.
- **Milestone #4 — Evidence, Monitoring & Decision Workflows:** [#512 field-level provenance](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/512) is implemented in [PR #526](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/526). Exact-head Linux CI (1,183 passed, 54 skipped, 4 subtests), offline bundle, Docker upgrade/rollback, and commit governance all passed; the PR remains open because Auto-merge returned UNKNOWN. [#510 contribution analysis](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/510), [#511 business anomaly monitoring](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/511), and [#513 decision review lifecycle](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/513) remain queued behind their evidence/provenance prerequisites.
- **Milestone #5 — Connector Contracts & Interoperability:** [#509 provider-neutral incremental connector contract](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/509). This is protocol/conformance work only; it does **not** authorize a provider-specific adapter, external database importer, broad ETL runtime, or hosted workspace. Those still require a separate ADR, validated demand, and security review.
- **Milestone #6 — Scenario & Reporting Interfaces:** [#514 scenario comparison](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/514), [#515 evidence-backed reporting](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/515).
- **Milestone #7 — Authorization & Governance Hardening:** [#517 tenant/resource authorization, audit, retention and secret-boundary hardening](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/517).

Existing Milestone #1 — M1 Single-Tenant Operational Readiness — is preserved. The closed #236/#252 work establishes the existing host-context and single-process tenant foundations; #517 is additional cross-surface hardening, not a new identity provider or a claim of production multi-tenancy. #276/#451 remain independent distributed-topology qualification gates.



## Architecture decisions

- Reuse `FileDataSource`, DuckDB catalog materialization, the read-only Engine/query executor, safe atomic publication pattern, evidence/trace journals, and Docker volume model.
- First supported user import remains explicit local CSV/Parquet through the CLI and official Docker image. No browser upload, Excel, remote URL importer, external DB connector, hosted storage, or cloud dependency is included in this slice.
- Require explicit user authorization attestation and private-by-default handling. Raw rows, schema samples, private manifests, absolute paths, and credentials must not be sent to GitHub, CI, telemetry, or providers.
- Import into a fresh staging catalog, validate read-only, calculate provenance, then atomically publish without overwriting an existing destination.
- A technically importable catalog is not semantically qualified. Schema discovery, business definitions, query evidence, and decision claims remain distinct.
- Authentication, browser sessions, tenant provisioning, and MCP caller identity remain host responsibilities.
- Do not overstate the current single-process tenant runtime. The optional PostgreSQL profile remains single-owner; cross-host multi-replica fencing and failover remain separate in [#276](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/276) and [#451](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/451).
- Broader connectors or a Data Workspace require a separate ADR backed by user demand and threat-model review.

## Ordered roadmap

1. **Architecture record — complete:** [Issue #326](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/326) ratified the Level 1 decision.
2. **Local governed intake — complete:** [Issue #324](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/324) delivered the CLI and no-Git Docker import path, exact snapshot hashes, private provenance sidecar, no-overwrite publication, and read-only query verification (PRs #329–#331).
3. **Semantic/evidence boundary — complete for the accepted model:** [Issue #250](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/250) delivered versioned semantic metadata, fingerprints, ambiguity/abstention behavior, and golden coverage. Imported catalogs still require domain-specific qualification.
4. **Security and deployment maturity:** [#236](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/236) tenant partitioning and [#252](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/252) host-owned identity contracts are complete. [#237](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/237) and [#238](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/238) were closed as host-responsibility boundaries. [#276](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/276)/[#451](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/451) remain the external distributed-runtime qualification gate.
5. **Future expansion:** evaluate additional connectors or a Level 2 workspace only through a separate ADR and explicit demand.

## Acceptance boundary

A local user can create a private, queryable DuckDB catalog from authorized CSV/Parquet files using the CLI or official Docker image. This does not establish semantic correctness, representative data, hosted multi-user readiness, or decision quality.


## Execution status — 2026-12-24

### Completed foundations
- **#506 — Canonical schema mapping:** complete in merged PR #522; exact-main CI and Docker acceptance passed.
- **#507 — Domain-aware data quality:** complete in merged PR #507; exact-main CI and Docker acceptance passed.
- **#508 — Versioned business metrics:** complete in merged PR #524.
- **#512 — Field-level lineage:** complete in merged PR #526 as `59d62e660398f58a70b00bd9c07b18c70a672758`. Issue #512 is closed after main verification. The lineage contract records source fields, transformation references, dataset/schema identity, Evidence/result digests, and explicit partial-lineage state. The superseded original branch is retained by the annotated archive tag `archive/issue-512-field-level-lineage-4dedd59` pending Gateway ref cleanup.

### Active implementation
- **#517 — Authorization and governance:** PR #527 adds an append-only, hash-chained authorization audit journal, records allow/deny decisions from trusted host execution context, binds tenant runtime metrics to authorized context, and removes host-wide process measurements from tenant-facing metrics. The initial PR is still undergoing exact-head CI and Docker acceptance; do not close #517 from this slice alone.
- **#516 — Evidence-backed natural-language analytics evaluation:** PR #525 is merged. It adds typed-plan exactness, safe abstention, false-rejection, incorrect-plan, and false-answer metrics. #516 remains open because execution-time Evidence completeness and language preservation are not yet measured; follow-on #528 tracks those criteria.
- **#529 — Resource-level tenant isolation:** child work under #517 covers catalog/snapshot/query/cache/Evidence/trace/history/export/backup authorization and adversarial cross-tenant tests.
- **#530 — Retention and privacy lifecycle:** child work under #517 covers versioned retention/deletion/redaction/export/backup semantics and secret-leak checks.

### Ordered remaining roadmap
1. Complete #517's initial authorization-audit PR #527, then finish #529 and #530 before claiming the governance boundary is complete.
2. Complete #516 and #528 with deterministic offline golden evaluation and execution-derived Evidence checks.
3. Implement #510 variance/contributor decomposition and #511 governed metric anomaly monitoring on the completed metric and lineage foundations.
4. Implement #513 assumptions, alternatives, uncertainty, and host-owned review lifecycle; preserve immutable DecisionTrace identity and replay.
5. Implement #514 bounded scenario comparison after metric, lineage, and decision-trace foundations.
6. Implement #515 deterministic, redacted JSON/CSV decision reports after scenario and trace contracts.
7. Complete #509 as a provider-neutral, read-only incremental-source protocol and conformance contract only. No provider-specific connector is authorized without a separate ADR, validated demand, exact permission scope, credential custody, and support owner.

### Explicitly external or conditional gates
- #136 remains an ongoing release-to-release schema compatibility gate; no later stable release cycle is claimed.
- #276/#451 remain the external distributed-runtime/failover qualification gate. The supported runtime remains embedded DuckDB + SQLite by default and the optional single-owner PostgreSQL profile; do not claim multi-replica or active/active readiness.
- #234 remains the parent maturity epic and must stay open while its release and distributed-runtime gates remain open.


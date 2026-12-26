> **Capability execution specification:** The canonical architecture, capability inventory, phased delivery plan, and acceptance contract for new governed-analytics work are maintained in [docs/EXECUTION-SPECIFICATION.md](EXECUTION-SPECIFICATION.md). Derive new milestones and Issues from that specification; preserve the current local-intake scope and require a separate ADR before adding provider-specific external connectors.

# Data-to-Decision Copilot Data Enablement Adoption Roadmap

**Decision:** Start with Level 1 local governed intake, not a hosted or multi-user Data Workspace.

## Current status — 2026-12-23

- The Level 1 architecture record (#326) and local CSV/Parquet importer (#324) are complete. The CLI and official Docker image support private-by-default, explicit local ingest with staged validation, provenance, no-overwrite publication, and read-only query verification (PRs #329–#331).
- The semantic model and evidence boundary in #250 is complete. A technically importable catalog remains distinct from semantically qualified business meaning.
- Host-owned identity and single-process tenant partitioning are complete in #252/#236. Browser session/MCP identity issues #237/#238 were closed as host-boundary decisions; they do not imply that the Engine core is an identity provider.
- The opt-in PostgreSQL profile now includes commit-time fenced relational writes, PostgreSQL-native paired journal rotation, and PostgreSQL backup/restore with authority-epoch recovery. It remains single-owner against one PostgreSQL primary; the default DuckDB + SQLite tenant runtime remains single-process.
- #451 is complete in merged PR #551: automated self-contained PostgreSQL 17 primary/standby and isolated-client network-namespace qualification passed. It does not claim physical cross-host or managed-service failover. #276 remains the separate capability-specific gate for any multi-replica/active-active support, which remains disabled. No hosted workspace or additional connectors are authorized by this roadmap.

## Capability execution reconciliation — 2026-12-26

The canonical capability architecture is [docs/EXECUTION-SPECIFICATION.md](EXECUTION-SPECIFICATION.md), introduced in [PR #505](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/505) and extended for authorization/governance in [PR #519](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/519). The following Issues reflect the live backlog and verified implementation state; an open Issue or PR is not treated as complete until its merge and exact-main validation are verified:

- **Milestone #2 — Canonical Data & Quality Foundations:** [#506 canonical schema mapping](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/506) is complete in merged [PR #522](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/522); [#507 domain-aware data quality](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/507) is complete in merged [PR #507](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/507). Both passed exact-main CI and Docker acceptance.
- **Milestone #3 — Semantic Metrics & Governed Analytics:** [#508 versioned business metrics](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/508) is complete in merged [PR #524](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/524). [#516 natural-language analytics evaluation](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/516) is completed by [PR #525](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/525) (typed-plan/safe-abstention metrics), [PR #535](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/535) (execution Evidence and bilingual response evaluation), [PR #538](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/538) (insufficient-evidence abstention case), and [PR #539](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/539) (versioned offline golden corpus). The corpus is synthetic and deterministic; it is not a representative customer benchmark.
- **Milestone #4 — Evidence, Monitoring & Decision Workflows:** [#512 field-level provenance](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/512) is complete in merged [PR #526](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/526). [#510 contribution analysis](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/510) is complete in merged [PR #540](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/540). [#511 business anomaly monitoring](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/511) is complete in merged [PR #542](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/542). [#513 decision review lifecycle](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/513) is complete in merged [PR #545](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/545).
- **Milestone #5 — Connector Contracts & Interoperability:** [#509 provider-neutral incremental source contract](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/509) is complete in merged [PR #549](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/549), exact-main validated on `71412c7f3f31f0019071ea1b28808cd0113baf72`. Spec 0028 defines the read-only, tenant-scoped provider-neutral protocol and conformance testkit. This does **not** authorize a provider-specific adapter, external database importer, broad ETL runtime, or hosted workspace; those still require a separate ADR, validated demand, and security review.
- **Milestone #6 — Scenario & Reporting Interfaces:** [#514 scenario comparison](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/514) is complete in merged [PR #546](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/546). [#515 evidence-backed reporting](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/515) is complete in merged [PR #547](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/547), with exact-head CI/Docker acceptance and exact-main Task-v1 verification passed at `5eaf8a84e554b9012b96d179e6188f8565d8245c`.
- **Milestone #7 — Authorization & Governance Hardening:** [#517 tenant/resource authorization, audit, retention and secret-boundary hardening](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/517) is complete through merged PRs [#527](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/527), [#533](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/533), and [#534](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/534); Issues #517, #529, and #530 are closed after verification.

Existing Milestone #1 — M1 Single-Tenant Operational Readiness — is preserved. The closed #236/#252 work establishes the existing host-context and single-process tenant foundations; #517 is additional cross-surface hardening, not a new identity provider or a claim of production multi-tenancy. #451's self-contained software qualification is complete; #276 remains the independent distributed-topology capability gate.



## Architecture decisions

- Reuse `FileDataSource`, DuckDB catalog materialization, the read-only Engine/query executor, safe atomic publication pattern, evidence/trace journals, and Docker volume model.
- First supported user import remains explicit local CSV/Parquet through the CLI and official Docker image. No browser upload, Excel, remote URL importer, external DB connector, hosted storage, or cloud dependency is included in this slice.
- Require explicit user authorization attestation and private-by-default handling. Raw rows, schema samples, private manifests, absolute paths, and credentials must not be sent to GitHub, CI, telemetry, or providers.
- Import into a fresh staging catalog, validate read-only, calculate provenance, then atomically publish without overwriting an existing destination.
- A technically importable catalog is not semantically qualified. Schema discovery, business definitions, query evidence, and decision claims remain distinct.
- Authentication, browser sessions, tenant provisioning, and MCP caller identity remain host responsibilities.
- Do not overstate the current single-process tenant runtime. The optional PostgreSQL profile remains single-owner. #451's self-contained software qualification is complete; physical cross-host/managed-service qualification and any multi-replica/active-active support remain gated by [#276](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/276).
- Broader connectors or a Data Workspace require a separate ADR backed by user demand and threat-model review.

## Ordered roadmap

1. **Architecture record — complete:** [Issue #326](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/326) ratified the Level 1 decision.
2. **Local governed intake — complete:** [Issue #324](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/324) delivered the CLI and no-Git Docker import path, exact snapshot hashes, private provenance sidecar, no-overwrite publication, and read-only query verification (PRs #329–#331).
3. **Semantic/evidence boundary — complete for the accepted model:** [Issue #250](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/250) delivered versioned semantic metadata, fingerprints, ambiguity/abstention behavior, and golden coverage. Imported catalogs still require domain-specific qualification.
4. **Security and deployment maturity:** [#236](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/236) tenant partitioning and [#252](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/252) host-owned identity contracts are complete. [#237](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/237) and [#238](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/238) were closed as host-responsibility boundaries. [#276](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/276) remains the external distributed-runtime qualification gate; #451's self-contained software qualification is complete and does not prove physical cross-host/managed-service failover.
5. **Future expansion:** evaluate additional connectors or a Level 2 workspace only through a separate ADR and explicit demand.

## Acceptance boundary

A local user can create a private, queryable DuckDB catalog from authorized CSV/Parquet files using the CLI or official Docker image. This does not establish semantic correctness, representative data, hosted multi-user readiness, or decision quality.


## Execution status — 2026-12-25

### Completed foundations
- **#506 — Canonical schema mapping:** complete in merged PR #522; exact-main CI and Docker acceptance passed.
- **#507 — Domain-aware data quality:** complete in merged PR #507; exact-main CI and Docker acceptance passed.
- **#508 — Versioned business metrics:** complete in merged PR #524.
- **#512 — Field-level lineage:** complete in merged PR #526; Issue #512 is closed after main verification. The lineage contract records source fields, transformation references, dataset/schema identity, Evidence/result digests, and explicit partial-lineage state. Its superseded source branch remains preserved as annotated archive tag `archive/issue-512-field-level-lineage-4dedd59`; the tag is historical provenance, not an active branch.
- **#517 / #529 / #530 — Authorization, resource isolation, and privacy lifecycle:** complete through merged PRs #527, #533, and #534. The append-only authorization audit, host-derived tenant scope, resource-surface isolation, retention/redaction boundaries, and secret-boundary checks are covered by the merged work and exact-head validation.
- **#516 / #528 — Evidence-backed natural-language analytics evaluation:** complete through merged PRs #525, #535, #538, and #539. The versioned synthetic offline corpus records expected typed plans, required Evidence fields, bilingual response expectations, and unsupported/ambiguous/insufficient-evidence abstention cases. Exact-plan accuracy, safe-abstention rate, false-answer rate, Evidence completeness/verification, and response-language preservation are asserted. PR #539 exact-head Linux validation passed with 1,205 tests passed, 54 skipped, and 4 subtests; offline bundle and Docker acceptance also passed. The corpus is synthetic and is not a representative customer benchmark.

### Completed P1 implementation
- **#510 — Variance/contribution analysis:** complete in merged PR #540; contribution remains distinct from causation and reports residuals, incomparable populations, and uncertainty.
- **#511 — Business metric anomaly monitoring:** complete in merged PR #542; monitoring remains advisory/read-only with explicit no-decision states for unknown baselines.
- **#513 — Decision assumptions and review lifecycle:** complete in merged PR #545; review identity remains host-owned, with no autonomous approval or source-system write.

### Ordered remaining roadmap

No currently executable implementation task remains for the supported local-intake and single-owner PostgreSQL profiles. The remaining items are ongoing release compatibility (#136) and the opt-in multi-replica capability gate (#276); neither widens the current support boundary without its required evidence.

### Explicitly external or conditional gates
- **#136** remains an ongoing release-to-release schema compatibility gate; its next-release fixture cycle must follow a future supported stable release and is not a circular prerequisite for the already-published v0.1.0 baseline.
- **#451** is complete in merged PR #551. Its automated self-contained CI uses PostgreSQL 17 primary/standby containers and two isolated client network namespaces; it proves software-level partition, stale-owner rejection, streaming replication, and standby promotion for the tested topology. It does not prove physical cross-host routing or a managed-service failover controller. The optional external two-runner workflow remains deployment-specific and is not a blocker for the current single-owner profile.
- **#276** remains the capability-specific multi-replica gate. The supported runtime remains embedded DuckDB + SQLite by default and the optional single-owner PostgreSQL profile; do not claim multi-replica or active/active readiness until every mutation family, recovery path, and exact-image topology is qualified.
- **#234** remains the parent maturity epic and must stay open while its release and distributed-runtime gates remain open.


## Execution status — 2026-12-26

- **#515 — Evidence-backed reporting:** complete in merged PR #547. Exact PR-head CI passed (1,261 passed, 54 skipped, 4 subtests); Docker local-install acceptance passed; exact-main CI, Docker acceptance, GHCR publication, and Task-v1 test passed on main SHA `5eaf8a84e554b9012b96d179e6188f8565d8245c`. The merged branch was automatically deleted and the branch inventory now contains only `main`.
- **#509 — Provider-neutral incremental source contract:** complete in merged PR #549; exact-main CI, Docker acceptance, and Task-v1 validation passed on `71412c7f3f31f0019071ea1b28808cd0113baf72` (1,268 passed, 54 skipped, 4 subtests). Spec 0028 defines the read-only, tenant-scoped protocol; no provider-specific connector is included or authorized.
- **#451 — PostgreSQL HA software qualification:** complete in merged PR #551. Exact-head self-contained HA workflow passed (partition/stale-owner rejection, streaming replication, standby promotion, former-primary read-only fencing); PostgreSQL fencing workflow passed 67 integration tests, the 304-second six-process lease-renewal soak, restart proof, and independent-process fencing proof. Docker acceptance and exact-head CI also passed. Physical cross-host/managed-service qualification remains optional and deployment-specific.
- **#136 — Release compatibility:** current main passed the prior stable-release schema fixture gate (v0.1.0, including paired backup/restore and query-history backup/restore); the issue remains open for every future stable release.

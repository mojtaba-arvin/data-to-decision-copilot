> **Capability execution specification:** The canonical architecture, capability inventory, phased delivery plan, and acceptance contract for new governed-analytics work are maintained in [docs/EXECUTION-SPECIFICATION.md](EXECUTION-SPECIFICATION.md). Derive new milestones and Issues from that specification; preserve the current local-intake scope and require a separate ADR before adding provider-specific external connectors.

# Data-to-Decision Copilot Data Enablement Adoption Roadmap

**Decision:** Start with Level 1 local governed intake, not a hosted or multi-user Data Workspace.

## Current status — 2026-12-23

- The Level 1 architecture record (#326) and local CSV/Parquet importer (#324) are complete. The CLI and official Docker image support private-by-default, explicit local ingest with staged validation, provenance, no-overwrite publication, and read-only query verification (PRs #329–#331).
- The semantic model and evidence boundary in #250 is complete. A technically importable catalog remains distinct from semantically qualified business meaning.
- Host-owned identity and single-process tenant partitioning are complete in #252/#236. Browser session/MCP identity issues #237/#238 were closed as host-boundary decisions; they do not imply that the Engine core is an identity provider.
- The opt-in PostgreSQL profile now includes commit-time fenced relational writes, PostgreSQL-native paired journal rotation, and PostgreSQL backup/restore with authority-epoch recovery. It remains single-owner against one PostgreSQL primary; the default DuckDB + SQLite tenant runtime remains single-process.
- #276/#451 remain the separate cross-host/standby/failover qualification gate. Multi-replica/active-active is not supported. No hosted workspace or additional connectors are authorized by this roadmap.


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

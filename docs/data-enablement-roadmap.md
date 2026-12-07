# Data-to-Decision Copilot Data Enablement Adoption Roadmap

**Decision:** Start with Level 1 local governed intake, not a hosted or multi-user Data Workspace.

## Architecture decisions

- Reuse `FileDataSource`, DuckDB catalog materialization, the read-only Engine/query executor, safe atomic publication pattern, evidence/trace journals, and Docker volume model.
- First supported user import remains explicit local CSV/Parquet through the CLI and official Docker image. No browser upload, Excel, remote URL importer, external DB connector, hosted storage, or cloud dependency is included in this slice.
- Require explicit user authorization attestation and private-by-default handling. Raw rows, schema samples, private manifests, absolute paths, and credentials must not be sent to GitHub, CI, telemetry, or providers.
- Import into a fresh staging catalog, validate read-only, calculate provenance, then atomically publish without overwriting an existing destination.
- A technically importable catalog is not semantically qualified. Schema discovery, business definitions, query evidence, and decision claims remain distinct.
- Authentication, browser sessions, tenant provisioning, and MCP caller identity remain host responsibilities.
- Do not overstate the current single-process tenant runtime. Multi-replica fencing remains separate in [#276](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/276).
- Broader connectors or a Data Workspace require a separate ADR backed by user demand and threat-model review.

## Ordered roadmap

1. **Architecture record:** this document and [Issue #326](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/326) record the Level 1 decision.
2. **Local governed intake:** implement [Issue #324](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/324), reusing the current parser and providing CLI plus no-Git Docker import.
3. **Semantic/evidence boundary:** verify catalog provenance, bounded read-only querying, and evidence linkage to exact catalog/schema/resource identities; abstain on ambiguous business meaning.
4. **Security and deployment maturity:** continue [#236](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/236), [#237](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/237), [#238](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/238), and [#276](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/276) as separate identity, tenancy, and distributed-runtime gates.
5. **Future expansion:** evaluate additional connectors or a Level 2 workspace only through a separate ADR and explicit demand.

## Acceptance boundary

A local user can create a private, queryable DuckDB catalog from authorized CSV/Parquet files using the CLI or official Docker image. This does not establish semantic correctness, representative data, hosted multi-user readiness, or decision quality.

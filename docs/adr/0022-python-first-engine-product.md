# ADR 0022: Python-first embeddable Engine product

- **Status:** Accepted for staged implementation
- **Date:** 2026-12-03
- **Tracking:** #261; implementation #248, #249, #250

## Context

The repository already ships a useful Python application with CLI, REST, MCP, browser UI and Docker reference deployment. The long-term open-source product should be reusable from Python applications rather than requiring adopters to run the bundled application stack. Rewriting the current implementation or splitting it into services before stable contracts exist would add migration and release risk.

## Decision

The product center is a Python-first, embeddable, evidence-first analytics and decision Engine. Keep one repository and one primary PyPI distribution initially. Create explicit internal package boundaries and optional dependency groups; split adapters into separate distributions only when their dependency footprint, ownership or release cadence justifies it.

The Engine owns domain contracts, orchestration, bounded planning/execution, evidence, decision policy and traceability. CLI, REST, MCP, browser UI and Docker remain optional host/reference integrations and must consume the supported public API as it stabilizes.

The current 0.0.1 alpha remains the shipped baseline. DuckDB is its supported catalog backend. PostgreSQL is deferred until adapter contracts, transaction semantics and conformance tests are stable. Do not promise PostgreSQL support through documentation or examples before implementation and tests exist.

Business analytics belongs in modular domain capabilities, not a monolithic agent: first semantic metrics/KPIs, dimensions, comparisons and contribution analysis; next anomaly detection and evidence-backed root-cause hypotheses; later forecasting and recommendations. Every output must carry provenance and uncertainty. Correlation is not causal proof. Unsupported claims must abstain.

## Consequences

- Keep the default install small; integrations and optional providers must be lazy/optional.
- Do not create microservices, mandatory hosted services or separate packages prematurely.
- Preserve current interfaces through compatibility shims during migration.
- A clean Python consumer must eventually query, retrieve evidence and verify a trace without Docker, REST, MCP, UI or private imports.
- Public API and adapter stability are future milestones, not claims about version 0.0.1.

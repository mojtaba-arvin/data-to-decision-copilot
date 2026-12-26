# Architecture decision log and execution plan

- **Ratification snapshot:** 2026-12-03
- **Last reconciled:** 2026-12-23
- **Status:** Historical architecture ratification record; current capability scope and execution status are governed by [docs/EXECUTION-SPECIFICATION.md](../EXECUTION-SPECIFICATION.md) and [docs/data-enablement-roadmap.md](../data-enablement-roadmap.md)
- **Tracking issue:** #261
- **Architecture RFC:** PR #247
- **Canonical decisions:** ADR 0022 and ADR 0023

This document consolidates the decisions and rationale from the architecture planning conversation into a maintained project record. It is not a verbatim chat transcript. The repository's ADRs and linked Issues are the source of truth for implementation and acceptance.

## Product and packaging decisions

1. Python-first, embeddable, evidence-first Engine is the product center.
2. Keep one repository and one primary PyPI distribution initially. Modularize inside the package and use optional extras; do not split into microservices or multiple packages before boundaries are proven.
3. Keep the public facade and versioned contracts stable; internal implementation modules remain private.
4. The default install must not require FastAPI, Ollama SDKs, MCP transport, browser UI, Docker or hosted services.
5. The 0.0.2 alpha baseline was DuckDB-backed. Structural adapter protocols and conformance tests are published. The public Engine facade remains DuckDB-oriented; the current source tree additionally contains an opt-in PostgreSQL-backed tenant runtime profile, which is a separate host composition and does not imply a general third-party adapter/plugin system.
6. Docker Compose remains a reference host/deployment and end-to-end integration fixture, not a requirement for library use.

## Package responsibilities

### In the Engine package

- Public facade, configuration, lifecycle and typed requests/results/errors.
- Domain contracts and versioned serialization envelopes.
- Orchestration and bounded planning, validation, compilation and execution.
- Data-source, planner, executor, evidence/trace store, policy and event protocols.
- DuckDB/SQLite and current file-source implementations behind adapters.
- Semantic model: metrics, dimensions, relationships, time/unit/currency/null semantics and fingerprints.
- Evidence/provenance, decision policy and DecisionTrace.
- Resource budgets, capability enforcement, execution context and conformance/test utilities once their contracts stabilize.
- Evidence-backed analytics: KPI/metrics, comparison and contribution first; anomaly and root-cause hypotheses next; forecasting and recommendations only after evidence and evaluation gates.

### Optional adapters and integrations

- Database and file adapters; the opt-in PostgreSQL tenant-runtime profile is governed by ADR 0026 and remains single-owner against one primary. The public Engine facade and default DuckDB + SQLite runtime remain unchanged.
- Optional planner/model providers such as Ollama, loaded lazily.
- REST, MCP, CLI and browser UI as host integrations; each must use the public facade rather than private domain modules.
- Docker Compose as reference application and E2E test harness.

### Outside the Engine core

- Authentication, OAuth/SSO, sessions, user/org/invitation lifecycle and credential rotation/revocation.
- Billing, notifications, UI/dashboard, scheduling/workflow orchestration, deployment control plane and secret manager.
- The host authenticates the principal and creates a trusted ExecutionContext; core validates capabilities, tenant scope and budgets.

## Trust and quality constraints

- Read-only by default; mutation needs a separate explicit capability and design.
- Caller-controlled IDs cannot select or elevate tenant identity.
- No production multi-tenant claim until source, evidence, trace, history, cache and backup/restore isolation tests pass.
- No autonomous recommendation generation until #31 verification thresholds and #35 acceptance pass.
- No causal claim from correlation alone.
- Provider/model output is untrusted data; deterministic validation is mandatory.
- A context object is not proof of identity, and in-process Python cannot isolate malicious code in the same process.
- Docs and examples must describe only implemented and tested behavior. Proposed APIs must be labelled illustrative, never presented as usable.
- Keep the existing MIT license and current runtime compatibility; license changes require a separate explicit decision.

## Ordered implementation plan

| Order | Work | Tracking | Exit evidence |
|---|---|---|---|
| 0 | Ratify ADRs, RFC, decision log, dependency inventory and CI-aligned Makefile | #261, #247 | Merged docs; exact-head CI; inventory of public imports and runtime dependencies |
| 1 | Extract a real public Python Engine facade with compatibility re-exports | #248 | Clean venv installs wheel and performs query → evidence retrieval → trace verification using public imports only |
| 2 | Formalize adapter protocols and conformance testkit | #249 | DuckDB/SQLite/Ollama implementations pass; third-party fake adapters replace source/planner/store without changing orchestration |
| 3 | Add versioned semantic model and evidence-grounded metrics | #250, then #31 | Deterministic fingerprints; ambiguity/drift abstention; tests for joins, units, time, nulls and multilingual definitions |
| 4 | Enforce host-owned ExecutionContext, capabilities, budgets and tenant partitioning | #252, #236 | Forged/missing context rejected; cross-tenant tests cover source, evidence, trace, history, cache and recovery |
| 5 | Preserve Docker reference deployment as full integration acceptance harness | #251 | Exact wheel/image digests; query/evidence/trace, restart, backup/restore and upgrade acceptance |
| 6 | Expand semantic verification before model-backed decision generation | #31, #35 | Versioned evaluation, measured thresholds and abstention; no fabricated human review or calibration |
| 7 | Mature release and compatibility policy | #234, #136 | Versioned migration fixtures, SBOM/provenance and exact release evidence |

Dependencies: #248 precedes #249's public contract publication; #249 informs PostgreSQL and adapter certification; #250 and #31 gate #35; #252 defines the context boundary required by #236; #251 consumes the public API and supported adapter contracts. Security work may proceed in parallel where it does not invent an unstable public API.

## Historical implementation snapshot (2026-12-04)

- **Architecture ratification:** PR #262 merged the ADR/decision-log/Makefile foundation; PR #264 merged the post-merge status correction. PR #247 is closed as a superseded proposal; its shared branch history was not rewritten.
- **Public Engine API:** #248 completed by PR #263. The 0.0.2 wheel is published; the tagged workflow built and checked wheel/sdist, installed the wheel in isolation, and published to PyPI and GitHub Releases.
- **Adapter contracts:** #249 is closed. Structural protocols and the dependency-light conformance testkit are published. The public Engine facade remains DuckDB-only; automatic plugin discovery and general third-party Engine injection are not claimed.
- **Tenant/runtime isolation:** #252 is complete. PR #277 added opt-in Linux-only tenant REST routing with separate Engine/store sets and tenant-bound recovery. #236 remains open for complete adversarial acceptance; #276 covers multi-replica coordination/fencing. No general production multi-tenant claim is allowed.
- **Legacy tenant PR:** PR #245 remains unmerged and failing; salvage only its useful resource-pool/backup/restore work after aligning it with #252/#236. Do not merge it unchanged.

## Historical work and unresolved items at ratification (2026-12-04)

- PR #247 contains the original architecture RFC on a legacy nonconforming branch name. Do not rewrite or force-push its shared history. This ratification PR carries the canonical ADRs and decision log to main; reconcile/close the old RFC only after links and history are preserved.
- PR #245 was superseded by PR #277. Do not revive the stale branch; PR #277 is the current tenant runtime implementation.
- PR #263 merged the 0.0.2 public Engine API after exact-head CI, strict Pyright, Docker sandbox and Docker local install smoke passed. The tagged 0.0.2 workflow has since published the wheel/sdist to PyPI and created the GitHub pre-release.
- The public Engine facade is DuckDB-only. The optional REST tenant runtime is a separate host composition and remains Linux-only/single-process; #236 adversarial acceptance and #276 multi-replica fencing are not complete.
- #248–#252 are closed implementation issues; tenant isolation is provided only by the explicit tenant-resource runtime, not by tenant IDs alone.
- #236 remains open for adversarial acceptance; #276 remains open for multi-replica fencing.
- #31/#35 remain gates for autonomous decisions.
- PostgreSQL remains deferred; do not add a fake/no-op adapter or document support prematurely.

## Current architecture reconciliation — 2026-12-23

This section supersedes only the dated status statements above; it preserves the historical decisions and their original context.

- **Canonical capability plan:** [PR #505](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/505) merged the capability execution specification; [PR #519](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/519) added D2D-12 authorization/governance hardening. The canonical capability scope, ownership boundaries, milestone order, and acceptance criteria now live in [docs/EXECUTION-SPECIFICATION.md](../EXECUTION-SPECIFICATION.md).
- **Tenant foundations:** #236 and #252 are closed. They establish the existing host-owned execution-context and single-process tenant-resource foundations; they do not establish multi-replica operation or an identity-provider/user-management product.
- **Distributed runtime:** #451's self-contained PostgreSQL 17 software qualification is complete in PR #551. Physical cross-host/managed-service qualification remains target-specific; #276 is the open capability gate. Multi-replica/active-active remains unsupported until the applicable #276 gates pass.
- **Authorization/governance extension:** #517 is open under Milestone #7. It extends authorization checks across catalog, query, cache, evidence/trace, export, and backup surfaces, with audit, retention/deletion/redaction, and secret-boundary requirements. It does not replace host authentication or authorize SSO, hosted identity, or distributed deployment.
- **Semantic verification:** #31 and #35 are closed; they are not current open gates for the new capability roadmap. Future changes must use the current verification and abstention contracts rather than reopen their historical plans without a demonstrated gap.
- **PostgreSQL status:** the optional PostgreSQL-backed profile exists in the current source tree under its documented host/runtime constraints and ADR 0026. It is single-owner against one PostgreSQL primary; it does not make the default DuckDB + SQLite runtime distributed or satisfy #276's target-specific external topology gates. #451's self-contained software qualification is complete but does not prove physical cross-host/managed-service behavior.
- **Connector scope:** #509 is provider-neutral protocol/conformance work only. It does not approve any provider-specific connector, generic ETL runtime, remote importer, or hosted Data Workspace; each such adapter still requires a separate ADR and security review.
- **Forecasting boundary:** DFK remains the owner of forecast execution, model evaluation, calibration, and lead-time/replenishment methods. Any DFK artifact interchange remains optional and versioned; D2D does not train or recalibrate forecasts.

Capability Issues #506–#517 are planned work items, not implementation claims. Their milestone assignments and acceptance scope are maintained in the canonical specification and [data-enablement roadmap](../data-enablement-roadmap.md).

## Release discipline

- The 0.0.2 alpha baseline and future supported production releases are separate tracks.
- Every release must originate from a merged main commit with a matching package version and annotated SemVer tag.
- Verify full CI, wheel/sdist, distribution boundaries, isolated installed-wheel smoke, SHA-256 manifest, PyPI publication and GitHub Release independently.
- Trusted Publishing uses GitHub OIDC; do not add a long-lived PyPI token.
- A failed GitHub Release after successful PyPI upload is recovered through the manual GitHub Release path; do not republish the same version.
- Never claim PyPI availability, GitHub Release, CI success or merge without checking the corresponding external evidence.
- Continuous release means each accepted increment may produce a new version; it does not mean every commit is automatically published.

## Tooling acceleration

The repository has no root Makefile today. Add targets only for commands already exercised by .github/workflows/ci.yml and the release workflow. The Makefile must remain a thin wrapper over uv, pytest, Ruff, build/verification scripts and the annotated-tag release pipeline; it must not hide skipped tests or invent a second source of truth.

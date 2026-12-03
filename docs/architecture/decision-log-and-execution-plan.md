# Architecture decision log and execution plan

- **Last updated:** 2026-12-03
- **Status:** Accepted direction; implementation is incremental
- **Tracking issue:** #261
- **Architecture RFC:** PR #247
- **Canonical decisions:** ADR 0022 and ADR 0023

This document consolidates the decisions and rationale from the architecture planning conversation into a maintained project record. It is not a verbatim chat transcript. The repository's ADRs and linked Issues are the source of truth for implementation and acceptance.

## Product and packaging decisions

1. Python-first, embeddable, evidence-first Engine is the product center.
2. Keep one repository and one primary PyPI distribution initially. Modularize inside the package and use optional extras; do not split into microservices or multiple packages before boundaries are proven.
3. Keep the public facade and versioned contracts stable; internal implementation modules remain private.
4. The default install must not require FastAPI, Ollama SDKs, MCP transport, browser UI, Docker or hosted services.
5. The 0.0.1 alpha remains DuckDB-backed. PostgreSQL is deferred until protocols and conformance are implemented and tested.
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

- Database and file adapters; PostgreSQL only after #249 acceptance.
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

## Current implementation status (2026-12-03)

- **Architecture ratification:** PR #262 merged the ADR/decision-log/Makefile foundation; PR #264 merged the post-merge status correction. PR #247 is closed as a superseded proposal; its shared branch history was not rewritten.
- **Public Engine API:** #248 completed by PR #263. Exact head passed CI/strict Pyright, Docker local install smoke and Docker sandbox integration. Version 0.0.2 is on main but not yet published; the tag-triggered OIDC PyPI/GitHub Release workflow remains the publication gate.
- **Adapter contracts:** #249 remains open. PR #265 is the first partial foundation: source/planner/executor/evidence/trace protocols and the dependency-light conformance kit. Follow-up acceptance slices are #266 PlannerProvider/Policy, #267 EventSink/Clock, #268 isolation capabilities/discovery semantics, and #269 explicit DI, QueryHistoryStore and adapter-swap tests.
- **Tenant/runtime isolation:** #236/#252 remain open. The 0.0.2 ExecutionContext enforces capabilities only; it does not persist subject identity, tenant scope or resource budgets. No production multi-tenant claim is allowed.
- **Legacy tenant PR:** PR #245 remains unmerged and failing; salvage only its useful resource-pool/backup/restore work after aligning it with #252/#236. Do not merge it unchanged.

## Existing work and unresolved items at ratification

- PR #247 contains the original architecture RFC on a legacy nonconforming branch name. Do not rewrite or force-push its shared history. This ratification PR carries the canonical ADRs and decision log to main; reconcile/close the old RFC only after links and history are preserved.
- PR #245 contains partial tenant runtime routing and storage isolation work. Its current head is not mergeable and must not be merged as-is. Salvage useful code only through a compliant follow-up branch and exact-head CI.
- PR #263 merged the 0.0.2 public Engine API after exact-head CI, strict Pyright, Docker sandbox and Docker local install smoke all passed. It delivers typed query/evidence/trace operations, capability checks, caller-authored proposal submission, and an external-consumer quickstart. The code is on main; PyPI publication and GitHub Release still require the annotated v0.0.2 tag workflow.
- The 0.0.2 facade is intentionally DuckDB-only and single-tenant. It does not complete #249 adapter replacement or #252 resource budgets / #236 tenant isolation.
- #248–#252 are implementation issues, not proof that those capabilities exist.
- #236 remains open; tenant IDs alone do not constitute tenant isolation.
- #31/#35 remain gates for autonomous decisions.
- PostgreSQL remains deferred; do not add a fake/no-op adapter or document support prematurely.

## Release discipline

- The 0.0.1 package baseline and future Engine API releases are separate tracks.
- Every release must originate from a merged main commit with a matching package version and annotated SemVer tag.
- Verify full CI, wheel/sdist, distribution boundaries, isolated installed-wheel smoke, SHA-256 manifest, PyPI publication and GitHub Release independently.
- Trusted Publishing uses GitHub OIDC; do not add a long-lived PyPI token.
- A failed GitHub Release after successful PyPI upload is recovered through the manual GitHub Release path; do not republish the same version.
- Never claim PyPI availability, GitHub Release, CI success or merge without checking the corresponding external evidence.
- Continuous release means each accepted increment may produce a new version; it does not mean every commit is automatically published.

## Tooling acceleration

The repository has no root Makefile today. Add targets only for commands already exercised by .github/workflows/ci.yml and the release workflow. The Makefile must remain a thin wrapper over uv, pytest, Ruff, build/verification scripts and the annotated-tag release pipeline; it must not hide skipped tests or invent a second source of truth.

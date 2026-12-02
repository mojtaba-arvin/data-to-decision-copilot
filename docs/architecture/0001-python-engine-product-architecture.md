# D2D Python Engine: Product and Architecture

Status: Proposed target architecture; implementation must proceed incrementally.
Decision scope: make the Python engine the product's stable center. UI, authentication, web transport, deployment and organization management are host-application concerns.

## Product identity

Data-to-Decision is a programmable, evidence-first analytics and decision engine for Python applications. It turns governed data access and structured analytical intent into bounded execution results, verifiable evidence and policy-evaluated decision traces.

It is not intrinsically a web application, chatbot, BI dashboard, identity provider, workflow platform or autonomous decision maker. Those may be products built around the engine.

## Users and jobs

1. Python product/backend developers: embed analytics in an existing product without adopting a bundled UI, web framework or identity system.
2. Data/analytics engineers: connect governed sources, define semantics and metrics, control query plans and reproduce results.
3. Agent/tool builders: expose narrowly scoped analytical capabilities to agents without granting arbitrary SQL or ambient filesystem access.
4. Platform/security engineers: operate the engine inside an existing trust boundary, supply authenticated execution context, select persistence and enforce operational limits.
5. Researchers/notebook users: run local, reproducible analyses and inspect the evidence behind outputs.

The primary user is the developer integrating the engine; the end-user experience belongs to the consuming application.

## Product principles

- Core-first, Python-native, embeddable in-process by default.
- Evidence before explanation; abstain rather than invent.
- Read-only by default; mutation requires a separately designed capability.
- Explicit trust boundaries; identity is supplied by the host, never inferred from caller-controlled IDs.
- Portable contracts; storage and provider choices are replaceable.
- Minimal mandatory dependencies; optional integrations are extras or separately versioned distributions.
- Stable public API, explicit deprecations, reproducible behavior and schema evolution.
- No mandatory network, hosted model, UI, account service or telemetry.
- Docker remains a supported integration/deployment test harness and demo distribution, not the architectural center.

## Target architecture

### Public facade
A small stable API: Engine, EngineConfig, ExecutionContext, QueryRequest, QueryResult, EvidenceRef, DecisionRequest, DecisionResult, Limits, typed errors. Sync and async APIs have explicit semantics. The facade owns lifecycle and exposes capabilities, not implementation classes.

### Domain contracts
Versioned immutable contracts for:
- DataSource and SchemaSnapshot
- SemanticModel / Metric / Relationship / Dimension
- QueryPlan and compiler output
- QueryExecutor and bounded ExecutionResult
- EvidenceRecord and EvidenceStore
- DecisionPlan, DecisionPolicy and DecisionTrace
- ExecutionContext, capabilities and resource budgets
- Provider identity, artifact digest and compatibility metadata

Contracts must be serialization-friendly and avoid leaking DuckDB, SQLite, Pydantic, SQLGlot or web-framework types across the public boundary where practical. Pydantic may remain an internal validation implementation; public wire schemas must be versioned independently.

### Engine orchestration
The engine coordinates schema discovery, semantic resolution, planning, validation, compilation, execution, evidence persistence and optional policy evaluation. It does not own HTTP, login, sessions, UI, billing or deployment topology.

### Adapters
Adapters implement narrow protocols: source/catalog, planner, compiler dialect, executor, evidence/trace storage, policy, model provider, clock, event sink and optional isolation backend. Adapter conformance tests are mandatory. Optional dependencies are imported lazily.

### Host integrations
REST, MCP, CLI, UI, authentication, tenant directory, queue/worker, scheduler, notifications and deployment packaging consume the public Engine API. They must not duplicate domain logic.

## Package and repository strategy

Start with one repository and one installable distribution to avoid premature multi-repo version coordination. Use a src layout and explicit internal package boundaries. Expose optional dependency groups (for example duckdb, ollama, excel, mcp, rest, dev, test) and keep web/UI dependencies out of the core install.

Split into separate distributions only when an integration has independent maintainers, release cadence, dependency graph or meaningful optional footprint. Candidate future distributions: d2d-duckdb, d2d-ollama, d2d-mcp, d2d-rest. Keep compatibility shims during migration and publish a deprecation window.

## Replaceability and exit strategy

A consumer must be able to replace any adapter without rewriting domain logic:
- Storage: export/import versioned evidence and trace envelopes; stable IDs; documented transaction and durability guarantees.
- Data sources: protocol + conformance suite; no private DuckDB object leakage.
- Planner: typed QueryPlan schema; provider identity and artifact digest; deterministic validation downstream.
- Executor: explicit dialect, parameter binding, timeout/cancellation and result bounds.
- Policies: versioned input/output contracts; deterministic evaluation where possible.
- Host integration: public Engine facade only; no imports from private d2d internals.

Provide portable JSONL/JSON envelopes and documented schema versions for evidence/trace exchange. Never promise that a raw database file is portable across all backends.

## Security model

The host authenticates users and maps them to a trusted ExecutionContext. The engine validates context shape, capabilities, tenant binding and limits. Caller-controlled request fields cannot elevate privileges. Data-source credentials independently enforce read-only access. Query compilation uses bound values and schema-resolved identifiers. Untrusted model output is data, never executable SQL.

A context object is not proof of identity by itself: adapters for remote/hosted execution must only accept contexts minted by a trusted host boundary. The in-process library cannot defend against malicious Python code running in the same process; document this explicitly.

Isolation is layered: logical authorization in the engine, least-privilege data credentials, bounded execution, optional OS/container sandbox for hostile workloads. Docker daemon access is privileged and is not itself a safe multi-tenant boundary.

## Data and semantic architecture

Add a versioned semantic layer for business metrics, dimensions, relationships, time columns, units, currency, null semantics and approved definitions. Semantic model fingerprints must be included in plans and evidence. Schema drift invalidates stale plans and triggers re-planning or abstention.

## Sync, async and concurrency

Offer sync and async entry points with documented cancellation behavior. Do not silently run blocking database calls on an event loop. Define thread/process safety per adapter. Concurrency and queueing are governed by explicit budgets. Distributed workers are a future host integration, not a core dependency.

## Docker role

Retain the current Docker Compose quickstart as a reference host application and end-to-end integration fixture. CI must build the wheel, install it in a clean environment, start the containerized reference app, exercise query/evidence/trace flows, verify persistent volume behavior, backup/restore and upgrades. Docker resource limits are ceilings, not measured usage. Record actual image size, startup, idle/load CPU/RAM and data growth as benchmark artifacts.

## Non-goals for core

UI, authentication implementation, OAuth/SSO, user/org lifecycle, HTTP server, MCP transport, billing, notification, deployment orchestrators, secrets management and product-specific workflow. The core does provide execution context and authorization hooks so hosts can integrate these safely.

## Compatibility and migration policy

- Public API and serialized contracts have independent semantic versions.
- Internal modules are explicitly private; no stability promise.
- Deprecate public symbols with warnings and a documented window before removal.
- Keep migration adapters for at least one supported major transition where feasible.
- Test old evidence/trace fixtures against new readers and explicit migration tooling.
- Publish supported Python versions and dependency matrix.
- A user should be able to replace D2D later using exported contracts and adapters, without losing evidence provenance.

## Acceptance definition

The architecture is successful when a separate clean Python project can install the package, implement a custom DataSource and Planner, execute a query, persist and verify evidence, replace the EvidenceStore, run without Docker/UI/REST/MCP, and pass the published conformance suite.

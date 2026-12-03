# D2D Python Engine: Product and Architecture

Status: Accepted direction; implementation is incremental and tracked by #248–#252.

## Product identity

Data-to-Decision is a Python-first, embeddable, evidence-first analytics and decision Engine. It turns governed data access and structured analytical intent into bounded execution results, verifiable evidence and policy-evaluated decision traces.

It is not intrinsically a web application, chatbot, BI dashboard, identity provider, workflow platform or autonomous decision maker. Those may be products built around the Engine.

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

The 0.0.2 candidate in PR #263 implements the first public facade: Engine/EngineConfig, host-supplied ExecutionContext with capability checks, typed QueryRequest/QueryResult, sync query and async aquery, typed Evidence retrieval, evidence/trace journal verification, and caller-authored human proposal submission after policy checks. Top-level d2d exports are the supported public imports; application orchestration is loaded lazily.

This is a bounded first cut, not the completed target: local DuckDB only, single-tenant, no generic adapter injection, and no resource-budget enforcement yet. The host authenticates the principal; #252/#236 add context budgets and tenant isolation; #249 adds replaceable adapter contracts. See #248 and docs/python-engine-api.md.

### Domain contracts

Versioned immutable contracts will cover data sources/schema snapshots, semantic models/metrics/relationships/dimensions, query plans, bounded execution, evidence/stores, decision plans/policies/traces, execution context/capabilities/budgets, provider identity and compatibility metadata.

Contracts must avoid leaking DuckDB, SQLite, Pydantic, SQLGlot or web-framework types across the public boundary where practical. Public wire schemas are versioned independently from internal validation libraries.

### Engine orchestration

The Engine coordinates schema discovery, semantic resolution, planning, validation, compilation, execution, evidence persistence and optional policy evaluation. It does not own HTTP, login, sessions, UI, billing or deployment topology.

### Adapters

Narrow protocols cover source/catalog, planner, compiler dialect, executor, evidence/trace storage, policy, model provider, clock, event sink and optional isolation backend. Adapter conformance tests are mandatory. Optional dependencies are imported lazily. See #249.

### Host integrations

REST, MCP, CLI, UI, authentication, tenant directory, queue/worker, scheduler, notifications and deployment packaging consume the public Engine API. They must not duplicate domain logic.

## Package strategy

Start with one repository and one installable distribution. Use explicit internal boundaries and optional dependency groups; keep web/UI dependencies out of core installation. Split into separate distributions only when an integration has independent maintainers, release cadence, dependency graph or meaningful optional footprint.

## Security model

The host authenticates users and maps them to a trusted ExecutionContext. The Engine validates context shape, capabilities, tenant binding and limits. Caller-controlled request fields cannot elevate privileges. Data-source credentials independently enforce read-only access. Untrusted model output is data, never executable SQL.

A context object is not proof of identity by itself: remote/hosted adapters accept it only after a trusted host boundary authenticates the caller. The in-process library cannot defend against malicious Python code running in the same process; document this explicitly.

Isolation is layered: logical authorization in the Engine, least-privilege data credentials, bounded execution, optional OS/container sandbox for hostile workloads. Docker daemon access is privileged and is not itself a safe multi-tenant boundary.

## Semantic and analytics architecture

Add a versioned semantic layer for business metrics, dimensions, relationships, time columns, units, currency, null semantics and approved definitions. Semantic model fingerprints must be included in plans and evidence. Schema drift invalidates stale plans and triggers re-planning or abstention.

Implement analytics incrementally: metrics/KPIs and comparisons/contribution first; anomaly detection and root-cause hypotheses next; forecasting and recommendations only after evaluation and evidence gates. Correlation alone must never be reported as causation.

## Docker role

Retain Docker Compose as a reference host application and end-to-end integration fixture. CI should build/install the wheel, start the containerized reference app, exercise query/evidence/trace flows, verify persistent volume behavior, backup/restore and upgrades. Docker is not required for library use.

## Non-goals for core

UI, authentication implementation, OAuth/SSO, user/org lifecycle, HTTP server, MCP transport, billing, notification, deployment orchestrators, secrets management and product-specific workflow. The core provides execution context and authorization hooks so hosts can integrate these safely.

## Acceptance

A separate clean Python project can install the package, implement a custom DataSource and Planner, execute a query, persist and verify evidence, replace the EvidenceStore, run without Docker/UI/REST/MCP and pass the published conformance suite. This is the target acceptance criterion, not a current capability claim.

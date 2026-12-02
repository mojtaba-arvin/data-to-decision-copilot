# Public API, Extension Contracts and Package Boundaries

Status: Proposed; implementation contract to be ratified through staged PRs.

## Design rules

1. Keep the public facade deliberately small.
2. Keep domain contracts independent of concrete adapters and transports.
3. Make adapter capabilities discoverable and validated at Engine construction.
4. Fail closed when required capabilities or limits are missing.
5. Treat all plugin/provider output as untrusted input.
6. Never require consumers to subclass internal implementation classes.
7. Do not expose vendor-specific connections, cursors, ORM sessions or web request objects in result contracts.

## Proposed facade

Illustrative API (not yet implemented as a compatibility guarantee):

```python
from d2d import Engine, ExecutionContext, QueryRequest
from d2d_duckdb import DuckDBSource, DuckDBExecutor

engine = Engine(
    source=DuckDBSource("analytics.duckdb"),
    executor=DuckDBExecutor(read_only=True),
)

result = engine.ask(
    QueryRequest(question="Revenue by region"),
    context=ExecutionContext(
        subject="service:analytics",
        tenant="tenant-a",
        capabilities=frozenset({"schema:read", "query:execute"}),
    ),
)
```

The facade also supports lower-level stages for advanced consumers: discover_schema, plan, validate, compile, execute, persist_evidence, evaluate_decision. Each stage has typed inputs/outputs and cannot bypass mandatory validation.

## Core contracts

### ExecutionContext
Contains trusted subject reference, tenant scope, capabilities, purpose and immutable resource budget. It is created/mapped by the host's trusted integration. No password, bearer token or session cookie is passed to the engine. Context values are authorization inputs, not cryptographic proof; remote boundaries must authenticate before constructing them.

### Limits
Explicit max wall time, rows, bytes, columns, concurrency, planning context size, provider tokens/cost and cancellation. Every adapter declares which limits it enforces. Engine rejects a configuration if required limits cannot be enforced.

### DataSource
Discover relations and columns; return deterministic schema snapshots; declare source identity and supported operations. Do not expose a raw connection as the protocol. Source conformance tests include schema drift, duplicate names, permission errors, large catalogs and malformed metadata.

### PlannerProvider
Accept bounded question, semantic snapshot and versioned QueryPlan schema. Return typed plan plus provider identity, model/prompt artifact digests and usage metadata. No SQL output. Deterministic downstream validation is mandatory.

### QueryExecutor
Accept compiled query with explicit dialect and bound parameters. Return bounded rows, columns, truncation status, timing and execution metadata. Must define read-only semantics, cancellation, timeout, isolation and connection lifecycle.

### EvidenceStore / TraceStore
Append and retrieve versioned envelopes; define atomicity, ordering, durability and integrity guarantees. Exports must be portable and verifiable. Hash chains prove tamper evidence within their trust model, not truth of source data.

### Policy
Accept only verified evidence and typed proposals. Return allow/deny/abstain plus machine-readable violations. Policy identity/version is persisted. Autonomous decision generation is not a default capability.

## Plugin discovery and lifecycle

Prefer explicit dependency injection first. Entry-point discovery may be added for convenience, never as an implicit code execution surprise. Plugins must declare name, version, API compatibility range, capabilities and optional dependencies. Engine construction validates compatibility. Plugins cannot silently expand filesystem/network access.

Lifecycle: construct -> validate capabilities -> open -> health check -> execute -> flush -> close. Context managers are the preferred resource boundary. Close is idempotent. Startup failures leave no partially usable Engine.

## Error model

Expose stable typed categories: InvalidRequest, UnsupportedCapability, SchemaChanged, PlanningRejected, PolicyAbstained, AuthorizationDenied, ResourceLimitExceeded, ExecutionTimedOut, SourceUnavailable, PersistenceFailure, IntegrityFailure, AdapterCompatibilityError. Preserve safe diagnostic codes; redact credentials and sensitive SQL literals from logs/events.

## Contract versioning

Every serialized envelope has schema_version and producer metadata. Public API major versions may break Python call signatures; wire-contract major versions change only with migration strategy. Keep golden fixtures from released versions. Add adapters and conversion tools rather than mutating historical evidence.

## Package layout

Keep one distribution initially:
- d2d.api: public facade
- d2d.contracts: public immutable contracts
- d2d.engine: orchestration
- d2d.domain: semantics, planning, evidence, decisions
- d2d.adapters.*: internal or optional adapters
- d2d.integrations.*: host integrations, imported only when extras installed
- d2d.testing: public testkit when stable

Use __all__ and import tests to prevent accidental public API growth. Avoid importing web frameworks or model SDKs from d2d.__init__.py. Keep current imports working through temporary compatibility re-exports while migrating.

## Replacement and portability tests

A third-party sample package must implement a source, planner and evidence store using only public contracts. It must pass contract tests and produce an export readable without the original backend. No test may import private d2d internals from that sample.

## Migration plan

1. Inventory current public imports and consumers.
2. Freeze current behavior with tests and serialized fixtures.
3. Introduce public facade/contracts alongside existing modules.
4. Move current implementations behind adapters with compatibility re-exports.
5. Migrate CLI, REST, MCP and UI to public facade.
6. Add external-consumer conformance project.
7. Mark old internal imports deprecated only after all first-party consumers migrate.
8. Consider distribution splits only after extension boundaries prove stable.

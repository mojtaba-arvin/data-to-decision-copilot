# Public API, Extension Contracts and Package Boundaries

Status: Proposed implementation contract; no illustrative API below is a current compatibility guarantee. Tracked by #248 and #249.

## Design rules

1. Keep the public facade deliberately small.
2. Keep domain contracts independent of concrete adapters and transports.
3. Make adapter capabilities discoverable and validated at Engine construction.
4. Fail closed when required capabilities or limits are missing.
5. Treat all plugin/provider output as untrusted input.
6. Never require consumers to subclass internal implementation classes.
7. Do not expose vendor-specific connections, cursors, ORM sessions or web request objects in result contracts.

## Proposed facade

The following is illustrative only and must not be copied as a working API until #248 implements and tests it:

~~~python
from d2d import Engine, ExecutionContext, QueryRequest
engine = Engine(...)
result = engine.ask(...)
~~~

The stable facade should support typed requests/results, explicit lifecycle, sync/async semantics and cancellation. Lower-level stages may expose schema discovery, plan, validate, compile, execute, persist evidence and evaluate decision, but no stage may bypass mandatory validation.

## Core contracts

- **ExecutionContext:** trusted subject reference, tenant scope, capabilities, purpose and immutable resource budget. Created/mapped by host's trusted integration. No password, bearer token or session cookie is passed to the Engine.
- **Limits:** max wall time, rows, bytes, columns, concurrency, planning context, provider tokens/cost and cancellation. Adapters declare which limits they enforce.
- **DataSource:** deterministic schema snapshots, source identity and supported operations; no raw connection leakage.
- **PlannerProvider:** bounded question, semantic snapshot and versioned QueryPlan schema; returns typed plan plus provider identity, model/prompt artifact digests and usage metadata. No SQL output.
- **QueryExecutor:** compiled query with explicit dialect and bound parameters; bounded rows/columns, truncation, timing and execution metadata.
- **EvidenceStore / TraceStore:** versioned envelopes; atomicity, ordering, durability and integrity guarantees; portable verifiable exports.
- **Policy:** verified evidence and typed proposals; allow/deny/abstain plus machine-readable violations. Policy identity/version is persisted.

## Plugin discovery and lifecycle

Prefer explicit dependency injection first. Entry-point discovery may be added for convenience, never as an implicit code-execution surprise. Plugins declare name, version, API compatibility range, capabilities and optional dependencies. Engine construction validates compatibility.

Lifecycle: construct → validate capabilities → open → health check → execute → flush → close. Close is idempotent. Startup failures leave no partially usable Engine.

## Errors and compatibility

Expose stable typed error categories and safe diagnostic codes; redact credentials and sensitive SQL literals. Every serialized envelope has schema_version and producer metadata. Public API major versions may break Python call signatures; wire-contract major versions change only with a migration strategy. Keep golden fixtures from released versions.

## Package layout target

One distribution initially, with public facade/contracts, engine orchestration, domain semantics/planning/evidence/decisions, adapters and optional integrations. Importing the core package must not require FastAPI, Ollama, MCP or UI dependencies. Use __all__ and import tests to prevent accidental public API growth. Keep current imports working through temporary compatibility re-exports.

## Replacement and portability tests

A third-party sample package must implement a source, planner and evidence store using only public contracts. It must pass contract tests and produce an export readable without the original backend. No test may import private d2d internals from that sample.

## Migration plan

1. Inventory current public imports and consumers.
2. Freeze current behavior with tests and serialized fixtures.
3. Introduce public facade/contracts alongside existing modules.
4. Move current implementations behind adapters with compatibility re-exports.
5. Migrate CLI, REST, MCP and UI to public facade.
6. Add external-consumer conformance project.
7. Deprecate old internal imports only after first-party consumers migrate.
8. Consider distribution splits only after extension boundaries prove stable.

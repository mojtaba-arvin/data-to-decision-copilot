# Public API, Extension Contracts and Package Boundaries

Status: First public facade merged to main as the 0.0.2 candidate in PR #263; generic adapter contracts remain proposed and are tracked by #249.

## Design rules

1. Keep the public facade deliberately small.
2. Keep domain contracts independent of concrete adapters and transports.
3. Make adapter capabilities discoverable and validated at Engine construction.
4. Fail closed when required capabilities or limits are missing.
5. Treat all plugin/provider output as untrusted input.
6. Never require consumers to subclass internal implementation classes.
7. Do not expose vendor-specific connections, cursors, ORM sessions or web request objects in result contracts.

## Current public facade (0.0.2 candidate)

The following API is implemented on PR #263 and covered by the repository suite plus installed-wheel smoke:

~~~python
from d2d import Engine, EngineConfig, ExecutionBudget, ExecutionContext, EngineCapability, QueryRequest

context = ExecutionContext(
    subject_id="trusted-host-principal",
    tenant_id="local",
    capabilities=frozenset({EngineCapability.QUERY_EXECUTE}),
    budget=ExecutionBudget(max_rows=500, max_output_bytes=500_000),
)
with Engine.open(EngineConfig(catalog_path="./analytics.duckdb")) as engine:
    result = engine.query(QueryRequest("count rows in sales"), context=context)
~~~

The current facade also exposes async Engine.aquery(), typed Evidence retrieval, evidence and trace journal verification, and capability-gated submission of caller-authored human proposals. It does not synthesize recommendations. The complete tested example is examples/python/quickstart.py.

This is a deliberately bounded first cut: local DuckDB only and one tenant per Engine instance. The host supplies ExecutionContext after authentication; the Engine validates subject/tenant binding, capabilities and per-subject budgets but cannot authenticate the subject. Shared tenant partitioning remains #236. REST principal mapping is tracked separately in #273. Shared-service adapter replacement is being delivered under #249. See docs/python-engine-api.md for the precise current behavior and limitations.

## Core contracts

- **ExecutionContext (current):** immutable subject ID, Engine-bound tenant ID, capability set and ExecutionBudget derived by the host after authenticating the principal. The Engine rejects missing/non-context values, tenant mismatch, unsupported capabilities and budgets above EngineConfig's hard ceiling. Context objects are not cryptographic identity tokens and do not isolate malicious same-process code. #236 adds shared-storage tenant partitioning. No password, bearer token or session cookie is passed to the Engine.
- **Limits:** Engine enforces per-subject concurrent requests, async query deadline, plan row cap and output-byte cap; adapters still declare/enforce backend-specific columns, planning context, provider tokens/cost and native cancellation guarantees.
- **DataSource:** deterministic schema snapshots, source identity and supported operations; no raw connection leakage.
- **PlannerProvider:** bounded question, semantic snapshot and versioned QueryPlan schema; returns typed plan plus provider identity, model/prompt artifact digests and usage metadata. No SQL output.
- **QueryExecutor:** compiled query with explicit dialect and bound parameters; bounded rows/columns, truncation, timing and execution metadata.
- **EvidenceStore / TraceStore:** versioned envelopes; atomicity, ordering, durability and integrity guarantees; portable verifiable exports.
- **Policy:** verified evidence and typed proposals; allow/deny/abstain plus machine-readable violations. Policy identity/version is persisted.

## Plugin discovery and lifecycle

Prefer explicit dependency injection first. Entry-point discovery may be added for convenience, never as an implicit code-execution surprise. Plugins declare name, version, API compatibility range, capabilities and optional dependencies. Engine construction validates compatibility.

Lifecycle: construct → validate capabilities → open → health check → execute → flush → close. Close is idempotent. Startup failures leave no partially usable Engine.

## Errors and compatibility

The current facade exposes EngineError, EngineClosedError, UnsupportedBackendError, AuthorizationError and ResourceLimitError. Continue to expose stable typed error categories and safe diagnostic codes; redact credentials and sensitive SQL literals. Every serialized envelope has schema_version and producer metadata. Only top-level d2d.__all__ exports are public; internal modules are not compatibility guarantees. During 0.x, additive changes may ship in patch releases; breaking public API changes require a minor-version bump and changelog entry, with a deprecation release when practical. Wire-contract versions change independently. Keep golden fixtures from released versions.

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

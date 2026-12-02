# Python Engine Roadmap

Status: Direction approved for implementation planning; milestones require PR-level acceptance evidence.

## Phase 0 — Architecture and inventory
- Ratify the product definition, trust boundaries, public/private API inventory and dependency graph.
- Inventory current modules, duplicated orchestration, storage coupling, CLI/REST/MCP/UI imports and test coverage.
- Freeze current behavior with golden QueryPlan, Evidence and DecisionTrace fixtures.
- Publish supported Python/dependency policy.

Exit: architecture ADR accepted; no undocumented public import relied on by first-party apps.

## Phase 1 — Extract a real public Engine API
- Add stable facade, typed request/result/error contracts and explicit lifecycle.
- Provide sync/async behavior and cancellation guarantees.
- Keep current implementation behind compatibility adapters.
- Build a clean external-consumer example using only public imports.

Exit: clean venv installs wheel and runs end-to-end without importing private modules.

## Phase 2 — Adapter and extension contracts
- Formalize DataSource, PlannerProvider, QueryExecutor, EvidenceStore, TraceStore, Policy and EventSink protocols.
- Publish adapter conformance testkit.
- Implement first-party DuckDB/SQLite/Ollama adapters without leaking concrete types.
- Add replaceability tests using fake and third-party adapters.

Exit: swap source, planner and evidence store in the same Engine test without changing domain logic.

## Phase 3 — Semantic model and trustworthy analytics
- Add versioned semantic metrics, dimensions, relationships, units, time semantics and policy.
- Bind schema + semantic fingerprints into plans/evidence.
- Improve ambiguity detection and abstention.
- Calibrate Persian/English evidence-to-claim verification using held-out reviewed corpus.

Exit: benchmarked accuracy/abstention, no unsupported claim promoted as verified.

## Phase 4 — Governance, security and operations
- ExecutionContext and capability enforcement.
- Resource budgets, concurrency, cancellation and adapter guarantees.
- Host identity integration contract; no built-in mandatory auth.
- Tenant-safe storage interfaces; do not claim multi-tenant support until all stores and source boundaries pass cross-tenant tests.
- Portable evidence/trace export, retention and migrations.

Exit: threat model and adversarial tests pass for each supported deployment profile.

## Phase 5 — Reference integrations and Docker E2E
- Keep CLI, REST, MCP and browser UI as optional reference consumers.
- Docker Compose remains quickstart and end-to-end test fixture.
- CI builds wheel, installs into clean environment, starts reference app, runs query -> evidence -> decision trace, restarts and verifies persistence, backup/restore and upgrade compatibility.
- Capture image size, startup, idle/load RAM/CPU and volume growth as artifacts; configured limits are reported separately from observed consumption.

Exit: exact wheel and image artifacts pass the same contract suite; Docker is not required for library use.

## Phase 6 — Ecosystem and release discipline
- Publish API compatibility matrix, Python support matrix and adapter certification policy.
- Provide migration/export tools and a stable deprecation policy.
- Split integrations into separate distributions only when ownership/dependency/release cadence justify it.
- Publish SBOM, provenance and reproducible release artifacts.
- Maintain examples for notebooks, backend embedding, agents and custom source adapters.

## Explicit non-goals
No rewrite for its own sake; no mandatory microservices, Kubernetes, auth provider, UI framework, hosted model, telemetry or network dependency. No multi-tenant production claim based only on tenant IDs in request objects.

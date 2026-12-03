# Python Engine Roadmap

Status: Accepted execution order; every phase requires PR-level acceptance evidence. Tracking issue #261.

## Phase 0 — Architecture and inventory (#261)

- Ratify ADRs, product boundaries and trust model.
- Inventory current public imports, dependency graph, duplicated orchestration, storage coupling and CLI/REST/MCP/UI imports.
- Freeze current behavior with golden QueryPlan, Evidence and DecisionTrace fixtures.
- Align Makefile commands with CI and release workflows.

Exit: architecture decisions merged; no undocumented public import relied on by first-party apps.

## Phase 1 — Public Python Engine API (#248)

- Add stable facade, typed request/result/error contracts and explicit lifecycle.
- Specify sync/async behavior, cancellation and thread-safety.
- Keep current implementation behind compatibility adapters and re-exports.
- Build a clean external-consumer example using only public imports.

Exit: clean venv installs wheel and runs end-to-end without importing private modules or requiring Docker/REST/MCP.

## Phase 2 — Adapter and extension contracts (#249)

- Formalize DataSource, PlannerProvider, QueryExecutor, EvidenceStore, TraceStore, Policy and EventSink protocols.
- Publish adapter conformance testkit.
- Place DuckDB/SQLite/Ollama implementations behind protocols without vendor-type leakage.
- PostgreSQL remains deferred until the protocol and conformance tests pass.

Exit: swap source, planner and evidence store without changing domain logic.

## Phase 3 — Semantic model and trustworthy analytics (#250, #31)

- Add versioned semantic metrics, dimensions, relationships, units, time semantics and policy.
- Bind schema + semantic fingerprints into plans/evidence.
- Improve ambiguity detection and abstention.
- Calibrate Persian/English evidence-to-claim verification only against an appropriately reviewed, held-out corpus.

Exit: benchmarked accuracy/abstention; no unsupported claim promoted as verified.

## Phase 4 — Governance, security and operations (#252, #236)

- ExecutionContext and capability enforcement.
- Resource budgets, concurrency, cancellation and adapter guarantees.
- Host identity integration contract; no mandatory built-in auth.
- Tenant-safe storage interfaces and cross-tenant tests across source, evidence, trace, history, cache and recovery.
- Portable evidence/trace export, retention and migrations.

Exit: threat model and adversarial tests pass for each supported deployment profile. Multi-tenant mode stays disabled until then.

## Phase 5 — Reference integrations and Docker E2E (#251)

- Keep CLI, REST, MCP and browser UI as optional reference consumers.
- Docker Compose remains quickstart and end-to-end test fixture.
- CI builds wheel, installs into clean environment, exercises query → evidence → decision trace, restart persistence, backup/restore and upgrades.
- Capture image size, startup, observed idle/load RAM/CPU and volume growth as artifacts; configured limits are reported separately from observed consumption.

Exit: exact wheel and image artifacts pass the contract suite; Docker is not required for library use.

## Phase 6 — Ecosystem and release discipline (#234, #136)

- Publish API compatibility matrix, Python support matrix and adapter certification policy.
- Provide migration/export tools and stable deprecation policy.
- Split integrations only when ownership/dependency/release cadence justify it.
- Publish SBOM, provenance and reproducible release artifacts.

## Explicit non-goals

No rewrite for its own sake; no mandatory microservices, Kubernetes, auth provider, UI framework, hosted model, telemetry or network dependency. No multi-tenant production claim based only on tenant IDs in request objects. No autonomous decision generation before #31 and #35 gates pass.

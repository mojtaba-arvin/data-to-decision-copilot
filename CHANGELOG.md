# Changelog

All notable changes are recorded here. This project follows Keep a Changelog
principles and Semantic Versioning. Version 0.0.2 is the first planned public
alpha baseline; 0.0.1 was superseded before PyPI publication. This is not a
production-readiness claim.

## [0.0.2] - 2026-12-03

### Added
- Public Python Engine facade with typed requests/results, explicit lifecycle, sync/async query entry points, and capability-checked ExecutionContext.
- Typed evidence retrieval and evidence/trace journal verification from a clean Python consumer.
- Capability-gated submission of caller-authored decision proposals after evidence and policy verification; no automatic recommendation generation.
- Runnable Python quickstart exercised by the source test suite and installed-wheel smoke.
- Experimental structural adapter contracts for data sources, query planners/executors, evidence and trace journals, plus a dependency-light conformance kit exercised against the built-in DuckDB/SQLite adapters. This is the first slice of #249, not a completed third-party plugin contract.

### Changed
- Importing d2d exposes the public API without importing FastAPI, REST, MCP, browser UI, or application orchestration.
- Current public Engine backend is explicitly local DuckDB; PostgreSQL and third-party adapter replacement remain deferred to #249.
- Policy/PlannerProvider, EventSink/Clock, isolation-capability, opt-in discovery and full adapter-swap contracts remain open in #266–#269.

### Known limitations
- Engine is single-tenant and not guaranteed thread-safe; host authentication remains external and subject identity is not yet propagated into audit records.
- Async cancellation propagates at the API boundary but does not guarantee interruption of an active native database operation.
- Automatic decision generation remains gated by #31 and #35.

## [0.0.1] - 2026-12-03 (pre-publication development snapshot)

### Added
- Pre-publication alpha development snapshot, superseded by 0.0.2 before initial PyPI publication.
- Read-only natural-language analytics with typed query planning and bounded DuckDB execution.
- Execution-derived evidence, SQLite evidence and decision-trace journals, integrity verification, and historical replay.
- Deterministic Persian/English planning and an optional local Ollama structured-plan provider.
- CLI, REST, MCP stdio, browser interface, and Docker Compose reference deployment.

### Known limitations
- The public Python Engine facade and stable third-party adapter contracts are not yet complete; current internal APIs may change.
- Remote REST is for trusted single-tenant deployments only. Multi-tenant isolation is not yet qualified.
- Autonomous decision generation remains disabled pending the independent verification gates tracked by Issue #31.
- Process isolation and Docker execution have deployment-specific trust limitations; see SECURITY.md and the operations documentation.
- Python 3.13 or newer is required for this initial distribution.

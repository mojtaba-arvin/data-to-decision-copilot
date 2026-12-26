# Adapter protocols and conformance testkit

The public structural contracts are exported from both `d2d.protocols` and the top-level `d2d` package:

- `DataSource`
- `QueryPlan` and its filter/aggregate/sort value contracts
- `QueryPlanner` and `QueryPlannerIdentity`
- `QueryExecutor` and `QueryExecutionResult`
- `EvidenceReader` and append-capable `EvidenceStore`
- `TraceStore`
- `QueryHistoryStore`
- `EvidenceVerification` and `TraceVerification`

Adapters do not inherit from a base class. They implement the documented methods and result shapes structurally. Importing `d2d.protocols` or `d2d.testing.conformance` does not load DuckDB, FastAPI, Ollama or pytest.

## Run conformance checks

The testkit uses ordinary Python and can be called from pytest, unittest or another runner. The tested reference usage for every helper is in `tests/test_adapter_conformance.py`; adapter authors can copy that test structure and replace the built-in adapter fixtures with their implementation.

For an async query executor, await `assert_query_executor_conforms(executor, ...)`. Supply dialect-specific SQL, parameters and expected output when the adapter does not use DuckDB's `?` placeholder syntax.

Evidence and trace journal checks accept caller-created, valid Evidence and DecisionTrace fixtures:

- `assert_evidence_store_conforms(store, evidence=evidence)`
- `assert_trace_store_conforms(store, trace=trace, evidence_store=evidence_reader)`
- `assert_query_history_store_conforms(store, item=history_item)

A successful call returns a `ConformanceReport`. Failures raise `ConformanceError` with an adapter name and stable check identifier.

## Contract boundaries

- DataSource must return stable schema fingerprints, deterministic relation discovery, and matching list/describe/snapshot metadata.
- QueryPlanner identity must contain a version and SHA-256 artifact/prompt digests; every QueryPlan must match the supplied schema fingerprint.
- QueryExecutor must bind parameters, return bounded result metadata, and reject mutating SQL.
- EvidenceStore must append, retrieve and verify immutable evidence records. EvidenceReader grants no write access.
- TraceStore must append, retrieve and replay traces only with linked evidence verification, and verify the journal chain.
- QueryHistoryStore must expose its retention bound and append/list metadata-only history records; it must never persist query result rows.

The built-in DuckDB/SQLite implementations are exercised through the same helpers in `tests/test_adapter_conformance.py`.

## Capability declarations

Every built-in adapter publishes an immutable `AdapterCapabilities` value via
`.capabilities`. Runtimes can use `require_adapter_capabilities(adapter, ...)`
to fail closed when a requested guarantee is absent.

| Adapter | Tenant-scoped | Read-only enforced | Transactional writes | Durable append | Bounded execution | Isolation scope |
|---|---:|---:|---:|---:|---:|---|
| File-backed DuckDB catalog discovery | No | Yes | No | No | Yes | `database_file` |
| File-backed DuckDB query executor | No | Yes | No | No | Yes | `database_file` |
| SQLite evidence journal | No | No | Yes | Yes | No | `database_file` |
| SQLite decision-trace journal | No | No | Yes | Yes | No | `database_file` |
| SQLite query history | No | No | Yes | Yes | Only with `max_records` | `database_file` |
| `TenantServicePool` composition | Yes | No | No | No | Yes | `process` |

In-memory DuckDB/SQLite instances declare `connection` scope. File-backed
DuckDB adapters are read-only; in-memory DuckDB modes are not. SQLite journal
stores use transactional commits and durable append, but they do not authenticate
tenant identity. A database filename or separate connection string is never a
tenant-isolation claim.

The tenant runtime's process-scoped guarantee comes from the composition of
`TenantServicePool`, authenticated principal-to-Engine binding, and the
validated disjoint resource map. The underlying DuckDB/SQLite adapters remain
explicitly non-tenant-scoped. Cross-process/cross-host fencing is not provided;
see #276.

## Extension and discovery policy

Explicit dependency injection is the supported extension path. The shared
service factory accepts caller-supplied structural adapters and can validate
their declared capabilities. There is no automatic Python entry-point scanning
or plugin discovery. If discovery is added later, it must be opt-in, allowlisted,
namespace-scoped, and disabled by default; discovered code must not execute
during package import or ordinary service startup.

## Current implementation limits

This PR does not add PostgreSQL/MySQL adapters, a plugin registry, dynamic entry-point discovery or generic adapter injection into the public Engine facade. The internal shared service factory supports explicit structural adapter injection; the public Engine remains DuckDB-only in 0.0.2. The 0.0.2 public Engine remains DuckDB-only. Structural protocols and the conformance testkit are available to adapter authors; this does not imply that third-party adapters can be injected into the public Engine facade. Host identity and ExecutionContext enforcement are implemented contracts (#252). Tenant runtime isolation is opt-in and Linux/single-process; its full adversarial acceptance remains open in #236, while multi-replica fencing is tracked in #276.


## Incremental source contract

The provider-neutral read contract is defined in [Spec 0028](specs/0028-provider-neutral-incremental-source-contract.md) and exported from both \`d2d.protocols\` and the top-level \`d2d\` package:

- \`IncrementalSource\` composes \`DataSource\` metadata discovery with source identity, capabilities, deterministic snapshots, and asynchronous page reads.
- \`SourceReadRequest\` binds source/snapshot/schema, full or incremental mode, page bounds, timeout, request ID, idempotency key, watermark, and source-owned cursor.
- \`SourceReadPage\` echoes the request/snapshot identity and returns ordered changes, a next cursor, rate-limit metadata, and record provenance.
- \`SourceRecordChange\` represents upserts, corrections, and tombstones with separate effective/observed times.
- \`SourceReadError\` gives retryable/rate-limited failures stable codes without exposing raw provider responses.

Use \`await assert_incremental_source_conforms(source, full_request=..., incremental_request=...)\` from \`d2d.testing.conformance\`. Either request may be omitted only when the source explicitly declares that capability unsupported. The helper replays each page with the same idempotency key, follows provider-owned cursors, enforces page/timeout bounds, and validates source/snapshot/provenance binding. The caller supplies real fixture cursors and watermarks; the testkit never invents them.

The protocol is intentionally provider-neutral. No SDK, connector implementation, credential store, checkpoint database, scheduler, or hosted sync service is included.

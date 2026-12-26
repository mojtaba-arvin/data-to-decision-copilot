# ADR 0003: Public adapter protocols and conformance

- Status: Partial implementation merged in PR #265; #266, #267 and #269 are implemented. Parent #249 remains open for #268 and the complete adapter-swap acceptance.
- Date: 2026-12-03
- Depends on: ADR 0001, ADR 0002, public Engine API in #248.

## Decision

Keep one Python distribution and define structural adapter contracts in `d2d.protocols`. Do not require third-party adapters to inherit from internal base classes or install a framework plugin registry.

The public contracts are:

| Protocol | Responsibility |
|---|---|
| `DataSource` | Bounded metadata discovery and deterministic schema snapshots |
| `IncrementalSource` | Source identity/capabilities, deterministic source snapshots, bounded full/incremental pages, replay and record provenance |
| `QueryPlanner` | QueryPlan generation bound to a schema fingerprint, with immutable planner identity |
| `QueryExecutor` | Async, parameterized, read-only execution with bounded result metadata |
| `EvidenceReader` | Read and verify persisted evidence |
| `EvidenceStore` | Append, retrieve and verify immutable evidence records |
| `TraceStore` | Append, retrieve, replay and verify traces against linked evidence |
| `QueryHistoryStore` | Append and list metadata-only query history with a declared retention bound |

Backend-neutral result contracts include `QueryExecutionResult`, `EvidenceVerification` and `TraceVerification`.

## Runtime dependency direction

- QueryPlanningRuntime depends on DataSource, QueryPlanner, QueryExecutor and EvidenceStore protocols.
- DecisionRuntime depends on EvidenceReader and TraceStore protocols.
- SQLiteEvidenceStore, SQLiteDecisionTraceStore and SQLiteQueryHistoryStore remain the default local implementations.
- `build_service_with_adapters` assembles the shared orchestration service from explicit source, planner, executor, evidence, trace and history protocols; injected adapter ownership is explicit.
- DuckDBConnector and DuckDBQueryExecutor remain the default query adapters.
- Concrete adapters are assembled by the current application factory; this ADR does not add dynamic plugin discovery or claim that arbitrary adapters can yet be injected through the public Engine constructor.
- The 0.0.2 Engine remains DuckDB-only. Public adapter injection is gated on #249 acceptance and follow-up Engine integration.

## Compatibility

Existing import paths remain usable during migration: DataSource stays defined in connectors.base; QueryPlanner and QueryExecutor remain re-exported from core.query_planning; the legacy EvidenceStore name in core.decision_trace remains a read-only alias for EvidenceReader. New adapters should import contracts from d2d.protocols or the top-level d2d exports.

The new EvidenceStore protocol is the write-capable append/get/verify contract. EvidenceReader is intentionally read-only so trace verification does not require write permissions.

## Conformance testkit

`d2d.testing.conformance` provides dependency-light behavioral checks:

- `assert_data_source_conforms`: stable fingerprint, deterministic discovery, snapshot/list agreement and describe/snapshot agreement.
- `assert_incremental_source_conforms`: stable source/snapshot identity, full/incremental page bounds, cursor ownership, idempotent replay, change capabilities, timeout/cancellation, rate-limit metadata and record provenance.
- `assert_query_planner_conforms`: planner identity/digests, typed QueryPlan and schema binding.
- `assert_query_executor_conforms`: parameter binding, result accounting and rejection of mutating SQL.
- `assert_evidence_store_conforms`: append/read-after-write and full journal verification.
- `assert_trace_store_conforms`: append, read, evidence-aware replay and linked-evidence verification.
- `assert_query_history_store_conforms`: retention-bound metadata, append and read-after-write.

The testkit does not import pytest or any concrete database driver. Adapter authors can call these helpers from pytest, unittest or their own test runner. Built-in DuckDB/SQLite adapters are exercised in `tests/test_adapter_conformance.py`; the provider-neutral incremental source contract is exercised with a deterministic synthetic adapter in `tests/test_source_contracts.py`.

## Remaining #249 acceptance slices

- #266: PlannerProvider and policy engine contracts with explicit injection.
- #267: EventSink and Clock protocols and deterministic injection.
- #268: Adapter isolation capability declarations and opt-in entry-point discovery semantics.
- #269: QueryHistoryStore and explicit dependency-injection / adapter-swap matrix.

The current PR implements the QueryHistoryStore protocol and explicit shared-service injection. PR #269 does not close #249; #268 and full adapter-swap acceptance remain outstanding.

## Explicit non-goals

- No PostgreSQL/MySQL adapter is added in this phase.
- No dynamic plugin registry, entry-point discovery or third-party adapter loading.
- No promise of adapter compatibility until the adapter passes the published conformance suite.
- No tenant identity, resource budgets or host authentication; those remain #236/#252.

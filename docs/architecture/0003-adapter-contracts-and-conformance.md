# ADR 0003: Public adapter protocols and conformance

- Status: Partial implementation candidate in PR #265. Parent #249 remains open; follow-up slices are #266–#269.
- Date: 2026-12-03
- Depends on: ADR 0001, ADR 0002, public Engine API in #248.

## Decision

Keep one Python distribution and define structural adapter contracts in `d2d.protocols`. Do not require third-party adapters to inherit from internal base classes or install a framework plugin registry.

The public contracts are:

| Protocol | Responsibility |
|---|---|
| `DataSource` | Bounded metadata discovery and deterministic schema snapshots |
| `QueryPlanner` | QueryPlan generation bound to a schema fingerprint, with immutable planner identity |
| `QueryExecutor` | Async, parameterized, read-only execution with bounded result metadata |
| `EvidenceReader` | Read and verify persisted evidence |
| `EvidenceStore` | Append, retrieve and verify immutable evidence records |
| `TraceStore` | Append, retrieve, replay and verify traces against linked evidence |

Backend-neutral result contracts include `QueryExecutionResult`, `EvidenceVerification` and `TraceVerification`.

## Runtime dependency direction

- QueryPlanningRuntime depends on DataSource, QueryPlanner, QueryExecutor and EvidenceStore protocols.
- DecisionRuntime depends on EvidenceReader and TraceStore protocols.
- SQLiteEvidenceStore and SQLiteDecisionTraceStore remain the default local implementations.
- DuckDBConnector and DuckDBQueryExecutor remain the default query adapters.
- Concrete adapters are assembled by the current application factory; this ADR does not add dynamic plugin discovery or claim that arbitrary adapters can yet be injected through the public Engine constructor.
- The 0.0.2 Engine remains DuckDB-only. Public adapter injection is gated on #249 acceptance and follow-up Engine integration.

## Compatibility

Existing import paths remain usable during migration: DataSource stays defined in connectors.base; QueryPlanner and QueryExecutor remain re-exported from core.query_planning; the legacy EvidenceStore name in core.decision_trace remains a read-only alias for EvidenceReader. New adapters should import contracts from d2d.protocols or the top-level d2d exports.

The new EvidenceStore protocol is the write-capable append/get/verify contract. EvidenceReader is intentionally read-only so trace verification does not require write permissions.

## Conformance testkit

`d2d.testing.conformance` provides dependency-light behavioral checks:

- `assert_data_source_conforms`: stable fingerprint, deterministic discovery, snapshot/list agreement and describe/snapshot agreement.
- `assert_query_planner_conforms`: planner identity/digests, typed QueryPlan and schema binding.
- `assert_query_executor_conforms`: parameter binding, result accounting and rejection of mutating SQL.
- `assert_evidence_store_conforms`: append/read-after-write and full journal verification.
- `assert_trace_store_conforms`: append, read, evidence-aware replay and linked-evidence verification.

The testkit does not import pytest or any concrete database driver. Adapter authors can call these helpers from pytest, unittest or their own test runner. Built-in DuckDB/SQLite adapters are exercised in `tests/test_adapter_conformance.py`.

## Remaining #249 acceptance slices

- #266: PlannerProvider and policy engine contracts with explicit injection.
- #267: EventSink and Clock protocols and deterministic injection.
- #268: Adapter isolation capability declarations and opt-in entry-point discovery semantics.
- #269: QueryHistoryStore and explicit dependency-injection / adapter-swap matrix.

The current PR implements only the data/query/evidence/trace protocol foundation. Do not close #249 when PR #265 merges.

## Explicit non-goals

- No PostgreSQL/MySQL adapter is added in this phase.
- No dynamic plugin registry, entry-point discovery or third-party adapter loading.
- No promise of adapter compatibility until the adapter passes the published conformance suite.
- No tenant identity, resource budgets or host authentication; those remain #236/#252.

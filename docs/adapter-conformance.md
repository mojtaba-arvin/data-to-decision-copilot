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

## Current implementation limits

This PR does not add PostgreSQL/MySQL adapters, a plugin registry, dynamic entry-point discovery or generic adapter injection into the public Engine facade. The internal shared service factory supports explicit structural adapter injection; the public Engine remains DuckDB-only in 0.0.2. The 0.0.2 public Engine remains DuckDB-only. Adapter injection and its Engine integration are accepted only after these protocols and conformance tests pass; tenant identity, resource budgets and isolation remain #236/#252.

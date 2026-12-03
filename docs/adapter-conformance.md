# Adapter protocols and conformance testkit

The public structural contracts are exported from both `d2d.protocols` and the top-level `d2d` package:

- `DataSource`
- `QueryPlanner` and `QueryPlannerIdentity`
- `QueryExecutor` and `QueryExecutionResult`
- `EvidenceReader` and append-capable `EvidenceStore`
- `TraceStore`
- `EvidenceVerification` and `TraceVerification`

Adapters do not inherit from a base class. They implement the documented methods and result shapes structurally. Importing `d2d.protocols` or `d2d.testing.conformance` does not load DuckDB, FastAPI, Ollama or pytest.

## Run conformance checks

The testkit uses ordinary Python and can be called from pytest, unittest or another runner:

~~~python
from d2d.testing.conformance import assert_data_source_conforms

def test_my_source(my_source):
    report = assert_data_source_conforms(my_source)
    assert "snapshot-stability" in report.checks
~~~

For an async query executor, await `assert_query_executor_conforms(executor, ...)`. Supply dialect-specific SQL, parameters and expected output when the adapter does not use DuckDB's `?` placeholder syntax.

Evidence and trace journal checks accept caller-created, valid Evidence and DecisionTrace fixtures:

- `assert_evidence_store_conforms(store, evidence=evidence)`
- `assert_trace_store_conforms(store, trace=trace, evidence_store=evidence_reader)`

A successful call returns a `ConformanceReport`. Failures raise `ConformanceError` with an adapter name and stable check identifier.

## Contract boundaries

- DataSource must return stable schema fingerprints, deterministic relation discovery, and matching list/describe/snapshot metadata.
- QueryPlanner identity must contain a version and SHA-256 artifact/prompt digests; every QueryPlan must match the supplied schema fingerprint.
- QueryExecutor must bind parameters, return bounded result metadata, and reject mutating SQL.
- EvidenceStore must append, retrieve and verify immutable evidence records. EvidenceReader grants no write access.
- TraceStore must append, retrieve and replay traces only with linked evidence verification, and verify the journal chain.

The built-in DuckDB/SQLite implementations are exercised through the same helpers in `tests/test_adapter_conformance.py`.

## Current implementation limits

This PR does not add PostgreSQL/MySQL adapters, a plugin registry, dynamic entry-point discovery or generic adapter injection into the public Engine factory. The 0.0.2 public Engine remains DuckDB-only. Adapter injection and its Engine integration are accepted only after these protocols and conformance tests pass; tenant identity, resource budgets and isolation remain #236/#252.

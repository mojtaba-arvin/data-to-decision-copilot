# Optional PostgreSQL storage adapter

- Status: implementation foundation; not a qualified distributed deployment.
- Related: #276, #443, ADR 0026.
- Default topology: embedded DuckDB + SQLite, one active process per tenant storage root.

## Installation

The PostgreSQL driver is optional and is not installed by the default package. Install it separately when selecting the PostgreSQL profile:

```sh
pip install 'psycopg[binary]>=3.2,<4'
```

The embedded/local profile does not import or require psycopg.

## Current adapter surface

`d2d.storage.create_postgres_storage_adapters(...)` creates or acquires one tenant's PostgreSQL lease, starts a lease-renewal keeper, and returns Evidence, DecisionTrace, and Query History adapters. Those adapters implement the existing runtime protocols and can be passed to `build_service_with_adapters`; the default `build_service` and tenant pool continue to use SQLite.

`d2d.storage.PostgresFencedStore` provides:

- Idempotent schema application for schema version 1.
- One-time tenant authority initialization.
- Lease acquisition with monotonically increasing owner generation.
- Lease renewal for the exact current token.
- A transaction context that locks the tenant fence row with `SELECT ... FOR UPDATE`, rechecks the lease using PostgreSQL time after acquiring the lock, and holds the lock until commit/rollback.
- Fenced append and tenant-scoped read/count operations for Evidence, DecisionTrace, and metadata-only Query History.
- Query-history retention in the same transaction as the append.
- Append-only database triggers for Evidence and DecisionTrace records.
- Runtime protocol adapters for EvidenceStore, TraceStore, and QueryHistoryStore.
- A lease keeper that renews the owner lease and fails adapter calls closed after renewal failure.
- An offline migration API for verified, full genesis-based SQLite Evidence, DecisionTrace, and Query History snapshots. It preserves sequence numbers and SHA-256 chain links, imports all three streams in one fenced transaction, records a path-redacted source manifest, and rejects duplicate or changed imports.

A caller must obtain the token from the trusted server-side authority path. Never accept tenant IDs, owner IDs, authority epochs, or generations from an untrusted client as proof of ownership. The Python token object is an internal capability, not a credential or signed token.

## Safety boundary

These adapters can be injected through the existing `build_service_with_adapters` factory, but the default `build_service`, CLI, and `TenantServicePool` remain SQLite-backed. This is intentionally opt-in.

Evidence and trace verification checks checkpoint-linked SHA-256 chains, canonical record digests, model integrity, and trace-to-evidence links. Migration accepts full genesis-based SQLite snapshots. If the source pair has been rotated, first reconstruct the full pair with the verified paired-archive restore workflow; a non-genesis active segment without its verified archive is rejected. Query History imports metadata only and checks that its source row count fits the requested PostgreSQL retention bound.

Do not enable multiple application replicas, switch a tenant's authority, or claim PostgreSQL production readiness from these adapters alone. In particular, they do not yet provide:

- An offline SQLite-to-PostgreSQL import with count/hash/order verification and rollback.
- Checkpoint-aware hash-chain compatibility and paired journal archive/rotation behavior.
- Atomic coordination of paired journal rotation and all recovery/backup state.
- The artifact staging/publishing worker and complete outbox reconciliation lifecycle.
- Authority-epoch rotation and qualified PostgreSQL failover/network-partition recovery.

No dual writes are introduced. The existing embedded profile remains unchanged and supported. External artifact publication is not part of a PostgreSQL transaction; it must use immutable staged objects and a transactional outbox with idempotent reconciliation.

## Runtime injection

The factory returns one tenant's three adapters and lease keeper. Keep the returned object alive for the lifetime of the service and close it during shutdown:

```python
from d2d.storage import create_postgres_storage_adapters

storage = create_postgres_storage_adapters(
    postgres_dsn,
    tenant_id=trusted_tenant_id,
    max_history_records=500,
    lease_seconds=3600,
)
service = build_service_with_adapters(
    source=source,
    executor=executor,
    evidence_store=storage.evidence_store,
    planner=planner,
    source_id="analytics-catalog",
    history_store=storage.history_store,
    trace_store=storage.trace_store,
    close_history_store=True,
)
```

The tenant ID and owner/authority identity must come from trusted server-side identity and configuration, never request-body fields. The lease keeper is owned by `history_store.close()` and stops renewing on service shutdown.

## Offline SQLite migration

Create quiesced, full SQLite snapshots of the Evidence journal, DecisionTrace journal, and Query History database. For rotated journals, first restore the complete paired archive chain to new full databases using the existing verified restore workflow. Do not pass an active non-genesis tail without its archive chain. The migration fingerprints each database and any committed WAL file, copies them to a private temporary directory, and performs all verification and reads against those private copies. It rejects symlink/non-regular inputs and detects source changes during copying; shared-memory files are not treated as durable database content. The original snapshots are never opened for writing, modified, or deleted.

```python
from d2d.storage import migrate_sqlite_journals_to_postgres

migration = migrate_sqlite_journals_to_postgres(
    evidence_snapshot,
    trace_snapshot,
    query_history_snapshot,
    store=storage.store,
    token=storage.current_token(),
    max_history_records=500,
)
```

The migration manifest contains source SHA-256 digests, schema versions, checkpoint identities, and record counts, but no source paths or record contents. The same snapshot is idempotent; a changed snapshot or a different manifest cannot be imported into a non-empty tenant. Evidence, DecisionTrace, Query History, counters, checkpoints, and the migration manifest commit in one tenant-fenced PostgreSQL transaction. Any validation or insert failure rolls back the entire import.

## Integration tests

The PostgreSQL integration suite uses a disposable PostgreSQL 17 database:

```sh
D2D_TEST_POSTGRES_DSN='postgresql://postgres:postgres@127.0.0.1:5432/d2d_fencing' \
  python -m pytest -q tests/test_postgres_fenced_storage.py
```

The tests cover repeatable schema setup, all three relational streams, sequence rollback on failed inserts, query-history retention, stale-owner rejection, and row-lock serialization across lease transfer.

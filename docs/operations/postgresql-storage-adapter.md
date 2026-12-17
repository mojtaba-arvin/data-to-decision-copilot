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

A caller must obtain the token from the trusted server-side authority path. Never accept tenant IDs, owner IDs, authority epochs, or generations from an untrusted client as proof of ownership. The Python token object is an internal capability, not a credential or signed token.

## Safety boundary

These adapters can be injected through the existing `build_service_with_adapters` factory, but the default `build_service`, CLI, and `TenantServicePool` remain SQLite-backed. This is intentionally opt-in.

Evidence and trace verification currently checks contiguous sequence, canonical record digests, model integrity, and trace-to-evidence links. It does not yet provide the SQLite journals' complete checkpoint/hash-chain/archive anchoring behavior.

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

## Integration tests

The PostgreSQL integration suite uses a disposable PostgreSQL 17 database:

```sh
D2D_TEST_POSTGRES_DSN='postgresql://postgres:postgres@127.0.0.1:5432/d2d_fencing' \
  python -m pytest -q tests/test_postgres_fenced_storage.py
```

The tests cover repeatable schema setup, all three relational streams, sequence rollback on failed inserts, query-history retention, stale-owner rejection, and row-lock serialization across lease transfer.

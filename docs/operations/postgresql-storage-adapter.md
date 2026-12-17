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

`d2d.storage.PostgresFencedStore` provides:

- Idempotent schema application for schema version 1.
- One-time tenant authority initialization.
- Lease acquisition with monotonically increasing owner generation.
- Lease renewal for the exact current token.
- A transaction context that locks the tenant fence row with `SELECT ... FOR UPDATE`, rechecks the lease using PostgreSQL time after acquiring the lock, and holds the lock until commit/rollback.
- Fenced append operations for Evidence, DecisionTrace, and metadata-only Query History.
- Query-history retention in the same transaction as the append.
- Append-only database triggers for Evidence and DecisionTrace records.

A caller must obtain the token from the trusted server-side authority path. Never accept tenant IDs, owner IDs, authority epochs, or generations from an untrusted client as proof of ownership. The Python token object is an internal capability, not a credential or signed token.

## Safety boundary

This adapter is a first relational vertical slice, not yet a replacement for the existing runtime stores. It is not wired into the production application service graph and does not implement full adapter read/verify/replay/backup/restore interfaces.

Do not enable multiple application replicas, switch a tenant's authority, or claim PostgreSQL production readiness from this adapter alone. In particular, it does not yet provide:

- An offline SQLite-to-PostgreSQL import with count/hash/order verification and rollback.
- Full Evidence and DecisionTrace read, verify, replay, and checkpoint compatibility.
- Atomic coordination of paired journal rotation and all recovery/backup state.
- The artifact staging/publishing worker and complete outbox reconciliation lifecycle.
- Authority-epoch rotation and qualified PostgreSQL failover/network-partition recovery.

No dual writes are introduced. The existing embedded profile remains unchanged and supported. External artifact publication is not part of a PostgreSQL transaction; it must use immutable staged objects and a transactional outbox with idempotent reconciliation.

## Integration tests

The PostgreSQL integration suite uses a disposable PostgreSQL 17 database:

```sh
D2D_TEST_POSTGRES_DSN='postgresql://postgres:postgres@127.0.0.1:5432/d2d_fencing' \
  python -m pytest -q tests/test_postgres_fenced_storage.py
```

The tests cover repeatable schema setup, all three relational streams, sequence rollback on failed inserts, query-history retention, stale-owner rejection, and row-lock serialization across lease transfer.

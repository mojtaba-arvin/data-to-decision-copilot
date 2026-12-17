# Optional PostgreSQL storage adapter

- Status: opt-in PostgreSQL relational runtime profile; not a qualified distributed deployment.
- Related: #276, #443, #448, ADR 0026.
- Default topology: embedded DuckDB + SQLite, one active process per tenant storage root.

## Installation

The PostgreSQL driver is optional and is not installed by the default package. Install it separately when selecting the PostgreSQL profile:

```sh
pip install 'psycopg[binary]>=3.2,<4'
```

The embedded/local profile does not import or require psycopg.

## Current adapter surface

`d2d.storage.create_postgres_storage_adapters(...)` creates or acquires one tenant's PostgreSQL lease, starts a lease-renewal keeper, and returns Evidence, DecisionTrace, and Query History adapters. Those adapters implement the existing runtime protocols. The default profile remains embedded DuckDB + SQLite; when explicitly selected, `build_service` and `TenantServicePool` can construct the PostgreSQL adapters without a dual-write period.

`d2d.storage.PostgresFencedStore` provides:

- Idempotent schema application and v1-to-v2 journal-integrity upgrade.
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

The embedded DuckDB + SQLite profile remains the default. The CLI's `query` and `schema` commands accept an explicit `--storage-backend postgres`; REST `serve` accepts it only with both the protected `--identity-file` and `--tenant-resources` registries, so `TenantServicePool` retains its local process-owner lock. The standalone MCP host does not support this profile. Missing DSN, tenant identity, schema, connection, or fencing acquisition fails closed; the CLI never silently falls back to SQLite.

Evidence and trace verification checks checkpoint-linked SHA-256 chains, canonical record digests, model integrity, and trace-to-evidence links. Migration accepts full genesis-based SQLite snapshots. If the source pair has been rotated, first reconstruct the full pair with the verified paired-archive restore workflow; a non-genesis active segment without its verified archive is rejected. Query History imports metadata only and checks that its source row count fits the requested PostgreSQL retention bound.

Do not enable multiple application replicas, switch a tenant's authority, or claim PostgreSQL production readiness from these adapters alone. In particular, they do not yet provide:

- Paired journal archive rotation and authoritative archive-head coordination in PostgreSQL.
- Atomic coordination of journal rotation, backup, restore, and recovery state.
- The artifact staging/publishing worker and complete outbox reconciliation lifecycle.
- Authority-epoch rotation and qualified PostgreSQL failover/network-partition recovery.

No dual writes are introduced. The existing embedded profile remains unchanged and supported. External artifact publication is not part of a PostgreSQL transaction; it must use immutable staged objects and a transactional outbox with idempotent reconciliation.

## Runtime profile selection

The PostgreSQL driver remains optional. From a source checkout, install it only when selecting this profile:

```sh
python -m pip install 'psycopg[binary]>=3.2,<4'
```

The published 0.1.0 package predates this runtime integration. The default embedded/local profile does not import or require psycopg.

For a one-shot CLI query, provide the DSN through a server-side environment variable and the tenant ID as trusted operator configuration:

```sh
d2d query --catalog ./analytics.duckdb --storage-backend postgres \
  --postgres-tenant-id tenant-a --question "count rows in orders"
```

The default DSN variable is `D2D_POSTGRES_DSN`; change only its *name* with `--postgres-dsn-env`. Never place credentials in command-line arguments. The default lease duration is 30 seconds and can be changed with `--postgres-lease-seconds` (1-3600). A single-tenant query/schema command requires an explicit tenant ID. REST serving derives tenant IDs from the protected tenant resource map after verifying that it matches the identity registry.

For REST serving, use the protected identity registry and tenant resource map together:

```sh
d2d serve --identity-file ./identities.json \
  --tenant-resources ./tenants.json --storage-backend postgres
```

The tenant ID is resolved from the protected resource registry after authenticated Engine context selection. Do not send tenant IDs, owner IDs, authority epochs, or generations in request bodies. Owner identity and initial authority epoch are generated server-side. The pool keeps its local process-owner lock, and the PostgreSQL lease independently rejects a second active owner. A clean shutdown stops lease renewal; the lease remains valid until expiry, so a replacement process may need to wait up to the configured lease duration before acquiring it.

This profile fences only Evidence, DecisionTrace, and Query History. The DuckDB source catalog remains read-only and local; archive publication, paired rotation, backup, restore, and authority recovery are not yet coordinated by PostgreSQL. Do not use the SQLite recovery/rotation commands as PostgreSQL backup or recovery procedures.

Before switching a tenant with existing SQLite files, stop every SQLite writer and keep it stopped through the cutover, then run the verified import. At startup, if any of the three SQLite source databases or sidecars exists, all three must exist and their current snapshot digests must match the sole verified migration manifest stored for that tenant in PostgreSQL. Missing manifests, partial source sets, or any post-import SQLite write make startup fail closed. The startup check is not a substitute for quiescing legacy writers while the service is running. A new tenant with no SQLite source files may initialize an empty PostgreSQL profile. After a verified import, all three source files may be moved or removed together once separately archived.

Multi-replica/active-active remains disabled pending #276 and follow-up gates #449-#451. The standalone MCP host is intentionally unsupported until it has a trusted tenant-pool lifecycle.

## Runtime injection

The factory returns one tenant's three adapters and lease keeper. For a manually assembled service, keep the returned object alive and close it during shutdown. The built-in `build_service(storage_backend="postgres", ...)` path retains the lease keeper through the history adapter's close callback and closes it with the service:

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

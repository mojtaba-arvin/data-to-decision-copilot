# Optional PostgreSQL storage adapter

- Status: opt-in PostgreSQL relational runtime profile; not a qualified distributed deployment.
- Related: #276, #443, #446, #448, #449, ADR 0026.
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

- Idempotent schema application and v1-to-v4 journal-integrity/outbox/recovery upgrade.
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

Do not enable multiple application replicas, switch a tenant's authority, or claim distributed PostgreSQL readiness from these adapters alone. The current PostgreSQL profile now includes PostgreSQL-native paired Evidence/DecisionTrace rotation, digest-bound immutable paired manifests, verified PostgreSQL backup/restore, restartable recovery, and authority-epoch rotation. The remaining capability limits are:

- Physical cross-host partition, distinct simultaneous application owners, split-brain prevention, and managed-service failover are not qualified by the same-runner software workflow.
- Remote S3/object-store publication and recovery semantics remain unqualified; the current outbox is local-filesystem only.
- The exact storage/network topology and image must be qualified before any multi-replica deployment is advertised.

No dual writes are introduced. The existing embedded profile remains unchanged and supported. The filesystem outbox stages immutable objects outside PostgreSQL, commits the outbox intent and pending-head reservation in one fenced transaction, publishes with a digest-verified no-overwrite link, then advances the published head and acknowledges the event in a second fenced transaction. PostgreSQL and filesystem operations are not represented as one cross-resource transaction.

## PostgreSQL artifact outbox (#449)

Schema v3 adds `d2d_archive_heads` and extends `d2d_artifact_outbox` with an immutable artifact key, retry count, error code, and terminal states. The outbox identity fields are database-protected against mutation or deletion. A tenant has at most one pending archive-head transition. Legacy v2 pending rows without an artifact key are retained as failed with `artifact_key_missing`; the migration never guesses a filesystem path.

The production filesystem publisher is exposed as `d2d.storage.postgres_outbox.PostgresArtifactOutboxPublisher` and is integrated with the existing `create_archive_manifest()` publication boundary through its optional `outbox_publisher`, `event_id`, and `expected_prior_head` arguments.

Publication order:

1. Verify and copy the source artifact into an owner-private, event-keyed staging directory. A crash here leaves an orphan staged file, which reconciliation reports without deleting.
2. In one fenced PostgreSQL transaction, insert the immutable outbox intent and reserve the next archive-head transition against the expected prior digest.
3. Publish the staged file to its immutable destination with digest verification and no-overwrite semantics. This filesystem operation is outside the PostgreSQL transaction.
4. In a second fenced PostgreSQL transaction, advance the published archive head and mark the outbox event published atomically.
5. On restart, `reconcile_pending()` retries pending staged objects, acknowledges an already-published object after digest verification, and durably marks missing/corrupt/conflicting objects failed. A newer generation in the same authority epoch may adopt a pending intent; a changed authority epoch supersedes it. Unreferenced staged and published files are reported, never automatically deleted.

Use a dedicated owner-private artifact root per tenant. The current adapter is local-filesystem only; no S3/object-store implementation or multi-host filesystem qualification is claimed. Failed events retain an actionable `last_error_code` in PostgreSQL.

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

This profile fences Evidence, DecisionTrace, and Query History; coordinates single-file and paired-journal immutable artifact publication through the PostgreSQL outbox; and provides PostgreSQL-native paired rotation plus verified PostgreSQL backup/restore and authority-epoch recovery. The DuckDB source catalog remains read-only and local. The embedded SQLite rotation and full DuckDB/SQLite runtime backup/restore workflows remain separate single-process procedures; do not use them as PostgreSQL-profile backup or recovery procedures.

Before switching a tenant with existing SQLite files, stop every SQLite writer and keep it stopped through the cutover, then run the verified import. At startup, if any of the three SQLite source databases or sidecars exists, all three must exist and their current snapshot digests must match the sole verified migration manifest stored for that tenant in PostgreSQL. Missing manifests, partial source sets, or any post-import SQLite write make startup fail closed. The startup check is not a substitute for quiescing legacy writers while the service is running. A new tenant with no SQLite source files may initialize an empty PostgreSQL profile. After a verified import, all three source files may be moved or removed together once separately archived.

Multi-replica/active-active remains disabled pending #276 and target-specific external topology qualification. The self-contained software gate in #451 is complete but does not prove physical cross-host/managed-service failover. The standalone MCP host is intentionally unsupported until it has a trusted tenant-pool lifecycle.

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

## Verified PostgreSQL authority recovery

Schema v4 records each authority-recovery transition in the immutable
`d2d_recovery_operations` table. After a PostgreSQL snapshot and its referenced
immutable artifacts have been restored into the recovery database, stop all
application writers and independently verify the exact snapshot SHA-256 and
artifact digests. Build a recovery manifest containing:

- Schema version 4, tenant ID, source authority epoch, and source generation.
- The exact snapshot SHA-256.
- Evidence and DecisionTrace checkpoint sequence/digest pairs.
- The authoritative archive-head digest and event ID (or the genesis head).

After restore, keep all tenant writers stopped and acquire a fresh fenced lease in the restored database (the restored lease must be expired); the acquired generation may be newer than the generation recorded in the backup manifest, but it must remain in the same source authority epoch. Call `PostgresFencedStore.rotate_authority_epoch()` only from the trusted recovery controller after those external restore and digest-verification steps.
The method checks the manifest against the restored PostgreSQL checkpoint and
archive-head rows, records the immutable recovery operation, supersedes pending
outbox work from the prior epoch, and rotates the tenant epoch and generation
inside one fence-row-locked transaction. Pre-restore tokens and publishers are
then rejected. Repeating the same recovery ID and identical manifest is
idempotent; reusing the ID for different snapshot bytes or manifest content is
rejected.

This method is the atomic authority-transition primitive, not a backup utility:
it does not run `pg_dump`/`pg_restore`, copy external artifact bytes, or verify
a caller's filesystem on its behalf. The recovery controller must perform and
verify those steps before invoking it. If the restored checkpoint or archive
head differs from the manifest, the transition fails without changing the
authority epoch. Do not resume tenant writers until the recovery controller
has recorded the successful transition and re-opened the service using the
returned fencing token.

## Integration tests

The PostgreSQL integration suite uses a disposable PostgreSQL 17 database:

```sh
D2D_TEST_POSTGRES_DSN='postgresql://postgres:postgres@127.0.0.1:5432/d2d_fencing' \
  python -m pytest -q tests/test_postgres_fenced_storage.py
```

The tests cover repeatable schema setup, all three relational streams, sequence rollback on failed inserts, query-history retention, stale-owner rejection, and row-lock serialization across lease transfer.


## Verified PostgreSQL recovery bundles (#450)

The optional recovery controller now provides a database-level custom-format backup and restore path:

- `create_postgres_recovery_bundle()` renews the exact active owner lease to cover the configured backup timeout, then holds the tenant fence-row transaction while it runs PostgreSQL 17 `pg_dump`, captures the canonical recovery manifest, and copies every published artifact referenced by the tenant outbox. All cooperating tenant writers wait behind this fence-row lock until the snapshot and artifact capture finish.
- The controller refuses a database containing more than one tenant authority, an unsupported schema version, a pending artifact publication, or a missing/corrupt published artifact. Use a dedicated PostgreSQL database for each tenant authority; this bundle contains the complete database, not a row-filtered multi-tenant export.
- The bundle includes a custom-format database dump, the versioned authority manifest, and the exact immutable artifact bytes with SHA-256 and size metadata. It is published without overwriting an existing destination.
- `verify_postgres_recovery_bundle()` rejects unsafe tar members, duplicate paths, unexpected files, manifest tampering, byte-size/digest mismatches, and unreadable PostgreSQL dumps (`pg_restore --list`).
- `restore_postgres_recovery_bundle()` accepts only a separately provisioned empty PostgreSQL database and an empty artifact directory for the tenant. It verifies the bundle, restores with PostgreSQL 17 `pg_restore`, republishes every immutable artifact without overwriting conflicting bytes, expires only the restored tenant lease while all writers are stopped, acquires a strictly newer generation, and invokes the atomic schema-v4 authority-epoch transition. It returns the new fencing token; do not resume the service until this function returns successfully. A private, fsynced recovery marker binds the tenant, target database, exact bundle digest, and recovery ID. If the controller is interrupted during database restore, it replays the custom dump with `pg_restore --clean`; immutable artifact publication is idempotent; if the authority transaction committed but its response was lost, the immutable recovery-operation row returns the already-rotated token without replaying the restore, but only while the exact recovery owner and generation remain current. If that lease has expired or a later owner has acquired the tenant, recovery refuses to return or impersonate another owner's token; normal service startup must acquire a new owner.

The recovery utilities require the PostgreSQL 17 client programs `pg_dump` and `pg_restore`, plus the optional `psycopg[binary]` dependency. Credentials are passed to PostgreSQL utilities through libpq environment variables, not process arguments.

Example backup:

```python
from d2d.storage import (
    create_postgres_recovery_bundle,
    verify_postgres_recovery_bundle,
)

report = create_postgres_recovery_bundle(
    dsn=postgres_dsn,
    store=storage.store,
    token=storage.current_token(),
    artifact_store=artifact_store,
    output="./backups/tenant-a-2026-12-18.tar.gz",
)
verify_postgres_recovery_bundle(report.path)
```

Example restore (the target database must already exist and be empty):

```python
from d2d.storage import restore_postgres_recovery_bundle

new_token = restore_postgres_recovery_bundle(
    bundle="./backups/tenant-a-2026-12-18.tar.gz",
    target_dsn=recovery_database_dsn,
    artifact_root="./tenant-a-artifacts",
)
```

The PostgreSQL 17 integration round-trip injects process-failure boundaries after database restore, after artifact publication, before the authority commit, and after the authority commit acknowledgement is lost; each retry must converge on the same restored tenant and recovery ID. This qualifies the single-database backup/restore controller and its byte-integrity/epoch-transition path. Separately, the self-contained HA workflow in closed #451 / PR #551 proves same-runner PostgreSQL 17 streaming replication, isolated-client partition, stale-owner rejection, former-primary read-only fencing, and standby promotion. Neither test qualifies physical cross-host routing, distinct simultaneous owners on independent hosts, silent partition recovery without process termination, managed-service failover, multi-tenant cluster restore, or active/active operation. Keep the one-active-process-per-tenant-root restriction until every applicable #276 target-specific gate passes.


## Paired journal artifact integrity at startup

When the PostgreSQL profile is selected, `build_service()` supplies the tenant's
private `postgres-artifacts` subdirectory beneath the tenant's journal
archive directory (or a private directory beside the configured Evidence path) to `create_postgres_storage_adapters()`. Startup
reconciliation resumes durable paired-rotation intents under the current tenant
fence before the service is exposed. Startup then verifies that the authoritative
paired head is internally consistent and, when a rotation exists, that its
digest-bound manifest and both immutable journal artifacts exist and match the
head's Evidence and DecisionTrace checkpoints.

An unresolved pending intent, failed/corrupt reconciliation, missing or corrupt
manifest, or missing/mismatched journal artifact fails startup closed. Orphan
staged events remain non-authoritative and are reported by reconciliation; they
are not silently promoted or deleted. A tenant with no completed rotation must
have a genesis paired head and genesis checkpoints.

This startup gate verifies the latest authoritative pair. It does not connect
the existing embedded SQLite rotation command to PostgreSQL snapshot creation
and does not enable multi-replica/active-active serving. PostgreSQL-native
paired rotation is complete in PR #499 / Issue #479. The embedded
DuckDB + SQLite profile is unchanged, and the PostgreSQL profile remains
single-owner pending the remaining target-specific #276 gates.


## PostgreSQL-native paired rotation

The PostgreSQL profile exposes an explicit maintenance operation on the
application service:

```python
report = service.rotate_paired_journals()
```

The operation first reconciles earlier intents and verifies the current
authoritative head. It then reads both unarchived journal tails and their
checkpoints in one fenced PostgreSQL transaction, validates every record and
entry hash, and writes deterministic JSONL segment artifacts for both streams.
An empty partner tail is represented by an empty immutable artifact so the
Evidence and DecisionTrace pair always shares one rotation identity and
checkpoint boundary. The publisher stages the pair and canonical manifest,
verifies all three immutable files, and advances both checkpoints and the
paired head in one PostgreSQL fence transaction.

If another writer changes the head/checkpoints after the snapshot, the
compare-and-swap reservation rejects the stale snapshot. A retry reconciles any
durable pending intent before creating a new pair. The operation never calls
the embedded SQLite rotation coordinator and never replaces or deletes active
SQLite files. PostgreSQL journal rows are retained; archive-prefix pruning and
multi-replica/active-active serving remain disabled.

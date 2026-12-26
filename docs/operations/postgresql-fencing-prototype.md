# PostgreSQL fencing transaction prototype

This script remains an executable, test-only proof for the transaction boundary proposed by ADR 0026. It is not the production adapter, migration, or authorization service. The repository now has a separate opt-in PostgreSQL relational profile for Evidence, DecisionTrace, and Query History; that runtime slice is documented in [the PostgreSQL storage adapter guide](postgresql-storage-adapter.md) and is not multi-replica-qualified.

## What it exercises

The script uses independent psql processes against a real PostgreSQL server and checks:

1. A paused generation-1 process cannot append after generation 2 has been durably activated.
2. A stale writer that already holds the tenant row lock linearizes before a new owner; the new owner must wait for that transaction to finish before activating generation 2.
3. A token from a prior authority epoch is rejected.
4. An expired lease is rejected using PostgreSQL clock_timestamp() rather than a client clock.
5. A live lease can be renewed, an active lease cannot be stolen, and acquisition after expiry advances the generation monotonically across independent psql connections.
6. Killing the psql client while it holds the fence-row lock does not by itself prove server-side transaction termination. The harness explicitly terminates the orphaned PostgreSQL backend, verifies that its row lock is released, then proves a replacement process acquires the next generation and the old token is rejected.
7. A fenced tenant mutation and its artifact outbox intent commit in one PostgreSQL transaction. A staged artifact whose intent transaction rolls back remains unreferenced; an intent committed before a simulated publisher crash is recovered by a second worker; duplicate publication is idempotent; and a stale publisher cannot advance the authoritative archive head after generation handoff.

The apply_fenced_mutation function acquires the tenant fence row with SELECT FOR UPDATE, validates the epoch, generation, owner, and lease, and inserts the durable mutation in the same transaction. The test deliberately keeps the fence row and mutation table in one PostgreSQL database; it does not prove atomicity across PostgreSQL, DuckDB, SQLite journals, filesystem artifacts, or object storage.

## PostgreSQL restart and paused-owner qualification

The dedicated PostgreSQL workflow now also:

- Runs an adapter-level independent-process test in which a writer pauses while holding the tenant fence transaction, its PostgreSQL backend is terminated, a newer generation is acquired, and the original process resumes on a fresh connection. Its old token must be rejected and its logical record must remain absent.
- Restarts the actual PostgreSQL 17 service container after writing tenant data, waits for readiness and lease expiry, then proves persisted state survives, the new owner advances the generation, and the pre-restart token cannot write.
- Uses a deterministic TCP fault proxy to disconnect a paused adapter process, waits for PostgreSQL to release the backend, activates a newer generation through the direct administrative connection, heals the proxy, and proves the resumed process cannot commit through a fresh connection.

These are deterministic single-primary restart and connection-disconnect/reconnect tests. The adapter-level silent TCP blackhole test keeps both sockets open while dropping traffic, proves the server-side fence-row lock remains held, terminates the blocked owner, and only then permits a successor generation to commit. This is a same-runner fault proxy, not a separate-host firewall partition. A bounded four-process workload test concurrently appends 48 independently identified Evidence records under one active generation and verifies contiguous sequences, durable record count, and the Evidence hash chain. In addition, the PostgreSQL 17 qualification runs six independent writer processes for five minutes with short leases and verifies renewal/serialization under one active generation (PR #475). These tests strengthen single-primary same-owner concurrency evidence but do not qualify sustained production load, distinct simultaneous owners, or multiple application replicas. The tests still do not simulate PostgreSQL standby promotion, split-brain failover, or cloud-managed database failover. Those topologies remain unsupported and multi-replica serving remains disabled until the rest of #276 is qualified.
## Run locally

Requirements: Docker, Python 3.13+, and the PostgreSQL psql client.

On macOS, install the client if needed:

    brew install libpq
    export PATH="$(brew --prefix libpq)/bin:$PATH"

Start an isolated PostgreSQL 17 container:

    docker run --detach --rm --name d2d-pg-fencing \
      --env POSTGRES_DB=d2d_fencing \
      --env POSTGRES_USER=postgres \
      --env POSTGRES_PASSWORD=postgres \
      --publish 5432:5432 postgres:17-alpine

    until docker exec d2d-pg-fencing pg_isready -U postgres -d d2d_fencing; do
      sleep 1
    done

    PGHOST=127.0.0.1 PGPORT=5432 PGDATABASE=d2d_fencing \
    PGUSER=postgres PGPASSWORD=postgres \
      python scripts/postgres_fencing_prototype.py

    docker rm --force d2d-pg-fencing

The test drops and recreates only its prototype tables and functions in the supplied database. Use a disposable database, never a production database.

## CI

The optional PostgreSQL fencing prototype workflow runs on relevant pull requests, matching pushes to main, or manual dispatch. It does not add a required check to the default package CI and does not change runtime dependencies.

## Explicit non-goals

- The prototype itself is not a production adapter. The separate opt-in runtime profile now persists Evidence, DecisionTrace, and Query History through fenced PostgreSQL adapters and verifies migrated SQLite source manifests.
- No claim of multi-replica, Active/Active, or distributed deployment support.
- The prototype's artifact outbox remains an isolated test model. Production code implements the single-file PostgreSQL outbox publisher and authoritative archive-head compare-and-swap (#449), verified PostgreSQL 17 backup/restore bundles and authority-epoch recovery (#450/#468), PostgreSQL-native paired Evidence/DecisionTrace rotation with immutable segment/manifest publication and a fenced paired-head/checkpoint transaction (#479 / PR #499), and the self-contained PostgreSQL 17 partition/replication/standby-promotion software qualification (PR #551 / closed #451). These production capabilities are not implemented by this prototype script. The paired-rotation path does not convert embedded SQLite rotation or the embedded DuckDB/SQLite runtime bundle into one PostgreSQL transaction, and remote object storage remains unqualified. Physical cross-host and managed-service failover qualification remains target-specific under #276.
- No change to the one-active-process-per-tenant-root default.

The prototype is supporting evidence for the narrow PostgreSQL transaction contract only. It does not qualify the full production topology or remove any remaining ADR 0026 gates. Network firewall partition between hosts, standby promotion, split-brain prevention, managed-service failover, sustained production-load behavior beyond the bounded five-minute soak, distinct simultaneous owners, and actual remote object-store semantics are not yet qualified. The independent-process checks include a bounded 4-process/48-write serialization test and a separate six-process/300-second lease-renewal soak; both use one active generation and neither is a multi-owner benchmark. The dedicated workflow covers single-primary PostgreSQL restart, backend disconnect/reconnect, and a same-runner silent TCP blackhole through the production adapter; none of these proves active/active or HA failover. Production outbox reconciliation runs under the current fenced owner: it can retry an immutable staged artifact after a same-epoch owner handoff when the expected archive-head reservation still matches, and marks stale-epoch or conflicting intents superseded. Orphan scans report unreferenced staged/published files; they do not automatically delete them. The filesystem outbox is not atomic with PostgreSQL or S3, and remote object-store semantics remain unqualified.

# PostgreSQL fencing transaction prototype

This is an executable, test-only proof for the transaction boundary proposed by ADR 0026. It is not a production adapter, migration, or authorization service.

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

- No PostgreSQL production adapter or public configuration surface.
- No claim of multi-replica, Active/Active, or distributed deployment support.
- No production-adapter proof for Evidence, DecisionTrace, query history, paired rotation/checkpoints, archives, backups, restore, or recovery. The generic mutation/outbox tables are an isolated model, not the application's existing stores.
- No change to the one-active-process-per-tenant-root default.

Those remain issue #435 acceptance work and must be proven before any production mode or capability claim changes. PostgreSQL server restart/failover, network partition, renewal/expiry races under concurrent load, actual remote object-store semantics, and the production storage adapters are not yet qualified by this prototype. The outbox proof models the external artifact as a local staged file and validates its digest before the PostgreSQL publication transaction; it does not claim atomicity between PostgreSQL and a real filesystem or S3. A stale-generation outbox event remains pending and unpublishable in this prototype; production needs an explicit idempotent supersession/orphan-reconciliation policy for pending events and staged artifacts after owner handoff.

# PostgreSQL high-availability qualification

This is an opt-in destructive qualification for a dedicated, disposable PostgreSQL 17 test environment. It is not part of the default offline CI and must never target a production database.

## What the qualification actually proves

The manually dispatched [PostgreSQL HA qualification workflow](../../.github/workflows/postgres-ha-qualification.yml) has two independent gates:

1. **Cross-host client partition:** two separate GitHub-hosted runner VMs connect to the same isolated PostgreSQL endpoint. The owner runner pauses while holding the tenant fence-row lock and installs an outbound `iptables OUTPUT DROP` rule for the PostgreSQL endpoint. The takeover runner terminates the orphaned backend, expires the old lease, acquires the next generation, and verifies that the owner runner's reconnecting stale token is rejected and no stale Evidence row was committed.
2. **Standby promotion:** the workflow verifies streaming replication of a fenced tenant write, verifies that the former primary is already stopped, demoted, or read-only, promotes the standby with `pg_promote()`, waits for the replicated lease to expire, advances the fencing generation on the promoted node, rejects the pre-promotion token, and accepts a fresh owner write.

The promotion test deliberately fails if the old primary remains writable. PostgreSQL `pg_promote()` does not fence the former primary; promotion without an independent fencing mechanism can create split brain. The old primary must be fenced by the infrastructure failover controller (for example, power/network fencing or a verified read-only demotion) before promotion.

## Environment setup

Create a GitHub Actions environment named `postgres-ha-qualification` and configure these environment secrets:

| Secret | Purpose |
|---|---|
| `D2D_TEST_POSTGRES_DSN` | Disposable PostgreSQL 17 endpoint reachable from both independent runner VMs; the role needs schema/table creation, row updates, and `pg_terminate_backend` for the qualification database. |
| `D2D_TEST_POSTGRES_PRIMARY_DSN` | Disposable streaming primary endpoint for the promotion test. |
| `D2D_TEST_POSTGRES_STANDBY_DSN` | Distinct-host streaming standby endpoint, with `pg_promote` permission. |

The primary and standby must use distinct TCP hostnames and already be configured for streaming replication. The promotion test creates a unique tenant, writes one record, waits until that exact fence row and record are visible on the standby, then promotes it. The former primary must be externally fenced before the workflow reaches the promotion step.

The cross-host test uses two independent runner VMs, not two processes on one machine. The test temporarily blocks outbound TCP traffic from the owner VM to the PostgreSQL endpoint and removes the firewall rules in a `finally` path. Use only a disposable database; the workflow terminates a PostgreSQL backend and updates a tenant lease.

## Run

1. Confirm all three endpoints refer only to disposable qualification infrastructure.
2. Open Actions → PostgreSQL HA qualification → Run workflow.
3. Set `confirm_isolated_test_infrastructure` to true.
4. Review both matrix jobs and the standby-promotion job. A skipped job or absent environment secret is not a pass.

## Acceptance and non-claims

A successful cross-host job proves the tested client-host partition, backend termination, generation handoff, and stale reconnect behavior for that PostgreSQL topology. A successful promotion job proves the tested streaming replica, old-primary fencing mechanism, promotion, and generation handoff. Retain the exact workflow run URL and PostgreSQL version/configuration as qualification evidence.

These tests do not establish support for every managed PostgreSQL service, every failover controller, synchronous durability policy, cross-region partition, sustained production workload, or remote object-store semantics. A passing run does not by itself enable multi-replica serving. #276 remains open until all mutation families, supported topology/storage combinations, outbox/recovery paths, and exact-image acceptance are qualified. The embedded DuckDB + SQLite profile remains single-process, and the optional PostgreSQL profile remains single-owner until the full #276 gate is explicitly accepted.

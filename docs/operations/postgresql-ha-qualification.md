# PostgreSQL high-availability qualification

The repository now has a self-contained, automatically exercised PostgreSQL HA software qualification. It provisions and destroys its own disposable infrastructure; it does not require owner-created Actions secrets or a manually provisioned endpoint.

## Self-contained CI qualification

The [PostgreSQL HA self-contained qualification workflow](../../.github/workflows/postgres-ha-self-contained.yml) runs on pull requests, pushes to `main`, and manual dispatch.

It creates:

- A disposable PostgreSQL 17 primary with streaming replication enabled.
- A distinct PostgreSQL 17 standby initialized with `pg_basebackup` and a dedicated replication role.
- Separate owner and takeover client containers, each with its own Docker network namespace.
- A disposable client image containing the repository package, PostgreSQL driver, test runner, and `iptables`.

The owner client pauses while holding the tenant fence-row lock and installs an outbound TCP firewall drop to the primary. The takeover client remains independently connected, terminates the orphaned backend, advances the lease generation, and verifies that the reconnecting stale owner cannot commit. The workflow then verifies streaming replication, sets `default_transaction_read_only=on` on the former primary and reloads its configuration, then calls PostgreSQL `pg_promote()` to promote the standby, and checks that the promoted node is writable and no longer in recovery.

The workflow uploads `postgres-ha-self-contained.json` and Compose logs as a run-scoped artifact. The evidence explicitly records `physical_cross_host=false` and the deployment properties it does not claim. All containers and the standby volume are removed by the runner script's cleanup trap.

This is a real PostgreSQL replication and TCP-partition test across independent Linux network namespaces, but the namespaces share one GitHub-hosted runner. It is not physical cross-host routing, a managed-service failover-controller qualification, or production RPO/RTO evidence.

## Optional external cross-host qualification

The [external PostgreSQL HA qualification workflow](../../.github/workflows/postgres-ha-qualification.yml) remains available for a deployment-specific test using two independent GitHub-hosted runner VMs and a real disposable PostgreSQL endpoint. It is manual and requires the `postgres-ha-qualification` Actions environment with:

| Secret | Purpose |
|---|---|
| `D2D_TEST_POSTGRES_DSN` | Disposable PostgreSQL 17 endpoint reachable from both runner VMs. |
| `D2D_TEST_POSTGRES_PRIMARY_DSN` | Disposable streaming primary for promotion testing. |
| `D2D_TEST_POSTGRES_STANDBY_DSN` | Distinct-host streaming standby with `pg_promote` permission. |

This external workflow is optional deployment-specific evidence. Missing secrets or an unavailable managed-service endpoint do not block the self-contained software qualification or the currently supported single-owner PostgreSQL profile.

## Standard sustained-load gate

The standard PostgreSQL fencing workflow runs the six-process, five-minute concurrent-writer and frequent lease-renewal workload against its isolated PostgreSQL 17 service container. The external workflow can repeat that soak against its configured remote endpoint when one is available.

## Safety and direct invocation

Both destructive qualification entry points, `scripts/postgres_cross_host_partition.py` and `scripts/postgres_standby_promotion_qualification.py`, independently require `D2D_CONFIRM_DISPOSABLE_POSTGRES_HA=true` before validating endpoints, opening a PostgreSQL connection, or performing any mutation.

The self-contained workflow sets this guard only inside its disposable containers. The external workflow sets it only after the manual dispatch confirmation. Never set it against a production database.

## Acceptance and non-claims

A successful self-contained run proves the tested PostgreSQL 17 streaming replication, independent-client network-namespace partition, backend termination, generation handoff, stale reconnect rejection, former-primary read-only fencing, and standby promotion for that exact run.

Neither workflow establishes support for every managed PostgreSQL service, every failover controller, synchronous durability policy, cross-region partition, sustained production workload, remote object-store semantics, or physical STONITH. A passing run does not enable active/active serving. The optional PostgreSQL profile remains single-owner until the full capability-specific #276 gate and any target-specific deployment qualification are explicitly accepted. The embedded DuckDB + SQLite profile remains single-process.

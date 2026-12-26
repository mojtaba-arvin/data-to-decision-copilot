# Multi-replica coordination contract

Status: **multi-replica/active-active mode is not qualified and must remain disabled**.

This contract separates the supported single-process tenant runtime from the optional PostgreSQL-backed storage profile and from a future multi-replica deployment. A process-local service pool, Linux `flock`, and advisory journal locks are not distributed fencing. The PostgreSQL profile now has a durable authority and fenced relational writes, but its current qualification is still single-primary and single-owner; it does not authorize multiple application replicas.

## Supported deployment profiles today

### Embedded default: DuckDB + SQLite

- One active application process owns a tenant's runtime and its catalog, Evidence, DecisionTrace, query history, archive, backup, restore, and recovery operations.
- A tenant's local SQLite journals and DuckDB catalog must be on storage supported by the single-host deployment guide.
- The runtime pool acquires a service-owned `.d2d-process-owner.lock` with non-blocking Linux `flock`; a competing local process fails startup.
- The process lock and per-journal locks are same-host coordination only. They do not issue distributed leases or fencing tokens.
- Shared network filesystems, multi-host mounts, and active/active replicas are unsupported.

### Optional PostgreSQL-backed profile: fenced single-owner persistence

The source tree contains an opt-in PostgreSQL profile. It is not the default and does not change the published `0.1.0` package's DuckDB-only public Engine contract.

- PostgreSQL issues tenant-scoped owner tokens containing protocol version, authority epoch, monotonically increasing generation, owner identity, and database-time lease expiry.
- The Evidence, DecisionTrace, and Query History adapters validate the current fence inside their PostgreSQL mutation transactions. Lease renewal failure causes the adapters to fail closed.
- The PostgreSQL artifact outbox coordinates immutable local-filesystem archive-manifest publication through staged bytes, digest verification, expected-prior-head reservation, and a fenced authoritative head transition. Filesystem publication is outside the database transaction; reconciliation is idempotent and reports unreferenced artifacts rather than deleting them.
- PostgreSQL-native paired journal rotation snapshots both journal tails under the tenant fence, publishes immutable JSONL segments plus a digest-bound manifest, and advances both checkpoints and the authoritative paired head in one fenced transaction. Startup reconciles pending intents and verifies the authoritative artifact/head pair (PR #499 / Issue #479).
- PostgreSQL recovery bundles verify database and artifact bytes, support restartable restore, and rotate the authority epoch before writes resume after a full authority restore.
- The user-owned DuckDB source catalog remains read-only. The optional profile does not make it a distributed mutable catalog.
- The current PostgreSQL qualification covers a single active owner against one primary: independent-process stale-owner rejection, row-lock serialization, backend termination, service restart, connection loss/reconnect, same-runner silent TCP blackhole, idempotent ambiguous-commit retry, paired-rotation recovery, and a six-process/300-second Evidence lease-renewal soak. PR #551 also provisions a PostgreSQL 17 streaming standby and tests a real client-network-namespace partition, stale-owner rejection, former-primary read-only fencing, and standby promotion. The exact self-contained HA run [51885565146](https://github.com/mojtaba-arvin/data-to-decision-copilot/actions/runs/51885565146) passed with evidence artifact [17886884527](https://github.com/mojtaba-arvin/data-to-decision-copilot/actions/runs/51885565146/artifacts/17886884527). This remains same-runner software evidence, not physical cross-host routing, distinct simultaneous owners on separate hosts, or managed-service failover.

These capabilities are bounded to the PostgreSQL-backed relational path and its local filesystem outbox/recovery implementation. Paired embedded SQLite journal rotation and the embedded DuckDB/SQLite runtime bundle are not transformed into one PostgreSQL transaction. Remote S3/object-store publication is not qualified. The PostgreSQL profile remains single-owner; a second application owner must not be started concurrently against the same tenant.

## Qualification paths and remaining HA work

The self-contained [PostgreSQL HA software qualification workflow](../../.github/workflows/postgres-ha-self-contained.yml) runs automatically on pull requests and pushes to `main`, without owner-created database endpoints or Actions secrets. It provisions disposable PostgreSQL 17 primary/standby containers and separate owner/takeover client network namespaces; verifies streaming replication, a real outbound TCP partition, backend termination, generation handoff, and stale-owner reconnect rejection; then fences the former primary read-only, promotes the standby, and verifies that the promoted node is writable and out of recovery. The successful exact-head run and artifact are linked above. This is same-runner software qualification and is not physical cross-host routing or a managed-service failover-controller test.

The optional [external PostgreSQL HA workflow](../../.github/workflows/postgres-ha-qualification.yml) and [operator runbook](postgresql-ha-qualification.md) remain available for a deployment that explicitly selects a physical cross-host or managed PostgreSQL target. That workflow requires endpoints verified as disposable and must not be run against production. A PostgreSQL read-only demotion is not physical STONITH and does not qualify every managed failover service. Production support still requires topology-specific proof that the old primary cannot accept writes. Do not enable active/active based on same-runner software evidence or on the existence of qualification scripts.

## Coordination authority and fencing

| Contract field | Embedded DuckDB + SQLite default | Optional PostgreSQL profile |
|---|---|---|
| Authority / lease issuer | None; local process-owner lock only | PostgreSQL tenant fence row |
| Monotonic fencing token | None | Authority epoch + generation + owner ID |
| Lease duration / renewal | Not implemented | Database-time lease with renewal keeper |
| Stale-owner rejection | Local process exclusion only | Enforced inside Evidence, DecisionTrace, Query History, and paired-rotation/head PostgreSQL transactions |
| Artifact publication | Local journal/filesystem protocol | Immutable filesystem outbox; single-file and paired-journal manifests advance only through fenced PostgreSQL head transitions |
| Authority restore | Operator-controlled single-process recovery | Verified PostgreSQL recovery bundle and authority-epoch rotation |
| Network partition | Unsupported; stop writes | Same-runner isolated-client namespace TCP partition and stale-owner rejection tested; physical cross-host firewall partition unqualified |
| HA failover | Unsupported | PostgreSQL 17 standby promotion and former-primary read-only fencing pass in same-runner software CI; physical cross-host split-brain prevention and managed-service failover remain unqualified |
| Supported owner count | One active process per tenant root | One active owner per tenant |

A lease check in REST middleware or a tenant pool is not a storage fence. Every authoritative PostgreSQL mutation must lock and validate the tenant fence row in the same transaction as the mutation. A stale transaction that already holds the fence lock serializes before a successor can activate; a stale process that resumes after a newer generation commits must be rejected.

A database transaction cannot atomically commit an arbitrary filesystem or remote-object write. Immutable artifact staging, outbox intent, publication, digest verification, and fenced authoritative-head advancement are separate recoverable steps. Do not describe this as a cross-resource atomic transaction.

## Remaining qualification gates

Multi-replica/active-active remains disabled until all applicable gates are implemented and tested:

- Cross-host firewall/network partition with independent application hosts, proving a stale owner cannot resume writes after authority uncertainty.
- Authority-generation monotonicity and stale-owner rejection across an actual physical cross-host/managed-service primary failover; the self-contained CI exercises PostgreSQL standby promotion only within its same-runner network-namespace topology.
- Split-brain prevention and simultaneous distinct-owner/replica qualification.
- Managed PostgreSQL service failover behavior for each service explicitly claimed as supported; do not infer it from single-primary restart tests.
- Sustained production-load and lease-renewal/expiry race qualification beyond the existing six-process, 300-second same-primary soak; that soak shares one active generation and does not qualify distinct simultaneous owners.
- Recovery and outbox qualification for every supported artifact destination. Current local-filesystem behavior does not imply S3/object-store semantics.
- A complete topology/storage support matrix and exact-image acceptance before any multi-replica enablement.

The self-contained PostgreSQL software qualification is complete in PR #551 and recorded in closed [#451](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/451). The optional secret-backed two-runner workflow remains deployment-specific for physical cross-host/managed-service evidence. The broader capability gate is [#276](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/276); keep multi-replica/active-active disabled until its target-specific requirements pass.

## Operational guidance

Until the remaining gates pass, deploy one active process per tenant data root. Do not horizontally scale REST against shared tenant storage and do not infer active/active safety from tenant partitioning, PostgreSQL adapters, local outbox publication, or successful single-primary recovery.

The default embedded profile remains supported and unchanged. PostgreSQL is optional and self-hostable; no managed provider, Kubernetes dependency, paid coordination service, or external operator is mandatory for the base product.

Customer-specific RPO/RTO, perimeter/network acceptance, and AWS qualification remain separate deployment-target decisions in their own Issues.

# Distributed fencing authority evaluation (Issue #276)

Status: **PostgreSQL is the selected optional durable authority for the bounded single-owner profile; multi-replica/active-active remains unqualified**. The profile includes fenced Evidence, DecisionTrace, and Query History adapters; single-file and paired-journal filesystem outbox publication with fenced authoritative heads; PostgreSQL-native paired rotation; and verified PostgreSQL 17 backup/restore bundles with crash-restartable authority-epoch recovery. Cross-host/standby qualification and remote object-store semantics remain open.

This record narrows the next implementation decision. It does not change the supported deployment topology: one active application process per tenant storage root. A provider is not acceptable merely because it can issue a lease or increment a counter. The authority must be enforceable at every durable mutation boundary, including after a former owner pauses, loses its lease, and later resumes.

## Decision criteria

1. **Monotonicity:** issue a strictly increasing per-tenant generation that survives authority restart, restore, failover, and backup without reuse.
2. **Atomic enforcement:** the fence check and durable mutation must execute in the same transaction at the storage boundary, so the resource atomically rejects a generation older than the current accepted generation. A separate application-side check_lease() followed by a write is a time-of-check/time-of-use race and is not fencing.
3. **Owner binding:** bind tenant, generation, owner identity, authority epoch, and lease expiry. A token supplied by an HTTP client is never proof of ownership.
4. **Fail-closed renewal:** authority timeout, lease loss, ambiguous ownership, partition, and failed renewal stop new mutations. A cached still-valid decision cannot authorize a later write.
5. **Crash and recovery:** prove stale-owner rejection after pause/resume, process kill, authority restart, and network partition; recovery cannot reset or reuse generations.
6. **Storage coverage:** cover catalog writes, Evidence and DecisionTrace appends, history updates, archive publication, backup, restore, and recovery. Partial coverage cannot enable multi-replica mode.
7. **Operational ownership:** document who operates the authority, its availability/failure modes, backup/restore, monitoring, credentials, cost, and supported topology.
8. **Testability:** provide deterministic fault injection and independent-process tests without depending on a live paid service for the default test suite.

## Candidate assessment

| Candidate | Potential strength | Blocking concern / proof required | Current decision |
|---|---|---|---|
| DynamoDB conditional-write authority | Durable conditional generation updates; already an optional integration in this repository | Each target store still needs atomic enforcement of the generation. A DynamoDB check before a DuckDB/SQLite write is not atomic. AWS becomes an operational dependency and requires independent account/region qualification. | Do not select yet |
| PostgreSQL authority | Transactional row locks and durable sequence/counter allocation. The opt-in profile fences Evidence, DecisionTrace, and Query History, verifies the SQLite import manifest/source digests, provides PostgreSQL-native paired journal rotation, and supports PostgreSQL-specific backup/restore with authority-epoch recovery. | It does not coordinate application-owned DuckDB catalog writes (none exist in the serving runtime), the embedded SQLite/DuckDB full-runtime bundle, or remote object-store writes. Filesystem artifact publication remains outside the PostgreSQL transaction. | Implemented for the bounded single-owner profile (#443, #446, #448, #449, #450, #479 / PR #499); not qualified for multi-replica. Embedded mode remains single-process; external failover qualification remains #451. |
| Redis lease/lock | Low-latency coordination primitives | A lease/lock alone is not a durable monotonic fence; asynchronous replication/failover and token persistence need proof. Target stores still need atomic token enforcement. | Reject as a lease-only solution |
| Shared filesystem lock / SQLite lease file | Minimal additional infrastructure | Host/filesystem lock semantics and lease checks do not reject a paused stale owner at every independent store mutation boundary; network filesystems remain unqualified. | Reject for multi-host fencing |
| Dedicated mutation gateway | Can serialize and validate all writes behind one authority boundary | Requires routing every catalog/journal/archive/recovery mutation through the gateway and qualifying its own durability and availability. This is a material product architecture, not a small lease adapter. | Alternative not selected; ADR 0026 recommends PostgreSQL as the authoritative storage boundary instead. |

No lease-only candidate can meet the complete end-to-end requirements while authoritative writes remain split across independent stores and filesystem artifacts. The repository now implements a bounded PostgreSQL single-owner profile: Evidence, DecisionTrace, and Query History use fenced PostgreSQL transactions; paired journal rotation publishes immutable segments and a digest-bound manifest before a fenced paired-head/checkpoint commit (#479 / PR #499); and PostgreSQL-specific backup/restore rotates the authority epoch. The embedded DuckDB + SQLite mode remains the default and its paired rotation/runtime bundle remain local single-process workflows. Remote object-store authority semantics, external failover qualification, and distinct simultaneous-owner safety remain outstanding. Multi-replica/active-active stays disabled.

## Durable mutation inventory

| Mutation family | Current durable target | Required fence point |
|---|---|---|
| Catalog mutation / metadata publication | No application-owned catalog-row mutation in the current serving runtime; persistent user-owned DuckDB catalogs are opened read-only. Full-runtime backup uses a writable DuckDB connection only for CHECKPOINT while the service is stopped. | Keep user catalogs read-only. If application-owned catalog metadata or a derived projection is introduced, route that new write path through the authoritative transaction and record its projection watermark. |
| Evidence append | SQLite journal by default; PostgreSQL `d2d_evidence_records` in the opt-in profile | Same SQLite transaction or PostgreSQL fence-row transaction must compare/validate the owner and commit the append |
| DecisionTrace append | SQLite journal by default; PostgreSQL `d2d_decision_trace_records` in the opt-in profile | Same SQLite transaction or PostgreSQL fence-row transaction must compare/validate the owner and commit the append |
| Query-history update | SQLite journal by default; PostgreSQL `d2d_query_history_records` in the opt-in profile | Same SQLite transaction or PostgreSQL fence-row transaction must compare/validate the owner and commit the append/retention update |
| Journal rotation / checkpoint | Embedded SQLite rotation remains a local multi-phase workflow; PostgreSQL profile uses fenced paired snapshots, immutable segments/manifest, and paired-head/checkpoint transition | PostgreSQL paired rotation and checkpoint transition are implemented in PR #499; embedded remains single-process and filesystem publication remains outside the PostgreSQL transaction |
| Backup | Catalog and journal snapshots plus manifest | Fence must cover snapshot consistency and manifest publication |
| Restore | Recovery target and restored journals | Fence must cover target ownership, replacement, and post-restore generation |
| Archive publication | Local archive tree / optional remote object store | Fence must cover immutable object creation and authoritative head publication |
| Recovery | Journal heads, provenance, and recovery metadata | Recovery must reject a stale generation and must never roll authority state backward |

A fence check performed only in TenantServicePool, REST middleware, or a background lease-renewal task is insufficient. Every mutable row above needs a durable enforcement point. The current source-level call sites and existing transaction/publication boundaries are mapped in the [concrete mutation-path inventory](fencing-mutation-path-inventory.md).

## Implementation sequence

- [x] Preserve the single-process-per-tenant-root restriction and same-host owner lock.
- [x] Inventory the durable mutation families and state the atomic enforcement requirement.
- [x] Map concrete runtime entry points and current transaction/publication boundaries at the reviewed main SHA.
- [x] Recommend PostgreSQL as the optional authoritative storage boundary for distributed mode; keep embedded mode unchanged.
- [x] Implement the optional PostgreSQL schema, fenced Evidence/DecisionTrace/Query History adapters, and verified SQLite import manifest (#443, #446).
- [x] Expose explicit runtime selection through the service builder, CLI query/schema commands, and authenticated REST tenant pool (#448).
- [x] Implement the production filesystem outbox publisher and authoritative artifact-head compare-and-swap for single-file archive manifests (#449).
- [x] Implement PostgreSQL-native paired Evidence/DecisionTrace rotation, digest-bound manifest publication, idempotent startup reconciliation, and fenced paired-head/checkpoint compare-and-swap (#479 / PR #499).
- [x] Implement verified PostgreSQL backup/restore orchestration, immutable artifact-byte verification, restartable restore phases, and authority-epoch recovery (#450), merged in [PR #468](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/468). Exact-head PostgreSQL 17, Docker acceptance, and post-merge main workflows passed. This does not claim a consistent snapshot across the separate embedded DuckDB/SQLite stores.
- [ ] Qualify failover, partition, lease-expiry, and authority-epoch rotation (#451). Merged evidence includes the silent TCP blackhole proof in PR #466, a bounded 4-process/48-write Evidence serialization test in PR #470, and a six-process/300-second single-primary lease-renewal soak in PR #475. Cross-host firewall partitions, standby promotion, split-brain prevention, distinct simultaneous owners, managed-service failover, and sustained production-load qualification beyond that soak remain open.
- [ ] Qualify the exact external topology and any additional artifact destination before advertising multi-replica support; the PostgreSQL profile remains single-owner until #451 and all applicable #276 gates pass.
- [ ] Complete cross-host independent-process stale-owner, pause/resume, lease-expiry, authority-restart, partition, crash, and recovery qualification through #451; same-primary stale-owner, restart, connection-loss, and crash-recovery cases are already covered by merged tests.
- [ ] Qualify the exact storage/filesystem topology and only then consider enabling multiple replicas.

## Safety rule

Until every unchecked item above passes, the supported topology remains **one active process per tenant storage root**. Do not enable active/active, shared network filesystems, or horizontal REST replicas against a shared tenant volume. This evaluation does not close Issue #276.
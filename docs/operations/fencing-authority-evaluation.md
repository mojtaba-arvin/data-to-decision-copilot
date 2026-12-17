# Distributed fencing authority evaluation (Issue #276)

Status: **evaluation contract only; no provider selected and no multi-replica capability implemented**.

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
| PostgreSQL authority | Transactional row locks and durable sequence/counter allocation | A separate PostgreSQL transaction cannot atomically fence writes to independent DuckDB/SQLite files. A PostgreSQL-backed storage gateway or co-located durable mutation service would be a larger architecture change. | Do not select yet |
| Redis lease/lock | Low-latency coordination primitives | A lease/lock alone is not a durable monotonic fence; asynchronous replication/failover and token persistence need proof. Target stores still need atomic token enforcement. | Reject as a lease-only solution |
| Shared filesystem lock / SQLite lease file | Minimal additional infrastructure | Host/filesystem lock semantics and lease checks do not reject a paused stale owner at every independent store mutation boundary; network filesystems remain unqualified. | Reject for multi-host fencing |
| Dedicated mutation gateway | Can serialize and validate all writes behind one authority boundary | Requires routing every catalog/journal/archive/recovery mutation through the gateway and qualifying its own durability and availability. This is a material product architecture, not a small lease adapter. | Viable architecture candidate; not selected |

No candidate currently meets the complete end-to-end requirements with the existing DuckDB catalog and separate SQLite journals. The next design decision must therefore be about **where durable writes are enforced**, not merely which service issues lease IDs.

## Durable mutation inventory

| Mutation family | Current durable target | Required fence point |
|---|---|---|
| Catalog mutation / metadata publication | No application-owned catalog-row mutation in the current serving runtime; persistent user-owned DuckDB catalogs are opened read-only. Full-runtime backup uses a writable DuckDB connection only for CHECKPOINT while the service is stopped. | Keep user catalogs read-only. If application-owned catalog metadata or a derived projection is introduced, route that new write path through the authoritative transaction and record its projection watermark. |
| Evidence append | Evidence SQLite journal | Same SQLite write transaction must compare and advance accepted generation |
| DecisionTrace append | DecisionTrace SQLite journal | Same SQLite write transaction must compare and advance accepted generation |
| Query-history update | History SQLite journal | Same SQLite write transaction must compare and advance accepted generation |
| Journal rotation / checkpoint | Journal databases and archive files | Fence must cover checkpoint/head transition and atomic archive publication |
| Backup | Catalog and journal snapshots plus manifest | Fence must cover snapshot consistency and manifest publication |
| Restore | Recovery target and restored journals | Fence must cover target ownership, replacement, and post-restore generation |
| Archive publication | Local archive tree / optional remote object store | Fence must cover immutable object creation and authoritative head publication |
| Recovery | Journal heads, provenance, and recovery metadata | Recovery must reject a stale generation and must never roll authority state backward |

A fence check performed only in TenantServicePool, REST middleware, or a background lease-renewal task is insufficient. Every mutable row above needs a durable enforcement point. The current source-level call sites and existing transaction/publication boundaries are mapped in the [concrete mutation-path inventory](fencing-mutation-path-inventory.md).

## Implementation sequence

- [x] Preserve the single-process-per-tenant-root restriction and same-host owner lock.
- [x] Inventory the durable mutation families and state the atomic enforcement requirement.
- [x] Map concrete runtime entry points and current transaction/publication boundaries at the reviewed main SHA.
- [ ] Choose the write-enforcement architecture before choosing a lease provider.
- [ ] Define a versioned token/owner/authority-epoch contract and crash-safe generation persistence.
- [ ] Implement enforcement in every durable adapter or route all writes through one qualified mutation gateway.
- [ ] Add independent-process stale-owner, pause/resume, lease-expiry, authority-restart, partition, crash, and recovery tests.
- [ ] Qualify the exact storage/filesystem topology and only then consider enabling multiple replicas.

## Safety rule

Until every unchecked item above passes, the supported topology remains **one active process per tenant storage root**. Do not enable active/active, shared network filesystems, or horizontal REST replicas against a shared tenant volume. This evaluation does not close Issue #276.
# Multi-replica coordination contract (design v1)

Status: **multi-replica mode is not qualified and must remain disabled**.

This contract deliberately separates the existing single-process tenant runtime from a future multi-replica deployment. A process-local service pool, the local `flock` process-exclusion guard, and advisory journal locks are not a distributed lease, do not issue fencing tokens, and do not establish safe ownership across hosts or network partitions.

## Supported deployment profile today

- One active application process owns a tenant's runtime and its catalog, Evidence, DecisionTrace, query history, archive, backup, restore, and recovery operations.
- A tenant's local SQLite journals and DuckDB catalog must be on storage supported by the single-host deployment guide.
- A second application process must not be started against the same tenant data directory. The runtime pool acquires a service-owned `.d2d-process-owner.lock` with non-blocking Linux `flock`; a competing local process fails startup.
- This lock is only a same-host process-exclusion guard. It does not issue a lease or fencing token and does not qualify network filesystem semantics.
- Shared network filesystems, multi-host mounts, and active/active replicas are unsupported.
- A process restart is supported only after the previous process has exited and its local journals pass integrity verification.

The application must fail closed when an operator attempts to infer multi-replica safety from tenant partitioning, per-file locks, SQLite transactions, or atomic rename alone.

## Coordination authority and fencing

No distributed coordination authority is implemented in design v1. Consequently there is currently:

| Contract field | v1 status |
|---|---|
| Authority / lease issuer | None |
| Monotonic fencing token | None |
| Lease duration / renewal | Not implemented |
| Stale-owner rejection | Not proven |
| Network partition behavior | Unsupported; must stop writes |
| Shared filesystem guarantees | Not asserted |
| Recovery after owner loss | Operator-controlled single-process recovery only |

A future implementation must introduce a durable authority that issues monotonically increasing fencing tokens per tenant. Every mutation path must present the current token at the storage boundary; checking a lease only in the application process is insufficient because a paused former owner can resume after its lease expires.

The fencing authority must reject stale tokens for catalog writes, Evidence and DecisionTrace appends, history updates, archive publication, backup, restore, and recovery. Token allocation must survive authority restart without reuse. Lease loss, renewal timeout, authority unavailability, and ambiguous ownership must stop all tenant mutations.

## Required topology decision before implementation

1. **Shared local filesystem on one host:** not qualified for multiple application processes. Existing advisory locks serialize only cooperating operations and do not provide end-to-end fencing.
2. **Network filesystem:** unsupported until its locking, durability, cache-coherence, atomic publication, and crash semantics are qualified for the exact product and mount configuration.
3. **Separate coordination/storage service:** preferred candidate for future active/active deployment, but no provider or paid dependency is selected by this contract. The service must own lease issuance and enforce fencing at every durable write boundary.

No Kubernetes requirement is introduced. Deployment orchestration cannot substitute for storage-level fencing.

## Qualification gates

A multi-replica release remains blocked until all of the following are implemented and tested:

- A versioned authority protocol with monotonic per-tenant fencing tokens, bounded leases, renewal, and explicit owner identity.
- Two independent processes concurrently attempting query/evidence writes, journal rotation, backup, restore, and archive publication.
- Process termination at each mutation boundary and restart while the former owner is paused.
- Lease expiry and network-partition simulations proving a stale owner cannot resume writes.
- Crash-safe token persistence and no token reuse after authority restart.
- Exact supported storage/topology matrix and fail-closed diagnostics for unsupported combinations.
- Integrity verification after every adversarial test, with no forked journal heads or conflicting recovery publication.

## Operational guidance

Until those gates pass, deploy one active process per tenant data root. Do not horizontally scale the REST service against a shared volume. If higher availability is required, use an external traffic failover strategy that guarantees the old process is stopped before the replacement is allowed to write; this is an operational constraint, not a claim of automatic fencing.

Customer-specific RPO/RTO, perimeter/network acceptance, and AWS qualification remain separate work in #160, #166, and #215.

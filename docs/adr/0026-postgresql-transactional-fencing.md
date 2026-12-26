# ADR 0026: PostgreSQL transaction boundary for multi-replica tenant fencing

- Status: Accepted (optional PostgreSQL-authoritative persistence architecture; multi-replica enablement remains unqualified)
- Date: 2026-12-16
- Related: #234, #276, #435, #393, #236, ADR 0015, ADR 0016, ADR 0025

## Context

The embedded self-hosted profile has a user-owned DuckDB catalog opened read-only by the serving query path, separate SQLite databases for Evidence, DecisionTrace, and query history, plus filesystem artifacts for journal archives and recovery bundles. Each SQLite adapter owns its own write transaction; embedded paired rotation, archive publication, backup, restore, and recovery remain local multi-step operations rather than one distributed transaction. The opt-in PostgreSQL profile now provides fenced relational writes, a PostgreSQL-native paired Evidence/DecisionTrace rotation coordinator with immutable local artifacts and a digest-bound manifest, and PostgreSQL-specific backup/restore with authority-epoch recovery. Those PostgreSQL capabilities remain single-owner against one primary; they do not convert the embedded SQLite/DuckDB bundle or remote object stores into one transaction. The current serving runtime has no application-owned DuckDB catalog-row mutation path; full-runtime backup opens DuckDB writable only to issue a maintenance CHECKPOINT while the service is stopped. See the [concrete mutation-path inventory](../operations/fencing-mutation-path-inventory.md) for the source-level call sites and current boundaries.

The existing Linux tenant process-owner lock and per-journal advisory locks prevent selected same-host concurrency. They are not distributed leases and do not provide a durable fencing token at the actual commit boundary. A lease check in REST middleware or TenantServicePool followed by a write is a time-of-check/time-of-use race.

The SQLite prototype in `tests/test_sqlite_fencing_prototype.py` proves a narrow property: a generation comparison performed inside the same `BEGIN IMMEDIATE` transaction as a SQLite mutation rejects a paused stale process after a newer generation commits. It does not coordinate independent SQLite databases, DuckDB, or filesystem publication.

## Decision

**Recommend an optional PostgreSQL-backed authoritative storage mode for deployments that require multiple application replicas.** Keep the existing embedded DuckDB + SQLite mode as the default single-process deployment. Do not enable multi-replica mode until the PostgreSQL transaction prototype and all mutation-path tests pass.

PostgreSQL is selected here as a self-hostable transactional storage boundary, not as an external lease provider. It is an optional open-source component that operators can run locally or in their own infrastructure. No managed cloud provider, paid service, or external operator is mandatory.

### 1. One authoritative transaction boundary

In the distributed storage mode, PostgreSQL becomes authoritative for all mutable tenant state:

- Any future application-owned catalog metadata or analytical-projection mutations; the current user-owned DuckDB source catalog remains read-only.
- Evidence records and hash-chain/checkpoint metadata.
- DecisionTrace records and checkpoint metadata.
- Query history and retention/pruning state.
- Journal rotation state, archive generations, and authoritative archive heads.
- Backup/recovery manifests, restore state, and idempotent publication records.
- Tenant ownership and fencing metadata.

If distributed mode introduces an application-owned analytical projection, DuckDB is a rebuildable read projection, not an independent authoritative write store. Its projection watermark must be recorded. A query that requires read-after-write consistency must use the authoritative PostgreSQL state or wait until the DuckDB projection reaches the required watermark. Direct writes to that projection are prohibited. The existing user-owned DuckDB catalog remains a read-only source; no current application catalog-write path is implied by this decision.

The embedded single-process mode remains unchanged and continues to use the current DuckDB + SQLite layout. There is no dual-write period between the two modes.

### 2. Versioned owner and fence contract

The first distributed contract version contains:

| Field | Type | Meaning |
|---|---|---|
| `token_version` | integer | Protocol version; initial value 1 |
| `tenant_id` | canonical tenant identifier | Scope of ownership |
| `authority_epoch` | UUID | Changes after a full authority restore or explicit authority reinitialization |
| `generation` | positive 64-bit integer | Strictly increasing owner generation within an authority epoch |
| `owner_id` | UUID | Server-generated process/instance identity |
| `lease_expires_at` | PostgreSQL timestamp | Expiry evaluated using database time |

A client-supplied tenant ID, owner ID, generation, or token is never proof of authority. The host derives the tenant from authenticated server-side principal state. The storage layer receives an internal owner token created by the authority service.

### 3. Acquire, renew, and mutate

Ownership acquisition runs in a PostgreSQL transaction and atomically increments the tenant generation only when the current lease is absent or expired according to PostgreSQL time. It returns the new generation, current authority epoch, owner ID, and expiry.

Every authoritative mutation transaction must:

1. Begin a PostgreSQL transaction.
2. Lock the tenant's fence row using `SELECT ... FOR UPDATE`.
3. Compare token version, tenant, authority epoch, generation, owner ID, and lease expiry using database time.
4. Reject a mismatch before changing authoritative data.
5. Apply all related relational mutations, append outbox records, and update authoritative checkpoint/head metadata in the same transaction.
6. Commit while retaining the fence-row lock through the commit boundary.

The generation check and mutation therefore share one serialization boundary. If a stale transaction obtains the fence-row lock first, a new owner cannot activate a higher generation until that transaction commits or is terminated. If the new generation commits first, a resumed stale process observes the mismatch and is rejected. This is the intended linearization rule.

Transactions must be short and bounded. Configure statement, lock, and idle-in-transaction timeouts. Lease expiry does not magically preempt a transaction already holding the fence-row lock; lock termination and failover behavior must be tested and documented. A stuck transaction delays ownership transfer rather than permitting overlapping owners.

### 4. Filesystem and object publication through a transactional outbox

A database transaction cannot atomically commit an arbitrary filesystem rename or remote object-store write. Do not claim otherwise.

For archive, backup, and recovery artifacts:

- Write immutable, content-addressed staged artifacts.
- Commit the artifact digest, tenant, generation, expected prior head, and an outbox event in PostgreSQL.
- Publish or verify the immutable artifact idempotently.
- Advance the authoritative manifest/head only in a PostgreSQL transaction that revalidates the current owner generation and expected prior head.
- Treat an artifact that was written by a stale publisher but never referenced by an authoritative manifest as an orphan, not as committed tenant state.
- Garbage-collect only unreferenced artifacts after a conservative retention interval and a verified manifest scan.

A publisher may repeat work after a crash. It must not be able to publish a stale authoritative head. The outbox is the source of truth for pending publication, and recovery reconciles it after restart.

### 5. Backup, restore, and authority epoch

Tenant backup captures a consistent PostgreSQL snapshot and the immutable artifacts referenced by its manifest. The backup must include the manifest generation and content digests.

A tenant-level restore must not restore or roll back the live control-plane fence row. It restores tenant data under a new recovery operation and reconciles the authoritative manifest before writes resume.

A full authority-cluster restore must stop all application writers, restore the database and immutable artifacts, verify the exact snapshot and artifact digests, then rotate the authority epoch to a fresh UUID in a protected recovery transaction before services start. Schema v4's immutable recovery record and `PostgresFencedStore.rotate_authority_epoch()` implement the final authority transition: they compare restored journal checkpoints and archive head to the recovery manifest, supersede prior-epoch pending outbox work, and atomically increment the generation and epoch while holding the tenant fence row. Tokens from the pre-restore epoch are rejected even if a restored generation value is numerically lower. The method is not a backup transport or restore executor; those external restore and byte-verification steps remain the recovery controller's responsibility. The transition fails closed if any manifest check or authority update cannot be committed.

### 6. Operational model

- PostgreSQL is optional and used only by the explicit distributed-storage profile.
- The default Compose quick start and embedded Engine remain dependency-light and single-process.
- The distributed profile documents database sizing, connection pooling, TLS, credentials, backups, restore, monitoring, schema migration, and upgrade compatibility.
- The database is the durable authority. REST replicas are stateless with respect to tenant writes.
- A PostgreSQL outage or ambiguous ownership stops new mutations. No local cache or stale lease may authorize a write.
- No active/active support is claimed until the complete topology, failure modes, and backup/restore procedure are qualified.

## Alternatives considered

| Alternative | Assessment |
|---|---|
| Dedicated mutation gateway over the existing DuckDB + SQLite files | Useful as a future API boundary, but it serializes writes only while every writer routes through it. It remains a single point of failure; gateway failover still needs durable fencing at the underlying commit boundary. It does not make the independent stores atomic. Not selected as the distributed storage authority. |
| Lease provider plus check-before-write | Rejected. A check in DynamoDB, PostgreSQL, Redis, or another authority followed by a separate DuckDB/SQLite write remains a TOCTOU race. |
| Redis lease/lock only | Rejected. A lease or lock does not provide a durable monotonic fence enforced by each target store. |
| Shared filesystem lock or SQLite lease file | Rejected for multi-host operation. Filesystem lock and rename semantics vary; the current local process lock remains same-host exclusion only. |
| Keep DuckDB and three SQLite files and add a generation row to each | Rejected as the final architecture. Each database could fence its own transaction, but there is no atomic cross-database generation advance or commit. Partial success would remain possible during multi-store operations. |
| Make PostgreSQL the only durable authoritative store | Recommended for the optional distributed mode. It provides one transaction and row-lock boundary for relational mutations, with an outbox for external artifacts. |

## Migration plan

1. **Prototype the authority contract.** Build a PostgreSQL integration harness with independent processes. Prove generation acquisition, stale-owner rejection, transaction serialization, lease expiry, owner restart, connection loss, database restart, and authority-epoch rotation.
2. **Map and freeze the persistence ports.** Identify every authoritative write call site in the catalog, Evidence, DecisionTrace, query history, rotation, backup, restore, and recovery. No path may bypass the storage contract.
3. **Implement PostgreSQL schema and adapters.** Keep domain contracts stable. Add schema migrations and a tenant-scoped transaction coordinator. No dual writes.
4. **Implement outbox-backed artifact publication.** Test crash after staging, crash after DB commit, duplicate delivery, stale publisher, orphan cleanup, and manifest compare-and-swap.
5. **Implement offline migration.** Quiesce the current single-process runtime, verify existing journals/catalog, import one consistent snapshot, compare record counts and hashes, then switch the tenant to PostgreSQL authority. Preserve the old stores read-only until verification and rollback windows expire.
6. **Qualify recovery and topology.** Test full-cluster restore with epoch rotation, tenant-only restore, process kill, database failover, network partition, and stale process resumption. Document supported PostgreSQL HA modes separately.
7. **Enable an explicit distributed Compose profile.** Keep the current embedded profile as default. Enable multiple REST replicas only after all previous gates and exact-image acceptance pass.

## Required executable tests before implementation can be called complete

- Two independent processes: old owner pauses before transaction; new generation commits; old owner resumes and is rejected.
- Old owner pauses while holding the fence-row lock; new acquisition cannot commit until the old transaction commits or is terminated.
- Lease expiry, renewal race, owner process kill, connection loss, PostgreSQL restart, and database failover.
- All application-owned catalog metadata/projection writes, if introduced, plus Evidence, DecisionTrace, and query-history writes validate the same fence inside their transaction.
- For the opt-in PostgreSQL profile, paired journal rotation and both checkpoint transitions commit with the authoritative paired head in one fenced transaction (implemented and verified in PR #499); the embedded SQLite rotation remains a separate local workflow.
- Outbox crash points before and after artifact creation and database commit.
- Stale publisher cannot advance an archive/recovery head.
- Tenant restore cannot roll back the live fence; full authority restore rotates epoch before accepting writes.
- No test or deployment mode silently falls back to unfenced writes.

## Consequences

- The current embedded mode remains supported and unchanged.
- Distributed mode requires PostgreSQL operations and a substantial persistence migration.
- DuckDB becomes a derived analytical projection in distributed mode; read-after-write semantics must be explicit.
- External artifact publication is eventually consistent but cannot become authoritative without a fenced PostgreSQL commit.
- The architecture avoids a mandatory managed cloud service and places fencing at the durable transaction boundary.
- The architecture recommendation is accepted for the optional PostgreSQL-authoritative profile; implementation and topology qualification remain governed by the explicit limits below.


## Implementation status and qualification boundary (2026-12-23)

The architecture decision is accepted and the repository now contains an opt-in PostgreSQL-backed persistence profile. The implementation is not equivalent to enabling active/active service replicas.

Implemented repository-owned slices include:

- PostgreSQL tenant fence authority with versioned epoch/generation/owner tokens and commit-time fence-row validation.
- Fenced Evidence, DecisionTrace, and Query History relational adapters, including durable idempotency identities for ambiguous commit retries.
- Explicit opt-in runtime/service-builder/CLI/REST tenant-pool integration; the published 0.1.0 Engine contract and embedded DuckDB + SQLite default remain unchanged.
- Transactional artifact-outbox intent and fenced authoritative local-filesystem archive-head publication.
- PostgreSQL-native paired Evidence/DecisionTrace rotation through one fenced snapshot and paired-head/checkpoint transaction, with immutable JSONL segment artifacts, a digest-bound manifest, idempotent reconciliation, and startup integrity verification (PR #499 / Issue #479).
- Verified PostgreSQL backup/recovery bundles, restartable restore, and authority-epoch rotation.
- Independent-process stale-owner, lock serialization, backend termination, same-runner TCP blackhole, connection loss/reconnect, lost-commit-acknowledgement, bounded four-process/48-write Evidence qualification, and the six-process/300-second single-primary lease-renewal soak.

The code-bearing implementation and exact-head evidence are recorded in #276 and #451 and their merged PR history. The current supported PostgreSQL profile remains **single-owner against one PostgreSQL primary**. The embedded DuckDB + SQLite profile remains **one active process per tenant storage root**. The PostgreSQL profile now includes its own fenced paired journal rotation and PostgreSQL-specific recovery workflow. It does not move the embedded SQLite rotation/backup/restore family into one PostgreSQL transaction, make filesystem publication atomic with PostgreSQL, qualify remote object-store semantics, or make the user-owned DuckDB catalog mutable.

The self-contained PR #551 workflow now proves PostgreSQL 17 streaming replication, isolated-client network partition, stale-owner rejection, former-primary read-only fencing, and standby promotion within independent network namespaces on one GitHub-hosted runner. That is software qualification, not physical cross-host failover. The remaining topology qualification under #276 requires a real two-host client partition, distinct simultaneous owner/replica behavior, monotonic authority generation across an actual primary failover, split-brain prevention, and target-specific managed-service evidence. The optional external workflow and harness are documented in [PostgreSQL HA qualification](../operations/postgresql-ha-qualification.md); it requires explicitly verified disposable endpoints and is not a prerequisite for the supported single-owner profile. A successful `pg_promote()` call without proof that the old primary is stopped, demoted, or read-only is a failure, not split-brain prevention evidence.

This ADR therefore records an accepted storage architecture and its implemented single-owner profile; it does not authorize multi-replica/active-active deployment. That capability remains disabled until every applicable #276 gate, including target-specific physical cross-host and managed-service qualification, is completed and accepted. #451's self-contained software qualification is complete but does not authorize active/active.

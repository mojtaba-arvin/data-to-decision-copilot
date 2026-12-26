# Concrete durable mutation-path inventory

- Scope: protected-main runtime implementation at `d7051db82adfb0af33ddebec4a406729c082577e`, including the opt-in PostgreSQL implementation through PR #499 / Issue #479 and the self-contained HA software qualification in PR #551 / Issue #451. The source-module and mutation-entry-point inventory guard was added in PR #476.
- Related: #276, #393, #435, #479, ADR 0026.
- Status: dual-profile source inventory. The embedded profile remains locally coordinated; the optional PostgreSQL profile has commit-time relational fencing, paired rotation, verified PostgreSQL recovery, and self-contained same-runner HA software qualification, but is not multi-replica-qualified.
- Safety boundary: the supported topology remains one active application process per tenant storage root.

This inventory distinguishes application-owned durable writes from user-owned catalog reads and maintenance operations. The table below describes the embedded DuckDB + SQLite profile. The PostgreSQL section records the implemented opt-in relational profile and its remaining limits. A process lock, lease check, SQLite transaction, atomic rename, or successful backup is not by itself a cross-store fencing guarantee.

## Embedded DuckDB + SQLite write-path inventory

| Family | Runtime entry point and concrete writer | Current durable boundary | Current coverage / gap |
|---|---|---|---|
| Evidence | `CopilotService.query()` calls the query-planning runtime; `src/d2d/core/query_planning.py` persists with `self._evidence_store.append(evidence)`. `SQLiteEvidenceStore.append()` delegates to `_append_unlocked()`. | `journal_write_lock(path)` plus one SQLite `BEGIN IMMEDIATE` transaction; sequence, previous hash, record hash, and journal insert commit together. | Atomic within the Evidence SQLite file only. The store API accepts no authority epoch, owner, generation, or fence token. |
| DecisionTrace | `CopilotService.decide()` invokes `DecisionRuntime.run()` in `src/d2d/core/runtime.py`; the runtime calls `self._trace_store.append(trace)`. `SQLiteDecisionTraceStore.append()` delegates to `_append_unlocked()`. | `journal_write_lock(path)` plus a separate SQLite `BEGIN IMMEDIATE` transaction; trace digest, sequence, prior hash, and journal insert commit together. | Atomic within the DecisionTrace SQLite file only. Evidence and trace are separate databases; there is no shared commit or shared fencing row. |
| Query history | `CopilotService.query()` in `src/d2d/application.py` calls `SQLiteQueryHistoryStore.append()` after the Evidence/query runtime succeeds. | One history-database `BEGIN IMMEDIATE` transaction inserts the history row and, when configured, prunes older rows before commit. | Atomic within query-history SQLite only. It is a later commit than Evidence append; a crash can leave Evidence without the corresponding history row. |
| SQLite schema bootstrap | `SQLiteEvidenceStore.__init__()`, `SQLiteDecisionTraceStore.__init__()`, and `SQLiteQueryHistoryStore.__init__()` create new schemas or perform the explicitly supported query-history 0→1 migration. | Per-database transactions; Evidence and DecisionTrace schema creation use `BEGIN IMMEDIATE`; Query History creates/migrates metadata and updates `PRAGMA user_version` transactionally. | Initialization is not one transaction across the three files. Existing malformed stores fail closed; this is schema integrity, not ownership fencing. |
| Checkpoint metadata | `SQLiteEvidenceStore.initialize_checkpoint_metadata()` and `SQLiteDecisionTraceStore.initialize_checkpoint_metadata()`; rotation also uses `_set_empty_checkpoint()` in `journal_rotation_coordinator.py`. | Each database updates its own metadata in its own SQLite transaction. Rotation checkpoints the Evidence and DecisionTrace databases separately. | No atomic paired checkpoint commit. The paired journal lock serializes cooperating local operations but does not create a durable cross-database authority boundary. |
| Paired rotation and active-journal replacement | `rotate_paired_journals()` and `recover_paired_journal_rotations()` in `journal_rotation_coordinator.py`; helpers include `_create_segments_and_replacements()`, `_resume_intent_unlocked()`, `_set_empty_checkpoint()`, and `_atomic_replace_active()`. | A paired local writer lock encloses the operation. Snapshots and manifests are staged, fsynced, and published by no-replace directory rename. Each active journal is then replaced separately with `os.replace()`; intent phases are appended to a filesystem intent log. Recovery resumes from the intent log. | No single transaction spans both SQLite checkpoint updates, archive-directory publication, intent-log updates, and two active-file replacements. Crash recovery is explicit, but the filesystem intent log is not a transactional PostgreSQL outbox and has no distributed fence. |
| Paired journal backup | `backup_paired_journals()` in `journal_restore.py` calls `_backup_paired_journals_unlocked()`; each SQLite store uses its online backup API, then per-segment manifests and pair verification run before directory publication. | A paired local writer lock, independent SQLite backup snapshots, per-file fsync, then one no-replace directory rename for the staged pair. | The pair is published as one directory, but the source snapshots are read sequentially and are not committed under one durable cross-store transaction or generation. |
| Single-journal backup | `create_verified_backup()` in `journal_backup.py`; store-specific `backup()` methods in Evidence, DecisionTrace, and Query History. | SQLite online backup API into a new destination, followed by integrity/hash verification and filesystem durability steps. | One database per backup. No cross-store snapshot generation or fence. |
| Full runtime backup | `backup_runtime()` in `runtime_recovery.py`. It opens the catalog writable only to issue DuckDB `CHECKPOINT`, then copies the catalog and independently backs up Evidence, DecisionTrace, and Query History, verifies them, writes a digest-bound manifest, fsyncs, and publishes the staged bundle by directory rename. | Exclusive DuckDB writer connection is used as a quiescence check; SQLite online backups are separate; the manifest and directory publication are filesystem operations. The runbook requires the serving workload to be stopped and prevented from restarting. | This is an operator-quiesced workflow, not a transaction spanning the four stores. The DuckDB writer connection checkpoints the file; it does not mutate catalog rows. |
| Paired journal restore | `restore_paired_journals()` in `journal_restore.py` restores verified Evidence and DecisionTrace archive chains into a new staging directory, verifies both, fsyncs, and publishes the new directory with a no-replace rename. | Two restored SQLite databases plus a filesystem directory publication. | Publishes to a new destination; it does not atomically replace an active tenant root or rotate an external authority epoch. |
| Single archive snapshot restore | `restore_archive_snapshot()` in `journal_archive.py` verifies the source manifest, copies to a staged file, re-verifies, then hard-links the destination without replacement. | One file's verified staged copy and atomic link publication. | Single artifact only; no pair, tenant ownership, or cross-store fencing. |
| Full runtime restore | `restore_runtime()` in `runtime_recovery.py` copies four verified artifacts into a new staged directory, validates schema versions, hashes, journal heads, and record counts, then publishes the directory by no-replace rename. | Filesystem staging/fsync/directory rename after independent artifact validation. | Restore creates a new destination. It does not update a live authority epoch, invalidate pre-restore owner tokens, or fence writers that resume against an old root. |
| Local archive manifests | `create_archive_manifest()` in `journal_archive.py` writes a canonical manifest to a temporary file, fsyncs, hard-links it to the final name without replacement, and fsyncs the parent directory. Rotation also publishes segment manifests with the archive directory. | Per-manifest atomic filesystem publication. | No database transaction binds the manifest publication to a new authoritative journal head. |
| Optional off-host archive | `S3ArchiveTransport.upload()` in `s3_archive_transport.py` uploads an immutable versioned object (single PUT or multipart completion) and returns its version ID and digest. Off-host archive workflows call this transport separately from local journal/manifest operations. | Remote object-store commit/versioning and local manifest state are separate operations. | No cross-resource transaction. A successful upload is not proof that a fenced authoritative head references that object; partial multipart cleanup is a separate failure path. |

## Optional PostgreSQL-authoritative profile — implemented single-owner slice

The following profile is implemented in `src/d2d/storage/postgres.py`, `src/d2d/storage/postgres_adapters.py`, `src/d2d/storage/postgres_migration.py`, `src/d2d/storage/postgres_outbox.py`, and `src/d2d/storage/postgres_recovery.py`. It is opt-in and does not change the embedded default.

| Mutation family | PostgreSQL implementation boundary | Qualification boundary |
|---|---|---|
| Tenant ownership | `d2d_tenant_fence` row; versioned token with epoch, generation, owner ID, and database-time lease | Single PostgreSQL primary; no tested standby failover or multi-primary authority |
| Evidence append | `PostgresFencedStore.append_evidence()`; fence row is locked and validated in the same transaction as idempotency, sequence, record, and checkpoint writes | Independent processes share one active generation; cross-host takeover remains an external qualification |
| DecisionTrace append | `append_decision_trace()`; fence validation and append/checkpoint state share one PostgreSQL transaction | Same single-primary boundary |
| Query History append/prune | `append_query_history()`; fence validation, idempotency identity, insert, and configured retention prune share one PostgreSQL transaction | Same single-primary boundary |
| Archive publication | `d2d_artifact_outbox` records immutable intent; filesystem publication is idempotent; authoritative head advance revalidates the fence and expected prior head | PostgreSQL and filesystem are not one atomic transaction; remote S3/object-store publication is not qualified |
| Paired journal rotation | `PostgresPairedRotationCoordinator.rotate()` reads both journal tails under one fenced snapshot, stages a durable paired intent, publishes immutable JSONL segments and a digest-bound manifest, then advances both checkpoints and the authoritative paired head in one fenced PostgreSQL transaction; startup reconciles pending intents and verifies the head/artifacts | Implemented for the opt-in PostgreSQL profile by PR #499 / Issue #479; immutable filesystem publication remains outside the PostgreSQL transaction; single-owner/one-primary only |
| Backup/recovery | PostgreSQL dump plus digest-verified immutable artifact bundle; restartable restore; authority epoch rotation under the fence row. Entry points include `create_postgres_recovery_bundle()` and `restore_postgres_recovery_bundle()` in `src/d2d/storage/postgres_recovery.py`. | Recovery of the PostgreSQL profile only; does not make the embedded SQLite/DuckDB bundle atomic |
| SQLite-to-PostgreSQL migration | `migrate_sqlite_journals_to_postgres()` verifies immutable Evidence, DecisionTrace, and Query History snapshots, imports them through `PostgresFencedStore.import_journal_bundle()`, verifies destination journals, and records the source manifest. `verify_postgres_runtime_sources()` rejects local SQLite changes after import. | Offline migration only; source snapshots are not modified, and startup refuses an incomplete or changed source set. |
| DuckDB source catalog | User-owned catalog remains read-only | No current runtime catalog-row mutation path exists |
| Embedded SQLite rotation/backup/restore | Existing paired-journal and runtime recovery flows remain separate from the PostgreSQL adapters | Not converted to the PostgreSQL authority boundary; embedded mode remains single-process |

The repository has exact-head PostgreSQL 17 evidence for adapter integration, owner pause/resume, backend termination, same-runner TCP blackhole, connection loss/reconnect, ambiguous commit idempotency, recovery epoch rotation, outbox reconciliation, and bounded four-process/48-write Evidence concurrency. PR #551 additionally provisions a disposable primary and streaming standby, partitions independent owner/takeover client network namespaces, verifies stale-owner rejection, fences the former primary read-only, and promotes the standby. The exact self-contained HA run [51885565146](https://github.com/mojtaba-arvin/data-to-decision-copilot/actions/runs/51885565146) passed with evidence artifact [17886884527](https://github.com/mojtaba-arvin/data-to-decision-copilot/actions/runs/51885565146/artifacts/17886884527). These tests still share one GitHub-hosted runner; they do not prove physical cross-host routing, distinct simultaneous application owners on separate hosts, split-brain prevention under a real network partition, managed-service failover, or production RPO/RTO.

The self-contained [PostgreSQL HA software qualification workflow](../../.github/workflows/postgres-ha-self-contained.yml) now runs on pull requests and pushes to `main` without owner-provisioned endpoints or secrets. It provisions PostgreSQL 17 primary/standby containers and isolated owner/takeover client namespaces, verifies streaming replication and stale-owner rejection, makes the former primary read-only, promotes the standby, and uploads exact JSON/Compose evidence. It is completed software-level evidence, not physical cross-host or managed-service qualification. The optional [external PostgreSQL HA workflow](../../.github/workflows/postgres-ha-qualification.yml) remains for a deployment that explicitly selects a physical cross-host/managed-service target; it requires verified disposable endpoints and must never be pointed at production. The promotion harness fails if the old primary is still writable; `pg_promote()` alone is not fencing.

## Catalog boundary clarification

The application query path is intentionally read-only for persistent DuckDB catalogs:

- `DuckDBConnector.open()` connects with `read_only=True` whenever the catalog is a persistent file.
- The query executor is a bounded read-only SQL path; the application does not expose a catalog DDL/DML API.
- Repository search at this source revision found the product's only explicit `duckdb.connect(..., read_only=False)` in `runtime_recovery.backup_runtime()`, where it executes `CHECKPOINT` while the serving workload is stopped. This is a storage-maintenance checkpoint, not a catalog-row mutation.
- Demo catalog creation and test/fixture setup are data-producer tooling, not tenant-serving application writes.

Therefore the current product does **not** have a normal runtime DuckDB catalog mutation entry point to fence. The previous broad phrase “catalog mutations” in ADR 0026 must not be interpreted as evidence that the serving runtime currently writes user catalogs. If distributed mode later adds application-owned catalog metadata or a mutable analytical projection, that new write path must be inventoried and fenced explicitly. User-owned source catalogs remain read-only unless a separately reviewed product contract changes that boundary.

## Cross-store ordering and partial-failure map

1. A successful query appends Evidence first, then appends Query History in a separate SQLite transaction. A process crash between those commits can leave an Evidence record without a history row. The current API surfaces history persistence failure; it does not roll back the committed Evidence row.
2. DecisionTrace is appended in its own SQLite transaction after policy/evidence validation. It is not atomically committed with the Evidence record(s) or Query History.
3. In the embedded DuckDB + SQLite profile, paired rotation stages archive files and manifests, publishes the archive directory, updates checkpoints in the two SQLite files, replaces the active files separately, and advances a filesystem intent log through recoverable phases. Crash recovery reconciles these phases, but there is no all-or-nothing transaction across the stores and filesystem. The opt-in PostgreSQL profile instead uses the PostgreSQL-native paired coordinator: it reads both tails under one fence, publishes immutable segments plus a digest-bound manifest, and advances both checkpoints and the paired head in one PostgreSQL transaction; filesystem publication remains a recoverable outbox step outside that transaction.
4. Paired backup and full runtime backup publish a verified bundle only after separate snapshots. Their documented stop-the-service requirement is the consistency boundary; they do not prove a distributed snapshot under concurrent replicas.
5. Restore publishes a new directory only after validation. The current contract relies on operator-controlled quiescence and a new destination; it does not invalidate a stale process or a pre-restore authority token.
6. Optional remote archive upload can commit before or after local metadata publication. The immutable object version and digest allow verification, but no current transactional outbox binds remote publication to a fenced authoritative manifest head.

## Fencing conclusion by mutation family

| Family | Embedded DuckDB + SQLite boundary | Optional PostgreSQL profile boundary | Status |
|---|---|---|---|
| Evidence append | One SQLite transaction; same-host only | Fence-row validation, idempotency, sequence, record, and checkpoint commit together | Implemented in PostgreSQL profile; embedded remains single-process |
| DecisionTrace append | Separate SQLite transaction; same-host only | Fence-row validation and append/checkpoint commit together | Implemented in PostgreSQL profile; embedded remains single-process |
| Query History append/prune | Separate SQLite transaction; same-host only | Fence-row validation, idempotency, insert, and prune commit together | Implemented in PostgreSQL profile; embedded remains single-process |
| Schema bootstrap/checkpoint | Per-database SQLite transaction | Versioned PostgreSQL schema; paired rotation checkpoints and head advance share one fenced transaction | PostgreSQL schema and paired checkpoint transition implemented; embedded bootstrap remains local |
| Rotation/active-file swap | Multi-phase SQLite/filesystem intent and two active-file replacements | PostgreSQL-native paired snapshot, immutable segment/manifest outbox, fenced paired-head/checkpoint compare-and-swap | Implemented for PostgreSQL by PR #499; embedded rotation remains single-process |
| Backup | Sequential per-store snapshots + manifest; serving process must be quiesced | Verified PostgreSQL dump plus digest-bound artifact bundle | PostgreSQL-profile recovery implemented; embedded bundle remains operator-quiesced |
| Restore/recovery | Verified new-directory publication; no live authority epoch | Restartable PostgreSQL restore and authority-epoch rotation before writes resume | PostgreSQL-profile recovery implemented; embedded restore remains local |
| DuckDB catalog | Persistent runtime reads only; maintenance checkpoint during quiesced backup | User-owned catalog remains read-only; no catalog-row mutation path exists | No runtime catalog mutation path to fence today |
| Local/off-host archive | Per-file atomic publication / optional remote object version | Local filesystem outbox with fenced authoritative head; remote S3/object store not qualified | Local filesystem path implemented; remote object-store semantics unsupported/unqualified |

## Existing controls that are not distributed fencing

- Linux tenant process-owner lock: prevents a second cooperating local process from opening the same tenant storage root on the qualified host/platform. It is not a cross-host lease or monotonic fence.
- Per-journal writer locks and paired journal lock: coordinate cooperating local writers around append/rotation/backup. They do not make separate databases or remote objects one transaction.
- SQLite `BEGIN IMMEDIATE`: serializes writers to one SQLite database. It cannot atomically serialize Evidence, DecisionTrace, Query History, DuckDB, and filesystem/object-store changes together.
- DuckDB file locking during backup: establishes a quiescence check for the current process layout; it does not provide an owner-generation token.
- Atomic filesystem rename/link and immutable S3 version IDs: protect publication integrity/identity, not the authority to publish after ownership loss.

## Completed implementation increments on protected main

1. The optional PostgreSQL authority schema and commit-time fenced Evidence, DecisionTrace, and Query History adapters are integrated behind the explicit PostgreSQL profile.
2. The local-filesystem artifact outbox, idempotent publication, and fenced authoritative archive-head transition are implemented. PostgreSQL backup/recovery bundles, restartable restore, and authority-epoch rotation are implemented.
3. PR #499 / Issue #479 adds the PostgreSQL-native paired Evidence/DecisionTrace rotation coordinator. It snapshots both tails under the tenant fence, validates both hash chains, publishes immutable JSONL segments and a digest-bound manifest, and advances both checkpoints plus the authoritative paired head in one fenced PostgreSQL transaction. Startup reconciles pending intents and verifies the authoritative artifact/head pair.
4. The user-owned DuckDB catalog is confirmed read-only in the serving runtime; no application-owned catalog-row mutation path currently exists.
5. Independent-process stale-owner rejection, transaction serialization, restart/connection-loss behavior, ambiguous-commit idempotency, same-runner blackhole handling, and bounded multi-process Evidence writes are covered by PostgreSQL 17 tests. The six-process, 300-second single-primary lease-renewal soak is merged in PR #475.
6. The inventory source-module and mutation-entry-point drift guard is present from PR #476.

The PostgreSQL profile remains single-owner against one primary. These increments do not establish multi-replica/active-active support and do not make filesystem publication part of the PostgreSQL transaction or migrate the embedded DuckDB + SQLite runtime bundle to PostgreSQL.

## Remaining implementation and qualification gates

1. **Target-specific external topology qualification:** the self-contained PR #551 software qualification is complete and requires no owner-created secrets. The optional secret-backed two-runner workflow remains available only when a physical cross-host or managed-service deployment target is explicitly selected; its disposable endpoints must be verified before dispatch. Those target-specific gates are tracked by #276.
2. **Multiple-owner safety:** prove split-brain prevention and simultaneous distinct owner/replica behavior, including takeover and stale reconnect, under the exact supported network and database topology.
3. **Remote artifact destinations:** remote S3/object-store publication and recovery semantics remain unsupported/unqualified; keep those destinations out of the supported PostgreSQL topology until generation-bound manifest/head, retry, orphan, and stale-publisher behavior is independently proven.
4. **Exact deployment acceptance:** retain the topology/storage support matrix, PostgreSQL version/configuration, exact image digest, and acceptance evidence for each topology that will be advertised. Do not generalize one test topology to all managed PostgreSQL services.
5. Keep the embedded DuckDB + SQLite default single-process and the optional PostgreSQL profile single-owner until every applicable implementation and external qualification gate passes. Do not enable active/active from local-container or single-primary evidence alone.

The software-only paired-rotation increment is complete in PR #499, and #451's self-contained PostgreSQL software qualification is complete in PR #551. Physical cross-host/managed-service qualification remains optional and target-specific under #276; the secret-backed workflow must only be dispatched against explicitly disposable endpoints after the required confirmation. #451 is closed and is not an external-topology approval.

## Source inventory guard

The automated inventory guard enumerates every Python module in `src/d2d/storage/` (excluding only `__init__.py`) and requires each module path to appear in this document. It also parses top-level functions and class methods whose names identify durable mutation operations; every discovered entry point must be listed below. A new storage module or mutation-named entry point therefore fails the test until its persistence boundary and qualification limits are classified here.

### Enumerated storage modules

- `src/d2d/storage/postgres.py`
- `src/d2d/storage/postgres_adapters.py`
- `src/d2d/storage/postgres_migration.py`
- `src/d2d/storage/postgres_outbox.py`
- `src/d2d/storage/postgres_recovery.py`

### Enumerated mutation entry points

- `create_postgres_storage_adapters()` — applies the PostgreSQL schema and acquires the initial tenant fence generation before exposing token-bound adapters; schema initialization and lease acquisition are distinct operations, and all subsequent durable adapter writes still validate the current token in their mutation transaction.
- `PostgresFencedStore.initialize_tenant()`
- `PostgresFencedStore.initialize_or_acquire_fence()`
- `PostgresFencedStore.acquire_fence()`
- `PostgresFencedStore.renew_fence()`
- `PostgresFencedStore.rotate_authority_epoch()`
- `PostgresFencedStore.append_evidence()`
- `PostgresFencedStore.append_decision_trace()`
- `PostgresFencedStore.append_query_history()`
- `PostgresFencedStore.stage_artifact_intent()`
- `PostgresFencedStore.stage_paired_rotation_intent()`
- `PostgresFencedStore.publish_paired_rotation_head()`
- `PostgresFencedStore.record_artifact_attempt()`
- `PostgresFencedStore.fail_artifact_intent()`
- `PostgresFencedStore.publish_artifact_head()`
- `PostgresFencedStore.import_journal_bundle()`
- `PostgresEvidenceStore.append()`
- `PostgresDecisionTraceStore.append()`
- `PostgresQueryHistoryStore.append()`
- `FilesystemArtifactStore.stage()`
- `FilesystemArtifactStore.stage_bytes()` — stages canonical manifest bytes with digest verification and immutable no-overwrite publication.
- `FilesystemArtifactStore.publish()`
- `FilesystemArtifactStore.cleanup_staged()`
- `PostgresArtifactOutboxPublisher.publish_artifact()`
- `PostgresArtifactOutboxPublisher.reconcile_pending()`
- `create_postgres_recovery_bundle()`
- `restore_postgres_recovery_bundle()`
- `migrate_sqlite_journals_to_postgres()`


### PostgreSQL-native paired rotation integration (PR #499 / Issue #479)

- `src/d2d/storage/postgres_paired_rotation.py` — opt-in PostgreSQL-native paired Evidence/DecisionTrace rotation. `PostgresPairedRotationCoordinator` is integrated through `PostgresStorageAdapters` and exposed as `CopilotService.rotate_paired_journals()`. It validates tenant identity on the fencing token, reads both tails under one fenced snapshot, stages a durable paired intent, publishes immutable filesystem artifacts and the digest-bound manifest idempotently, verifies their digests, and advances both checkpoints plus the authoritative paired head in one PostgreSQL transaction. Filesystem publication and the PostgreSQL commit are not one transaction; the embedded SQLite coordinator remains unchanged and the embedded default is not modified.
- `PostgresPairedRotationPublisher.publish_pair()` — orchestrates staging, both immutable publications, digest verification, and authoritative-head acknowledgement; stale-owner rejection is enforced by the store's token-validated PostgreSQL mutation methods.
- `PostgresStorageAdapters.reconcile_paired_rotations()` — application adapter entry point for `PostgresPairedRotationPublisher.reconcile_pending()`; it uses the active tenant fencing token to resume only durable, digest-verified intents and never promotes incomplete artifacts.
- `PostgresStorageAdapters.rotate_paired_journals()` — application adapter entry point for `PostgresPairedRotationCoordinator.rotate()`; it reads both tails in one fenced snapshot, validates the journal hash chains, publishes the immutable pair/manifest, and advances both checkpoints through the existing fenced PostgreSQL transaction.
- `_PairedRotationStore.stage_paired_rotation_intent()` — protocol boundary for reserving both journal checkpoint targets, prior-head expectation, artifact identities/digests, and pair-manifest digest under the current tenant fence.
- `_PairedRotationStore.publish_paired_rotation_head()` — protocol boundary for advancing the authoritative paired head only after both published artifact digests have been verified and the current fence/prior-head reservation is accepted.
- `_PairedRotationStore.get_paired_rotation_head()` — reads the authoritative paired head to verify that the requested rotation became current before staged material is cleaned up.

The paired publisher's exact-head tests cover successful paired publication, retry after filesystem publication but before database acknowledgement, rejection of missing/non-regular source files, and a real PostgreSQL integration path. `PostgresFencedStore.list_pending_paired_rotation_intents()` reads pending intents under the current tenant fence; `PostgresPairedRotationPublisher.reconcile_pending()` resumes only digest-verified staged/published pairs, advances the authoritative head through the fenced transaction, supersedes stale reservations, and leaves missing/conflicting artifacts non-authoritative. The initial publisher/reconciliation increment did not persist the pair manifest as an artifact; the follow-up below adds that missing durable record. PostgreSQL adapter startup now reconciles pending pair intents under the current fence and verifies the latest authoritative head against its digest-bound manifest and both immutable journal artifacts. The PostgreSQL profile now exposes an explicit paired-rotation coordinator: it reads both unarchived tails in one fenced snapshot, validates record/entry hashes, publishes deterministic JSONL segments plus the manifest, and advances both checkpoints through the fenced paired-head transaction. The embedded SQLite rotation command remains unchanged and is not invoked by this path; remote object stores and multi-replica support remain out of scope.


### Durable paired-manifest publication increment (Issue #479)

- paired_rotation_manifest_bytes() defines canonical UTF-8 JSON schema version 1. The manifest binds the tenant and rotation identity, expected prior paired head, both artifact keys and SHA-256 digests, and each journal's prior and target sequence/hash checkpoint.
- FilesystemArtifactStore.stage_bytes() stages the canonical manifest through the same owner-private, digest-checked, immutable no-overwrite path used for journal artifacts.
- PostgresPairedRotationPublisher.publish_pair() stages both journal artifacts and the manifest, commits the manifest digest with the fenced paired intent, publishes and independently verifies all three immutable files, and only then advances the PostgreSQL authoritative head. The manifest key is deterministic: rotation-manifests/<rotation_id>.json.
- PostgresFencedStore.stage_paired_rotation_intent() verifies that the checkpoint rows still equal the prior paired head and that both target checkpoints match the actual latest journal-row heads.
- PostgresFencedStore.publish_paired_rotation_head() advances the paired head and both d2d_journal_checkpoints rows in the same fenced PostgreSQL transaction, with compare-and-swap checks against the prior checkpoints.
- PostgresFencedStore.read_journal_snapshot() reads each checkpoint and its unarchived tail in one fenced transaction; the PostgreSQL Evidence and DecisionTrace adapters use this snapshot for chain verification.
- reconcile_pending() reconstructs a missing staged manifest only from the complete fenced database intent, verifies the canonical digest, and refuses to advance the head when the manifest or either journal artifact is missing, corrupt, or conflicting. Its report distinguishes pending, published, failed, superseded, corrupt, and orphan staging events; successful reconciliation cleans all three staged artifacts. The manifest remains an artifact, not a PostgreSQL/filesystem cross-resource transaction.
- Tests exercise interruption during each of the three artifact publications, recovery after the staged manifest is lost, retry after an authoritative commit, mismatched manifest digests, and real PostgreSQL intent/head integration.
- Issue #479 completed in PR #499. Exact merged-tree validation on `bd642f31bd13bef226578bf47a3ef43c804dc307` passed full CI (1,122 passed, 54 skipped, 4 subtests), PostgreSQL 17 adapter/recovery and paired-rotation tests, the 300-second six-process lease-renewal soak, PostgreSQL restart and stale-token rejection, independent-process fencing, Docker local-install acceptance, offline bundle, and GHCR publication. The embedded DuckDB + SQLite default remains unchanged; the PostgreSQL profile remains single-owner and multi-replica/active-active remains disabled under #276.

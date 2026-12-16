# SQLite atomic fencing prototype (Issue #435)

Status: **executable architecture spike only; not production enforcement**.

The prototype in `tests/test_sqlite_fencing_prototype.py` exercises a generation check at the same SQLite transaction boundary as a durable mutation:

1. A process observes generation 1 and pauses before beginning its write transaction.
2. A newer owner advances the generation to 2 and commits a mutation in one `BEGIN IMMEDIATE` transaction.
3. The old process resumes, starts its own write transaction, reads the persisted generation, and is rejected before it can append.
4. The test verifies that only the generation-2 mutation is durable.

The second test verifies that a generation cannot be reused or moved backwards. The independent process test uses the real SQLite locking and transaction implementation, not a mocked lock.

## What this proves

For one SQLite database, an owner-generation comparison and the mutation can be serialized in the same write transaction. If a newer generation has committed first, a stale writer that subsequently starts its transaction observes the newer generation and is rejected. If an older writer already owns SQLite's write transaction, a generation advance cannot commit until that transaction finishes; the operations are serialized rather than allowing a newer generation to commit ahead of the old mutation.

## What this does not prove

- The production Evidence, DecisionTrace, and query-history adapters do not yet persist or enforce this fence.
- A SQLite transaction cannot atomically fence a separate SQLite database or the DuckDB catalog.
- The prototype does not establish a crash-safe external authority, lease expiry semantics, owner identity authentication, authority epoch handling, or restore-safe generation persistence.
- Journal rotation, archive publication, backup, restore, and recovery still require a common enforcement design and explicit partial-failure semantics.
- It does not qualify network filesystems, multiple hosts, or active/active deployments.

Therefore this spike does **not** change the supported one-active-process-per-tenant-root topology and must not be used as evidence to enable multiple replicas. The next implementation decision remains whether all durable mutations move behind one qualified gateway or the storage layout changes to a common transactional boundary.

# Paired journal backup and restore

## Backup

Create a consistent, independently verified snapshot pair without rotating or
truncating the active journals:

```bash
d2d journal backup \
  --evidence-db ./d2d-evidence.sqlite \
  --trace-db ./d2d-traces.sqlite \
  --output ./backup-2026-11-25
```

The database arguments default to `d2d-evidence.sqlite` and
`d2d-traces.sqlite`. Both source files must already exist and contain the
supported append-only journal schema. The command uses SQLite's online backup
API, creates one full genesis-to-head segment for each journal, verifies the
archive manifests and database bytes, checks every DecisionTrace against the
backed-up Evidence journal, and atomically publishes the complete backup
directory without overwriting an existing path. Empty genesis journals are
supported. Non-genesis active checkpoints are rejected; rotation and checkpoint
advancement are not part of this command.

The backup includes only the Evidence and DecisionTrace journals. It does not
include the source catalog, query history, application configuration, model
weights, or secrets; those require separate operator backup procedures.

## Restore

The operator restore command reconstructs both append-only journals into one
fresh directory:

```bash
d2d journal restore \
  --evidence-archive ./backup/evidence \
  --trace-archive ./backup/traces \
  --output ./restored-2026-11-25
```

Each archive directory must contain one or more `*.manifest.json` files and
the SQLite database artifact named by each manifest's `database_file` field.
The command orders segments by `first_sequence`, then independently verifies
manifest canonicalization/digests, database bytes, segment checkpoints,
sequence/hash continuity, and manifest links. It rejects symlinked artifacts,
unsafe database paths, missing artifacts, unsupported schema versions, and an
existing destination.

Both journals are reconstructed in a private staging directory. Before
publication, the command verifies the restored Evidence journal and verifies
all DecisionTrace-to-Evidence references against that restored Evidence
journal. It then fsyncs the restored databases and staging directory and
publishes the entire directory with an atomic no-replace rename. If the host
does not support an atomic no-replace directory rename, the command fails
closed; it does not fall back to a non-atomic copy or overwrite.

The restore command does **not** create archives, rotate active journals,
advance checkpoints, or prune data. Paired archive rotation, checkpoint
advancement, and crash recovery are implemented separately by
`d2d journal rotate` and `d2d journal recover`; see
[the journal quiescence and rotation runbook](journal-quiescence.md).
Governed retention and deletion remain disabled pending the separate state
machine in #149 and production qualification of the independently administered
monotonic guard in #207.

Manifest hash chains provide integrity and tamper detection relative to the
provided chain, but this restore command does not itself verify detached
signature envelopes. Optional Ed25519 signatures and the offline public-key
trust-store lifecycle are implemented separately; see
[detached archive signatures](archive-signatures.md). Use signature
verification where producer authenticity is required. Trust-store rollback
protection still depends on an independently protected monotonic control plane
or hardware-backed anchor; see #207.


## Operator notes

This paired backup is a full genesis-to-head snapshot of the two journals at
their respective SQLite backup snapshots. The command verifies cross-journal
references before publishing; if writes occur between the two snapshots and a
DecisionTrace references Evidence absent from the Evidence snapshot, backup
fails rather than publishing an inconsistent pair. No active journal is
truncated or rotated.


### Publication durability failure

The restore uses a no-replace atomic publication step. Failures before that
step (including staged database fsync failure) leave no published destination;
the command removes its private staging directory and propagates the error.

A failure while fsyncing the destination's parent directory occurs **after**
the verified restore directory has become visible. In that case, the command
reports the fsync error but deliberately does not remove the published
destination: its durability across a host crash is uncertain, and deleting it
could destroy the only visible recovery copy.

If this occurs:

1. Do not immediately retry into the same destination; it already exists.
2. Keep the destination and source archives intact.
3. Have an operator independently verify both restored journals and their
   cross-journal references before using the destination; also inspect
   filesystem/host storage health.
4. Treat the restore as unconfirmed until the directory and its parent have
   been durably synced or a fresh restore to another destination completes.

Never delete the destination merely because the command returned an error
after publication. Retention and automatic cleanup remain disabled.


## Verify without publishing a restore

Verify the Evidence and DecisionTrace archive chains and their cross-journal
references without leaving a persistent restored database:

```bash
d2d journal verify \
  --evidence-archive ./backup/evidence \
  --trace-archive ./backup/traces
```

The command reconstructs both chains in a private temporary directory, runs
the same full-chain, manifest, database-digest, checkpoint-continuity, and
DecisionTrace-to-Evidence checks used by restore, then removes the temporary
databases. The JSON report includes verified segment/record counts and the
verified logical heads. The source archive is never modified and no persistent
restore destination is published. This verifies archive integrity and
cross-journal consistency; it does not verify independent redundant copies
(use `d2d journal copies verify`, Issue #194) or enable retention/deletion
(Issues #149 and #207). Rotation and crash recovery are implemented separately
under Issue #37.

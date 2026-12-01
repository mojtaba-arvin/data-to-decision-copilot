# ADR 0015: immutable segmented archives for append-only journals

## Status

Core paired rotation, checkpoint transitions, and crash recovery are implemented. Retention/deletion remains disabled pending redundant-copy verification and governed retention.

## Context

Evidence and DecisionTrace are separate append-only SQLite journals with per-record SHA-256 digests and a previous-entry hash chain. Online backups provide consistent snapshots and verification, but they do not compact the active database. Deleting rows or resetting a chain would invalidate audit history.

## Decision

Use immutable, independently checksummed archive segments with canonical manifests and cross-segment chain continuity. Rotate only after a verified SQLite online backup is published durably. Advance the active-journal checkpoint only after archive publication succeeds. Keep signing optional at the adapter level but make unsigned status explicit; production/high-assurance deployments should anchor or sign manifest digests with keys stored outside the archive.

Retention is an archive lifecycle policy. The default is no deletion. A complete segment can be deleted only after policy approval, verified redundant archival, and an auditable deletion event.

## Alternatives rejected

- **DELETE old rows in place:** breaks append-only semantics and sequence/hash-chain verification.
- **VACUUM as retention:** changes physical storage but does not define an auditable archive or retention protocol.
- **Copy the SQLite file while active:** may omit WAL state or capture an inconsistent snapshot.
- **Reset the journal to genesis after each backup:** creates an unanchored chain discontinuity.
- **Trust a manifest stored only beside its database:** an attacker who can rewrite both can replace both checksums.

## Consequences

- A segment-aware verifier and checkpoint-aware schema migration are prerequisites.
- Rotation is a multi-phase protocol requiring crash recovery and idempotency tests.
- Archive verification can work offline; public keys/trust-store changes are operational inputs.
- Until implementation is complete, operators must keep verified backups and monitor disk growth; no automatic pruning is supported.


## Implementation status (2026-11-25)

Segment-aware archive verification, checkpoint-aware journal segments, durable
manifest publication, and generic full-chain restore have been merged. Full-chain
restore is verified for both Evidence and DecisionTrace; paired historical
replay against the restored EvidenceStore passed (PRs #61 and #63). This does not authorize live
journal rotation or retention. Rotation remains disabled until crash injection
covers every durable transition, concurrent append/WAL behavior is proven, and
recovery is idempotent. Retention remains disabled until redundant archive-copy
verification and auditable deletion policy are implemented.


PR #64 adds `d2d journal backup` and `d2d journal restore`. These commands
publish the paired Evidence/DecisionTrace directories atomically and fail
closed on overwrite or unsupported no-replace directory publication. They do
not rotate active journals or advance checkpoints. The backup covers only the
two journals, not catalogs, query history, configuration, secrets, or model
artifacts. The archive manifests remain unsigned.


## Paired-snapshot consistency test boundary

The paired backup takes independent SQLite online snapshots, then verifies every
DecisionTrace evidence reference against the Evidence snapshot before publishing
the pair. A regression test deliberately appends a new Evidence record and
DecisionTrace after the Evidence snapshot but before the trace snapshot; the
backup must fail closed and leave the destination unpublished. This validates
cross-snapshot referential consistency, not a globally atomic point-in-time
snapshot across two independent SQLite databases. Operators must quiesce writes
when they require a single business-time cut across both journals.


## Fault-injection progress (PRs #67–#69)

The paired operator backup now has regression coverage for selected failure windows:

- If a DecisionTrace added after the Evidence snapshot references an Evidence row absent from that snapshot, paired backup fails closed and publishes no pair (PR #67).
- If final artifact fsync reports ENOSPC, or atomic no-replace directory publication fails, no destination or staging directory is left behind and both live journals remain verifiable (PR #68).
- A paired online backup captures committed Evidence and DecisionTrace pages in WAL mode while independent read transactions remain open; the restored pair verifies and historical trace replay succeeds (PR #69).

At the time of PRs #67–#69, these tests did not establish a globally atomic point-in-time snapshot across two independent SQLite databases. Operators requiring one business-time cut must quiesce writes. The later rotation coordinator and crash-recovery tests are recorded in the current implementation status below. Retention remains disabled.


## Cross-process writer coordination (PR #174)

Evidence and DecisionTrace appends now acquire persistent advisory lock files.
Paired archive backup takes both locks in stable path order and holds them across
the two SQLite online snapshots, cross-journal verification, and durable
publication. Cooperating SDK writers therefore cannot commit between snapshots.
The locks are advisory: external SQLite writers and older SDK versions are not
coordinated, and must be stopped before archive/rotation work. Same-process
writers use a path-keyed thread lock; POSIX uses `flock`, and Windows uses
`msvcrt.locking`. The lock and paired-backup regressions run on Linux, macOS,
and Windows.

Single-file backup/restore publication is platform-specific: POSIX uses an
atomic no-overwrite hard link followed by parent-directory fsync; Windows uses
same-volume `MoveFileExW(MOVEFILE_WRITE_THROUGH)` without replacement. This
does not make the paired directory publication or the two-database checkpoint
transition globally atomic.

At the time PR #174 merged, this was a concurrency foundation only. The durable state machine, checkpoint transition, active-database replacement, and crash recovery were subsequently implemented by PR #190. Retention remains a separate disabled capability.


## Non-genesis segment construction increment

A canonical v2 manifest can now be generated for an existing segment snapshot
using an explicitly supplied predecessor checkpoint and previous manifest
digest. Publication validates the snapshot's checkpoint metadata, contiguous
record range, boundary hashes, and all records before no-overwrite publication.
At the time this segment-construction increment merged, the durable coordinator had not yet landed. PR #190 subsequently implemented and tested the paired rotation coordinator and recovery transitions.


## Current implementation status (2026-12-01)

Core paired rotation, checkpoint advancement, durable intent/recovery, and startup trust are implemented by PRs #183, #186, #187, #190, and #193. Exact-head CI runs #46600798921 and #46604831262 passed all required jobs. Optional detached signatures and offline trust-store lifecycle are implemented by PR #191; exact-head CI run #46598448826 passed all required jobs.

Retention, pruning, and automatic deletion remain disabled. Redundant-copy verification is a prerequisite tracked by #194, trusted paired retention anchors are tracked by #199, and the governed deletion state machine is tracked separately by #149. Do not infer off-site durability from directory count or operator-declared placement.

## Operator quiescence preflight boundary

Issue #177 provides a host-bound, time-limited operator maintenance
attestation and a process scan for known D2D writer commands. See
[the journal quiescence runbook](../operations/journal-quiescence.md).
This is a point-in-time preflight only: it does not prove that arbitrary
external SQLite writers are absent, prevent a later service restart, or
acquire locks. A rotation coordinator must repeat it while holding both
journal locks and preserve the operator's maintenance controls through
durable publication and recovery. No rotation or retention is enabled by
this preflight.

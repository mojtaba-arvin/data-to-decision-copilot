# ADR 0019: independently trusted anchors for archive-prefix retention

- Status: Proposed
- Date: 2026-12-01
- Related: Issues #149, #194, #199; ADR 0015

## Context

The Evidence and DecisionTrace archive chains are genesis-anchored. The current
verifier starts at sequence 1 and validates every segment's predecessor entry
hash and previous-manifest digest. Removing an earlier segment therefore
removes information required to verify every later retained segment.

A second copy does not solve this chain-continuity problem. A digest stored only
inside the archive is not an independent trust anchor, and a copy on the same
filesystem is not an independent failure domain. The existing rotation and
startup-trust implementation deliberately fails closed on a missing or
mismatched chain.

Issue #149 must not delete an old segment unless the remaining chain can still
be independently verified. This ADR defines the anchor contract required by
Issue #199. It does not authorize or implement deletion.

## Decision

### Paired anchor envelope

A retention anchor is a canonical, immutable, versioned record for one paired
Evidence/DecisionTrace archive generation. It must bind:

- anchor schema version, stable anchor ID, monotonically increasing generation,
  and previous-anchor digest (or an explicit genesis-anchor marker);
- pair/rotation identity and the exact archive-chain identity;
- for each journal kind: last pruned sequence, last pruned entry hash, last
  pruned manifest digest, and first retained segment ID/range;
- the first retained segment's first_previous_sha256 and
  previous_manifest_sha256, which must equal the corresponding pruned head
  values;
- the complete paired verification evidence digest, verifier/tool version,
  and UTC verification time;
- the required surviving-copy IDs, their declared failure domains, and the
  exact #194 verification evidence digests;
- signing algorithm and key ID when signed.

Evidence and DecisionTrace anchors are one atomic logical pair. An anchor for
only one journal is invalid. The two journal records must identify the same
rotation/pair generation and cannot independently advance.

### Trust and publication

- The entire archive chain must be independently verified before anchor
  creation. If a prior anchor already exists, verification must begin from that
  trusted anchor and continue through the current head.
- The anchor must be signed by an externally managed key and verified against
  the offline trust store from the detached-signature contract (#148/#191).
  Private keys never enter the application, archive, CLI arguments, manifests,
  logs, or CI.
- The signed anchor must be published to a trust location outside the segments
  that may be pruned and outside the only surviving archive copy.
- Anchor generations use compare-and-swap against the prior generation and
  digest. Publication is no-overwrite, fsync-backed, crash-safe, and idempotent.
  A stale generation, rollback, fork, or partial Evidence/DecisionTrace pair
  fails closed.
- The new anchor must be independently read back and verified before any
  deletion intent may be prepared.
- The trust-store update and the anchor copy must have an independently
  documented backup/recovery path. A local file alone is not protection
  against an attacker who can roll back both the archive and trust store.

### Verification from a retained prefix

The archive verifier may begin at a non-genesis sequence only when the caller
supplies a trusted, signature-verified paired anchor. For the first retained
segment of each journal:

- first_sequence equals anchor.last_pruned_sequence + 1;
- first_previous_sha256 equals anchor.last_pruned_entry_sha256;
- previous_manifest_sha256 equals anchor.last_pruned_manifest_sha256;
- the segment ID, journal kind, pair ID, and range match the anchor.

All subsequent segments retain the existing contiguous sequence, entry-hash,
manifest-link, schema, and paired-reference checks. Gaps, overlaps, reordering,
wrong-journal segments, mismatched anchors, and untrusted anchors are rejected.

The verifier must report the anchor generation and explicitly mark the chain as
retained-prefix verified, not genesis-to-head verified.

### Restore boundary

A retained-prefix restore may reconstruct only records beginning at the
trusted anchor checkpoint. It must preserve the logical sequence and previous
hash and must not claim to restore pruned historical records. The restore report
must include the anchor ID/generation and the earliest recoverable sequence.
A full-history restore is available only from a complete genesis-to-head
archive copy.

### Relationship to deletion

This ADR does not implement deletion. Issue #149 remains responsible for the
retention policy, legal holds, actor approval, minimum surviving-copy checks,
durable deletion intent/completion records, idempotent removal, and crash
recovery. Deletion remains disabled until all of the following are accepted:

1. redundant-copy verification (#194);
2. signed paired retention anchors and retained-prefix verification (#199);
3. the governed deletion state machine and fault-injection matrix (#149).

The default remains no automatic deletion. Disk pressure must alert and block
safely rather than prune implicitly.

## Alternatives rejected

- Trust the first remaining segment's own manifest: an attacker can rewrite
  the manifest and adjacent database together.
- Trust a digest in the same archive directory: it is not independent of the
  data being pruned.
- Keep only a local copy of the anchor: archive and anchor rollback remain
  possible under one storage failure/compromise domain.
- Reset the first retained segment to genesis: rewrites historical hashes
  and fabricates continuity.
- Delete only a prefix and rely on the latest active SQLite checkpoint: the
  active database is not an independent trust anchor for the removed segment
  manifest chain.
- Allow independent Evidence and DecisionTrace anchors: this can produce
  a mismatched pair and invalidate cross-journal references.

## Required tests

- Reject unsigned, unknown-key, revoked-key, malformed, noncanonical, and
  tampered anchors.
- Reject stale generation, anchor rollback, concurrent compare-and-swap race,
  and mismatched Evidence/DecisionTrace generations.
- Verify a retained chain from the anchor and reject a missing, duplicated,
  overlapping, reordered, wrong-journal, or gapped segment.
- Verify that the first retained sequence and predecessor/manifest hashes
  exactly match the anchor.
- Verify that retained-prefix restore reports its limited history boundary and
  never claims genesis restoration.
- Inject failures before/after anchor file fsync, no-overwrite publication,
  directory fsync, trust-store update, and independent read-back.
- Simulate disk-full and permission failures; all source segments must remain.
- Verify that anchor publication is idempotent after a crash and cannot
  overwrite a newer generation.
- Verify that no deletion API or command is introduced by this issue.

## Consequences

The archive chain can eventually support auditable prefix retention without
rewriting historical records, but only when the anchor is independently
authenticated and recoverable. Until then, #149 must remain non-destructive.

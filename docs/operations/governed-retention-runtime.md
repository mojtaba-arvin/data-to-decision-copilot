# Governed retention runtime integration

Status: implementation contract for Issue #409. This document does not enable or authorize deletion.

## Current verified inputs

The runtime must compose existing verification boundaries rather than infer trust from filenames:

- `verify_paired_journal_archives` validates the complete Evidence and DecisionTrace chains.
- `verify_retained_prefix_pair` validates both retained chains from one signed paired anchor.
- `verify_archive_copies` validates the configured redundant copies and publishes immutable evidence containing the registry digest, copy IDs, failure domains, verification time, and exact segment inventory.
- `RetentionPolicy`, `RetentionCandidate`, `RetentionDeletionIntent`, and `RetentionDeletionExecutor` provide policy assessment, exact plan binding, durable intent, and restart-safe file deletion.

The read-only adapter `review_oldest_retention_candidate` now owns the pre-review verification calls: it verifies the complete registered copy inventory, verifies the signed current anchor against every retained prefix, and constructs a candidate only from the oldest complete Evidence/DecisionTrace pair. It requires a verified successor pair so a later anchor can retain a non-empty prefix. Legacy v2 segments, mismatched pair IDs/timestamps, missing successors, invalid anchors, and incomplete copy evidence fail closed with stable reason codes. The returned review binds the exact segment artifact digests, primary archive paths, current anchor identity, and fresh copy-verification evidence digest.

This is review-only. It does not publish a next anchor, create a deletion intent, or unlink data. The current review path is limited to an initial full-history inventory: it returns `anchor_aware_copy_verification_required` for later anchor generations because the full-copy verifier requires all registered copies to have an identical genesis-to-head inventory. The surviving-copy verification extension is tracked in Issue #414; mixed retained-prefix/full-history verification for repeated pruning is tracked in Issue #416. Until those verification paths and the executor are wired together, no runtime deletion path is enabled.

## Archive inventory gap

The current v2 segment manifest records the journal kind, segment ID, inclusive sequence range, predecessor entry/manifest digests, database size, database digest, and manifest digest. It does not record a trusted creation timestamp or a shared paired-rotation identifier.

The copy-verification evidence adds a verification timestamp and reproduces the segment inventory, but that timestamp describes when copies were checked, not when a segment was created. Filesystem mtimes and directory names are not acceptable substitutes for immutable creation metadata.

Consequently, a retention runtime cannot currently calculate minimum segment age or prove that Evidence and DecisionTrace segments belong to the same rotation solely from the immutable v2 manifest inventory. Candidate discovery must fail closed rather than guess.

## Paired rotation metadata

New non-genesis segments published by the paired rotation coordinator use manifest format v3. The coordinator copies the exact rotation ID and UTC creation time from the durable prepared rotation-intent event into each new segment manifest, and the manifest digest covers both fields. Recovery rejects a published segment manifest whose rotation ID or creation time differs from that durable intent.

The chain verifier continues to accept v2 historical manifests and exposes verified per-segment metadata through `ArchiveChainReport.segment_metadata`. A v2 segment has no inferred rotation ID or creation time and remains ineligible for age-based retention candidate discovery.

The v3 fields are:

- `rotation_id`: the exact durable paired-rotation intent ID shared by the Evidence and DecisionTrace segments published by one rotation;
- `created_at_utc`: the UTC timestamp taken from the durable rotation intent, not from a later filesystem scan.

The writer validates strict format-version-specific fields and includes both values in canonical digest coverage. Existing v2 manifests remain verifiable historical artifacts but are not assigned fabricated timestamps or pair IDs. A candidate containing legacy segments without the required metadata is reported as blocked with `segment_pair_metadata_missing`.

## Read-only review contract

Candidate discovery and review must:

1. Verify the signed current anchor and both retained prefixes using the configured trust store and anchor-head source.
2. Verify the exact archive chains and redundant-copy evidence; bind the evidence file digest, registry digest, copy IDs, failure domains, and verification timestamps.
3. Build complete paired candidates from manifest `rotation_id` values and require identical rotation IDs and sequence boundaries across both journal kinds.
4. Derive segment age only from manifest `created_at_utc`; reject malformed, future, or inconsistent timestamps.
5. Apply legal holds, minimum age, minimum copy count, distinct failure domains, dependency checks, and verification freshness. Return stable blocker codes for every candidate.
6. Produce a deterministic plan digest over policy revision, exact segment identities and digests, current/next signed anchor identities, copy evidence, and UTC expiry.
7. Make dry-run strictly read-only. It must not publish anchors, create intents, unlink files, or change policy.

## Execution and recovery contract

Execution must reload and reverify every source artifact immediately before mutation. The exact approved plan digest, policy digest, current/next anchor succession, candidate pair, and copy evidence must match the durable intent. The next retained Evidence and DecisionTrace prefixes must also be verified before the intent is committed, while all source segments are still intact; verify them again after deletion.

The append-only intent must be durable before the first unlink. Recovery may continue only when the exact intent, remaining file identities, trusted anchor state, and surviving copies prove the next safe transition. Missing or changed evidence, an ambiguous operation result, invalid audit storage, or failed retained-prefix verification must retain all remaining data and return a stable recovery-required result.

After deletion, verify the retained Evidence and DecisionTrace prefixes and every required surviving copy again before recording completion. A completed retry must prove that the exact target files have not reappeared. Never infer completion from a missing file alone.

## Rollout boundary

- Automatic deletion remains disabled by default.
- Local/self-hosted product tests must use temporary directories and deterministic fault injection; they must not require AWS, DynamoDB, external operators, or live customer data.
- Local mode does not claim resistance to a privileged host administrator rolling back the entire local trust state.
- Optional external anti-rollback qualification is deployment-specific and must not block the local product implementation.
- No production archive is to be used as a destructive test fixture.
- Issue #149 remains open until its full acceptance criteria pass; this integration document is not evidence of implementation completion.

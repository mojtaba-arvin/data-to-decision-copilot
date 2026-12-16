# Governed retention runtime integration

Status: implementation contract for Issue #409. This document does not enable or authorize deletion.

## Current verified inputs

The runtime must compose existing verification boundaries rather than infer trust from filenames:

- `verify_paired_journal_archives` validates the complete Evidence and DecisionTrace chains.
- `verify_retained_prefix_pair` validates both retained chains from one signed paired anchor.
- `verify_archive_copies` validates a generation-one full-history inventory.
- `verify_anchor_aware_archive_copies` validates the primary from the current signed retained-prefix anchor while independently verifying each trusted local recovery copy from genesis; it publishes immutable evidence bound to the anchor history, registry digest, copy IDs, failure domains, and exact segment inventories.
- `RetentionPolicy`, `RetentionCandidate`, `RetentionDeletionIntent`, and `RetentionDeletionExecutor` provide policy assessment, exact plan binding, durable intent, and restart-safe file deletion.

The read-only adapter `review_oldest_retention_candidate` owns the pre-review verification calls. Generation one verifies the full registered history. Later generations verify the primary's signed retained suffix and independently verify each local recovery copy from genesis, then compare the retained suffix across all verified copies. The anchor's `surviving_copies` inventory must match the verified local recovery copies exactly; it excludes the primary and unverified `offsite_attested` entries. The immutable anchor chain is loaded from generation one through the current generation, and every generation must advance exactly one paired rotation with boundaries matching the full-history manifests.

The primary may retain a pre-generation-one legacy prefix. Those files are verified against the full-history copies but are not treated as active retained segments or pending deletion targets. If files from any previously anchored/pruned pair remain in the primary, the review emits `pre_anchor_segments_require_intent_recovery` and creates no new candidate. This covers the crash window after publishing the next anchor but before completing the exact prior prune. A candidate is derived only from the current verified suffix and requires a verified successor pair. Legacy v2 segments without v3 rotation metadata, mismatched pair IDs/timestamps, missing successors, invalid anchors, changed recovery copies, and incomplete copy evidence fail closed with stable reason codes.

This remains review-only. It does not publish a next anchor, create a deletion intent, or unlink data. Issue #414 supplies the post-prune full-history survivor verification; Issue #416 adds mixed retained-prefix/full-history verification and signed anchor-history reconciliation. The executor and next-anchor publication still require the remaining #409 acceptance work, so no runtime deletion path is enabled.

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
2. For generation one, verify all copies from genesis. For later generations, verify the primary retained suffix and every trusted recovery copy from genesis; compare the exact retained suffix and bind the evidence file digest, registry digest, anchor chain, copy IDs, failure domains, and verification timestamps.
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

# Governed retention runtime integration

Status: operational contract for Issues #420 and #430. The local coordinator and policy-authorized runner are implemented; automatic deletion remains disabled by default and requires an explicit schema-v2 policy.

## Current verified inputs

The runtime must compose existing verification boundaries rather than infer trust from filenames:

- `verify_paired_journal_archives` validates the complete Evidence and DecisionTrace chains.
- `verify_retained_prefix_pair` validates both retained chains from one signed paired anchor.
- `verify_archive_copies` validates a generation-one full-history inventory.
- `verify_anchor_aware_archive_copies` validates the primary from the current signed retained-prefix anchor while independently verifying each trusted local recovery copy from genesis; it publishes immutable evidence bound to the anchor history, registry digest, copy IDs, failure domains, and exact segment inventories.
- `RetentionPolicy`, `RetentionCandidate`, `RetentionDeletionIntent`, and `RetentionDeletionExecutor` provide policy assessment, exact plan binding, durable intent, and restart-safe file deletion.

The read-only adapter `review_oldest_retention_candidate` owns the pre-review verification calls. Generation one verifies the full registered history. Later generations verify the primary's signed retained suffix and independently verify each local recovery copy from genesis, then compare the retained suffix across all verified copies. The anchor's `surviving_copies` inventory must match the verified local recovery copies exactly; it excludes the primary and unverified `offsite_attested` entries. The immutable anchor chain is loaded from generation one through the current generation, and every generation must advance exactly one paired rotation with boundaries matching the full-history manifests.

The primary may retain a pre-generation-one legacy prefix. Those files are verified against the full-history copies but are not treated as active retained segments or pending deletion targets. If files from any previously anchored/pruned pair remain in the primary, the review emits `pre_anchor_segments_require_intent_recovery` and creates no new candidate. This covers the crash window after publishing the next anchor but before completing the exact prior prune. A candidate is derived only from the current verified suffix and requires a verified successor pair. Legacy v2 segments without v3 rotation metadata, mismatched pair IDs/timestamps, missing successors, invalid anchors, changed recovery copies, and incomplete copy evidence fail closed with stable reason codes.

The read-only review is composed by `LocalRetentionExecutionCoordinator.preview`. Issue #414 supplies post-prune full-history survivor verification and Issue #416 supplies mixed retained-prefix/full-history verification; Issue #420 connects those inputs to signed next-anchor publication, durable intent, deletion, and restart recovery. Issue #430 / PR #433 adds the schema-v2 policy-authorized local runner, which validates the OS-derived trusted machine actor and exact audit binding. The implementation is available as a local Python integration; it does not add a public CLI or REST deletion endpoint and does not enable automatic deletion by default.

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

## Local coordinator operation

The supported local execution surface is
`d2d.core.retention_execution.LocalRetentionExecutionCoordinator`. The
embedding application supplies the versioned `RetentionPolicy`, copy registry
and evidence directory, trust directory/store/provider, file-backed anchor-head
guard, append-only deletion journal, and signing key ID. Keep the trust
directory and deletion journal outside the archive roots and copy-evidence
directory.

On process startup, call `resume_pending(now_utc=...)` before starting a new
preview:

- An empty result means there is no pending deletion intent; normal read-only
  review may continue.
- One pending v3 intent is resumed only when its next anchor is exactly the
  protected head and the policy digest, plan expiry, signed previous/next
  anchor pair, segment identities, surviving-copy snapshot, and remaining
  primary paths all reverify.
- Multiple pending intents, a changed policy/head/copy inventory, expired
  approval, or a mismatched segment/path fails closed. Do not start a second
  deletion while an intent is pending.
- If the anchor was published but the intent was not durably recorded,
  `resume_pending` surfaces `reconciliation_required`. Retain all source
  material; do not synthesize an intent from the anchor or reuse a previous
  approval.

The normal flow is:

1. Call `preview(plan_expires_at_utc=..., now_utc=...)`. Preview is read-only
   and returns the exact candidate, current/next anchor identities, segment
   paths, and `plan_sha256`.
2. Present that exact digest to the host's approval mechanism. The host must
   authenticate the local actor and approval reference; this module records
   those values but does not authenticate a human principal.
3. Call `execute` with the returned plan, `approved_plan_sha256=plan.plan_sha256`,
   a unique `deletion_id`, actor, approval reference, UTC request timestamp,
   and current UTC time. Execution rechecks the policy and approval, publishes
   and reads back the signed next anchor through local CAS, recomputes the plan
   digest, and only then commits/fsyncs the durable intent before unlink.
4. The executor removes manifest/sidecar files before their SQLite database
   files. It verifies the anchor chain, retained prefix, and full-history
   recovery copies before and after deletion, then records completion only
   when every target path is absent.

The plan expiry must be in the future and is bound into the approval digest.
The policy must explicitly set `automatic_deletion_enabled=true`; its default
is false. The caller must not treat a signed anchor, a missing manifest, or a
missing database file by itself as authorization or proof of completion.

The E2E acceptance test creates real paired rotations and two full-history
recovery copies, publishes a signed initial anchor through the file-backed head
guard, and uses the real deletion journal and executor. It injects a process
failure after manifest unlink but before database unlink, then verifies that
`resume_pending` finishes the exact prune and that the next pair can be
reviewed. Exact-head CI #2234 and Docker local-install acceptance #873 passed
this path.


## Policy-authorized local runner (Issue #430)

Policy schema v1 remains unchanged and always uses manual approval semantics.
Setting `automatic_deletion_enabled=true` in a v1 document does not authorize
unattended execution. Schema v2 adds two explicit fields:

- `approval_mode`: `manual` or `policy_authorized`;
- `trusted_machine_actor_id`: required only for `policy_authorized`.

Unattended mode is valid only when automatic deletion is explicitly enabled and
the trusted machine actor is configured. The local runner derives its actor
from the current operating-system UID and host name; it does not accept an
actor string from the caller. A mismatch fails closed before preview or
mutation. This identity is a local host trust boundary and does not resist a
privileged host administrator.

Invoke `d2d.core.retention_runner.LocalRetentionPolicyRunner.run_once()`
from the embedding application's local maintenance lifecycle. Each invocation
first calls `resume_pending`; if an intent is recovered, it returns without
starting another candidate. Otherwise it previews one exact candidate and
creates a deterministic audit approval reference bound to the policy ID,
revision, digest, and exact plan digest. The generated plan expires after five
minutes. The coordinator still revalidates the policy, evidence, anchors,
candidate, and digest, persists the intent before unlink, and performs the
existing post-delete verification and recovery contract.

The runner is intentionally single-candidate-per-invocation. The embedding
application owns when to invoke it; no network service, customer Gateway,
external scheduler, or AWS dependency is introduced. Dry-run and manual
approval remain available through the existing coordinator API. Policy v1
documents do not gain unattended behavior through migration or defaulting. The
trusted actor value for schema v2 is obtained from
`d2d.core.retention_identity.local_machine_actor_id()` on the intended local
execution host; the coordinator independently checks it at the execution and
recovery boundary.


## Rollout boundary

- Automatic deletion remains disabled by default.
- Local/self-hosted product tests must use temporary directories and deterministic fault injection; they must not require AWS, DynamoDB, external operators, or live customer data.
- Optional external anti-rollback qualification is deployment-specific and must not block the local product implementation.
- No production archive is to be used as a destructive test fixture.
- Local mode does not claim resistance to a privileged host administrator rolling back the entire local trust state. Optional DynamoDB/cross-account qualification is deployment-specific hardening, not a local product dependency.
- No public CLI or REST deletion endpoint is introduced by this increment; the embedding application owns authentication and invocation.
- Issue #149 is complete after the schema-v2 policy-authorized runner and all parent acceptance criteria were verified. This does not imply that unrelated roadmap work is complete.

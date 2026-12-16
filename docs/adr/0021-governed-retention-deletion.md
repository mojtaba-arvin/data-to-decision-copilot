# ADR 0021: governed retention and immutable-segment deletion

- Status: Accepted — local/self-hosted execution contract; automatic deletion remains disabled by default
- Date: 2026-12-02
- Related: Issues #149, #194, #199; optional deployment-specific AWS guard history: #207 (closed as `not_planned`); ADR 0015, ADR 0019

## Context

The repository has immutable paired Evidence and DecisionTrace archive rotation,
verified restore, signed retained-prefix anchors, and independent redundant-copy
verification. The archive chain can now be verified from a trusted retained-prefix
anchor, but these capabilities do not by themselves authorize deletion.

Deletion is safety-critical: an incomplete or misordered operation can destroy
the only verifiable copy of evidence, break a retained chain, or leave the
local anchor head and archive in inconsistent states. The product-owned
local/self-hosted path must be implementable and testable without AWS, a
customer-operated service, or an externally provisioned monotonic guard. Issue
#207 was closed as `not_planned`; its DynamoDB/cross-account qualification
materials are optional deployment-specific hardening, not a product dependency.
The in-memory test guard and LocalStack integration do not prove external
anti-rollback protection.

## Decision

### Default-deny policy

- Retention policy is versioned, explicit, and operator-managed.
- Automatic deletion is disabled by default. Local execution may be enabled
  only when the explicit versioned policy and every #149 evidence, governance,
  executor, and recovery gate pass; #207 qualification is not required.
- A policy may specify minimum age, minimum independently verified surviving
  copies, required failure-domain diversity, legal hold, and approval rules.
- Missing, malformed, contradictory, or unsupported policy fields fail closed.
- Disk pressure may emit alerts or block new operations; it must never trigger
  implicit pruning or weaken copy/chain requirements.

### Candidate unit and eligibility

- The deletion unit is a complete immutable paired archive generation, never
  an individual SQLite row, a partial segment, or one side of the Evidence /
  DecisionTrace pair.
- Candidate discovery is read-only and produces a deterministic plan bound to
  exact segment IDs, sequence ranges, manifest digests, content digests, and
  policy revision.
- Every candidate must be verified as part of the current trusted chain and
  must be covered by the signed paired-anchor/retained-prefix contract.
- The required surviving copies must be independently located and verified
  using the evidence produced by #194. Copy identity and failure-domain claims
  must come from operator configuration and verification evidence, not
  directory count or path naming.
- Any legal hold, unresolved dependency, ambiguous chain, missing copy,
  expired verification, or mismatch blocks the entire paired deletion unit.

### Local anchor-head control and optional external guard

- Before deletion intent is committed, read the repository-owned local anchor
  head and verify the exact expected generation and digest against the signed
  current anchor.
- The plan must identify the next retained-prefix anchor and exact
  post-deletion chain head. Local head advancement must use a monotonic
  compare-and-swap transition with durable, restart-safe state.
- A stale, forked, unavailable, or ambiguous local head always retains every
  source segment and stops execution.
- Deployments that explicitly require an independently administered
  anti-rollback boundary may additionally configure an external guard such as
  the optional DynamoDB adapter. That stronger threat model requires its own
  deployment qualification; it is not a prerequisite for the local product
  path. #207 is closed as `not_planned` and must not be treated as an active
  implementation or release blocker.

### Approval and durable audit protocol

- A plan is immutable and includes the candidate pair, policy version/digest,
  current and next anchor identities, surviving-copy verification references,
  legal-hold result, dependency analysis, and expiration.
- The versioned policy defines the approval mode. An explicitly enabled
  automatic-retention policy may authorize execution without a manual
  per-segment action. Where policy requires a separate operator approval, it
  must be bound to the exact plan digest and actor identity; approval of a
  policy or prior plan never approves a changed candidate set.
- Publish and read back the immutable signed next retained-prefix anchor
  through the repository-owned file-backed compare-and-swap head guard before
  creating a deletion intent. The publication must advance exactly one
  generation from the verified current head.
- Recompute the canonical plan digest after anchor read-back and immediately
  before intent creation. The exact approved digest, policy ID/revision/digest,
  candidate and segment identities, current/next anchor identities, surviving
  copy evidence, and plan expiry must still match.
- Persist and fsync the durable deletion-intent record before the first
  destructive filesystem operation. It records actor and approval reference,
  UTC request time, policy revision/digest, pair/segment IDs, sequence ranges,
  content/manifest digests, exact surviving-copy verification timestamps and
  evidence digests, plan digest/expiry, and expected current/next anchor
  identities. The embedding host remains responsible for authenticating the
  actor and approval reference; the coordinator records and binds the supplied
  values but does not claim to authenticate a human principal.
- A signed next anchor without its matching durable intent never authorizes
  deletion. If a process stops after anchor publication but before intent
  publication, retain every source segment and surface
  `reconciliation_required`. Do not synthesize an intent or infer approval
  from the anchor; explicit reconciliation/reapproval is required.
- This anchor-before-intent order is deliberately conservative. A crash after
  head advancement but before intent leaves extra old segments and a
  reconciliation blocker; it never permits an unrecorded unlink. A crash after
  intent publication leaves an exact, restartable authorization snapshot.
- Delete manifest/sidecar files before their corresponding SQLite database
  files, fsyncing each affected directory. This prevents a surviving manifest
  from referring to a database already removed. A crash between sidecar and
  database unlink is resumed only from the exact pending intent and independently
  verified full-history recovery copies.
- Before and after unlink, independently verify the signed anchor chain, the
  primary's next retained Evidence and DecisionTrace prefixes, and every
  required full-history recovery copy. Publish a completion record only after
  every target path is absent and all post-delete verifiers pass.
- Audit records are append-only and tamper-evident. If intent publication
  fails, deletion must not start. If completion publication fails, preserve
  the pending intent so recovery can verify the exact remaining paths without
  repeating or guessing.
- A repeated execution request with the same plan is idempotent. A different
  plan cannot reuse an old approval or intent.

### Crash recovery

- Model explicit states such as planned, approved, anchor_published,
  intent_committed, deletion_in_progress, verified, and completed. Transitions
  must be monotonic and validate the exact prior state.
- On restart, process a pending intent before previewing or starting another
  deletion. Resume only one pending intent whose next anchor is exactly the
  protected head. Reconstruct the candidate from the signed previous-anchor
  pair and persisted v3 copy-verification snapshot, then reverify policy,
  expiry, plan digest, segment identities, recovery-copy inventory, and
  remaining target paths.
- If the next anchor was published but no matching durable intent exists,
  return `reconciliation_required`, retain all source data, and require explicit
  reconciliation/reapproval. Never manufacture a missing intent.
- If more than one pending intent exists, the protected head differs from the
  intent's next anchor, the policy changed, approval expired, or any copy,
  segment, or path differs, fail closed and retain remaining data.
- Manifest-first unlink makes a crash after sidecar removal but before database
  removal recoverable: the durable intent and verified recovery copies identify
  the exact database path. A missing file alone is never treated as proof that
  the complete deletion succeeded.
- Never roll back an anchor generation, rewrite a journal, or remove a segment
  needed to verify the retained prefix. Local file-backed CAS protects against
  concurrent/stale local writers but not a privileged host administrator
  restoring or rewriting the entire local trust state.
### Operational behavior

- Provide dry-run planning and a human-readable explanation for every blocked
  candidate, without exposing sensitive data.
- Report disk pressure separately from deletion eligibility. No deletion occurs
  merely because a threshold is crossed.
- Emit bounded, redacted operational events for blocked plans, approval,
  intent publication, recovery-required states, and verified completion.
  External alert delivery remains the responsibility of #138.
- Document restore, incident response, key custody, legal hold, and operator
  responsibilities before enabling any deletion mode.

## Required validation

Issue #149 must add deterministic unit and fault-injection tests for:

1. Legal holds, insufficient copies, same-failure-domain copies, expired or
   mismatched verification, and missing trusted anchors.
2. Policy changes, approval bound to stale plan digests, actor/approval absence,
   and idempotent repeated requests.
3. Audit-intent publication failure, partial deletion, fsync failure, permission
   denial, disk-full, and completion-audit failure.
4. Process crash at every state transition, including guard advancement and
   each filesystem deletion boundary.
5. Restart reconciliation with stale, advanced, unavailable, or ambiguous
   local anchor-head state; when an external guard is configured, test its
   state as an additional gate. Ambiguous outcomes must retain data.
6. Reverification of the retained prefix and every required surviving copy
   before completion is reported.

## Initial rollout proposal (historical)

The original proposal limited the first increment to strict policy parsing,
read-only candidate assessment, blocked eligibility reports, and fault-injection
coverage. That rollout boundary was superseded by the accepted local execution
protocol and its implementation, documented in
[Local execution and restart recovery](#local-execution-and-restart-recovery-2026-12-16).
Automatic deletion remains disabled by default. Policy schema v1 always retains
manual-approval semantics. Unattended execution is available only when an
operator selects schema-v2 `policy_authorized` mode, enables automatic deletion,
and configures the trusted local machine actor. The runner derives the actor
from the operating-system UID and host identity; the coordinator independently
validates that actor and a deterministic audit reference bound to the exact
policy revision/digest and unexpired plan digest.
## Superseding product boundary (2026-12-15)

The original 2026-12-02 proposal treated an independently administered
external monotonic guard as a universal prerequisite. The following boundary
supersedes those earlier guard requirements and is consistent with #149 and
the closed/not-planned status of #207:

- The governed deletion engine is a product capability. Its implementation and deterministic crash-recovery tests must run locally and must not require an AWS account, cloud credentials, a customer-operated service, or an external operator.
- The configured local retention policy, verified paired anchors, independently verified surviving copies, exact approval/plan binding, append-only intent/completion journal, and restart-safe executor form the product deletion gate.
- Automatic deletion is available when the deployment explicitly enables it in its versioned policy and every evidence/governance predicate passes. A policy that does not enable automatic deletion remains non-destructive.
- The DynamoDB adapter and cross-account AWS qualification are optional deployment-specific hardening for operators who require an independently administered anti-rollback boundary. They are not a prerequisite for implementing or testing the local/self-hosted deletion engine.
- Local mode does not claim resistance to a privileged host administrator restoring or rewriting the entire local trust state. This threat-model limitation must be explicit; ambiguous state, invalid evidence, unavailable audit storage, and failed retained-prefix verification always retain data.

This superseding decision changes the implementation boundary, not the safety predicates. The local coordinator and crash/restart integration are implemented by Issue #420 / PR #428, and the explicit schema-v2 policy-authorized local runner is implemented by Issue #430 / PR #433. All parent product, governance, operational, and release acceptance criteria in #149 have now been verified and the issue is complete.

The following subsections record earlier implementation increments. Statements that no executor or deletion path existed describe those historical checkpoints and are superseded by the current local execution section at the end of this ADR.

## Historical checkpoint: read-only approval binding (2026-12-04)

The current policy/intent preparation path computes a canonical plan digest over
the policy digest, paired candidate identity and review flags, exact Evidence
and DecisionTrace segment IDs/content digests/sequence ranges, and the supplied
surviving-copy identities, failure domains, verification digests, and
verification timestamps. The external approval record must carry that exact
digest; intent preparation rejects a stale policy or changed segment plan.
The digest is persisted in the append-only intent record.

This is deliberately a partial plan binding, not the complete production plan
described above. The current metadata contract does not yet include independently
verified current/next anchor identities, a plan expiry, or a separately
authenticated approval principal. The policy assessor still trusts its caller
to have verified the upstream #194/#199 evidence. No destructive executor or
external guard transition is implemented, and deletion remains disabled.


## Expiring approval binding increment (2026-12-04)

Retention intent preparation now requires an explicit UTC plan expiry. The
expiry is included in the canonical approval digest and persisted in the
append-only intent. Preparation rejects an already-expired plan, and changing
the expiry invalidates the approval digest. The audit intent also rejects an
expiry that is not later than its request timestamp.

This closes the stale-approval lifetime slice only. The caller still supplies
the external approval reference and actor; identity/authenticity are not
verified here. The plan still lacks independently verified current/next anchor
identities and an executor/reconciliation state machine. Destructive deletion
remains unavailable and disabled.


## Historical checkpoint: current/next anchor identity binding (2026-12-06)

New retention intents now bind both the independently verified current anchor
identity and the planned next retained-prefix anchor identity (anchor ID,
generation, digest, previous digest, and verification-evidence digest) into the
canonical approval plan digest and append-only intent payload. The next anchor
must advance exactly one generation and extend the current anchor digest.

This remains a metadata-only binding: the caller must supply these identities
from the upstream verification evidence; the policy/audit modules do not
authenticate the source evidence, read the independent guard, or perform a
compare-and-swap. New intents use payload schema version 2. Existing version-1
intents remain verifiable as historical audit records, but they cannot receive
a new completion record because they lack the required anchor binding. No
executor or deletion path is introduced; `deletion_permitted` remains false. Any previously issued plan-digest v1 approval is
invalid for a new v2 intent and must be reissued against the anchor-bound digest;
no automatic approval migration or fallback is permitted.


## Historical checkpoint: mixed retained-prefix and full-history copy verification (2026-12-16)

The read-only review path distinguishes the working primary archive from redundant recovery copies:

- The primary is verified from the current signed retained-prefix anchor; it is not included in the anchor's `surviving_copies` set.
- Every independently verified local recovery copy listed by the anchor must still verify from genesis. The anchor's survivor inventory must match those local copies exactly; the primary and unverified `offsite_attested` copies are excluded from that set.
- Offsite-attested copies may be content-verified, but they do not count as independently verified survivors.
- The verifier walks the immutable signed anchor chain from generation one to the current generation. Each generation must advance exactly one paired Evidence/DecisionTrace rotation, and its signed sequence/hash boundary must match the corresponding full-history manifests.
- A legacy prefix that predates generation one is verified against the full-history recovery copies and may remain on the primary. It is outside the active retained suffix and is not a pending deletion target.
- Files from rotations already crossed by later signed anchors are different: if any remain on the primary, the verifier records their exact IDs and the review returns `pre_anchor_segments_require_intent_recovery`. It must not reinterpret those files as a fresh retention candidate.

This verification is read-only. It does not publish an anchor, create or repair a deletion intent, or unlink data. A pending/partial prune must be reconciled by the durable intent/executor path before another candidate is reviewed. No deletion path is enabled by this increment.


## Local execution and restart recovery (2026-12-16)

The local/self-hosted execution path is implemented in
`d2d.core.retention_execution.LocalRetentionExecutionCoordinator`:

- `preview` performs read-only candidate review and returns the exact
  current/next anchor identities, expiry-bound plan digest, and resolved
  primary targets.
- `execute` checks the explicit policy and approved digest, publishes and
  reads back the signed next anchor using local CAS, recomputes the digest,
  commits the durable intent, and invokes the deletion executor.
- `resume_pending` resumes one exact pending v3 intent after restart. If an
  anchor advanced without an intent, it returns a reconciliation blocker
  rather than inferring authorization.
- The full temporary-directory E2E uses real paired rotations, signed anchors,
  two independent full-history recovery copies, a file-backed head guard, and
  the durable journal. It injects a crash after manifest unlink and verifies
  that resume completes the exact prune and permits review of the next pair.

Automatic deletion remains disabled by default. Policy schema v1 remains manual.
For unattended execution, a deployment must explicitly select schema-v2
`policy_authorized` mode, set `automatic_deletion_enabled=true`, and configure
`trusted_machine_actor_id` to the local actor returned by
`d2d.core.retention_identity.local_machine_actor_id()`. The runner creates a
deterministic audit reference bound to the exact policy ID, revision, digest,
and plan digest; the coordinator independently validates the OS-derived actor
and reference before mutation. The runner is a library-level integration; no
public CLI or REST deletion endpoint is introduced.

Local mode does not claim privileged-host rollback resistance. Optional
DynamoDB/cross-account qualification remains deployment-specific hardening,
not a product dependency. Exact-head CI #2234 and Docker local-install
acceptance #873 passed for the implementation and crash/restart E2E. Issue
Issue #149 was completed after #430 / PR #433 added and validated the
policy-authorized local runner. Automatic deletion remains opt-in and disabled
by default; completion of the product acceptance gates does not enable it in
any deployment automatically.

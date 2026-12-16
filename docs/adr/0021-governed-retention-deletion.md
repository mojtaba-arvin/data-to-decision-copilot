# ADR 0021: governed retention and immutable-segment deletion

- Status: Proposed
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

## Decision proposal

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
- Persist a durable deletion-intent record before any destructive filesystem
  operation. It records actor, UTC time, policy revision, pair/segment IDs,
  sequence ranges, manifest/content digests, surviving-copy evidence, and
  expected local anchor-head generation/digest and, when configured, the
  optional external guard generation/digest.
- After the intent is durably published and fsynced, atomically advance the
  local anchor head from the exact expected generation/digest to the planned
  next anchor before unlinking any source segment. If an optional external
  guard is configured, its compare-and-swap must also succeed. Only confirmed
  required transitions permit deletion to begin; an ambiguous result stops the
  workflow and requires reconciliation without deleting source data.
- This ordering is intentionally conservative: a crash after guard advancement
  but before deletion leaves extra old segments, which can be retained safely;
  deleting first and advancing the guard later could leave the trusted head
  pointing at data that no longer exists.
- After every destructive step, fsync the relevant directory and record
  progress in a crash-recoverable state machine. Publish a completion record
  only after the resulting retained chain and surviving copies are reverified.
- Audit records are append-only and tamper-evident. If audit publication fails,
  deletion must not start; if completion publication fails, preserve enough
  durable intent/progress to recover without repeating or guessing.
- A repeated execution request with the same plan is idempotent. A different
  plan cannot reuse an old approval or intent.

### Crash recovery

- Model explicit states such as planned, approved, intent_committed,
  anchor_head_advanced, deletion_in_progress, verified, and completed.
  Transitions must be monotonic and validate exact prior state.
- On restart, reconcile the local durable intent with the persisted local
  anchor head, any configured external guard, and the surviving archive state.
- If the observed state cannot prove whether a destructive operation completed,
  do not retry deletion automatically. Retain all remaining material and
  require operator reconciliation.
- Never roll back an anchor generation, rewrite a journal, or remove a segment
  needed to verify the retained prefix.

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

## Rollout boundary

The first implementation may ship strict policy parsing, read-only candidate
assessment, blocked eligibility reports, and fault-injection coverage while
deletion remains unavailable. The policy assessor is metadata-only: callers
must provide anchor and copy facts only after the #199/#194 verifiers have
validated their source artifacts. It does not independently verify archives,
anchors, or copy evidence. Its `deletion_permitted` result remains false until
the repository-owned local head transition, executor, policy-defined approval
protocol, and #149 crash-recovery acceptance are implemented and verified.
An external anti-rollback guard is optional deployment-specific hardening,
not a product prerequisite. No CI fixture or repository automation may
fabricate operator approval or production qualification evidence.

No deletion is authorized by this proposed ADR.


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

This superseding decision changes the implementation boundary, not the safety predicates. It does not declare deletion implemented or enabled: #149 remains open until the executor, integration, recovery tests, and policy-driven automatic path are merged and verified.

## Implemented read-only approval binding increment (2026-12-04)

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


## Read-only current/next anchor identity binding increment (2026-12-06)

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


## Mixed retained-prefix and full-history copy verification (2026-12-16)

The read-only review path distinguishes the working primary archive from redundant recovery copies:

- The primary is verified from the current signed retained-prefix anchor; it is not included in the anchor's `surviving_copies` set.
- Every independently verified local recovery copy listed by the anchor must still verify from genesis. The anchor's survivor inventory must match those local copies exactly; the primary and unverified `offsite_attested` copies are excluded from that set.
- Offsite-attested copies may be content-verified, but they do not count as independently verified survivors.
- The verifier walks the immutable signed anchor chain from generation one to the current generation. Each generation must advance exactly one paired Evidence/DecisionTrace rotation, and its signed sequence/hash boundary must match the corresponding full-history manifests.
- A legacy prefix that predates generation one is verified against the full-history recovery copies and may remain on the primary. It is outside the active retained suffix and is not a pending deletion target.
- Files from rotations already crossed by later signed anchors are different: if any remain on the primary, the verifier records their exact IDs and the review returns `pre_anchor_segments_require_intent_recovery`. It must not reinterpret those files as a fresh retention candidate.

This verification is read-only. It does not publish an anchor, create or repair a deletion intent, or unlink data. A pending/partial prune must be reconciled by the durable intent/executor path before another candidate is reviewed. No deletion path is enabled by this increment.

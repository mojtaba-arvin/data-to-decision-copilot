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

## Implementation and rollout boundary

The local/self-hosted coordinator is implemented in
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

Automatic deletion remains disabled by default. A deployment must explicitly
enable it in its versioned local policy and supply an unexpired approval bound
to the exact plan digest. The coordinator is a library-level integration in
this increment; no public CLI or REST deletion endpoint is introduced. The
embedding host authenticates the actor/approval reference and controls who may
invoke execution.

Local mode does not claim privileged-host rollback resistance. Optional
DynamoDB/cross-account qualification remains deployment-specific hardening,
not a product dependency. Issue #149 remains open until every parent product,
governance, operational, and release acceptance criterion is independently
verified; passing the local execution E2E does not close #149.

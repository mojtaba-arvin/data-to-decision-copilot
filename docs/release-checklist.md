# Release checklist

A release is blocked until every applicable item below is verified against the
exact candidate commit. A green check on an earlier head SHA is not sufficient.

The currently published release is [v0.1.0 Beta on PyPI](https://pypi.org/project/data-to-decision-copilot/0.1.0/)
and the [v0.1.0 GitHub Release](https://github.com/mojtaba-arvin/data-to-decision-copilot/releases/tag/v0.1.0),
published 2026-12-13. The historical [0.0.2 alpha installation guide](installation/pypi-alpha.md)
is retained for the previous release; it is not the current install reference.

## Published v0.1.0 evidence — 2026-12-13

- Immutable annotated tag `v0.1.0` targets source commit
  `97f4a1173098f0b36858ec5397238f1808f896ef`; tag object was not moved.
- Target PR #383 merged as the guarded manual-recovery update. Gateway GH-001
  fix merged in Gateway PR #5156; the safe GitHub 422 diagnostic follow-up
  merged in Gateway PR #5178.
- Successful release workflow:
  [run #49141635315](https://github.com/mojtaba-arvin/data-to-decision-copilot/actions/runs/49141635315),
  Gateway request [#5181](https://github.com/mojtaba-arvin/github-agent-gateway/issues/5181).
  It ran on protected `main` SHA
  `df57abc634287b887fe6b45a9f3bfba633f5ce93` and checked out the exact
  `v0.1.0` tag for distribution construction.
- Build and smoke passed for wheel/sdist, the Linux x86_64 / CPython 3.13
  offline bundle, and CycloneDX SBOM. The attestation job independently
  verified the signed distribution/SBOM/offline evidence and negative-evidence
  rejection tests.
- PyPI publication succeeded using Trusted Publishing OIDC and the existing
  `pypi` Environment. Both distribution uploads returned HTTP 200 and PyPI
  publish attestations were generated.
  - Wheel SHA-256:
    `f43018cfb19d9130a7eb82d057ea3cd6b26ffc599ca6be38ac731a9e4240ce1f`
  - sdist SHA-256:
    `a904244b0c5b74ca4a38231e549451b532c036aadc1f886900426027701d4c50`
- GitHub Release ID `480650196` was published with wheel, sdist, offline
  bundle/checksum, and CycloneDX SBOM/checksum assets.
- The `pypi` Environment retains its existing `v*` policy and now also allows
  the exact protected `main` branch for guarded manual recovery. Admin bypass
  is disabled. The workflow requires the current default-branch SHA, exact
  requested tag, matching `confirm_tag`, tag ancestry, and successful
  verification jobs. No additional reviewer Environment or separate Release
  App is required.
- Provenance is deliberately described as two linked attestations: the SLSA
  build-provenance workflow identity is the guarded `main` invocation SHA;
  the signed CycloneDX predicate attached to the distribution artifacts and
  offline-bundle metadata bind them to exact tag commit
  `97f4a1173098f0b36858ec5397238f1808f896ef`. Do not claim that the SLSA
  workflow source identity itself is the tag commit.
- Issue #298 is complete. Issue #136 remains the post-publication task to
  capture immutable schema fixtures from the exact published artifact.

This document does not authorize or imply a future release; every subsequent
release still requires exact-candidate CI and its applicable authorization.

## Latest published release — 2026-12-13

The earlier `main` dispatch failed before runner allocation because the
`pypi` Environment did not yet include `main` in its deployment-branch
policy. The policy was updated additively to include only the protected
`main` branch while preserving the existing `v*` pattern; admin bypass was
disabled. The final publish run then passed both the PyPI and GitHub Release
jobs. The earlier attempt to dispatch the legacy tag-ref workflow was rejected
because the immutable tag's historical workflow definition does not declare
the newer dispatch inputs; the canonical tag was not modified.
## Source and integration

- [ ] Confirm the candidate is based on the intended integration branch and includes the reviewed dependency chain.
- [ ] Review the complete diff against the release base; resolve all merge conflicts.
- [ ] Confirm no credentials, production data, local databases, model blobs, or generated artifacts are committed.
- [ ] Confirm package version, README status, changelog, license, and release notes agree.

## Quality and behavior

- [ ] Ruff passes.
- [ ] Pyright strict passes.
- [ ] Full pytest suite and coverage report pass.
- [ ] Query-to-evidence end-to-end scenario passes on a synthetic catalog.
- [ ] Query-to-decision policy and trace persistence/replay tests pass.
- [ ] CLI installed-wheel smoke passes when the CLI is part of the candidate.
- [ ] REST, MCP stdio, and browser UI contract tests pass when interfaces are included.

## Security and data integrity

- [ ] SQL AST adversarial tests reject writes, external file/table functions, multi-statements, pragmas, and extension operations.
- [ ] Prompt-injection regression tests fail closed at the model-to-QueryPlan boundary.
- [ ] CSV/Parquet path, symlink, file-size, and malformed-input tests pass.
- [ ] Evidence and DecisionTrace tamper-detection tests pass.
- [x] The shared-bearer remote REST profile remains limited to trusted single-tenant TLS deployments (PR #164). The opt-in Linux tenant REST profile binds host-authenticated principals to tenant-specific Engine/store resources (#236, #252, #273). The optional first-party browser host now supplies explicit first-admin bootstrap, secure sessions, local user lifecycle, CSRF/Host/Origin checks, and role authorization (#335; PR #367). The optional remote MCP host now supplies OAuth 2.1 client credentials, resource-bound tokens, server-derived tenant/principal identity, scoped tools, and credential revocation (#336; PR #368). Their Compose integration and clean-machine acceptance passed on exact PR #369 head. This does not qualify multi-replica/active-active operation: keep one active process per tenant data root until the target-specific external qualification gates in #276 pass. #451's self-contained software qualification is complete but does not prove physical cross-host/managed-service failover. Remote ingress still requires the documented TLS-terminating proxy and allowlists; do not expose unauthenticated or loopback-default services directly to untrusted networks.
  - [ ] Customer firewall/routing policy and external trusted-source probes require real environment evidence (Issue #166); CI does not simulate customer approval. Use the [customer network-perimeter acceptance record](operations/customer-network-perimeter-acceptance.md) for each deployment.
- [ ] Query-history retention and sensitive-question storage are documented for the deployment.
- [ ] Dependency vulnerability audit has no unreviewed findings.

## Packaging and operations

- [ ] Wheel and source distribution build from the exact candidate commit.
- [ ] The exact-candidate offline bundle (wheel, sdist, Linux runtime wheelhouse, build metadata, and inner SHA-256 manifest) installs and exercises the CLI with package indexes disabled; the published archive digest and provenance are independently verified.
- [ ] If Ollama is used, the exact local model tag and real-inference smoke result are recorded separately from mocked CI.
- [ ] Benchmark results record row count, iterations, platform, Python, DuckDB, and model metadata where applicable.
- [ ] DuckDB execution is deployed with OS/container isolation for untrusted workloads; DuckDB memory limits are not treated as an OS sandbox.
- [ ] Release artifacts and their SHA-256 hashes are retained.

### Shutdown support boundary

- [ ] Claim hard-bounded REST shutdown only on POSIX platforms covered by the
  exact process-group/descendant-cleanup runtime tests. Windows remains
  graceful-only; do not generalize the POSIX guarantee to Windows.

## PR integration and publication

- [ ] Record a complete diff and risk review; the implementer may perform this self-review. Never fabricate an independent review or approval.
- [ ] All required protected-branch checks pass on the exact current head SHA; the branch is up to date and material review threads are resolved. Never bypass rulesets.
- [ ] The implementer may merge the PR when GitHub rules permit it.
- [ ] Tag the exact merged commit and publish the matching artifacts only after release-specific evidence and authorization are complete.
- [ ] Verify the published install instructions against the released artifacts.

PR merge is not release acceptance. Customer/production deployment, single-tenant security boundaries, benchmark claims, autonomous decision-generation gates, and any external acceptance remain separate.


## Resource and journal-growth measurements

The synthetic benchmark reports `peak_rss_bytes` using the operating system's
process high-water RSS counter. This is the process-wide maximum, includes setup
and warm-up, and is not an isolated DuckDB allocation measurement.

The `evidence_journal` report records committed evidence row count and SQLite
main-database file size after the measured query loop. It does not report
archive retention or deletion. Active Evidence and DecisionTrace SQLite
journals remain append-only; immutable archive rotation, checkpoint advancement,
crash recovery, startup trust, signed retained-prefix anchors, and redundant-copy
verification are implemented (#37, #199, #194). Governed retention/deletion
is implemented in #149; automatic deletion remains disabled by default,
and unattended execution requires explicit schema-v2 `policy_authorized`
configuration plus the configured trusted local machine actor. Issue #207 is
closed as `not_planned`; independent AWS guard qualification remains optional
deployment-specific hardening and is not evidence of production anti-rollback. WAL
sidecars are not included in this size.


## Remote REST authentication boundary

Remote REST binds require all three of: a bearer token supplied through the
D2D_REST_BEARER_TOKEN environment variable (minimum 32 characters), a PEM
TLS certificate, and its private key. The CLI accepts --tls-certfile and
--tls-keyfile; it never accepts the secret as a command-line argument. TLS
is enforced by the server with TLS 1.2 or newer, and all HTTP routes require the
same bearer credential. Keep the service behind a network firewall and rotate
credentials through the deployment secret manager using the
[REST credential and TLS rotation runbook](operations/secret-rotation.md).
Rotation requires a controlled service restart; there is no old/new token
overlap or hot reload. This is single-credential service authentication, not
per-user identity, role-based authorization, or tenant isolation; do not expose
it as a multi-tenant service.


## Verified journal backups (E9 groundwork)

Evidence and DecisionTrace journals support consistent SQLite online backups.
A backup is accepted only after the source journal verifies, is copied through
SQLite's backup API, and the copy independently verifies. Publication is atomic
and refuses to overwrite an existing backup. The report records the backup
SHA-256, byte size, record count, and chain-head hash. This primitive does not delete, compact, or expire journal entries. Archive
rotation and crash recovery are implemented separately (#37); signed
retained-prefix anchors (#199) and redundant-copy verification (#194) are
implemented. #149's local retention implementation is complete. Governed
retention/deletion remains disabled by default; unattended execution requires
explicit schema-v2 `policy_authorized` configuration and the configured trusted
local machine actor. Issue #207 is closed as `not_planned`; its real cross-account
AWS drill remains unexecuted and is optional deployment-specific hardening.


## Single-tenant operational readiness

The initial operational release target is a supported **single-tenant** deployment.
This gate does not authorize hostile-catalog execution, multi-tenant access, or
autonomous decision generation.

### First-run user journey

- [ ] A new operator can install from a clean supported environment using only
  the published instructions.
- [x] A synthetic demo catalog can be created with `d2d demo` and queried without writing application code; the command refuses to overwrite existing paths.
- [x] The REST golden path succeeds end to end on the shipped demo catalog:
  schema discovery → natural-language query → bounded read-only execution →
  persisted evidence → explicit human-authored decision submission →
  DecisionTrace listing and replay (PR #57).
- [ ] CLI, REST, and browser UI communicate success, abstention, validation
  failure, timeout, and unavailable-model states consistently.
  - [x] CLI query failures emit stable, redacted JSON error codes and distinct
    exit statuses for validation/policy rejection, timeout, worker, SQL
    execution, SQLite contention, storage, and unexpected failures (PR #85).
  - [x] Browser UI maps timeout, worker, storage, validation/policy rejection,
    catalog execution, service saturation, and unexpected failures to
    operator-facing messages; Playwright covers the expanded failure matrix
    with English/Persian policy-rejection messaging (PR #86).
  - [x] PR #99 aligns invalid-input, explicit abstention, and unavailable-model
    states across CLI/REST/browser and adds bilingual browser messages. Exact-head
    CI and trusted Commit governance passed; a live browser-to-service deployment
    drill remains open.
  - [ ] A live browser-to-service deployment drill remains open.
- [ ] Persian/English and RTL behavior are tested in the browser UI, not only
  in isolated formatting helpers.
  - [x] Chromium covers language switching, document `lang`/`dir`, query,
    decision, trace history, and timeout states (PR #77).
  - [x] PR #99 adds automated LTR/RTL viewport geometry checks at 320, 360,
    768, 1024, and 1440 CSS pixels. Human visual review remains open.

### Runtime operations

- [ ] Startup validates required configuration and fails with actionable
  messages; credentials are never passed as command-line values or logged.
  - [x] REST bind/port/token/TLS settings and TLS file loading are validated
    before service databases are created (PR #80).
- [x] Health and readiness checks distinguish process liveness from usable
  catalog/database/model dependencies; Ollama readiness checks the exact
  configured tag through a one-second metadata probe (PRs #52, #81). This does
  not prove successful inference.
- [ ] Graceful shutdown stops accepting new work and safely terminates or
  drains supervised workers within a bounded deadline.
  - [x] Active handlers are counted; SIGINT/SIGTERM stops the REST accept loop,
    waits for active handlers, and emits a warning when the configured drain
    observation threshold expires (PR #76). This is warning-only: server close
    still waits for non-daemon handlers; hard cancellation, a supervisor-owned
    deadline, and descendant containment remain unimplemented.
- [ ] Logs are structured, bounded, and redact credentials and sensitive query
  payloads by default.
  - [x] REST request and failure events use fixed JSON fields and redact
    query/error details (PRs #62, #65, #75).
  - [x] Isolated DuckDB worker lifecycle events use stable redacted JSON fields
    and bounded operational metadata; SQL, parameters, catalog paths, stderr,
    and results are excluded (PR #154).
  - [x] Independent worker-event monitoring/optional alert forwarding is implemented in PR #163.
  - [x] Provider, catalog, and persistence failure events are implemented in PR #170; see the [subsystem monitoring contract](operations/subsystem-monitor.md). The current application has no scheduled ingestion/background maintenance writer; future producers must add an event code and redaction tests. Cross-platform service-manager integration remains Issue #153.
- [ ] SQLite busy/locked errors, disk pressure, corrupt journals, query
  timeouts, and worker crashes have actionable operator signals.
  - [x] REST distinguishes SQLite contention, storage-full, query timeout,
    worker failure, and unexpected errors (PR #75).
  - [x] `d2d doctor --watch` emits bounded storage-pressure transitions with
    recovery hysteresis and read-only journal-integrity transitions. SQLite
    busy/locked, storage-full, unavailable, and integrity failures have
    separate stable codes; the periodic probe uses `PRAGMA quick_check(1)`
    rather than an unbounded application hash-chain scan.
  - [x] Isolated worker start, completion, timeout, cancellation, and failure
    events are logged locally with redacted bounded metadata (PR #154).
  - [x] The independent worker-event monitor and optional failure-alert
    forwarding are implemented in PR #163.
  - [x] Provider, catalog, and persistence failure events are implemented in
    PR #170; see [the subsystem monitoring contract](operations/subsystem-monitor.md).
    No scheduled ingestion/background maintenance writer currently exists;
    future producers must add event codes and redaction tests. Cross-platform
    service-manager integration remains Issue #153.
- [ ] Query-history and journal data lifecycle/retention behavior is explicit;
  no implicit deletion is allowed.
  - [x] Query history now retains all records by default; automatic pruning is
    opt-in through `--history-max-records N`.
  - [x] Explicit data lifecycle and backup-scope policy is documented in
    [the data lifecycle runbook](operations/data-lifecycle.md).
  - [ ] Evidence/DecisionTrace journal pruning remains disabled; source-data
    deletion and retention are controlled by the deployment owner.

### Backup, restore, and upgrades

The implementation contract and current shutdown boundary are recorded in
[ADR 0016](adr/0016-operational-recovery-and-bounded-shutdown.md). The runtime
recovery procedure is documented in
[the full runtime recovery runbook](operations/runtime-recovery.md).

- [x] A paired journal backup is restored into a fresh destination in a repeatable drill (PR #64).
- [x] The restored evidence and decision-trace journals independently verify
  and historical trace replay succeeds against the restored evidence store (PRs #63–64).
- [x] A full runtime recovery bundle contains the catalog and all three SQLite
  databases, records a versioned integrity manifest, and restores atomically
  into a new directory (PR #98; synthetic end-to-end tests and all five required
  CI jobs passed on exact head; customer-environment restore drill remains open).
- [ ] A clean deployment-environment restore/re-query drill is recorded with
  customer-approved RPO/RTO targets using the [customer RPO/RTO acceptance record](operations/customer-rpo-rto-acceptance.md) and [full runtime recovery runbook](operations/runtime-recovery.md); off-host encryption and authenticity remain deployment responsibilities.
- [x] Define schema-version-1 baselines for Evidence and DecisionTrace and add
  an additive, transactional unversioned-to-version-1 migration for query
  history; unsupported future versions fail closed (ADR 0018).
- [x] Freeze immutable fixtures from the first supported release and verify
  upgrade/open/backup/restore behavior against those exact artifacts. The exact
  v0.1.0 wheel was verified and its immutable fixture archive/checksum was
  attached to the v0.1.0 GitHub Release (Issue #136; workflow run #49145079789).
- [ ] Upgrade tests cover databases created by the previous supported release.
  This remains a future-release execution gate: no subsequent supported release
  has yet exercised compatibility against the v0.1.0 baseline.
- [x] The exact-candidate publish workflow verifies every earlier stable release
  fixture archive and completes journal/query-history backup and restore checks
  before PyPI publication (PR #394; metadata preflight PR #391).
- [ ] Offline installation is verified on each published OS/architecture/Python
  combination, including required native dependencies.

### Deployment boundary

- [x] The authenticated browser/MCP host path is implemented and covered by
  clean-machine Compose acceptance (#335, #336, #338; PRs #367–#369). Keep the
  shared-bearer REST profile documented as trusted single-tenant only; do not
  conflate it with the first-party browser identity boundary.
- [ ] Multi-replica/active-active deployment remains disabled. The supported
  topology is one active process per tenant storage root until distributed
  target-specific physical cross-host/standby qualification in #276 passes.
- [ ] OS/container policy must provide filesystem and network confinement
  before accepting hostile catalogs; a supervised worker process alone is not
  a complete sandbox.
- [x] Autonomous/model-generated decision planning is excluded from the
  current product scope. Issues #31 and #35 were closed as `not_planned`;
  keep the capability disabled unless a separately scoped feature is approved
  with an automated verifier and explicit release policy.
- [x] Core paired-journal rotation, checkpoint advancement, crash recovery, restore, and startup trust are implemented (#37; PRs #183, #186, #187, #190, #193). Exact-head CI runs #46600798921 and #46604831262 passed all required jobs.
- [x] Independently located redundant archive-copy verification is implemented in #194 (PR #196). Verification records operator-declared failure domains; it does not prove off-site placement or durability.
- [x] Signed retained-prefix anchors (#199) and independently located redundant-copy verification (#194) are implemented.
- [x] #149's local policy, verified-copy, anchor, audit, executor, and crash-recovery implementation is complete. Automatic retention deletion remains disabled by default; unattended execution requires explicit schema-v2 `policy_authorized` configuration and the configured trusted local machine actor. Issue #207 is closed as `not_planned`; its real cross-account AWS anti-rollback drill remains unexecuted and is optional deployment-specific hardening. No automatic deletion is enabled in a deployment by default.


### REST shutdown and request logging implementation boundary

The REST server records bounded JSON request events using only method,
normalized route, response status, timestamp, and duration. Request bodies,
questions, authorization headers, trace identifiers, and arbitrary URL paths
are not included. The CLI handles SIGINT and SIGTERM by stopping the accept
loop and waiting for active request handlers before closing shared service
resources.

The configured `--shutdown-drain-warning-seconds` is a warning threshold, not
a hard termination deadline. If requests remain active, shutdown logs the
active-request count and then waits in `server_close()` for non-daemon handler
threads. This preserves the shared-store close ordering, but a handler that
never completes can keep shutdown blocked beyond the warning threshold. On POSIX, the parent supervisor enforces an absolute shutdown deadline and
kills the worker process group, including query-worker descendants, on timeout.
This is the supported hard-bounded path. Windows remains graceful-only; do not
claim a hard bound there.


### Paired journal backup and restore

The operator workflow is available through `d2d journal backup` and
`d2d journal restore`. See
[`docs/operations/paired-journal-restore.md`](operations/paired-journal-restore.md).
This is a journal-only backup: catalog/source data, query history, config,
secrets, and model artifacts remain separate. The commands do not rotate or
prune active journals. POSIX REST shutdown is bounded by the parent supervisor;
Windows remains graceful-only and must not be described as hard-bounded.

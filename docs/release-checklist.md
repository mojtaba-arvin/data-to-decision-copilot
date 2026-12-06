# Release checklist

A release is blocked until every applicable item below is verified against the
exact candidate commit. A green check on an earlier head SHA is not sufficient.

The currently published PyPI/GitHub alpha baseline is `0.0.2`, released on
2026-12-03; see the [v0.0.2 GitHub pre-release](https://github.com/mojtaba-arvin/data-to-decision-copilot/releases/tag/v0.0.2).
The historical [0.0.1 alpha scope](releases/0.0.1-alpha.md) is retained for
provenance and is not the current release reference. Issue #234 tracks the
published 0.0.2 alpha and subsequent supported production release.
The first-supported-release checklist below is a future production-readiness
reference, not a retrospective gate for the already-published alpha. This
document does not authorize or imply a new release; every future release still
requires exact-candidate CI and its applicable authorization.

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
- [x] The shared-bearer remote REST profile is limited to a trusted single-tenant deployment using TLS; the installed drill rejects an unsafe wildcard bind before store creation and verifies the loopback-only listener (PR #164). A separate opt-in Linux single-process tenant REST profile binds host-authenticated principals to tenant-specific Engine/store resources; its adversarial cross-tenant acceptance is complete in #236, with the Engine identity/capability/budget contract in #252 and REST principal mapping in #273. This does not provide multi-replica/active-active support: the supported topology remains one active process per tenant data root until #276 is complete. Browser sessions, MCP caller authentication, and credential lifecycle remain embedding-host responsibilities. Do not expose the service to untrusted users or networks without the embedding host's identity/session controls.
  - [ ] Customer firewall/routing policy and external trusted-source probes require real environment evidence (Issue #166); CI does not simulate customer approval. Use the [customer network-perimeter acceptance record](operations/customer-network-perimeter-acceptance.md) for each deployment.
- [ ] Query-history retention and sensitive-question storage are documented for the deployment.
- [ ] Dependency vulnerability audit has no unreviewed findings.

## Packaging and operations

- [ ] Wheel and source distribution build from the exact candidate commit.
- [ ] Offline wheelhouse installation is verified on the target OS/architecture/Python version.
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
remains a separate gate (#149) and must stay disabled until #149 and the
independently administered monotonic-guard qualification in #207 pass. WAL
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
implemented. Governed retention/deletion remains disabled pending #149 and
production qualification of the independent monotonic guard in #207.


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
- [ ] Freeze immutable fixtures from the first supported release and verify
  upgrade/open/backup/restore behavior against those exact artifacts.
- [ ] Upgrade tests cover databases created by the previous supported release.
- [ ] Offline installation is verified on each published OS/architecture/Python
  combination, including required native dependencies.

### Deployment boundary

- [ ] Remote service remains single-tenant while shared-token authentication
  is the only remote identity mechanism.
- [ ] OS/container policy provides filesystem and network confinement before
  accepting hostile catalogs; a supervised worker process alone is not a
  complete sandbox.
- [ ] Autonomous decision generation remains disabled until the Persian/English
  semantic-verification release thresholds are met.
  - [ ] PR #97 adds an isolated structured DecisionPlan contract only; no default
    wiring, DecisionTrace persistence, or production semantic verifier is supplied.
    Issue #31 remains the release gate and Issue #35 remains open.
- [x] Core paired-journal rotation, checkpoint advancement, crash recovery, restore, and startup trust are implemented (#37; PRs #183, #186, #187, #190, #193). Exact-head CI runs #46600798921 and #46604831262 passed all required jobs.
- [x] Independently located redundant archive-copy verification is implemented in #194 (PR #196). Verification records operator-declared failure domains; it does not prove off-site placement or durability.
- [x] Signed retained-prefix anchors (#199) and independently located redundant-copy verification (#194) are implemented.
- [ ] Governed retention/deletion remains gated by #149 and production qualification of the independently administered monotonic guard in #207. No journal pruning or automatic deletion is enabled.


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

# ADR 0016: operational recovery bundle and bounded REST shutdown

## Status

Accepted architecture decision. The runtime recovery bundle is implemented
and has automated CI evidence (PR #98). This does **not** close Issue #50:
a customer-environment restore/re-query drill, deployment-specific RPO/RTO,
and external backup protection remain open.

Process-supervised, hard-bounded shutdown remains a design target, not an
implemented capability. The current REST shutdown behavior is described below
as implemented; no process supervisor, hard deadline, or cross-platform
descendant-containment guarantee is available.

## Context

The serving runtime uses a materialized DuckDB catalog and three SQLite
databases: Evidence, DecisionTrace, and query history. The older
`d2d journal backup/restore` command covers only the two append-only journals.
The REST server uses non-daemon request threads that share application stores.
Closing those stores while a handler is active risks corruption and
use-after-close failures.

## Implemented behavior: runtime recovery

PR #98 adds `d2d recovery backup` and `d2d recovery restore`. The version-1
bundle contains exactly:

1. The materialized DuckDB catalog.
2. An Evidence SQLite snapshot.
3. A DecisionTrace SQLite snapshot.
4. A query-history SQLite snapshot.
5. A canonical manifest containing format/package versions, database schema
   versions, artifact names/sizes/SHA-256 digests, catalog schema fingerprint,
   journal heads/counts, trace-reference count, and sanitized provider/model/
   history-retention settings.

Backup requires the REST/MCP/CLI workload and all other writers to be stopped.
It obtains an exclusive writable DuckDB connection and checkpoints the catalog;
a conflicting DuckDB process prevents this step. The operator must keep the
service stopped until publication completes. The implementation does not
coordinate arbitrary external writers or establish a globally atomic
cross-database point-in-time snapshot.

Before publication, the implementation validates SQLite integrity and schema,
verifies both journal chains and DecisionTrace-to-Evidence references, creates
SQLite online snapshots, re-verifies the snapshots, checkpoints/finalizes the
SQLite copies, computes artifact digests, writes and fsyncs the manifest, and
publishes the staged directory with atomic no-replace semantics. It does not
rotate, prune, or rewrite the live journals.

Restore accepts a bundle directory and a destination that does not already
exist. It validates the manifest format/digest, exact artifact inventory,
artifact sizes and SHA-256 digests, supported database schema versions,
SQLite integrity/schema, both journal chains, trace/evidence references,
catalog schema fingerprint, and recorded journal heads/counts. It stages the
four database files, fsyncs them, and publishes the directory atomically
without replacing an existing destination.

### Recovery failure and test boundaries

The implementation rejects unsafe or missing source paths, duplicate database
paths, invalid runtime metadata, an existing destination, a busy/locked
DuckDB catalog, invalid SQLite data/schema, invalid journal chains or
cross-references, malformed/unsupported manifests, missing or unexpected
artifacts, digest/size mismatches, and invalid restore destinations. Failures
before the final directory rename do not publish the staged destination.

The final rename is the visibility/commit point. If the subsequent parent
directory fsync fails, the command can report an error even though the
destination directory is already visible; operators must inspect and verify
that path before retrying. Do not assume every reported failure means no
destination exists.

Automated tests in `tests/test_runtime_recovery.py` cover:
- A synthetic four-database backup/restore and restored query-history content.
- Sanitized manifest configuration and exclusion of secret-like fields.
- Tampered artifact rejection without publishing the restore destination.
- Refusal to overwrite existing backup and restore destinations.
- Rejection of a malformed query-history schema without repairing the source.

PR #98's exact-head CI run [#664](https://github.com/mojtaba-arvin/data-to-decision-copilot/actions/runs/46345766236)
passed Quality (Ruff, Pyright, tests/coverage), dependency audit, package/
installed-wheel smoke, offline wheelhouse journey, and browser UI checks;
optional real Ollama inference was skipped. These are automated repository
tests, not a customer deployment restore drill.

The tests do not establish exhaustive process/power-loss injection, disk-full
behavior at every fsync/rename boundary, concurrent writers across all stores,
or a globally atomic snapshot under external mutation. Operators must quiesce
all writers. A successful restore verifies the four bundled data files; it
does not prove source-data rebuildability or external-service availability.

## Explicit external dependencies and exclusions

- Original CSV/Parquet inputs and source-system snapshots are not included.
  Retain immutable source versions/checksums separately when rebuildability or
  regulatory reproducibility is required.
- Secrets, REST bearer tokens, TLS private keys, secret-manager state, and
  host/network configuration are excluded and must be restored separately.
- Ollama model weights/runtime are excluded. The manifest records provider/model
  identity only; re-provision and verify the model independently.
- The bundle is local and integrity-checked, not encrypted, signed, or
  automatically copied off-host. SHA-256 detects changes relative to the
  manifest; it is not detached authenticity if an attacker can rewrite both.
  Access control, encryption, off-host copies, and authenticity controls remain
  deployment responsibilities.
- The workflow remains single-tenant. It does not add tenant isolation,
  hostile-catalog sandboxing, or autonomous-decision readiness.
- Core paired-journal rotation and crash recovery are implemented under the operator quiescence and startup-trust requirements. Retention, pruning, and automatic deletion remain disabled pending #194, #199, and #149.

A successful restore means the bundled data files and their internal journal/
evidence relationships passed verification. It does not claim recovery of
excluded dependencies, global consistency with external systems, or a
customer-tested RPO/RTO.

## Implemented behavior: REST shutdown

The CLI's REST serving path handles SIGINT/SIGTERM by stopping the HTTP
accept loop, joining the acceptor, and waiting for active request handlers
before closing shared service resources. The server counts active handlers.
The configured `--shutdown-drain-warning-seconds` bounds only the idle-wait
observation period: if handlers remain active, the CLI emits a structured
warning with the active-request count and then calls `server_close()`.
Because request threads are non-daemon and `server_close()` joins them,
shared stores are not deliberately closed underneath active handlers.

The automated regression test `test_rest_server_tracks_active_requests_before_close`
blocks a request, confirms the active count, confirms `wait_for_idle(0.01)`
reports not idle, confirms `server_close()` remains blocked while the handler
is live, then releases the handler and verifies close completes.

This is graceful wait/drain ordering, **not** bounded shutdown. A handler that
never returns can keep `server_close()` and service shutdown blocked beyond
the warning threshold. There is no parent supervisor enforcing an absolute
deadline, no forced termination result, and no verified process-group/
Windows Job Object containment for query-worker descendants. Do not describe
this behavior as a hard timeout or claim that all workers are forcibly stopped.

## Design target: hard-bounded shutdown

Retain the following design constraints for future implementation:

- Do not kill individual request threads, make handlers daemon-only, or close
  shared stores underneath active requests.
- Move the REST serving runtime behind a parent/child process-supervision
  boundary. The parent owns the absolute deadline; the child owns the HTTP
  server and shared in-process stores.
- The child stops accepting work and drains during its graceful interval. The
  parent may terminate the child process boundary only after the deadline.
- Query-worker descendants must be contained (POSIX process groups and Windows
  Job Objects, or an explicitly supported alternative) so forced shutdown
  cannot leave orphan workers.
- Report graceful versus forced termination. Claim a platform-specific hard
  deadline only after signal, deadline-expiry, descendant, and supervisor
  failure tests pass on that platform.

## Remaining acceptance work

1. Run a clean deployment-environment recovery and re-query drill.
2. Record deployment-specific RPO/RTO and operator-visible outcomes.
3. Validate encrypted/off-host backup, access control, and authenticity under
   the deployment backup policy.
4. Re-provision and verify excluded source/model dependencies independently.
5. Implement and test process-supervised shutdown, including deadline expiry,
   worker descendants, signals, and supervisor failure on each claimed OS.
6. Keep retention/pruning/deletion disabled until redundant-copy verification
   (#194) and governed retention/deletion policy (#149) are implemented and accepted.
   Core rotation/recovery/restore is tracked as complete in #37.


## Proposed implementation under validation: PR #130

PR #130 adds a POSIX-only parent/child supervisor. This section describes the
candidate implementation and is not an acceptance claim until exact-head CI
passes and the PR is merged.

- The CLI parent validates configuration, starts `python -m d2d.cli serve` in
  a new session/process group, and does not construct the application service
  or open database handles.
- The child owns the HTTP server and all shared stores. On parent SIGINT/SIGTERM,
  the parent sends SIGTERM to the child process only. The child stops accepting
  work and drains handlers; query workers are not signalled during this grace
  interval.
- When `--isolated-worker` is enabled, query workers inherit the supervised
  server process group. Standalone query workers retain their independent
  process groups and their own timeout cleanup behavior.
- If the child does not exit within `--shutdown-timeout-seconds` (default 20,
  accepted range 0.1–300), the parent sends SIGKILL to the entire process group.
  The parent returns 124 when forced termination was required.
- The supervisor also cleans up descendants left behind after an ordinary
  child exit and kills the process group if its own control path raises.
- Non-POSIX platforms retain graceful shutdown only and emit an explicit
  `bounded_shutdown_unsupported` warning. Windows Job Objects are not
  implemented; do not claim a hard deadline there.

The supported hard-bound claim is limited to tested POSIX process-group
semantics. The parent deadline is the application-level bound; a service
manager must set its own stop timeout above that deadline plus the documented
cleanup tolerance. A service manager should send the initial stop signal to
the parent and retain a final cgroup/process-tree kill as a backstop. Automatic
restart policy remains the service manager's responsibility.

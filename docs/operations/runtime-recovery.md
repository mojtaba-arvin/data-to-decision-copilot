# Full runtime recovery bundle

## Scope and preconditions

The `d2d recovery backup` command creates a versioned recovery bundle for a
stopped single-tenant runtime. Stop the REST/MCP/CLI workload and all other
writers before running it. The backup opens the DuckDB catalog with an
exclusive writable connection and checkpoints it; this fails when another
DuckDB process still owns the catalog. Keep the service stopped until the
bundle has been published. The command does not coordinate or stop external
processes that do not use this catalog.

The bundle contains exactly:

- The materialized DuckDB catalog.
- The Evidence SQLite journal.
- The DecisionTrace SQLite journal.
- The query-history SQLite database.
- A canonical versioned manifest with artifact sizes and SHA-256 digests,
  database schema versions, catalog schema fingerprint, journal heads/counts,
  package version, and sanitized provider/model/history-retention settings.

All three SQLite databases pass `PRAGMA integrity_check`; both journal chains
and every DecisionTrace-to-Evidence reference are verified. SQLite snapshots
use the SQLite backup API and are finalized as standalone database files.
The catalog is checkpointed, copied only after the DuckDB connection closes,
and independently opened read-only to recompute its schema fingerprint.
The complete staged bundle is published atomically without replacing an
existing destination.

**Quiescence is an operator precondition, not a cross-store lock protocol.**
The DuckDB lock detects a conflicting DuckDB process, but the command does not
stop arbitrary SQLite or external writers. Stop every writer and prevent
service restart until backup publication completes. Separate online snapshots
do not by themselves establish one globally atomic recovery point.

## Create a bundle

The explicit-path commands in this document describe unscoped single-tenant
recovery. For tenant-scoped deployments, use the protected tenant registry
with `--tenant-resources` and `--tenant-id`; source paths are derived from the
registry and bundle/restore paths are confined to the tenant's recovery root.
The CLI rejects tenant IDs supplied without the registry. See the
[tenant-scoped recovery procedure](tenant-runtime.md#recovery).


Run from the supported Python environment with the application stopped:

```bash
d2d recovery backup \
  --catalog ./analytics.duckdb \
  --evidence-db ./d2d-evidence.sqlite \
  --trace-db ./d2d-traces.sqlite \
  --history-db ./d2d-history.sqlite \
  --provider ollama \
  --model qwen3:8b \
  --output ./backups/runtime-2026-11-28
```

Omit `--provider` and `--model` for the default rule-based planner. Supply
`--history-max-records N` only when the runtime was configured with that
explicit history-retention limit. The command emits a JSON report containing
the artifact count, catalog fingerprint, journal heads/counts, and trace
cross-reference count. It never rotates, prunes, or rewrites active journals.

## Restore to a new directory

The destination must not exist:

```bash
d2d recovery restore \
  --bundle ./backups/runtime-2026-11-28 \
  --output ./recovered/runtime
```

Restore validates the manifest format and digest, exact artifact inventory,
sizes, SHA-256 digests, supported schema versions, SQLite integrity/schema,
journal chains, trace/evidence references, catalog schema fingerprint, and
recorded journal heads/counts before atomically publishing the four databases.
It stages and fsyncs the restored files and refuses to replace an existing
destination.

If validation or staging fails before the final directory rename, the
destination is not published. The rename is the visibility/commit point:
a parent-directory fsync error after that rename can still leave the destination
visible even if the command reports failure. If a command fails near publication,
inspect the destination and verify its manifest/artifacts before retrying;
do not assume that a reported error means the path is absent.

The report returns the sanitized provider/model/retention settings; use those
settings when reconstructing the service:

```bash
d2d serve \
  --catalog ./recovered/runtime/catalog.duckdb \
  --evidence-db ./recovered/runtime/evidence.sqlite \
  --trace-db ./recovered/runtime/decision-traces.sqlite \
  --history-db ./recovered/runtime/query-history.sqlite \
  --provider ollama --model qwen3:8b
```

Re-provision and verify Ollama separately if it is used. Do not copy secrets
into shell history; supply the REST bearer token through the configured
environment variable and TLS files through protected deployment paths.

## Implemented failure handling and verification evidence

The implementation fails closed for invalid/unsafe source paths, duplicate
database paths, invalid runtime metadata, an occupied destination, a catalog
that cannot be exclusively opened/checkpointed, invalid SQLite integrity or
schema, invalid journal chains or trace/evidence references, unsupported or
malformed manifests, missing/unexpected artifacts, artifact size/digest
mismatches, and invalid restore destinations.

The automated tests in `tests/test_runtime_recovery.py` cover the four-database
round trip, manifest secret exclusion, tampered-artifact rejection without
restore publication, no-overwrite behavior, and malformed query-history schema
rejection. PR #98 exact-head CI [run #664](https://github.com/mojtaba-arvin/data-to-decision-copilot/actions/runs/46345766236)
passed all five required CI jobs. Optional real Ollama inference was skipped.

These tests do not constitute exhaustive disk-full/fsync/rename fault
injection, process/power-loss testing, concurrent-writer stress across all
stores, a customer-environment restore drill, or a measured RPO/RTO. Those
remain open operational acceptance work.

## Exclusions and operational limits

The bundle is a local integrity-checked recovery artifact, not an encrypted,
signed, off-host archive service. Protect it with OS access controls, encrypt
it at rest, and copy it to a separate host using the organization's approved
backup system. SHA-256 detects accidental changes relative to the manifest;
it is not a detached authenticity signature against an attacker who can
rewrite both files and manifest.

The bundle deliberately excludes original CSV/Parquet/source snapshots,
source-system credentials, REST bearer tokens, TLS private keys, host/network
configuration, secret-manager state, and Ollama model weights. Retain immutable
source snapshots and checksums separately when catalog rebuildability or
regulatory reproducibility is required. Restore does not provide a globally
atomic snapshot of external systems. RPO/RTO targets and a customer-environment
restore drill remain deployment-specific release gates.

This recovery workflow does not change the shared-token security model:
remote REST remains trusted single-tenant only. It does not establish Issue
#33 tenant isolation or Issue #31 autonomous recommendation readiness. Linux
hostile-catalog queries require the explicit Docker sandbox mode delivered by
#34; macOS and Windows hostile-catalog execution remain unsupported pending
#211. Core paired-journal rotation and crash recovery are implemented under
the operator quiescence and startup-trust requirements. Redundant-copy
verification (#194) and signed retained-prefix anchors (#199) are implemented.
Governed retention/deletion remains disabled pending #149 and production
qualification of the independently administered monotonic guard in #207.


## Foreground storage-pressure watch

For a continuously refreshed, read-only view of filesystem pressure, run:

```bash
d2d doctor --watch --interval-seconds 30 \
  --catalog ./analytics.duckdb \
  --evidence-db ./d2d-evidence.sqlite \
  --history-db ./d2d-history.sqlite \
  --trace-db ./d2d-traces.sqlite \\
  --journal-archive-dir ./journal-archive
```

The command emits newline-delimited JSON transition events and stops cleanly
with Ctrl-C. Warning and critical recovery use a two-percentage-point
hysteresis by default to avoid alert flapping. Event payloads contain logical
filesystem names and measured free percentage, not filesystem paths or
application data. This remains foreground polling rather than a self-daemonizing process; a
separate hardened Linux/systemd service unit is available. The monitor reports
filesystem-pressure transitions and bounded structural journal-integrity
states, while the independent event tailer collects allowlisted worker and
non-worker subsystem failures. It does not perform an unbounded full
application hash-chain scan. Optional external alert delivery is separately
configured and remains disabled unless an operator supplies an approved
destination and host allowlist. Keep the existing one-shot `d2d doctor`
command for a single snapshot.


## POSIX REST shutdown supervision

On POSIX systems, `d2d serve` runs under a parent supervisor. The child owns
the server and database handles; the parent enforces an absolute shutdown
deadline:

```bash
d2d serve --catalog ./analytics.duckdb \
  --shutdown-drain-warning-seconds 10 \
  --shutdown-timeout-seconds 20
```

The parent forwards SIGINT/SIGTERM to the server child so active requests can
drain. If the child does not exit by the configured deadline, the parent kills
the child process group, including supervised query-worker descendants. Exit
status 124 indicates forced termination. The default deadline is 20 seconds;
the accepted range is 0.1–300 seconds. This is a shutdown deadline, not a per-request or query-execution timeout; query workers retain their independent execution limits.

For a systemd deployment, keep the service-manager stop timeout longer than
the CLI deadline plus cleanup tolerance. Use a final cgroup kill as a backstop;
for example, with a 20-second CLI deadline, configure `TimeoutStopSec=25s`
and `KillMode=mixed` so the initial SIGTERM reaches the supervisor and
systemd retains a final process-tree cleanup. Configure `Restart=on-failure`
if automatic restart is desired; restart policy is owned by systemd, not by
the CLI supervisor. Validate the complete unit on the target distribution.

The hard-bounded shutdown guarantee is POSIX-only. Windows does not have
Job Object containment in this release and remains graceful-only; do not
represent its shutdown as hard-bounded. This supervisor does not replace
journal recovery, backup verification, or a customer restore drill.


## Customer RPO/RTO acceptance

The recovery procedure describes the application-level bundle and restore
checks; it does not define a customer's acceptable data-loss interval or
recovery-time commitment. Before a production exercise, obtain customer
approval for the RPO/RTO targets, backup cadence, source-data snapshot/rebuild
method, off-host copy, encryption/key custody, credential recovery, downtime
window, rollback authority, and success criteria using the
[customer RPO/RTO acceptance record](customer-rpo-rto-acceptance.md).

During the exercise, record the exact bundle/manifest and artifact SHA-256
digests, source cutoff and recovery-trigger timestamps, restore start/end,
journal verification and trace/evidence replay, and the first successful
agreed query-to-evidence-to-decision journey. Calculate observed RPO/RTO from
the customer's approved definitions; do not infer them from process startup,
database open, or synthetic CI measurements.

The worksheet is a blank customer-owned template. Repository CI and
maintainers must not supply customer objectives, production evidence, or
sign-off. An untested, failed, or unapproved target remains an open release
gate. The opt-in off-host encrypted archive implementation is delivered under #159
and has passed its exact-head CI and disposable LocalStack/real-age integration
checks; final post-merge main CI confirmation remains pending. Actual AWS
account/IAM, bucket-policy, Object Lock, workload-identity, outage, and
deployment-owner restore qualification belongs to #215. Customer-specific
RPO/RTO acceptance remains #160.

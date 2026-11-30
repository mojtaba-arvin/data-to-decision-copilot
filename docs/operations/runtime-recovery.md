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
#33 tenant isolation, Issue #34 hostile-catalog sandboxing, or Issue #31
autonomous recommendation readiness. Journal rotation, pruning, and automatic
deletion remain disabled.


## Foreground storage-pressure watch

For a continuously refreshed, read-only view of filesystem pressure, run:

```bash
d2d doctor --watch --interval-seconds 30 \
  --catalog ./analytics.duckdb \
  --evidence-db ./d2d-evidence.sqlite \
  --history-db ./d2d-history.sqlite \
  --trace-db ./d2d-traces.sqlite
```

The command emits newline-delimited JSON transition events and stops cleanly
with Ctrl-C. Warning and critical recovery use a two-percentage-point
hysteresis by default to avoid alert flapping. Event payloads contain logical
filesystem names and measured free percentage, not filesystem paths or
application data. This is foreground polling: it is not a daemon, external
alert delivery integration, or a service-manager unit. It checks filesystem
capacity only; it does not yet verify journal integrity or monitor worker
lifecycle. Keep the existing one-shot `d2d doctor` command for a single
snapshot.


## Run the storage watch in the background with systemd (Linux)

The foreground `d2d doctor --watch` command can be supervised by systemd.
The repository includes a hardened example unit at
`contrib/systemd/d2d-storage-monitor.service` and a non-secret environment
template at `contrib/systemd/storage-monitor.env.example`.

1. Install the application into `/opt/d2d/venv` and create the service data
   directory. Create a dedicated `d2d` system account with no login shell.
2. Copy the environment example to `/etc/d2d/storage-monitor.env`; set the
   absolute paths to the four runtime stores and the polling interval.
3. Keep the environment file root-owned and group-readable only by the
   `d2d` service group. Ensure the service account can traverse the parent
   directories for the paths being monitored.
4. Copy the unit to `/etc/systemd/system/d2d-storage-monitor.service`, review
   the executable path and account, then run:

   ```bash
   sudo systemctl daemon-reload
   sudo systemctl enable --now d2d-storage-monitor.service
   sudo journalctl -u d2d-storage-monitor.service -f
   ```

The unit runs as an unprivileged user, has a read-only filesystem view, no
Linux capabilities, and sends JSONL transition events to the system journal.
It restarts on failure and handles SIGINT for a clean stop. Forward journald
events to the deployment's configured alerting system if external notification
is required; this unit does not send email, webhooks, or cloud alerts.

This is Linux/systemd integration only. It monitors filesystem capacity; it
does not yet classify journal corruption or observe worker crashes/timeouts.
It does not read or modify database contents and does not delete data.

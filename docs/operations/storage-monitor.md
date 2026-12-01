# Background storage monitoring with systemd (Linux)

The foreground `d2d doctor --watch` command can be supervised by systemd.
The repository includes a hardened example unit at
`contrib/systemd/d2d-storage-monitor.service` and a non-secret environment
template at `contrib/systemd/storage-monitor.env.example`.

1. Install the application into `/opt/d2d/venv` and create the service data
   directory. Create a dedicated `d2d` system account with no login shell.
2. Copy the environment example to `/etc/d2d/storage-monitor.env`; set the
   absolute paths to the catalog, three SQLite stores, the paired journal
   archive root, the polling interval, and the shared worker-event log path.
   Set `D2D_JOURNAL_ARCHIVE_DIR=/var/lib/d2d/journal-archive`. Create that
   directory owned by `d2d` with mode `0700`; the monitor reads it but never
   writes or prunes it.
3. Keep the environment file root-owned and group-readable only by the
   `d2d` service group. Ensure the service account can traverse the parent
   directories for the paths being monitored. The archive root must not be
   group- or other-writable and must be readable by the service account.
4. Configure the application service to run with `--isolated-worker
   --worker-event-log $D2D_WORKER_EVENT_LOG`. The app and monitor must run as
   the same restricted service account because the event file is mode
   `0600`. The application creates a bounded 1 MiB JSONL log with two rotated
   backups; it does not log SQL, parameters, catalog paths, stderr, or results.
5. Copy the unit to `/etc/systemd/system/d2d-storage-monitor.service`, review
   the executable path and account, then run:

   ```bash
   sudo systemctl daemon-reload
   sudo systemctl enable --now d2d-storage-monitor.service
   sudo journalctl -u d2d-storage-monitor.service -f
   ```

The unit runs as an unprivileged user, has a read-only filesystem view, no
Linux capabilities, and emits JSONL transition events to the system journal.
It restarts on failure and handles SIGINT for a clean stop. With the example
`PrivateNetwork=true` setting it cannot send external notifications. Webhook
delivery requires an explicit alert destination/host allowlist and a separately
reviewed network-sandbox override; journald forwarding remains available.

At startup, the monitor independently verifies the paired archive chain and
requires active non-genesis checkpoints to match its Evidence and DecisionTrace
heads. A pending rotation intent, missing archive, or tampered segment prevents
the monitor from reporting healthy. The same `--journal-archive-dir` must be
configured on the application service.

The watch process also runs read-only SQLite structural checks for the Evidence,
DecisionTrace, and query-history databases every 300 seconds by default
(configurable with `--integrity-interval-seconds`). These checks use
`PRAGMA quick_check(1)` and required-table presence, and emit redacted JSONL
transitions that distinguish integrity failures, transient busy/locked states,
storage-full errors, and unavailable files. They do not create or modify a
database. They do not walk the complete application hash chain; use the
journal verification/backup workflow for cryptographic chain verification.

## Isolated query-worker lifecycle events

When the application executes a query with `--isolated-worker`, the parent
process emits structured lifecycle events for worker start, successful
completion, timeout, cancellation, process-start failure, and abnormal or
invalid worker responses. When configured with
`--worker-event-log /var/lib/d2d/worker-events.jsonl`, it writes those events
to an owner-only (mode `0600`), bounded rotating JSONL file (1 MiB plus two
backups). The file contains only bounded operational metadata; SQL text,
query parameters, catalog paths, worker stderr, and result data are excluded.
On POSIX it is created with mode `0600`; on Windows, explicitly restrict NTFS
ACLs to the application and monitor identities because POSIX mode bits are not
an access-control guarantee.

Configure the same path on the independent monitor:

```bash
d2d doctor --watch \
  --worker-event-log /var/lib/d2d/worker-events.jsonl \
  --worker-event-interval-seconds 1
```

The monitor opens the file read-only, starts at EOF when it already exists,
detects truncation/rotation, and forwards only the allowlisted failure events
(start failure, timeout, and abnormal/invalid response). Successful and
cancelled worker events are not external alerts. If the file does not exist
when the monitor starts, it begins reading when the application creates it.
The event source is best-effort: the bounded rotating log can discard older
events, and the monitor keeps its read cursor in memory only.

The example systemd monitor unit uses `PrivateNetwork=true` and therefore
cannot reach an external webhook. Keep that default unless outbound delivery
is explicitly required and reviewed. Enabling webhooks requires a deliberate
network-sandbox override plus an outbound firewall allowlist; configure the
existing HTTPS destination, exact-host allowlist, and token environment
variable only after that review. The dispatcher remains opt-in and does not
block monitor polling or query execution.

This monitor integration covers isolated DuckDB worker failures and the
provider, catalog, and persistence failure events documented in the
[non-worker subsystem monitoring contract](subsystem-monitor.md). The current
application has no scheduled ingestion or background maintenance writer; new
background jobs must add explicit event producers and deterministic tests.
Cross-platform service integration remains tracked in Issue #153. No data is
deleted or mutated by the event monitor or SQLite integrity probes.

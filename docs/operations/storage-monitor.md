# Background storage monitoring with systemd (Linux)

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
process emits structured lifecycle log messages for worker start, successful
completion, timeout, cancellation, process-start failure, and abnormal or
invalid worker responses. Failure events include only bounded operational
metadata such as exit status, duration, and byte counts. SQL text, query
parameters, catalog paths, worker stderr, and result data are not included.
Timeout and failure events use warning/error log levels so they remain visible
under the default Python logging threshold; successful start/completion events
require INFO logging to be enabled.

These are application-process logs, not samples collected by the independent
`d2d doctor --watch` process. Route the application's logs through the
deployment's local logging service. They are not currently forwarded by the
monitor's external-alert dispatcher.

This remains Linux/systemd integration only. Non-worker non-REST subsystem
failures and cross-platform service integration remain open (see Issues #125
and #153). No data is deleted or mutated by the integrity probes.

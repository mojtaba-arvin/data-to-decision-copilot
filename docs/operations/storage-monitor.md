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

This remains Linux/systemd integration only. Worker crashes/timeouts and
non-REST subsystem failures are not yet monitored. No data is deleted or
mutated by the integrity probes.

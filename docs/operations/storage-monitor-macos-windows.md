# Cross-platform storage monitor services

This guide covers the read-only `d2d doctor --watch` monitor. It does not
install or supervise the analytics API itself.

## Support target and evidence boundary

| Platform | Deployment target | Service manager | Current validation |
|---|---|---|---|
| macOS | macOS 13 Ventura and newer, Python 3.13 | launchd LaunchDaemon | native bootstrap/identity/graceful-bootout smoke test on macOS CI |
| Windows | Windows 11 22H2+ and Windows Server 2022+, Python 3.13 x64 | WinSW v2.14.2 + Windows Service Control Manager | XML/policy checks plus a native WinSW install/start/restart/stop/uninstall smoke test on Windows CI |

These are deployment targets, not a claim that native service-manager acceptance
has passed. The cross-platform CI matrix exercises launchd on a native macOS runner and
WinSW/SCM on a native Windows runner. Those smoke tests validate service
manager lifecycle and the configured service identity, but do not certify a
customer host's local filesystem layout, account policy, firewall, upgrade
procedure, or backup/recovery operations.

The monitor is read-only: it inspects filesystem capacity, SQLite structural
integrity, and the optional worker-event JSONL source. It does not prune,
repair, or rewrite journals. External alert delivery is disabled in both
templates. Service stdout/stderr is captured locally; worker events remain
redacted JSONL metadata.

## macOS launchd

Template: `contrib/macos/com.data-to-decision-copilot.storage-monitor.plist`.

1. Install the application into `/opt/d2d/venv`; create the data and log
   directories. Create a dedicated non-login `_d2d` account/group using the
   host's approved account-management process.
2. Grant `_d2d` read/traverse access to the four data stores and worker-event
   file, and read/traverse access to `/var/lib/d2d/journal-archive`; grant
   write access only to `/var/log/d2d`. The archive root must be owned by
   `_d2d` with mode `0700` and must not be group- or other-writable. Ensure
   the application producer can write the worker-event file if that source is enabled.
3. Review the absolute paths and Python environment in the plist. Install it
   root-owned and non-writable by the service account:

   ```bash
   sudo install -o root -g wheel -m 0644 \
     contrib/macos/com.data-to-decision-copilot.storage-monitor.plist \
     /Library/LaunchDaemons/com.data-to-decision-copilot.storage-monitor.plist
   sudo plutil -lint /Library/LaunchDaemons/com.data-to-decision-copilot.storage-monitor.plist
   sudo launchctl bootstrap system \
     /Library/LaunchDaemons/com.data-to-decision-copilot.storage-monitor.plist
   sudo launchctl print system/com.data-to-decision-copilot.storage-monitor
   ```

4. View output in `/var/log/d2d/storage-monitor.log` and
   `/var/log/d2d/storage-monitor-error.log`. launchd restarts non-zero exits
   with a five-second throttle. The monitor maps SIGTERM to its normal
   KeyboardInterrupt cleanup path.
5. Stop with `sudo launchctl bootout system/com.data-to-decision-copilot.storage-monitor`.
   Restart by bootstrapping the plist again. The five-second `ExitTimeOut`
   bounds launchd's wait before forced termination.
6. Upgrade by booting out the job, replacing the venv/package, validating the
   plist again, and bootstrapping. Recovery is a restart plus inspection of
   monitor logs and the JSONL event source; no journal repair is performed.

The plist uses `ProgramArguments` directly (no shell), `Umask=077`, a
non-login account, a bounded restart throttle, and explicit stdout/stderr
paths. Keep the plist and parent directory root-owned.

## Windows service (WinSW v2.14.2)

Templates:
- `contrib/windows/d2d-storage-monitor.xml`
- `contrib/windows/install-storage-monitor.ps1`

The supported wrapper is the x64 WinSW v2.14.2 release asset. Its published
SHA-256 is
`77bc980a0ad882ada588d7682ad4281fcdf4a540e6dd599e35d3a28d1f622448`.
The installer verifies this exact digest before installing the service. Do not
substitute a v3 preview binary: WinSW v2 uses the `serviceaccount/domain` and
`serviceaccount/user` schema, while v3 uses `username`.

1. Install Python 3.13 x64 and the application into
   `C:\Program Files\d2d\venv`. Create
   `C:\ProgramData\d2d`, populate the four database files, and create
   `C:\ProgramData\d2d\journal-archive`. The service runs as the built-in,
   non-administrator `NT AUTHORITY\LocalService` account; no password or
   interactive login is required.
2. Download `WinSW-x64.exe` from the official
   [WinSW v2.14.2 release](https://github.com/winsw/winsw/releases/tag/v2.14.2),
   verify the SHA-256 above, and place the reviewed binary at
   `C:\Program Files\d2d\monitor\d2d-storage-monitor.exe`. Place the XML
   beside it as `d2d-storage-monitor.xml`. Set the dedicated wrapper tree's
   owner to Administrators before installation:
   ```powershell
   icacls "C:\Program Files\d2d" /setowner "BUILTIN\Administrators" /T /C
   ```
3. Review the absolute paths and run an elevated PowerShell session:

   ```powershell
   .\contrib\windows\install-storage-monitor.ps1
   Get-CimInstance Win32_Service -Filter "Name='D2DStorageMonitor'" |
     Select-Object Name, State, StartName
   ```

   The installer verifies the wrapper hash, preserves existing application
   writer ACLs, resets only LocalService's explicit data-file grant to
   read/traverse (including the archive root), grants it modify access only to
   the log directory, installs the service, and verifies `Win32_Service.StartName`
   is `NT AUTHORITY\LocalService` before starting it. It refuses to overwrite
   an existing service.
4. Inspect status with `Get-Service D2DStorageMonitor`. WinSW writes bounded
   rolling logs (1 MiB, three files) under
   `C:\ProgramData\d2d\logs`. LocalService receives read/traverse access to
   the archive root but no archive write/prune permission. Use Event Viewer /
   Windows Application log for SCM and wrapper service failures.
5. Stop with `Stop-Service D2DStorageMonitor`; the wrapper has a five-second
   stop timeout. WinSW requests console shutdown first; the monitor's default
   KeyboardInterrupt path closes its read-only monitor resources. If it does
   not exit within five seconds, WinSW forcibly terminates the child. This is
   bounded shutdown, not a power-loss durability guarantee. The monitor flushes
   each JSONL line as it is emitted and has no persistent in-memory cursor.
6. The XML sets `autoRefresh=false` to avoid a restricted service account
   needing extra SCM permissions when configuration timestamps change. For an
   upgrade, stop and uninstall the service, update the venv and reviewed
   wrapper/configuration, then reinstall and verify `StartName` again.
   Uninstall with the wrapper's `stop` then `uninstall` commands; retain logs
   and data files according to the host's retention policy. Recovery is
   service restart plus log/event-source review; do not run automatic journal
   repair.

The Windows template does not enable webhook delivery and contains no secret.
The LocalService account has no password and the installer does not create a
custom user or prompt for credentials. The wrapper executable and XML must be
owned by Administrators/SYSTEM and non-writable by LocalService.
## Remaining customer-host qualification

CI runs native service-manager smoke tests: launchd bootstrap/print/bootout
under a dedicated non-login `_d2d` account on macOS, and WinSW v2.14.2
install/start/failure-restart/stop/uninstall under LocalService on Windows.
A customer deployment still needs host-specific checks for actual data
directory ACLs, application upgrade/rollback, log retention, and recovery
after an interrupted package upgrade. Record OS build, Python version,
wrapper/service-manager version, exact commands, exit codes, and log evidence.

# Cross-platform storage monitor services

This guide covers the read-only `d2d doctor --watch` monitor. It does not
install or supervise the analytics API itself.

## Support target and evidence boundary

| Platform | Deployment target | Service manager | Current validation |
|---|---|---|---|
| macOS | macOS 13 Ventura and newer, Python 3.13 | launchd LaunchDaemon | plist syntax and policy are checked in CI; native launchd lifecycle still requires a macOS host |
| Windows | Windows 11 22H2+ and Windows Server 2022+, Python 3.13 x64 | WinSW v3 + Windows Service Control Manager | XML and policy are checked in CI; native SCM/service-account/stop behavior still requires a Windows host |

These are deployment targets, not a claim that native service-manager acceptance
has passed. The repository's Linux/systemd integration remains the only
native-host service integration currently exercised by the release workflow.
Do not describe macOS or Windows deployment as production-certified until
native-host install, restart, log, stop, upgrade, and recovery drills pass.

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
   file, and write access only to `/var/log/d2d`. Ensure the application
   producer can write the worker-event file if that source is enabled.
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

## Windows service (WinSW v3)

Templates:
- `contrib/windows/d2d-storage-monitor.xml`
- `contrib/windows/install-storage-monitor.ps1`

1. Install Python 3.13 x64 and the application into
   `C:\Program Files\d2d\venv`. Create
   `C:\ProgramData\d2d` and populate the four database files. Create a
   dedicated local non-administrator account named `d2d-monitor`; give it no
   interactive logon rights. Create it from an elevated PowerShell prompt
   without putting its password in command history:

   ```powershell
   $password = Read-Host "Service account password" -AsSecureString
   New-LocalUser -Name "d2d-monitor" -Password $password -PasswordNeverExpires -UserMayNotChangePassword
   ```

   Apply the host's local security policy to deny interactive and Remote
   Desktop logon for this account; retain only the service-logon right.
2. Obtain WinSW v3 from its official release channel, pin the exact release
   and verify its published SHA-256 in the deployment change record. Do not
   download or auto-update the wrapper from the service at runtime. Place the
   reviewed binary at
   `C:\Program Files\d2d\monitor\d2d-storage-monitor.exe` and the XML
   beside it as `d2d-storage-monitor.xml`.
3. Review the absolute paths. The XML prompts interactively for the
   `.\d2d-monitor` account password during service installation; the
   password is not stored in the XML, PowerShell script, command line, or
   repository. Run an elevated PowerShell session:

   ```powershell
   .\contrib\windows\install-storage-monitor.ps1
   Get-Service D2DStorageMonitor
   ```

   The script installs the service, grants the service account read-only
   access to data files, and grants modify access only to the log directory.
4. Inspect status with `Get-Service D2DStorageMonitor`. WinSW writes bounded
   rolling logs (1 MiB, three files) under
   `C:\ProgramData\d2d\logs`; use Event Viewer / Windows Application log
   for SCM and wrapper service failures.
5. Stop with `Stop-Service D2DStorageMonitor`; the wrapper has a five-second
   stop timeout. WinSW requests console shutdown first; the monitor's default
   KeyboardInterrupt path closes its read-only monitor resources. If it does
   not exit within five seconds, WinSW forcibly terminates the child. This is
   bounded shutdown, not a power-loss durability guarantee. The monitor flushes
   each JSONL line as it is emitted and has no persistent in-memory cursor.
6. Upgrade by stopping the service, updating the venv and reviewed WinSW
   binary/configuration, then running the wrapper's `refresh` and
   `restart` commands. Uninstall with the wrapper's `stop` then
   `uninstall` commands; retain logs and data files according to the host's
   retention policy. Recovery is service restart plus log/event-source review;
   do not run automatic journal repair.

The Windows template does not enable webhook delivery and contains no secret.
WinSW's interactive console prompt obtains the local service account password
at installation time; it is passed to the Service Control Manager rather than
stored in the XML or command arguments.
If outbound alerting is later approved, use a separately reviewed
OS-protected secret-injection mechanism and explicit network egress policy;
never add tokens to WinSW XML or service command arguments.

## Native-host acceptance still required

On each supported OS family, verify: clean install, service account identity
and ACLs, start-on-boot, crash restart, log rotation/permissions, SIGTERM or
SCM stop behavior, bounded shutdown, upgrade/restart, uninstall, and recovery
after an interrupted upgrade. Record OS build, Python version, wrapper/service
manager version, exact commands, exit codes, and log evidence. CI parsing of
the templates is not a substitute for these native-host results.

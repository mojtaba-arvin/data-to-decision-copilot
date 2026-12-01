# Journal rotation quiescence preflight

**Status: preflight only.** This command does not rotate, checkpoint, replace,
or delete either journal. It validates the maintenance attestation and performs
a point-in-time scan for known Data-to-Decision writer processes. A future
rotation coordinator must repeat the check while holding both journal locks
and retain those locks until recovery is complete.

## Required maintenance window

Before generating the acknowledgement:

1. Stop every Data-to-Decision serve, query, and mcp process that can access
   either journal.
2. Stop all external or legacy SQLite clients that can write either database.
   The process scan cannot reliably discover arbitrary SQLite clients or
   clients that open databases indirectly.
3. Disable automatic service restart, scheduled jobs, and orchestration
   rescheduling for the entire maintenance window.
4. Keep the host, database paths, and maintenance window unchanged until the
   future rotation operation has completed and its post-rotation verification
   has passed.

The current advisory lock protocol is present in builds containing the
cross-process writer-lock change merged in commit
6785db648a550011b7306c125c4da4f459eba7af. Older builds do not coordinate
with these lock files and must be stopped. The locks remain advisory; they
do not constrain arbitrary SQLite clients.

## Acknowledgement file

Create a canonical UTF-8 JSON object with exactly these fields:

- format_version: integer 1
- host_id: exact output of the host's hostname command
- operator: accountable operator identity
- maintenance_ticket: change/maintenance record
- issued_at_utc, expires_at_utc: ISO-8601 UTC timestamps
- evidence_database, trace_database: absolute, resolved paths
- known_d2d_writers_stopped: true
- external_sqlite_writers_stopped: true
- automatic_restart_disabled: true

The acknowledgement must be canonical JSON (sorted keys, compact separators,
UTF-8) followed by one newline. It must be host-bound, valid for no more than
eight hours, and not expired at preflight time. On POSIX, the file must be
owned by the invoking user and have mode 0600 or stricter.

On Windows, the application inspects the file owner and DACL before parsing
the acknowledgement. The file must be a regular non-reparse-point file,
owned by the invoking operator or by the built-in Administrators group, and
have a protected DACL with no inherited or unapproved ACEs. The invoking
user's SID must have an explicit write-capable allow ACE even when the file is
owned by Administrators. The only permitted
principals are the operator, the built-in Administrators group, and explicitly
supplied service-reader SIDs. Service reader ACEs must be read-only. Obtain
each service account SID from the host, not from a localized display name:

```powershell
$readerSid = (New-Object System.Security.Principal.NTAccount("$env:COMPUTERNAME\d2d-monitor")).Translate(
  [System.Security.Principal.SecurityIdentifier]
).Value
```

Remove inherited entries and grant only the required principals before
running preflight. Keep the acknowledgement owned by the operator:

```powershell
$ack = (Resolve-Path .\journal-maintenance-ack.json).Path
$operator = "$($env:USERDOMAIN)\$($env:USERNAME)"
icacls.exe $ack /inheritance:r
icacls.exe $ack /grant:r "${operator}:(F)" "BUILTIN\Administrators:(F)" "$($env:COMPUTERNAME)\d2d-monitor:(R)"
```

Supply the reader SID explicitly to the Windows preflight. Repeat the flag
for each service identity that must read the acknowledgement:

```powershell
d2d journal preflight `
  --evidence-db C:\ProgramData\d2d\d2d-evidence.sqlite `
  --trace-db C:\ProgramData\d2d\d2d-traces.sqlite `
  --acknowledgement $ack `
  --ack-reader-sid $readerSid
```

ACL inspection errors, reparse points, unprotected DACLs, inherited ACEs,
unapproved SIDs, deny ACEs, and write-capable service-reader ACEs fail closed.

The acknowledgement is an explicit operator attestation, not a cryptographic
proof that external writers are absent. Do not set a field to true unless the
corresponding action has actually been completed. Do not reuse an old
acknowledgement for another host, database path, or maintenance window.

## Run the preflight

    d2d journal preflight \
      --evidence-db ./d2d-evidence.sqlite \
      --trace-db ./d2d-traces.sqlite \
      --acknowledgement ./journal-maintenance-ack.json

The command fails closed if the acknowledgement is malformed, non-canonical,
expired, for another host/database, too permissive on POSIX, or does not
confirm all three maintenance conditions. It also fails closed if host
process enumeration is unavailable or if a known D2D writer process remains.
The JSON report contains the host, operator, maintenance ticket, expiry,
resolved database paths, and detected writer PIDs; it never emits process
command lines.

A successful preflight is only a point-in-time observation. It does not stop
processes, prevent a later restart, or detect every third-party SQLite client.
Keep the maintenance controls in force for the complete rotation and recovery
window.

The `d2d journal rotate` and `d2d journal recover` commands use the internal
`locked_journal_quiescence(...)` context manager. It acquires both SDK writer
locks in stable path order, repeats the attestation/process preflight while
those locks are held, and retains both locks across snapshots, independent
segment and cross-journal verification, durable publication, active-database
replacement, checkpoint transition, and crash recovery. The lock remains
advisory: it cannot stop legacy or external SQLite clients that ignore the
protocol, or prevent a service restart. The operator-maintained maintenance
window remains mandatory.

## Rotate and recover

Run rotation only after all application and external SQLite writers are
stopped and automatic restart/rescheduling is disabled. The archive root must
be dedicated to this Evidence/DecisionTrace pair and must not be group- or
other-writable on POSIX:

```sh
d2d journal rotate \
  --evidence-db ./d2d-evidence.sqlite \
  --trace-db ./d2d-traces.sqlite \
  --archive-dir ./journal-archive \
  --acknowledgement ./journal-maintenance-ack.json
```

On Windows, pass `--ack-reader-sid` for each service identity that is
explicitly granted read-only access to the acknowledgement file. The
acknowledgement reader SID is validated against the file DACL; do not grant
write access to the service identity.

If the process stops after a durable rotation phase, keep all writers stopped
and automatic restart disabled. Revalidate or renew the host-bound
acknowledgement if it has expired, then run:

```sh
d2d journal recover \
  --evidence-db ./d2d-evidence.sqlite \
  --trace-db ./d2d-traces.sqlite \
  --archive-dir ./journal-archive \
  --acknowledgement ./journal-maintenance-ack.json
```

Do not delete or edit a rotation intent, staging directory, published segment,
or active database to make recovery proceed. If recovery fails, preserve the
complete archive and active files for investigation and keep writers stopped.

## Startup trust enforcement

Service and read-only monitor startup must independently verify the paired archive chain before trusting non-genesis active checkpoints. Configure `--journal-archive-dir` on `d2d query`, `d2d serve`, `d2d mcp`, and `d2d doctor --watch`. See [Journal startup trust](journal-startup-trust.md) for fail-closed behavior and recovery.

## Evidence required before restarting writers

Before re-enabling services or scheduled writers:

1. Require the rotation/recovery JSON report to show `phase=completed` and
   `next_action=done` for the rotation being handled.
2. Run `d2d journal verify --evidence-archive ./journal-archive
   --trace-archive ./journal-archive` and retain the full JSON output.
3. Confirm the verified Evidence and DecisionTrace record counts and logical
   heads match the rotation report and the active stores' persisted checkpoints.
4. Confirm there are no incomplete `rotation-*/rotation-intent.jsonl` records,
   no unexpected SQLite `-wal`/`-shm` sidecars, and no active writer PIDs
   reported by a fresh preflight.
5. Record the maintenance ticket, report output, archive location, and the
   operator who authorized restart.

Only after these checks pass may the operator re-enable the service and its
automatic restart policy. For systemd, restore the unit's previous enabled
state and start it; for launchd, bootstrap the reviewed LaunchDaemon; for
Windows, restore the service's previous startup type and start it. Verify the
service reaches its expected healthy state and that the read-only storage
monitor reports no journal integrity failure.

No journal rows are deleted or modified by preflight, rotation, or recovery.
Retention and pruning remain disabled; redundant off-host archive copies and
deletion governance remain separate work in Issue #149.

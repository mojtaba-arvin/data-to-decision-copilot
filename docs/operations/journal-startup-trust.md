# Journal startup trust

The Evidence and DecisionTrace journals are a paired integrity domain. A local
SQLite checkpoint row is not, by itself, a trust anchor: a non-genesis
checkpoint is accepted only when the complete paired archive chain has been
independently verified and its Evidence and DecisionTrace heads match the
active databases.

## Service startup

After the first successful rotation, configure the same archive root on every
service invocation. The option is available on `d2d query`, `d2d serve`,
`d2d mcp`, and `d2d schema`:

```sh
d2d serve \
  --catalog ./analytics.duckdb \
  --evidence-db ./d2d-evidence.sqlite \
  --trace-db ./d2d-traces.sqlite \
  --journal-archive-dir ./journal-archive
```

The service bootstraps SQLite schemas only when both journal files are absent.
If exactly one journal file exists, startup fails instead of creating a peer
that could conceal data loss. It then verifies the paired archive chain before
constructing the stores used by the query runtime. If either
active checkpoint is non-genesis, omitting the archive root is a startup error.
The active checkpoints must match the independently restored archive heads.
A missing, tampered, incomplete, or mismatched archive is a hard failure; the
service does not reset checkpoint metadata, repair journals, or downgrade to
genesis trust.

Genesis-only development remains supported when both journals have genesis
checkpoints and no archive has been created. Whenever rotation is used, persist
`--journal-archive-dir` in the service's deployment configuration so that an
interrupted intent is detected even if the active databases have not yet
advanced their checkpoints.

## Read-only monitor startup

The storage monitor performs the same paired archive trust check before it
starts reporting journal health:

```sh
d2d doctor --watch \
  --evidence-db ./d2d-evidence.sqlite \
  --trace-db ./d2d-traces.sqlite \
  --journal-archive-dir ./journal-archive
```

If both journal files are absent, the monitor may start and report them as
unavailable. If exactly one is present, startup fails because the pair cannot
be established. If both are present, the archive check runs once before the
monitor loop; periodic integrity checks remain read-only SQLite structural
checks and must not be interpreted as a full hash-chain verification.

## Fail-closed recovery

If startup reports a pending rotation intent, keep all writers stopped and
automatic restart disabled. Revalidate or renew the host-bound maintenance
acknowledgement, then run `d2d journal recover` with the same database paths
and archive root. After recovery, restart the service/monitor with
`--journal-archive-dir` configured; startup repeats the independent paired
archive-chain verification before reporting healthy or serving queries.

Never delete or edit intent records, manifests, segments, checkpoint metadata,
or active databases to make startup proceed. Preserve all artifacts for
investigation if verification fails.

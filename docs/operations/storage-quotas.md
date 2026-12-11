# Tenant storage admission quotas

The quota admission primitive is an opt-in, process-local control for the
supported Linux single-process-per-tenant-storage-root deployment. It uses
logical file lengths from the existing `d2d.resource_usage` accounting and
tracks outstanding reservations inside one application process.

A version 1 policy has exactly these fields:

```json
{
  "schema_version": 1,
  "default_limit_bytes": 10737418240,
  "tenant_limits": {
    "tenant-a": 5368709120
  }
}
```

All limits are positive integer byte counts. A tenant-specific value overrides
the default. Boolean, floating-point, negative, zero, unknown, and malformed
values are rejected.

Callers must reserve the maximum expected additional bytes before creating or
publishing persistent output. Keep the reservation until publication succeeds
or the failed operation has fully rolled back, then release it. Every new
admission measures committed logical bytes again and includes outstanding
reservations. Measurement errors fail closed.

This primitive does not enforce a filesystem-wide hard quota. It cannot account
for unrelated processes, other hosts, hard-link allocation semantics, allocated
blocks, filesystem metadata, or bytes written outside the controlled
application. Do not claim NFS/multi-process guarantees; those remain outside
the supported topology and require #276. It never deletes or prunes data.
Actual archive deletion remains disabled pending #149/#207.

The API is a building block. It must not be described as enforcing ingest,
backup, or archive quotas until each write path has integrated reservations and
its failure/rollback tests pass.

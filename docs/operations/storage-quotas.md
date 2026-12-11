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

A quota is an admission ceiling for cooperating D2D writers, not a reservation
of physical filesystem capacity and not a hard filesystem quota. The measured
value is the sum of logical file lengths; it is not allocated filesystem blocks
or actual device consumption. The controller cannot account for unrelated
processes writing to the same filesystem, other hosts, hard-link allocation
semantics, filesystem metadata, or bytes written outside the controlled
application. Such writers can consume free space after a successful admission,
so operating-system/filesystem capacity controls remain independently necessary.
Do not claim NFS/multi-process guarantees; those remain outside the supported
topology and require #276. It never deletes or prunes data. Actual archive
deletion remains disabled pending #149/#207.

The API is a building block. It must not be described as enforcing ingest,
backup, or archive quotas until each write path has integrated reservations and
its failure/rollback tests pass.


## Recovery-backup integration

Tenant-bound recovery backup can opt into this policy through the CLI:

```sh
d2d recovery backup \
  --tenant-id tenant-a \
  --tenant-resources /etc/d2d/tenants.json \
  --quota-policy /etc/d2d/storage-quotas.json \
  --output recovery/backup-2026-12-11
```

The quota policy is optional for backward compatibility. When supplied, both
tenant registry and tenant ID are mandatory. The command acquires the same
tenant process-owner lock used by the serving runtime, measures the configured
tenant artifacts, and reserves source database sizes plus a bounded metadata
allowance before staging. The staged bundle's exact logical byte size is checked
against the reservation before atomic publication. Any failure releases the
reservation and leaves the target unpublished. The lock serializes this
admission with other cooperating D2D processes for that tenant root.

This integration covers tenant-bound recovery backup only. Generic local ingest,
journal rotation/archive publication, and off-host remote object quotas are not
claimed as enforced by this change. Each needs its own destination-aware
reservation and publication-boundary verification.


## Paired journal archive rotation

Tenant-bound journal rotation can opt into the same policy and tenant lock:

```sh
d2d journal rotate \
  --tenant-id tenant-a \
  --tenant-resources /etc/d2d/tenants.json \
  --quota-policy /etc/d2d/storage-quotas.json \
  --acknowledgement /run/d2d/maintenance-ack.json
```

The archive directory and active journal paths are derived from the protected
tenant registry. A zero-byte reservation is created first so a no-op rotation
does not fail merely because the tenant is already at its ceiling. Once the
rotation determines that new segments are required, it extends the reservation
before creating the rotation directory. Staged segment/replacement files and
the intent log are measured before the segments directory is atomically
published; a quota rejection removes the unpublished rotation directory and
leaves active journals untouched. The reservation and tenant process lock are
held until the paired rotation completes or fails. The `journal recover`
command accepts the same `--quota-policy` option: when the durable intent has
not yet published its segments, recovery re-admits and verifies the staged
archive before publication. If segments were already published, recovery only
finishes the durable intent and active-journal replacement.

This covers paired journal rotation and quota-aware recovery of its unpublished
segment stage. Off-host object storage has an independent quota domain and is
not covered by local tenant byte ceilings.


## Tenant catalog ingestion

The local ingest command can publish a new tenant catalog under the exact
catalog path registered for that tenant:

```sh
d2d ingest \
  --root /srv/import-source \
  --file orders.csv \
  --output /var/lib/d2d/tenant-data/tenant-a/catalog.duckdb \
  --i-am-authorized-to-process-inputs \
  --tenant-id tenant-a \
  --tenant-resources /etc/d2d/tenants.json \
  --quota-policy /etc/d2d/storage-quotas.json
```

With quota mode enabled, the catalog destination must exactly match the
registry's catalog path. Provisioning may resolve a missing catalog path, but
still rejects symlink components, path escape, shared resource paths, and
provenance-sidecar collisions. The tenant process-owner lock is held while the
catalog is staged and published. After the catalog and provenance manifest are
fully staged and fsynced, their exact combined logical bytes are admitted
against current tenant usage; a quota rejection publishes neither file.
Successful publication uses the existing manifest-first/catalog-last commit
protocol, and the reservation is released on every exit path.

The generic ingest command remains backward-compatible when no tenant quota
flags are supplied. Supplying tenant identity/registry without a quota policy
is rejected so tenant ownership is never implied without admission.


## Quota status report

Inspect the configured ceiling and current tenant usage with:

```sh
d2d quota \
  --tenant-id tenant-a \
  --tenant-resources /etc/d2d/tenants.json \
  --quota-policy /etc/d2d/storage-quotas.json
```

The report returns `limit_bytes`, `used_bytes`, `reserved_bytes`,
`remaining_bytes`, and `over_quota` without exposing filesystem paths.
It takes the tenant process-owner lock, so the serving process and other
cooperating writers must be stopped while the snapshot is collected. Because
the lock excludes all supported D2D writers, `reserved_bytes` is zero in this
quiescent report; the in-process reservation counter is used during active
admission operations. The command does not claim visibility into unrelated
processes or external filesystem writers.

Quota policy files must be regular, non-symlink JSON files, no larger than
64 KiB, with duplicate keys rejected. On POSIX, protect them with
`chmod 600 /etc/d2d/storage-quotas.json`.

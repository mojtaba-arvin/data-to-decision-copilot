# Tenant-scoped REST runtime

This is an opt-in Linux-only REST deployment mode. It routes an authenticated
principal to a separate `CopilotService` instance and separate
DuckDB/Evidence/DecisionTrace/query-history stores for the principal's
configured tenant. It is not enabled by adding tenant IDs to the identity file
alone.

## Host preparation

Run the service as a dedicated, unprivileged OS account. Create an owner-only
storage root and one directory per tenant. The root must be owned by the service
UID and have mode exactly `0700`. Every configured resource and
archive/recovery directory must remain below that root and must not contain
symlink components.

Example:

```bash
install -d -m 0700 /var/lib/d2d/tenants
install -d -m 0700 /var/lib/d2d/tenants/tenant-a
install -d -m 0700 /var/lib/d2d/tenants/tenant-a/recovery
install -d -m 0700 /var/lib/d2d/tenants/tenant-a/journal-archives
install -d -m 0700 /var/lib/d2d/tenants/tenant-b
install -d -m 0700 /var/lib/d2d/tenants/tenant-b/recovery
install -d -m 0700 /var/lib/d2d/tenants/tenant-b/journal-archives
chmod 0700 /var/lib/d2d/tenants
chown -R d2d:d2d /var/lib/d2d/tenants
```

Create one read-only DuckDB catalog per tenant before starting the service.
The application creates that tenant's Evidence, DecisionTrace, and history
SQLite stores on first startup. Do not copy or hard-link a store between tenant
directories.

## Resource mapping

Save the following as `/etc/d2d/tenants.json` and protect it with
`chown d2d:d2d` and `chmod 0600`:

```json
{
  "schema_version": 1,
  "storage_root": "/var/lib/d2d/tenants",
  "tenants": [
    {
      "tenant_id": "tenant-a",
      "catalog": "tenant-a/catalog.duckdb",
      "evidence": "tenant-a/evidence.sqlite",
      "decision_trace": "tenant-a/decision-traces.sqlite",
      "query_history": "tenant-a/query-history.sqlite",
      "recovery_root": "tenant-a/recovery",
      "journal_archive_root": "tenant-a/journal-archives"
    },
    {
      "tenant_id": "tenant-b",
      "catalog": "tenant-b/catalog.duckdb",
      "evidence": "tenant-b/evidence.sqlite",
      "decision_trace": "tenant-b/decision-traces.sqlite",
      "query_history": "tenant-b/query-history.sqlite",
      "recovery_root": "tenant-b/recovery",
      "journal_archive_root": "tenant-b/journal-archives"
    }
  ]
}
```

The parser rejects duplicate JSON keys, unknown fields, more than 32 tenants,
invalid tenant IDs, duplicate/overlapping resource paths, path traversal,
symlinks, unsafe storage-root permissions, and unknown tenant lookups. Paths
are revalidated when a runtime is resolved. This does not eliminate a
compromised service-account threat; the service account and its storage root
are part of the trusted computing base.

## Principal registry and launch

The principal registry still stores only SHA-256 token digests. Each principal
must have one explicit `tenant_id` and least-privilege route roles.
Its set of tenant IDs must exactly match the resource mapping.

Launch the REST service with the registry and resource map:

```bash
d2d serve \\\n  --tenant-resources /etc/d2d/tenants.json \\\n  --identity-file /etc/d2d/identities.json \\\n  --host 127.0.0.1 \\\n  --port 8765
```

For remote access, use the existing TLS 1.2+ certificate/key options and a
customer-approved firewall perimeter. The service validates and opens every
configured tenant runtime before accepting requests; a missing, invalid, or
unavailable tenant store fails startup. Request tenant selection is derived
only from the authenticated principal. Request bodies, query parameters, and
URLs cannot select a tenant. Each tenant has independent service objects,
catalog connections, journals, history, and per-principal concurrency slots.

## Recovery

Create a separate runtime bundle for each tenant. Pass the same explicit
tenant ID to backup and restore:

```bash
d2d recovery backup \\\n  --catalog /var/lib/d2d/tenants/tenant-a/catalog.duckdb \\\n  --evidence-db /var/lib/d2d/tenants/tenant-a/evidence.sqlite \\\n  --trace-db /var/lib/d2d/tenants/tenant-a/decision-traces.sqlite \\\n  --history-db /var/lib/d2d/tenants/tenant-a/query-history.sqlite \\\n  --output /var/lib/d2d/tenants/tenant-a/recovery/backup-2026-12-03 \\\n  --tenant-id tenant-a

d2d recovery restore \\\n  --bundle /var/lib/d2d/tenants/tenant-a/recovery/backup-2026-12-03 \\\n  --output /var/lib/d2d/tenants/tenant-a/recovery/restore-drill \\\n  --tenant-id tenant-a
```

Tenant-bound recovery manifests use format version 2 and include the tenant
ID in the canonical manifest digest. Restoring a tenant-bound bundle requires
an exact tenant-ID match. A legacy unscoped v1 bundle cannot be restored into a
tenant-scoped target by supplying a tenant ID. Always restore to a fresh,
tenant-owned directory and verify the result before changing the active
resource map. The recovery CLI accepts explicit file paths; the operator must
select paths from the intended tenant mapping and keep outputs inside that
tenant's recovery root.

Paired journal archive rotation/restore also takes explicit paths. Use only the
selected tenant's journal files and its `journal_archive_root`; never
reuse an archive root between tenants.

## Deliberate limitations

- Browser UI remains disabled in identity-registry mode until #237's secure
  browser session lifecycle and Playwright acceptance suite are complete.
- MCP stdio remains a local trusted-operator interface, not a multi-user or
  remote tenant-authenticated transport. Do not expose one MCP process to
  multiple tenants.
- Native Windows ACL verification and macOS tenant-storage qualification are
  not implemented. This tenant storage mode fails closed outside Linux.
- Tenant-bound runtime recovery is implemented, but customer RPO/RTO, off-host
  archive durability, external firewall approval, and AWS IAM/Object Lock
  qualification remain separate customer/deployment evidence (#160, #166,
  #215).
- This process-local runtime pool is not a distributed cache or quota manager.

The pool publishes a typed `AdapterCapabilities` declaration with
`tenant_scoping=true` and `isolation_scope=process`. The REST runtime refuses
to enable multi-tenant routing when the supplied pool does not explicitly
declare that guarantee. The underlying DuckDB and SQLite adapters are not
independently tenant-scoped; the guarantee comes from the composed pool,
authenticated principal-to-Engine binding, and validated disjoint resource
map. Cross-process fencing remains #276.
Only one active application process may own a tenant data root today. The tenant service pool now holds an owner-only `.d2d-process-owner.lock` using Linux `flock(LOCK_EX|LOCK_NB)`; a second local process using the same storage root fails startup. The lock is released on graceful shutdown and automatically by the kernel when the process exits. The lock file must be a service-owned regular file with mode 0600 and cannot be a symlink or hard link.

This is a same-host single-process exclusion guard only. It does not provide a lease, monotonic fencing token, stale-owner rejection across hosts, or a guarantee on NFS/CIFS/other network filesystems. It must not be used to claim active/active or multi-host safety. Keep multi-replica mode unsupported until #276's independent durable coordination authority and adversarial multiprocess/network-partition gates pass. See [the multi-replica coordination contract](multi-replica-coordination.md) for the unsupported topology matrix and required qualification gates.

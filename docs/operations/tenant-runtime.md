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

## Runtime usage reporting

Authenticated principals with the `service:read` role can request
`GET /v1/metrics`. The response combines:

- Per-tenant Engine request counters: active and total requests, completed and
  failed requests, budget denials, and query-duration count/total/mean/maximum.
- Process-scoped measurements: CPU time, current/peak RSS where supported,
  thread and process counts, runtime version, and detected cgroup-v2 limits.
- Tenant logical storage usage when the server is configured with a
  `TenantServicePool`.
- The current HTTP handler count for the process.

The response is a point-in-time operational snapshot, not a reservation or
quota decision. `queued_requests` is zero because the current admission policy
rejects immediately rather than maintaining a request queue. CPU percentage is
reported as unavailable until a defined sampling interval is introduced.
Every optional measurement carries an explicit measured/unavailable status and
scope. Process measurements are shared by all tenants served by that process;
they are not per-tenant OS accounting.

The endpoint is authenticated and tenant-scoped. It does not expose query text,
principal IDs, bearer tokens, environment contents, or filesystem paths. The
storage figures are logical file lengths, not allocated blocks or physical
capacity; configured storage quotas are reported separately by `d2d quota`.
Keep the existing single-process-per-tenant-root deployment boundary.

## Reproducible sizing evidence

The repository's small, moderate, and large synthetic sizing profiles are
defined in [benchmarks/README.md](../../benchmarks/README.md) and executed by
the Docker local-install acceptance workflow. Each profile records the actual
dataset shape, package/image identity, cgroup CPU/memory/PID limits, process
CPU time and peak RSS, query-stage latency, evidence-journal size, and logical
disk growth.

The current reference container envelope is 2 CPUs, 2 GiB memory, and 64 PIDs,
with DuckDB limited to 256 MiB and one thread. Treat the captured JSON as
reproducible regression evidence for that envelope, not as a universal
per-tenant capacity promise. The process-level resource measurements are
shared by every tenant in that process; deployment sizing must preserve the
single-process-per-tenant-root boundary unless a separate isolation design is
reviewed and accepted.

The measured 2026-12-12 synthetic baseline reached 1,000,000 rows at 115.82
MiB peak RSS and 2.543 MiB logical file growth under the reference envelope.
See the [full baseline and its provenance](../../benchmarks/results/2026-12-12-tenant-runtime-baseline.md)
before using it in a deployment-sizing decision.

## Recovery

### Non-destructive migration from an existing single-tenant installation

This procedure assigns one existing single-tenant runtime to one new tenant
without moving, deleting, or overwriting the original files. Keep the original
catalog, journals, history database, service configuration, and identity
configuration unchanged until the tenant-mode verification is complete.
Do not reuse one unscoped backup for multiple tenant IDs.

1. Stop the existing REST/MCP/CLI service and every process that can write to
   the catalog or SQLite stores. Create and verify a normal single-tenant
   recovery bundle using the existing explicit source paths:

   ```bash
   d2d recovery backup \
     --catalog ./analytics.duckdb \
     --evidence-db ./d2d-evidence.sqlite \
     --trace-db ./d2d-traces.sqlite \
     --history-db ./d2d-history.sqlite \
     --output ./backups/single-tenant-migration-001
   ```

   The bundle is unscoped and has no tenant identity. During this controlled
   migration, it is assigned to exactly one new tenant by the administrator;
   the restored artifacts are not copied into another tenant.

2. Create a new, empty tenant directory tree. These commands assume the
   service account is named `d2d` and that the target paths do not already
   contain data:

   ```bash
   sudo install -d -o d2d -g d2d -m 0700 \
     /var/lib/d2d/tenants \
     /var/lib/d2d/tenants/tenant-a \
     /var/lib/d2d/tenants/tenant-a/recovery \
     /var/lib/d2d/tenants/tenant-a/journal-archives \
     /var/lib/d2d/tenants/tenant-a/recovery/migration-001 \
     /var/lib/d2d/tenants/tenant-a/recovery/staged-001
   sudo cp -a ./backups/single-tenant-migration-001/. \
     /var/lib/d2d/tenants/tenant-a/recovery/migration-001/
   sudo chown -R d2d:d2d /var/lib/d2d/tenants
   sudo find /var/lib/d2d/tenants -type d -exec chmod 0700 {} +
   sudo find /var/lib/d2d/tenants -type f -exec chmod 0600 {} +
   ```

3. Restore the copied bundle into a fresh staging directory. This is
   intentionally an unscoped restore: the tenant mapping does not exist yet,
   and the original backup is not modified.

   ```bash
   sudo -u d2d d2d recovery restore \
     --bundle /var/lib/d2d/tenants/tenant-a/recovery/migration-001 \
     --output /var/lib/d2d/tenants/tenant-a/recovery/staged-001
   ```

4. Copy the four verified artifacts into the new tenant's top-level resource
   paths. The tenant directory must still be empty apart from its
   `recovery` and `journal-archives` directories; do not run these commands
   over existing tenant files.

   ```bash
   sudo install -o d2d -g d2d -m 0600 \
     /var/lib/d2d/tenants/tenant-a/recovery/staged-001/catalog.duckdb \
     /var/lib/d2d/tenants/tenant-a/catalog.duckdb
   sudo install -o d2d -g d2d -m 0600 \
     /var/lib/d2d/tenants/tenant-a/recovery/staged-001/evidence.sqlite \
     /var/lib/d2d/tenants/tenant-a/evidence.sqlite
   sudo install -o d2d -g d2d -m 0600 \
     /var/lib/d2d/tenants/tenant-a/recovery/staged-001/decision-traces.sqlite \
     /var/lib/d2d/tenants/tenant-a/decision-traces.sqlite
   sudo install -o d2d -g d2d -m 0600 \
     /var/lib/d2d/tenants/tenant-a/recovery/staged-001/query-history.sqlite \
     /var/lib/d2d/tenants/tenant-a/query-history.sqlite
   ```

5. Create the owner-only tenant resource map with those exact paths, then
   create a principal registry whose tenant IDs match the map exactly. Store
   only SHA-256 token digests in the principal registry; follow the
   [REST principal registry guide](rest-principal-registry.md). Protect both
   configuration files with owner-only permissions:

   ```bash
   sudo chown d2d:d2d /etc/d2d/tenants.json /etc/d2d/identities.json
   sudo chmod 0600 /etc/d2d/tenants.json /etc/d2d/identities.json
   ```

6. Start the tenant runtime and verify readiness, schema, one representative
   query, query history, and trace retrieval using a token belonging to
   `tenant-a`:

   ```bash
   sudo -u d2d d2d serve \
     --tenant-resources /etc/d2d/tenants.json \
     --identity-file /etc/d2d/identities.json \
     --host 127.0.0.1 --port 8765
   ```

   Confirm a request authenticated as another tenant cannot retrieve
   `tenant-a` history, Evidence, or traces. After successful verification,
   take a tenant-bound backup with `--tenant-resources` and `--tenant-id`
   before enabling normal traffic.

The original single-tenant data and configuration remain available for
rollback. If verification fails, stop tenant mode and restart the original
single-tenant service using its unchanged paths and configuration. Do not
delete the original files or migration bundle until the operator has accepted
the tenant-mode restore and rollback window.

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

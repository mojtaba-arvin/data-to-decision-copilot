# ADR 0020: tenant-scoped runtime and persistence boundaries

- Status: Accepted for opt-in Linux single-process tenant deployment; multi-replica acceptance remains open
- Date: 2026-12-02
- Related: Issues #33, #236; ADR 0016, ADR 0018

## Context

The principal registry introduced by PR #226 authenticates REST callers and
binds each principal to a tenant identifier, but it deliberately rejects a
registry containing more than one tenant. The application currently constructs
one shared CopilotService with one DuckDB catalog and one Evidence, DecisionTrace,
and query-history store. Runtime recovery bundles and journal archives likewise
represent one deployment's stores.

Adding tenant identifiers to principals or audit events does not isolate these
shared resources. Simply accepting multiple tenant IDs would let authenticated
callers reach the same catalog, journals, history, backup, or cache. The current
single-tenant guard must therefore remain in force until the complete storage
boundary is tenant-aware.

## Decision proposal

### Tenant is a storage and runtime boundary

A tenant-scoped runtime context must own, at minimum:

- one explicitly configured, read-only DuckDB catalog identity;
- one Evidence journal and its verified archive/checkpoint state;
- one DecisionTrace journal, cryptographically linked only to that tenant's
  Evidence journal;
- one query-history store and its retention policy;
- one recovery/backup namespace containing only that tenant's four runtime
  artifacts; and
- any future query, schema, planner, or application caches that can retain
  tenant-derived state.

A request must resolve its authenticated principal and tenant before accessing
any of these resources. The tenant identifier comes from the authenticated
principal, never from an untrusted request body, query parameter, URL, MCP tool
argument, or client-selected filesystem path.

### Runtime construction and isolation

The first implementation slice adds a strict operator-managed resource-map
parser (`TenantResourceRegistry`) with immutable mappings, explicit per-tenant
catalog/Evidence/DecisionTrace/history/recovery/archive paths, collision and
overlap checks, path-traversal and symlink rejection, owner-only POSIX storage,
and no default-tenant fallback. `TenantServicePool` now constructs and owns a
separate `CopilotService` for each tenant, and REST routes resolve the runtime
only from the authenticated principal. The CLI validates and opens all mapped
runtimes before accepting requests. Tenant-bound recovery bundles use a v2
manifest containing the tenant ID in the manifest digest and require an exact
ID match at restore. The complete adversarial acceptance suite for this opt-in
Linux single-process runtime is recorded as complete in #236; multi-replica
coordination remains separate in #276.

- Replace the process-wide single-store assumption with an explicit tenant
  runtime resolver/factory. It must return a context whose catalog and stores
  are all bound to the same tenant.
- Do not share mutable store instances, open SQLite connections, query-history
  state, or tenant-derived caches between tenant contexts.
- Use explicit operator-managed tenant-to-resource configuration. Do not derive
  filesystem paths directly from tenant IDs; validate identifiers and resolve
  paths beneath an administrator-owned root without symlink or traversal escape.
- Preserve read-only catalog access and the existing SQL/execution limits.
- Keep writes serialized within each journal's existing integrity/locking
  contract; concurrency in one tenant must not corrupt or block another
  tenant's independent stores unnecessarily.

### Evidence and decision integrity

- Every evidence lookup and decision-trace replay must use the tenant-scoped
  stores selected from the authenticated context.
- A trace may reference only Evidence from the same tenant. Cross-tenant IDs,
  sequence numbers, or matching content must not satisfy a reference check.
- Tenant context must be checked before persistence, backup, restore, archive
  verification, and any operation that resolves an evidence or trace identifier.
- Existing append-only journal, hash-chain, schema-version, signed-anchor, and
  archive-copy guarantees remain unchanged; tenant isolation is an additional
  boundary, not a replacement for integrity verification.

### Backup, restore, and migration

- A recovery manifest must bind the bundle to a stable tenant namespace and
  identify the exact catalog and application-store artifacts included.
- Restore must require an explicit target tenant and reject a bundle whose
  tenant identity does not match that target unless a separately reviewed,
  explicit migration procedure is used.
- Backup and archive paths must not permit one tenant to enumerate, overwrite,
  restore, or delete another tenant's artifacts.
- Existing single-tenant installations must retain a documented, non-destructive
  migration path. No implicit data split, journal rewrite, or destructive
  migration is permitted.
- Any migration that changes persisted data follows ADR 0018: verified backup,
  ordered schema migration, transactionality where supported, and fail-closed
  handling of malformed or future schemas.

### Rollout and fail-closed behavior

- Keep single-tenant mode as the default; tenant-scoped REST mode requires an
  explicit `--tenant-resources` mapping and an identity registry whose tenant
  IDs exactly match the map.
- Browser UI remains disabled in identity-registry mode; browser sessions (#237),
  MCP identity (#238), and credential lifecycle (#239) are host/application
  responsibilities and those issues are closed. MCP stdio remains a local
  trusted-operator interface and is not tenant-routed.
- Tenant-bound runtime recovery requires an explicit tenant ID; legacy v1
  unscoped bundles cannot be restored into a tenant-scoped target.
- The complete adversarial backup/restore/archive/concurrency suite for the
  opt-in Linux single-process tenant runtime is complete in #236. Native Windows
  ACL support remains unsupported and must fail closed. Customer deployment
  evidence remains in #160, #166, and #215; multi-replica coordination is #276.
  Do not infer active/active, shared-network-filesystem, Windows ACL, or
  customer-specific production acceptance from the #236 result.
- If any resource mapping is absent, ambiguous, shared unexpectedly, or fails
  validation, reject startup/request handling. Never fall back to a shared
  single-tenant store.
- Do not describe the system as multi-tenant production-ready based on principal
  authentication, route roles, or tenant IDs in audit events alone.

## Required validation

The #236 implementation and acceptance suite proved, with adversarial tests:

1. Tenant A cannot read, write, infer, or enumerate Tenant B's catalog,
   Evidence, DecisionTrace, query history, backup, restore, cache, or metadata.
2. A trace from one tenant cannot resolve evidence from another tenant, even
   when identifiers, sequence numbers, or payloads are deliberately colliding.
3. Concurrent requests and concurrent backup/restore operations cannot cross
   tenant boundaries or reuse another tenant's runtime context.
4. Malformed mappings, symlink/path traversal, missing stores, mismatched
   manifests, and unsupported tenant schema versions fail closed.
5. Existing single-tenant behavior, journal integrity, recovery, and installed
   deployment drills remain green.

## Open design questions

- Whether tenant catalogs are configured as separate operator-owned paths or
  provisioned through a future catalog registry.
- Whether tenant runtime contexts are long-lived cached objects or constructed
  per request; either design must prove lifecycle isolation and bounded resource
  use.
- Whether a future deployment may share immutable read-only catalog bytes while
  retaining independent tenant authorization and evidence provenance. This
  must not be assumed safe without explicit catalog ownership and disclosure
  analysis.

The implementation above enables opt-in multi-tenant REST routing on supported
Linux hosts. It binds each authenticated principal to a separate Engine and
independent persistent resources. It does not authorize browser sessions or
MCP authentication (host responsibilities), Windows ACL claims, multi-replica
shared-filesystem claims, or customer-specific production claims. Issue #236 was closed on 2026-12-04 after the complete adversarial acceptance
suite and recovery/archive controls were verified for the opt-in Linux
single-process contract. Multi-replica coordination is tracked
separately in #276.

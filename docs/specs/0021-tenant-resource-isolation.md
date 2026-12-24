# Tenant Resource Isolation — Contract

**Status:** Qualification contract for Issue #529  
**Scope:** Prove tenant binding across the currently implemented Engine and persisted runtime surfaces. This does not claim multi-process, multi-replica, or active/active isolation.

## 1. Trust boundary

The host owns authentication and constructs the immutable `ExecutionContext` from the authenticated principal. The context binds subject ID, tenant ID, least-privilege capabilities, and execution budget. Each public `Engine` instance is bound to one immutable tenant ID.

Every public Engine read or write operation that accesses tenant data must require a host-constructed context and reject, before service access:

- a context that is absent, malformed, or not the exact `ExecutionContext` type;
- a context whose tenant ID differs from the Engine's immutable tenant binding;
- a context whose capability set omits the required operation;
- a context whose resource budget exceeds the Engine policy.

The Engine records privacy-safe allow/deny decisions when the authorization audit journal is configured. A journal failure fails closed; raw customer data, credentials, and result rows are not audit fields.

## 2. Persisted resource partitioning

The local tenant runtime uses an explicit `TenantResourceRegistry`. Every configured tenant has distinct paths for:

- DuckDB catalog;
- SQLite Evidence journal;
- SQLite DecisionTrace journal;
- SQLite query history;
- recovery/backup root;
- journal archive root.

There is no default-tenant fallback. Registry validation rejects missing mappings, path traversal, path collisions or overlap, symlink components, hard-linked store files, unsafe configuration permissions, and unsafe replacement of protected paths. The runtime process-owner lock excludes a second local process from opening the same tenant storage root.

The supported local qualification profile is embedded DuckDB plus SQLite, owned by one local process. The optional PostgreSQL profile remains single-owner. These guarantees do not imply shared multi-process storage, distributed cache coherence, multi-replica fencing, or active/active operation; those remain separate qualification work.

## 3. Resource access and persisted surfaces

The public Engine boundary applies capability and tenant checks to query execution, schema/readiness, runtime metrics, Evidence reads and verification, DecisionTrace reads and verification, query history, and human-proposal submission. Host HTTP/MCP adapters derive the context from authenticated host identity; caller payloads cannot select or override the Engine tenant.

The tenant service pool resolves each tenant to its own catalog and journal files. Adversarial tests must prove that Evidence IDs, DecisionTrace IDs, and history entries created by one tenant are not readable through another tenant's service. Concurrent tenant queries must preserve distinct Evidence identities and history.

The current public API does not expose a shared cross-tenant cache or a general data-export endpoint. They are not silently treated as protected features that already exist. Any future cache, export, catalog-discovery, or dataset-snapshot API must define its resource capability and tenant binding before release and add same-tenant and cross-tenant adversarial tests.

## 4. Backup, archive, and restore identity

Runtime backup manifests bind the exact tenant ID and journal heads. Restore requires the expected tenant ID and rejects a bundle belonging to another tenant. Off-host archive packing/unpacking preserves the manifest identity; restoring tenant A's bundle as tenant B is rejected. Tests cover concurrent tenant backups and ensure Evidence, DecisionTrace, and history record counts remain partitioned.

A backup is not an authorization boundary by itself. The caller must supply the host-selected tenant identity, and restore must verify that identity before exposing restored resources.

## 5. Verification matrix

| Surface | Required boundary | Evidence |
| --- | --- | --- |
| Query execution | QUERY_EXECUTE + Engine tenant match | Same-tenant success; foreign-tenant denial |
| Schema/readiness/metrics | SCHEMA_READ or SERVICE_READ + tenant match | Foreign-tenant denial |
| Evidence and verification | EVIDENCE_READ / EVIDENCE_VERIFY + tenant match | Foreign-tenant denial and journal isolation |
| DecisionTrace and verification | TRACE_READ / TRACE_VERIFY + tenant match | Foreign-tenant denial and journal isolation |
| Query history | HISTORY_READ + tenant match | Foreign-tenant denial and per-tenant history |
| Human proposal | DECISION_SUBMIT + tenant match | Foreign-tenant write denied before service access |
| Tenant store registry | Explicit unique paths and safe filesystem objects | Collision, traversal, symlink, hard-link and lock tests |
| Backup/restore | Manifest tenant identity | Cross-tenant restore rejected |
| Cache/export | Not exposed by current public API | Must be qualified before implementation/release |

## 6. Acceptance boundary

- Tests cover allowed same-tenant and denied foreign-tenant calls across every current public Engine data surface.
- Tenant A and tenant B use distinct catalog, Evidence, trace, history, recovery, and archive paths.
- Concurrent query and backup tests prove records and restore identities remain separate.
- Linux local-process ownership is tested; no test implies multi-process or multi-replica safety.
- Host authentication, SSO, billing, and user lifecycle remain outside Engine ownership.

# REST principal registry and tenant-scoped runtime

The REST service can use an owner-managed principal registry instead of the
legacy shared bearer token. Single-tenant mode remains supported. An opt-in
multi-tenant REST mode additionally requires the tenant resource map and
independent per-tenant runtime described in [the tenant-scoped REST runtime
runbook](tenant-runtime.md). Never enable multiple tenant IDs without that
resource map.

## Registry format

Create an owner-only JSON file. Store SHA-256 digests, not bearer-token values:

```json
{
  "version": 1,
  "principals": [
    {
      "principal_id": "analyst-1",
      "tenant_id": "tenant-a",
      "token_sha256": "<64 lowercase hexadecimal characters>",
      "roles": ["schema:read", "query:execute", "history:read"],
      "active": true
    }
  ]
}
```

Generate a digest without printing or persisting the credential in the registry:

```bash
python -c 'import getpass,hashlib; t=getpass.getpass("Bearer token (32+ chars): "); assert len(t)>=32; print(hashlib.sha256(t.encode()).hexdigest())'
chmod 600 ./identities.json
```

On POSIX, the registry must be a regular, non-symlink file, no larger than
64 KiB, owned by the service user, and must not grant group/other access.
Windows identity-file mode currently fails closed because native ACL ownership
and write-access verification has not yet been implemented. Use the legacy
shared-token compatibility mode on Windows until that gate is completed. The
multi-tenant resource-map mode currently requires Linux and an owner-only
storage root; it fails closed on other operating systems. The parser rejects unknown fields, duplicate IDs/digests, unknown roles, and
malformed digests. Tenant IDs must exactly match the separate resource map in
multi-tenant mode.

## Route roles

| Role | Routes |
|---|---|
| `service:read` | `/health`, `/ready`, unknown-route response |
| `schema:read` | `GET /v1/schema` |
| `query:execute` | `POST /v1/query` |
| `history:read` | `GET /v1/history` |
| `trace:read` | `GET /v1/traces`, `GET /v1/traces/{trace_id}` |
| `decision:submit` | `POST /v1/decision` |

An authenticated principal without the route role receives HTTP 403; missing,
invalid, or revoked credentials receive HTTP 401. Audit events record principal
and tenant IDs, never bearer tokens or token digests.

## Per-principal query concurrency

When the principal registry is enabled, REST query and decision requests also
pass through a per-principal in-flight limit of **2**. This limit is applied
after authentication and role authorization, uses the principal ID resolved
from the registry, and is independent for each principal. Requests above the
principal limit receive HTTP 503 with the stable `principal_busy` error code.
The existing service-wide `max_concurrent_queries` limit remains in force as
a second, aggregate capacity ceiling.

The limiter is process-local and applies to one REST process. It is not a
requests-per-second rate limit, a distributed quota, or a substitute for
reverse-proxy/network rate controls. Multiple service replicas each enforce
their own local ceiling; do not treat this as a global tenant or user quota.

## Start and operate

```bash
d2d serve --catalog ./analytics.duckdb \
  --identity-file ./identities.json \
  --tls-certfile ./server.crt --tls-keyfile ./server.key
```

Use a separate high-entropy token for each principal. To revoke a principal,
set `active` to `false`, then perform a controlled service restart. Rotate a
credential by issuing a new token/digest and retiring the old principal entry
through the same controlled change process. Protect the file and its backups
as security configuration.

The legacy `D2D_REST_BEARER_TOKEN` path remains available for compatibility
and is still shared-token authentication without principal roles. The identity
file and legacy shared token are mutually exclusive.

The principal registry protects REST JSON routes only. The browser UI is
disabled (HTTP 403) in identity-registry mode until #237 completes. MCP stdio
remains a local trusted-operator interface and is not covered by this REST
principal registry. Do not expose those interfaces as multi-user authenticated
surfaces.

## Explicit non-goals and remaining #33 gates

In single-tenant mode, all principals in the registry share the one configured
tenant data set. In multi-tenant REST mode, every tenant must have independent
catalog, Evidence, DecisionTrace, query-history, journal-archive, and recovery
paths, and every authenticated request is routed by the tenant ID in its
principal. The service opens all tenant runtimes before accepting traffic.
Tenant-bound recovery manifests require an exact tenant ID on restore. This is
not yet a complete organizational production certification: browser sessions
(#237), MCP identity (#238), credential lifecycle and Windows ACLs (#239),
customer-specific RPO/RTO (#160), network perimeter (#166), and actual AWS
qualification (#215) remain separate gates.


## Tenant-scoped REST runtime

For multiple tenants, use the `--tenant-resources` option together with
`--identity-file`. The resource registry maps each tenant to independent
catalog, Evidence, DecisionTrace, query-history, journal-archive, and recovery
paths. The service account must own the storage root with mode 0700, and the
tenant registry file must be owner-only. The service fails closed when tenant
IDs do not match, a path escapes the root, a symlink is detected, or any
configured runtime cannot be opened.

See [Tenant-scoped REST runtime](tenant-runtime.md) for the complete schema,
host preparation, launch command, and tenant-bound recovery procedure.

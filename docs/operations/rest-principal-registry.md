# REST principal registry (single-tenant RBAC foundation)

The REST service can use an owner-managed principal registry instead of the
legacy shared bearer token. This is a staged identity/RBAC foundation for
**one tenant only**. It does not provide tenant partitioning, per-principal
quotas, federation/OIDC, or a production multi-tenant boundary. Do not put
multiple tenant IDs in one registry: startup rejects that configuration.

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
parser rejects unknown fields,
duplicate IDs/digests, unknown roles, malformed digests, and multiple tenants.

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

For tenant-scoped mode, omit `--catalog` and provide `--tenant-resources`:

```bash
d2d serve --tenant-resources ./tenant-resources.json \
  --identity-file ./identities.json \
  --tls-certfile ./server.crt --tls-keyfile ./server.key
```

Each tenant is bound to a separate Engine instance and separate persistent
catalog, Evidence, DecisionTrace, history, archive, and recovery paths. The
Engine enforces the context's tenant binding and route capability on every
protected operation. This remains a process-local deployment; it does not
provide distributed quotas or cross-replica fencing.

Use a separate high-entropy token for each principal. To revoke a principal,
set `active` to `false`, then perform a controlled service restart. Rotate a
credential by issuing a new token/digest and retiring the old principal entry
through the same controlled change process. Protect the file and its backups
as security configuration.

The legacy `D2D_REST_BEARER_TOKEN` path remains available for compatibility
and is still shared-token authentication without principal roles. The identity
file and legacy shared token are mutually exclusive.

The principal registry protects REST JSON routes only. The browser UI is
disabled (HTTP 403) in identity-registry mode because the current UI has no
secure token/session flow. MCP stdio remains a local process interface and is
not covered by this REST principal registry. Do not expose those interfaces as
multi-user authenticated surfaces.

## Explicit non-goals and remaining #33 gates

This increment deliberately rejects multiple tenant IDs because the current
catalog, Evidence journal, query history, DecisionTrace journal, backup, and
cache paths are not tenant-partitioned. A single tenant may have multiple
principals with distinct route roles, but those principals share the same
tenant data. There are no per-principal request/query quotas in this increment.
Do not expose the service to multiple tenants or describe it as production
multi-tenant security. Cross-tenant isolation, quotas, richer credential
lifecycle, and full adversarial interface/backup/restore tests remain required.

# Authenticated MCP host

Status: implementation in progress under #336.

## Transport and protocol

The optional remote transport uses the maintained MCP Python SDK 2.x and Streamable HTTP. The dependency is isolated behind the `mcp` extra; the base application remains usable without the SDK. The server accepts the SDK-supported modern `2026-07-28` protocol and compatible legacy Streamable HTTP clients. JSON-RPC and transport framing are owned by the SDK, not reimplemented in this repository.

The MCP endpoint is a resource server. A small self-hosted OAuth authorization-server surface issues resource-bound bearer tokens using the OAuth 2.1 `client_credentials` grant. This is intended for provisioned service clients and does not require an external identity provider. Client credentials are created by a trusted local operator and are not dynamically self-registered by unauthenticated callers. Interactive authorization-code grants are deliberately unsupported; the advertised authorization endpoint returns `unsupported_response_type`.

## Identity and credential lifecycle

- A client is owned by one active local user in one tenant.
- Client secrets and access tokens are high-entropy random values. Only SHA-256 digests are persisted; raw secrets are returned once at provisioning time and raw access tokens only at token issuance.
- Client credentials expire after 90 days by default (operator-configurable up to one year). Access tokens last 15 minutes, are bound to one exact MCP resource URL, and carry only scopes provisioned on the client and currently allowed by the owner's local roles. No refresh tokens are issued; clients obtain a new access token with their client secret.
- Every request revalidates the token, client, owner, tenant, expiry, revocation state, and current role capabilities. A user mutation invalidates credentials issued against the previous user state.
- Client secret rotation revokes all previously issued access tokens. Client revocation revokes its tokens.
- OAuth token and revocation endpoints use `client_secret_basic`; client credentials and bearer tokens are never written to logs.

## Engine ownership and request flow

The existing browser host remains the only process that opens the tenant Engine and acquires the tenant process lock. The MCP server must not open another Engine against the same tenant data root.

For each authenticated MCP tool call:

1. The MCP SDK validates the bearer token at the transport boundary.
2. The tool handler checks its explicit required scope and resolves the verified token subject to an active local user.
3. The MCP adapter creates a short-lived internal browser-host session for that user.
4. It forwards the operation to the loopback-only browser-host API with the server-created session cookie and CSRF token.
5. The browser host derives the tenant, principal, capabilities, and execution budget from the authenticated session and constructs the trusted `ExecutionContext`.
6. The adapter revokes the internal session after the request completes.

Tool schemas do not accept tenant IDs, user IDs, roles, capabilities, budgets, or internal session values. No caller-supplied identity metadata or forwarded identity headers are trusted. The browser host remains responsible for Engine capability checks and per-principal execution limits.

## Network and resource controls

- The MCP listener binds to loopback by default. Remote use requires an explicitly configured TLS-terminating reverse proxy and exact public resource URL, Host allowlist, and Origin allowlist.
- The SDK's DNS-rebinding/Host/Origin checks remain enabled for MCP transport requests. The same Host/Origin allowlists are applied to the public OAuth metadata, token, authorization, and revocation routes. Do not disable these checks to make a proxy work; configure the public host/origin instead.
- Forwarded identity headers are ignored. The reverse proxy is responsible only for TLS and routing, not identity.
- Request bodies are bounded to 1 MiB. Legacy Streamable HTTP sessions have a bounded idle lifetime and a maximum concurrent-session count.
- Internal browser-host requests have explicit timeouts and never log credentials, cookies, CSRF values, request bodies, or bearer tokens.
- Redacted audit events record local client create/rotate/revoke, OAuth issuance/revocation, and tool name, client ID, subject, tenant, scope, outcome, duration, and error class. Query text, decision/evidence payloads, raw secrets, bearer tokens, and session values are excluded.
- Protected-resource discovery advertises the host's supported tool scopes. The OAuth issuer returns only the intersection of requested scopes, the provisioned client grant, and the owner's current role capabilities; clients with narrower grants receive narrower tokens rather than broader authority.
- Tool scopes map to existing local-user capabilities: `query:execute`, `schema:read`, `history:read`, `evidence:read`, `evidence:verify`, `trace:read`, `trace:verify`, `service:read`, and `decision:submit`, plus the transport scope `mcp:connect`.
- Decision submission is not included implicitly: an operator must explicitly provision `decision:submit` for a client. The tool forwards caller-supplied proposal content to the existing policy/evidence gate; it does not generate a recommendation or decision.

## Deployment boundary

One MCP endpoint is bound to one tenant identity, one fixed resource URL, and one protected auth-store root; multi-tenant deployments run one MCP service per tenant rather than multiplexing tenants inside a process. The auth-store root needs only the shared local-user database and the MCP credential database. A deployment can mount that auth volume into the MCP process at a separate root and leave catalog, evidence, history, archive, and Engine data volumes unmounted. The browser and MCP processes share a host/network namespace so the MCP adapter can reach the browser host over loopback. The MCP process does not open the Engine or acquire the tenant process lock. Docker Compose wiring, health dependencies, shared-volume permissions, and a clean-machine browser-to-MCP acceptance run are tracked by #338.

The optional MCP SDK is installed with `pip install '.[mcp]'`. The base install and browser-only host do not require it.

## Operator commands

Create a client for an active local user. Repeat `--scope` only for capabilities that the client should receive; the owner must already have each capability:

```sh
d2d host mcp client-create \
  --tenant-root /var/lib/d2d/tenant-a \
  --auth-db auth.sqlite \
  --mcp-auth-db mcp-auth.sqlite \
  --tenant-id tenant-a \
  --owner analyst \
  --scope mcp:connect \
  --scope query:execute
```

The command prints the client secret once. Store it in the MCP client's secret manager; do not put it in source control, Compose files, or logs.

Run the MCP host alongside the browser host. The `auth.sqlite` file must be the same LocalAuthStore database used by the browser host; a container deployment can mount the auth volume at `/var/lib/d2d/tenant-a/auth` for the browser host and at `/var/lib/d2d/tenant-a-auth` for the MCP host, without mounting the tenant data volume into the MCP container:

```sh
d2d host mcp serve \
  --tenant-root /var/lib/d2d/tenant-a-auth \
  --auth-db auth.sqlite \
  --mcp-auth-db mcp-auth.sqlite \
  --tenant-id tenant-a \
  --browser-origin http://127.0.0.1:8765 \
  --public-url http://127.0.0.1:8766
```

For remote clients, keep the listener on loopback and set `--public-url` to the external HTTPS origin terminated by a reverse proxy. The proxy must preserve the public Host, Origin, and Authorization headers, must not inject identity headers, and must not log Authorization headers or token request bodies. The configured `--public-url` must exactly match the external HTTPS origin clients use.

Rotate or revoke a client with `d2d host mcp client-rotate` or `d2d host mcp client-revoke`, using the same tenant/database options and `--client-id`. Listing clients never returns secrets.

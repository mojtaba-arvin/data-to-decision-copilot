# Local reference-host authentication primitives

This module and the adjacent reference HTTP adapter implement the first
browser-host slice of roadmap issue #335. They provide local credentials,
server-side sessions, and a loopback-only browser interface without making an
identity provider, telemetry service, or web framework a core dependency.

## Contract

- One `LocalAuthStore` instance is bound to one configured tenant ID. Tenant
  identity is stored with each local user and is never accepted from a browser
  request.
- First-admin bootstrap is one-time. It creates no default username or
  password; the operator must supply both. Additional users require an active
  administrator to exist.
- Passwords are hashed with scrypt (`N=32768, r=8, p=1`, 16-byte random salt,
  32-byte output, 64-MiB maximum working memory). New passwords must contain at
  least 12 UTF-8 bytes and may not exceed 1024 bytes. Plaintext passwords are
  never written to SQLite.
- Browser session and CSRF tokens are independently generated 256-bit opaque
  values. Only SHA-256 digests are stored. Sessions default to eight hours and
  cannot exceed 24 hours. CSRF values can be rotated; password changes,
  password resets, role changes, and user disablement revoke existing sessions.
- Login nonces are one-use and expire after five minutes by default. They are
  intended for the browser adapter's login-CSRF protection.
- Login failures are rate-limited per normalized username/client pair: five
  failures in a five-minute window cause a five-minute lockout. The limiter is
  process-local and stores only a digest of its key; the host's supported
  single-process deployment boundary is therefore part of this contract.
- Roles are `admin`, `analyst`, and `viewer`, mapped to explicit Engine
  capabilities. The last active administrator cannot be disabled or stripped
  of the admin role.
- The browser adapter derives `ExecutionContext` only from the authenticated
  server-side user and the configured tenant. Request bodies cannot supply
  tenant, subject, role, capability, or budget fields.
- The HTTP host enforces exact loopback Host/Origin values, one-use login
  nonces, CSRF headers on authenticated POST requests, HttpOnly/SameSite
  cookies, per-response CSP nonces, and no-store security headers.
- Credential databases are POSIX-only in this slice. The parent directory must
  be owned by the service user and not group/other writable; the database must
  be a service-owned regular file with mode `0600`. Symlinks and unsafe file
  permissions fail closed.

## Current boundary

The optional browser host uses Python's standard-library HTTP server; no ASGI
framework or additional runtime dependency is required. The CLI provides
`d2d host bootstrap` for one-time operator-created first-admin setup and
`d2d host serve` for the authenticated browser application.

The current host binds only to `127.0.0.1` over HTTP. Its session cookie is
HttpOnly and SameSite=Lax; the Secure attribute is not set because HTTPS and
remote/reverse-proxy ingress are not supported by this host profile. Do not
expose this listener through a public interface or proxy. A future HTTPS
profile must set Secure cookies and separately validate trusted proxy,
TLS, and client allow-list behavior.

The browser UI keeps CSRF values in page memory only. Login nonces and session
CSRF refresh use same-origin POST requests; authenticated state-changing
requests require the synchronizer token. The host does not enable CORS or
accept forwarded identity/client headers.

The CLI requires a protected `--tenant-root`. Relative auth, catalog, evidence,
history, trace, and archive paths are resolved beneath that root; absolute
paths must already be beneath it. Symlink traversal and paths that resolve
outside the root are rejected before the host opens its data stores.

The HTTP adapter authorizes an active administrator and enforces Origin/CSRF
checks before user creation, password reset, user disablement, role changes,
and session revocation. These remain privileged storage operations:
possession of a `LocalAuthStore` object is not an end-user authorization
decision.

Remote ingress, trusted reverse-proxy handling, multi-tenant host routing, and
cross-process login throttling are not supported by this module and must not be
enabled by callers without a separately reviewed design.

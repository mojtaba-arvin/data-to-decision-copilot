# Local reference-host authentication primitives

This module is the first implementation slice of roadmap issue #335. It adds
framework-independent credential and server-side session storage so the
optional browser host can be built without making an identity provider,
telemetry service, or web framework a core dependency.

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
- Credential databases are POSIX-only in this slice. The parent directory must
  be owned by the service user and not group/other writable; the database must
  be a service-owned regular file with mode `0600`. Symlinks and unsafe file
  permissions fail closed.

## Current boundary

This PR supplies the local credential/session store and its tests. It does not
yet expose browser routes, issue cookies, run an ASGI server, or add CLI
bootstrap commands. Those belong to the next #335 implementation slice. The
browser adapter must still enforce exact Host/Origin allowlists, synchronizer
CSRF tokens on state-changing requests, HttpOnly/SameSite cookies, Secure
cookies for HTTPS, no-store responses, and a loopback-only default bind.

Methods such as user creation, password reset, user disablement, and role
changes are privileged storage operations. The future web/CLI adapter must
authorize an active administrator and enforce CSRF/Origin checks before calling
them; possession of a `LocalAuthStore` object is not an end-user authorization
decision.

Remote ingress, trusted reverse-proxy handling, multi-tenant host routing, and
cross-process login throttling are not implied by this module and must not be
enabled by callers without a separately reviewed design.

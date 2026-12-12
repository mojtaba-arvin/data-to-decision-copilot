# ADR 0025: secure self-hosted application host and operational resource model

- Status: Proposed
- Date: 2026-12-09
- Related: #234, #236, #252, #273, #276, #335, #336, #337, #338, #136, #298

## Context

The repository already has a Python-first embeddable Engine, an optional REST API, a browser UI, local Docker Compose installation, tenant-scoped persistence, principal-to-ExecutionContext mapping, bounded query budgets, and verified runtime recovery. These capabilities do not yet constitute a complete multi-user browser/MCP application.

The browser session, authentication-provider, credential lifecycle, and remote MCP transport boundaries were intentionally assigned to an embedding host in #237, #238, and #239. Those issues were closed as architecture boundaries, not as evidence that a first-party host implementation exists. The existing browser UI is not a substitute for secure user sessions; identity-registry deployments must not imply browser login is available.

## Decision

### 1. Keep the Engine embeddable; add an optional first-party host

- Keep identity-provider selection, user lifecycle, password handling, browser sessions, CSRF, and remote MCP transport outside the Engine core.
- Deliver these capabilities as an optional reference host that composes the existing Engine, REST service contracts, tenant registry, and ExecutionContext.
- The host is the security authority for user authentication and constructs ExecutionContext only after authenticating the caller.
- The core Engine continues to enforce capabilities, tenant binding, execution budgets, and persistence invariants. A Python ExecutionContext is not a cryptographic token and does not isolate malicious code in the same process.

### 2. Browser authentication and session contract

The reference host must provide:
- One-time, operator-controlled first-admin bootstrap; no default password, anonymous admin, or publicly exposed setup endpoint after initialization.
- Memory-hard password hashing with calibrated parameters; no plaintext credential storage or logging.
- Opaque, high-entropy server-side sessions; store only token digests; rotate session identifiers after authentication and privilege changes; expiry and immediate revocation.
- HttpOnly and SameSite cookies, Secure on HTTPS, narrow cookie scope, no browser storage of bearer/session credentials.
- CSRF protection for state-changing requests, strict Origin/Host validation, login throttling, and non-enumerating authentication errors.
- Explicit user disablement, password reset/rotation, role assignment, and session revocation.
- Optional federation may be added later; local self-hosted operation must not require a paid identity provider.

### 3. Tenant and resource isolation

Reuse the completed #236 contract:
- Every tenant has independent catalog, Evidence, DecisionTrace, query-history, archive, and recovery resources.
- Tenant identity is derived only from authenticated server-side principal state.
- Request bodies, query parameters, URLs, browser state, and MCP arguments never select a tenant or filesystem path.
- Preserve the supported Linux single-process-per-tenant-root contract. #276 remains the gate for multi-process/multi-host fencing; do not imply active-active or shared-network-filesystem support.
- Do not introduce a shared query/result cache across tenant boundaries without a separately tested isolation contract.

### 4. MCP transport

- Keep stdio as a local trusted-operator integration only.
- Add optional authenticated remote MCP transport in the host layer, using the current supported MCP transport after SDK/protocol compatibility is verified.
- Authenticate each remote caller, derive tenant/principal context server-side, and apply explicit tool-level capabilities and the same query/concurrency budgets used by REST.
- Reject caller-supplied identity claims; enforce request size/time limits, Origin/Host policy, TLS guidance, and redacted audit events.

### 5. Credentials and quotas

- Credential administration belongs to the host; secrets must not be stored in Compose files, image layers, source control, logs, or command-line arguments.
- Reuse Engine ExecutionBudget and existing per-subject concurrency limits; do not create a parallel query budget system.
- Add a versioned operator policy for tenant/principal concurrency, query deadlines, rows/output bytes, ingestion size, and storage admission.
- Measure tenant bytes separately for catalog, Evidence, DecisionTrace, history, archive copies, and recovery bundles. Resolve paths beneath protected roots without following symlinks.
- Quota exhaustion fails closed with actionable errors. Never silently prune or delete archives to satisfy a quota; #149/#207 remain separate deletion gates.

### 6. Backup, restore, and schema evolution

- Reuse the existing verified four-artifact recovery bundle, integrity checks, tenant-bound manifests, and non-destructive restore behavior.
- Keep backup quiescence explicit unless a cross-store consistent snapshot protocol is implemented and tested.
- Freeze the schema baseline in the first supported release. #136 captures immutable fixtures from that exact published artifact after release and requires later releases to upgrade/backup/restore those fixtures.
- Do not invent compatibility with a prior stable release when none exists.
- Supported-release artifact SBOM/provenance remains governed by #298.

### 7. Docker/Compose product contract

- Preserve the current no-Git Compose quick start, named persistent volume, loopback-only port binding, read-only root filesystem, dropped capabilities, no-new-privileges, PID limit, healthcheck, and container CPU/memory limits.
- Add an explicit authenticated reference-host profile; do not turn the existing Engine endpoint into an anonymous multi-user service.
- Keep secrets, mutable config, and application data in separate protected mounts/volumes.
- Production instructions use immutable release digests; mutable tags may remain convenience-only.
- Remote exposure is a separate explicit configuration requiring TLS and allow-listing.
- Clean-machine acceptance requires only Docker Engine/Desktop and Compose on the host.

### 8. Resource model and observability

The product must distinguish:
- Configured hard limits: container CPU, memory, PID count, per-principal concurrency, query deadline, row and output-byte caps, tenant storage quotas.
- Measured runtime values: CPU time/usage, peak/current RSS where available, active/queued requests, process/thread counts, query duration, budget denials, and per-tenant bytes by artifact class.
- Estimated planning values: backup headroom, dataset growth, and recommended sizing profiles.

Sizing guidance must be based on reproducible benchmarks that record dataset dimensions, runtime/image digest, CPU/memory limits, measured peak RSS, CPU time, and disk growth. Do not publish unsupported capacity guarantees. Disk-full or usage-measurement failures fail closed for operations that could exceed configured limits.

## Consequences

- The Engine remains useful as a library and does not acquire a mandatory web framework, identity vendor, telemetry service, or remote control plane solely to satisfy the reference-host use case.
- A secure browser experience and remote MCP experience become available only through the optional host profile.
- The current Compose quick start remains simple; the authenticated profile adds explicit first-run setup and credential management.
- Single-host/single-process tenancy remains the supported deployment topology until distributed fencing is separately qualified.

## Delivery plan

- #335: reference web host, local authentication, sessions, credential lifecycle, CSRF and browser security.
- #337: tenant resource metering, storage admission quotas, runtime usage report, and benchmarked sizing profiles.
- #336: authenticated remote MCP transport bound to the reference host identity.
- #338: integrated authenticated Docker Compose profile and clean-machine end-to-end acceptance.
- #136 and #298: schema baseline/upgrade compatibility and supported-release supply-chain evidence.
- #234: final supported-release classification and publication.

No implementation issue is complete from this ADR alone. Each issue requires exact-head tests and Docker acceptance evidence.


## Implementation status (2026-12-12)

The first framework-independent authentication slice is implemented on
`feat/issue-335-secure-reference-host`: scrypt-backed local credentials,
one-time first-admin creation, single-tenant user binding, opaque server-side
sessions, one-use login nonces, CSRF-token rotation, role-to-capability mapping,
user disable/reset/role lifecycle, last-active-admin protection, and
fail-closed POSIX database permissions. See
[Local reference-host authentication primitives](local-host-authentication.md).

PR #364 merged the local credential/session foundation. The current
`feat/issue-335-reference-host` slice adds the standard-library loopback HTTP
adapter, browser login/logout, session refresh, CSRF and exact Host/Origin
checks, Engine-context construction, administrator user lifecycle routes,
and operator CLI bootstrap/serve commands. It deliberately does not add an
ASGI dependency or support remote/reverse-proxy ingress. Exact-head tests and
installed-image acceptance are still required before #335 can be closed.

# ADR 0023: Host-owned identity and Engine trust boundaries

- **Status:** Accepted for staged implementation
- **Date:** 2026-12-03
- **Tracking:** #261; core context/budget implementation #252, shared storage isolation #236, REST principal mapping #273

## Context

A reusable in-process library cannot own the consuming application's login, session, organization or credential lifecycle. It must still enforce authorization and resource limits consistently across schema access, query execution, evidence, traces and recovery. A tenant ID supplied by an untrusted request is not an identity boundary.

## Decision

The host application authenticates the principal and maps it to a trusted, immutable ExecutionContext. The Engine validates the context, tenant binding, capabilities, purpose and resource budgets at every relevant boundary. Remote adapters accept context only after host authentication. Context values are authorization inputs, not cryptographic proof; malicious Python code in the same process is outside the library's isolation guarantee.

Authentication providers, OAuth/SSO, sessions, user/organization lifecycle, invitations, credential rotation and revocation, secret storage, billing, notifications, scheduling, deployment orchestration and UI remain host concerns. The Engine supplies contracts and enforcement hooks, not a bundled identity provider.

Tenant isolation must cover catalogs/data sources, evidence, DecisionTrace, query history, caches, backup and restore. Multi-tenant mode remains disabled and undocumented as production-ready until adversarial cross-tenant tests pass at every supported boundary. Docker daemon access alone is not a tenant security boundary.

## Consequences

- #252 defines immutable subject/tenant/capability/budget contracts, per-subject concurrency and resource enforcement; #236 implements tenant-partitioned storage and isolation.
- #273 maps authenticated IdentityRegistry principals into Engine ExecutionContext at the reference REST boundary; no authentication provider is bundled.
- PR #245 is a partial implementation only. Preserve its work, but do not merge until exact-head checks pass and identity/context ownership matches this ADR.
- Single-tenant behavior remains the supported default while isolation is incomplete.
- Host authentication and Engine authorization remain distinct responsibilities.

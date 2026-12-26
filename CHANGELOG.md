# Changelog

All notable changes are recorded here. This project follows Keep a Changelog
principles and Semantic Versioning. Version 0.1.0 is the first published
supported Beta release (2026-12-13); 0.0.2 remains the historical public alpha
baseline and 0.0.1 was superseded before publication.

The immutable annotated `v0.1.0` tag targets
`97f4a1173098f0b36858ec5397238f1808f896ef`. Publication run
[#49141635315](https://github.com/mojtaba-arvin/data-to-decision-copilot/actions/runs/49141635315)
built and smoke-tested the wheel/sdist, generated the Linux offline bundle and
CycloneDX SBOM, independently verified attestations and negative-evidence
rejection, published both distributions to PyPI with Trusted Publishing
attestations, and created the GitHub Release assets. The SLSA build-provenance
workflow identity records the guarded `main` invocation SHA
`df57abc634287b887fe6b45a9f3bfba633f5ce93`; the signed CycloneDX attestation
on the distributions and offline-bundle metadata bind the artifacts to the
exact tag commit. The `pypi` Environment permits the protected `main` branch
for the guarded manual recovery and retains its existing `v*` pattern; admin
bypass is disabled. PyPI uses the existing Trusted Publishing OIDC
configuration, and GitHub Release creation uses the scoped repository
`GITHUB_TOKEN`. No additional reviewer Environment or separate Release App
was required.

## [Unreleased]

### Added
- Explicit opt-in PostgreSQL runtime profile for Evidence, DecisionTrace, and Query History through the service builder, CLI query/schema commands, and the authenticated REST tenant pool.
- Server-side DSN environment-variable selection, trusted tenant-ID binding, fail-closed startup, lease lifecycle management, and redacted PostgreSQL storage errors.
- Exact SQLite import-manifest/source-digest verification before switching tenants to the PostgreSQL profile; incomplete or post-import-modified local sources fail closed.

### Changed
- Embedded DuckDB + SQLite remains the default. PostgreSQL runtime support is not included in the published 0.1.0 wheel and does not authorize multi-replica/active-active deployment.
- PostgreSQL REST serving requires the protected tenant resource map and identity registry; the standalone MCP host remains on the embedded profile.
- PostgreSQL-backed archive publication, paired rotation, backup/restore, authority recovery, and multi-replica failover remain separately gated by #276 and target-specific external qualification. The self-contained software qualification in #451 is complete but does not enable active/active.

## [0.1.0] - 2026-12-13

### Added
- Optional first-party authenticated browser host with explicit first-administrator bootstrap, secure server-side sessions, local user lifecycle, role authorization, CSRF protection, and Host/Origin validation.
- Optional authenticated Streamable HTTP MCP host using OAuth 2.1 client credentials, resource-bound access tokens, server-derived principal/tenant identity, per-tool scopes, credential rotation, and revocation.
- Tenant-isolated catalog, evidence, decision-trace, history, archive, and recovery paths, with principal execution budgets and fail-closed tenant storage quotas.
- Runtime CPU/RSS/concurrency metrics, reproducible sizing profiles, and operator-facing tenant usage/quota reports.
- A clean-machine Docker Compose reference-host deployment with browser/MCP integration, persistent data and auth volumes, verified backup/restore, legacy-volume migration and rollback, and configurable resource limits.
- Additional archive integrity, signed retained-prefix, redundant-copy verification, and recovery acceptance coverage.
- A platform-specific Linux x86_64 / CPython 3.13 offline installation bundle with a dependency wheelhouse, source/build metadata, inner SHA-256 manifest, no-index install plus public Engine Evidence/DecisionTrace verification, and release-asset provenance.

### Changed
- The approved candidate deployment boundary is a self-hosted, single-host reference deployment on Linux x86_64 with CPython 3.13; see the v0.1.0 support matrix and its explicit exclusions.
- Browser and remote MCP remain optional host adapters; the Python Engine remains independently embeddable and does not acquire host authentication or transport dependencies by default.
- Docker Compose defaults remain loopback-only. Remote browser/MCP ingress requires an explicitly configured TLS-terminating proxy and Host/Origin/resource allowlists.
- Storage quotas reject unsafe admission rather than silently deleting data. Archive-prefix deletion remains disabled.

### Security and operational boundaries
- One active process per tenant storage root remains the supported topology; multi-replica/active-active deployment is not claimed until #276 is complete.
- Autonomous/model-generated recommendations remain excluded. Decision proposals are explicitly human-authored.
- Automatic archive/journal deletion remains disabled until #149 and #207 are independently qualified.
- The 0.0.2 alpha is not retroactively described as having the v0.1.0 release's Python SBOM/provenance evidence. Supply-chain attestations do not imply bit-for-bit reproducible builds.

## [0.0.2] - 2026-12-03

### Added
- Public Python Engine facade with typed requests/results, explicit lifecycle, sync/async query entry points, and capability-checked ExecutionContext.
- Typed evidence retrieval and evidence/trace journal verification from a clean Python consumer.
- Capability-gated submission of caller-authored decision proposals after evidence and policy verification; no automatic recommendation generation.
- Runnable Python quickstart exercised by the source test suite and installed-wheel smoke.
- Experimental structural adapter contracts for data sources, query planners/executors, evidence and trace journals, plus a dependency-light conformance kit exercised against the built-in DuckDB/SQLite adapters. This is the first slice of #249, not a completed third-party plugin contract.

### Changed
- Importing d2d exposes the public API without importing FastAPI, REST, MCP, browser UI, or application orchestration.
- Current public Engine backend is explicitly local DuckDB; PostgreSQL and third-party adapter replacement remain deferred to #249.
- Policy/PlannerProvider, EventSink/Clock, isolation-capability, opt-in discovery and full adapter-swap contracts remain open in #266–#269.

### Known limitations
- Engine is single-tenant and not guaranteed thread-safe; host authentication remains external and subject identity is not yet propagated into audit records.
- Async cancellation propagates at the API boundary but does not guarantee interruption of an active native database operation.
- Automatic decision generation remains gated by #31 and #35.

## [0.0.1] - 2026-12-03 (pre-publication development snapshot)

### Added
- Pre-publication alpha development snapshot, superseded by 0.0.2 before initial PyPI publication.
- Read-only natural-language analytics with typed query planning and bounded DuckDB execution.
- Execution-derived evidence, SQLite evidence and decision-trace journals, integrity verification, and historical replay.
- Deterministic Persian/English planning and an optional local Ollama structured-plan provider.
- CLI, REST, MCP stdio, browser interface, and Docker Compose reference deployment.

### Known limitations
- The public Python Engine facade and stable third-party adapter contracts are not yet complete; current internal APIs may change.
- Remote REST is for trusted single-tenant deployments only. Multi-tenant isolation is not yet qualified.
- Autonomous decision generation remains disabled pending the independent verification gates tracked by Issue #31.
- Process isolation and Docker execution have deployment-specific trust limitations; see SECURITY.md and the operations documentation.
- Python 3.13 or newer is required for this initial distribution.

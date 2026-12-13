# First supported release scope — v0.1.0

- Published package version: `0.1.0` (Beta; non-alpha release).
- Decision owner: repository maintainer, tracked by Issue #234.
- Status: **published on PyPI and GitHub Releases on 2026-12-13**.
- Immutable annotated tag: `v0.1.0` → `97f4a1173098f0b36858ec5397238f1808f896ef`.

## Publication evidence

- Gateway request: [#5181](https://github.com/mojtaba-arvin/github-agent-gateway/issues/5181).
- Successful workflow: [#49141635315](https://github.com/mojtaba-arvin/data-to-decision-copilot/actions/runs/49141635315), on protected `main` SHA `df57abc634287b887fe6b45a9f3bfba633f5ce93`, with package source built from the immutable `v0.1.0` tag commit above.
- Wheel SHA-256: `f43018cfb19d9130a7eb82d057ea3cd6b26ffc599ca6be38ac731a9e4240ce1f`.
- sdist SHA-256: `a904244b0c5b74ca4a38231e549451b532c036aadc1f886900426027701d4c50`.
- GitHub Release: [v0.1.0](https://github.com/mojtaba-arvin/data-to-decision-copilot/releases/tag/v0.1.0), Release ID `480650196`, with wheel, sdist, Linux offline bundle/checksum, and CycloneDX SBOM/checksum.
- Build and smoke passed for wheel/sdist, the Linux x86_64 / CPython 3.13 offline bundle, and CycloneDX SBOM. The attestation job independently verified distribution/SBOM/offline evidence and negative-evidence rejection.
- PyPI Trusted Publishing uploaded both distributions and generated publish attestations.
- The `pypi` Environment retains its existing `v*` pattern and allows the exact protected `main` branch for guarded manual recovery; admin bypass is disabled. Publication requires the current default-branch SHA, exact tag, exact `confirm_tag`, tag ancestry, and successful verification gates. No reviewer Environment or separate Release App is required.
- Provenance distinction: SLSA build provenance records the guarded `main` workflow invocation SHA; signed CycloneDX attestations on distribution artifacts and offline-bundle metadata bind them to the exact tag commit. Do not describe the SLSA invocation source identity itself as the tag commit.
- Issue #298 is complete. Issue #136 remains post-publication work: capture immutable schema fixtures from the exact published artifact and test open/upgrade/backup/restore plus malformed/future-schema rejection.

## Published support matrix

| Area | Included in v0.1.0 | Explicit boundary |
|---|---|---|
| Package/runtime | Python package, CPython 3.13, Linux x86_64 release validation | Other Python versions, OSes, and architectures are not claimed as supported until separately qualified. |
| Offline install | Platform-specific bundle with the exact app wheel/sdist, runtime dependency wheelhouse, build metadata, and SHA-256 manifest; artifact-only no-index install, public Engine Evidence/DecisionTrace, and CLI query CI | Linux x86_64 / CPython 3.13 only. A wheelhouse is not portable across OS, architecture, or Python minor versions. |
| Engine | Embeddable Python Engine; bounded read-only DuckDB execution; typed query/evidence/trace APIs | No write SQL, autonomous recommendations, or guarantee that DuckDB limits are an OS sandbox. |
| Deployment | No-Git Docker Compose reference host; clean install requires Docker Engine and Compose, not host Python/Node/package managers | The reference Compose profile is the supported packaged deployment path; it is not a general Kubernetes or active/active deployment contract. |
| Browser identity | Optional first-party browser host; explicit first-admin bootstrap, login/logout, secure server-side sessions, local user lifecycle, role checks, CSRF and Host/Origin protections | One tenant identity per reference-host deployment. No default credentials, anonymous admin mode, or mandatory external identity provider. |
| Remote REST | Trusted single-tenant bearer-token/TLS profile; optional Linux single-process tenant profile with host-derived principals and tenant-specific Engine/store resources | No public/untrusted exposure; remote ingress requires TLS and allowlisting. One active process per tenant data root; no active/active. |
| Remote MCP | Optional Streamable HTTP MCP host; OAuth 2.1 client-credentials flow, resource-bound tokens, tenant/principal derived by the host, scoped tools, credential rotation/revocation | MCP remains opt-in and loopback-bound by default. Remote use requires an explicitly configured TLS-terminating proxy and exact Host/Origin/resource allowlists. No interactive OAuth authorization-code flow. |
| Local MCP | Existing local stdio interface for a trusted local operator | Local stdio is not an authenticated remote-user boundary. |
| Tenant data | Tenant-bound catalog, evidence, trace, history, archive, recovery, and restore paths; per-principal execution budgets and fail-closed storage quotas | One active process per tenant storage root. Cross-host/shared-filesystem active-active operation remains disabled until #276 passes. |
| Runtime operations | Health/readiness, runtime CPU/RSS/concurrency metrics, measured sizing profiles, operator-facing quota/usage reports | Measurements are workload/platform-specific; benchmark values are not customer capacity guarantees. |
| Backup/restore | Verified tenant-volume backup/restore, separate data/auth state, legacy-volume migration and rollback | Customer RPO/RTO, off-host encryption, and restore acceptance remain deployment-owner responsibilities unless separately evidenced. |
| Archive integrity | Append-only journals, paired archive/recovery, signed retained-prefix anchors, independently located redundant-copy verification | Archive-prefix deletion/pruning remains disabled until #149 and independent guard qualification #207 pass. |
| Decision workflow | Read-only analytics, evidence-backed traces, explicit human-authored decision proposals | Autonomous/model-generated recommendations remain excluded; #31 and #35 were closed as not planned. |
| Off-host storage | Optional adapter path; local operation has no AWS dependency | Do not claim AWS S3 production qualification or cross-account retention protection until #207/#215 evidence exists. |
| Supply chain | Exact wheel/sdist SBOM and provenance plus immutable GHCR image digest, SBOM, and provenance for this supported release | No retroactive attestation claim for the published 0.0.2 alpha; attestations do not prove bit-for-bit reproducible builds. |

## Explicitly unsupported in v0.1.0

- Multi-replica or active/active tenant storage; keep the one-process-per-tenant-root guard enabled until #276 is complete.
- Automatic journal/archive prefix deletion, pruning, or retention execution; keep deletion disabled until #149 and #207 are complete.
- Autonomous/model-generated decisions or recommendations.
- Public, untrusted-network exposure without the documented TLS proxy and allowlist boundary.
- Customer-specific RPO/RTO, firewall, AWS/IAM, or other deployment acceptance claims without their own evidence.
- General third-party adapter/plugin compatibility beyond the documented experimental contracts.

## Post-publication follow-up

Issue [#136](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/136) captures immutable schema fixtures from the exact published wheel and tests open/upgrade/backup/restore compatibility plus malformed/future-schema rejection. Subsequent supported releases must retain and test every prior supported fixture.

This is a deliberately bounded, self-hosted reference release. It does not claim
multi-replica availability, customer SLA acceptance, autonomous decisions,
automatic archive deletion, or support for every operating system and
architecture.

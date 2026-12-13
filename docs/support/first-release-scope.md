# First supported release scope — v0.1.0

- Published package version: `0.1.0` (Beta; non-alpha release).
- Decision owner: repository maintainer, tracked by Issue #234.
- Status: **published on PyPI and GitHub Releases on 2026-12-13**. The immutable annotated `v0.1.0` tag targets `97f4a1173098f0b36858ec5397238f1808f896ef`. Successful workflow [#49141635315](https://github.com/mojtaba-arvin/data-to-decision-copilot/actions/runs/49141635315) built and smoke-tested wheel/sdist, generated the Linux x86_64 / CPython 3.13 offline bundle and CycloneDX SBOM, independently verified attestations and negative-evidence rejection, published both PyPI files with Trusted Publishing attestations, and created GitHub Release [v0.1.0](https://github.com/mojtaba-arvin/data-to-decision-copilot/releases/tag/v0.1.0) (ID `480650196).

- Gateway-dispatched recovery run [#49123798634](https://github.com/mojtaba-arvin/data-to-decision-copilot/actions/runs/49123798634) on `main` SHA `05ca788605d2a28e0e9c3de9189c61ccf26a0b0f` passed artifact build, smoke, SBOM, provenance, independent verification, and negative-evidence checks. PyPI publication failed before runner allocation because `refs/heads/main` did not match the `pypi` Environment's verified `v*` deployment-branch policy; GitHub Release creation was skipped. No Python package or GitHub Release was published. The correct recovery is to dispatch against the existing immutable `v0.1.0` tag, after the workflow and Gateway tag-ref dispatch fixes merge. No reviewer Environment or separate Release App is needed: PyPI Trusted Publishing uses the existing `pypi` Environment and GitHub Release uses the scoped `GITHUB_TOKEN`.
- Exact approved candidate baseline: `8c0d62a9cb0e44f6de76dddf9b9da3d9961440eb`.

This is a deliberately bounded, self-hosted reference release. It does not claim
multi-replica availability, customer SLA acceptance, autonomous decisions,
automatic archive deletion, or support for every operating system and
architecture.

## Published support matrix

| Area | Included in published v0.1.0 | Explicit boundary |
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

## Publication evidence

- Gateway request: [#5181](https://github.com/mojtaba-arvin/github-agent-gateway/issues/5181).
- Workflow run: [#49141635315](https://github.com/mojtaba-arvin/data-to-decision-copilot/actions/runs/49141635315), on protected `main` SHA `df57abc634287b887fe6b45a9f3bfba633f5ce93`, with package source built from the immutable `v0.1.0` tag commit `97f4a1173098f0b36858ec5397238f1808f896ef`.
- Wheel SHA-256: `f43018cfb19d9130a7eb82d057ea3cd6b26ffc599ca6be38ac731a9e4240ce1f`.
- sdist SHA-256: `a904244b0c5b74ca4a38231e549451b532c036aadc1f886900426027701d4c50`.
- GitHub Release assets: wheel, sdist, Linux offline bundle + checksum, CycloneDX SBOM + checksum.
- The `pypi` Environment retains its existing `v*` pattern and allows the exact protected `main` branch for guarded manual recovery; admin bypass is disabled. Publication requires the current default-branch SHA, exact tag, exact `confirm_tag`, tag ancestry, and successful verification gates. No reviewer Environment or separate Release App is required.
- Provenance distinction: SLSA build provenance records the guarded `main` workflow invocation SHA; signed CycloneDX attestations on distribution artifacts and offline-bundle metadata bind them to the exact tag commit. These are complementary attestations; do not describe the SLSA invocation source identity itself as the tag commit.
- #298 is complete. #136 remains post-publication work: capture immutable schema fixtures from the exact published artifact and test open/upgrade/backup/restore plus malformed/future-schema rejection.

The release remains a deliberately bounded, self-hosted reference release. It does not claim
multi-replica availability, customer SLA acceptance, autonomous decisions,
automatic archive deletion, or support for every operating system and
architecture.

## Proposed support matrix

| Area | Included in proposed v0.1.0 | Explicit boundary |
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

## Release authorization and evidence gates

The annotated `v0.1.0` tag already exists at `97f4a1173098f0b36858ec5397238f1808f896ef`; do not delete or retarget it. Its tag-triggered run validated the tag/version and produced the Docker image plus immutable-digest attestations. PR #373 fixed artifact upload; PR #376 fixed CycloneDX SBOM attestation. Validation-only run #49004362809 successfully created Python distribution/offline-bundle provenance and CycloneDX SBOM attestations, with publication intentionally disabled. PR #377 adds independent verification and negative evidence tests. After PR #377 merges, use the guarded Gateway manual recovery workflow from `main`; publication requires `publish=true`, `confirm_tag` exactly equal to `tag`, and successful verification gates. Then:

1. Merge one reviewed candidate PR based on `main`; run all required checks on its exact final head SHA.
2. Complete the applicable release checklist, dependency audit, clean-machine Docker/browser/MCP acceptance, recovery/migration/rollback, and supported-platform checks on that candidate.
3. Build the Linux x86_64 / CPython 3.13 offline bundle from the same exact candidate, verify its no-index installation and CLI journey, and retain its build metadata and SHA-256 manifest. The supported-release workflow must publish the bundle and attest its exact archive digest.
4. Tag the exact merged commit with an annotated `v0.1.0` tag. The tag must match `pyproject.toml` and be an ancestor of `main`.
5. Verify the wheel and sdist, offline bundle, their SHA-256 digests, CycloneDX SBOM, GitHub build-provenance/SBOM attestations, and immutable GHCR image digest/attestations independently.
6. Verify the published install instructions and artifact hashes. Do not equate PR merge or a queued workflow with release acceptance.
7. After publication, capture immutable schema fixtures from the exact published wheel and hand the resulting artifact and hashes to Issue #136 for fixture-based open/upgrade/backup/restore and malformed/future-schema rejection tests.

The release workflow publishes to PyPI when the annotated version tag is pushed.
Do not create that tag until the maintainer has approved this exact proposal and
the candidate evidence is complete.
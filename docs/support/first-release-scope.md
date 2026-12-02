# First supported release scope (proposal)

- Proposed package version: `0.1.0` (the package metadata currently declares this version).
- Decision owner: repository maintainer, tracked by Issue #234.
- Status: proposed scope only. No release tag or GitHub release has been published.

This is a deliberately narrow single-tenant release boundary. It is not a
multi-tenant, autonomous-decision, customer-SLA, or all-platform release.

## Proposed support matrix

| Area | Included in proposed v0.1.0 | Explicit exclusion / gate |
|---|---|---|
| Deployment model | Local or trusted single-tenant deployment | Multi-tenant and untrusted public-network deployment are unsupported; Issue #33 remains open |
| Runtime platform | Linux x86_64, CPython 3.13; CI is pinned to Ubuntu 24.04 | macOS, Windows, Linux ARM64, other Python versions, and other distributions are not claimed as supported |
| Analytics execution | Bounded, read-only DuckDB execution with provenance and evidence | Do not treat SQL/DuckDB limits or process-only worker isolation as an OS sandbox |
| Untrusted catalog execution | Explicit opt-in Linux Docker worker using a pinned local image and trusted Docker Engine (#34) | No process-only fallback; no macOS/Windows sandbox guarantee until #219/#220 and #233 pass |
| Remote REST | Trusted single-tenant TLS deployment; optional owner-managed principal registry with digest-only per-principal credentials and route roles; legacy shared-token compatibility | No tenant partitioning, per-principal quotas, secure browser sessions, or public/untrusted access; Windows registry mode fails closed pending native ACL verification |
| Browser UI | Installed browser UI and tested query/decision/trace flows | Browser authentication with principal-registry mode is disabled until #237 |
| MCP | Local stdio interface for a trusted local operator | No remote or per-user MCP identity/authorization until #238 |
| Decision workflow | Deterministic query/evidence flow and explicit human-authored decision proposals | Autonomous/model-backed decision generation remains disabled until #31 passes; #35 remains gated |
| Evidence and recovery | Append-only Evidence/DecisionTrace journals, verified recovery bundles, immutable archives, signed anchors, redundant-copy verification | Retention deletion/pruning remains disabled until #149 and independent guard qualification #207 pass |
| Database compatibility | Versioned pre-release schema baseline under ADR 0018 | No backward-compatibility claim or prior-release fixture until the published artifact and #136 tests exist |
| External deployment | Operator-run installation and synthetic CI drills | No customer AWS/IAM acceptance (#215), firewall acceptance (#166), or customer RPO/RTO approval (#160) is implied |

## Release authorization gates

Before publishing the tag or artifacts, Issue #234 must record and verify:

1. Maintainer approval of this exact support matrix and the release notes.
2. One exact candidate commit based on `main`, with the complete applicable
   release checklist and required CI/dependency-audit evidence green on that SHA.
3. Wheel, source distribution, and offline bundle built from that exact SHA,
   with retained SHA-256 hashes and provenance.
4. Supported Linux x86_64 / CPython 3.13 installation, demo, browser, recovery,
   and Docker sandbox drills completed against the candidate.
5. A signed or annotated version tag pointing to the exact tested commit and
   GitHub release artifacts whose hashes match the retained build evidence.
6. Release-schema fixture capture from the published artifact, then handoff to
   Issue #136 for immutable fixture-based upgrade/open/backup/restore tests.

Do not convert exclusions into passed evidence. Do not claim that a software
release represents customer deployment approval, multi-tenant security,
autonomous recommendations, automatic retention deletion, or unqualified
platform support.

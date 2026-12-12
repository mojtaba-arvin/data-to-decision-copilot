# Python Engine Roadmap

Status: Accepted execution order; every phase requires PR-level acceptance evidence. Tracking issue #261.

## Phase 0 — Architecture and inventory (#261)

- Ratify ADRs, product boundaries and trust model.
- Inventory current public imports, dependency graph, duplicated orchestration, storage coupling and CLI/REST/MCP/UI imports.
- Freeze current behavior with golden QueryPlan, Evidence and DecisionTrace fixtures.
- Align Makefile commands with CI and release workflows.

Exit: architecture decisions merged; no undocumented public import relied on by first-party apps.

## Phase 1 — Public Python Engine API (#248) — complete

- Public facade, typed request/result contracts, lifecycle, sync/async entry points, capability checks, and clean external-consumer quickstart are merged.
- The 0.0.2 wheel is published; only top-level `d2d` exports are supported public imports.

Exit: installed-wheel consumer smoke passes.

## Phase 2 — Adapter and extension contracts (#249) — complete

- Structural protocols and dependency-light conformance testkit are published.
- Built-in DuckDB/SQLite adapters are exercised by the shared contract tests.
- Third-party adapter contracts are available, but the public Engine facade remains DuckDB-only; no automatic plugin discovery is provided.

Exit: protocol/conformance foundation merged; PostgreSQL and public Engine adapter injection remain future work.

## Phase 3 — Semantic model and trustworthy analytics (#250)

- Add versioned semantic metrics, dimensions, relationships, units, time semantics and policy.
- Bind schema + semantic fingerprints into plans/evidence.
- Improve ambiguity detection and abstention.
- Keep query planning evidence-grounded and fail closed on ambiguity or insufficient evidence.
- Autonomous/model-generated decision generation is excluded from current scope; #31 and #35 were closed as not planned. Any future request needs a separate product decision and automated verifier.

Exit: benchmarked query accuracy/abstention; no unsupported claim promoted as verified.

## Phase 4 — Governance, security and operations (#252, #236, #276)

- Host-supplied ExecutionContext, capabilities, budgets, and principal-to-tenant binding are implemented.
- Opt-in Linux tenant REST runtime uses separate Engine/store sets and tenant-bound recovery resources.
- Adversarial cross-tenant acceptance for the opt-in Linux single-process tenant runtime is complete in #236; the supported topology remains one active process per tenant data root.
- Cross-process/multi-replica fencing and crash/network-partition behavior remain open in #276.
- Portable recovery, archive retention, and migrations remain separately gated.

Exit: each deployment profile has exact supported topology, threat model, and adversarial acceptance evidence.

## Phase 5 — Reference integrations and Docker E2E (#251) — complete for alpha

- CLI, REST, MCP and browser UI remain optional reference consumers.
- The authenticated remote Streamable HTTP MCP host is a separate opt-in adapter tracked by #336: one endpoint per tenant root, locally provisioned OAuth client credentials, role-intersected tool scopes, and identity forwarded through the existing browser host without opening a second Engine.
- The opt-in Compose MCP profile, separate data/auth volumes, loopback-only published ports, internal service-name routing with exact Host/Origin, health ordering, automatic migration from the legacy single-volume auth database, and clean-machine browser/MCP acceptance are implemented in PR #369. Acceptance covers query → evidence → caller-authored decision → trace, scope and foreign-tenant denial, revocation, full-volume backup/restore, and upgrade/rollback across the legacy Compose layout; #338 remains open for release-image digest, SBOM, and provenance evidence tracked by #298.
- Docker Compose is the no-Git local quickstart and end-to-end acceptance harness.
- CI builds and installs the wheel, exercises query → evidence → decision trace, restart persistence, and backup/restore.

Exit: exact wheel and image artifacts pass the current alpha contract suite; Docker is not required for library use.

## Phase 6 — Ecosystem and release discipline (#234, #136, #298)

- The 0.0.2 alpha publication is complete; it remains the only published Python package version.
- Draft PR #371 prepares a 0.1.0 Beta non-alpha candidate: package/runtime/lock versions, release notes, README, and the bounded support matrix. It is not merged or published; maintainer approval in #234 and exact-candidate evidence are required before the annotated tag is pushed.
- #298 implementation is merged. The candidate now prepares an exact Linux x86_64 / CPython 3.13 offline wheelhouse, verifies no-index installation in an artifact-only consumer job, attaches the archive to the GitHub Release, and adds a provenance attestation for its outer digest. The first supported release still needs the exact tag run plus independent verification of wheel/sdist SBOM/provenance, offline bundle provenance, and immutable GHCR digest attestations; the 0.0.2 alpha is not retroactively attested.
- #136 freezes the schema/migration baseline in the candidate and captures immutable fixtures from the exact published release after publication; subsequent releases must test against all prior supported fixtures.
- Docker full-volume backup/restore and previous-image upgrade/rollback acceptance are complete in #338; #338 remains open only for #298 release evidence.
- Split integrations only when ownership/dependency/release cadence justify it.

## Explicit non-goals

No rewrite for its own sake; no mandatory microservices, Kubernetes, auth provider, UI framework, hosted model, telemetry or network dependency. No multi-replica/active-active claim before #276 passes. No archive-prefix deletion before #149/#207 pass. Autonomous/model-generated decision generation remains excluded; #31/#35 are closed as not planned.

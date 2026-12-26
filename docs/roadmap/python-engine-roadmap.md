# Python Engine Roadmap

Status: Accepted execution order; every phase requires PR-level acceptance evidence. Tracking issue #261.

## Current execution state — 2026-12-23

- Runtime implementation baseline established by PR #500; the roadmap/release reconciliation in PR #501 is documentation-only.
- Phases 0–5 are complete for their accepted scopes: architecture/inventory (#261), public Engine API (#248), adapter contracts (#249), semantic model (#250), host identity and single-process tenancy (#252/#236), local integrations and Compose/MCP acceptance (#251/#336/#338), and release-artifact provenance/SBOM (#298).
- The optional PostgreSQL profile now includes fenced Evidence/DecisionTrace/Query History writes, PostgreSQL-native paired journal rotation, and PostgreSQL backup/restore with authority-epoch recovery. It remains single-owner against one PostgreSQL primary; the embedded DuckDB + SQLite default remains single-process.
- PR #500 reconciled the paired-rotation architecture, security and operations docs and the fencing-contract test. Exact post-merge main CI, PostgreSQL fencing, Docker local-install acceptance, GHCR publication, and the repository-owned Task-v1 test all passed for the PR #500 merge commit. The Task-v1 test reported 1,122 passed, 54 skipped, and 4 subtests; the dedicated PostgreSQL workflow separately passed 67 adapter/rotation tests and 2 concurrent-writer tests, including the 300-second lease-renewal soak and restart/stale-token proof.
- Remaining capability gates are not base-release blockers: #276 for target-specific physical cross-host, multi-owner, split-brain, and managed-service qualification; #451's self-contained PostgreSQL 17 software qualification is complete in PR #551 and is closed; #136 remains the rolling compatibility gate for future stable releases; and #207's deployment-specific AWS anti-rollback drill remains optional. Multi-replica/active-active and automatic retention deletion remain disabled.


## Phase 0 — Architecture and inventory (#261) — complete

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

Exit: protocol/conformance foundation merged; An opt-in PostgreSQL relational profile is now available through the internal service builder for Evidence, DecisionTrace, and Query History; public Engine adapter injection remains future work.

## Phase 3 — Semantic model and trustworthy analytics (#250) — complete

- Add versioned semantic metrics, dimensions, relationships, units, time semantics and policy.
- Bind schema + semantic fingerprints into plans/evidence.
- Improve ambiguity detection and abstention.
- Keep query planning evidence-grounded and fail closed on ambiguity or insufficient evidence.
- Autonomous/model-generated decision generation is excluded from current scope; #31 and #35 were closed as not planned. Any future request needs a separate product decision and automated verifier.

Exit: benchmarked query accuracy/abstention; no unsupported claim promoted as verified.

## Phase 4 — Governance, security and operations (#252, #236, #276) — software foundation complete; distributed qualification open

- Host-supplied ExecutionContext, capabilities, budgets, and principal-to-tenant binding are implemented.
- Opt-in Linux tenant REST runtime uses separate Engine/store sets and tenant-bound recovery resources.
- Adversarial cross-tenant acceptance for the opt-in Linux single-process tenant runtime is complete in #236; the supported topology remains one active process per tenant data root.
- The opt-in PostgreSQL profile now provides commit-time relational fencing, PostgreSQL-native paired journal rotation, and PostgreSQL-specific backup/restore with authority-epoch recovery. It remains single-owner against one primary; the embedded DuckDB + SQLite default remains single-process.
- PR #551 / closed #451 proves same-runner PostgreSQL 17 streaming replication, isolated-client partition, stale-owner rejection, former-primary read-only fencing, and standby promotion. Physical cross-host partition, distinct simultaneous owner/replica behavior, split-brain prevention, managed-service failover, and exact target image/topology qualification remain open under #276. Do not enable multi-replica/active-active from same-runner evidence.
- Local retention deletion is implemented in #149 but remains disabled by default. #207's qualification-kit hardening is complete, but the real cross-account AWS drill and independent IAM/CloudTrail review remain unexecuted; no production anti-rollback claim is permitted.

Exit: each deployment profile has exact supported topology, threat model, and adversarial acceptance evidence.

## Phase 5 — Reference integrations and Docker E2E (#251) — complete

- CLI, REST, MCP and browser UI remain optional reference consumers.
- The authenticated remote Streamable HTTP MCP host is a separate opt-in adapter tracked by #336: one endpoint per tenant root, locally provisioned OAuth client credentials, role-intersected tool scopes, and identity forwarded through the existing browser host without opening a second Engine.
- The opt-in Compose MCP profile, separate data/auth volumes, loopback-only published ports, internal service-name routing with exact Host/Origin, health ordering, automatic migration from the legacy single-volume auth database, and clean-machine browser/MCP acceptance are implemented in PR #369. Acceptance covers query → evidence → caller-authored decision → trace, scope and foreign-tenant denial, revocation, full-volume backup/restore, and upgrade/rollback across the legacy Compose layout. #338 is closed; the release-image digest, SBOM, and provenance evidence dependency in #298 is complete.
- Docker Compose is the no-Git local quickstart and end-to-end acceptance harness.
- CI builds and installs the wheel, exercises query → evidence → decision trace, restart persistence, and backup/restore.

Exit: exact wheel and image artifacts pass the current alpha contract suite; Docker is not required for library use.

## Phase 6 — Ecosystem and release discipline (#234, #136, #298) — v0.1.0 published; next-release gate open

- Version 0.1.0 is now the first published supported Beta release; 0.0.2 remains the historical public alpha baseline. The immutable annotated `v0.1.0` tag targets `97f4a1173098f0b36858ec5397238f1808f896ef`.
- PR #371 approved the bounded v0.1.0 Beta support matrix and release notes. PR #383 merged the guarded manual-recovery workflow update and corrected release prerequisites in the documentation. Gateway PR #5156 fixed workflow-dispatch validation against the default-branch definition; Gateway PR #5178 added bounded, sanitized GitHub 422 diagnostics.
- Successful release workflow [#49141635315](https://github.com/mojtaba-arvin/data-to-decision-copilot/actions/runs/49141635315), requested through Gateway Issue [#5181](https://github.com/mojtaba-arvin/github-agent-gateway/issues/5181), ran on protected `main` SHA `df57abc634287b887fe6b45a9f3bfba633f5ce93` and built from the exact `v0.1.0` tag. Wheel/sdist construction and smoke, Linux x86_64 / CPython 3.13 offline bundle, CycloneDX SBOM, independent attestation verification, and negative-evidence rejection all passed.
- PyPI Trusted Publishing uploaded the wheel and sdist successfully with publish attestations. Wheel SHA-256: `f43018cfb19d9130a7eb82d057ea3cd6b26ffc599ca6be38ac731a9e4240ce1f`; sdist SHA-256: `a904244b0c5b74ca4a38231e549451b532c036aadc1f886900426027701d4c50`. GitHub Release ID `480650196` contains the wheel, sdist, offline bundle/checksum, and SBOM/checksum.
- The `pypi` Environment preserves its existing `v*` pattern and now allows the exact protected `main` branch for guarded manual recovery; admin bypass is disabled. The workflow requires the current default-branch SHA, exact tag, matching confirmation, and successful verification. No independent reviewer Environment or separate Release App is required.
- Provenance distinction: SLSA build provenance records the guarded `main` workflow invocation SHA; signed CycloneDX attestations on the distribution artifacts and offline-bundle metadata bind them to the exact `v0.1.0` tag commit. Do not describe the SLSA invocation source identity itself as the tag commit.
- Issue #298 is closed as completed. #136 is the remaining post-publication task: capture immutable schema fixtures from the exact published artifact and exercise upgrade/backup/restore compatibility against the next supported stable release.
- #276 remains the capability-specific external topology gate, not a v0.1.0 base-release blocker while multi-replica deployment is disabled. #451's self-contained software qualification is complete in PR #551 and is closed; its optional secret-backed physical cross-host workflow is deployment-specific, not a base-product prerequisite. #149's local retention implementation is complete but automatic deletion remains disabled by default; #207's real cross-account AWS anti-rollback drill remains unexecuted and is optional deployment-specific hardening. Autonomous/model-generated decision generation remains excluded (#31/#35 are not planned).

## Explicit non-goals

No rewrite for its own sake; no mandatory microservices, Kubernetes, auth provider, UI framework, hosted model, telemetry or network dependency. No multi-replica/active-active claim before #276 target-specific physical cross-host, distinct-owner, split-brain, and managed-service topology qualification passes. #451's self-contained same-runner software qualification is complete but does not replace those deployment-specific gates. Automatic retention deletion remains disabled by default and requires explicit schema-v2 `policy_authorized` configuration plus the trusted local machine actor; no production anti-rollback claim is made until the optional cross-account AWS drill from #207 is executed. Autonomous/model-generated decision generation remains excluded; #31/#35 are closed as not planned.

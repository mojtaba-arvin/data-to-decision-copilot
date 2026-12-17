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

Exit: protocol/conformance foundation merged; An opt-in PostgreSQL relational profile is now available through the internal service builder for Evidence, DecisionTrace, and Query History; public Engine adapter injection remains future work.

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

- Version 0.1.0 is now the first published supported Beta release; 0.0.2 remains the historical public alpha baseline. The immutable annotated `v0.1.0` tag targets `97f4a1173098f0b36858ec5397238f1808f896ef`.
- PR #371 approved the bounded v0.1.0 Beta support matrix and release notes. PR #383 merged the guarded manual-recovery workflow update and corrected release prerequisites in the documentation. Gateway PR #5156 fixed workflow-dispatch validation against the default-branch definition; Gateway PR #5178 added bounded, sanitized GitHub 422 diagnostics.
- Successful release workflow [#49141635315](https://github.com/mojtaba-arvin/data-to-decision-copilot/actions/runs/49141635315), requested through Gateway Issue [#5181](https://github.com/mojtaba-arvin/github-agent-gateway/issues/5181), ran on protected `main` SHA `df57abc634287b887fe6b45a9f3bfba633f5ce93` and built from the exact `v0.1.0` tag. Wheel/sdist construction and smoke, Linux x86_64 / CPython 3.13 offline bundle, CycloneDX SBOM, independent attestation verification, and negative-evidence rejection all passed.
- PyPI Trusted Publishing uploaded the wheel and sdist successfully with publish attestations. Wheel SHA-256: `f43018cfb19d9130a7eb82d057ea3cd6b26ffc599ca6be38ac731a9e4240ce1f`; sdist SHA-256: `a904244b0c5b74ca4a38231e549451b532c036aadc1f886900426027701d4c50`. GitHub Release ID `480650196` contains the wheel, sdist, offline bundle/checksum, and SBOM/checksum.
- The `pypi` Environment preserves its existing `v*` pattern and now allows the exact protected `main` branch for guarded manual recovery; admin bypass is disabled. The workflow requires the current default-branch SHA, exact tag, matching confirmation, and successful verification. No independent reviewer Environment or separate Release App is required.
- Provenance distinction: SLSA build provenance records the guarded `main` workflow invocation SHA; signed CycloneDX attestations on the distribution artifacts and offline-bundle metadata bind them to the exact `v0.1.0` tag commit. Do not describe the SLSA invocation source identity itself as the tag commit.
- Issue #298 is closed as completed. #136 is the remaining post-publication task to capture immutable schema fixtures from the exact published artifact and exercise upgrade/backup/restore compatibility.
- #276 and #149/#207 remain capability-specific gates, not base-release blockers while multi-replica deployment and archive-prefix deletion remain disabled. Autonomous/model-generated decision generation remains excluded (#31/#35 are not planned).

## Explicit non-goals

No rewrite for its own sake; no mandatory microservices, Kubernetes, auth provider, UI framework, hosted model, telemetry or network dependency. No multi-replica/active-active claim before #276 passes. No archive-prefix deletion before #149/#207 pass. Autonomous/model-generated decision generation remains excluded; #31/#35 are closed as not planned.

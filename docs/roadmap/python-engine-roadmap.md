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

- The 0.0.2 alpha remains the only published Python package release. It is not retroactively described as having release SBOM/provenance.
- PR #371 merged on 2026-12-12 as `8c0d62a9cb0e44f6de76dddf9b9da3d9961440eb`. It prepares the bounded v0.1.0 Beta candidate, aligns package/runtime/lock versions, updates the support matrix and release documentation, and restores the exact-platform offline bundle pipeline.
- On the exact merged commit, required CI, Docker local-install smoke, and Docker image publication completed successfully. The Commit identity workflow ended in `startup_failure`; it is not a passing check. The PR records a manual audit of all 47 non-merge commits and maintainer author/committer identity.
- The annotated v0.1.0 tag exists and targets commit `97f4a1173098f0b36858ec5397238f1808f896ef`. Tag-triggered Docker publication succeeded with immutable image digest `sha256:927af4d22ae3aa017f8bd23f4a0c6bbe552b8a3854b48832a99d054192167dc3` and signed image provenance/SBOM attestations (#80309974, #80309995). PR #373 fixed the literal `$RUNNER_TEMP` artifact-path defect and added guarded Gateway recovery. Recovery run #49003326021 built and uploaded Python distributions/offline bundle/SBOM and created Python distribution/offline-bundle provenance, but failed because `actions/attest-sbom` rejected CycloneDX. PR #376 replaced it with generic `actions/attest` using the CycloneDX predicate type. PR #377 added independent attestation verification and negative checks before publication. PR #379 merged as `b23496d1d0adc1254f77c9db6b2a7bd4237451c9`. Validation-only run [#49054559774](https://github.com/mojtaba-arvin/data-to-decision-copilot/actions/runs/49054559774) then completed successfully on `main` with `tag=v0.1.0` and `publish=false`. The workflow checked that the build checkout matched the peeled annotated tag commit `97f4a1173098f0b36858ec5397238f1808f896ef`, verified that the CycloneDX SBOM and offline bundle metadata agreed on tag, source commit, repository, version, and workflow run, and passed independent attestation verification plus negative-evidence rejection. PyPI publication and GitHub Release creation were skipped. The exact-source validation gate is complete; publication remains blocked until the independent `release-approval` Environment, reviewer/Prevent self-review, protected `v*` tag rules, and separate single-repository Release App are configured and verified. #136 schema-fixture capture remains post-publication.
- PR #381 merged as `05ca788605d2a28e0e9c3de9189c61ccf26a0b0f`; ADR 0018 now identifies the annotated `v0.1.0` tag and its exact source commit. The schema fixture capture remains post-publication under #136.
- #298 implementation is merged. The GHCR image digest has signed provenance and SBOM attestations. Gateway-dispatched recovery run [#49123798634](https://github.com/mojtaba-arvin/data-to-decision-copilot/actions/runs/49123798634), requested through Gateway Issue [#5022](https://github.com/mojtaba-arvin/github-agent-gateway/issues/5022) on `main` SHA `05ca788605d2a28e0e9c3de9189c61ccf26a0b0f` with `tag=v0.1.0` and exact `confirm_tag`, passed wheel/sdist build and smoke, offline bundle build/upload, CycloneDX SBOM generation, wheel/sdist/offline provenance, independent attestation verification, and negative-evidence rejection. The PyPI publication job failed twice before runner allocation (`runner_id=0`, no steps or log URL); the GitHub Release job was skipped. No PyPI v0.1.0 package or GitHub Release was published. The failure root cause is not yet proven; do not infer a build/attestation failure or retry publication until the release-governance prerequisites are satisfied.
- Publication remains blocked until an independent `release-approval` Environment exists with a non-requester reviewer and Prevent self-review, the protected `v*` tag rules are verified, and a single-repository Release App is configured for this exact target in the Gateway. The existing `pypi` Trusted Publishing Environment is not a substitute. The target's pinned Gateway contract remains `0.1.0-dev.19`; it does not expose Environment create/update, and the newer central implementation is not yet consistently documented/live-qualified. Do not mutate Environment policy through an unqualified path.
- #136 freezes the schema/migration baseline in the exact first supported release and captures immutable fixtures from that release after publication. Subsequent supported releases must test upgrade/backup/restore against every prior supported fixture.
- #338 implementation and clean-machine acceptance are complete; it remains open only for the supported-release evidence tracked by #298.
- #276 and #149/#207 remain capability-specific gates, not base-release blockers while multi-replica deployment and archive-prefix deletion remain disabled. Autonomous/model-generated decision generation remains excluded (#31/#35 are not planned).

## Explicit non-goals

No rewrite for its own sake; no mandatory microservices, Kubernetes, auth provider, UI framework, hosted model, telemetry or network dependency. No multi-replica/active-active claim before #276 passes. No archive-prefix deletion before #149/#207 pass. Autonomous/model-generated decision generation remains excluded; #31/#35 are closed as not planned.

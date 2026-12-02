# Live branch inventory

Snapshot: 2026-12-02 UTC, after PRs #227, #228, and #229 merged.
Repository: mojtaba-arvin/data-to-decision-copilot.
Default branch: main.
Default-branch HEAD: 0042d395989cd7e389bfd8d5a9d96e9c9244fc23.
Live branch search: 26 refs (pagination exhausted; no further refs).
Open pull requests: 2 (#226 and #230).
Branch protection/ruleset metadata: unavailable through the branch inventory interface; status remains unknown.

This is the current snapshot and supersedes the prior snapshot below.

## Current complete ref inventory

Ahead/behind counts and merge bases are from GitHub compare against the current main. All refs were resolved to exact tip SHAs.

| Branch | Tip SHA | Ahead | Behind | Merge base | Association / disposition |
|---|---|---:|---:|---|---|
| main | 0042d395989cd7e389bfd8d5a9d96e9c9244fc23 | 0 | 0 | — | Default branch; preserve |
| feat/issue-33-principal-rbac-auth | ae33e9788d6218a7009d6c7b485439d4c7f5969f | 33 | 3 | 4f0fa07e0bd3165d216147a8794994e709f296a3 | Issue #33; open PR #226; exact-head CI passed, but branch is behind main; update before merge |
| feat/issue-125-worker-event-monitor | 419085be8786481d3b849735eb98b3639403ddc3 | 25 | 361 | 5e283c43262354873c1ee3f47743ce81e976ccc1 | Issue #125; no open PR; nine changed paths overlap operational event monitoring now on main, but patch/commit equivalence is unverified; preserve |
| feat/issue-215-aws-s3-qualification | bbc67b762f3cd8c258519adcce98d24728a9c278 | 12 | 1 | d9c7ea5b8d3dcb2454e40e83cc9717279315b371 | Issue #215; open PR #230; CI rerunning after qualification hardening; branch is behind main; update before merge |
| integration/complete | 618bf0fa18846705160a8d4f03385ce861c4eedf | 198 | 758 | 718b752e4705942cbad7fc8dadeccf79d25e7aec | Legacy integration snapshot; unique-work audit unresolved; preserve |
| integration/phase-0-13 | db8d2a4bbed8a9812febe02c72f7f624af1d002d | 149 | 758 | 718b752e4705942cbad7fc8dadeccf79d25e7aec | Legacy integration snapshot; unique-work audit unresolved; preserve |
| integration/phase-18-release | fe8a0773401ddf5b0fd6bf8fe4096a306e73c87e | 161 | 758 | 718b752e4705942cbad7fc8dadeccf79d25e7aec | Legacy integration snapshot; unique-work audit unresolved; preserve |
| work/phase-0-foundation | 190a005fa0132f9dcf65100d81f8259db07898d0 | 18 | 758 | 718b752e4705942cbad7fc8dadeccf79d25e7aec | Legacy phase snapshot; unique-work audit unresolved; preserve |
| work/phase-1-duckdb-schema | be31a48bf35ae37b22d83bd2a7f77c1279f7dcb7 | 28 | 758 | 718b752e4705942cbad7fc8dadeccf79d25e7aec | Legacy phase snapshot; unique-work audit unresolved; preserve |
| work/phase-2-bounded-sources | f6aeca2d54357dc10285f896916739669cff1dd7 | 37 | 758 | 718b752e4705942cbad7fc8dadeccf79d25e7aec | Legacy phase snapshot; unique-work audit unresolved; preserve |
| work/phase-3-file-sources | 870cff1a0f818fe9cf4dc3f04a3525c1ae623e07 | 48 | 758 | 718b752e4705942cbad7fc8dadeccf79d25e7aec | Legacy phase snapshot; unique-work audit unresolved; preserve |
| work/phase-4-bounded-sql-execution | 2a98a8e5cdfbdca71d392155baa7f371f1ada867 | 62 | 758 | 718b752e4705942cbad7fc8dadeccf79d25e7aec | Legacy phase snapshot; unique-work audit unresolved; preserve |
| work/phase-5-execution-evidence | 6810d2b7e2a9ee6a49df95a5d319ef577ea12e91 | 68 | 758 | 718b752e4705942cbad7fc8dadeccf79d25e7aec | Legacy phase snapshot; unique-work audit unresolved; preserve |
| work/phase-6-evidence-persistence | fdbbd021f4d061d6835a18c4c4059e27d4a065dd | 87 | 758 | 718b752e4705942cbad7fc8dadeccf79d25e7aec | Legacy phase snapshot; unique-work audit unresolved; preserve |
| work/phase-7-decision-traceability | 3ffea8aff84bb6d5f2cda1bba76e55cc1b332583 | 96 | 758 | 718b752e4705942cbad7fc8dadeccf79d25e7aec | Legacy phase snapshot; unique-work audit unresolved; preserve |
| work/phase-8-decision-trace-persistence | dc6ea483ab8a2a2967f18596dacfb9ada17756b4 | 103 | 758 | 718b752e4705942cbad7fc8dadeccf79d25e7aec | Legacy phase snapshot; unique-work audit unresolved; preserve |
| work/phase-9-planner-runtime-policy | 73920ec88f727b93fec5467db3ca56f1b5fb796d | 114 | 758 | 718b752e4705942cbad7fc8dadeccf79d25e7aec | Legacy phase snapshot; unique-work audit unresolved; preserve |
| work/phase-10-semantic-query-planning | b8b3f1841cbdffe27b4d1924c027dffaa2cf8b50 | 131 | 758 | 718b752e4705942cbad7fc8dadeccf79d25e7aec | Legacy phase snapshot; unique-work audit unresolved; preserve |
| work/phase-11-model-backed-planner | a07eeb69972041b8a93d40491f2a1e4f955524e8 | 134 | 758 | 718b752e4705942cbad7fc8dadeccf79d25e7aec | Legacy phase snapshot; unique-work audit unresolved; preserve |
| work/phase-12-model-planner-boundary | baa5c31f954ba3ddb816c7d09a1d1a3ee5e53bc3 | 140 | 758 | 718b752e4705942cbad7fc8dadeccf79d25e7aec | Legacy phase snapshot; unique-work audit unresolved; preserve |
| work/phase-13-ollama-provider | b693c36fc32e07ebca903a8e47fbf2d3776e90af | 147 | 758 | 718b752e4705942cbad7fc8dadeccf79d25e7aec | Legacy phase snapshot; unique-work audit unresolved; preserve |
| work/phase-14-bilingual-semantic-planner | 45bbb906523fe36fa70fb45d1f663015718e5043 | 155 | 758 | 718b752e4705942cbad7fc8dadeccf79d25e7aec | Legacy phase snapshot; unique-work audit unresolved; preserve |
| work/phase-15-file-executor-snapshot | a80db2a469de4a4d609cb4ecd2b6dab0df5e5933 | 164 | 758 | 718b752e4705942cbad7fc8dadeccf79d25e7aec | Legacy phase snapshot; unique-work audit unresolved; preserve |
| work/phase-16-decision-entailment | c76f5cda16fdb9822c428b4f560edda8dcd9f81b | 155 | 758 | 718b752e4705942cbad7fc8dadeccf79d25e7aec | Legacy phase snapshot; unique-work audit unresolved; preserve |
| work/phase-17-product-interfaces | f3fe11000402a562faa3cd678d74cc2b64e342ab | 186 | 758 | 718b752e4705942cbad7fc8dadeccf79d25e7aec | Legacy phase snapshot; unique-work audit unresolved; preserve |
| work/phase-18-quality-security-release | 551aea66837cfa3d29aa54360fe0cadd610b3b0b | 173 | 758 | 718b752e4705942cbad7fc8dadeccf79d25e7aec | Legacy phase snapshot; unique-work audit unresolved; preserve |

## Open PRs at current snapshot

- #226: feat/issue-33-principal-rbac-auth at ae33e9788d6218a7009d6c7b485439d4c7f5969f, base main. Exact-head CI run #1264 passed; branch is 3 commits behind main and must be updated before merge.
- #230: feat/issue-215-aws-s3-qualification at bbc67b762f3cd8c258519adcce98d24728a9c278, base main. CI run #1276 is in progress; branch is 1 commit behind main and must be updated before merge.

## Unique-work and deletion disposition

- All 19 work/phase refs and all 3 integration refs share the same old merge base and are 758 commits behind main. Their ahead commits are not yet proven patch-equivalent to main. The compare endpoint reports changed paths, not a complete patch-ID equivalence proof. Preserve all 22 refs.
- feat/issue-125-worker-event-monitor has nine changed paths in the current operational event-monitoring area. File-path overlap does not prove commit equivalence. Preserve it until its 25 ahead commits are audited.
- No branch is recommended for deletion by this snapshot. No historical branch was deleted, force-pushed, reset, renamed, or retargeted as part of this audit.
- The previous snapshot's docs/remove-private-coordination-references ref remains absent from the exhaustive current inventory; this audit does not attribute its disappearance to any actor.
- PR #227, #228, and #229 have merged; their task branches are no longer in the live inventory.
- Branch protection/ruleset state remains unknown.

The remaining acceptance work is a lossless patch/commit-equivalence audit for the 23 legacy refs (19 work, 3 integration, and feat/issue-125-worker-event-monitor). Do not merge or delete those refs before that audit.

---

# Previous live branch inventory (before PR #227, #228, and #229 merges)

Snapshot: 2026-12-02 UTC. Repository: mojtaba-arvin/data-to-decision-copilot.
Default branch: main.
Default-branch HEAD: 4f0fa07e0bd3165d216147a8794994e709f296a3.
Live branch search: 26 refs (pagination exhausted; no further refs).
Open pull requests: 2 (#226 and #227).
Branch protection/ruleset metadata: unavailable through the branch inventory interface; status remains unknown.

This snapshot supersedes the 2026-11-29 inventory below for current state. The earlier snapshot is retained unchanged as historical context.

## Current complete ref inventory

Ahead/behind counts and merge bases are from GitHub compare against main at the snapshot. All refs were resolved to exact tip SHAs.

| Branch | Tip SHA | Ahead | Behind | Merge base | Association / disposition |
|---|---|---:|---:|---|---|
| main | 4f0fa07e0bd3165d216147a8794994e709f296a3 | 0 | 0 | — | Default branch; preserve |
| docs/issue-207-aws-guard-qualification-runbook | ca166d70c6ba4d284f3c6a42aaa38bbb2d2f12e1 | 6 | 0 | 4f0fa07e0bd3165d216147a8794994e709f296a3 | Issue #207; open Draft PR #227; active-work; preserve |
| feat/issue-33-principal-rbac-auth | ffc5e76cb392885fb02f6bd8370edc73ab7af3e2 | 15 | 0 | 4f0fa07e0bd3165d216147a8794994e709f296a3 | Issue #33; open Draft PR #226; active-work; preserve |
| feat/issue-125-worker-event-monitor | 419085be8786481d3b849735eb98b3639403ddc3 | 25 | 358 | 5e283c43262354873c1ee3f47743ce81e976ccc1 | Issue #125; no open PR; nine changed paths overlap operational event monitoring now on main, but patch/commit equivalence is unverified; preserve |
| integration/complete | 618bf0fa18846705160a8d4f03385ce861c4eedf | 198 | 755 | 718b752e4705942cbad7fc8dadeccf79d25e7aec | Legacy integration snapshot; unique-work audit unresolved; preserve |
| integration/phase-0-13 | db8d2a4bbed8a9812febe02c72f7f624af1d002d | 149 | 755 | 718b752e4705942cbad7fc8dadeccf79d25e7aec | Legacy integration snapshot; unique-work audit unresolved; preserve |
| integration/phase-18-release | fe8a0773401ddf5b0fd6bf8fe4096a306e73c87e | 161 | 755 | 718b752e4705942cbad7fc8dadeccf79d25e7aec | Legacy integration snapshot; unique-work audit unresolved; preserve |
| work/phase-0-foundation | 190a005fa0132f9dcf65100d81f8259db07898d0 | 18 | 755 | 718b752e4705942cbad7fc8dadeccf79d25e7aec | Legacy phase snapshot; unique-work audit unresolved; preserve |
| work/phase-1-duckdb-schema | be31a48bf35ae37b22d83bd2a7f77c1279f7dcb7 | 28 | 755 | 718b752e4705942cbad7fc8dadeccf79d25e7aec | Legacy phase snapshot; unique-work audit unresolved; preserve |
| work/phase-2-bounded-sources | f6aeca2d54357dc10285f896916739669cff1dd7 | 37 | 755 | 718b752e4705942cbad7fc8dadeccf79d25e7aec | Legacy phase snapshot; unique-work audit unresolved; preserve |
| work/phase-3-file-sources | 870cff1a0f818fe9cf4dc3f04a3525c1ae623e07 | 48 | 755 | 718b752e4705942cbad7fc8dadeccf79d25e7aec | Legacy phase snapshot; unique-work audit unresolved; preserve |
| work/phase-4-bounded-sql-execution | 2a98a8e5cdfbdca71d392155baa7f371f1ada867 | 62 | 755 | 718b752e4705942cbad7fc8dadeccf79d25e7aec | Legacy phase snapshot; unique-work audit unresolved; preserve |
| work/phase-5-execution-evidence | 6810d2b7e2a9ee6a49df95a5d319ef577ea12e91 | 68 | 755 | 718b752e4705942cbad7fc8dadeccf79d25e7aec | Legacy phase snapshot; unique-work audit unresolved; preserve |
| work/phase-6-evidence-persistence | fdbbd021f4d061d6835a18c4c4059e27d4a065dd | 87 | 755 | 718b752e4705942cbad7fc8dadeccf79d25e7aec | Legacy phase snapshot; unique-work audit unresolved; preserve |
| work/phase-7-decision-traceability | 3ffea8aff84bb6d5f2cda1bba76e55cc1b332583 | 96 | 755 | 718b752e4705942cbad7fc8dadeccf79d25e7aec | Legacy phase snapshot; unique-work audit unresolved; preserve |
| work/phase-8-decision-trace-persistence | dc6ea483ab8a2a2967f18596dacfb9ada17756b4 | 103 | 755 | 718b752e4705942cbad7fc8dadeccf79d25e7aec | Legacy phase snapshot; unique-work audit unresolved; preserve |
| work/phase-9-planner-runtime-policy | 73920ec88f727b93fec5467db3ca56f1b5fb796d | 114 | 755 | 718b752e4705942cbad7fc8dadeccf79d25e7aec | Legacy phase snapshot; unique-work audit unresolved; preserve |
| work/phase-10-semantic-query-planning | b8b3f1841cbdffe27b4d1924c027dffaa2cf8b50 | 131 | 755 | 718b752e4705942cbad7fc8dadeccf79d25e7aec | Legacy phase snapshot; unique-work audit unresolved; preserve |
| work/phase-11-model-backed-planner | a07eeb69972041b8a93d40491f2a1e4f955524e8 | 134 | 755 | 718b752e4705942cbad7fc8dadeccf79d25e7aec | Legacy phase snapshot; unique-work audit unresolved; preserve |
| work/phase-12-model-planner-boundary | baa5c31f954ba3ddb816c7d09a1d1a3ee5e53bc3 | 140 | 755 | 718b752e4705942cbad7fc8dadeccf79d25e7aec | Legacy phase snapshot; unique-work audit unresolved; preserve |
| work/phase-13-ollama-provider | b693c36fc32e07ebca903a8e47fbf2d3776e90af | 147 | 755 | 718b752e4705942cbad7fc8dadeccf79d25e7aec | Legacy phase snapshot; unique-work audit unresolved; preserve |
| work/phase-14-bilingual-semantic-planner | 45bbb906523fe36fa70fb45d1f663015718e5043 | 155 | 755 | 718b752e4705942cbad7fc8dadeccf79d25e7aec | Legacy phase snapshot; unique-work audit unresolved; preserve |
| work/phase-15-file-executor-snapshot | a80db2a469de4a4d609cb4ecd2b6dab0df5e5933 | 164 | 755 | 718b752e4705942cbad7fc8dadeccf79d25e7aec | Legacy phase snapshot; unique-work audit unresolved; preserve |
| work/phase-16-decision-entailment | c76f5cda16fdb9822c428b4f560edda8dcd9f81b | 155 | 755 | 718b752e4705942cbad7fc8dadeccf79d25e7aec | Legacy phase snapshot; unique-work audit unresolved; preserve |
| work/phase-17-product-interfaces | f3fe11000402a562faa3cd678d74cc2b64e342ab | 186 | 755 | 718b752e4705942cbad7fc8dadeccf79d25e7aec | Legacy phase snapshot; unique-work audit unresolved; preserve |
| work/phase-18-quality-security-release | 551aea66837cfa3d29aa54360fe0cadd610b3b0b | 173 | 755 | 718b752e4705942cbad7fc8dadeccf79d25e7aec | Legacy phase snapshot; unique-work audit unresolved; preserve |

## Open PRs at snapshot

- #226: feat/issue-33-principal-rbac-auth at ffc5e76cb392885fb02f6bd8370edc73ab7af3e2, base main. Active implementation; preserve.
- #227: docs/issue-207-aws-guard-qualification-runbook at ca166d70c6ba4d284f3c6a42aaa38bbb2d2f12e1, base main. Active implementation; preserve.

## Unique-work and deletion disposition

- All 19 work/phase refs and all 3 integration refs share the same old merge base and are 755 commits behind main. Their ahead commits are not yet proven patch-equivalent to main. The compare endpoint reports changed paths, not a complete patch-ID equivalence proof. Preserve all 22 refs.
- feat/issue-125-worker-event-monitor has nine changed paths in the current operational event-monitoring area. File-path overlap does not prove commit equivalence. Preserve it until its 25 ahead commits are audited.
- The previous snapshot's docs/remove-private-coordination-references ref is absent from the current exhaustive 26-ref inventory. This audit does not attribute its disappearance to any actor or claim that this run deleted it.
- Only #226 and #227 are current open PR heads; neither depends on a legacy branch.
- No branch is recommended for deletion by this snapshot. No branch was deleted, force-pushed, reset, renamed, or retargeted as part of this audit.
- Branch protection/ruleset state remains unknown.

The remaining acceptance work is a lossless patch/commit-equivalence audit for the 23 legacy refs (19 work, 3 integration, and feat/issue-125). Do not merge or delete those refs before that audit.

---

# Legacy branch inventory

Snapshot: 2026-11-29 UTC. Repository: `mojtaba-arvin/data-to-decision-copilot`.
Default branch: `main`. Default-branch head at audit time: `57fe0cdcb512abb8167548032390a8b849b93c3b`.

The connected GitHub branch search returned 39 refs. Each ref below was resolved through GitHub's commit endpoint to capture its current tip SHA. The branch-search integration does not expose protection metadata; only `main` is confirmed as the default branch. Protection/ruleset status for all refs is therefore `unknown`, not assumed unprotected.

There were four open PRs in the repository at audit time. Their exact head refs are all compliant with the new policy:
- [#97](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/97): `feat/issue-35-decision-plan-contract` at `27cbb322a2e950345cc0ab0f2fa65d6c72c124dd`, base `main`.
- [#98](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/98): `feat/issue-50-runtime-recovery-bundle` at `8fa15ed0d5efd8b9cff2b4eb34b20712907f1840`, base `main`.
- [#99](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/99): `fix/issue-50-interface-state-matrix` at `aa0a0e6b2fd276b29f116a6e42af5231903f1f11`, base `feat/issue-50-runtime-recovery-bundle` (stacked on PR #98; preserve this dependency).
- [#106](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/106): `perf/issue-105-ci-cost` at `ee6b7a91047633b6cf96a5ee56e205a2dbce7acc`, base `main`.

No bot-generated branch ref was present in the inventory. No existing branch or PR was renamed, deleted, or retargeted during this rollout.

## Complete branch inventory

| Branch | Current tip SHA | Classification / disposition |
|---|---|---|
| `chore/issue-95-commit-identity-policy` | `a5660e4e903d511072c09e8479668238bcfa53be` | Compliant name; preserve |
| `docs/correct-single-tenant-remote-access-boundary` | `a627bce945b737ad39329f1adbe52d1f47408814` | Legacy: missing Issue marker; preserve |
| `docs/issue-92-issue-title-contract` | `117d34a783f6e73d45050163f094264861ddbe9c` | Compliant name; preserve |
| `docs/operational-recovery-and-shutdown-design` | `5b505fcd94928ff9ecaca46c27606e0815911573` | Legacy: missing Issue marker; preserve |
| `docs/remove-private-coordination-references` | `52df898cde1dec74a0737b83bc748e26c07413a7` | Legacy: missing Issue marker; preserve |
| `feat/issue-35-decision-plan-contract` | `27cbb322a2e950345cc0ab0f2fa65d6c72c124dd` | Open PR #97 head; compliant; preserve |
| `feat/issue-50-runtime-recovery-bundle` | `8fa15ed0d5efd8b9cff2b4eb34b20712907f1840` | Open PR #98 head and PR #99 base; compliant; preserve |
| `feat/issue-50-supervised-shutdown-diagnostics` | `aa0a0e6b2fd276b29f116a6e42af5231903f1f11` | Compliant name; preserve |
| `feat/principal-rbac-single-tenant` | `fd5143a5d8278fa4d985d55ff9537cf78649ee5e` | Legacy: missing Issue marker; preserve |
| `feat/query-history-recovery-snapshot` | `77843b65fab52ef6e330d0fb1d304f095000b2cb` | Legacy: missing Issue marker; preserve |
| `fix/issue-50-interface-state-matrix` | `aa0a0e6b2fd276b29f116a6e42af5231903f1f11` | Open PR #99 head; compliant; preserve |
| `integration/complete` | `618bf0fa18846705160a8d4f03385ce861c4eedf` | Legacy prefix; preserve |
| `integration/phase-0-13` | `db8d2a4bbed8a9812febe02c72f7f624af1d002d` | Legacy prefix; preserve |
| `integration/phase-18-release` | `fe8a0773401ddf5b0fd6bf8fe4096a306e73c87e` | Legacy prefix; preserve |
| `main` | `57fe0cdcb512abb8167548032390a8b849b93c3b` | Default branch; only exception; preserve |
| `perf/ci-execution-optimization` | `857d6d53369f432ddeaab94b6beced4a608b83b6` | Legacy: missing Issue marker; preserve |
| `perf/issue-105-ci-cost` | `ee6b7a91047633b6cf96a5ee56e205a2dbce7acc` | Open PR #106 head; compliant; preserve |
| `test/paired-backup-concurrent-snapshot` | `b51511ce79aafa4bcc9288f0e8c54f322eb70f10` | Legacy: missing Issue marker; preserve |
| `test/paired-backup-publication-failures` | `b8adea5e377810637d749507640356b4235ca753` | Legacy: missing Issue marker; preserve |
| `test/paired-backup-wal-snapshot` | `166a8e72700a374defaee97e43df6c657a6bb16b` | Legacy: missing Issue marker; preserve |
| `work/phase-0-foundation` | `190a005fa0132f9dcf65100d81f8259db07898d0` | Legacy prefix; preserve |
| `work/phase-1-duckdb-schema` | `be31a48bf35ae37b22d83bd2a7f77c1279f7dcb7` | Legacy prefix; preserve |
| `work/phase-2-bounded-sources` | `f6aeca2d54357dc10285f896916739669cff1dd7` | Legacy prefix; preserve |
| `work/phase-3-file-sources` | `870cff1a0f818fe9cf4dc3f04a3525c1ae623e07` | Legacy prefix; preserve |
| `work/phase-4-bounded-sql-execution` | `2a98a8e5cdfbdca71d392155baa7f371f1ada867` | Legacy prefix; preserve |
| `work/phase-5-execution-evidence` | `6810d2b7e2a9ee6a49df95a5d319ef577ea12e91` | Legacy prefix; preserve |
| `work/phase-6-evidence-persistence` | `fdbbd021f4d061d6835a18c4c4059e27d4a065dd` | Legacy prefix; preserve |
| `work/phase-7-decision-traceability` | `3ffea8aff84bb6d5f2cda1bba76e55cc1b332583` | Legacy prefix; preserve |
| `work/phase-8-decision-trace-persistence` | `dc6ea483ab8a2a2967f18596dacfb9ada17756b4` | Legacy prefix; preserve |
| `work/phase-9-planner-runtime-policy` | `73920ec88f727b93fec5467db3ca56f1b5fb796d` | Legacy prefix; preserve |
| `work/phase-10-semantic-query-planning` | `b8b3f1841cbdffe27b4d1924c027dffaa2cf8b50` | Legacy prefix; preserve |
| `work/phase-11-model-backed-planner` | `a07eeb69972041b8a93d40491f2a1e4f955524e8` | Legacy prefix; preserve |
| `work/phase-12-model-planner-boundary` | `baa5c31f954ba3ddb816c7d09a1d1a3ee5e53bc3` | Legacy prefix; preserve |
| `work/phase-13-ollama-provider` | `b693c36fc32e07ebca903a8e47fbf2d3776e90af` | Legacy prefix; preserve |
| `work/phase-14-bilingual-semantic-planner` | `45bbb906523fe36fa70fb45d1f663015718e5043` | Legacy prefix; preserve |
| `work/phase-15-file-executor-snapshot` | `a80db2a469de4a4d609cb4ecd2b6dab0df5e5933` | Legacy prefix; preserve |
| `work/phase-16-decision-entailment` | `c76f5cda16fdb9822c428b4f560edda8dcd9f81b` | Legacy prefix; preserve |
| `work/phase-17-product-interfaces` | `f3fe11000402a562faa3cd678d74cc2b64e342ab` | Legacy prefix; preserve |
| `work/phase-18-quality-security-release` | `551aea66837cfa3d29aa54360fe0cadd610b3b0b` | Legacy prefix; preserve |

## Disposition

- Seven task branches plus `main` already match the contract; four of those task branches are current open PR heads.
- The remaining 31 refs are nonconforming legacy names. They remain untouched; some may represent historical or integration work and are not presumed disposable.
- All four open PR heads are already compliant. Preserve PR #99's stacked base on PR #98.
- Protection/ruleset status could not be verified through the available branch inventory interface. No protection settings were changed.
- This is a baseline snapshot; future refs and PRs must be checked against the live repository, not inferred from this static audit.

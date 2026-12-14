# Live branch inventory

Snapshot: 2026-12-14 UTC, after PR #394 merged.
Repository: mojtaba-arvin/data-to-decision-copilot.
Default branch: main.
Default-branch HEAD: 9131386bd153d720ea4bb7e46b09c2cca8fc01b2.
Branch inventory: 1 ref total (main only); GitHub REST `/branches?per_page=100` returned one item and no next page.
Open pull requests: 0; GitHub PR search for `is:open` returned no results.
Merged PR #394: `test(storage): gate releases on prior schema fixtures`; merge SHA `9131386bd153d720ea4bb7e46b09c2cca8fc01b2`.
PR #394 source ref: `work/issue-136-execution`; direct lookup of `refs/heads/work/issue-136-execution` returned authoritative 404 after merge.
Main CI: run [#49269038968](https://github.com/mojtaba-arvin/data-to-decision-copilot/actions/runs/49269038968), success on the exact main SHA.
Docker local-install smoke: run [#49269038951](https://github.com/mojtaba-arvin/data-to-decision-copilot/actions/runs/49269038951), success on the exact main SHA.
GHCR publication: run [#49269038842](https://github.com/mojtaba-arvin/data-to-decision-copilot/actions/runs/49269038842), success on the exact main SHA.
The v0.1.0 stable GitHub Release remains published; its immutable release fixtures are retained as release assets.

## Current disposition

| Ref | Exact head SHA | PR | Disposition | Evidence / result |
|---|---|---|---|---|
| `main` | `9131386bd153d720ea4bb7e46b09c2cca8fc01b2` | — | PRESERVE_DEFAULT | Default branch; no mutation performed. |
| `work/issue-136-execution` | `836ec51df21bedcb989617fa5039e7b20c5512ef` | #394 (merged) | DELETE / ABSENT | PR merged at the SHA above; exact source ref independently returned 404. Useful work is represented by merged PR #394, main history, CI runs, and the release compatibility workflow. |

## Inventory conclusion

There are no non-default branches and no open pull requests at this snapshot. No branch deletion was required in this reconciliation; the sole former task branch was already absent after PR #394 merged. The PR merge, source-ref absence, and evidence retention are recorded as separate facts. No protected default branch was rewritten and no required check was bypassed.

Branch listing and open-PR search were complete for the available GitHub responses. The main branch reports `protected: true`; the branch metadata also reports branch-protection enforcement disabled with no required status contexts, so required-check enforcement is not claimed.

---

# Live branch inventory

Snapshot: 2026-12-02 UTC, after PRs #226, #230, and #232 merged.
Repository: mojtaba-arvin/data-to-decision-copilot.
Default branch: main.
Default-branch HEAD at audit time: 6c671f13177f64354f7417a9129e3292650eb388.
Live branch search: 24 refs total (main + 23 non-main); pagination exhausted.
Open pull requests: 0.
Branch protection/ruleset metadata: unavailable through the branch inventory interface; status remains unknown.

The repeatable audit ran on main in GitHub Actions run #46859051252 (workflow: Branch patch-equivalence audit). Its artifact is branch-equivalence-audit, SHA-256 `6ffb40105266ae827e48e7053e41920cecf7ab6fb588a4cb03094c91d413e214`. The report records each branch's exact head, merge base, ahead/behind counts, issue association inferred from branch naming, exact patch-equivalence counts, unclassified commits, final-tree equality, and conservative disposition.

## Current complete non-main ref inventory

Ahead/behind counts are relative to the main HEAD above. Exact patch comparison is byte-for-byte over binary/full-index diffs (whitespace and file identity preserved). A branch ahead of main is marked safe only when every non-merge commit is exactly represented on main, there are no merge/empty/unclassified commits, and the final tree matches main. Branches already behind main with no commits ahead are redundant. All ambiguous or unique work is preserved.

| Branch | Head SHA | Ahead | Behind | Merge base | Issue | Exact patches / unique / unclassified | Tree matches main | Disposition |
|---|---|---:|---:|---|---:|---:|---|---|
| `feat/issue-125-worker-event-monitor` | `419085be8786481d3b849735eb98b3639403ddc3` | 25 | 450 | `5e283c43262354873c1ee3f47743ce81e976ccc1` | #125 (closed) | 4 / 21 / 0 | false | Preserve unique patches |
| `integration/complete` | `618bf0fa18846705160a8d4f03385ce861c4eedf` | 198 | 847 | `718b752e4705942cbad7fc8dadeccf79d25e7aec` | — | 1 / 196 / 1 | false | Preserve unresolved commits |
| `integration/phase-0-13` | `db8d2a4bbed8a9812febe02c72f7f624af1d002d` | 149 | 847 | `718b752e4705942cbad7fc8dadeccf79d25e7aec` | — | 0 / 148 / 1 | false | Preserve unresolved commits |
| `integration/phase-18-release` | `fe8a0773401ddf5b0fd6bf8fe4096a306e73c87e` | 161 | 847 | `718b752e4705942cbad7fc8dadeccf79d25e7aec` | — | 0 / 160 / 1 | false | Preserve unresolved commits |
| `work/phase-0-foundation` | `190a005fa0132f9dcf65100d81f8259db07898d0` | 18 | 847 | `718b752e4705942cbad7fc8dadeccf79d25e7aec` | — | 0 / 18 / 0 | false | Preserve unique patches |
| `work/phase-1-duckdb-schema` | `be31a48bf35ae37b22d83bd2a7f77c1279f7dcb7` | 28 | 847 | `718b752e4705942cbad7fc8dadeccf79d25e7aec` | — | 0 / 28 / 0 | false | Preserve unique patches |
| `work/phase-2-bounded-sources` | `f6aeca2d54357dc10285f896916739669cff1dd7` | 37 | 847 | `718b752e4705942cbad7fc8dadeccf79d25e7aec` | — | 0 / 37 / 0 | false | Preserve unique patches |
| `work/phase-3-file-sources` | `870cff1a0f818fe9cf4dc3f04a3525c1ae623e07` | 48 | 847 | `718b752e4705942cbad7fc8dadeccf79d25e7aec` | — | 0 / 48 / 0 | false | Preserve unique patches |
| `work/phase-4-bounded-sql-execution` | `2a98a8e5cdfbdca71d392155baa7f371f1ada867` | 62 | 847 | `718b752e4705942cbad7fc8dadeccf79d25e7aec` | — | 0 / 61 / 1 | false | Preserve unresolved commits |
| `work/phase-5-execution-evidence` | `6810d2b7e2a9ee6a49df95a5d319ef577ea12e91` | 68 | 847 | `718b752e4705942cbad7fc8dadeccf79d25e7aec` | — | 0 / 67 / 1 | false | Preserve unresolved commits |
| `work/phase-6-evidence-persistence` | `fdbbd021f4d061d6835a18c4c4059e27d4a065dd` | 87 | 847 | `718b752e4705942cbad7fc8dadeccf79d25e7aec` | — | 0 / 86 / 1 | false | Preserve unresolved commits |
| `work/phase-7-decision-traceability` | `3ffea8aff84bb6d5f2cda1bba76e55cc1b332583` | 96 | 847 | `718b752e4705942cbad7fc8dadeccf79d25e7aec` | — | 0 / 95 / 1 | false | Preserve unresolved commits |
| `work/phase-8-decision-trace-persistence` | `dc6ea483ab8a2a2967f18596dacfb9ada17756b4` | 103 | 847 | `718b752e4705942cbad7fc8dadeccf79d25e7aec` | — | 0 / 102 / 1 | false | Preserve unresolved commits |
| `work/phase-9-planner-runtime-policy` | `73920ec88f727b93fec5467db3ca56f1b5fb796d` | 114 | 847 | `718b752e4705942cbad7fc8dadeccf79d25e7aec` | — | 0 / 113 / 1 | false | Preserve unresolved commits |
| `work/phase-10-semantic-query-planning` | `b8b3f1841cbdffe27b4d1924c027dffaa2cf8b50` | 131 | 847 | `718b752e4705942cbad7fc8dadeccf79d25e7aec` | — | 0 / 130 / 1 | false | Preserve unresolved commits |
| `work/phase-11-model-backed-planner` | `a07eeb69972041b8a93d40491f2a1e4f955524e8` | 134 | 847 | `718b752e4705942cbad7fc8dadeccf79d25e7aec` | — | 0 / 133 / 1 | false | Preserve unresolved commits |
| `work/phase-12-model-planner-boundary` | `baa5c31f954ba3ddb816c7d09a1d1a3ee5e53bc3` | 140 | 847 | `718b752e4705942cbad7fc8dadeccf79d25e7aec` | — | 0 / 139 / 1 | false | Preserve unresolved commits |
| `work/phase-13-ollama-provider` | `b693c36fc32e07ebca903a8e47fbf2d3776e90af` | 147 | 847 | `718b752e4705942cbad7fc8dadeccf79d25e7aec` | — | 0 / 146 / 1 | false | Preserve unresolved commits |
| `work/phase-14-bilingual-semantic-planner` | `45bbb906523fe36fa70fb45d1f663015718e5043` | 155 | 847 | `718b752e4705942cbad7fc8dadeccf79d25e7aec` | — | 0 / 154 / 1 | false | Preserve unresolved commits |
| `work/phase-15-file-executor-snapshot` | `a80db2a469de4a4d609cb4ecd2b6dab0df5e5933` | 164 | 847 | `718b752e4705942cbad7fc8dadeccf79d25e7aec` | — | 0 / 163 / 1 | false | Preserve unresolved commits |
| `work/phase-16-decision-entailment` | `c76f5cda16fdb9822c428b4f560edda8dcd9f81b` | 155 | 847 | `718b752e4705942cbad7fc8dadeccf79d25e7aec` | — | 0 / 154 / 1 | false | Preserve unresolved commits |
| `work/phase-17-product-interfaces` | `f3fe11000402a562faa3cd678d74cc2b64e342ab` | 186 | 847 | `718b752e4705942cbad7fc8dadeccf79d25e7aec` | — | 0 / 184 / 2 | false | Preserve unresolved commits |
| `work/phase-18-quality-security-release` | `551aea66837cfa3d29aa54360fe0cadd610b3b0b` | 173 | 847 | `718b752e4705942cbad7fc8dadeccf79d25e7aec` | — | 0 / 172 / 1 | false | Preserve unresolved commits |

## Merged PRs and branch reconciliation

- PR #230 merged the AWS S3 qualification kit at `c57967c472da1e537f6fd2819438eca760faefef`; its task branch was automatically removed.
- PR #226 merged the staged single-tenant principal/RBAC increment at `8ede6f7cb9457aa6195f73037f80cfb24cb3d3ba`; its task branch was automatically removed.
- PR #232 merged the conservative exact-patch audit tool at `6c671f13177f64354f7417a9129e3292650eb388`; its task branch was automatically removed.
- The previously listed `docs/remove-private-coordination-references` ref is absent. This audit does not attribute its disappearance to any actor.
- Issue #125 is closed, but its remaining branch contains 21 exact unique patches and a divergent tree; preserve it.

## Unique-work and deletion disposition

- All 23 non-main refs have unique patches, unclassified commits, or both; every final tree differs from main.
- No branch has a merge commit in its unique branch-side history, but that does not make it safe: 22 branches contain unique or unclassified work, and the #125 branch contains 21 unique patches.
- Safe-to-delete branches: 0.
- Deletion commands: none. Do not delete, reset, rename, retarget, or force-push any of these 23 refs.
- Open PRs after the three merges: 0.
- Branch protection/ruleset state remains unknown.

The live audit is complete. All historical refs are preserved because the exact patch and final-tree checks found no redundant branch that is safe to delete. The automated workflow can be dispatched again after future branch changes; it never mutates refs.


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


---

# Live branch lifecycle reconciliation — 2026-12-11 (post-PR #352)

Repository: `mojtaba-arvin/data-to-decision-copilot`.
Default branch: `main`.
Default-branch HEAD at the start of this reconciliation: `9bf04b6a4362c7c2d82c99fb17725da96d790a81`.
Repository visibility: public.
Default branch protection: GitHub's branch inventory reports `main` as protected.
Complete live branch inventory: 1 ref (`main`); branch search page 1 returned one result and its continuation page returned zero results with no further cursor.
Open PR inventory: 0. The independent open-PR search returned no matches.
Current non-default branch count: 0.

## Exact ref read-back

The previous #225 ledger listed 24 terminal non-main refs: 23 historical/superseded work and integration refs plus `feat/tenant-resource-usage-report`, the closed PR #341 branch. Each exact `refs/heads/<name>` was looked up directly in the target repository. All 24 returned authoritative GitHub 404 / not-found responses:

- `work/phase-0-foundation`
- `work/phase-1-duckdb-schema`
- `work/phase-2-query-engine`
- `work/phase-3-query-planner`
- `work/phase-4-bounded-sql-execution`
- `work/phase-5-execution-evidence`
- `work/phase-6-evidence-persistence`
- `work/phase-7-decision-traceability`
- `work/phase-8-decision-trace-persistence`
- `work/phase-9-planner-runtime-policy`
- `work/phase-10-semantic-query-planning`
- `work/phase-11-model-backed-planner`
- `work/phase-12-model-planner-boundary`
- `work/phase-13-ollama-provider`
- `work/phase-14-bilingual-semantic-planner`
- `work/phase-15-file-executor-snapshot`
- `work/phase-16-decision-entailment`
- `work/phase-17-product-interfaces`
- `work/phase-18-quality-security-release`
- `integration/complete`
- `integration/phase-0-13`
- `integration/phase-18-release`
- `architecture/python-engine-core`
- `feat/tenant-resource-usage-report`

This records current authoritative absence, not an attribution of who deleted the refs or which mechanism executed the earlier queued requests. No missing ref is described as deleted by this reconciliation. The original closed PRs, prior exact-SHA ledger, and historical snapshots remain intact above.

## PR and successor evidence

- PR #352 merged as `9bf04b6a4362c7c2d82c99fb17725da96d790a81`; its source branch was automatically absent after merge.
- PR #341 was closed as superseded by #352. Its source branch `feat/tenant-resource-usage-report` is now authoritatively absent by exact-ref lookup.
- PR #352's exact head was `b760cfc9fb68d2e8c0a612c0afe10fd85deecdc6`. Its CI, Docker local-install smoke, Docker sandbox integration, and off-host archive integration all passed on that exact head. The Commit identity workflow had a startup failure and did not produce a job result; do not report that workflow as passing.
- The merged #352 implementation is the first read-only storage-usage slice of #337. Quota enforcement, admission control, runtime resource metrics, and measured sizing/benchmark evidence remain open; the branch merge does not close #337.

## Current validation state

At reconciliation time, main's CI and Docker local-install smoke passed on `9bf04b6a4362c7c2d82c99fb17725da96d790a81`. The Docker image publication job built and pushed the image and generated its SBOM, but the provenance attestation failed twice with an external Sigstore transparency-log HTTP 500. The failed job was explicitly rerun once; attempt 2 was queued/in progress at the last read-back. Do not treat image publication/attestation as successful until that attempt reaches a terminal success and the immutable digest/attestations are independently verified.

## Disposition

- `main`: PRESERVE; default and protected.
- All 24 previously listed non-main refs: absent by exact direct-ref read-back; no active PR depends on them.
- No non-default ref remains to merge, preserve, archive, or delete.
- No force-push, history rewrite, direct protected-main write, or required-check bypass was performed.

This section supersedes the earlier "current" branch counts in this file. Older sections are retained as historical audit records.

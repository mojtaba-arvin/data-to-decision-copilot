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

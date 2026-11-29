# Commit message audit — baseline

- Repository: `mojtaba-arvin/data-to-decision-copilot`
- Default branch: `main`
- Audited main HEAD: `a918ed68a35f91b507143f2d2b1867afb56eb661` (2026-11-29)
- Commit history coverage: all 105 commits returned by `GET /commits?sha=main&per_page=100`, pages 1–2 (page 2 returned 5; terminal page reached).
- PR title coverage: all 95 PRs returned by `GET /pulls?state=all&per_page=100&page=1` (terminal page; 95 total).
- Open PR commit coverage: all 76 commits across PRs #106 (2), #99 (24), #98 (16), and #97 (34); each PR commit endpoint returned fewer than 100 entries, so each was a complete single page.
- Other closed/unmerged topic-branch commits and the remaining non-default refs were not enumerated; this report does not claim an all-branches audit.

## Baseline results

| Scope | Inspected | Conforming | Nonconforming / exempt |
|---|---:|---:|---:|
| Main history, all commits | 105 | 67 | 31 nonconforming non-merge commits; 7 merge commits exempt by parent metadata |
| Open PR commit subjects | 76 | 76 | 0 |
| PR titles, all states | 95 | 30 | 65 (41 merged, 24 closed without merge) |
| Currently open PR titles | 4 | 4 | 0 |

The proposed contract is Conventional Commit syntax with the standard project types plus `style`, which is already used by recent mainline work. All 31 nonconforming mainline commits are historical and reachable from the protected default branch. The 65 nonconforming PR titles belong to closed historical PRs. None is rewritten or retitled by this rollout.

## Nonconforming mainline commits

These commits are already part of public `main` history. They are audit findings only; do not amend, rebase, cherry-pick, or otherwise rewrite them.

| SHA | Existing subject |
|---|---|
| [`e77439c82e8f`](https://github.com/mojtaba-arvin/data-to-decision-copilot/commit/e77439c82e8f7d99b15e693b418c704161b81b5e) | ops: drain REST requests and add redacted JSON logs (#62) |
| [`b1d8c03ee7a3`](https://github.com/mojtaba-arvin/data-to-decision-copilot/commit/b1d8c03ee7a3e038bdcd1b8a0b466c5b530824bb) | storage: restore complete journal archive chains (#60) |
| [`6c2c5289d1da`](https://github.com/mojtaba-arvin/data-to-decision-copilot/commit/6c2c5289d1daab5b6edae640a51fd2b62ee2a0ea) | ops: clean up partial service startup |
| [`d8919077622c`](https://github.com/mojtaba-arvin/data-to-decision-copilot/commit/d8919077622cc673d75f30eb48924d714496d41f) | ops: bound idle REST request socket I/O |
| [`fb281034e709`](https://github.com/mojtaba-arvin/data-to-decision-copilot/commit/fb281034e70936375c28b6e66523852fd1ab4448) | Test REST golden path through DecisionTrace replay |
| [`a77eb96d7019`](https://github.com/mojtaba-arvin/data-to-decision-copilot/commit/a77eb96d7019e17cb2e0eca2dd8d2f922222122c) | Sync archive manifest directory after publication |
| [`cc131fd8e12f`](https://github.com/mojtaba-arvin/data-to-decision-copilot/commit/cc131fd8e12fd02f72a46dbe7e4b4966746dbf3e) | Restore end-to-end demo query coverage |
| [`7afeb40a1131`](https://github.com/mojtaba-arvin/data-to-decision-copilot/commit/7afeb40a11318ace5e18819f21e9264e7bc85bf3) | Fix demo smoke test import ordering |
| [`a4a87d87c3f2`](https://github.com/mojtaba-arvin/data-to-decision-copilot/commit/a4a87d87c3f2d557e0180387abcd5f9a23553e80) | Verify demo catalog through the evidence query path |
| [`21496efa2870`](https://github.com/mojtaba-arvin/data-to-decision-copilot/commit/21496efa2870339ebfcb11e121c9729bea7e94d3) | Add safe first-run demo catalog workflow |
| [`d1222fe86404`](https://github.com/mojtaba-arvin/data-to-decision-copilot/commit/d1222fe86404df68b9b351110bfb7cdbbc621f79) | Add lightweight dependency readiness endpoint |
| [`14b4faf43363`](https://github.com/mojtaba-arvin/data-to-decision-copilot/commit/14b4faf433634ff2eb3badc5f5f457672dd41a53) | Add single-tenant operational release gate |
| [`89911a3ec82b`](https://github.com/mojtaba-arvin/data-to-decision-copilot/commit/89911a3ec82bcf4037b973a26d8697faa70f90bc) | Add trusted checkpoint-aware journal append |
| [`dedebad4068c`](https://github.com/mojtaba-arvin/data-to-decision-copilot/commit/dedebad4068c49a503506cb0f0fa3527b950d36d) | Add checkpoint-aware journal segment verification |
| [`69013adf0dfa`](https://github.com/mojtaba-arvin/data-to-decision-copilot/commit/69013adf0dfa3e48e0089b02ea7d51808fbb6e79) | Add checkpoint-aware archive segment chain verifier |
| [`d10af41671dc`](https://github.com/mojtaba-arvin/data-to-decision-copilot/commit/d10af41671dc6dbc4d35227cd2467040b602bb95) | Document supervised DuckDB worker deployment boundary (#47) |
| [`fda2cf49c9f4`](https://github.com/mojtaba-arvin/data-to-decision-copilot/commit/fda2cf49c9f4d2eb264e1faaf7484595b88a99b0) | Wire supervised DuckDB execution into runtime |
| [`a01e9a688989`](https://github.com/mojtaba-arvin/data-to-decision-copilot/commit/a01e9a6889899c57c16e26fc71a0efab65ab1126) | Add supervised DuckDB worker isolation |
| [`7ce6ca32c01d`](https://github.com/mojtaba-arvin/data-to-decision-copilot/commit/7ce6ca32c01d877cd6ce07939a1134317da02fc3) | Make verified journal backup publication crash-durable |
| [`55119d2d820f`](https://github.com/mojtaba-arvin/data-to-decision-copilot/commit/55119d2d820f1d515753af94164e9aa0dac02c2d) | storage: add verified no-overwrite snapshot restore |
| [`abf81a25413a`](https://github.com/mojtaba-arvin/data-to-decision-copilot/commit/abf81a25413a537e643bdc3e663eb76ba84af975) | storage: add verifiable manifests for journal snapshots |
| [`7fc12087b18c`](https://github.com/mojtaba-arvin/data-to-decision-copilot/commit/7fc12087b18c162e2f5996cefcca748dd0204147) | quality: add bilingual semantic verification evaluation harness |
| [`d57f19d82d2c`](https://github.com/mojtaba-arvin/data-to-decision-copilot/commit/d57f19d82d2cc94ed4fccc5c63a5ab31a21edbb0) | quality: strengthen bilingual evidence grounding |
| [`a8096a7e2072`](https://github.com/mojtaba-arvin/data-to-decision-copilot/commit/a8096a7e2072d23266a7699df5bf4dc40bf4c4af) | Product: add policy-gated human-authored decision workflow |
| [`8d9b1c9c6217`](https://github.com/mojtaba-arvin/data-to-decision-copilot/commit/8d9b1c9c6217f0920e53cefdbaa8136d453100d1) | CI: run the real Ollama smoke on a dedicated branch (#27) |
| [`9d767cf4b20b`](https://github.com/mojtaba-arvin/data-to-decision-copilot/commit/9d767cf4b20bf04c8cd652a7c15eacaf2f4b629f) | Product: expose verified DecisionTrace history and detail (#29) |
| [`e862d21417ac`](https://github.com/mojtaba-arvin/data-to-decision-copilot/commit/e862d21417ac39c71979d705f6f4786f3e9a1f03) | data: add verified backups for append-only journals (#28) |
| [`0cdcfbdca815`](https://github.com/mojtaba-arvin/data-to-decision-copilot/commit/0cdcfbdca815a8bc9f89b7c04c13dd10736da1c2) | Security: authenticated TLS mode for remote REST (#25) |
| [`3bd160cb4a65`](https://github.com/mojtaba-arvin/data-to-decision-copilot/commit/3bd160cb4a654bbca2ad438c523e197a398ec44f) | bench: add resource and evidence journal growth metrics (#24) |
| [`7af67c4a153b`](https://github.com/mojtaba-arvin/data-to-decision-copilot/commit/7af67c4a153bd09a193b8497ac5d7572353a86c6) | Integration: complete Data-to-Decision Copilot phases 0–18 (#22) |
| [`718b752e4705`](https://github.com/mojtaba-arvin/data-to-decision-copilot/commit/718b752e4705942cbad7fc8dadeccf79d25e7aec) | Initial commit |

## Nonconforming historical PR titles

All entries below are closed. Merged PR titles are immutable historical records; closed-unmerged PR titles are also left untouched because these PRs are no longer active and retitling them provides no prospective enforcement benefit.

| PR | State | Existing title |
|---:|---|---|
| [#82](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/82) | merged | Update operational release checklist with verified gates |
| [#81](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/81) | merged | Include configured Ollama model in readiness checks |
| [#80](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/80) | merged | Validate REST startup settings before opening databases |
| [#79](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/79) | closed, not merged | Include configured Ollama model in readiness checks |
| [#78](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/78) | merged | Make query-history pruning an explicit operator choice |
| [#77](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/77) | merged | Add Persian RTL browser UI and end-to-end browser checks |
| [#76](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/76) | merged | Emit shutdown drain warnings before joining request handlers |
| [#75](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/75) | merged | Expose actionable REST timeout, worker, and storage failures |
| [#74](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/74) | merged | Document post-publication restore fsync uncertainty |
| [#73](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/73) | merged | Quote schema-derived identifiers for common catalog paths |
| [#72](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/72) | merged | Verify offline wheelhouse installation in CI |
| [#71](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/71) | merged | Inject failures across journal restore publication |
| [#62](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/62) | merged | ops: drain REST requests and emit redacted JSON logs |
| [#60](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/60) | merged | Restore complete journal archive chains into a fresh database |
| [#59](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/59) | merged | Clean up resources after partial service startup failure |
| [#58](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/58) | merged | Bound idle REST request socket I/O |
| [#57](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/57) | merged | Exercise REST golden path on the shipped demo catalog |
| [#56](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/56) | merged | Test REST golden path through DecisionTrace replay |
| [#55](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/55) | merged | Make archive manifest publication directory-durable |
| [#54](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/54) | merged | Verify the demo catalog through the evidence query path |
| [#53](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/53) | merged | Add a safe first-run demo catalog workflow |
| [#52](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/52) | merged | Add dependency readiness endpoint |
| [#51](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/51) | merged | Add single-tenant operational release gate |
| [#49](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/49) | merged | Add checkpoint-aware journal append metadata |
| [#48](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/48) | merged | Verify non-genesis Evidence and DecisionTrace segments |
| [#47](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/47) | merged | Document supervised DuckDB worker deployment boundary |
| [#46](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/46) | merged | Add checkpoint-aware archive segment chain verifier |
| [#45](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/45) | closed, not merged | Add cross-segment journal continuity verifier |
| [#44](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/44) | merged | Wire supervised DuckDB execution into the application runtime |
| [#43](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/43) | merged | Add a supervised process boundary for DuckDB query execution |
| [#42](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/42) | merged | Make verified journal backup publication crash-durable |
| [#41](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/41) | merged | storage: add verified no-overwrite snapshot restore |
| [#40](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/40) | merged | storage: add verifiable manifests for journal snapshots |
| [#39](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/39) | merged | quality: add bilingual semantic verification evaluation harness |
| [#36](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/36) | merged | quality: strengthen bilingual evidence grounding and correct product boundaries |
| [#30](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/30) | merged | Product: add policy-gated human-authored decision workflow |
| [#29](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/29) | merged | Product: expose verified DecisionTrace history and detail |
| [#28](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/28) | merged | Data integrity: verified atomic backups for append-only journals |
| [#27](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/27) | merged | CI: run the real Ollama smoke on a dedicated branch |
| [#26](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/26) | closed, not merged | Data integrity: verified atomic backups for append-only journals |
| [#25](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/25) | merged | Security: authenticated TLS mode for remote REST |
| [#24](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/24) | merged | Benchmark peak RSS and evidence journal growth |
| [#23](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/23) | merged | Benchmark peak RSS and evidence journal growth |
| [#22](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/22) | merged | Integration: complete Data-to-Decision Copilot phases 0–18 |
| [#21](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/21) | closed, not merged | Phase 18: benchmark, security, offline deployment, and release |
| [#20](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/20) | closed, not merged | Integration: phases 0–13 core, data, evidence, planner, and Ollama |
| [#19](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/19) | closed, not merged | Phase 18: Benchmark, Security, Dependency Audit, and Release Gates |
| [#18](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/18) | closed, not merged | Phase 17: REST API, CLI, MCP Server, and Local UI |
| [#17](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/17) | closed, not merged | Phase 16: Evidence Entailment and Decision Confidence Calibration |
| [#16](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/16) | closed, not merged | Phase 15: CSV and Parquet Query Execution with Schema Drift Guard |
| [#15](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/15) | closed, not merged | Phase 14: Bilingual Persian and English Semantic Planner |
| [#14](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/14) | closed, not merged | Phase 13: Local Ollama Structured-Plan Provider |
| [#13](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/13) | closed, not merged | Phase 12: Strict Model-to-QueryPlan Boundary |
| [#12](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/12) | closed, not merged | Phase 11: Constrained Semantic Planning & Decision Integration |
| [#11](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/11) | closed, not merged | Phase 10: Semantic Query Planning & Bounded Execution |
| [#10](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/10) | closed, not merged | Phase 9: Planner Runtime & Policy Enforcement |
| [#9](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/9) | closed, not merged | Phase 8: persist and verify historical decision traces |
| [#8](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/8) | closed, not merged | Phase 7: trace decisions to immutable execution evidence |
| [#7](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/7) | closed, not merged | Phase 6: persist and verify immutable execution evidence |
| [#6](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/6) | closed, not merged | Phase 5: add immutable execution-derived evidence |
| [#5](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/5) | closed, not merged | Phase 4: add bounded read-only SQL execution |
| [#4](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/4) | closed, not merged | Phase 3: add bounded CSV and Parquet file sources |
| [#3](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/3) | closed, not merged | Phase 2: add bounded, source-neutral schema discovery |
| [#2](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/2) | closed, not merged | Phase 1: add read-only DuckDB schema discovery |
| [#1](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/1) | closed, not merged | Phase 0: establish typed core contracts and SQL safety boundary |

## Controls found before rollout

| Control | Baseline |
|---|---|
| Canonical commit-message policy | Missing |
| Commit subject validator | Missing; existing `scripts/check_commit_identity.py` validates attribution only |
| Validator tests | Missing for message syntax |
| Local `commit-msg` hook | Missing; no `.pre-commit-config.yaml` |
| PR title validation | Missing |
| Every-commit PR message validation | Missing for message syntax; identity workflow separately enumerates all commits |
| Aggregate governance status | Missing |
| Required branch-protection check | Not configured in the readable active ruleset; branch-protection endpoint returned HTTP 403 |

## Safe recommendations

- Apply the new message contract prospectively; do not rewrite any listed mainline commit.
- Leave the 65 closed historical PR titles unchanged.
- The four open PRs currently have conforming titles and all 76 commit subjects conform; no history rewrite is needed.
- Use the `style` type for formatting-only changes. Put operational/security/storage domains in scopes, e.g. `chore(ops)`, `fix(security)`, and `feat(storage)`.
- Require the aggregate `Commit governance` check in the active `Protect main` ruleset before describing merge-time policy enforcement as mandatory.

## Limitations

This audit covers default-branch history, every PR title in the repository's first/terminal PR page, and all commits in the four currently open PRs. It does not enumerate commits on closed-unmerged branches or every one of the 40 repository refs. Historical commit/PR title counts are therefore complete only for the stated scope.

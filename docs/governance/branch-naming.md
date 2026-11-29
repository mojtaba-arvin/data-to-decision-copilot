# Branch naming policy

## Canonical contract

This document and `scripts/validate_branch_name.py` define the repository's sole human-authored branch naming policy.

```regex
^(main|(feat|fix|test|docs|refactor|perf|ci|build|chore|audit|quality)/issue-[0-9]+-[a-z0-9]+(-[a-z0-9]+)*)$
```

The only exception is the exact branch name `main`, which is the repository's default branch. The allowed task prefixes are exactly:

`feat`, `fix`, `test`, `docs`, `refactor`, `perf`, `ci`, `build`, `chore`, `audit`, and `quality`.

Examples:

- `feat/issue-123-add-audio-ingestion`
- `fix/issue-124-handle-empty-transcript`
- `docs/issue-125-update-contributor-guide`
- `chore/issue-126-refresh-ci-cache`

Names such as `agent/*`, `work/*`, `integration/*`, `master`, `develop`, `release/*`, and `hotfix/*` are not valid for new human-authored branches.

## Issue and slug requirements

Create or reuse a real, relevant, open GitHub Issue in this repository before creating a task branch. Use its exact numeric issue number in `issue-<number>`. The remaining slug must be descriptive lowercase ASCII kebab-case. Do not encode agent, session, command, date, phase, or opaque run identifiers in the branch name.

## Local validation

Run the same dependency-free validator before pushing:

```bash
python3 scripts/validate_branch_name.py chore/issue-126-refresh-ci-cache
python3 scripts/validate_branch_name.py --self-test
uv run pytest tests/test_branch_name.py -q
```

The validator uses a full-string match. It rejects missing Issue numbers/slugs, unsupported prefixes, uppercase, underscores, whitespace, malformed separators, extra path segments, newlines, and bot-generated names.

## CI enforcement boundary

The `Commit identity` `pull_request_target` workflow validates the actual PR head ref using the validator from the trusted base branch. During the initial rollout only, because the base branch does not yet contain the validator, that workflow uses an equivalent inline bootstrap check; after this PR merges, subsequent runs use the trusted checked-in validator. The normal CI Quality job discovers and runs the validator's pytest coverage.

This is PR-time validation after a branch already exists. It is not a GitHub ref-creation hook and does not prevent arbitrary refs from being created outside the PR workflow. Do not describe it as pre-creation enforcement. The validator itself has no bot exception. The 39-branch baseline inventory contained no GitHub-generated bot refs, so no CI bot exemption is configured.

## Legacy transition

The baseline audit is in [branch-naming-legacy-audit.md](branch-naming-legacy-audit.md). Existing nonconforming refs are inventoried and preserved. They are grandfathered only as historical artifacts, not valid names for new branches. Existing open PR heads are not renamed, recreated, retargeted, or deleted by this rollout. Any future migration must first preserve the exact commits and PR metadata/review history and be handled as a separate explicitly scoped operation.

Default branch was verified as `main`; no default-branch migration is needed. The available branch inventory does not expose protection/ruleset status, so protection status is recorded as unknown rather than inferred.

## Ownership and changes

The validator is the executable source of truth and this document is the human-readable contract. Any future policy change must update the validator, its positive/negative tests, this document, the trusted PR workflow, and contributor/agent guidance in one reviewed PR. Do not add target-specific prefixes or exceptions.

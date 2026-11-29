# Contributing

## Before creating a branch

1. Find or create a real, relevant GitHub Issue in this repository.
2. Create the task branch from the intended base using the Issue number.
3. Validate the name before pushing.

The only accepted human-authored format is:

```text
<type>/issue-<number>-<lowercase-kebab-case-slug>
```

Allowed types: `feat`, `fix`, `test`, `docs`, `refactor`, `perf`, `ci`, `build`, `chore`, `audit`, `quality`. The only exception is the default branch named exactly `main`.

Examples:

- `feat/issue-123-add-audio-ingestion`
- `fix/issue-124-handle-empty-transcript`
- `docs/issue-125-update-contributor-guide`

Run:

```bash
python3 scripts/validate_branch_name.py <branch-name>
python3 scripts/validate_branch_name.py --self-test
uv run pytest tests/test_branch_name.py -q
```

Do not use agent, bot, session, command, date, or phase identifiers in branch names. Do not introduce additional prefixes or exceptions. The canonical regex, CI boundary, and legacy transition are documented in [Branch naming policy](docs/governance/branch-naming.md).

## Changes and pull requests

- Keep each PR scoped to its Issue and preserve unrelated work.
- Do not force-push, reset, or rewrite existing contributor history.
- Use the [canonical commit message policy](docs/governance/commit-message-policy.md) for every commit subject and PR title. Install the local `commit-msg` hook with `uvx pre-commit install --hook-type commit-msg`.
- Include a concise summary, tests/CI evidence, and relevant security/data-integrity boundaries.
- Disclose maintainer-directed AI assistance in the PR description and follow [COMMIT_IDENTITY.md](COMMIT_IDENTITY.md).
- Never claim independent review, passing CI, merge, or release without exact evidence.

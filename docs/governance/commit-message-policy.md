# Commit message policy

This document is the canonical human-readable contract for commit subjects and pull-request titles. `scripts/check_commit_message.py` is its executable validator. Commit-message policy is separate from the author/committer identity requirements in [COMMIT_IDENTITY.md](../../COMMIT_IDENTITY.md).

## Header format

Use:

```text
type(scope)!: lowercase imperative summary
```

- `type` is one of: `feat`, `fix`, `docs`, `refactor`, `test`, `build`, `ci`, `chore`, `perf`, `revert`, or `style`.
- `scope` is optional. When present, it is lowercase kebab-case and names the affected domain (for example `api`, `planner`, `storage`, `ui`, `governance`, or `release`).
- `!` is optional and marks a breaking change.
- Separate the header from the summary with exactly colon + one space.
- The summary starts with a lowercase ASCII letter, is non-empty, has no leading/trailing whitespace, and does not end in a period.
- The complete subject is at most 100 characters.
- Prefer an imperative summary. The validator checks deterministic syntax; it does not pretend to infer English imperative mood.
- Acronyms in the remainder of a summary may retain their conventional uppercase spelling.

Examples:

```text
feat: add evidence export
fix(query): reject empty SQL
docs(governance): define commit message policy
style(tests): sort REST state test imports
feat(api)!: require signed evidence

feat(api)!: require signed evidence

Explain the compatibility change.

BREAKING CHANGE: clients must provide a signed evidence identifier
```

Use the standard types above rather than inventing new type names such as `ops`, `storage`, `quality`, `product`, `security`, `data`, `bench`, or `integration`. Put the domain in the scope, for example `fix(security): ...`, `chore(ops): ...`, or `feat(storage): ...`. This is a commit-message contract; the separate GitHub Issue title contract in `AGENTS.md` remains authoritative for Issue titles.

## Bodies and breaking changes

A body is optional. Separate it from the subject with one blank line. Use the body to explain context, rationale, constraints, and verification; do not put implementation status or agent identity in the subject.

A `BREAKING CHANGE: description` footer is optional for ordinary commits. If the header contains `!`, a non-empty `BREAKING CHANGE:` footer is mandatory. Put the footer in the footer section after a blank line. The validator checks the marker and non-empty description; maintainers remain responsible for accurately describing the compatibility impact.

For a breaking PR title, put the matching non-empty footer in the PR body. This ensures a squash-generated commit message can retain the required explanation.

## Pull requests and merge commits

Every PR title must satisfy the same header and subject rules because it is the public summary and may become the final commit subject when squash merging. The trusted PR governance workflow validates the title and every commit in the PR, fetching all commit pages.

Git merge commits have more than one parent and are excluded from the Conventional Commit subject grammar because their message is integration metadata rather than a single change summary. The PR title and all non-merge commits remain validated. The local hook detects an in-progress merge and leaves its merge message alone. Revert commits use the `revert` type.

This repository currently allows merge, squash, and rebase merge methods. Do not assume one method is universal; PR titles are checked regardless of the selected method.

## Local validation

Run the dependency-free validator directly:

```bash
python3 scripts/check_commit_message.py --message "feat(api): add evidence export"
python3 scripts/check_commit_message.py --self-test
```

Install the local `commit-msg` hook with pre-commit:

```bash
uvx pre-commit install --hook-type commit-msg
```

The repository's `.pre-commit-config.yaml` runs the validator against the proposed commit-message file. Re-run the install command after cloning or when the hook configuration changes. The hook is a local convenience and can be bypassed with `git -c core.hooksPath=/dev/null commit`, `--no-verify`, or by not installing it; CI is the merge-time control.

## CI enforcement

The existing `Commit identity` workflow uses `pull_request_target` with read-only `contents` and `pull-requests` permissions. It checks out the trusted PR base revision, never the untrusted PR head, and invokes the validator from that trusted revision. It validates:
- the PR title (and the PR body when a breaking marker requires its footer);
- every PR commit subject and any breaking-change footer;
- all commit pages, not only the first 100;
- merge commits separately using GitHub's parent metadata.

The existing `Commit identity` validator remains separate and unchanged. The new `Commit governance` aggregate job in that workflow fails if either identity or message validation fails.

A workflow check is not automatically a required merge check. GitHub's active `Protect main` ruleset must explicitly require the `Commit governance` check for merge-time enforcement. The ruleset currently has only deletion and non-fast-forward protections; its required-status-check list is absent. The branch-protection endpoint was not readable by the available integration (HTTP 403). Do not describe this policy as fully merge-enforced until an authorized maintainer adds and verifies the required check in GitHub settings.

## Legacy history and rollout

The initial audit is recorded in [commit-message-legacy-audit.md](commit-message-legacy-audit.md). Historical messages and PR titles are not rewritten, including messages on merged commits, closed PRs, shared branches, and release history. The validator applies prospectively to new PRs and commits after the governance workflow is merged. Existing open PRs were audited and currently conform; do not mass-rewrite them.

When correcting a message on an exclusively owned, unmerged branch, coordinate the change and preserve the code tree and author attribution. Never rewrite another contributor's commits, shared/open-PR history, protected/default branch history, merged commits, or tags. If a safe rewrite is unavailable, report the finding and use a corrected message for future work.

## Change control

Any change to this contract must update this document, validator, positive/negative tests, pre-commit hook, trusted workflow, and contributor/agent guidance in one reviewed PR. Keep the validator deterministic and dependency-free.

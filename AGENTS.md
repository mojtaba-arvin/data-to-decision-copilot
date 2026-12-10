# Agent Instructions

These instructions apply to automated agents and contributors working in this repository. Read the relevant architecture, security, and contribution documents before changing behavior. Work only on a clearly scoped GitHub Issue and preserve existing repository policies.

## GitHub Issue title convention

Every Issue title must use `<type>(<scope>): <short, clear description>`. Use one lowercase Conventional Commit type: `feat`, `fix`, `docs`, `refactor`, `test`, `build`, `ci`, `chore`, `perf`, or `revert`. Scope must be concise lowercase kebab-case and identify the affected domain/component. Keep priority, milestone, epic/feature IDs, command IDs, phase numbers, agent/worker/supervisor identity, dates, and run metadata in labels, milestones, or the Issue body—not the title. Do not use bracketed prefixes, standalone priority codes, `Recover:`, or agent/worker/supervisor identity prefixes. Use `chore(roadmap): ...` for milestone bookkeeping and `chore(supervisor): ...` for run ledgers. Preserve all Issue metadata and relationships when renaming; change only the title.

The complete shared contract defines allowed types, scope and description guidance, examples, rename safety, and supervisor validation responsibilities: [shared canonical Issue title contract](https://github.com/mojtaba-arvin/commands/blob/main/_shared/issue-title-contract.md). This repository retains this local summary so contributors can work from repository guidance; keep it consistent with the shared contract.

## Branch naming policy

Before creating a human-authored task branch, create or reuse a real, relevant Issue in this repository. Use exactly:

```regex
^(main|(feat|fix|test|docs|refactor|perf|ci|build|chore|audit|quality)/issue-[0-9]+-[a-z0-9]+(-[a-z0-9]+)*)$
```

`main` is the only exception and must remain the default branch. Task branches must use one of the eleven listed prefixes, the real Issue number, and a descriptive lowercase ASCII kebab-case slug. Do not use `agent/`, `work/`, `integration/`, `release/`, `hotfix/`, or agent/session/command/date/phase identifiers in new branch names. Validate before pushing:

```bash
python3 scripts/validate_branch_name.py chore/issue-123-descriptive-slug
python3 scripts/validate_branch_name.py --self-test
```

The validator and [canonical policy](docs/governance/branch-naming.md) are authoritative. CI validates PR head names after branch creation; it is not a ref-creation hook. Preserve legacy refs and open PR heads unless a separate lossless migration is explicitly authorized. See the [baseline legacy audit](docs/governance/branch-naming-legacy-audit.md).

## Commit identity and attribution

Read `COMMIT_IDENTITY.md` before creating, amending, or reviewing commits. Maintainer-directed AI-assisted work must use the verified maintainer author identity; preserve real human contributor identities; do not use AI/bot authors or bot co-author trailers. Follow the documented, narrowly approved genuine-automation exception. Do not rewrite historical commits. Repository-specific Git, workflow, review, and merge restrictions in this file remain authoritative.

## Commit messages

Follow the canonical [commit message policy](docs/governance/commit-message-policy.md) for every new commit subject and PR title. Run `python3 scripts/check_commit_message.py --self-test` when changing the validator. Install the local `commit-msg` hook with `uvx pre-commit install --hook-type commit-msg`. The trusted Commit identity workflow's Commit governance gate validates the PR title and every PR commit; historical messages are documented in [the baseline audit](docs/governance/commit-message-legacy-audit.md) and must not be rewritten. Commit-message syntax is separate from the author/committer identity policy above.

## Evidence-gated PR review and merge

The implementer may perform and document a complete self-review and merge their own PR when all required status checks pass on the exact head SHA, targeted and relevant regression tests pass, the complete diff and security/data-integrity implications are recorded, material review threads are resolved, and the branch is up to date and mergeable. A formal GitHub approval from the PR author is not possible and is not required by repository policy; never fabricate an approval or describe self-review as independent peer review. Independent specialist review may be requested for high-risk changes but is not a universal merge gate. Never bypass branch protection, rulesets, required checks, or merge queues. Merge does not imply feature acceptance, release readiness, multi-tenant safety, or external deployment acceptance.

## Shared Engineering Baseline v1

This repository pins the public Engineering Baseline v1 under `.github/policies/engineering/v1/`, with its source commit and Git blob fingerprints recorded in `.github/policies/engineering/manifest.json`. Read `STANDARD.md` for non-trivial engineering changes.

This is a minimum engineering contract, not a replacement for this repository's `AGENTS.md`, `CONTRIBUTING.md`, `SECURITY.md`, architecture decisions, branch/commit policies, CI, or product-specific trust boundaries. Preserve stronger controls for read-only execution, tenant isolation, identity/authorization, browser/MCP integration, privacy, retention, and recovery. Dataset readiness is disabled and advisory; it is never a product merge gate or commercial data-use authorization.

<!-- github-repository-bootstrap:skill-catalog:start -->
## Bootstrap Agent Skills

The public Bootstrap Agent Skills catalog is at `.agents/skills/README.md`. Load only Skills whose explicit triggers match the current task. This catalog is additive guidance: repository-local instructions, security requirements, privacy rules, and stronger governance always take precedence. Shared Bootstrap updates arrive through reviewed pull requests; never overwrite local customizations.

GitHub operation routing is documented in `.github/agent-capabilities.md`. Keep the complete Gateway routing contract there rather than duplicating it in this file.
<!-- github-repository-bootstrap:skill-catalog:end -->

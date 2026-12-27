---
name: branch-naming
description: Choose and validate the exact issue-linked branch name before creating or pushing a human-authored task branch. Use whenever a task requires a new branch, a branch claim, a recovery branch, or a branch-name correction.
---

# Branch Naming

## Trigger and non-trigger

Trigger: invoke this Skill before any human-authored branch/ref creation, branch claim, or branch-name correction. Do not invoke it for read-only branch inventory or work that does not create a ref.

## Mission

Choose one canonical branch name before any branch/ref creation operation. This Skill is portable across repositories; it does not impose Bootstrap's own no-slug pattern on consumers.

The target repository's AGENTS.md, branch-lifecycle Skill, most-specific branch naming policy, and executable local validator are authoritative. For this Bootstrap repository only, docs/branch-naming-policy.md and scripts/check_branch_name.py define the no-slug policy.

## Required procedure

1. Read the target repository's AGENTS.md, branch-lifecycle Skill, docs/branch-naming-policy.md, and any more-specific local governance document.
2. Identify the real, relevant, open Issue in this repository. Never invent an Issue number or use a PR number.
3. Derive the branch type from the Conventional Commit type in the Issue title. Keep that type fixed after the first claim.
4. Determine the exact branch form from the target repository's policy. In a consumer repository, scripts/validate_branch_name.py::is_valid_branch_name(name) -> bool is authoritative; otherwise scripts/policy.py::validate_branch(name) -> list[str] is supported, with an empty list meaning accepted. Do not replace consumer policy with Bootstrap's no-slug pattern.
5. If a consumer-specific branch policy document exists but neither supported executable validator is present, stop before creating a ref. Record the policy/validator mismatch; do not guess a pattern or use Bootstrap's fallback.
6. Before creating a ref, inspect the exact proposed ref and open PR heads for the same head/base pair. If it already exists, resume that exact branch/PR; do not create an alternative.
7. A recovery ref is allowed only when the target repository's policy permits it, the primary branch is genuinely unrecoverable, and complete branch/PR inventory establishes the smallest unused recovery number. Do not use recovery naming to avoid a conflict or failing CI.
8. On a host with a supported pre-tool hook, let the hook inspect the actual create-branch tool arguments. If denied, do not repeat the same request and do not try a different transport to bypass the hook. Correct the name using the target policy and retry.
9. On a host without a supported pre-tool hook, apply the same target policy before invoking the GitHub connector/API. Do not claim that a hook or local script ran if the host does not provide that execution surface. A valid name does not need Gateway mediation.
10. Only after the exact name is selected and checked, create the branch from the exact current default-branch SHA according to the branch lifecycle contract.

## Canonical forms

### Bootstrap repository default only

- Primary: <type>/issue-N
- Recovery: <same-type>/issue-N-recovery-K
- Default branch: main

Allowed Bootstrap types: feat, fix, test, docs, refactor, perf, ci, build, chore, audit, and quality. Bootstrap deliberately prohibits descriptive slugs.

### Consumer repositories

Do not copy the Bootstrap forms above unless the consumer has explicitly adopted them. Follow the consumer's own policy and executable validator. A consumer validator may expose is_valid_branch_name(name: str) -> bool in scripts/validate_branch_name.py, or validate_branch(name: str) -> list[str] in scripts/policy.py (empty list means accepted).

## Hook behavior

The installed host adapters call scripts/agent_branch_name_hook.py, which resolves policy through scripts/branch_name_policy.py. The resolver uses scripts/validate_branch_name.py first, then scripts/policy.py::validate_branch. If a consumer policy document exists without either executable validator, or the validator cannot be loaded or returns an invalid result type, the hook fails closed and blocks the branch operation.

Only when no consumer-specific policy or validator exists does the resolver fall back to Bootstrap's scripts/check_branch_name.py. The create-event and pull-request detector use the same resolver and are strictly read-only. They report the exact ref and observed SHA for a rejected branch; they never delete a ref. Any deletion must use Gateway GH-005 after verifying the exact SHA and confirming the ref is neither default nor protected. Never issue a direct REST DELETE for branch cleanup.

These are host controls, not universal GitHub-side rules. They apply only on hosts that load and execute the corresponding repository hook configuration. The post-create workflow remains a last-resort detector for bypass paths, not the primary enforcement mechanism.

## Consumer customization

Do not edit this Bootstrap-managed Skill in a consuming repository. Keep repository-specific rules in the consumer's own governance document and executable validator. An optional agent-customizations/skills/branch-naming.md extension may add local instructions, but it must not weaken or contradict the target repository's validator.

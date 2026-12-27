# Agent branch-name enforcement

## Purpose

The branch naming policy must be applied before an agent asks GitHub or Git to create a branch. A PR check or a GitHub create event happens after a ref exists and cannot prevent the original create request.

## Target policy resolution

The enforcement layers must use the same policy resolver:

1. If the target repository contains scripts/validate_branch_name.py, load its is_valid_branch_name(name) -> bool function and treat it as authoritative.
2. Otherwise, if scripts/policy.py exports validate_branch(name) -> list[str], treat an empty error list as accepted and any non-empty list as rejected.
3. If a target-specific governance document exists under docs/governance/branch-naming.md, docs/governance/branch-naming-policy.md, or docs/governance/branch-and-commit-policy.md but the executable validator is missing, fail closed. Do not guess and do not fall back to Bootstrap's pattern.
4. Only when no target-specific validator or governance document exists, fall back to the Bootstrap default scripts/check_branch_name.py.

scripts/branch_name_policy.py implements this resolution. It adapts the two supported consumer contracts to a strict bool result and converts import/runtime/type failures into BranchPolicyError. A malformed or unavailable consumer validator must block pre-tool creation and must never trigger post-create deletion.

For github-repository-bootstrap itself, docs/branch-naming-policy.md and scripts/check_branch_name.py remain authoritative. The Bootstrap default no-slug pattern is not automatically imposed on consumers.

## One resolver, three enforcement layers

- docs/branch-naming-policy.md defines the policy for this Bootstrap repository. A consumer's more-specific local governance document takes precedence.
- .agents/skills/branch-naming/SKILL.md teaches the agent to read the target repository policy and use its executable validator before selecting a name.
- scripts/branch_name_policy.py resolves the target validator or the Bootstrap fallback. scripts/agent_branch_name_hook.py adapts that result to supported host pre-tool events; scripts/enforce_branch_name.py uses the same result for read-only create/PR detection.

A consumer validator may export is_valid_branch_name(name: str) -> bool from scripts/validate_branch_name.py, or validate_branch(name: str) -> list[str] from scripts/policy.py (empty list means accepted). A declared consumer policy without either executable contract, or a validator that cannot be imported, lacks its callable, raises, or returns the wrong type, is a policy error. Fail closed without creating or deleting a ref.

## Installed host adapters

| Host | Installed configuration | Coverage and trust boundary |
|---|---|---|
| OpenAI Codex CLI / local IDE integration | .codex/hooks.json | PreToolUse checks supported tool calls, including MCP calls and Bash. Project hooks load only for a trusted project; users must review/trust the hook definition. |
| GitHub Copilot CLI and Copilot cloud agent | .github/hooks/branch-name-enforcement.json | preToolUse checks tool calls in the local CLI and the cloud agent sandbox. |
| Claude Code / ChatGPT hosted connector | Not installed automatically | Claude requires a native .claude/skills/ installation and managed settings; ChatGPT hosted GitHub tools do not execute repository-local command hooks. |

The hook examines actual tool arguments for recognized branch/ref creation tools and common Git branch-creation/push commands. It blocks a recognized create operation when the target policy rejects its name or cannot be loaded safely. Unrelated tools are left untouched.

## Create-event and pull-request detection with Gateway disposition

The GitHub create-event and pull-request workflows check out the target repository's default-branch policy and run the same consumer-aware resolver. The create-event path reads back the exact ref and full head SHA when the policy rejects it; the pull-request path uses the exact head ref/SHA supplied by the GitHub event. Both paths are strictly read-only: they report violations and never delete or rewrite a ref.

A rejected branch remains available for review. If removal is appropriate, use Gateway GH-005 with the exact ref and observed SHA after verifying that the ref is neither the default branch nor protected. Never use a workflow's GITHUB_TOKEN or a direct REST DELETE for branch cleanup.

If the policy resolver or exact-ref read-back fails, the workflow fails closed and performs no mutation. During first installation, the workflow skips create/PR events when the detector is not yet present on the default branch; pre-tool policy validation remains the primary control until the reviewed installation PR merges.

## Important limitations

- These are agent-host controls, not GitHub server-side rules. They do not intercept every possible execution path or a user who deliberately disables/untrusts hooks.
- ChatGPT hosted conversations using connected GitHub tools do not automatically execute repository-local command hooks. Managed cloud MCP hooks require a supported managed Work/Codex configuration; personal hosted sessions do not gain local command execution merely because these files are present.
- Codex project hooks require the project layer to be trusted and the hook definition to be reviewed. Copilot hooks run only on supported CLI/cloud-agent surfaces and follow their repository trust settings.
- The hook validates branch-name syntax. The Skill and existing PR policy check remain responsible for ensuring the prefix matches the linked Issue title and that the Issue is real/open.
- If a host does not load a pre-tool hook, the agent must still follow the target repository's Skill and validator before using the GitHub connector. Do not report that a hook ran when it did not.

## Denial and recovery

A denial includes the invalid name and the source of the applicable policy. The agent must read the target repository's policy, choose a corrected name, and retry the same intended operation. It must not repeat the invalid call, bypass the hook through another transport, delete a branch as a substitute for correction, or create a recovery branch merely to evade a naming conflict.

#!/usr/bin/env python3
"""Pre-tool branch-name guard shared by supported agent hosts."""

from __future__ import annotations

import argparse
import json
import re
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from branch_name_policy import (  # noqa: E402
    BranchPolicyError,
    load_branch_name_policy,
)


def valid_name(name: str, repository_root: Path = ROOT) -> bool:
    """Compatibility predicate backed by the resolved repository policy."""
    return load_branch_name_policy(repository_root).accepts(name)


def validate_requested_branch(
    name: str, repository_root: Path = ROOT
) -> tuple[bool, str | None]:
    try:
        policy = load_branch_name_policy(repository_root)
        accepted = policy.accepts(name)
    except BranchPolicyError as exc:
        return (
            False,
            f"Could not safely load the target branch policy: {exc}. No branch was created.",
        )
    if accepted:
        return True, None
    return False, (
        f"{name!r} is rejected by {policy.source}. Use <type>/issue-N or "
        "<type>/issue-N-recovery-K; follow the target repository's branch naming "
        "policy and executable validator, deriving the type from the linked Issue title."
    )


MARKERS = (
    "create_branch",
    "createbranch",
    "create_ref",
    "createref",
    "create_git_ref",
    "creategitref",
)


def _ref_name(value: Any) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    if value.startswith("refs/heads/"):
        return value[len("refs/heads/") :]
    if value.startswith("refs/"):
        return None
    return value


def _find_name(value: Any) -> tuple[bool, str | None]:
    if isinstance(value, dict):
        for key in ("branch_name", "branchName", "branch", "ref"):
            if key in value:
                if key == "ref":
                    return True, _ref_name(value[key])
                name = value[key]
                return True, name if isinstance(name, str) and name else None
        for nested in value.values():
            present, name = _find_name(nested)
            if present:
                return present, name
    if isinstance(value, list):
        for nested in value:
            present, name = _find_name(nested)
            if present:
                return present, name
    return False, None


def _current_branch(cwd: str | None) -> str | None:
    try:
        result = subprocess.run(
            ["git", "branch", "--show-current"],
            cwd=cwd or None,
            capture_output=True,
            text=True,
            check=False,
            timeout=3,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    name = result.stdout.strip()
    return name if result.returncode == 0 and name else None


def _shell_creation(
    command: str, cwd: str | None
) -> tuple[bool, str | None, str | None]:
    if not isinstance(command, str) or not command.strip():
        return False, None, None
    try:
        tokens = shlex.split(command, posix=True)
    except ValueError:
        if re.search(r"\bgit\s+(?:push|switch|checkout|branch)\b|git/refs", command):
            return True, None, "Could not safely parse the branch-creation command."
        return False, None, None

    for index, token in enumerate(tokens):
        if token != "git" or index + 1 >= len(tokens):
            continue
        subcommand = tokens[index + 1 :]

        if subcommand[0] == "switch":
            equals = next(
                (
                    item.split("=", 1)[1]
                    for item in subcommand[1:]
                    if item.startswith("--create=")
                ),
                None,
            )
            if equals:
                return True, equals, None
            if any(item in ("-c", "--create") for item in subcommand[1:]):
                position = next(
                    position
                    for position, item in enumerate(subcommand[1:], 1)
                    if item in ("-c", "--create")
                )
                if position + 1 < len(subcommand):
                    return True, subcommand[position + 1], None
                return True, None, "git switch -c did not provide a branch name."

        if subcommand[0] == "checkout" and "-b" in subcommand[1:]:
            position = subcommand.index("-b")
            if position + 1 < len(subcommand):
                return True, subcommand[position + 1], None
            return True, None, "git checkout -b did not provide a branch name."

        if subcommand[0] == "branch":
            ignored = (
                "-d",
                "-D",
                "--delete",
                "--list",
                "-l",
                "--show-current",
                "-a",
                "-r",
                "-m",
                "-M",
            )
            if any(item in ignored for item in subcommand[1:]):
                continue
            if any(item in ("-c", "-C", "--copy") for item in subcommand[1:]):
                arguments = [
                    item for item in subcommand[1:] if not item.startswith("-")
                ]
                if arguments:
                    return True, arguments[-1], None
                return True, None, "git branch --copy did not provide a destination branch."
            arguments = [
                item for item in subcommand[1:] if not item.startswith("-")
            ]
            if arguments:
                return True, arguments[0], None

        if subcommand[0] == "push":
            if any(item in ("--delete", "-d") for item in subcommand[1:]):
                continue
            if "--all" in subcommand[1:] or "--mirror" in subcommand[1:]:
                return (
                    True,
                    None,
                    "A multi-branch push is blocked; push one validated branch at a time.",
                )
            if "--tags" in subcommand[1:] and len(
                [item for item in subcommand[1:] if not item.startswith("-")]
            ) <= 1:
                continue

            arguments = []
            skip_next = False
            for item in subcommand[1:]:
                if skip_next:
                    skip_next = False
                    continue
                if item in ("--repo", "--receive-pack", "--exec"):
                    skip_next = True
                    continue
                if not item.startswith("-"):
                    arguments.append(item)

            refspecs = arguments[1:] if arguments else []
            if not refspecs:
                current = _current_branch(cwd)
                if current:
                    return True, current, None
                return (
                    True,
                    None,
                    "git push may create a branch, but the current branch name "
                    "could not be determined.",
                )

            names = []
            for refspec in refspecs:
                destination = (
                    refspec.split(":", 1)[1] if ":" in refspec else refspec
                )
                if destination.startswith("+"):
                    destination = destination[1:]
                if destination.startswith("refs/tags/"):
                    continue
                if destination.startswith("refs/heads/"):
                    destination = destination[len("refs/heads/") :]
                if destination == "HEAD":
                    destination = _current_branch(cwd) or ""
                if destination:
                    names.append(destination)
            if not names:
                return False, None, None
            if len(names) != 1:
                return (
                    True,
                    None,
                    "A multi-ref push cannot be safely validated as one branch creation.",
                )
            return True, names[0], None

    if "git/refs" in command and re.search(
        r"(?:--method\s+POST|-X\s+POST|--method=POST)", command, re.I
    ):
        match = re.search(
            r"(?:-f|--field)\s+ref=(?:refs/heads/)?([^\s]+)|"
            r"ref=(?:refs/heads/)?([^\s&]+)",
            command,
        )
        if match:
            return True, next(group for group in match.groups() if group is not None), None
        return (
            True,
            None,
            "GitHub API ref creation was detected, but its branch name could not "
            "be extracted safely.",
        )
    return False, None, None


def inspect_event(event: dict[str, Any]) -> tuple[bool, str | None, str | None]:
    tool = event.get("tool_name") or event.get("toolName")
    arguments = event.get("tool_input")
    if arguments is None:
        arguments = event.get("toolArgs", {})
    if not isinstance(tool, str):
        return True, None, "The pre-tool event did not identify its tool."

    normalized = tool.casefold()
    if any(marker in normalized for marker in MARKERS):
        present, name = _find_name(arguments)
        if not present:
            return (
                True,
                None,
                "A branch/ref creation tool was called without an inspectable "
                "branch-name argument.",
            )
        if name is None:
            if (
                isinstance(arguments, dict)
                and str(arguments.get("ref", "")).startswith("refs/tags/")
            ):
                return False, None, None
            return (
                True,
                None,
                "The branch/ref argument is malformed or is not a refs/heads branch.",
            )
        return True, name, None

    if normalized in {"bash", "powershell", "terminal", "shell", "exec_command"}:
        command = arguments.get("command") if isinstance(arguments, dict) else None
        return _shell_creation(command, event.get("cwd"))
    return False, None, None


def _deny(host: str, reason: str) -> dict[str, Any]:
    if host == "copilot":
        return {"permissionDecision": "deny", "permissionDecisionReason": reason}
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", choices=("codex", "copilot"), required=True)
    host = parser.parse_args().host

    try:
        event = json.load(sys.stdin)
        if not isinstance(event, dict):
            raise ValueError("hook input must be a JSON object")
    except (ValueError, json.JSONDecodeError) as exc:
        print(
            json.dumps(
                _deny(
                    host,
                    f"Branch policy hook could not inspect the tool request: {exc}",
                )
            )
        )
        return 0

    creation, name, error = inspect_event(event)
    if not creation:
        print("{}")
        return 0
    if error:
        print(json.dumps(_deny(host, f"Branch creation blocked: {error}")))
        return 0

    accepted, reason = validate_requested_branch(name or "", ROOT)
    if not accepted:
        print(json.dumps(_deny(host, f"Branch creation blocked: {reason}")))
        return 0

    print("{}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

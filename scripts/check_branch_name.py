#!/usr/bin/env python3
"""Validate the repository's canonical issue-linked human branch names."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = Path(__file__).resolve().parent
PENDING_ACTIONS_DIR = SCRIPTS_DIR / "github-repository-bootstrap"
sys.path.insert(0, str(SCRIPTS_DIR))
sys.path.insert(0, str(PENDING_ACTIONS_DIR))

from branch_name_policy import (  # noqa: E402
    BranchPolicyError,
    load_branch_name_policy,
)
from pending_actions import (  # noqa: E402
    BRANCH_TYPES,
    branch_type_for_issue_title,
    canonical_branch_for_issue,
)

TYPE_PATTERN = "|".join(BRANCH_TYPES)
PATTERN = re.compile(
    rf"^(main|(?:{TYPE_PATTERN})/issue-[1-9][0-9]*"
    rf"(?:-recovery-[1-9][0-9]*)?)$"
)
LEGACY_PATTERN = re.compile(
    rf"^(?:work/issue-[1-9][0-9]*-execution|"
    rf"(?:{TYPE_PATTERN})/issue-[1-9][0-9]*-[a-z0-9]+(?:-[a-z0-9]+)*)$"
)
LEGACY_CUTOFF = "2026-12-24T05:00:00Z"


def valid_name(name: str) -> bool:
    """Bootstrap-only fallback validator when no consumer policy exists."""
    return bool(PATTERN.fullmatch(name))


def branch_name_for_issue(
    issue_number: int,
    title: str,
    recovery_number: int | None = None,
    repository_root: str | Path | None = None,
) -> str:
    """Derive a candidate from the Issue title and require target-policy acceptance."""
    if type(issue_number) is not int or issue_number < 1:
        raise ValueError("Issue number must be a positive integer")
    branch_type = branch_type_for_issue_title(title)
    summary = title.split(":", 1)[1].strip().casefold()
    slug = re.sub(r"[^a-z0-9]+", "-", summary).strip("-")
    if not slug:
        raise ValueError("Issue title does not contain a usable branch slug")
    if recovery_number is not None:
        if type(recovery_number) is not int or recovery_number < 1:
            raise ValueError("Recovery number must be a positive integer")
        slug = f"{slug}-recovery-{recovery_number}"

    policy = load_branch_name_policy(repository_root or ROOT)
    candidates = (
        f"{branch_type}/issue-{issue_number}-{slug}",
        canonical_branch_for_issue(issue_number, title, recovery_number),
    )
    for candidate in candidates:
        if policy.accepts(candidate):
            return candidate
    raise ValueError(
        f"Could not derive a branch name accepted by {policy.source}; "
        "follow the target repository's branch naming policy."
    )


def fetch_issue(repository: str, number: str, token: str) -> dict:
    request = urllib.request.Request(
        f"https://api.github.com/repos/{repository}/issues/{number}",
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    with urllib.request.urlopen(request, timeout=15) as response:
        payload = json.load(response)
    if (
        not isinstance(payload, dict)
        or "pull_request" in payload
        or payload.get("state") != "open"
        or not isinstance(payload.get("title"), str)
    ):
        raise ValueError(f"#{number} is not an open Issue in {repository}")
    return payload


def issue_is_real(repository: str, number: str, token: str) -> bool:
    try:
        fetch_issue(repository, number, token)
        return True
    except ValueError:
        return False


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "branch",
        nargs="?",
        default=os.environ.get("GITHUB_HEAD_REF", ""),
    )
    parser.add_argument("--check-issue", action="store_true")
    parser.add_argument("--claim-branch", type=int)
    parser.add_argument("--recovery-number", type=int)
    parser.add_argument("--pr-body", default=os.environ.get("GITHUB_PR_BODY", ""))
    args = parser.parse_args()

    if args.claim_branch is not None:
        repository = os.environ.get("GITHUB_REPOSITORY", "")
        token = os.environ.get("GITHUB_TOKEN", "")
        if not repository or not token:
            print(
                "GITHUB_REPOSITORY and GITHUB_TOKEN are required to claim an Issue.",
                file=sys.stderr,
            )
            return 2
        try:
            issue = fetch_issue(repository, str(args.claim_branch), token)
            print(
                branch_name_for_issue(
                    args.claim_branch,
                    issue["title"],
                    args.recovery_number,
                    ROOT,
                )
            )
            return 0
        except (urllib.error.URLError, TimeoutError, ValueError, BranchPolicyError) as exc:
            print(
                f"Could not claim Issue branch; failing closed: {exc}",
                file=sys.stderr,
            )
            return 1

    if args.recovery_number is not None:
        print("--recovery-number requires --claim-branch.", file=sys.stderr)
        return 1
    if not args.branch:
        print("A branch name is required.", file=sys.stderr)
        return 1

    try:
        policy = load_branch_name_policy(ROOT)
        accepted = policy.accepts(args.branch)
    except BranchPolicyError as exc:
        print(
            f"Could not safely load the target branch policy: {exc}",
            file=sys.stderr,
        )
        return 2
    if not accepted:
        print(
            f"Invalid branch name under {policy.source}. Follow the target "
            "repository's issue-linked branch naming format.",
            file=sys.stderr,
        )
        return 1
    if args.branch == "main":
        print("Valid branch name: main")
        return 0

    legacy = False
    event_path = os.environ.get("GITHUB_EVENT_PATH", "")
    if event_path and LEGACY_PATTERN.fullmatch(args.branch):
        try:
            event = json.loads(Path(event_path).read_text(encoding="utf-8"))
            created_at = str(
                (event.get("pull_request") or {}).get("created_at") or ""
            )
            legacy = bool(created_at) and created_at < LEGACY_CUTOFF
        except (OSError, json.JSONDecodeError):
            legacy = False

    match = re.match(
        rf"(?P<type>{TYPE_PATTERN})/issue-(?P<number>[1-9][0-9]*)(?:-|$)",
        args.branch,
    )
    if match is None and not legacy:
        print(
            "Branch name does not contain a valid issue/type prefix.",
            file=sys.stderr,
        )
        return 1
    if not args.check_issue or legacy:
        print(f"Valid branch name: {args.branch}")
        return 0

    repository = os.environ.get("GITHUB_REPOSITORY", "")
    token = os.environ.get("GITHUB_TOKEN", "")
    if not repository or not token:
        print(
            "GITHUB_REPOSITORY and GITHUB_TOKEN are required for Issue verification.",
            file=sys.stderr,
        )
        return 2
    number = match.group("number")
    try:
        issue = fetch_issue(repository, number, token)
        expected_type = branch_type_for_issue_title(issue["title"])
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        print(
            f"Could not verify Issue #{number}; failing closed: {exc}",
            file=sys.stderr,
        )
        return 2
    if match.group("type") != expected_type:
        print(
            f"Branch type {match.group('type')} does not match Issue #{number} "
            f"type {expected_type}. Do not change Issue type after claiming a ref.",
            file=sys.stderr,
        )
        return 1
    if not re.search(
        rf"(?<![0-9])#{re.escape(number)}(?![0-9])",
        args.pr_body,
    ):
        print(
            f"PR body must reference the linked Issue #{number} "
            "(for example: Closes #123).",
            file=sys.stderr,
        )
        return 1
    print(f"Valid branch and Issue linkage: {args.branch} -> #{number}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

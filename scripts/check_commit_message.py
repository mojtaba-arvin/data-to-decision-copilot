#!/usr/bin/env python3
"""Validate commit subjects and pull-request titles against repository policy."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

ALLOWED_TYPES = (
    "feat",
    "fix",
    "docs",
    "refactor",
    "test",
    "build",
    "ci",
    "chore",
    "perf",
    "revert",
    "style",
)
TYPE_PATTERN = "|".join(ALLOWED_TYPES)
HEADER_RE = re.compile(
    rf"^(?P<type>{TYPE_PATTERN})(?:\((?P<scope>[a-z0-9]+(?:-[a-z0-9]+)*)\))?"
    r"(?P<breaking>!)?: (?P<summary>[a-z][^\r\n]*)$",
    re.ASCII,
)
BREAKING_RE = re.compile(r"^BREAKING CHANGE:\s*(.*)$")


def validate_message(message: str, label: str = "commit message", merge_commit: bool = False) -> list[str]:
    """Return policy violations for a complete message; merge commits are exempt."""
    if merge_commit:
        return []
    if not message or not message.strip():
        return [f"{label}: message is empty"]

    lines = message.splitlines()
    subject = lines[0]
    errors: list[str] = []
    if subject != subject.strip():
        errors.append(f"{label}: subject must not have leading or trailing whitespace")
    if len(subject) > 100:
        errors.append(f"{label}: subject is {len(subject)} characters; maximum is 100")
    match = HEADER_RE.fullmatch(subject)
    if match is None:
        errors.append(
            f"{label}: expected 'type(scope)!: lowercase summary' using an allowed type"
        )
    else:
        summary = match.group("summary")
        if summary != summary.strip():
            errors.append(f"{label}: summary must not have leading or trailing whitespace")
        if summary.endswith("."):
            errors.append(f"{label}: summary must not end with a period")

    footer_lines = [
        (index, line)
        for index, line in enumerate(lines)
        if line.startswith("BREAKING CHANGE:")
    ]
    non_empty_footer = False
    if len(footer_lines) > 1:
        errors.append(f"{label}: only one BREAKING CHANGE footer is allowed")
    for index, line in footer_lines:
        footer_match = BREAKING_RE.fullmatch(line)
        if index == 0 or lines[index - 1].strip():
            errors.append(f"{label}: BREAKING CHANGE footer must follow a blank line")
        if footer_match is None or not footer_match.group(1).strip():
            errors.append(f"{label}: BREAKING CHANGE footer needs a non-empty description")
        else:
            non_empty_footer = True

    if match is not None and match.group("breaking") and not non_empty_footer:
        errors.append(f"{label}: a '!' breaking marker requires a non-empty BREAKING CHANGE footer")
    return errors


def merge_in_progress() -> bool:
    """Detect a local Git merge so the commit-msg hook does not reject merge metadata."""
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--git-path", "MERGE_HEAD"],
            check=True,
            capture_output=True,
            text=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return False
    merge_head = Path(result.stdout.strip())
    try:
        return merge_head.is_file() and bool(merge_head.read_text(encoding="utf-8").strip())
    except OSError:
        return False


def get_json(url: str, token: str) -> object:
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": "Bearer " + token,
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "commit-message-policy-check",
        },
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read().decode("utf-8"))


def validate_pull_request(repository: str, pr_number: int, token: str) -> int:
    """Validate a PR title and every commit subject, following all API pages."""
    base = "https://api.github.com/repos/" + repository
    pr = get_json(f"{base}/pulls/{pr_number}", token)
    if not isinstance(pr, dict):
        raise RuntimeError("GitHub API returned an invalid pull-request response")

    title = str(pr.get("title") or "")
    body = str(pr.get("body") or "")
    errors = validate_message(title + ("\n\n" + body if body else ""), "PR title")

    commits: list[dict[str, object]] = []
    page = 1
    while True:
        batch = get_json(
            f"{base}/pulls/{pr_number}/commits?per_page=100&page={page}",
            token,
        )
        if not isinstance(batch, list):
            raise RuntimeError("GitHub API returned a non-list commit response")
        commits.extend(item for item in batch if isinstance(item, dict))
        if len(batch) < 100:
            break
        page += 1

    if not commits:
        errors.append("PR commit list is empty or unavailable")
    merge_count = 0
    for item in commits:
        commit = item.get("commit") or {}
        if not isinstance(commit, dict):
            errors.append(f"{str(item.get('sha') or 'unknown')[:12]}: missing commit metadata")
            continue
        parents = item.get("parents") or []
        is_merge = isinstance(parents, list) and len(parents) > 1
        merge_count += int(is_merge)
        message = str(commit.get("message") or "")
        sha = str(item.get("sha") or "unknown")[:12]
        errors.extend(validate_message(message, f"commit {sha}", merge_commit=is_merge))

    print(
        f"Checked PR title and {len(commits)} commits in {repository}#{pr_number} "
        f"across {page} commit page(s); skipped {merge_count} merge commit(s)."
    )
    if errors:
        for error in errors:
            print("ERROR: " + error, file=sys.stderr)
        return 1
    print("PASS: PR title and every non-merge commit message satisfy policy")
    return 0


def self_test() -> None:
    """Run dependency-free positive and negative policy fixtures."""
    valid = (
        "feat: add evidence export",
        "fix(query): reject empty SQL",
        "docs(governance): define commit message policy",
        "style(tests): sort REST state test imports",
        "revert: restore previous query behavior",
        "feat(api)!: require signed evidence\n\nBREAKING CHANGE: clients must provide a signature",
        "fix: explain API timeout behavior\n\nBREAKING CHANGE: callers must handle timeout results",
    )
    invalid = (
        "",
        "Initial commit",
        "Feat: add a feature",
        "feature: add a feature",
        "feat(Query): reject empty SQL",
        "feat(query_name): reject empty SQL",
        "feat: Add evidence export",
        "feat: add evidence export.",
        "feat:add evidence export",
        "feat: add evidence export ",
        "feat!: require signed evidence",
        "feat!: require signed evidence\n\nBREAKING CHANGE:",
        "feat!: require signed evidence\nBREAKING CHANGE: no blank line",
        "feat: " + ("a" * 95),
    )
    for message in valid:
        violations = validate_message(message)
        if violations:
            raise AssertionError(f"expected valid message, got {violations!r}: {message!r}")
    for message in invalid:
        if not validate_message(message):
            raise AssertionError(f"expected invalid message: {message!r}")
    if validate_message("Merge pull request #123 from owner/topic", merge_commit=True):
        raise AssertionError("merge commit metadata must be exempt")
    print("PASS: commit message policy self-tests")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--message", help="complete commit message text")
    parser.add_argument("--message-file", type=Path, help="path supplied by the commit-msg hook")
    parser.add_argument("--merge-commit", action="store_true", help="treat the message as merge metadata")
    parser.add_argument("--repository", default=os.getenv("GITHUB_REPOSITORY"))
    parser.add_argument("--pr-number", type=int, default=int(os.getenv("PR_NUMBER", "0")))
    parser.add_argument("--token", default=os.getenv("GITHUB_TOKEN"))
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()

    if args.self_test:
        self_test()
        return 0

    # Explicit local validation modes take precedence over inherited PR variables.
    # This keeps commit-msg hooks and CLI tests offline inside GitHub Actions.
    if args.message is not None and args.message_file is not None:
        parser.error("use only one of --message or --message-file")
    if args.message_file is not None:
        if merge_in_progress() and not args.merge_commit:
            print("SKIP: merge commit metadata is exempt from the subject grammar")
            return 0
        message = args.message_file.read_text(encoding="utf-8")
    elif args.message is not None:
        message = args.message
    elif args.pr_number or args.token:
        if not (args.repository and args.pr_number and args.token):
            parser.error("--repository, --pr-number, and --token are all required for PR validation")
        return validate_pull_request(args.repository, args.pr_number, args.token)
    else:
        parser.error("provide --message, --message-file, --repository/--pr-number, or --self-test")

    errors = validate_message(message, merge_commit=args.merge_commit)
    if errors:
        for error in errors:
            print("ERROR: " + error, file=sys.stderr)
        return 1
    print("PASS: commit message satisfies policy")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except urllib.error.HTTPError as error:
        print(f"ERROR: GitHub API HTTP {error.code}: {error.reason}", file=sys.stderr)
        sys.exit(2)
    except (urllib.error.URLError, TimeoutError, ValueError, RuntimeError) as error:
        print(f"ERROR: commit message validation incomplete: {error}", file=sys.stderr)
        sys.exit(2)

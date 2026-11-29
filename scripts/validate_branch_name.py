#!/usr/bin/env python3
"""Validate the canonical human-authored Git branch naming contract."""

from __future__ import annotations

import argparse
import re
import sys

PATTERN = r"^(main|(feat|fix|test|docs|refactor|perf|ci|build|chore|audit|quality)/issue-[0-9]+-[a-z0-9]+(-[a-z0-9]+)*)$"
ERROR = (
    "expected 'main' or '<feat|fix|test|docs|refactor|perf|ci|build|chore|audit|quality>'"
    "/issue-<number>-<lowercase-kebab-case-slug>"
)


def is_valid_branch_name(branch_name: str) -> bool:
    """Return whether branch_name fully matches the canonical contract."""
    return re.fullmatch(PATTERN, branch_name, flags=re.ASCII) is not None


def self_test() -> None:
    valid = (
        "main",
        "feat/issue-123-add-audio-ingestion",
        "fix/issue-124-handle-empty-transcript",
        "test/issue-125-cover-empty-input",
        "docs/issue-126-update-contributor-guide",
        "refactor/issue-127-simplify-parser",
        "perf/issue-128-reuse-build-artifacts",
        "ci/issue-129-validate-pull-request-head",
        "build/issue-130-pin-build-tool",
        "chore/issue-131-refresh-ci-cache",
        "audit/issue-132-record-legacy-refs",
        "quality/issue-133-add-regression-checks",
    )
    invalid = (
        "master",
        "develop",
        "agent/issue-1-do-work",
        "work/phase-1-foundation",
        "integration/complete",
        "dependabot/npm_and_yarn/pkg-1",
        "feat/add-feature",
        "feat/issue-add-feature",
        "feat/issue-1",
        "feat/issue-1-",
        "Feat/issue-1-bad-case",
        "feat/issue-1-Bad-Case",
        "feat/issue-1_bad_slug",
        "feat/issue-1--bad-slug",
        "feat/-issue-1-bad-slug",
        "feat/issue-1-bad-slug/",
        "feat/issue-1-bad-slug/extra",
        " feat/issue-1-bad-slug",
        "feat/issue-1-bad-slug ",
        "feat/issue-1-bad-slug\n",
    )
    assert all(is_valid_branch_name(name) for name in valid)
    assert not any(is_valid_branch_name(name) for name in invalid)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("branch_name", nargs="?", help="Git branch name to validate")
    parser.add_argument("--self-test", action="store_true", help="run built-in policy tests")
    args = parser.parse_args()

    if args.self_test:
        self_test()
        print("PASS: branch naming policy self-tests")
    if args.branch_name is None:
        return 0 if args.self_test else parser.error("branch_name is required")
    if not is_valid_branch_name(args.branch_name):
        print(f"ERROR: invalid branch name {args.branch_name!r}; {ERROR}", file=sys.stderr)
        return 1
    print(f"PASS: {args.branch_name}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except AssertionError:
        print("ERROR: branch naming policy self-test failed", file=sys.stderr)
        raise SystemExit(2) from None

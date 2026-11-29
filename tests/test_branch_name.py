from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "validate_branch_name.py"


def validate(branch: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), branch],
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize(
    "prefix",
    ("feat", "fix", "test", "docs", "refactor", "perf", "ci", "build", "chore", "audit", "quality"),
)
def test_every_allowed_type_accepts_issue_linked_kebab_case(prefix: str) -> None:
    result = validate(f"{prefix}/issue-123-a-valid-task-slug")
    assert result.returncode == 0, result.stderr


def test_main_is_the_only_exception() -> None:
    assert validate("main").returncode == 0


@pytest.mark.parametrize(
    "branch",
    (
        "master",
        "develop",
        "agent/issue-1-do-work",
        "work/phase-1-foundation",
        "integration/complete",
        "release/issue-1-release",
        "hotfix/issue-1-fix",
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
    ),
)
def test_legacy_malformed_and_bot_names_are_rejected(branch: str) -> None:
    result = validate(branch)
    assert result.returncode == 1
    assert "ERROR: invalid branch name" in result.stderr


def test_cli_accepts_valid_name() -> None:
    result = validate("docs/issue-126-update-contributor-guide")
    assert result.returncode == 0
    assert "PASS:" in result.stdout


def test_cli_rejects_invalid_name_with_diagnostic() -> None:
    result = validate("work/phase-1-foundation")
    assert result.returncode == 1
    assert "ERROR: invalid branch name" in result.stderr
    assert "issue-" in result.stderr


def test_cli_builtin_self_test() -> None:
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--self-test"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0
    assert "PASS: branch naming policy self-tests" in result.stdout

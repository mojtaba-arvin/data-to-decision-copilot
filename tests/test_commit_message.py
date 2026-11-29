from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from scripts.check_commit_message import validate_message

ROOT = Path(__file__).resolve().parents[1]
VALID = (
    "feat: add evidence export",
    "fix(query): reject empty SQL",
    "docs(governance): define commit message policy",
    "style(tests): sort REST state test imports",
    "revert: restore previous query behavior",
    "feat(api)!: require signed evidence\n\nBREAKING CHANGE: clients must provide a signature",
)
INVALID = (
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


@pytest.mark.parametrize("message", VALID)
def test_accepts_valid_commit_messages(message: str) -> None:
    assert validate_message(message) == []


@pytest.mark.parametrize("message", INVALID)
def test_rejects_invalid_commit_messages(message: str) -> None:
    assert validate_message(message)


def test_merge_commit_metadata_is_exempt() -> None:
    assert validate_message("Merge pull request #123 from owner/topic", merge_commit=True) == []


def test_merge_like_subject_is_not_exempt_without_parent_evidence() -> None:
    assert validate_message("Merge pull request #123 from owner/topic")


def test_subject_length_boundary() -> None:
    assert validate_message("feat: " + ("a" * 94)) == []
    assert validate_message("feat: " + ("a" * 95))


def test_message_file_cli(tmp_path: Path) -> None:
    message_file = tmp_path / "COMMIT_EDITMSG"
    message_file.write_text("feat(api): add evidence export\n", encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "check_commit_message.py"), "--message-file", str(message_file)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr

    message_file.write_text("not a conventional message\n", encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "check_commit_message.py"), "--message-file", str(message_file)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1
    assert "expected" in result.stderr


def test_policy_self_test_cli() -> None:
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "check_commit_message.py"), "--self-test"],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert "PASS:" in result.stdout

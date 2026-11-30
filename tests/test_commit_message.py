from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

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


def run_message(message: str, *extra_args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "check_commit_message.py"),
            "--message",
            message,
            *extra_args,
        ],
        check=False,
        capture_output=True,
        text=True,
    )


@pytest.mark.parametrize("message", VALID)
def test_accepts_valid_commit_messages(message: str) -> None:
    result = run_message(message)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("message", INVALID)
def test_rejects_invalid_commit_messages(message: str) -> None:
    result = run_message(message)
    assert result.returncode == 1
    assert "ERROR:" in result.stderr


def test_merge_commit_metadata_is_exempt() -> None:
    result = run_message("Merge pull request #123 from owner/topic", "--merge-commit")
    assert result.returncode == 0, result.stderr


def test_merge_like_subject_is_not_exempt_without_parent_evidence() -> None:
    result = run_message("Merge pull request #123 from owner/topic")
    assert result.returncode == 1


def test_subject_length_boundary() -> None:
    assert run_message("feat: " + ("a" * 94)).returncode == 0
    assert run_message("feat: " + ("a" * 95)).returncode == 1


def test_message_file_cli_ignores_inherited_pr_environment(tmp_path: Path) -> None:
    message_file = tmp_path / "COMMIT_EDITMSG"
    environment = os.environ.copy()
    environment.update({
        "GITHUB_REPOSITORY": "owner/repo",
        "PR_NUMBER": "123",
        "GITHUB_TOKEN": "test-token",
    })
    message_file.write_text("feat(api): add evidence export\n", encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "check_commit_message.py"), "--message-file", str(message_file)],
        check=False,
        capture_output=True,
        text=True,
        env=environment,
    )
    assert result.returncode == 0, result.stderr
    assert "PASS:" in result.stdout
    assert "Checked PR title" not in result.stdout

    message_file.write_text("not a conventional message\n", encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "check_commit_message.py"), "--message-file", str(message_file)],
        check=False,
        capture_output=True,
        text=True,
        env=environment,
    )
    assert result.returncode == 1
    assert "expected" in result.stderr
    assert "Checked PR title" not in result.stdout


def test_policy_self_test_cli_is_offline_even_with_pr_environment() -> None:
    environment = os.environ.copy()
    environment.update({
        "GITHUB_REPOSITORY": "owner/repo",
        "PR_NUMBER": "123",
        "GITHUB_TOKEN": "test-token",
    })
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "check_commit_message.py"), "--self-test"],
        check=False,
        capture_output=True,
        text=True,
        env=environment,
    )
    assert result.returncode == 0, result.stderr
    assert "PASS:" in result.stdout
    assert "Checked PR title" not in result.stdout


def _load_validator():
    spec = importlib.util.spec_from_file_location(
        "check_commit_message", ROOT / "scripts" / "check_commit_message.py"
    )
    assert spec is not None and spec.loader is not None
    validator = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(validator)
    return validator


def _fake_commit(index: int, message: str | None = None) -> dict[str, object]:
    return {
        "sha": f"{index:040x}",
        "commit": {"message": message or f"fix(test): validate page item {index}"},
        "parents": [{"sha": f"{index + 1:040x}"}],
    }


def test_pull_request_validation_fetches_every_commit_page(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    validator = _load_validator()

    commits = [_fake_commit(index) for index in range(205)]
    requested_pages: list[int] = []

    def fake_get_json(url: str, token: str) -> object:
        assert token == "test-token"
        if url.endswith("/pulls/123"):
            return {"title": "test(governance): verify paginated commit validation", "body": ""}
        page = int(url.rsplit("page=", 1)[1])
        requested_pages.append(page)
        start = (page - 1) * 100
        return commits[start : start + 100]

    monkeypatch.setattr(validator, "get_json", fake_get_json)

    assert validator.validate_pull_request("owner/repo", 123, "test-token") == 0
    assert requested_pages == [1, 2, 3]
    output = capsys.readouterr().out
    assert "205 commits" in output
    assert "across 3 commit page(s)" in output


def test_pull_request_validation_rejects_invalid_commit_on_later_page(monkeypatch: pytest.MonkeyPatch) -> None:
    validator = _load_validator()

    commits = [_fake_commit(index) for index in range(101)]
    commits[100] = _fake_commit(100, "Not a conventional commit subject")
    requested_pages: list[int] = []

    def fake_get_json(url: str, token: str) -> object:
        if url.endswith("/pulls/124"):
            return {"title": "test(governance): reject invalid later-page subject", "body": ""}
        page = int(url.rsplit("page=", 1)[1])
        requested_pages.append(page)
        start = (page - 1) * 100
        return commits[start : start + 100]

    monkeypatch.setattr(validator, "get_json", fake_get_json)

    assert validator.validate_pull_request("owner/repo", 124, "test-token") == 1
    assert requested_pages == [1, 2]


def test_pull_request_validation_fails_closed_on_invalid_page_response(monkeypatch: pytest.MonkeyPatch) -> None:
    validator = _load_validator()

    requested_pages: list[int] = []

    def fake_get_json(url: str, token: str) -> object:
        if url.endswith("/pulls/125"):
            return {"title": "test(governance): reject incomplete pagination", "body": ""}
        page = int(url.rsplit("page=", 1)[1])
        requested_pages.append(page)
        if page == 1:
            return [_fake_commit(index) for index in range(100)]
        return {"message": "API response was not a commit list"}

    monkeypatch.setattr(validator, "get_json", fake_get_json)

    with pytest.raises(RuntimeError, match="non-list commit response"):
        validator.validate_pull_request("owner/repo", 125, "test-token")
    assert requested_pages == [1, 2]

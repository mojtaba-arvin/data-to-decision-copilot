from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "audit_branch_equivalence.py"


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _commit(root: Path, name: str, content: str, message: str) -> str:
    (root / name).write_text(content, encoding="utf-8")
    _git(root, "add", name)
    _git(root, "commit", "-m", message)
    return _git(root, "rev-parse", "HEAD")


def _repository(root: Path) -> None:
    root.mkdir(exist_ok=True)
    _git(root, "init", "-b", "main")
    _git(root, "config", "user.name", "Audit Test")
    _git(root, "config", "user.email", "audit@example.invalid")
    _commit(root, "base.txt", "base\n", "base")


def _audit(root: Path, base: str, branch: str) -> dict[str, Any]:
    completed = subprocess.run(
        [sys.executable, str(_SCRIPT), "--base", base, "--branch", branch],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    )
    result = json.loads(completed.stdout)
    assert isinstance(result, list) and len(result) == 1
    return result[0]


def test_patch_equivalent_branch_is_safe_but_never_deleted(tmp_path: Path) -> None:
    _repository(tmp_path)
    base = _git(tmp_path, "rev-parse", "HEAD")
    _git(tmp_path, "switch", "-c", "historical")
    _commit(tmp_path, "same.txt", "same change\n", "historical implementation")
    _git(tmp_path, "switch", "main")
    _commit(tmp_path, "same.txt", "same change\n", "squashed equivalent implementation")
    _git(tmp_path, "switch", "historical")

    report = _audit(tmp_path, "main", "historical")

    assert report["merge_base"] == base
    assert report["commits_ahead"] == 1
    assert len(report["patch_equivalent_commits"]) == 1
    assert report["unique_commits"] == []
    assert report["disposition"] == "safe-to-delete"
    assert report["deletion_command"] is not None
    assert _git(tmp_path, "rev-parse", "historical") == report["head_sha"]


def test_unique_patch_is_preserved(tmp_path: Path) -> None:
    _repository(tmp_path)
    _git(tmp_path, "switch", "-c", "historical")
    _commit(tmp_path, "unique.txt", "not on main\n", "unique historical work")
    _git(tmp_path, "switch", "main")
    _commit(tmp_path, "main.txt", "main only\n", "advance main")
    _git(tmp_path, "switch", "historical")

    report = _audit(tmp_path, "main", "historical")

    assert report["disposition"] == "preserve-unique-patches"
    assert len(report["unique_commits"]) == 1
    assert report["deletion_command"] is None


def test_merge_history_is_preserved(tmp_path: Path) -> None:
    _repository(tmp_path)
    _git(tmp_path, "switch", "-c", "historical")
    _commit(tmp_path, "branch.txt", "branch\n", "branch work")
    _git(tmp_path, "switch", "main")
    _commit(tmp_path, "branch.txt", "branch\n", "equivalent branch work")
    _commit(tmp_path, "main.txt", "main\n", "main work")
    _git(tmp_path, "switch", "historical")
    _git(tmp_path, "merge", "--no-ff", "main", "-m", "merge main")

    report = _audit(tmp_path, "main", "historical")

    assert report["merge_commits"]
    assert report["disposition"] == "preserve-unresolved-merge-history"
    assert report["deletion_command"] is None


def test_default_branch_is_never_marked_for_deletion(tmp_path: Path) -> None:
    _repository(tmp_path)

    report = _audit(tmp_path, "main", "main")

    assert report["commits_ahead"] == 0
    assert report["disposition"] == "protected-base"
    assert report["deletion_command"] is None

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

import d2d.core.retention_head_guard as head_guard_module
from d2d.core.retention_anchors import RetentionAnchorHead
from d2d.core.retention_head_guard import FileRetentionAnchorHeadGuard


def test_file_head_guard_persists_and_retries_exact_anchor_head(tmp_path: Path) -> None:
    guard = FileRetentionAnchorHeadGuard(tmp_path)
    first = RetentionAnchorHead(1, "a" * 64)

    assert guard.read_head() is None
    assert guard.compare_and_swap(None, first)
    assert guard.read_head() == first
    assert FileRetentionAnchorHeadGuard(tmp_path).read_head() == first
    assert guard.compare_and_swap(None, first)

    second = RetentionAnchorHead(2, "b" * 64)
    assert guard.compare_and_swap(first, second)
    assert guard.read_head() == second
    assert not guard.compare_and_swap(first, RetentionAnchorHead(2, "c" * 64))


def test_file_head_guard_serializes_concurrent_compare_and_swap_writers(tmp_path: Path) -> None:
    guard = FileRetentionAnchorHeadGuard(tmp_path)
    first = RetentionAnchorHead(1, "a" * 64)
    second = RetentionAnchorHead(2, "b" * 64)
    alternate = RetentionAnchorHead(2, "c" * 64)
    assert guard.compare_and_swap(None, first)

    def advance(replacement: RetentionAnchorHead) -> bool:
        return guard.compare_and_swap(first, replacement)

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(advance, (second, alternate)))

    assert sum(results) == 1
    assert guard.read_head() in {second, alternate}


def test_interrupted_atomic_head_write_preserves_previous_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    guard = FileRetentionAnchorHeadGuard(tmp_path)
    first = RetentionAnchorHead(1, "a" * 64)
    second = RetentionAnchorHead(2, "b" * 64)
    assert guard.compare_and_swap(None, first)

    original_replace = head_guard_module.os.replace

    def fail_replace(_source: str | Path, _destination: str | Path) -> None:
        raise OSError("simulated atomic replace interruption")

    monkeypatch.setattr(head_guard_module.os, "replace", fail_replace)
    with pytest.raises(OSError, match="simulated atomic replace interruption"):
        guard.compare_and_swap(first, second)
    monkeypatch.setattr(head_guard_module.os, "replace", original_replace)

    assert guard.read_head() == first
    assert guard.compare_and_swap(first, second)
    assert guard.read_head() == second


def test_file_head_guard_rejects_malformed_state_and_symlinked_directory(
    tmp_path: Path,
) -> None:
    state = tmp_path / "retention-anchor-head.json"
    state.write_text(
        '{"generation":1,"schema_version":1,"sha256":"invalid"}',
        encoding="utf-8",
    )
    guard = FileRetentionAnchorHeadGuard(tmp_path)
    with pytest.raises(ValueError, match="lowercase SHA-256"):
        guard.read_head()

    real_directory = tmp_path / "real-trust"
    real_directory.mkdir()
    symlinked_directory = tmp_path / "linked-trust"
    symlinked_directory.symlink_to(real_directory, target_is_directory=True)
    with pytest.raises(ValueError, match="absolute real directory"):
        FileRetentionAnchorHeadGuard(symlinked_directory)


def test_file_head_guard_rejects_symlinked_head_file(tmp_path: Path) -> None:
    target = tmp_path / "target.json"
    target.write_text("{}", encoding="utf-8")
    (tmp_path / "retention-anchor-head.json").symlink_to(target)

    with pytest.raises(ValueError, match="must not be a symlink"):
        FileRetentionAnchorHeadGuard(tmp_path)



def test_file_head_guard_rejects_generation_skips_and_rewinds(tmp_path: Path) -> None:
    guard = FileRetentionAnchorHeadGuard(tmp_path)
    first = RetentionAnchorHead(1, "a" * 64)

    with pytest.raises(ValueError, match="advance exactly once"):
        guard.compare_and_swap(None, RetentionAnchorHead(2, "b" * 64))
    assert guard.compare_and_swap(None, first)

    with pytest.raises(ValueError, match="advance exactly once"):
        guard.compare_and_swap(first, RetentionAnchorHead(3, "c" * 64))
    assert guard.read_head() == first

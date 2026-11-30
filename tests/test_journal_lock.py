from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from d2d.core.journal_lock import journal_write_lock, paired_journal_write_lock


def test_writer_waits_for_rotation_lock(tmp_path: Path) -> None:
    database = tmp_path / "evidence.sqlite"
    acquired = threading.Event()

    def writer() -> None:
        with journal_write_lock(database):
            acquired.set()

    with journal_write_lock(database):
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(writer)
            assert not acquired.wait(timeout=0.1)

    future.result(timeout=2)
    assert acquired.is_set()


def test_paired_lock_uses_stable_order_for_reversed_inputs(tmp_path: Path) -> None:
    evidence = tmp_path / "evidence.sqlite"
    traces = tmp_path / "traces.sqlite"
    barrier = threading.Barrier(2)

    def acquire(paths: tuple[Path, Path]) -> None:
        barrier.wait(timeout=2)
        with paired_journal_write_lock(paths):
            return

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(acquire, (evidence, traces))
        second = pool.submit(acquire, (traces, evidence))
        first.result(timeout=3)
        second.result(timeout=3)

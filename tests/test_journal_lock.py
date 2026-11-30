from __future__ import annotations

import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from d2d.core.journal_lock import journal_write_lock, paired_journal_write_lock


def test_writer_waits_for_rotation_lock(tmp_path: Path) -> None:
    database = tmp_path / "evidence.sqlite"
    acquired = threading.Event()

    def writer() -> None:
        with journal_write_lock(database):
            acquired.set()

    thread = threading.Thread(target=writer, daemon=True)
    with journal_write_lock(database):
        thread.start()
        assert not acquired.wait(timeout=0.1)

    assert acquired.wait(timeout=2)
    thread.join(timeout=2)
    assert not thread.is_alive()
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


def test_writer_waits_for_rotation_lock_across_processes(tmp_path: Path) -> None:
    database = tmp_path / "evidence.sqlite"
    started = tmp_path / "writer-started"
    acquired = tmp_path / "writer-acquired"
    script = (
        "import sys\n"
        "from pathlib import Path\n"
        "from d2d.core.journal_lock import journal_write_lock\n"
        "Path(sys.argv[2]).touch()\n"
        "with journal_write_lock(Path(sys.argv[1])):\n"
        "    Path(sys.argv[3]).write_text('acquired', encoding='utf-8')\n"
    )

    process: subprocess.Popen[bytes] | None = None
    try:
        with journal_write_lock(database):
            process = subprocess.Popen(
                [
                    sys.executable,
                    "-c",
                    script,
                    str(database),
                    str(started),
                    str(acquired),
                ]
            )
            deadline = time.monotonic() + 5
            while not started.exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            assert started.exists()
            assert not acquired.exists()

        assert process.wait(timeout=5) == 0
        assert acquired.read_text(encoding="utf-8") == "acquired"
    finally:
        if process is not None and process.poll() is None:
            process.terminate()
            process.wait(timeout=2)

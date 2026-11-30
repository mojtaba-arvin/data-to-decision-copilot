"""Cross-process writer coordination for append-only journal rotation."""

from __future__ import annotations

import os
import time
from collections.abc import Generator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import Any, cast

try:
    import fcntl
except ImportError:  # pragma: no cover - exercised on Windows
    fcntl = None  # type: ignore[assignment]

try:
    import msvcrt
    msvcrt = cast(Any, msvcrt)
except ImportError:  # pragma: no cover - exercised on POSIX
    msvcrt = None  # type: ignore[assignment]


def _lock_path(database_path: str | Path) -> Path:
    database = Path(database_path).resolve()
    return database.with_name(f".{database.name}.rotation.lock")


@contextmanager
def journal_write_lock(database_path: str | Path) -> Generator[None, None, None]:
    """Serialize journal writers with offline archive/rotation operations.

    The lock is advisory and must be used by every writer. Lock files are kept
    beside the database and are never removed, avoiding inode-replacement races.
    """
    if str(database_path) == ":memory:":
        yield
        return

    lock_path = _lock_path(database_path)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    if lock_path.is_symlink():
        raise RuntimeError("journal lock path must not be a symlink")
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(lock_path, flags, 0o600)
    try:
        if fcntl is not None:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
        elif msvcrt is not None:  # pragma: no cover - exercised on Windows
            if os.fstat(descriptor).st_size == 0:
                os.write(descriptor, b"\0")
            while True:
                try:
                    os.lseek(descriptor, 0, os.SEEK_SET)
                    msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    time.sleep(0.05)
        else:  # pragma: no cover - unsupported Python platform
            raise RuntimeError("cross-process journal locking is unsupported")
        try:
            yield
        finally:
            if fcntl is not None:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
            elif msvcrt is not None:  # pragma: no cover - exercised on Windows
                os.lseek(descriptor, 0, os.SEEK_SET)
                msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
    finally:
        os.close(descriptor)


@contextmanager
def paired_journal_write_lock(
    database_paths: tuple[str | Path, str | Path],
) -> Generator[None, None, None]:
    """Lock both journals in stable path order to prevent cross-journal deadlocks."""
    paths = sorted({str(Path(path).resolve()) for path in database_paths})
    with ExitStack() as stack:
        for path in paths:
            stack.enter_context(journal_write_lock(path))
        yield

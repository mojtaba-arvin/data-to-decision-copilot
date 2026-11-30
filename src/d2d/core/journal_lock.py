"""Coordinate same-process and cross-process writers for append-only journals."""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Generator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import Any

try:
    import fcntl
except ImportError:  # pragma: no cover - exercised on Windows
    fcntl = None  # type: ignore[assignment]

try:
    import msvcrt as _msvcrt
except ImportError:  # pragma: no cover - exercised on POSIX
    _msvcrt = None

msvcrt_api: Any = _msvcrt

_THREAD_LOCKS: dict[str, threading.Lock] = {}
_THREAD_LOCKS_GUARD = threading.Lock()


def _thread_lock_for(path: Path) -> threading.Lock:
    key = str(path)
    with _THREAD_LOCKS_GUARD:
        lock = _THREAD_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _THREAD_LOCKS[key] = lock
        return lock


def _lock_path(database_path: str | Path) -> Path:
    database = Path(database_path).resolve()
    return database.with_name(f".{database.name}.rotation.lock")


@contextmanager
def journal_write_lock(database_path: str | Path) -> Generator[None]:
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
    thread_lock = _thread_lock_for(lock_path)
    with thread_lock:
        flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(lock_path, flags, 0o600)
        try:
            if fcntl is not None:
                fcntl.flock(descriptor, fcntl.LOCK_EX)
            elif msvcrt_api is not None:  # pragma: no cover - exercised on Windows
                if os.fstat(descriptor).st_size == 0:
                    os.write(descriptor, b"\0")
                while True:
                    try:
                        os.lseek(descriptor, 0, os.SEEK_SET)
                        msvcrt_api.locking(descriptor, msvcrt_api.LK_NBLCK, 1)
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
                elif msvcrt_api is not None:  # pragma: no cover - exercised on Windows
                    os.lseek(descriptor, 0, os.SEEK_SET)
                    msvcrt_api.locking(descriptor, msvcrt_api.LK_UNLCK, 1)
        finally:
            os.close(descriptor)


@contextmanager
def paired_journal_write_lock(
    database_paths: tuple[str | Path, str | Path],
) -> Generator[None]:
    """Lock both journals in stable path order to prevent cross-journal deadlocks."""
    paths = sorted({str(Path(path).resolve()) for path in database_paths})
    with ExitStack() as stack:
        for path in paths:
            stack.enter_context(journal_write_lock(path))
        yield

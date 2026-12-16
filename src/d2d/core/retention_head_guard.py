"""Durable local compare-and-swap for signed retention-anchor heads.

This guard provides atomic local state and cross-process writer serialization.
It is not a rollback-resistant boundary against a privileged host administrator.
"""
from __future__ import annotations

import json
import os
import stat
import tempfile
from pathlib import Path
from typing import Any, cast

from d2d.core.journal_lock import journal_write_lock
from d2d.core.retention_anchors import RetentionAnchorHead, RetentionAnchorHeadGuard


_SCHEMA_VERSION = 1


def _canonical(value: object) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def _fsync_directory(path: Path) -> None:
    if os.name == "nt":
        return
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


class FileRetentionAnchorHeadGuard(RetentionAnchorHeadGuard):
    """Persist the anchor head with atomic, durable, cross-process CAS semantics.

    The state file belongs inside the same independently protected trust
    directory as immutable signed anchors. Local file permissions and CAS
    prevent accidental/concurrent rollback, but a privileged host administrator
    can still restore an older copy of the entire directory.
    """

    def __init__(self, trust_directory: str | Path) -> None:
        supplied = Path(trust_directory)
        if not supplied.is_absolute() or supplied.is_symlink() or not supplied.is_dir():
            raise ValueError("trust_directory must be an existing absolute real directory")
        self.trust_directory = supplied.resolve(strict=True)
        directory_stat = self.trust_directory.stat()
        if directory_stat.st_mode & 0o022:
            raise ValueError("trust_directory must not be group- or world-writable")
        self._directory_identity = (directory_stat.st_dev, directory_stat.st_ino)
        self.path = self.trust_directory / "retention-anchor-head.json"
        if self.path.is_symlink():
            raise ValueError("retention anchor head must not be a symlink")
        if self.path.exists():
            if not self.path.is_file():
                raise ValueError("retention anchor head must be a regular file")
            if self.path.stat().st_mode & 0o022:
                raise ValueError("retention anchor head must not be group- or world-writable")

    def _validate_directory(self) -> None:
        if self.trust_directory.is_symlink() or not self.trust_directory.is_dir():
            raise ValueError("retention anchor trust directory changed or is unavailable")
        current = self.trust_directory.stat()
        if (current.st_dev, current.st_ino) != self._directory_identity:
            raise ValueError("retention anchor trust directory identity changed")
        if current.st_mode & 0o022:
            raise ValueError("trust_directory must not be group- or world-writable")

    def _read_unlocked(self) -> RetentionAnchorHead | None:
        self._validate_directory()
        if self.path.is_symlink():
            raise ValueError("retention anchor head must not be a symlink")
        try:
            descriptor = os.open(
                self.path,
                os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0),
            )
        except FileNotFoundError:
            return None
        try:
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode):
                raise ValueError("retention anchor head must be a regular file")
            if info.st_mode & 0o022:
                raise ValueError("retention anchor head must not be group- or world-writable")
            raw = os.read(descriptor, 1025)
        finally:
            os.close(descriptor)
        if len(raw) > 1024:
            raise ValueError("retention anchor head exceeds the size limit")
        try:
            document = json.loads(raw)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("retention anchor head is invalid JSON") from exc
        if not isinstance(document, dict) or raw != _canonical(document):
            raise ValueError("retention anchor head must be canonical JSON")
        value = cast(dict[str, Any], document)
        if set(value) != {"schema_version", "generation", "sha256"}:
            raise ValueError("retention anchor head fields are incomplete or unexpected")
        if type(value["schema_version"]) is not int or value["schema_version"] != _SCHEMA_VERSION:
            raise ValueError("unsupported retention anchor head schema version")
        generation = value["generation"]
        digest = value["sha256"]
        if isinstance(generation, bool) or not isinstance(generation, int):
            raise ValueError("retention anchor head generation must be an integer")
        if not isinstance(digest, str):
            raise ValueError("retention anchor head digest must be text")
        return RetentionAnchorHead(generation, digest)

    def _write_unlocked(self, head: RetentionAnchorHead) -> None:
        self._validate_directory()
        document = {
            "schema_version": _SCHEMA_VERSION,
            "generation": head.generation,
            "sha256": head.sha256,
        }
        raw = _canonical(document)
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=".retention-anchor-head-",
            suffix=".tmp",
            dir=self.trust_directory,
        )
        temporary = Path(temporary_name)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
            _fsync_directory(self.trust_directory)
        finally:
            temporary.unlink(missing_ok=True)

    def read_head(self) -> RetentionAnchorHead | None:
        self._validate_directory()
        with journal_write_lock(self.path):
            return self._read_unlocked()

    def compare_and_swap(
        self,
        expected: RetentionAnchorHead | None,
        replacement: RetentionAnchorHead,
    ) -> bool:
        if not isinstance(replacement, RetentionAnchorHead):
            raise TypeError("replacement must be a RetentionAnchorHead")
        if expected is not None and not isinstance(expected, RetentionAnchorHead):
            raise TypeError("expected must be a RetentionAnchorHead or None")
        required_generation = 1 if expected is None else expected.generation + 1
        if replacement.generation != required_generation:
            raise ValueError("replacement anchor-head generation must advance exactly once")
        self._validate_directory()
        with journal_write_lock(self.path):
            current = self._read_unlocked()
            if current == replacement:
                return True
            if current != expected:
                return False
            self._write_unlocked(replacement)
            return self._read_unlocked() == replacement


__all__ = ["FileRetentionAnchorHeadGuard"]

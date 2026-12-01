"""Optional age-based client-side encryption for runtime recovery bundles."""
from __future__ import annotations

import hashlib
import math
import os
import stat
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from d2d.core.archive_transport import ArchiveObjectDescriptor, verify_download


@dataclass(frozen=True, slots=True)
class EncryptedArchiveDescriptor:
    size_bytes: int
    sha256: str


def _regular_file(path: Path, label: str) -> None:
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"{label} must be an existing regular, non-symlink file")


def _publish_no_replace(temporary: Path, destination: Path) -> None:
    if destination.exists() or destination.is_symlink():
        raise FileExistsError("archive destination already exists")
    os.chmod(temporary, 0o600)
    os.link(temporary, destination)
    temporary.unlink()
    if os.name != "nt":
        descriptor = os.open(destination.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def _run_age(arguments: list[str], *, timeout_seconds: float) -> None:
    if (
        isinstance(timeout_seconds, bool)
        or not math.isfinite(timeout_seconds)
        or timeout_seconds <= 0
    ):
        raise ValueError("age operation timeout must be a finite positive number")
    try:
        result = subprocess.run(
            arguments,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=timeout_seconds,
            check=False,
        )
    except FileNotFoundError as error:
        raise RuntimeError("age executable is unavailable") from error
    except subprocess.TimeoutExpired as error:
        raise TimeoutError("age operation exceeded its configured deadline") from error
    if result.returncode != 0:
        raise RuntimeError("age operation failed; key material and subprocess output were suppressed")


def encrypt_archive(
    source: str | Path,
    destination: str | Path,
    *,
    recipient: str,
    timeout_seconds: float = 300,
    age_binary: str = "age",
) -> EncryptedArchiveDescriptor:
    """Encrypt for an externally managed age recipient and publish atomically."""
    supplied = Path(source)
    target = Path(destination)
    _regular_file(supplied, "archive source")
    if (
        not isinstance(recipient, str)
        or not recipient.startswith("age1")
        or any(character.isspace() for character in recipient)
    ):
        raise ValueError("age recipient must be a valid non-empty age1 recipient")
    if not target.parent.is_dir() or target.parent.is_symlink():
        raise ValueError("archive destination parent must be an existing real directory")
    if target.exists() or target.is_symlink():
        raise FileExistsError("archive destination already exists")
    with tempfile.TemporaryDirectory(prefix=".d2d-age-", dir=target.parent) as directory:
        temporary = Path(directory) / "encrypted.age"
        _run_age(
            [age_binary, "--encrypt", "--recipient", recipient, "--output", str(temporary), str(supplied)],
            timeout_seconds=timeout_seconds,
        )
        _regular_file(temporary, "encrypted archive")
        with temporary.open("rb+") as stream:
            os.fsync(stream.fileno())
            digest_state = hashlib.sha256()
            size = 0
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest_state.update(chunk)
                size += len(chunk)
        digest = digest_state.hexdigest()
        if size < 1:
            raise RuntimeError("age produced an empty encrypted archive")
        _publish_no_replace(temporary, target)
    return EncryptedArchiveDescriptor(size, digest)


def decrypt_archive(
    ciphertext: str | Path,
    destination: str | Path,
    *,
    identity_file: str | Path,
    expected_object: ArchiveObjectDescriptor,
    timeout_seconds: float = 300,
    age_binary: str = "age",
) -> None:
    """Verify downloaded ciphertext before decrypting with an external identity file."""
    supplied = Path(ciphertext)
    identity = Path(identity_file)
    target = Path(destination)
    _regular_file(supplied, "encrypted archive")
    _regular_file(identity, "age identity file")
    if os.name != "nt" and stat.S_IMODE(identity.stat().st_mode) & 0o077:
        raise PermissionError("age identity file permissions must exclude group and other access")
    if target.exists() or target.is_symlink():
        raise FileExistsError("decrypted archive destination already exists")
    verify_download(supplied, expected_object)
    if not target.parent.is_dir() or target.parent.is_symlink():
        raise ValueError("archive destination parent must be an existing real directory")
    with tempfile.TemporaryDirectory(prefix=".d2d-age-", dir=target.parent) as directory:
        temporary = Path(directory) / "decrypted.bundle"
        _run_age(
            [age_binary, "--decrypt", "--identity", str(identity), "--output", str(temporary), str(supplied)],
            timeout_seconds=timeout_seconds,
        )
        _regular_file(temporary, "decrypted archive")
        with temporary.open("rb+") as stream:
            os.fsync(stream.fileno())
        if temporary.stat().st_size < 1:
            raise RuntimeError("age produced an empty decrypted archive")
        _publish_no_replace(temporary, target)
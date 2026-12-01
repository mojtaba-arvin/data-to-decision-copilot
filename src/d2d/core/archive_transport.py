"""Provider-neutral transport contracts for optional encrypted off-host archives.

Concrete transports must keep credentials outside this interface, bound network
operations, publish immutable object versions, and clean partial uploads on
failure. Encryption is a separate boundary and must happen before upload.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

_SHA256 = re.compile(r"[0-9a-f]{64}\\Z")


class ArchiveTransportError(RuntimeError):
    """Base class for off-host transport failures safe to report to operators."""


class ArchiveTransportTransientError(ArchiveTransportError):
    """A bounded retry may succeed; the caller must apply its retry budget."""


class ArchiveTransportNotFoundError(ArchiveTransportError):
    """The requested immutable object or version does not exist."""


class ArchiveTransportIntegrityError(ArchiveTransportError):
    """The downloaded object does not match its independently recorded identity."""


@dataclass(frozen=True, slots=True)
class ArchiveObjectDescriptor:
    """Immutable identity and integrity metadata for one remote object version."""

    object_key: str
    version_id: str
    size_bytes: int
    sha256: str

    def __post_init__(self) -> None:
        if (
            not isinstance(self.object_key, str)
            or not self.object_key
            or self.object_key.startswith("/")
            or any(part in {"", ".", ".."} for part in self.object_key.split("/"))
            or any(ord(character) < 32 for character in self.object_key)
        ):
            raise ValueError("archive object key must be a normalized relative key")
        if not isinstance(self.version_id, str) or not self.version_id.strip():
            raise ValueError("archive object version ID is required")
        if isinstance(self.size_bytes, bool) or not isinstance(self.size_bytes, int) or self.size_bytes < 1:
            raise ValueError("archive object size must be a positive integer")
        if not isinstance(self.sha256, str) or not _SHA256.fullmatch(self.sha256):
            raise ValueError("archive object SHA-256 must be lowercase hexadecimal")


class ArchiveTransport(Protocol):
    """Bounded immutable-object transport implemented by an optional provider."""

    def upload(
        self,
        source: Path,
        object_key: str,
        *,
        expected_sha256: str,
        timeout_seconds: float,
    ) -> ArchiveObjectDescriptor:
        """Upload exact bytes and return the immutable version actually committed.

        Implementations must not report success until the remote object is
        committed and its size/digest identity is available. Interrupted
        multipart uploads must be cleaned up or surfaced for bounded cleanup.
        """
        ...

    def inspect(
        self,
        object_key: str,
        *,
        version_id: str | None = None,
        timeout_seconds: float,
    ) -> ArchiveObjectDescriptor | None:
        """Inspect the current or explicitly requested immutable object version."""
        ...

    def download(
        self,
        object_key: str,
        destination: Path,
        *,
        version_id: str,
        timeout_seconds: float,
    ) -> ArchiveObjectDescriptor:
        """Download one exact object version to a fresh destination without overwrite."""
        ...


def verify_download(
    path: str | Path,
    descriptor: ArchiveObjectDescriptor,
) -> None:
    """Verify ciphertext bytes before any decryption or archive parsing."""
    supplied = Path(path)
    if supplied.is_symlink() or not supplied.is_file():
        raise ArchiveTransportIntegrityError(
            "downloaded archive must be an existing regular, non-symlink file"
        )
    digest = hashlib.sha256()
    with supplied.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    if supplied.stat().st_size != descriptor.size_bytes or digest.hexdigest() != descriptor.sha256:
        raise ArchiveTransportIntegrityError(
            "downloaded archive size or SHA-256 does not match the remote object descriptor"
        )

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from d2d.core.archive_transport import (
    ArchiveObjectDescriptor,
    ArchiveTransportIntegrityError,
    verify_download,
)


def _descriptor(data: bytes, *, object_key: str = "runtime/backup.age") -> ArchiveObjectDescriptor:
    return ArchiveObjectDescriptor(
        object_key=object_key,
        version_id="immutable-version-1",
        size_bytes=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
    )


@pytest.mark.parametrize(
    "object_key",
    ["/absolute/object", "../escape", "runtime/../escape", "runtime//empty", "runtime/./dot"],
)
def test_archive_object_descriptor_rejects_unsafe_keys(object_key: str) -> None:
    with pytest.raises(ValueError, match="normalized relative key"):
        ArchiveObjectDescriptor(
            object_key=object_key,
            version_id="version-1",
            size_bytes=1,
            sha256="a" * 64,
        )


def test_archive_object_descriptor_rejects_invalid_size_and_digest() -> None:
    with pytest.raises(ValueError, match="positive integer"):
        ArchiveObjectDescriptor(
            object_key="runtime/backup.age",
            version_id="version-1",
            size_bytes=True,
            sha256="a" * 64,
        )
    with pytest.raises(ValueError, match="lowercase hexadecimal"):
        ArchiveObjectDescriptor(
            object_key="runtime/backup.age",
            version_id="version-1",
            size_bytes=1,
            sha256="A" * 64,
        )


def test_verify_download_checks_ciphertext_size_and_digest(tmp_path: Path) -> None:
    payload = b"encrypted recovery payload"
    downloaded = tmp_path / "backup.age"
    downloaded.write_bytes(payload)

    verify_download(downloaded, _descriptor(payload))

    downloaded.write_bytes(payload + b"tampered")
    with pytest.raises(ArchiveTransportIntegrityError, match="size or SHA-256"):
        verify_download(downloaded, _descriptor(payload))


def test_verify_download_rejects_symlink(tmp_path: Path) -> None:
    payload = tmp_path / "payload.age"
    payload.write_bytes(b"ciphertext")
    link = tmp_path / "download.age"
    try:
        link.symlink_to(payload)
    except (NotImplementedError, OSError):
        pytest.skip("symlinks are unavailable on this platform")

    with pytest.raises(ArchiveTransportIntegrityError, match="non-symlink"):
        verify_download(link, _descriptor(b"ciphertext"))

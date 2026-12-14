from __future__ import annotations

import hashlib
import io
import tarfile
from pathlib import Path

import pytest

from scripts.verify_prior_release_schema_fixtures import (
    extract_archive_safely,
    verify_checksum,
)


def test_fixture_checksum_requires_exact_archive_bytes_and_name(tmp_path: Path) -> None:
    archive = tmp_path / "release-schema-fixtures-v0.1.0.tar.gz"
    archive.write_bytes(b"fixture archive")
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    checksum = tmp_path / f"{archive.name}.sha256"
    checksum.write_text(f"{digest}  {archive.name}\n", encoding="utf-8")

    verify_checksum(archive, checksum)

    archive.write_bytes(b"substituted archive")
    with pytest.raises(ValueError, match="SHA-256"):
        verify_checksum(archive, checksum)


def test_fixture_checksum_rejects_sidecar_for_another_filename(tmp_path: Path) -> None:
    archive = tmp_path / "release-schema-fixtures-v0.1.0.tar.gz"
    archive.write_bytes(b"fixture archive")
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    checksum = tmp_path / f"{archive.name}.sha256"
    checksum.write_text(f"{digest}  another.tar.gz\n", encoding="utf-8")

    with pytest.raises(ValueError, match="different archive"):
        verify_checksum(archive, checksum)


def test_fixture_extraction_rejects_path_traversal(tmp_path: Path) -> None:
    archive = tmp_path / "malicious.tar.gz"
    payload = b"must not escape"
    with tarfile.open(archive, "w:gz") as bundle:
        member = tarfile.TarInfo("../outside.txt")
        member.size = len(payload)
        bundle.addfile(member, io.BytesIO(payload))

    destination = tmp_path / "extracted"
    with pytest.raises(ValueError, match="path traversal"):
        extract_archive_safely(archive, destination)

    assert not (tmp_path / "outside.txt").exists()


def test_fixture_extraction_rejects_symbolic_links(tmp_path: Path) -> None:
    archive = tmp_path / "symlink.tar.gz"
    with tarfile.open(archive, "w:gz") as bundle:
        member = tarfile.TarInfo("manifest.json")
        member.type = tarfile.SYMTYPE
        member.linkname = "../../outside"
        bundle.addfile(member)

    with pytest.raises(ValueError, match="regular files and directories"):
        extract_archive_safely(archive, tmp_path / "extracted")

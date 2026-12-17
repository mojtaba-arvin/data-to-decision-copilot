from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest

from d2d.storage.postgres_outbox import (
    ArtifactFileConflictError,
    FilesystemArtifactStore,
)


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_filesystem_artifact_store_stages_and_publishes_immutably(
    tmp_path: Path,
) -> None:
    store = FilesystemArtifactStore(tmp_path / "outbox")
    source = tmp_path / "source.bin"
    source.write_bytes(b"immutable payload")
    digest = _digest(source)

    staged = store.stage(
        "tenant-a", "event-1", "segments/segment.bin", source,
        expected_sha256=digest,
    )
    assert staged.is_file()
    assert store.verify_staged("tenant-a", "event-1", "segments/segment.bin", digest)

    assert store.publish(
        "tenant-a", "event-1", "segments/segment.bin", expected_sha256=digest
    )
    assert not store.publish(
        "tenant-a", "event-1", "segments/segment.bin", expected_sha256=digest
    )
    assert store.verify_published("tenant-a", "segments/segment.bin", digest)


def test_filesystem_artifact_store_never_overwrites_conflicting_bytes(
    tmp_path: Path,
) -> None:
    store = FilesystemArtifactStore(tmp_path / "outbox")
    first = tmp_path / "first.bin"
    second = tmp_path / "second.bin"
    first.write_bytes(b"first immutable payload")
    second.write_bytes(b"different immutable payload")

    first_digest = _digest(first)
    second_digest = _digest(second)
    store.stage(
        "tenant-a", "event-1", "manifests/current.json", first,
        expected_sha256=first_digest,
    )
    store.publish(
        "tenant-a", "event-1", "manifests/current.json",
        expected_sha256=first_digest,
    )

    store.stage(
        "tenant-a", "event-2", "manifests/current.json", second,
        expected_sha256=second_digest,
    )
    with pytest.raises(ArtifactFileConflictError):
        store.publish(
            "tenant-a", "event-2", "manifests/current.json",
            expected_sha256=second_digest,
        )


def test_filesystem_artifact_store_rejects_traversal_and_symlink_paths(
    tmp_path: Path,
) -> None:
    store = FilesystemArtifactStore(tmp_path / "outbox")
    source = tmp_path / "source.bin"
    source.write_bytes(b"safe")
    digest = _digest(source)

    with pytest.raises(ValueError, match="relative POSIX path"):
        store.stage(
            "tenant-a", "event-1", "../escape.bin", source,
            expected_sha256=digest,
        )

    tenant_root = store.root / "tenant-a"
    tenant_root.mkdir(mode=0o700, exist_ok=True)
    outside = tmp_path / "outside"
    outside.mkdir(mode=0o700)
    (tenant_root / "linked").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match="symlink"):
        store.artifact_key_for_target(
            "tenant-a", tenant_root / "linked" / "artifact.bin"
        )


def test_filesystem_artifact_store_reports_staged_and_published_orphans(
    tmp_path: Path,
) -> None:
    store = FilesystemArtifactStore(tmp_path / "outbox")
    source = tmp_path / "orphan.bin"
    source.write_bytes(b"orphaned bytes")
    digest = _digest(source)
    store.stage(
        "tenant-a", "orphan-event", "orphan.bin", source,
        expected_sha256=digest,
    )
    store.publish(
        "tenant-a", "orphan-event", "orphan.bin", expected_sha256=digest
    )

    staged, published = store.scan_orphans(
        "tenant-a", known_staged_keys=set(), known_artifact_keys=set()
    )
    assert any("orphan-event/orphan.bin" in key for key in staged)
    assert "orphan.bin" in published
    assert store.published_path("tenant-a", "orphan.bin").is_file()


def test_filesystem_artifact_store_requires_owner_private_root(
    tmp_path: Path,
) -> None:
    root = tmp_path / "shared-root"
    root.mkdir(mode=0o755)
    os.chmod(root, 0o755)
    with pytest.raises(ValueError, match="owner-private"):
        FilesystemArtifactStore(root)

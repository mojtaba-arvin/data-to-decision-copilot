import errno
import json
import os
import shutil
from pathlib import Path

import pytest

from d2d.core.archive_copy_verification import verify_archive_copies
from d2d.core.decision_trace_store import SQLiteDecisionTraceStore
from d2d.core.evidence_store import SQLiteEvidenceStore
from d2d.core.journal_restore import backup_paired_journals


def _archive_pair(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    evidence = root / "evidence.sqlite"
    traces = root / "traces.sqlite"
    SQLiteEvidenceStore(evidence)
    SQLiteDecisionTraceStore(traces)
    archive = root / "archive"
    backup_paired_journals(evidence, traces, archive)
    return archive


def _registry(path: Path, copies: list[dict[str, str]], **overrides: object) -> Path:
    document: dict[str, object] = {
        "schema_version": 1,
        "minimum_verified_copies": 2,
        "require_distinct_devices": False,
        "require_distinct_failure_domains": True,
        "copies": copies,
    }
    document.update(overrides)
    path.write_text(json.dumps(document), encoding="utf-8")
    path.chmod(0o600)
    return path


def test_archive_copy_verification_publishes_immutable_evidence_and_does_not_mutate_copies(
    tmp_path: Path,
) -> None:
    primary = _archive_pair(tmp_path / "primary")
    secondary = tmp_path / "secondary"
    shutil.copytree(primary, secondary / "archive")
    secondary_archive = secondary / "archive"

    before = {
        path.relative_to(primary): path.read_bytes()
        for path in primary.rglob("*")
        if path.is_file()
    }
    registry = _registry(
        tmp_path / "registry.json",
        [
            {
                "copy_id": "primary",
                "archive_root": str(primary),
                "failure_domain": "rack-a",
                "placement_claim": "primary",
            },
            {
                "copy_id": "secondary",
                "archive_root": str(secondary_archive),
                "failure_domain": "rack-b",
                "placement_claim": "local",
            },
        ],
    )
    evidence_dir = tmp_path / "verification-evidence"
    evidence_dir.mkdir()

    report = verify_archive_copies(registry, evidence_dir)

    after = {
        path.relative_to(primary): path.read_bytes()
        for path in primary.rglob("*")
        if path.is_file()
    }
    document = json.loads(Path(report.evidence_path).read_text(encoding="utf-8"))
    assert report.copies_verified == 2
    assert report.segments_verified == 4
    assert report.evidence_records_written == 4
    assert [item["copy_id"] for item in document["copies"]] == ["primary", "secondary"]
    assert all(item["offsite_independently_verified"] is False for item in document["copies"])
    assert after == before


def test_archive_copy_verification_rejects_same_device_by_default(tmp_path: Path) -> None:
    primary = _archive_pair(tmp_path / "primary")
    secondary = tmp_path / "secondary"
    shutil.copytree(primary, secondary / "archive")
    registry = _registry(
        tmp_path / "registry.json",
        [
            {
                "copy_id": "primary",
                "archive_root": str(primary),
                "failure_domain": "rack-a",
                "placement_claim": "primary",
            },
            {
                "copy_id": "secondary",
                "archive_root": str(secondary / "archive"),
                "failure_domain": "rack-b",
                "placement_claim": "local",
            },
        ],
        require_distinct_devices=True,
    )
    evidence_dir = tmp_path / "verification-evidence"
    evidence_dir.mkdir()

    with pytest.raises(ValueError, match="share a filesystem device"):
        verify_archive_copies(registry, evidence_dir)

    assert list(evidence_dir.iterdir()) == []


def test_archive_copy_verification_rejects_corrupt_or_different_copy(tmp_path: Path) -> None:
    primary = _archive_pair(tmp_path / "primary")
    secondary = tmp_path / "secondary"
    shutil.copytree(primary, secondary / "archive")
    artifact = next((secondary / "archive").rglob("*.sqlite"))
    corrupted = bytearray(artifact.read_bytes())
    corrupted[-1] ^= 0x01
    artifact.write_bytes(corrupted)
    registry = _registry(
        tmp_path / "registry.json",
        [
            {
                "copy_id": "primary",
                "archive_root": str(primary),
                "failure_domain": "rack-a",
                "placement_claim": "primary",
            },
            {
                "copy_id": "secondary",
                "archive_root": str(secondary / "archive"),
                "failure_domain": "rack-b",
                "placement_claim": "local",
            },
        ],
    )
    evidence_dir = tmp_path / "verification-evidence"
    evidence_dir.mkdir()

    with pytest.raises(ValueError, match="digest"):
        verify_archive_copies(registry, evidence_dir)

    assert list(evidence_dir.iterdir()) == []


def test_archive_copy_verification_rejects_symlink_copy_root(tmp_path: Path) -> None:
    primary = _archive_pair(tmp_path / "primary")
    alias = tmp_path / "alias"
    alias.symlink_to(primary, target_is_directory=True)
    registry = _registry(
        tmp_path / "registry.json",
        [
            {
                "copy_id": "primary",
                "archive_root": str(primary),
                "failure_domain": "rack-a",
                "placement_claim": "primary",
            },
            {
                "copy_id": "secondary",
                "archive_root": str(alias),
                "failure_domain": "rack-b",
                "placement_claim": "local",
            },
        ],
    )
    evidence_dir = tmp_path / "verification-evidence"
    evidence_dir.mkdir()

    with pytest.raises(ValueError, match="existing real directory"):
        verify_archive_copies(registry, evidence_dir)


def test_archive_copy_verification_disk_full_does_not_publish_evidence(tmp_path: Path) -> None:
    primary = _archive_pair(tmp_path / "primary")
    secondary = tmp_path / "secondary"
    shutil.copytree(primary, secondary / "archive")
    registry = _registry(
        tmp_path / "registry.json",
        [
            {
                "copy_id": "primary",
                "archive_root": str(primary),
                "failure_domain": "rack-a",
                "placement_claim": "primary",
            },
            {
                "copy_id": "secondary",
                "archive_root": str(secondary / "archive"),
                "failure_domain": "rack-b",
                "placement_claim": "local",
            },
        ],
    )
    evidence_dir = tmp_path / "verification-evidence"
    evidence_dir.mkdir()

    def disk_full(point: str) -> None:
        if point == "before_evidence_publish":
            raise OSError(errno.ENOSPC, "simulated verification evidence disk full")

    with pytest.raises(OSError) as error:
        verify_archive_copies(registry, evidence_dir, fault_injector=disk_full)

    assert error.value.errno == errno.ENOSPC
    assert list(evidence_dir.iterdir()) == []



@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits are not enforced on Windows")
def test_archive_copy_verification_rejects_unsafe_copy_permissions(tmp_path: Path) -> None:
    primary = _archive_pair(tmp_path / "primary")
    secondary = tmp_path / "secondary"
    shutil.copytree(primary, secondary / "archive")
    primary.chmod(0o777)
    registry = _registry(
        tmp_path / "registry.json",
        [
            {
                "copy_id": "primary",
                "archive_root": str(primary),
                "failure_domain": "rack-a",
                "placement_claim": "primary",
            },
            {
                "copy_id": "secondary",
                "archive_root": str(secondary / "archive"),
                "failure_domain": "rack-b",
                "placement_claim": "local",
            },
        ],
    )
    evidence_dir = tmp_path / "verification-evidence"
    evidence_dir.mkdir()

    with pytest.raises(PermissionError, match="group/other writable"):
        verify_archive_copies(registry, evidence_dir)


def test_archive_copy_verification_publication_failure_cleans_temporary_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    primary = _archive_pair(tmp_path / "primary")
    secondary = tmp_path / "secondary"
    shutil.copytree(primary, secondary / "archive")
    registry = _registry(
        tmp_path / "registry.json",
        [
            {
                "copy_id": "primary",
                "archive_root": str(primary),
                "failure_domain": "rack-a",
                "placement_claim": "primary",
            },
            {
                "copy_id": "secondary",
                "archive_root": str(secondary / "archive"),
                "failure_domain": "rack-b",
                "placement_claim": "local",
            },
        ],
    )
    evidence_dir = tmp_path / "verification-evidence"
    evidence_dir.mkdir()

    def fail_link(source: Path, destination: Path) -> None:
        raise OSError(errno.ENOSPC, "simulated verification publication disk full")

    monkeypatch.setattr("d2d.core.archive_copy_verification.os.link", fail_link)

    with pytest.raises(OSError) as error:
        verify_archive_copies(registry, evidence_dir)

    assert error.value.errno == errno.ENOSPC
    assert list(evidence_dir.iterdir()) == []



def test_archive_copy_verification_rejects_missing_paired_chain(tmp_path: Path) -> None:
    primary = _archive_pair(tmp_path / "primary")
    secondary = tmp_path / "secondary"
    shutil.copytree(primary, secondary / "archive")
    shutil.rmtree(secondary / "archive" / "traces")
    registry = _registry(
        tmp_path / "registry.json",
        [
            {
                "copy_id": "primary",
                "archive_root": str(primary),
                "failure_domain": "rack-a",
                "placement_claim": "primary",
            },
            {
                "copy_id": "secondary",
                "archive_root": str(secondary / "archive"),
                "failure_domain": "rack-b",
                "placement_claim": "local",
            },
        ],
    )
    evidence_dir = tmp_path / "verification-evidence"
    evidence_dir.mkdir()

    with pytest.raises(ValueError, match="decision_trace archive contains no segment manifests"):
        verify_archive_copies(registry, evidence_dir)

    assert list(evidence_dir.iterdir()) == []


def test_archive_copy_verification_rejects_nested_archive_roots(tmp_path: Path) -> None:
    primary = _archive_pair(tmp_path / "primary")
    registry = _registry(
        tmp_path / "registry.json",
        [
            {
                "copy_id": "primary",
                "archive_root": str(primary),
                "failure_domain": "rack-a",
                "placement_claim": "primary",
            },
            {
                "copy_id": "secondary",
                "archive_root": str(primary / "evidence"),
                "failure_domain": "rack-b",
                "placement_claim": "local",
            },
        ],
    )
    evidence_dir = tmp_path / "verification-evidence"
    evidence_dir.mkdir()

    with pytest.raises(ValueError, match="must not be nested"):
        verify_archive_copies(registry, evidence_dir)

    assert list(evidence_dir.iterdir()) == []



def test_archive_copy_verification_rejects_same_path_alias(tmp_path: Path) -> None:
    primary = _archive_pair(tmp_path / "primary")
    registry = _registry(
        tmp_path / "registry.json",
        [
            {
                "copy_id": "primary",
                "archive_root": str(primary),
                "failure_domain": "rack-a",
                "placement_claim": "primary",
            },
            {
                "copy_id": "secondary",
                "archive_root": str(primary),
                "failure_domain": "rack-b",
                "placement_claim": "local",
            },
        ],
    )
    evidence_dir = tmp_path / "verification-evidence"
    evidence_dir.mkdir()

    with pytest.raises(ValueError, match="path or filesystem aliases"):
        verify_archive_copies(registry, evidence_dir)


def test_archive_copy_verification_rejects_duplicate_failure_domain(
    tmp_path: Path,
) -> None:
    primary = _archive_pair(tmp_path / "primary")
    secondary = tmp_path / "secondary"
    shutil.copytree(primary, secondary / "archive")
    registry = _registry(
        tmp_path / "registry.json",
        [
            {
                "copy_id": "primary",
                "archive_root": str(primary),
                "failure_domain": "rack-a",
                "placement_claim": "primary",
            },
            {
                "copy_id": "secondary",
                "archive_root": str(secondary / "archive"),
                "failure_domain": "RACK-A",
                "placement_claim": "local",
            },
        ],
    )
    evidence_dir = tmp_path / "verification-evidence"
    evidence_dir.mkdir()

    with pytest.raises(ValueError, match="distinct failure domains"):
        verify_archive_copies(registry, evidence_dir)


def test_archive_copy_verification_rejects_different_valid_segment_inventories(
    tmp_path: Path,
) -> None:
    primary = _archive_pair(tmp_path / "primary")
    secondary = _archive_pair(tmp_path / "secondary")
    registry = _registry(
        tmp_path / "registry.json",
        [
            {
                "copy_id": "primary",
                "archive_root": str(primary),
                "failure_domain": "rack-a",
                "placement_claim": "primary",
            },
            {
                "copy_id": "secondary",
                "archive_root": str(secondary),
                "failure_domain": "rack-b",
                "placement_claim": "local",
            },
        ],
    )
    evidence_dir = tmp_path / "verification-evidence"
    evidence_dir.mkdir()

    with pytest.raises(ValueError, match="identical verified segments"):
        verify_archive_copies(registry, evidence_dir)

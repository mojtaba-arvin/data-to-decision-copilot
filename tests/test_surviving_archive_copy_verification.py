from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from d2d.core.archive_copy_verification import verify_surviving_archive_copies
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
    for manifest in archive.rglob("*.manifest.json"):
        document = json.loads(manifest.read_text(encoding="utf-8"))
        document["format_version"] = 3
        document["rotation_id"] = "a" * 32
        document["created_at_utc"] = "2026-12-01T10:00:00Z"
        payload = {key: value for key, value in document.items() if key != "manifest_sha256"}
        canonical = json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
        document["manifest_sha256"] = hashlib.sha256(canonical).hexdigest()
        manifest.write_text(
            json.dumps(
                document,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            )
            + "\n",
            encoding="utf-8",
        )
    return archive


def _registry(path: Path, copies: list[dict[str, str]]) -> Path:
    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "minimum_verified_copies": 2,
                "require_distinct_devices": False,
                "require_distinct_failure_domains": True,
                "copies": copies,
            }
        ),
        encoding="utf-8",
    )
    path.chmod(0o600)
    return path


def _intent(primary: Path, surviving_ids: tuple[str, ...]) -> SimpleNamespace:
    segments: list[SimpleNamespace] = []
    for manifest in primary.rglob("*.manifest.json"):
        document = json.loads(manifest.read_text(encoding="utf-8"))
        segments.append(
            SimpleNamespace(
                kind=document["journal_kind"],
                segment_id=document["segment_id"],
                sha256=document["database_sha256"],
                sequence_start=document["first_sequence"],
                sequence_end=document["last_sequence"],
            )
        )
    domains = {"primary": "rack-a", "secondary": "rack-b", "tertiary": "rack-c"}
    return SimpleNamespace(
        deletion_id="delete-pair-001",
        pair_id="a" * 32,
        segments=tuple(segments),
        surviving_copies=tuple(
            SimpleNamespace(
                copy_id=copy_id,
                failure_domain=domains[copy_id],
                verification_sha256="a" * 64,
            )
            for copy_id in surviving_ids
        ),
    )


def _setup(tmp_path: Path):
    primary = _archive_pair(tmp_path / "primary")
    secondary = tmp_path / "secondary" / "archive"
    tertiary = tmp_path / "tertiary" / "archive"
    secondary.parent.mkdir(parents=True)
    tertiary.parent.mkdir(parents=True)
    shutil.copytree(primary, secondary)
    shutil.copytree(primary, tertiary)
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
            {
                "copy_id": "tertiary",
                "archive_root": str(tertiary),
                "failure_domain": "rack-c",
                "placement_claim": "local",
            },
        ],
    )
    evidence = tmp_path / "verification-evidence"
    evidence.mkdir()
    return primary, secondary, tertiary, registry, evidence


def test_surviving_copy_verifier_excludes_only_primary_and_publishes_fresh_evidence(
    tmp_path: Path,
) -> None:
    primary, _secondary, _tertiary, registry, evidence = _setup(tmp_path)
    intent = _intent(primary, ("secondary", "tertiary"))

    report = verify_surviving_archive_copies(registry, evidence, intent)

    document = json.loads(Path(report.evidence_path).read_text(encoding="utf-8"))
    assert report.excluded_primary_copy_id == "primary"
    assert report.copies_verified == 2
    assert report.segments_verified == 4
    assert document["event"] == "surviving_archive_copy_verification"
    assert document["deletion_id"] == "delete-pair-001"
    assert document["pair_id"] == "a" * 32
    assert document["excluded_primary_copy_id"] == "primary"
    assert {item["copy_id"] for item in document["copies"]} == {"secondary", "tertiary"}
    assert len(document["target_segments"]) == 2
    assert document["prior_verification_evidence_sha256"] == ["a" * 64]


def test_surviving_copy_verifier_rejects_primary_in_surviving_intent(tmp_path: Path) -> None:
    primary, _secondary, _tertiary, registry, evidence = _setup(tmp_path)
    intent = _intent(primary, ("primary", "secondary"))

    with pytest.raises(ValueError, match="cannot be listed as a surviving copy"):
        verify_surviving_archive_copies(registry, evidence, intent)

    assert list(evidence.iterdir()) == []


def test_surviving_copy_verifier_rejects_changed_target_segment_identity(tmp_path: Path) -> None:
    primary, _secondary, _tertiary, registry, evidence = _setup(tmp_path)
    intent = _intent(primary, ("secondary", "tertiary"))
    first = intent.segments[0]
    intent.segments = (
        SimpleNamespace(
            kind=first.kind,
            segment_id=first.segment_id,
            sha256="f" * 64,
            sequence_start=first.sequence_start,
            sequence_end=first.sequence_end,
        ),
        *intent.segments[1:],
    )

    with pytest.raises(ValueError, match="exact deletion intent"):
        verify_surviving_archive_copies(registry, evidence, intent)

    assert list(evidence.iterdir()) == []


def test_surviving_copy_verifier_rejects_mismatched_surviving_copy_set(tmp_path: Path) -> None:
    primary, _secondary, _tertiary, registry, evidence = _setup(tmp_path)
    intent = _intent(primary, ("secondary",))

    with pytest.raises(ValueError, match="identities do not match"):
        verify_surviving_archive_copies(registry, evidence, intent)

    assert list(evidence.iterdir()) == []



def test_surviving_copy_verifier_rejects_rotation_id_mismatch(tmp_path: Path) -> None:
    primary, _secondary, _tertiary, registry, evidence = _setup(tmp_path)
    intent = _intent(primary, ("secondary", "tertiary"))
    intent.pair_id = "b" * 32

    with pytest.raises(ValueError, match="exact deletion intent"):
        verify_surviving_archive_copies(registry, evidence, intent)

    assert list(evidence.iterdir()) == []

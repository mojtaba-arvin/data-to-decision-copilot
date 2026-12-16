from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal

import pytest

from d2d.core.journal_chain import ArchiveSegmentMetadata
from d2d.core.retention_anchors import RetentionAnchor
from d2d.core.retention_audit import RetentionAnchorIdentity
from d2d.core.retention_policy import RETENTION_POLICY_SCHEMA_VERSION, RetentionPolicy
from d2d.core.retention_runtime import (
    build_next_retention_anchor,
    build_retention_review_from_verified_metadata,
    discover_archive_segments,
)


def _policy() -> RetentionPolicy:
    return RetentionPolicy.from_document(
        {
            "schema_version": RETENTION_POLICY_SCHEMA_VERSION,
            "policy_id": "local-policy",
            "revision": 1,
            "minimum_age_seconds": 86_400,
            "minimum_verified_copies": 2,
            "verification_max_age_seconds": 3_600,
            "require_distinct_failure_domains": True,
            "automatic_deletion_enabled": False,
            "legal_hold_pair_ids": [],
        }
    )


def _metadata(
    segment_id: str,
    kind: Literal["evidence", "decision_trace"],
    rotation_id: str | None,
    created_at: str | None,
    first: int,
    last: int,
) -> ArchiveSegmentMetadata:
    return ArchiveSegmentMetadata(
        segment_id=segment_id,
        journal_kind=kind,
        first_sequence=first,
        last_sequence=last,
        manifest_sha256=(segment_id[0].lower() if segment_id else "a") * 64,
        rotation_id=rotation_id,
        created_at_utc=created_at,
    )


def _fixture(now: datetime) -> tuple[Any, Any, Any, Any, Any]:
    old_id = "a" * 32
    next_id = "b" * 32
    old_time = (now - timedelta(days=3)).isoformat().replace("+00:00", "Z")
    next_time = (now - timedelta(days=2)).isoformat().replace("+00:00", "Z")
    evidence = (
        _metadata("evidence-old", "evidence", old_id, old_time, 1, 10),
        _metadata("evidence-next", "evidence", next_id, next_time, 11, 20),
    )
    traces = (
        _metadata("trace-old", "decision_trace", old_id, old_time, 1, 5),
        _metadata("trace-next", "decision_trace", next_id, next_time, 6, 10),
    )
    anchor = SimpleNamespace(
        document={
            "pair_id": old_id,
            "surviving_copies": [
                {"copy_id": "copy-b", "failure_domain": "host-b", "verification_evidence_sha256": "d" * 64},
                {"copy_id": "copy-c", "failure_domain": "host-c", "verification_evidence_sha256": "d" * 64},
            ],
            "journals": {
                "evidence": {
                    "first_retained_segment_id": "evidence-old",
                    "first_retained_first_sequence": 1,
                    "first_retained_last_sequence": 10,
                },
                "decision_trace": {
                    "first_retained_segment_id": "trace-old",
                    "first_retained_first_sequence": 1,
                    "first_retained_last_sequence": 5,
                },
            },
        }
    )
    identity = RetentionAnchorIdentity(
        anchor_id="anchor-current",
        generation=1,
        sha256="c" * 64,
        previous_anchor_sha256=None,
        verification_evidence_sha256="d" * 64,
    )
    indexed: dict[str, tuple[Literal["evidence", "decision_trace"], Path, Path, dict[str, Any]]] = {}
    for item in (*evidence, *traces):
        indexed[item.segment_id] = (
            item.journal_kind,
            Path(f"/archive/{item.segment_id}.sqlite"),
            Path(f"/archive/{item.segment_id}.manifest.json"),
            {
                "database_sha256": "e" * 64,
                "manifest_sha256": item.manifest_sha256,
                "first_sequence": item.first_sequence,
                "last_sequence": item.last_sequence,
                "first_previous_sha256": (
                    "0" * 64 if item.first_sequence == 1 else "3" * 64
                ),
                "previous_manifest_sha256": (
                    "0" * 64
                    if item.first_sequence == 1
                    else ("e" * 64 if item.journal_kind == "evidence" else "t" * 64)
                ),
                "last_entry_sha256": "3" * 64,
            },
        )
    copies = [
        {"copy_id": "primary", "placement_claim": "primary", "failure_domain": "host-a", "verified_at_utc": now.isoformat().replace("+00:00", "Z")},
        {"copy_id": "copy-b", "placement_claim": "local", "failure_domain": "host-b", "verified_at_utc": now.isoformat().replace("+00:00", "Z")},
        {"copy_id": "copy-c", "placement_claim": "local", "failure_domain": "host-c", "verified_at_utc": now.isoformat().replace("+00:00", "Z")},
    ]
    reports: dict[str, Any] = {
        "evidence": SimpleNamespace(segment_metadata=evidence),
        "decision_trace": SimpleNamespace(segment_metadata=traces),
    }
    return anchor, identity, reports, indexed, copies


def test_review_builds_only_oldest_complete_pair_and_keeps_deletion_disabled(tmp_path: Path) -> None:
    now = datetime(2026, 12, 16, 0, 0, tzinfo=UTC)
    anchor, identity, reports, indexed, copies = _fixture(now)

    review = build_retention_review_from_verified_metadata(
        policy=_policy(),
        now=now,
        anchor=anchor,
        anchor_identity=identity,
        reports=reports,
        indexed=indexed,
        copies=copies,
        evidence_path=tmp_path / "copy-evidence.json",
        evidence_digest="f" * 64,
        primary_root=tmp_path,
    )

    assert review.candidate is not None
    assert review.candidate.pair_id == "a" * 32
    assert review.candidate.evidence_segment_ids == ("evidence-old",)
    assert review.candidate.decision_trace_segment_ids == ("trace-old",)
    assert {item.copy_id for item in review.candidate.surviving_copies} == {"copy-b", "copy-c"}
    assert review.assessment is not None
    assert review.assessment.eligible_for_review is True
    assert review.assessment.deletion_permitted is False
    assert review.blockers == ("automatic_deletion_disabled",)
    assert {item.segment_id for item in review.segments} == {"evidence-old", "trace-old"}


def test_next_anchor_uses_exact_verified_successor_pair_and_copy_evidence(
    tmp_path: Path,
) -> None:
    now = datetime(2026, 12, 16, 0, 0, tzinfo=UTC)
    source_anchor, _old_identity, reports, indexed, copies = _fixture(now)
    journals = {}
    for kind, journal in source_anchor.document["journals"].items():
        journals[kind] = {
            "last_pruned_sequence": 0,
            "last_pruned_entry_sha256": "0" * 64,
            "last_pruned_manifest_sha256": "0" * 64,
            "first_retained_segment_id": journal["first_retained_segment_id"],
            "first_retained_first_sequence": journal["first_retained_first_sequence"],
            "first_retained_last_sequence": journal["first_retained_last_sequence"],
            "first_previous_sha256": "0" * 64,
            "previous_manifest_sha256": "0" * 64,
        }
    current_anchor = RetentionAnchor(
        {
            "format_version": 1,
            "anchor_id": "anchor-current",
            "generation": 1,
            "previous_anchor_sha256": None,
            "pair_id": "a" * 32,
            "verified_at_utc": now.isoformat().replace("+00:00", "Z"),
            "verification_evidence_sha256": "d" * 64,
            "verifier_version": "test",
            "surviving_copies": [
                {
                    "copy_id": "copy-b",
                    "failure_domain": "host-b",
                    "verification_evidence_sha256": "d" * 64,
                },
                {
                    "copy_id": "copy-c",
                    "failure_domain": "host-c",
                    "verification_evidence_sha256": "d" * 64,
                },
            ],
            "journals": journals,
        }
    )
    identity = RetentionAnchorIdentity(
        anchor_id=current_anchor.anchor_id,
        generation=current_anchor.generation,
        sha256=current_anchor.sha256,
        previous_anchor_sha256=None,
        verification_evidence_sha256="d" * 64,
    )
    review = build_retention_review_from_verified_metadata(
        policy=_policy(),
        now=now,
        anchor=current_anchor,
        anchor_identity=identity,
        reports=reports,
        indexed=indexed,
        copies=copies,
        evidence_path=tmp_path / "copy-evidence.json",
        evidence_digest="f" * 64,
        primary_root=tmp_path,
    )

    next_anchor = build_next_retention_anchor(
        review,
        current_anchor,
        verified_at_utc=now.isoformat().replace("+00:00", "Z"),
        verifier_version="test-retention-runtime-v1",
    )

    assert next_anchor.generation == 2
    assert next_anchor.document["previous_anchor_sha256"] == current_anchor.sha256
    assert next_anchor.document["pair_id"] == "b" * 32
    assert {
        item["copy_id"] for item in next_anchor.document["surviving_copies"]
    } == {"copy-b", "copy-c"}
    assert next_anchor.document["journals"]["evidence"] == {
        "last_pruned_sequence": 10,
        "last_pruned_entry_sha256": "3" * 64,
        "last_pruned_manifest_sha256": "e" * 64,
        "first_retained_segment_id": "evidence-next",
        "first_retained_first_sequence": 11,
        "first_retained_last_sequence": 20,
        "first_previous_sha256": "3" * 64,
        "previous_manifest_sha256": "e" * 64,
    }
    assert next_anchor.document["journals"]["decision_trace"] == {
        "last_pruned_sequence": 5,
        "last_pruned_entry_sha256": "3" * 64,
        "last_pruned_manifest_sha256": "t" * 64,
        "first_retained_segment_id": "trace-next",
        "first_retained_first_sequence": 6,
        "first_retained_last_sequence": 10,
        "first_previous_sha256": "3" * 64,
        "previous_manifest_sha256": "t" * 64,
    }


def test_review_blocks_legacy_v2_first_pair_without_inventing_metadata(tmp_path: Path) -> None:
    now = datetime(2026, 12, 16, 0, 0, tzinfo=UTC)
    anchor, identity, reports, indexed, copies = _fixture(now)
    reports["evidence"].segment_metadata = (
        _metadata("evidence-old", "evidence", None, None, 1, 10),
        reports["evidence"].segment_metadata[1],
    )
    reports["decision_trace"].segment_metadata = (
        _metadata("trace-old", "decision_trace", None, None, 1, 5),
        reports["decision_trace"].segment_metadata[1],
    )

    review = build_retention_review_from_verified_metadata(
        policy=_policy(),
        now=now,
        anchor=anchor,
        anchor_identity=identity,
        reports=reports,
        indexed=indexed,
        copies=copies,
        evidence_path=tmp_path / "copy-evidence.json",
        evidence_digest="f" * 64,
        primary_root=tmp_path,
    )

    assert review.candidate is None
    assert review.blockers == ("segment_pair_metadata_missing",)


def test_review_blocks_mismatched_evidence_and_trace_rotation_ids(tmp_path: Path) -> None:
    now = datetime(2026, 12, 16, 0, 0, tzinfo=UTC)
    anchor, identity, reports, indexed, copies = _fixture(now)
    original = reports["decision_trace"].segment_metadata
    reports["decision_trace"].segment_metadata = (
        _metadata("trace-old", "decision_trace", "9" * 32, original[0].created_at_utc, 1, 5),
        original[1],
    )

    review = build_retention_review_from_verified_metadata(
        policy=_policy(),
        now=now,
        anchor=anchor,
        anchor_identity=identity,
        reports=reports,
        indexed=indexed,
        copies=copies,
        evidence_path=tmp_path / "copy-evidence.json",
        evidence_digest="f" * 64,
        primary_root=tmp_path,
    )

    assert review.candidate is None
    assert review.blockers == ("segment_pair_metadata_mismatch",)



def test_review_blocks_when_anchor_pair_id_does_not_match_first_retained_pair(tmp_path: Path) -> None:
    now = datetime(2026, 12, 16, 0, 0, tzinfo=UTC)
    anchor, identity, reports, indexed, copies = _fixture(now)
    anchor.document["pair_id"] = "9" * 32

    review = build_retention_review_from_verified_metadata(
        policy=_policy(),
        now=now,
        anchor=anchor,
        anchor_identity=identity,
        reports=reports,
        indexed=indexed,
        copies=copies,
        evidence_path=tmp_path / "copy-evidence.json",
        evidence_digest="f" * 64,
        primary_root=tmp_path,
    )

    assert review.candidate is None
    assert review.blockers == ("anchor_pair_identity_mismatch",)



def test_discovery_starts_at_anchor_segment_and_ignores_older_prefix_files(tmp_path: Path) -> None:
    root = tmp_path / "archive"
    root.mkdir()
    for index, segment_id in enumerate(("legacy", "retained", "successor"), start=1):
        database = root / f"{segment_id}.sqlite"
        database.write_bytes(b"segment")
        manifest = root / f"{segment_id}.manifest.json"
        manifest.write_text(
            json.dumps(
                {
                    "journal_kind": "evidence",
                    "schema_version": 1,
                    "segment_id": segment_id,
                    "database_file": database.name,
                    "first_sequence": index,
                    "last_sequence": index,
                }
            ),
            encoding="utf-8",
        )

    discovered = discover_archive_segments(
        root,
        journal_kind="evidence",
        schema_version=1,
        first_segment_id="retained",
    )

    assert [manifest.name.removesuffix('.manifest.json') for _database, manifest in discovered] == [
        "retained",
        "successor",
    ]


def test_discovery_rejects_missing_anchor_segment(tmp_path: Path) -> None:
    root = tmp_path / "archive"
    root.mkdir()
    database = root / "segment.sqlite"
    database.write_bytes(b"segment")
    (root / "segment.manifest.json").write_text(
        '{"journal_kind":"evidence","schema_version":1,"segment_id":"segment","database_file":"segment.sqlite","first_sequence":1,"last_sequence":1}',
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="anchor first retained segment is missing"):
        discover_archive_segments(
            root,
            journal_kind="evidence",
            schema_version=1,
            first_segment_id="not-present",
        )


def test_review_rejects_primary_as_an_anchor_surviving_copy(tmp_path: Path) -> None:
    now = datetime(2026, 12, 16, 0, 0, tzinfo=UTC)
    anchor, identity, reports, indexed, copies = _fixture(now)
    anchor.document["surviving_copies"].append(
        {
            "copy_id": "primary",
            "failure_domain": "host-a",
            "verification_evidence_sha256": "d" * 64,
        }
    )

    review = build_retention_review_from_verified_metadata(
        policy=_policy(),
        now=now,
        anchor=anchor,
        anchor_identity=identity,
        reports=reports,
        indexed=indexed,
        copies=copies,
        evidence_path=tmp_path / "copy-evidence.json",
        evidence_digest="f" * 64,
        primary_root=tmp_path,
    )

    assert review.candidate is None
    assert review.blockers == ("anchor_surviving_copy_inventory_mismatch",)

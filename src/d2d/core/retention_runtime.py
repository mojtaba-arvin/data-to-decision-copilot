"""Fail-closed discovery and review for governed paired-archive retention.

This adapter owns the verification calls used to build a review candidate. It
never publishes anchors, creates deletion intents, or unlinks archive data.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal, cast

from d2d.core.archive_copy_verification import (
    AnchorAwareArchiveCopyVerificationReport,
    verify_anchor_aware_archive_copies,
    verify_archive_copies,
)
from d2d.core.decision_trace_store import SCHEMA_VERSION as TRACE_SCHEMA_VERSION
from d2d.core.decision_trace_store import SQLiteDecisionTraceStore
from d2d.core.evidence_store import SCHEMA_VERSION as EVIDENCE_SCHEMA_VERSION
from d2d.core.evidence_store import SQLiteEvidenceStore
from d2d.core.retention_anchors import (
    RetentionAnchor,
    validate_retention_anchor,
    verify_retained_prefix_pair,
    verify_retention_anchor,
)
from d2d.core.retention_audit import RetentionAnchorIdentity, RetentionSegmentRef
from d2d.core.retention_policy import (
    RetentionAssessment,
    RetentionCandidate,
    RetentionCopyEvidence,
    RetentionPolicy,
    assess_retention_candidate,
)

JsonObject = dict[str, Any]


@dataclass(frozen=True, slots=True)
class RetentionAnchorSegmentMetadata:
    """Manifest identity needed to construct the next signed paired anchor."""

    kind: Literal["evidence", "decision_trace"]
    segment_id: str
    rotation_id: str
    created_at_utc: str
    first_sequence: int
    last_sequence: int
    first_previous_sha256: str
    previous_manifest_sha256: str
    last_entry_sha256: str
    manifest_sha256: str
    database_sha256: str


@dataclass(frozen=True, slots=True)
class RetentionRuntimeReview:
    """Verified review result for the oldest deletable paired archive generation."""

    candidate: RetentionCandidate | None
    assessment: RetentionAssessment | None
    blockers: tuple[str, ...]
    segments: tuple[RetentionSegmentRef, ...]
    current_anchor: RetentionAnchorIdentity | None
    primary_archive_root: Path | None
    segment_files: tuple[tuple[str, tuple[Path, ...]], ...]
    copy_evidence_path: Path | None
    copy_evidence_sha256: str | None
    next_pair: tuple[
        RetentionAnchorSegmentMetadata,
        RetentionAnchorSegmentMetadata,
    ] | None = None
    candidate_pair: tuple[
        RetentionAnchorSegmentMetadata,
        RetentionAnchorSegmentMetadata,
    ] | None = None


def _utc_now(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() != timedelta(0):
        raise ValueError("now_utc must be timezone-aware UTC")
    return value.astimezone(UTC)


def _mapping(value: object, field: str) -> JsonObject:
    if not isinstance(value, dict):
        raise ValueError(f"{field} must be an object")
    return cast(JsonObject, value)


def _verify_evidence(path: Path, start: int, previous: str):
    store = SQLiteEvidenceStore(path, trusted_checkpoint=(start - 1, previous))
    return store.verify_segment(start_sequence=start, previous_sha256=previous)


def _verify_trace(path: Path, start: int, previous: str):
    store = SQLiteDecisionTraceStore(path, trusted_checkpoint=(start - 1, previous))
    return store.verify_segment(start_sequence=start, previous_sha256=previous)


def discover_archive_segments(
    root: str | Path,
    *,
    journal_kind: Literal["evidence", "decision_trace"],
    schema_version: int,
    first_segment_id: str | None = None,
) -> list[tuple[Path, Path]]:
    """Discover the anchor's retained suffix; the chain verifier validates content."""
    supplied_root = Path(root)
    if supplied_root.is_symlink():
        raise ValueError("archive directory must not be a symlink")
    resolved_root = supplied_root.resolve(strict=True)
    if not resolved_root.is_dir():
        raise ValueError("archive path must be a directory")
    discovered: list[tuple[int, int, str, Path, Path]] = []
    for manifest_path in sorted(resolved_root.rglob("*.manifest.json")):
        relative = manifest_path.relative_to(resolved_root)
        if any(part.startswith(".") for part in relative.parts):
            continue
        if manifest_path.is_symlink() or not manifest_path.is_file():
            raise ValueError("archive manifest must be a regular, non-symlink file")
        document = _mapping(json.loads(manifest_path.read_bytes()), "segment manifest")
        kind = document.get("journal_kind")
        if kind not in {"evidence", "decision_trace"}:
            raise ValueError("archive manifest has an unsupported journal kind")
        if kind != journal_kind:
            continue
        if document.get("schema_version") != schema_version:
            raise ValueError("archive segment schema version mismatch")
        first = document.get("first_sequence")
        last = document.get("last_sequence")
        segment_id = document.get("segment_id")
        database_name = document.get("database_file")
        if (
            isinstance(first, bool)
            or not isinstance(first, int)
            or first < 1
            or isinstance(last, bool)
            or not isinstance(last, int)
            or last < 0
            or not isinstance(segment_id, str)
            or not segment_id
            or not isinstance(database_name, str)
            or not database_name
            or Path(database_name).name != database_name
            or "/" in database_name
            or "\\" in database_name
        ):
            raise ValueError("archive segment manifest has an invalid identity or sequence range")
        database = manifest_path.parent / database_name
        if database.is_symlink() or not database.is_file():
            raise ValueError("archive segment database is missing or unsafe")
        resolved_manifest = manifest_path.resolve(strict=True)
        resolved_database = database.resolve(strict=True)
        if resolved_root not in resolved_manifest.parents:
            raise ValueError("archive manifest escapes its root")
        if resolved_database.parent != resolved_manifest.parent:
            raise ValueError("archive segment artifacts must remain together")
        cursor = manifest_path.parent
        while cursor != resolved_root:
            if cursor.is_symlink():
                raise ValueError("archive segment directory must not contain symlinks")
            cursor = cursor.parent
        discovered.append((first, last, segment_id, resolved_database, resolved_manifest))
    if not discovered:
        raise ValueError(f"{journal_kind} archive contains no segment manifests")
    discovered.sort(key=lambda item: (item[0], item[1]))
    if first_segment_id is not None:
        start = next(
            (index for index, item in enumerate(discovered) if item[2] == first_segment_id),
            None,
        )
        if start is None:
            raise ValueError("anchor first retained segment is missing from the archive")
        discovered = discovered[start:]
    return [(database, manifest) for _, _, _, database, manifest in discovered]


def _manifest_index(
    root: Path,
    segments: dict[str, list[tuple[Path, Path]]],
) -> dict[str, tuple[Literal["evidence", "decision_trace"], Path, Path, JsonObject]]:
    indexed: dict[str, tuple[Literal["evidence", "decision_trace"], Path, Path, JsonObject]] = {}
    for kind, entries in segments.items():
        for database, manifest in entries:
            if manifest.is_symlink() or database.is_symlink():
                raise ValueError("archive artifacts must not be symlinks")
            document = _mapping(json.loads(manifest.read_bytes()), "segment manifest")
            segment_id = document.get("segment_id")
            if not isinstance(segment_id, str) or not segment_id:
                raise ValueError("archive segment ID is missing")
            if segment_id in indexed:
                raise ValueError("archive segment IDs must be unique across both journals")
            if document.get("journal_kind") != kind:
                raise ValueError("archive segment journal kind mismatch")
            if document.get("database_file") != database.name:
                raise ValueError("archive segment database filename mismatch")
            indexed[segment_id] = (
                cast(Literal["evidence", "decision_trace"], kind),
                database,
                manifest,
                document,
            )
    return indexed


def _copy_inventory_fingerprint(reports: dict[str, Any]) -> tuple[tuple[object, ...], ...]:
    evidence = reports["evidence"].segment_metadata
    traces = reports["decision_trace"].segment_metadata
    return tuple(
        sorted(
            (
                item.journal_kind,
                item.segment_id,
                item.first_sequence,
                item.last_sequence,
                item.manifest_sha256,
                item.rotation_id,
                item.created_at_utc,
            )
            for item in (*evidence, *traces)
        )
    )


def build_retention_review_from_verified_metadata(
    *,
    policy: RetentionPolicy,
    now: datetime,
    anchor: Any,
    anchor_identity: RetentionAnchorIdentity,
    reports: dict[str, Any],
    indexed: dict[str, tuple[Literal["evidence", "decision_trace"], Path, Path, JsonObject]],
    copies: list[JsonObject],
    evidence_path: Path,
    evidence_digest: str,
    primary_root: Path,
) -> RetentionRuntimeReview:
    journals = _mapping(anchor.document.get("journals"), "anchor journals")
    evidence_anchor = _mapping(journals.get("evidence"), "evidence anchor")
    trace_anchor = _mapping(journals.get("decision_trace"), "decision-trace anchor")
    first_evidence_id = evidence_anchor.get("first_retained_segment_id")
    first_trace_id = trace_anchor.get("first_retained_segment_id")

    anchor_copies_value = anchor.document.get("surviving_copies")
    if not isinstance(anchor_copies_value, list):
        return RetentionRuntimeReview(
            None, None, ("anchor_surviving_copy_inventory_invalid",), (), anchor_identity,
            primary_root, (), evidence_path, evidence_digest,
        )
    anchor_copies: dict[str, str] = {}
    for index, value in enumerate(cast(list[object], anchor_copies_value)):
        item = _mapping(value, f"anchor surviving copy {index}")
        copy_id = item.get("copy_id")
        failure_domain = item.get("failure_domain")
        if not isinstance(copy_id, str) or not isinstance(failure_domain, str):
            return RetentionRuntimeReview(
                None, None, ("anchor_surviving_copy_inventory_invalid",), (), anchor_identity,
                primary_root, (), evidence_path, evidence_digest,
            )
        if copy_id in anchor_copies:
            return RetentionRuntimeReview(
                None, None, ("anchor_surviving_copy_inventory_invalid",), (), anchor_identity,
                primary_root, (), evidence_path, evidence_digest,
            )
        anchor_copies[copy_id] = failure_domain
    current_copies: dict[str, str] = {}
    for item in copies:
        if item.get("placement_claim") in {"primary", "offsite_attested"}:
            continue
        copy_id = item.get("copy_id")
        failure_domain = item.get("failure_domain")
        if not isinstance(copy_id, str) or not isinstance(failure_domain, str):
            return RetentionRuntimeReview(
                None, None, ("copy_evidence_malformed",), (), anchor_identity,
                primary_root, (), evidence_path, evidence_digest,
            )
        if copy_id in current_copies:
            return RetentionRuntimeReview(
                None, None, ("copy_evidence_malformed",), (), anchor_identity,
                primary_root, (), evidence_path, evidence_digest,
            )
        current_copies[copy_id] = failure_domain
    if anchor_copies != current_copies:
        return RetentionRuntimeReview(
            None, None, ("anchor_surviving_copy_inventory_mismatch",), (), anchor_identity,
            primary_root, (), evidence_path, evidence_digest,
        )

    evidence_metadata = reports["evidence"].segment_metadata
    trace_metadata = reports["decision_trace"].segment_metadata
    if not evidence_metadata or not trace_metadata:
        return RetentionRuntimeReview(
            None, None, ("retained_prefix_empty",), (), anchor_identity,
            primary_root, (), evidence_path, evidence_digest,
        )
    if evidence_metadata[0].segment_id != first_evidence_id or trace_metadata[0].segment_id != first_trace_id:
        return RetentionRuntimeReview(
            None, None, ("anchor_first_segment_mismatch",), (), anchor_identity,
            primary_root, (), evidence_path, evidence_digest,
        )
    if len(evidence_metadata) < 2 or len(trace_metadata) < 2:
        return RetentionRuntimeReview(
            None, None, ("successor_pair_missing",), (), anchor_identity,
            primary_root, (), evidence_path, evidence_digest,
        )

    first_evidence, first_trace = evidence_metadata[0], trace_metadata[0]
    next_evidence, next_trace = evidence_metadata[1], trace_metadata[1]
    if (
        first_evidence.first_sequence != evidence_anchor.get("first_retained_first_sequence")
        or first_evidence.last_sequence != evidence_anchor.get("first_retained_last_sequence")
        or first_trace.first_sequence != trace_anchor.get("first_retained_first_sequence")
        or first_trace.last_sequence != trace_anchor.get("first_retained_last_sequence")
    ):
        return RetentionRuntimeReview(
            None, None, ("anchor_first_segment_range_mismatch",), (), anchor_identity,
            primary_root, (), evidence_path, evidence_digest,
        )
    if (
        first_evidence.rotation_id is None
        or first_trace.rotation_id is None
        or first_evidence.created_at_utc is None
        or first_trace.created_at_utc is None
    ):
        return RetentionRuntimeReview(
            None, None, ("segment_pair_metadata_missing",), (), anchor_identity,
            primary_root, (), evidence_path, evidence_digest,
        )
    if (
        first_evidence.rotation_id != first_trace.rotation_id
        or first_evidence.created_at_utc != first_trace.created_at_utc
    ):
        return RetentionRuntimeReview(
            None, None, ("segment_pair_metadata_mismatch",), (), anchor_identity,
            primary_root, (), evidence_path, evidence_digest,
        )
    if (
        next_evidence.rotation_id is None
        or next_trace.rotation_id is None
        or next_evidence.created_at_utc is None
        or next_trace.created_at_utc is None
    ):
        return RetentionRuntimeReview(
            None, None, ("successor_pair_metadata_missing",), (), anchor_identity,
            primary_root, (), evidence_path, evidence_digest,
        )
    if (
        next_evidence.rotation_id != next_trace.rotation_id
        or next_evidence.created_at_utc != next_trace.created_at_utc
    ):
        return RetentionRuntimeReview(
            None, None, ("successor_pair_metadata_mismatch",), (), anchor_identity,
            primary_root, (), evidence_path, evidence_digest,
        )

    pair_id = first_evidence.rotation_id
    created_at = first_evidence.created_at_utc
    if pair_id is None or created_at is None:
        raise AssertionError("validated paired metadata unexpectedly missing")
    if (
        anchor.document.get("pair_id") != pair_id
        or first_trace.rotation_id != pair_id
    ):
        return RetentionRuntimeReview(
            None, None, ("anchor_pair_identity_mismatch",), (), anchor_identity,
            primary_root, (), evidence_path, evidence_digest,
        )
    if next_evidence.rotation_id == pair_id:
        return RetentionRuntimeReview(
            None, None, ("successor_pair_identity_reused",), (), anchor_identity,
            primary_root, (), evidence_path, evidence_digest,
        )

    primary = next(
        (item for item in copies if item.get("placement_claim") == "primary"),
        None,
    )
    if primary is None:
        return RetentionRuntimeReview(
            None, None, ("primary_archive_copy_missing",), (), anchor_identity,
            primary_root, (), evidence_path, evidence_digest,
        )

    surviving: list[RetentionCopyEvidence] = []
    for item in copies:
        if item.get("copy_id") == primary.get("copy_id"):
            continue
        # The current verifier records this claim but does not independently
        # attest remote placement. Do not count it as a surviving verified copy.
        if item.get("placement_claim") == "offsite_attested":
            continue
        copy_id = item.get("copy_id")
        failure_domain = item.get("failure_domain")
        verified_at = item.get("verified_at_utc")
        if not isinstance(copy_id, str) or not isinstance(failure_domain, str):
            return RetentionRuntimeReview(
                None, None, ("copy_evidence_malformed",), (), anchor_identity,
                primary_root, (), evidence_path, evidence_digest,
            )
        if not isinstance(verified_at, str):
            return RetentionRuntimeReview(
                None, None, ("copy_evidence_timestamp_missing",), (), anchor_identity,
                primary_root, (), evidence_path, evidence_digest,
            )
        surviving.append(
            RetentionCopyEvidence(
                copy_id=copy_id,
                failure_domain=failure_domain,
                verification_evidence_sha256=evidence_digest,
                verified_at_utc=verified_at,
            )
        )

    candidate = RetentionCandidate(
        pair_id=pair_id,
        created_at_utc=created_at,
        evidence_segment_ids=(first_evidence.segment_id,),
        decision_trace_segment_ids=(first_trace.segment_id,),
        anchor_verified=True,
        dependencies_verified=True,
        legal_hold=pair_id in policy.legal_hold_pair_ids,
        surviving_copies=tuple(surviving),
    )
    assessment = assess_retention_candidate(policy, candidate, now_utc=now)

    refs: list[RetentionSegmentRef] = []
    files: list[tuple[str, tuple[Path, ...]]] = []
    candidate_pair: list[RetentionAnchorSegmentMetadata] = []
    for expected_kind, metadata in (
        ("evidence", first_evidence),
        ("decision_trace", first_trace),
    ):
        item = indexed.get(metadata.segment_id)
        if item is None:
            return RetentionRuntimeReview(
                None, None, ("segment_artifact_missing",), (), anchor_identity,
                primary_root, (), evidence_path, evidence_digest,
            )
        kind, database, manifest, document = item
        digest = document.get("database_sha256")
        required_text_fields = (
            "first_previous_sha256",
            "previous_manifest_sha256",
            "last_entry_sha256",
        )
        values = [document.get(field) for field in required_text_fields]
        if (
            kind != expected_kind
            or not isinstance(digest, str)
            or any(not isinstance(value, str) for value in values)
            or document.get("manifest_sha256") != metadata.manifest_sha256
            or document.get("first_sequence") != metadata.first_sequence
            or document.get("last_sequence") != metadata.last_sequence
        ):
            return RetentionRuntimeReview(
                None, None, ("segment_manifest_identity_mismatch",), (), anchor_identity,
                primary_root, (), evidence_path, evidence_digest,
            )
        refs.append(
            RetentionSegmentRef(
                kind=kind,
                segment_id=metadata.segment_id,
                sha256=digest,
                sequence_start=metadata.first_sequence,
                sequence_end=metadata.last_sequence,
            )
        )
        candidate_pair.append(
            RetentionAnchorSegmentMetadata(
                kind=cast(Literal["evidence", "decision_trace"], kind),
                segment_id=metadata.segment_id,
                rotation_id=cast(str, metadata.rotation_id),
                created_at_utc=cast(str, metadata.created_at_utc),
                first_sequence=metadata.first_sequence,
                last_sequence=metadata.last_sequence,
                first_previous_sha256=cast(str, values[0]),
                previous_manifest_sha256=cast(str, values[1]),
                last_entry_sha256=cast(str, values[2]),
                manifest_sha256=metadata.manifest_sha256,
                database_sha256=digest,
            )
        )
        files.append((metadata.segment_id, (database, manifest)))

    next_evidence_item = indexed.get(next_evidence.segment_id)
    next_trace_item = indexed.get(next_trace.segment_id)
    if next_evidence_item is None or next_trace_item is None:
        return RetentionRuntimeReview(
            None, None, ("successor_segment_artifact_missing",), (), anchor_identity,
            primary_root, (), evidence_path, evidence_digest,
        )
    next_pair: list[RetentionAnchorSegmentMetadata] = []
    for kind, metadata, item in (
        ("evidence", next_evidence, next_evidence_item),
        ("decision_trace", next_trace, next_trace_item),
    ):
        document = item[3]
        required_text_fields = (
            "first_previous_sha256",
            "previous_manifest_sha256",
            "last_entry_sha256",
            "database_sha256",
        )
        values = [document.get(field) for field in required_text_fields]
        if (
            metadata.rotation_id is None
            or metadata.created_at_utc is None
            or any(not isinstance(value, str) for value in values)
            or document.get("manifest_sha256") != metadata.manifest_sha256
            or document.get("first_sequence") != metadata.first_sequence
            or document.get("last_sequence") != metadata.last_sequence
        ):
            return RetentionRuntimeReview(
                None, None, ("successor_segment_manifest_identity_mismatch",), (), anchor_identity,
                primary_root, (), evidence_path, evidence_digest,
            )
        next_pair.append(
            RetentionAnchorSegmentMetadata(
                kind=cast(Literal["evidence", "decision_trace"], kind),
                segment_id=metadata.segment_id,
                rotation_id=metadata.rotation_id,
                created_at_utc=metadata.created_at_utc,
                first_sequence=metadata.first_sequence,
                last_sequence=metadata.last_sequence,
                first_previous_sha256=cast(str, values[0]),
                previous_manifest_sha256=cast(str, values[1]),
                last_entry_sha256=cast(str, values[2]),
                manifest_sha256=metadata.manifest_sha256,
                database_sha256=cast(str, values[3]),
            )
        )

    blockers = tuple(dict.fromkeys((*assessment.blockers, *assessment.execution_blockers)))
    return RetentionRuntimeReview(
        candidate=candidate,
        assessment=assessment,
        blockers=blockers,
        segments=tuple(refs),
        current_anchor=anchor_identity,
        primary_archive_root=primary_root,
        segment_files=tuple(files),
        copy_evidence_path=evidence_path,
        copy_evidence_sha256=evidence_digest,
        next_pair=(next_pair[0], next_pair[1]),
        candidate_pair=(candidate_pair[0], candidate_pair[1]),
    )


def build_next_retention_anchor(
    review: RetentionRuntimeReview,
    current_anchor: RetentionAnchor,
    *,
    verified_at_utc: str,
    verifier_version: str,
) -> RetentionAnchor:
    """Build the exact next paired anchor from one independently verified review.

    This is a pure planning step: it does not sign, publish, advance the anchor
    head, create a deletion intent, or remove archive data.
    """
    if review.candidate is None or review.assessment is None:
        raise ValueError("retention review has no verified candidate")
    if not review.assessment.eligible_for_review:
        raise ValueError("retention candidate is not eligible for anchor advancement")
    if review.current_anchor is None or review.candidate_pair is None or review.next_pair is None:
        raise ValueError("retention review lacks current, candidate, or successor anchor metadata")
    if review.copy_evidence_sha256 is None:
        raise ValueError("retention review lacks verified copy evidence")
    if (
        not isinstance(verifier_version, str)
        or not verifier_version.strip()
        or len(verifier_version) > 128
    ):
        raise ValueError("verifier_version is invalid")

    current_document = _mapping(current_anchor.document, "current retention anchor")
    current_identity = RetentionAnchorIdentity(
        anchor_id=current_anchor.anchor_id,
        generation=current_anchor.generation,
        sha256=current_anchor.sha256,
        previous_anchor_sha256=cast(str | None, current_document.get("previous_anchor_sha256")),
        verification_evidence_sha256=cast(
            str, current_document.get("verification_evidence_sha256")
        ),
    )
    if current_identity != review.current_anchor:
        raise ValueError("current retention anchor differs from the verified review identity")

    candidate = review.candidate
    candidate_pair = {item.kind: item for item in review.candidate_pair}
    successor_pair = {item.kind: item for item in review.next_pair}
    expected_kinds = {"evidence", "decision_trace"}
    if set(candidate_pair) != expected_kinds or set(successor_pair) != expected_kinds:
        raise ValueError("retention review must contain both complete journal pairs")
    if (
        candidate_pair["evidence"].rotation_id != candidate.pair_id
        or candidate_pair["decision_trace"].rotation_id != candidate.pair_id
    ):
        raise ValueError("candidate pair metadata does not match the reviewed pair identity")
    if (
        candidate.evidence_segment_ids != (candidate_pair["evidence"].segment_id,)
        or candidate.decision_trace_segment_ids
        != (candidate_pair["decision_trace"].segment_id,)
    ):
        raise ValueError("candidate segment identities differ from the verified pair metadata")
    segment_refs = {item.segment_id: item for item in review.segments}
    if set(segment_refs) != {item.segment_id for item in candidate_pair.values()}:
        raise ValueError("review segment references differ from the verified candidate pair")
    for kind, metadata in candidate_pair.items():
        reference = segment_refs[metadata.segment_id]
        if (
            reference.kind != kind
            or reference.sha256 != metadata.database_sha256
            or reference.sequence_start != metadata.first_sequence
            or reference.sequence_end != metadata.last_sequence
        ):
            raise ValueError("review segment reference does not match its verified manifest metadata")
    if any(
        item.verification_evidence_sha256 != review.copy_evidence_sha256
        for item in candidate.surviving_copies
    ):
        raise ValueError("surviving-copy evidence differs from the verified review artifact")
    successor_ids = {item.rotation_id for item in successor_pair.values()}
    successor_times = {item.created_at_utc for item in successor_pair.values()}
    if len(successor_ids) != 1 or len(successor_times) != 1:
        raise ValueError(
            "successor Evidence and DecisionTrace metadata do not describe one rotation"
        )
    successor_pair_id = next(iter(successor_ids))
    if successor_pair_id == candidate.pair_id:
        raise ValueError("successor pair must have a different rotation identity")

    journals: dict[str, dict[str, object]] = {}
    for kind in ("evidence", "decision_trace"):
        pruned = candidate_pair[kind]
        retained = successor_pair[kind]
        if retained.first_sequence != pruned.last_sequence + 1:
            raise ValueError(f"{kind} successor does not immediately follow the reviewed pair")
        if retained.first_previous_sha256 != pruned.last_entry_sha256:
            raise ValueError(f"{kind} successor entry checkpoint does not match the pruned pair")
        if retained.previous_manifest_sha256 != pruned.manifest_sha256:
            raise ValueError(f"{kind} successor manifest checkpoint does not match the pruned pair")
        journals[kind] = {
            "last_pruned_sequence": pruned.last_sequence,
            "last_pruned_entry_sha256": pruned.last_entry_sha256,
            "last_pruned_manifest_sha256": pruned.manifest_sha256,
            "first_retained_segment_id": retained.segment_id,
            "first_retained_first_sequence": retained.first_sequence,
            "first_retained_last_sequence": retained.last_sequence,
            "first_previous_sha256": retained.first_previous_sha256,
            "previous_manifest_sha256": retained.previous_manifest_sha256,
        }

    copy_timestamps = {item.verified_at_utc for item in candidate.surviving_copies}
    if not copy_timestamps or copy_timestamps != {verified_at_utc}:
        raise ValueError("anchor verification time must match the verified surviving-copy evidence")
    if len(candidate.surviving_copies) < 2:
        raise ValueError("next retention anchor requires at least two verified surviving copies")

    generation = current_anchor.generation + 1
    anchor_seed = json.dumps(
        {
            "generation": generation,
            "previous_anchor_sha256": current_anchor.sha256,
            "pair_id": successor_pair_id,
        },
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    anchor_id = "retention-" + hashlib.sha256(anchor_seed).hexdigest()[:32]
    document: JsonObject = {
        "format_version": 1,
        "anchor_id": anchor_id,
        "generation": generation,
        "previous_anchor_sha256": current_anchor.sha256,
        "pair_id": successor_pair_id,
        "verified_at_utc": verified_at_utc,
        "verification_evidence_sha256": review.copy_evidence_sha256,
        "verifier_version": verifier_version,
        "surviving_copies": [
            {
                "copy_id": item.copy_id,
                "failure_domain": item.failure_domain,
                "verification_evidence_sha256": item.verification_evidence_sha256,
            }
            for item in sorted(candidate.surviving_copies, key=lambda value: value.copy_id)
        ],
        "journals": journals,
    }
    validate_retention_anchor(document)
    return RetentionAnchor(document)


def review_oldest_retention_candidate(
    policy: RetentionPolicy,
    *,
    copy_registry_path: str | Path,
    copy_evidence_directory: str | Path,
    current_anchor_path: str | Path,
    trust_store: Any,
    provider: Any,
    now_utc: datetime,
) -> RetentionRuntimeReview:
    """Verify the anchor-selected suffix and review its oldest complete pair.

    Generation one uses the full-history verifier. Later generations verify the
    primary retained suffix against full-history redundant copies. Previously
    anchored/pruned pairs still present in the primary are surfaced for exact
    intent recovery; the verified pre-generation-one legacy prefix is preserved.
    """
    now = _utc_now(now_utc)
    evidence_root = Path(copy_evidence_directory)
    if evidence_root.is_symlink() or not evidence_root.is_dir():
        raise ValueError("copy_evidence_directory must be an existing real directory")
    evidence_root = evidence_root.resolve(strict=True)

    anchor_path = Path(current_anchor_path)
    if anchor_path.is_symlink() or not anchor_path.is_file():
        return RetentionRuntimeReview(
            None, None, ("current_anchor_unavailable",), (), None,
            None, (), None, None,
        )
    anchor_path = anchor_path.resolve(strict=True)
    anchor_raw = anchor_path.read_bytes()
    try:
        anchor = verify_retention_anchor(
            anchor_raw,
            trust_store=trust_store,
            provider=provider,
        )
        anchor_document = _mapping(anchor.document, "verified retention anchor")
        anchor_identity = RetentionAnchorIdentity(
            anchor_id=anchor.anchor_id,
            generation=anchor.generation,
            sha256=anchor.sha256,
            previous_anchor_sha256=cast(str | None, anchor_document.get("previous_anchor_sha256")),
            verification_evidence_sha256=cast(str, anchor_document.get("verification_evidence_sha256")),
        )
        anchor_journals = _mapping(anchor_document.get("journals"), "anchor journals")
        evidence_anchor = _mapping(anchor_journals.get("evidence"), "evidence anchor")
        trace_anchor = _mapping(anchor_journals.get("decision_trace"), "decision-trace anchor")
        first_evidence_id = evidence_anchor.get("first_retained_segment_id")
        first_trace_id = trace_anchor.get("first_retained_segment_id")
        if not isinstance(first_evidence_id, str) or not isinstance(first_trace_id, str):
            return RetentionRuntimeReview(
                None, None, ("anchor_retained_segment_identity_invalid",), (),
                anchor_identity, None, (), None, None,
            )
    except (OSError, ValueError, TypeError, KeyError):
        return RetentionRuntimeReview(
            None, None, ("anchor_verification_failed",), (), None,
            None, (), None, None,
        )

    mixed_verification: AnchorAwareArchiveCopyVerificationReport | None = None
    try:
        if anchor.generation == 1:
            verification = verify_archive_copies(
                copy_registry_path,
                evidence_root,
                now=now,
            )
        else:
            mixed_verification = verify_anchor_aware_archive_copies(
                copy_registry_path,
                evidence_root,
                anchor_raw,
                trust_directory=anchor_path.parent,
                trust_store=trust_store,
                provider=provider,
                now=now,
            )
            verification = mixed_verification
    except (OSError, ValueError, TypeError, KeyError, RuntimeError):
        return RetentionRuntimeReview(
            None, None, ("copy_verification_failed",), (), anchor_identity,
            None, (), None, None,
        )

    evidence_path = Path(verification.evidence_path)
    if (
        evidence_path.is_symlink()
        or not evidence_path.is_file()
        or evidence_root not in evidence_path.resolve(strict=True).parents
    ):
        return RetentionRuntimeReview(
            None, None, ("copy_evidence_unavailable",), (), anchor_identity,
            None, (), None, None,
        )
    raw_evidence = evidence_path.read_bytes()
    evidence_digest = hashlib.sha256(raw_evidence).hexdigest()
    try:
        evidence_document = _mapping(json.loads(raw_evidence), "copy verification evidence")
        expected_event = (
            "archive_copy_verification"
            if anchor.generation == 1
            else "anchor_aware_archive_copy_verification"
        )
        if (
            evidence_document.get("schema_version") != 1
            or evidence_document.get("event") != expected_event
            or evidence_document.get("verification_id") != verification.verification_id
            or evidence_document.get("registry_sha256") != hashlib.sha256(
                Path(copy_registry_path).read_bytes()
            ).hexdigest()
        ):
            raise ValueError("copy verification evidence identity mismatch")
        if anchor.generation > 1:
            if mixed_verification is None:
                raise ValueError("anchor-aware verification report is missing")
            evidence_anchor = _mapping(evidence_document.get("anchor"), "copy evidence anchor")
            if (
                evidence_anchor.get("anchor_id") != anchor_identity.anchor_id
                or evidence_anchor.get("generation") != anchor_identity.generation
                or evidence_anchor.get("sha256") != anchor_identity.sha256
                or evidence_document.get("primary_copy_id")
                != mixed_verification.primary_copy_id
                or evidence_document.get("primary_unanchored_prefix_segment_ids")
                != list(mixed_verification.primary_unanchored_prefix_segment_ids)
            ):
                raise ValueError("anchor-aware copy evidence does not bind the current anchor and primary")
        copies_value = evidence_document.get("copies")
        if not isinstance(copies_value, list):
            raise ValueError("copy verification evidence copies must be an array")
        copies = [_mapping(item, "verified copy") for item in cast(list[object], copies_value)]
        if len(copies) != verification.copies_verified:
            raise ValueError("copy verification evidence count mismatch")
        verified_at = evidence_document.get("verified_at_utc")
        if not isinstance(verified_at, str) or verified_at != verification.verified_at_utc:
            raise ValueError("copy verification timestamp mismatch")
        for item in copies:
            item["verified_at_utc"] = verified_at
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return RetentionRuntimeReview(
            None, None, ("copy_evidence_invalid",), (), anchor_identity,
            None, (), evidence_path, evidence_digest,
        )

    primary = next(
        (item for item in copies if item.get("placement_claim") == "primary"),
        None,
    )
    if primary is None or not isinstance(primary.get("archive_root"), str):
        return RetentionRuntimeReview(
            None, None, ("primary_archive_copy_missing",), (), anchor_identity,
            None, (), evidence_path, evidence_digest,
        )
    primary_root = Path(cast(str, primary["archive_root"])).resolve(strict=True)

    primary_reports: dict[str, Any] | None = None
    primary_index: dict[
        str, tuple[Literal["evidence", "decision_trace"], Path, Path, JsonObject]
    ] | None = None
    if anchor.generation > 1:
        if mixed_verification is None:
            return RetentionRuntimeReview(
                None, None, ("anchor_aware_copy_verification_missing",), (), anchor_identity,
                primary_root, (), evidence_path, evidence_digest,
            )
        if mixed_verification.primary_copy_id != primary.get("copy_id"):
            return RetentionRuntimeReview(
                None, None, ("primary_archive_copy_identity_mismatch",), (), anchor_identity,
                primary_root, (), evidence_path, evidence_digest,
            )
        if mixed_verification.primary_unanchored_prefix_segment_ids:
            return RetentionRuntimeReview(
                None, None, ("pre_anchor_segments_require_intent_recovery",), (), anchor_identity,
                primary_root, (), evidence_path, evidence_digest,
            )
        primary_reports = mixed_verification.primary_reports
        primary_index = mixed_verification.primary_index
    else:
        expected_fingerprint: tuple[tuple[object, ...], ...] | None = None
        for copy in copies:
            root_value = copy.get("archive_root")
            if not isinstance(root_value, str):
                return RetentionRuntimeReview(
                    None, None, ("copy_evidence_malformed",), (), anchor_identity,
                    primary_root, (), evidence_path, evidence_digest,
                )
            root = Path(root_value).resolve(strict=True)
            try:
                segments = {
                    "evidence": discover_archive_segments(
                        root,
                        journal_kind="evidence",
                        schema_version=EVIDENCE_SCHEMA_VERSION,
                        first_segment_id=first_evidence_id,
                    ),
                    "decision_trace": discover_archive_segments(
                        root,
                        journal_kind="decision_trace",
                        schema_version=TRACE_SCHEMA_VERSION,
                        first_segment_id=first_trace_id,
                    ),
                }
                reports = verify_retained_prefix_pair(
                    anchor_raw,
                    segments=segments,
                    schema_versions={
                        "evidence": EVIDENCE_SCHEMA_VERSION,
                        "decision_trace": TRACE_SCHEMA_VERSION,
                    },
                    verify_segments={
                        "evidence": _verify_evidence,
                        "decision_trace": _verify_trace,
                    },
                    trust_store=trust_store,
                    provider=provider,
                )
                if any(not reports[kind].valid for kind in ("evidence", "decision_trace")):
                    raise ValueError("retained prefix verification failed")
                fingerprint = _copy_inventory_fingerprint(reports)
                if expected_fingerprint is None:
                    expected_fingerprint = fingerprint
                elif fingerprint != expected_fingerprint:
                    raise ValueError("verified copy segment inventories differ")
                if root == primary_root:
                    primary_reports = reports
                    primary_index = _manifest_index(root, segments)
            except (OSError, ValueError, TypeError, KeyError, RuntimeError):
                return RetentionRuntimeReview(
                    None, None, ("retained_prefix_verification_failed",), (), anchor_identity,
                    primary_root, (), evidence_path, evidence_digest,
                )

    if primary_reports is None or primary_index is None:
        return RetentionRuntimeReview(
            None, None, ("primary_archive_copy_unverified",), (), anchor_identity,
            primary_root, (), evidence_path, evidence_digest,
        )

    return build_retention_review_from_verified_metadata(
        policy=policy,
        now=now,
        anchor=anchor,
        anchor_identity=anchor_identity,
        reports=primary_reports,
        indexed=primary_index,
        copies=copies,
        evidence_path=evidence_path,
        evidence_digest=evidence_digest,
        primary_root=primary_root,
    )


__all__ = [
    "RetentionRuntimeReview",
    "build_retention_review_from_verified_metadata",
    "discover_archive_segments",
    "review_oldest_retention_candidate",
]

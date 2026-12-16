from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Literal, cast
from uuid import uuid4

from d2d.core.decision_trace_store import SCHEMA_VERSION as TRACE_SCHEMA_VERSION
from d2d.core.decision_trace_store import SQLiteDecisionTraceStore
from d2d.core.evidence_store import SCHEMA_VERSION as EVIDENCE_SCHEMA_VERSION
from d2d.core.evidence_store import SQLiteEvidenceStore
from d2d.core.journal_chain import GENESIS
from d2d.core.journal_quiescence import canonical_json
from d2d.core.journal_restore import verify_paired_journal_archives
from d2d.core.retention_anchors import verify_retained_prefix_pair, verify_retention_anchor
from d2d.core.retention_audit import RetentionSegmentRef

COPY_REGISTRY_SCHEMA_VERSION = 1
COPY_EVIDENCE_SCHEMA_VERSION = 1
COPY_VERIFIER_VERSION = "data-to-decision-copilot/0.1.0"
_COPY_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_DIGEST = re.compile(r"^[0-9a-f]{64}$")
FaultInjector = Callable[[str], None] | None


@dataclass(frozen=True, slots=True)
class ArchiveCopy:
    copy_id: str
    archive_root: Path
    failure_domain: str
    placement_claim: str
    placement_attestation: str | None
    device_id: int


@dataclass(frozen=True, slots=True)
class ArchiveCopyVerificationReport:
    verification_id: str
    evidence_path: str
    verified_at_utc: str
    copies_verified: int
    segments_verified: int
    evidence_records_written: int


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _inject(fault_injector: FaultInjector, point: str) -> None:
    if fault_injector is not None:
        fault_injector(point)


def _require_mapping(value: object, field: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{field} must be an object")
    return cast(dict[str, Any], value)


def _require_text(value: object, field: str, *, maximum: int = 256) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise ValueError(f"{field} must be a non-empty string of at most {maximum} characters")
    return value.strip()


def _secure_directory(path_value: str | Path, *, field: str) -> tuple[Path, int]:
    supplied = Path(path_value)
    if not supplied.is_absolute():
        raise ValueError(f"{field} must be an absolute path")
    if supplied.is_symlink() or not supplied.exists() or not supplied.is_dir():
        raise ValueError(f"{field} must be an existing real directory")
    resolved = supplied.resolve(strict=True)
    metadata = resolved.stat()
    if os.name != "nt" and metadata.st_mode & 0o022:
        raise PermissionError(f"{field} must not be group/other writable")
    for child in resolved.rglob("*"):
        if child.is_symlink():
            raise ValueError(f"{field} must not contain symlinks")
        if os.name != "nt" and child.stat().st_mode & 0o022:
            raise PermissionError(f"{field} contains a group/other-writable artifact")
    return resolved, int(metadata.st_dev)


def _read_registry(path_value: str | Path) -> tuple[dict[str, Any], str]:
    supplied = Path(path_value)
    if supplied.is_symlink() or not supplied.is_file():
        raise ValueError("copy registry must be an existing regular, non-symlink file")
    if os.name != "nt" and supplied.stat().st_mode & 0o022:
        raise PermissionError("copy registry must not be group/other writable")
    raw = supplied.read_bytes()
    try:
        document = _require_mapping(json.loads(raw), "copy registry")
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("copy registry must contain valid JSON") from exc
    schema_version = document.get("schema_version")
    if (
        isinstance(schema_version, bool)
        or schema_version != COPY_REGISTRY_SCHEMA_VERSION
    ):
        raise ValueError("unsupported archive copy registry schema_version")
    return document, hashlib.sha256(raw).hexdigest()


def _load_copies(registry: dict[str, Any]) -> tuple[list[ArchiveCopy], bool, bool, int]:
    raw_copies = registry.get("copies")
    if not isinstance(raw_copies, list):
        raise ValueError("copy registry copies must be an array")
    raw_copies = cast(list[object], raw_copies)
    require_distinct_devices = registry.get("require_distinct_devices", True)
    require_distinct_failure_domains = registry.get("require_distinct_failure_domains", True)
    if not isinstance(require_distinct_devices, bool):
        raise ValueError("require_distinct_devices must be boolean")
    if not isinstance(require_distinct_failure_domains, bool):
        raise ValueError("require_distinct_failure_domains must be boolean")
    minimum = registry.get("minimum_verified_copies", 2)
    if isinstance(minimum, bool) or not isinstance(minimum, int) or minimum < 2:
        raise ValueError("minimum_verified_copies must be an integer of at least two")
    if len(raw_copies) < minimum:
        raise ValueError("copy registry does not declare the minimum number of copies")

    copies: list[ArchiveCopy] = []
    identifiers: set[str] = set()
    for index, raw in enumerate(raw_copies):
        item = _require_mapping(raw, f"copies[{index}]")
        copy_id = _require_text(item.get("copy_id"), f"copies[{index}].copy_id", maximum=64)
        if not _COPY_ID.fullmatch(copy_id) or copy_id in identifiers:
            raise ValueError("copy_id values must be unique and use letters, digits, dot, underscore, or hyphen")
        identifiers.add(copy_id)
        failure_domain = _require_text(
            item.get("failure_domain"), f"copies[{index}].failure_domain"
        )
        placement_claim = _require_text(
            item.get("placement_claim", "local"),
            f"copies[{index}].placement_claim",
            maximum=64,
        )
        if placement_claim not in {"primary", "local", "offsite_attested"}:
            raise ValueError("placement_claim must be primary, local, or offsite_attested")
        attestation_value = item.get("placement_attestation")
        attestation = (
            _require_text(attestation_value, f"copies[{index}].placement_attestation")
            if attestation_value is not None
            else None
        )
        if placement_claim == "offsite_attested" and attestation is None:
            raise ValueError("offsite_attested copies require an operator placement_attestation")
        archive_root, device_id = _secure_directory(
            _require_text(item.get("archive_root"), f"copies[{index}].archive_root", maximum=4096),
            field=f"copies[{index}].archive_root",
        )
        copies.append(
            ArchiveCopy(
                copy_id=copy_id,
                archive_root=archive_root,
                failure_domain=failure_domain,
                placement_claim=placement_claim,
                placement_attestation=attestation,
                device_id=device_id,
            )
        )
    if sum(copy.placement_claim == "primary" for copy in copies) != 1:
        raise ValueError("copy registry must declare exactly one primary copy")
    return copies, require_distinct_devices, require_distinct_failure_domains, minimum


def _validate_independence(
    copies: list[ArchiveCopy],
    *,
    require_distinct_devices: bool,
    require_distinct_failure_domains: bool,
) -> None:
    for index, copy in enumerate(copies):
        for other in copies[index + 1 :]:
            if copy.archive_root == other.archive_root or copy.archive_root.samefile(other.archive_root):
                raise ValueError("archive copy roots must not be path or filesystem aliases")
            if copy.archive_root in other.archive_root.parents or other.archive_root in copy.archive_root.parents:
                raise ValueError("archive copy roots must not be nested")
            if require_distinct_devices and copy.device_id == other.device_id:
                raise ValueError("archive copies share a filesystem device; failure-domain separation is not proven")
            if (
                require_distinct_failure_domains
                and copy.failure_domain.casefold() == other.failure_domain.casefold()
            ):
                raise ValueError("archive copies must declare distinct failure domains")


def _collect_segments(
    archive_root: Path,
    *,
    evidence_segments_checked: int,
    trace_segments_checked: int,
) -> tuple[dict[str, Any], ...]:
    manifests = sorted(archive_root.rglob("*.manifest.json"))
    if not manifests:
        raise ValueError("archive copy contains no segment manifests")
    segments: list[dict[str, Any]] = []
    for manifest_path in manifests:
        relative = manifest_path.relative_to(archive_root)
        if any(part.startswith(".") for part in relative.parts):
            # Private staging trees are not published archive material.
            continue
        if manifest_path.is_symlink() or not manifest_path.is_file():
            raise ValueError("archive manifest must be a regular, non-symlink file")
        if os.name != "nt" and manifest_path.stat().st_mode & 0o022:
            raise PermissionError("archive manifest must not be group/other writable")
        document = _require_mapping(
            json.loads(manifest_path.read_bytes()), "segment manifest"
        )
        journal_kind = _require_text(document.get("journal_kind"), "journal_kind", maximum=64)
        if journal_kind not in {"evidence", "decision_trace"}:
            raise ValueError("segment manifest has an unsupported journal_kind")
        database_name = _require_text(
            document.get("database_file"), "database_file", maximum=255
        )
        if Path(database_name).name != database_name:
            raise ValueError("segment database_file must be a basename")
        database_path = manifest_path.parent / database_name
        if database_path.is_symlink() or not database_path.is_file():
            raise ValueError("archive segment artifact is missing or unsafe")
        if os.name != "nt" and database_path.stat().st_mode & 0o022:
            raise PermissionError("archive segment artifact must not be group/other writable")
        artifact_digest = _sha256_file(database_path)
        manifest_digest = _require_text(
            document.get("manifest_sha256"), "manifest_sha256", maximum=64
        )
        declared_artifact_digest = _require_text(
            document.get("database_sha256"), "database_sha256", maximum=64
        )
        if not _DIGEST.fullmatch(manifest_digest) or not _DIGEST.fullmatch(declared_artifact_digest):
            raise ValueError("segment manifest contains an invalid digest")
        if artifact_digest != declared_artifact_digest:
            raise ValueError("archive segment artifact digest does not match its manifest")
        first_sequence = document.get("first_sequence")
        last_sequence = document.get("last_sequence")
        record_count = document.get("records")
        if (
            isinstance(first_sequence, bool)
            or not isinstance(first_sequence, int)
            or isinstance(last_sequence, bool)
            or not isinstance(last_sequence, int)
            or isinstance(record_count, bool)
            or not isinstance(record_count, int)
            or record_count < 0
            or (
                record_count == 0
                and (first_sequence != 1 or last_sequence != 0)
            )
            or (
                record_count > 0
                and (
                    first_sequence < 1
                    or last_sequence < first_sequence
                    or last_sequence - first_sequence + 1 != record_count
                )
            )
        ):
            raise ValueError("segment manifest has an invalid sequence range")
        segments.append(
            {
                "journal_kind": journal_kind,
                "first_sequence": first_sequence,
                "last_sequence": last_sequence,
                "manifest_sha256": manifest_digest,
                "manifest_file_sha256": _sha256_file(manifest_path),
                "artifact_sha256": artifact_digest,
            }
        )
    segments.sort(
        key=lambda item: (
            str(item["journal_kind"]),
            int(item["first_sequence"]),
            int(item["last_sequence"]),
        )
    )
    if evidence_segments_checked + trace_segments_checked != len(segments):
        raise ValueError("archive manifest inventory differs from the verified paired chains")
    return tuple(segments)


def _publish_evidence(
    evidence_directory: Path,
    document: dict[str, Any],
    *,
    fault_injector: FaultInjector,
) -> Path:
    verification_id = str(document["verification_id"])
    destination = evidence_directory / f"verification-{verification_id}.json"
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=".archive-copy-verification-",
        suffix=".tmp",
        dir=evidence_directory,
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(canonical_json(document) + b"\n")
            stream.flush()
            os.fsync(stream.fileno())
        _inject(fault_injector, "after_evidence_fsync")
        os.link(temporary, destination)
        temporary.unlink()
        _inject(fault_injector, "after_evidence_link")
        if os.name != "nt":
            directory_fd = os.open(
                evidence_directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
            )
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        _inject(fault_injector, "after_evidence_directory_fsync")
        return destination
    finally:
        temporary.unlink(missing_ok=True)


def verify_archive_copies(
    registry_path: str | Path,
    evidence_directory: str | Path,
    *,
    now: datetime | None = None,
    fault_injector: FaultInjector = None,
) -> ArchiveCopyVerificationReport:
    """Verify every declared archive copy independently and publish immutable evidence."""
    registry, registry_digest = _read_registry(registry_path)
    copies, require_devices, require_domains, minimum = _load_copies(registry)
    _validate_independence(
        copies,
        require_distinct_devices=require_devices,
        require_distinct_failure_domains=require_domains,
    )
    evidence_root, _ = _secure_directory(
        evidence_directory,
        field="verification evidence directory",
    )
    for copy in copies:
        if (
            evidence_root == copy.archive_root
            or evidence_root in copy.archive_root.parents
            or copy.archive_root in evidence_root.parents
        ):
            raise ValueError("verification evidence directory must be outside every archive copy")

    timestamp = now or datetime.now(UTC)
    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        raise ValueError("verification timestamp must be timezone-aware")
    verified_at = timestamp.astimezone(UTC).isoformat().replace("+00:00", "Z")
    verification_id = uuid4().hex

    verified_copies: list[dict[str, Any]] = []
    common_fingerprint: tuple[tuple[object, ...], ...] | None = None
    total_segments = 0
    for copy in copies:
        paired_report = verify_paired_journal_archives(
            copy.archive_root,
            copy.archive_root,
        )
        segments = _collect_segments(
            copy.archive_root,
            evidence_segments_checked=paired_report.evidence_segments_checked,
            trace_segments_checked=paired_report.trace_segments_checked,
        )
        fingerprint = tuple(
            (
                item["journal_kind"],
                item["first_sequence"],
                item["last_sequence"],
                item["manifest_sha256"],
                item["manifest_file_sha256"],
                item["artifact_sha256"],
            )
            for item in segments
        )
        if common_fingerprint is None:
            common_fingerprint = fingerprint
        elif fingerprint != common_fingerprint:
            raise ValueError("redundant archive copies do not contain identical verified segments")
        total_segments += len(segments)
        verified_copies.append(
            {
                "copy_id": copy.copy_id,
                "archive_root": str(copy.archive_root),
                "failure_domain": copy.failure_domain,
                "placement_claim": copy.placement_claim,
                "placement_attestation": copy.placement_attestation,
                "offsite_independently_verified": False,
                "device_id": copy.device_id,
                "evidence_head_sha256": paired_report.evidence_head_sha256,
                "evidence_manifest_sha256": paired_report.evidence_manifest_sha256,
                "trace_head_sha256": paired_report.trace_head_sha256,
                "trace_manifest_sha256": paired_report.trace_manifest_sha256,
                "segments": [
                    {
                        **segment,
                        "verified_at_utc": verified_at,
                        "verifier_version": COPY_VERIFIER_VERSION,
                    }
                    for segment in segments
                ],
            }
        )
    if len(verified_copies) < minimum:
        raise ValueError("fewer than the required number of archive copies were verified")

    document: dict[str, Any] = {
        "schema_version": COPY_EVIDENCE_SCHEMA_VERSION,
        "event": "archive_copy_verification",
        "verification_id": verification_id,
        "verified_at_utc": verified_at,
        "verifier_version": COPY_VERIFIER_VERSION,
        "registry_sha256": registry_digest,
        "minimum_verified_copies": minimum,
        "require_distinct_devices": require_devices,
        "require_distinct_failure_domains": require_domains,
        "copies": verified_copies,
    }
    _inject(fault_injector, "before_evidence_publish")
    evidence_path = _publish_evidence(
        evidence_root,
        document,
        fault_injector=fault_injector,
    )
    return ArchiveCopyVerificationReport(
        verification_id=verification_id,
        evidence_path=str(evidence_path),
        verified_at_utc=verified_at,
        copies_verified=len(verified_copies),
        segments_verified=total_segments,
        evidence_records_written=total_segments,
    )


@dataclass(frozen=True, slots=True)
class SurvivingArchiveCopyVerificationReport:
    """Fresh verification evidence for copies that remain after primary pruning."""

    verification_id: str
    evidence_path: str
    verified_at_utc: str
    excluded_primary_copy_id: str
    copies_verified: int
    segments_verified: int


def _verify_intent_segments_present(
    archive_root: Path,
    intent_segments: tuple[Any, ...],
    *,
    expected_pair_id: str,
) -> None:
    expected: dict[str, Any] = {}
    for segment in intent_segments:
        segment_id = getattr(segment, "segment_id", None)
        if not isinstance(segment_id, str) or not segment_id or segment_id in expected:
            raise ValueError("deletion intent segment identities must be unique")
        expected[segment_id] = segment
    if {getattr(item, "kind", None) for item in intent_segments} != {
        "evidence", "decision_trace"
    }:
        raise ValueError("deletion intent must bind both journal kinds")

    found: set[str] = set()
    paired_created_at: str | None = None
    for manifest_path in archive_root.rglob("*.manifest.json"):
        relative = manifest_path.relative_to(archive_root)
        if any(part.startswith(".") for part in relative.parts):
            continue
        if manifest_path.is_symlink() or not manifest_path.is_file():
            raise ValueError("surviving archive manifest must be a regular file")
        document = _require_mapping(json.loads(manifest_path.read_bytes()), "segment manifest")
        segment_id = document.get("segment_id")
        if segment_id not in expected:
            continue
        segment = expected[cast(str, segment_id)]
        database_name = document.get("database_file")
        if not isinstance(database_name, str) or Path(database_name).name != database_name:
            raise ValueError("surviving target segment database filename is unsafe")
        database = manifest_path.parent / database_name
        if database.is_symlink() or not database.is_file():
            raise ValueError("surviving target segment database is missing or unsafe")
        created_at = document.get("created_at_utc")
        if (
            document.get("format_version") != 3
            or document.get("rotation_id") != expected_pair_id
            or not isinstance(created_at, str)
            or (
                paired_created_at is not None
                and created_at != paired_created_at
            )
            or document.get("journal_kind") != getattr(segment, "kind", None)
            or document.get("database_sha256") != getattr(segment, "sha256", None)
            or document.get("first_sequence") != getattr(segment, "sequence_start", None)
            or document.get("last_sequence") != getattr(segment, "sequence_end", None)
            or _sha256_file(database) != getattr(segment, "sha256", None)
        ):
            raise ValueError("surviving target segment differs from the exact deletion intent")
        paired_created_at = created_at
        found.add(cast(str, segment_id))
    if found != set(expected):
        raise ValueError("surviving copies do not contain the exact intended segment pair")


def verify_surviving_archive_copies(
    registry_path: str | Path,
    evidence_directory: str | Path,
    intent: Any,
    *,
    now: datetime | None = None,
    fault_injector: FaultInjector = None,
) -> SurvivingArchiveCopyVerificationReport:
    """Verify fresh, independent copies while excluding only the pruned primary.

    The remaining copies intentionally retain the full pre-prune archive. They
    are recovery copies, not the pruned primary prefix. Their inventory must
    remain identical to one another and contain the exact segment pair named
    by the deletion intent. The original full-copy verifier is unchanged.
    """
    registry, registry_digest = _read_registry(registry_path)
    copies, require_devices, require_domains, minimum = _load_copies(registry)
    primary_values = [item for item in copies if item.placement_claim == "primary"]
    if len(primary_values) != 1:
        raise ValueError("copy registry must declare exactly one primary copy")
    primary = primary_values[0]
    if primary.copy_id in {item.copy_id for item in intent.surviving_copies}:
        raise ValueError("the primary archive copy cannot be listed as a surviving copy")

    survivors = [
        item for item in copies
        if item.copy_id != primary.copy_id and item.placement_claim != "offsite_attested"
    ]
    expected_ids = {item.copy_id for item in intent.surviving_copies}
    actual_ids = {item.copy_id for item in survivors}
    if not expected_ids or expected_ids != actual_ids:
        raise ValueError("surviving copy identities do not match the durable deletion intent")
    if len(survivors) < minimum:
        raise ValueError("fewer than the required number of surviving archive copies remain")
    _validate_independence(
        survivors,
        require_distinct_devices=require_devices,
        require_distinct_failure_domains=require_domains,
    )

    expected_domains = {
        item.copy_id: item.failure_domain for item in intent.surviving_copies
    }
    for copy in survivors:
        if expected_domains.get(copy.copy_id) != copy.failure_domain:
            raise ValueError("surviving copy failure domain differs from the durable deletion intent")

    evidence_root, _ = _secure_directory(
        evidence_directory,
        field="surviving-copy verification evidence directory",
    )
    for copy in copies:
        if (
            evidence_root == copy.archive_root
            or evidence_root in copy.archive_root.parents
            or copy.archive_root in evidence_root.parents
        ):
            raise ValueError("verification evidence directory must be outside every archive copy")

    timestamp = now or datetime.now(UTC)
    if timestamp.tzinfo is None or timestamp.utcoffset() != UTC.utcoffset(timestamp):
        raise ValueError("verification timestamp must be timezone-aware UTC")
    verified_at = timestamp.astimezone(UTC).isoformat().replace("+00:00", "Z")
    verification_id = uuid4().hex

    target_segments = [
        {
            "kind": item.kind,
            "segment_id": item.segment_id,
            "sha256": item.sha256,
            "sequence_start": item.sequence_start,
            "sequence_end": item.sequence_end,
        }
        for item in intent.segments
    ]
    if len(target_segments) != 2:
        raise ValueError("deletion intent must contain exactly one complete paired segment set")

    verified_copies: list[dict[str, Any]] = []
    common_fingerprint: tuple[tuple[object, ...], ...] | None = None
    total_segments = 0
    for copy in survivors:
        paired_report = verify_paired_journal_archives(copy.archive_root, copy.archive_root)
        segments = _collect_segments(
            copy.archive_root,
            evidence_segments_checked=paired_report.evidence_segments_checked,
            trace_segments_checked=paired_report.trace_segments_checked,
        )
        _verify_intent_segments_present(
            copy.archive_root,
            tuple(intent.segments),
            expected_pair_id=intent.pair_id,
        )
        fingerprint = tuple(
            (
                item["journal_kind"],
                item["first_sequence"],
                item["last_sequence"],
                item["manifest_sha256"],
                item["manifest_file_sha256"],
                item["artifact_sha256"],
            )
            for item in segments
        )
        if common_fingerprint is None:
            common_fingerprint = fingerprint
        elif fingerprint != common_fingerprint:
            raise ValueError("surviving archive copies do not contain identical verified segments")
        total_segments += len(segments)
        verified_copies.append(
            {
                "copy_id": copy.copy_id,
                "archive_root": str(copy.archive_root),
                "failure_domain": copy.failure_domain,
                "placement_claim": copy.placement_claim,
                "offsite_independently_verified": False,
                "device_id": copy.device_id,
                "evidence_head_sha256": paired_report.evidence_head_sha256,
                "evidence_manifest_sha256": paired_report.evidence_manifest_sha256,
                "trace_head_sha256": paired_report.trace_head_sha256,
                "trace_manifest_sha256": paired_report.trace_manifest_sha256,
                "segments": [
                    {
                        **segment,
                        "verified_at_utc": verified_at,
                        "verifier_version": COPY_VERIFIER_VERSION,
                    }
                    for segment in segments
                ],
            }
        )

    prior_evidence_digests = sorted(
        {item.verification_sha256 for item in intent.surviving_copies}
    )
    document: dict[str, Any] = {
        "schema_version": COPY_EVIDENCE_SCHEMA_VERSION,
        "event": "surviving_archive_copy_verification",
        "verification_id": verification_id,
        "verified_at_utc": verified_at,
        "verifier_version": COPY_VERIFIER_VERSION,
        "registry_sha256": registry_digest,
        "deletion_id": intent.deletion_id,
        "pair_id": intent.pair_id,
        "excluded_primary_copy_id": primary.copy_id,
        "prior_verification_evidence_sha256": prior_evidence_digests,
        "target_segments": target_segments,
        "copies": verified_copies,
    }
    _inject(fault_injector, "before_evidence_publish")
    evidence_path = _publish_evidence(
        evidence_root,
        document,
        fault_injector=fault_injector,
    )
    return SurvivingArchiveCopyVerificationReport(
        verification_id=verification_id,
        evidence_path=str(evidence_path),
        verified_at_utc=verified_at,
        excluded_primary_copy_id=primary.copy_id,
        copies_verified=len(verified_copies),
        segments_verified=total_segments,
    )


@dataclass(frozen=True, slots=True)
class AnchorAwareArchiveCopyVerificationReport:
    verification_id: str
    evidence_path: str
    verified_at_utc: str
    copies_verified: int
    segments_verified: int
    primary_copy_id: str
    primary_unanchored_prefix_segment_ids: tuple[str, ...]
    primary_reports: dict[str, Any]
    primary_index: dict[
        str, tuple[Literal["evidence", "decision_trace"], Path, Path, dict[str, Any]]
    ]
    primary_unanchored_prefix_segments: tuple[RetentionSegmentRef, ...]
    previous_anchor_pair_segments: tuple[RetentionSegmentRef, ...]
    previous_anchor_pair_created_at_utc: str | None


def _discover_anchor_inventory(
    archive_root: Path,
    *,
    journal_kind: Literal["evidence", "decision_trace"],
    schema_version: int,
) -> list[tuple[int, int, str, Path, Path, dict[str, Any]]]:
    if archive_root.is_symlink():
        raise ValueError("archive directory must not be a symlink")
    root = archive_root.resolve(strict=True)
    if not root.is_dir():
        raise ValueError("archive path must be a directory")
    discovered: list[tuple[int, int, str, Path, Path, dict[str, Any]]] = []
    for manifest_path in sorted(root.rglob("*.manifest.json")):
        relative = manifest_path.relative_to(root)
        if any(part.startswith(".") for part in relative.parts):
            continue
        if manifest_path.is_symlink() or not manifest_path.is_file():
            raise ValueError("archive manifest must be a regular, non-symlink file")
        document = _require_mapping(json.loads(manifest_path.read_bytes()), "segment manifest")
        kind = document.get("journal_kind")
        if kind not in {"evidence", "decision_trace"}:
            raise ValueError("archive manifest has an unsupported journal kind")
        if kind != journal_kind:
            continue
        document_schema = document.get("schema_version")
        if (
            isinstance(document_schema, bool)
            or not isinstance(document_schema, int)
            or document_schema != schema_version
        ):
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
        if root not in resolved_manifest.parents or resolved_database.parent != resolved_manifest.parent:
            raise ValueError("archive segment artifacts escape their published directory")
        cursor = manifest_path.parent
        while cursor != root:
            if cursor.is_symlink():
                raise ValueError("archive segment directory must not contain symlinks")
            cursor = cursor.parent
        discovered.append((first, last, segment_id, resolved_database, resolved_manifest, document))
    if not discovered:
        raise ValueError(f"{journal_kind} archive contains no segment manifests")
    discovered.sort(key=lambda item: (item[0], item[1]))
    ids = [item[2] for item in discovered]
    if len(ids) != len(set(ids)):
        raise ValueError(f"{journal_kind} archive contains duplicate segment IDs")
    return discovered


def _anchor_inventory_record(
    journal_kind: Literal["evidence", "decision_trace"],
    segment: tuple[int, int, str, Path, Path, dict[str, Any]],
) -> dict[str, Any]:
    first, last, segment_id, database, manifest, document = segment
    raw_manifest = manifest.read_bytes()
    payload = {key: value for key, value in document.items() if key != "manifest_sha256"}
    manifest_digest = hashlib.sha256(canonical_json(payload)).hexdigest()
    if document.get("manifest_sha256") != manifest_digest:
        raise ValueError("archive manifest self-digest mismatch")
    database_digest = _sha256_file(database)
    if document.get("database_sha256") != database_digest:
        raise ValueError("archive segment database digest mismatch")
    return {
        "segment_id": segment_id,
        "journal_kind": journal_kind,
        "first_sequence": first,
        "last_sequence": last,
        "last_entry_sha256": document.get("last_entry_sha256"),
        "first_previous_sha256": document.get("first_previous_sha256"),
        "previous_manifest_sha256": document.get("previous_manifest_sha256"),
        "rotation_id": document.get("rotation_id"),
        "created_at_utc": document.get("created_at_utc"),
        "manifest_sha256": manifest_digest,
        "manifest_file_sha256": hashlib.sha256(raw_manifest).hexdigest(),
        "database_sha256": database_digest,
    }


def _anchor_suffix_index(
    inventory: list[tuple[int, int, str, Path, Path, dict[str, Any]]],
    first_segment_id: str,
) -> int:
    index = next(
        (position for position, item in enumerate(inventory) if item[2] == first_segment_id),
        None,
    )
    if index is None:
        raise ValueError("anchor first retained segment is missing from the archive")
    return index


def _verify_evidence_segment(path: Path, start: int, previous: str):
    store = SQLiteEvidenceStore(path, trusted_checkpoint=(start - 1, previous))
    return store.verify_segment(start_sequence=start, previous_sha256=previous)


def _verify_trace_segment(path: Path, start: int, previous: str):
    store = SQLiteDecisionTraceStore(path, trusted_checkpoint=(start - 1, previous))
    return store.verify_segment(start_sequence=start, previous_sha256=previous)


def _anchor_retained_fingerprint(reports: dict[str, Any]) -> tuple[tuple[object, ...], ...]:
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
            for kind in ("evidence", "decision_trace")
            for item in reports[kind].segment_metadata
        )
    )


def _load_anchor_chain(
    trust_directory: str | Path,
    current_anchor_raw: bytes,
    *,
    trust_store: Any,
    provider: Any,
) -> list[Any]:
    root, _trust_device = _secure_directory(
        trust_directory,
        field="anchor trust directory",
    )
    current = verify_retention_anchor(
        current_anchor_raw,
        trust_store=trust_store,
        provider=provider,
    )
    current_path = root / f"anchor-{current.generation}-{current.sha256}.json"
    if current_path.is_symlink() or not current_path.is_file():
        raise ValueError("current signed anchor file is missing or unsafe")
    if current_path.read_bytes() != current_anchor_raw:
        raise ValueError("current signed anchor bytes differ from the trust-directory file")

    chain = [current]
    while current.generation > 1:
        document = _require_mapping(current.document, "current anchor document")
        previous_sha = document.get("previous_anchor_sha256")
        if not isinstance(previous_sha, str) or not _DIGEST.fullmatch(previous_sha):
            raise ValueError("previous anchor digest is missing or invalid")
        previous_path = root / f"anchor-{current.generation - 1}-{previous_sha}.json"
        if previous_path.is_symlink() or not previous_path.is_file():
            raise ValueError("previous signed anchor file is missing or unsafe")
        previous = verify_retention_anchor(
            previous_path.read_bytes(),
            trust_store=trust_store,
            provider=provider,
        )
        if (
            previous.generation != current.generation - 1
            or previous.sha256 != previous_sha
        ):
            raise ValueError("signed anchor history is not a contiguous generation chain")
        chain.append(previous)
        current = previous

    genesis_document = _require_mapping(chain[-1].document, "genesis anchor document")
    if genesis_document.get("previous_anchor_sha256") is not None:
        raise ValueError("genesis anchor must not reference a previous anchor")
    chain.reverse()
    return chain


def verify_anchor_aware_archive_copies(
    registry_path: str | Path,
    evidence_directory: str | Path,
    anchor_raw: bytes,
    *,
    trust_directory: str | Path,
    trust_store: Any,
    provider: Any,
    now: datetime | None = None,
) -> AnchorAwareArchiveCopyVerificationReport:
    """Verify a retained primary suffix against full-history redundant copies.

    The primary may have a pruned prefix, while every independently verified
    recovery copy must still verify from genesis. A pre-generation-one legacy
    prefix is verified against those copies and preserved; files from previously
    anchored/pruned pairs are reported for intent recovery, never treated as
    part of the current retained chain.
    """
    anchor_chain = _load_anchor_chain(
        trust_directory,
        anchor_raw,
        trust_store=trust_store,
        provider=provider,
    )
    verified_anchor = anchor_chain[-1]
    anchor_document = _require_mapping(verified_anchor.document, "verified retention anchor")
    journals = _require_mapping(anchor_document.get("journals"), "anchor journals")
    evidence_anchor = _require_mapping(journals.get("evidence"), "evidence anchor")
    trace_anchor = _require_mapping(journals.get("decision_trace"), "decision-trace anchor")
    first_evidence_id = _require_text(
        evidence_anchor.get("first_retained_segment_id"),
        "anchor first evidence segment ID",
    )
    first_trace_id = _require_text(
        trace_anchor.get("first_retained_segment_id"),
        "anchor first DecisionTrace segment ID",
    )
    anchor_survivors_value = anchor_document.get("surviving_copies")
    if not isinstance(anchor_survivors_value, list):
        raise ValueError("anchor surviving-copy inventory must be an array")
    anchor_survivors: dict[str, str] = {}
    anchor_prior_evidence: dict[str, str] = {}
    for value in cast(list[object], anchor_survivors_value):
        item = _require_mapping(value, "anchor surviving copy")
        copy_id = _require_text(item.get("copy_id"), "anchor surviving copy ID")
        failure_domain = _require_text(item.get("failure_domain"), "anchor surviving failure domain")
        prior_digest = item.get("verification_evidence_sha256")
        if not isinstance(prior_digest, str) or not _DIGEST.fullmatch(prior_digest):
            raise ValueError("anchor surviving-copy evidence digest is invalid")
        if copy_id in anchor_survivors:
            raise ValueError("anchor surviving-copy IDs must be unique")
        anchor_survivors[copy_id] = failure_domain
        anchor_prior_evidence[copy_id] = prior_digest

    registry_document, registry_digest = _read_registry(registry_path)
    copies, require_devices, require_domains, minimum = _load_copies(registry_document)
    _validate_independence(
        copies,
        require_distinct_devices=require_devices,
        require_distinct_failure_domains=require_domains,
    )
    primary_matches = [copy for copy in copies if copy.placement_claim == "primary"]
    if len(primary_matches) != 1:
        raise ValueError("copy registry must contain exactly one primary archive")
    primary = primary_matches[0]
    survivors = [
        copy
        for copy in copies
        if copy.placement_claim not in {"primary", "offsite_attested"}
    ]
    survivor_inventory = {
        copy.copy_id: copy.failure_domain
        for copy in survivors
    }
    if anchor_survivors != survivor_inventory:
        raise ValueError("anchor surviving-copy inventory differs from verified local survivors")
    if len(copies) < minimum:
        raise ValueError("fewer than the required number of archive copies are registered")

    evidence_root, _evidence_device = _secure_directory(evidence_directory, field="evidence_directory")
    trust_root, _trust_device = _secure_directory(
        trust_directory,
        field="anchor trust directory",
    )
    if (
        trust_root == evidence_root
        or trust_root in evidence_root.parents
        or evidence_root in trust_root.parents
    ):
        raise ValueError("anchor trust and copy evidence directories must be independent")
    for copy in copies:
        for protected_root, label in (
            (evidence_root, "copy evidence"),
            (trust_root, "anchor trust"),
        ):
            if (
                protected_root == copy.archive_root
                or copy.archive_root in protected_root.parents
                or protected_root in copy.archive_root.parents
            ):
                raise ValueError(f"{label} directory must be outside every archive copy")

    timestamp = datetime.now(UTC) if now is None else now
    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        raise ValueError("verification timestamp must be timezone-aware")
    verified_at = timestamp.astimezone(UTC).isoformat().replace("+00:00", "Z")
    inventories: dict[str, dict[tuple[str, str], dict[str, Any]]] = {}
    inventory_orders: dict[str, dict[str, list[str]]] = {}
    primary_reports: dict[str, Any] | None = None
    primary_index: dict[
        str, tuple[Literal["evidence", "decision_trace"], Path, Path, dict[str, Any]]
    ] | None = None
    primary_prefix_ids: list[str] = []
    expected_retained_fingerprint: tuple[tuple[object, ...], ...] | None = None
    segments_verified = 0
    copy_records: list[dict[str, Any]] = []

    for copy in copies:
        evidence_inventory = _discover_anchor_inventory(
            copy.archive_root,
            journal_kind="evidence",
            schema_version=EVIDENCE_SCHEMA_VERSION,
        )
        trace_inventory = _discover_anchor_inventory(
            copy.archive_root,
            journal_kind="decision_trace",
            schema_version=TRACE_SCHEMA_VERSION,
        )
        evidence_start = _anchor_suffix_index(evidence_inventory, first_evidence_id)
        trace_start = _anchor_suffix_index(trace_inventory, first_trace_id)
        evidence_suffix = evidence_inventory[evidence_start:]
        trace_suffix = trace_inventory[trace_start:]
        suffix_segments = {
            "evidence": [(item[3], item[4]) for item in evidence_suffix],
            "decision_trace": [(item[3], item[4]) for item in trace_suffix],
        }
        reports = verify_retained_prefix_pair(
            anchor_raw,
            segments=suffix_segments,
            schema_versions={
                "evidence": EVIDENCE_SCHEMA_VERSION,
                "decision_trace": TRACE_SCHEMA_VERSION,
            },
            verify_segments={
                "evidence": _verify_evidence_segment,
                "decision_trace": _verify_trace_segment,
            },
            trust_store=trust_store,
            provider=provider,
        )
        if any(not reports[kind].valid for kind in ("evidence", "decision_trace")):
            raise ValueError("retained-prefix verification failed")
        fingerprint = _anchor_retained_fingerprint(reports)
        if expected_retained_fingerprint is None:
            expected_retained_fingerprint = fingerprint
        elif fingerprint != expected_retained_fingerprint:
            raise ValueError("retained-prefix inventories differ across archive copies")

        full_inventory = {
            ("evidence", item[2]): _anchor_inventory_record("evidence", item)
            for item in evidence_inventory
        }
        full_inventory.update({
            ("decision_trace", item[2]): _anchor_inventory_record("decision_trace", item)
            for item in trace_inventory
        })
        inventories[copy.copy_id] = full_inventory
        inventory_orders[copy.copy_id] = {
            "evidence": [item[2] for item in evidence_inventory],
            "decision_trace": [item[2] for item in trace_inventory],
        }

        if copy.placement_claim == "primary":
            primary_reports = reports
            primary_index = {}
            for kind, inventory in (
                ("evidence", evidence_suffix),
                ("decision_trace", trace_suffix),
            ):
                for item in inventory:
                    if item[2] in primary_index:
                        raise ValueError("primary archive segment IDs must be unique across journals")
                    primary_index[item[2]] = (
                        cast(Literal["evidence", "decision_trace"], kind),
                        item[3],
                        item[4],
                        item[5],
                    )
            primary_prefix_ids = [
                f"{kind}:{item[2]}"
                for kind, inventory, start in (
                    ("evidence", evidence_inventory, evidence_start),
                    ("decision_trace", trace_inventory, trace_start),
                )
                for item in inventory[:start]
            ]
            segments_verified += len(evidence_suffix) + len(trace_suffix)
            copy_records.append({
                "copy_id": copy.copy_id,
                "archive_root": str(copy.archive_root),
                "failure_domain": copy.failure_domain,
                "placement_claim": copy.placement_claim,
                "verification_status": "retained_prefix_verified",
                "full_history_verified": False,
                "retained_prefix_verified": True,
                "retained_prefix_segment_count": len(evidence_suffix) + len(trace_suffix),
                "unanchored_prefix_segment_ids": primary_prefix_ids,
                "verified_at_utc": verified_at,
                "prior_verification_evidence_sha256": None,
            })
            continue

        full_report = verify_paired_journal_archives(copy.archive_root, copy.archive_root)
        if (
            full_report.evidence_segments_checked != len(evidence_inventory)
            or full_report.trace_segments_checked != len(trace_inventory)
            or len(evidence_inventory) != len(trace_inventory)
        ):
            raise ValueError("surviving full-history inventory count mismatch")
        for evidence_item, trace_item in zip(evidence_inventory, trace_inventory, strict=True):
            if (
                evidence_item[5].get("rotation_id") != trace_item[5].get("rotation_id")
                or evidence_item[5].get("created_at_utc")
                != trace_item[5].get("created_at_utc")
            ):
                raise ValueError("surviving Evidence/DecisionTrace rotation identities differ")
        segments_verified += len(evidence_inventory) + len(trace_inventory)
        is_independent_survivor = copy.placement_claim != "offsite_attested"
        copy_records.append({
            "copy_id": copy.copy_id,
            "archive_root": str(copy.archive_root),
            "failure_domain": copy.failure_domain,
            "placement_claim": copy.placement_claim,
            "verification_status": (
                "full_history_and_retained_prefix_verified"
                if is_independent_survivor
                else "offsite_content_verified_not_independent"
            ),
            "full_history_verified": True,
            "retained_prefix_verified": True,
            "independent_survivor": is_independent_survivor,
            "full_history_segment_count": len(evidence_inventory) + len(trace_inventory),
            "retained_prefix_segment_count": len(evidence_suffix) + len(trace_suffix),
            "verified_at_utc": verified_at,
            "prior_verification_evidence_sha256": anchor_prior_evidence.get(copy.copy_id),
        })

    if primary_reports is None or primary_index is None:
        raise ValueError("primary archive retained prefix was not verified")
    if not survivors:
        raise ValueError("no independently verified surviving copies are available")
    reference_inventory = inventories[survivors[0].copy_id]
    reference_order = inventory_orders[survivors[0].copy_id]
    for survivor in survivors[1:]:
        if (
            inventories[survivor.copy_id] != reference_inventory
            or inventory_orders[survivor.copy_id] != reference_order
        ):
            raise ValueError("surviving full-history inventories differ")
    for offsite_copy in (
        copy for copy in copies if copy.placement_claim == "offsite_attested"
    ):
        if (
            inventories[offsite_copy.copy_id] != reference_inventory
            or inventory_orders[offsite_copy.copy_id] != reference_order
        ):
            raise ValueError("offsite-attested full-history inventory differs from verified survivors")

    legacy_prefix_ids: list[str] = []
    unanchored_prefix_ids: list[str] = []
    anchor_chain_segment_ids: dict[str, list[str]] = {
        "evidence": [],
        "decision_trace": [],
    }
    for kind in ("evidence", "decision_trace"):
        full_ids = reference_order[kind]
        positions = {segment_id: index for index, segment_id in enumerate(full_ids)}
        chain_positions: list[int] = []
        chain_segment_ids: list[str] = []
        for generation_index, chain_anchor in enumerate(anchor_chain):
            chain_document = _require_mapping(chain_anchor.document, "anchor history document")
            chain_journals = _require_mapping(
                chain_document.get("journals"),
                "anchor history journals",
            )
            journal_anchor = _require_mapping(
                chain_journals.get(kind),
                f"{kind} anchor history",
            )
            segment_id = _require_text(
                journal_anchor.get("first_retained_segment_id"),
                f"{kind} anchor history segment ID",
            )
            pair_id = _require_text(
                chain_document.get("pair_id"),
                "anchor history pair ID",
            )
            position = positions.get(segment_id)
            if position is None:
                raise ValueError("anchor history segment is missing from surviving full history")
            if chain_positions and position != chain_positions[-1] + 1:
                raise ValueError(
                    "anchor history must advance exactly one paired rotation per generation"
                )
            chain_positions.append(position)
            chain_segment_ids.append(segment_id)
            anchor_chain_segment_ids[kind].append(segment_id)
            record = reference_inventory[(kind, segment_id)]
            if (
                record["rotation_id"] != pair_id
                or record["first_sequence"] != journal_anchor.get("first_retained_first_sequence")
                or record["last_sequence"] != journal_anchor.get("first_retained_last_sequence")
                or record["first_previous_sha256"] != journal_anchor.get("first_previous_sha256")
                or record["previous_manifest_sha256"] != journal_anchor.get("previous_manifest_sha256")
            ):
                raise ValueError(
                    "anchor history boundary differs from the verified rotation manifest"
                )
            if generation_index > 0:
                previous_segment_id = chain_segment_ids[-2]
                previous_record = reference_inventory[(kind, previous_segment_id)]
                if (
                    journal_anchor.get("last_pruned_sequence") != previous_record["last_sequence"]
                    or journal_anchor.get("last_pruned_entry_sha256")
                    != previous_record["last_entry_sha256"]
                    or journal_anchor.get("last_pruned_manifest_sha256")
                    != previous_record["manifest_sha256"]
                ):
                    raise ValueError(
                        "anchor pruned boundary differs from the preceding signed rotation pair"
                    )
            elif position > 0:
                legacy_predecessor = reference_inventory[(kind, full_ids[position - 1])]
                if (
                    journal_anchor.get("last_pruned_sequence")
                    != legacy_predecessor["last_sequence"]
                    or journal_anchor.get("last_pruned_entry_sha256")
                    != legacy_predecessor["last_entry_sha256"]
                    or journal_anchor.get("last_pruned_manifest_sha256")
                    != legacy_predecessor["manifest_sha256"]
                ):
                    raise ValueError(
                        "genesis anchor boundary differs from the verified legacy prefix"
                    )
            elif (
                journal_anchor.get("last_pruned_sequence") != 0
                or journal_anchor.get("last_pruned_entry_sha256") != GENESIS
                or journal_anchor.get("last_pruned_manifest_sha256") != GENESIS
            ):
                raise ValueError("genesis anchor boundary differs from the journal genesis")

        if full_ids[chain_positions[0] : chain_positions[-1]] != chain_segment_ids[:-1]:
            raise ValueError("anchor generations do not cover the complete pruned prefix")
        legacy_ids = set(full_ids[: chain_positions[0]])
        pruned_ids = set(chain_segment_ids[:-1])
        for prefix_key in primary_prefix_ids:
            prefix_kind, segment_id = prefix_key.split(":", 1)
            if prefix_kind != kind:
                continue
            record = inventories[primary.copy_id][(kind, segment_id)]
            if reference_inventory.get((kind, segment_id)) != record:
                raise ValueError("primary pre-anchor segment differs from surviving full history")
            if segment_id in legacy_ids:
                legacy_prefix_ids.append(prefix_key)
            elif segment_id in pruned_ids:
                unanchored_prefix_ids.append(prefix_key)
            else:
                raise ValueError("primary pre-anchor segment is outside the signed anchor history")

    for index in range(len(anchor_chain)):
        evidence_record = reference_inventory[
            ("evidence", anchor_chain_segment_ids["evidence"][index])
        ]
        trace_record = reference_inventory[
            ("decision_trace", anchor_chain_segment_ids["decision_trace"][index])
        ]
        if evidence_record["created_at_utc"] != trace_record["created_at_utc"]:
            raise ValueError("paired anchor history manifests have different rotation timestamps")

    for record in copy_records:
        if record.get("copy_id") == primary.copy_id:
            record["legacy_prefix_segment_ids"] = legacy_prefix_ids
            record["unanchored_prefix_segment_ids"] = unanchored_prefix_ids

    primary_unanchored_prefix_segments: list[RetentionSegmentRef] = []
    for value in unanchored_prefix_ids:
        kind_value, segment_id = value.split(":", 1)
        if kind_value not in {"evidence", "decision_trace"}:
            raise ValueError("unanchored prefix segment kind is unsupported")
        kind = cast(Literal["evidence", "decision_trace"], kind_value)
        record = inventories[primary.copy_id][(kind, segment_id)]
        primary_unanchored_prefix_segments.append(
            RetentionSegmentRef(
                kind=kind,
                segment_id=segment_id,
                sha256=cast(str, record["database_sha256"]),
                sequence_start=cast(int, record["first_sequence"]),
                sequence_end=cast(int, record["last_sequence"]),
            )
        )

    previous_anchor_pair_segments: list[RetentionSegmentRef] = []
    previous_anchor_pair_created_at_utc: str | None = None
    if len(anchor_chain) > 1:
        previous_pair_records: dict[str, dict[str, Any]] = {}
        for kind in ("evidence", "decision_trace"):
            previous_segment_id = anchor_chain_segment_ids[kind][-2]
            record = reference_inventory[(kind, previous_segment_id)]
            previous_pair_records[kind] = record
            previous_anchor_pair_segments.append(
                RetentionSegmentRef(
                    kind=kind,
                    segment_id=previous_segment_id,
                    sha256=cast(str, record["database_sha256"]),
                    sequence_start=cast(int, record["first_sequence"]),
                    sequence_end=cast(int, record["last_sequence"]),
                )
            )
        evidence_created_at = previous_pair_records["evidence"].get("created_at_utc")
        trace_created_at = previous_pair_records["decision_trace"].get("created_at_utc")
        if not isinstance(evidence_created_at, str) or evidence_created_at != trace_created_at:
            raise ValueError("previous anchor pair creation timestamps differ")
        previous_anchor_pair_created_at_utc = evidence_created_at

    verification_id = uuid4().hex
    document = {
        "schema_version": COPY_EVIDENCE_SCHEMA_VERSION,
        "event": "anchor_aware_archive_copy_verification",
        "verifier_version": COPY_VERIFIER_VERSION,
        "verification_id": verification_id,
        "verified_at_utc": verified_at,
        "registry_sha256": registry_digest,
        "anchor": {
            "anchor_id": verified_anchor.anchor_id,
            "generation": verified_anchor.generation,
            "sha256": verified_anchor.sha256,
        },
        "anchor_history": [
            {
                "anchor_id": chain_anchor.anchor_id,
                "generation": chain_anchor.generation,
                "sha256": chain_anchor.sha256,
                "previous_anchor_sha256": _require_mapping(
                    chain_anchor.document,
                    "anchor history document",
                ).get("previous_anchor_sha256"),
                "pair_id": _require_mapping(
                    chain_anchor.document,
                    "anchor history document",
                ).get("pair_id"),
                "first_retained_segment_ids": {
                    kind: _require_mapping(
                        _require_mapping(
                            _require_mapping(
                                chain_anchor.document,
                                "anchor history document",
                            ).get("journals"),
                            "anchor history journals",
                        ).get(kind),
                        f"{kind} anchor history",
                    ).get("first_retained_segment_id")
                    for kind in ("evidence", "decision_trace")
                },
            }
            for chain_anchor in anchor_chain
        ],
        "primary_copy_id": primary.copy_id,
        "primary_legacy_prefix_segment_ids": legacy_prefix_ids,
        "primary_unanchored_prefix_segment_ids": unanchored_prefix_ids,
        "primary_unanchored_prefix_segments": [
            {
                "kind": item.kind,
                "segment_id": item.segment_id,
                "sha256": item.sha256,
                "sequence_start": item.sequence_start,
                "sequence_end": item.sequence_end,
            }
            for item in primary_unanchored_prefix_segments
        ],
        "previous_anchor_pair_segments": [
            {
                "kind": item.kind,
                "segment_id": item.segment_id,
                "sha256": item.sha256,
                "sequence_start": item.sequence_start,
                "sequence_end": item.sequence_end,
            }
            for item in previous_anchor_pair_segments
        ],
        "previous_anchor_pair_created_at_utc": previous_anchor_pair_created_at_utc,
        "minimum_verified_copies": minimum,
        "verified_surviving_copy_count": len(survivors),
        "copies_verified": len(copies),
        "segments_verified": segments_verified,
        "copies": copy_records,
    }
    evidence_path = _publish_evidence(evidence_root, document, fault_injector=None)
    return AnchorAwareArchiveCopyVerificationReport(
        verification_id=verification_id,
        evidence_path=str(evidence_path),
        verified_at_utc=verified_at,
        copies_verified=len(copies),
        segments_verified=segments_verified,
        primary_copy_id=primary.copy_id,
        primary_unanchored_prefix_segment_ids=tuple(unanchored_prefix_ids),
        primary_reports=primary_reports,
        primary_index=primary_index,
        primary_unanchored_prefix_segments=tuple(primary_unanchored_prefix_segments),
        previous_anchor_pair_segments=tuple(previous_anchor_pair_segments),
        previous_anchor_pair_created_at_utc=previous_anchor_pair_created_at_utc,
    )


def load_archive_copy_entries(registry_path: str | Path) -> tuple[Any, ...]:
    """Load validated primary and recovery-copy entries from the configured registry."""
    registry, _registry_sha256 = _read_registry(registry_path)
    copies, _registry_id, _schema_version, _created_at_utc = _load_copies(registry)
    return tuple(copies)


def discover_archive_inventory(
    archive_root: str | Path,
    *,
    journal_kind: Literal["evidence", "decision_trace"],
    schema_version: int,
) -> tuple[tuple[int, int, str, Path, Path, dict[str, Any]], ...]:
    """Return the validated manifest/database inventory for one archive journal."""
    return tuple(
        _discover_anchor_inventory(
            Path(archive_root),
            journal_kind=journal_kind,
            schema_version=schema_version,
        )
    )

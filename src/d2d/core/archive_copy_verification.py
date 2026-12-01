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
from typing import Any, cast
from uuid import uuid4

from d2d.core.journal_quiescence import canonical_json
from d2d.core.journal_restore import verify_paired_journal_archives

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
                and (first_sequence != 0 or last_sequence != 0)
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

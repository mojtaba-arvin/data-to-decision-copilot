"""Signed, paired retention-anchor envelopes.

This module defines the cryptographic and structural boundary for retained-prefix
anchors. It does not delete archive segments or change the genesis-only chain
verifier; callers must keep retention disabled until those integrations exist.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol, cast

from d2d.core.archive_signatures import (
    ArchiveTrustStore,
    Ed25519KeyProvider,
)

_FORMAT_VERSION = 1
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_MAX_ANCHOR_BYTES = 64 * 1024
_JOURNALS = ("evidence", "decision_trace")


def _canonical(value: Any) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def _digest(value: object, field: str) -> str:
    if not isinstance(value, str) or not _SHA256.fullmatch(value):
        raise ValueError(f"{field} must be a lowercase SHA-256 digest")
    return value


def _identifier(value: object, field: str) -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise ValueError(f"{field} is invalid")
    return value


def _utc(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("verified_at_utc must be a UTC timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("verified_at_utc is invalid") from exc
    if parsed.tzinfo is None or parsed.utcoffset() != timedelta(0):
        raise ValueError("verified_at_utc must use UTC")
    return parsed.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _mapping(value: object, field: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{field} must be an object")
    return cast(dict[str, Any], value)


def _positive_int(value: object, field: str, *, allow_zero: bool = False) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field} must be an integer")
    if value < (0 if allow_zero else 1):
        raise ValueError(f"{field} is out of range")
    return value


@dataclass(frozen=True, slots=True)
class RetentionAnchorSignature:
    algorithm: str
    key_id: str
    signed_at_utc: str
    signature_base64: str

    def to_document(self) -> dict[str, str]:
        return {
            "algorithm": self.algorithm,
            "key_id": self.key_id,
            "signed_at_utc": self.signed_at_utc,
            "signature_base64": self.signature_base64,
        }


@dataclass(frozen=True, slots=True)
class RetentionAnchor:
    document: Mapping[str, Any]

    @property
    def generation(self) -> int:
        return int(self.document["generation"])

    @property
    def anchor_id(self) -> str:
        return str(self.document["anchor_id"])

    @property
    def sha256(self) -> str:
        return hashlib.sha256(_canonical(dict(self.document))).hexdigest()

    def to_bytes(self) -> bytes:
        validate_retention_anchor(self.document)
        return _canonical(dict(self.document))


@dataclass(frozen=True, slots=True)
class RetentionAnchorEnvelope:
    anchor: RetentionAnchor
    signature: RetentionAnchorSignature

    def to_bytes(self) -> bytes:
        document = {
            "format_version": _FORMAT_VERSION,
            "anchor": dict(self.anchor.document),
            "signature": self.signature.to_document(),
        }
        raw = _canonical(document)
        if len(raw) > _MAX_ANCHOR_BYTES:
            raise ValueError("retention anchor envelope exceeds the size limit")
        return raw

    @classmethod
    def from_bytes(cls, raw: bytes) -> RetentionAnchorEnvelope:
        if len(raw) > _MAX_ANCHOR_BYTES:
            raise ValueError("retention anchor envelope exceeds the size limit")
        try:
            parsed = json.loads(raw)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("retention anchor envelope is invalid JSON") from exc
        if not isinstance(parsed, dict) or raw != _canonical(parsed):
            raise ValueError("retention anchor envelope must be canonical JSON")
        document = cast(dict[str, Any], parsed)
        if set(document) != {"format_version", "anchor", "signature"}:
            raise ValueError("retention anchor envelope fields are incomplete or unexpected")
        if type(document["format_version"]) is not int or document["format_version"] != _FORMAT_VERSION:
            raise ValueError("unsupported retention anchor envelope version")
        anchor_document = _mapping(document["anchor"], "anchor")
        validate_retention_anchor(anchor_document)
        signature_document = _mapping(document["signature"], "signature")
        if set(signature_document) != {"algorithm", "key_id", "signed_at_utc", "signature_base64"}:
            raise ValueError("retention anchor signature fields are incomplete or unexpected")
        if signature_document["algorithm"] != "Ed25519":
            raise ValueError("unsupported retention anchor signature algorithm")
        key_id = _identifier(signature_document["key_id"], "signature.key_id")
        signed_at = _utc(signature_document["signed_at_utc"])
        signature_text = signature_document["signature_base64"]
        if not isinstance(signature_text, str):
            raise ValueError("retention anchor signature must be base64 text")
        try:
            signature = base64.b64decode(signature_text, validate=True)
        except (ValueError, TypeError) as exc:
            raise ValueError("retention anchor signature is malformed") from exc
        if len(signature) != 64:
            raise ValueError("Ed25519 retention anchor signatures must be 64 bytes")
        return cls(
            RetentionAnchor(anchor_document),
            RetentionAnchorSignature("Ed25519", key_id, signed_at, signature_text),
        )


def validate_retention_anchor(document: Mapping[str, Any]) -> None:
    expected = {
        "format_version", "anchor_id", "generation", "previous_anchor_sha256",
        "pair_id", "verified_at_utc", "verification_evidence_sha256",
        "verifier_version", "surviving_copies", "journals",
    }
    if set(document) != expected:
        raise ValueError("retention anchor fields are incomplete or unexpected")
    if type(document["format_version"]) is not int or document["format_version"] != _FORMAT_VERSION:
        raise ValueError("unsupported retention anchor format version")
    _identifier(document["anchor_id"], "anchor_id")
    _positive_int(document["generation"], "generation")
    previous = document["previous_anchor_sha256"]
    if document["generation"] == 1:
        if previous is not None:
            raise ValueError("genesis retention anchor cannot have a previous digest")
    else:
        _digest(previous, "previous_anchor_sha256")
    _identifier(document["pair_id"], "pair_id")
    _utc(document["verified_at_utc"])
    _digest(document["verification_evidence_sha256"], "verification_evidence_sha256")
    verifier_version = document["verifier_version"]
    if not isinstance(verifier_version, str) or not verifier_version.strip() or len(verifier_version) > 128:
        raise ValueError("verifier_version is invalid")

    copies_value = document["surviving_copies"]
    if not isinstance(copies_value, list):
        raise ValueError("retention anchor surviving_copies must be an array")
    copies = cast(list[object], copies_value)
    if len(copies) < 2:
        raise ValueError("retention anchor requires at least two verified surviving copies")
    copy_ids: set[str] = set()
    domains: set[str] = set()
    for index, value in enumerate(copies):
        copy = _mapping(value, f"surviving_copies[{index}]")
        if set(copy) != {"copy_id", "failure_domain", "verification_evidence_sha256"}:
            raise ValueError("surviving copy fields are incomplete or unexpected")
        copy_id = _identifier(copy["copy_id"], "surviving copy ID")
        domain = copy["failure_domain"]
        if not isinstance(domain, str) or not domain.strip():
            raise ValueError("surviving copy failure_domain is required")
        if copy_id in copy_ids or domain.casefold() in domains:
            raise ValueError("surviving copies must have unique IDs and failure domains")
        copy_ids.add(copy_id)
        domains.add(domain.casefold())
        _digest(copy["verification_evidence_sha256"], "copy verification evidence digest")

    journals = _mapping(document["journals"], "journals")
    if set(journals) != set(_JOURNALS):
        raise ValueError("retention anchor must bind both journal kinds as one pair")
    normalized: dict[str, dict[str, Any]] = {}
    for kind in _JOURNALS:
        journal = _mapping(journals[kind], f"journals.{kind}")
        fields = {
            "last_pruned_sequence", "last_pruned_entry_sha256",
            "last_pruned_manifest_sha256", "first_retained_segment_id",
            "first_retained_first_sequence", "first_retained_last_sequence",
            "first_previous_sha256", "previous_manifest_sha256",
        }
        if set(journal) != fields:
            raise ValueError(f"journals.{kind} fields are incomplete or unexpected")
        last_pruned = _positive_int(journal["last_pruned_sequence"], f"{kind}.last_pruned_sequence", allow_zero=True)
        first = _positive_int(journal["first_retained_first_sequence"], f"{kind}.first_retained_first_sequence")
        last = _positive_int(journal["first_retained_last_sequence"], f"{kind}.first_retained_last_sequence")
        if first != last_pruned + 1 or last < first:
            raise ValueError(f"{kind} retained segment range does not follow the pruned checkpoint")
        _identifier(journal["first_retained_segment_id"], f"{kind}.first_retained_segment_id")
        head = _digest(journal["last_pruned_entry_sha256"], f"{kind}.last_pruned_entry_sha256")
        manifest = _digest(journal["last_pruned_manifest_sha256"], f"{kind}.last_pruned_manifest_sha256")
        if _digest(journal["first_previous_sha256"], f"{kind}.first_previous_sha256") != head:
            raise ValueError(f"{kind} retained segment predecessor does not match the pruned head")
        if _digest(journal["previous_manifest_sha256"], f"{kind}.previous_manifest_sha256") != manifest:
            raise ValueError(f"{kind} retained segment manifest link does not match the pruned manifest")
        normalized[kind] = journal
    # The paired records must describe the same rotation boundary.
    if normalized["evidence"]["first_retained_first_sequence"] < 1 or normalized["decision_trace"]["first_retained_first_sequence"] < 1:
        raise ValueError("paired retained sequence boundaries must be positive")


def _signature_message(anchor_sha256: str, key_id: str, signed_at_utc: str) -> bytes:
    return _canonical({
        "format_version": _FORMAT_VERSION,
        "algorithm": "Ed25519",
        "purpose": "data-to-decision-copilot-retention-anchor",
        "anchor_sha256": anchor_sha256,
        "key_id": key_id,
        "signed_at_utc": signed_at_utc,
    })


def sign_retention_anchor(
    anchor: RetentionAnchor,
    *,
    key_id: str,
    trust_store: ArchiveTrustStore,
    provider: Ed25519KeyProvider,
    now: datetime | None = None,
) -> RetentionAnchorEnvelope:
    validate_retention_anchor(anchor.document)
    trust_store.to_bytes()
    key = trust_store.find_key(key_id)
    if key is None or key.status != "active":
        raise ValueError("retention anchor signing requires an active trusted key")
    current = now or datetime.now(UTC)
    if current.tzinfo is None or current.utcoffset() != timedelta(0):
        raise ValueError("retention anchor signing clock must be UTC")
    signed_at = current.astimezone(UTC).isoformat().replace("+00:00", "Z")
    signature = provider.sign(key_id, _signature_message(anchor.sha256, key_id, signed_at))
    if len(signature) != 64:
        raise ValueError("Ed25519 provider returned an invalid retention anchor signature")
    envelope = RetentionAnchorEnvelope(
        anchor,
        RetentionAnchorSignature("Ed25519", key_id, signed_at, base64.b64encode(signature).decode("ascii")),
    )
    # Round-trip validation ensures the emitted representation is canonical and bounded.
    return RetentionAnchorEnvelope.from_bytes(envelope.to_bytes())


def verify_retention_anchor(
    raw: bytes,
    *,
    trust_store: ArchiveTrustStore,
    provider: Ed25519KeyProvider,
) -> RetentionAnchor:
    envelope = RetentionAnchorEnvelope.from_bytes(raw)
    trust_store.to_bytes()
    key = trust_store.find_key(envelope.signature.key_id)
    if key is None:
        raise ValueError("retention anchor signature uses an unknown key")
    if key.status == "revoked":
        raise ValueError("retention anchor signature uses a revoked key")
    signature = base64.b64decode(envelope.signature.signature_base64, validate=True)
    message = _signature_message(
        envelope.anchor.sha256, envelope.signature.key_id, envelope.signature.signed_at_utc
    )
    if not provider.verify(key.public_key_pem, message, signature):
        raise ValueError("retention anchor signature verification failed")
    return envelope.anchor



def verify_retained_prefix_pair(
    raw: bytes,
    *,
    segments: Mapping[str, Sequence[tuple[str | Path, str | Path]]],
    schema_versions: Mapping[str, int],
    verify_segments: Mapping[str, Callable[[Path, int, str], Any]],
    trust_store: ArchiveTrustStore,
    provider: Ed25519KeyProvider,
) -> dict[str, Any]:
    """Verify both retained journal prefixes from one trusted signed anchor.

    This verifies chain continuity from the anchor checkpoint; it does not
    establish genesis-to-head availability for records already pruned.
    """
    from d2d.core.journal_chain import verify_archive_chain

    expected_kinds = set(_JOURNALS)
    if set(segments) != expected_kinds or set(schema_versions) != expected_kinds:
        raise ValueError("retained-prefix verification requires both journal kinds")
    if set(verify_segments) != expected_kinds:
        raise ValueError("retained-prefix verification requires both journal verifiers")

    anchor = verify_retention_anchor(raw, trust_store=trust_store, provider=provider)
    reports: dict[str, Any] = {}
    for kind in _JOURNALS:
        journal = cast(dict[str, Any], anchor.document["journals"][kind])
        start_sequence = int(journal["last_pruned_sequence"]) + 1
        report = verify_archive_chain(
            segments[kind],
            journal_kind=cast(Any, kind),
            schema_version=schema_versions[kind],
            verify_segment=verify_segments[kind],
            start_sequence=start_sequence,
            start_previous_sha256=str(journal["last_pruned_entry_sha256"]),
            start_manifest_sha256=str(journal["last_pruned_manifest_sha256"]),
            expected_first_segment_id=str(journal["first_retained_segment_id"]),
            anchor_id=anchor.anchor_id,
            anchor_generation=anchor.generation,
        )
        reports[kind] = report
    return reports



@dataclass(frozen=True, slots=True)
class RetentionAnchorHead:
    """Monotonic identity for the persisted current retention-anchor head."""

    generation: int
    sha256: str

    def __post_init__(self) -> None:
        _positive_int(self.generation, "anchor head generation")
        _digest(self.sha256, "anchor head digest")


class RetentionAnchorHeadGuard(Protocol):
    """Storage contract for durable monotonic anchor-head compare-and-swap.

    Implementations may be local or independently administered. Only the latter
    can add rollback resistance against a privileged local host administrator.
    """

    def read_head(self) -> RetentionAnchorHead | None:
        """Return the independently protected current head."""
        ...

    def compare_and_swap(
        self,
        expected: RetentionAnchorHead | None,
        replacement: RetentionAnchorHead,
    ) -> bool:
        """Atomically advance the head; repeated publication of replacement is idempotent."""
        ...


def _anchor_filename(head: RetentionAnchorHead) -> str:
    return f"anchor-{head.generation}-{head.sha256}.json"


def publish_retention_anchor(
    raw: bytes,
    *,
    trust_directory: str | Path,
    protected_paths: Sequence[str | Path],
    expected_head: RetentionAnchorHead | None,
    head_guard: RetentionAnchorHeadGuard,
    trust_store: ArchiveTrustStore,
    provider: Ed25519KeyProvider,
) -> RetentionAnchorHead:
    """Durably publish/read back an immutable anchor before advancing its head state.

    The trust directory must be independent of every archive/surviving-copy root.
    A local file-backed guard provides durable CAS and restart safety but does
    not resist a privileged host administrator rolling back the whole directory.
    Stronger anti-rollback depends on an independently administered guard.
    """
    anchor = verify_retention_anchor(raw, trust_store=trust_store, provider=provider)
    supplied_root = Path(trust_directory)
    if not supplied_root.is_absolute() or supplied_root.is_symlink() or not supplied_root.is_dir():
        raise ValueError("retention anchor trust directory must be an existing absolute real directory")
    root = supplied_root.resolve(strict=True)
    for value in protected_paths:
        protected = Path(value)
        if not protected.is_absolute():
            raise ValueError("protected archive paths must be absolute")
        protected = protected.resolve(strict=False)
        if root == protected or root in protected.parents or protected in root.parents:
            raise ValueError("retention anchor trust directory overlaps a protected archive path")

    replacement = RetentionAnchorHead(anchor.generation, anchor.sha256)
    current = head_guard.read_head()
    if current not in (expected_head, replacement):
        raise ValueError("retention anchor head changed; compare-and-swap precondition is stale")
    if expected_head is None:
        if anchor.generation != 1 or anchor.document["previous_anchor_sha256"] is not None:
            raise ValueError("first retention anchor must be generation one")
    elif (
        anchor.generation != expected_head.generation + 1
        or anchor.document["previous_anchor_sha256"] != expected_head.sha256
    ):
        raise ValueError("retention anchor generation does not extend the trusted head")

    target = root / _anchor_filename(replacement)
    if target.is_symlink():
        raise FileExistsError("retention anchor destination must not be a symlink")
    if not target.exists():
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=".retention-anchor-", suffix=".tmp", dir=root
        )
        temporary = Path(temporary_name)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            try:
                os.link(temporary, target)
            except FileExistsError:
                if target.read_bytes() != raw:
                    raise ValueError("retention anchor generation already contains different bytes") from None
        finally:
            temporary.unlink(missing_ok=True)
    elif target.read_bytes() != raw:
        raise ValueError("retention anchor immutable destination contains different bytes")

    read_back = verify_retention_anchor(
        target.read_bytes(), trust_store=trust_store, provider=provider
    )
    if read_back.sha256 != replacement.sha256 or read_back.generation != replacement.generation:
        raise ValueError("retention anchor independent read-back identity mismatch")

    if os.name != "nt":
        directory_fd = os.open(root, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)

    if current != replacement and not head_guard.compare_and_swap(expected_head, replacement):
        latest = head_guard.read_head()
        if latest != replacement:
            raise ValueError("retention anchor head compare-and-swap failed")
    return replacement


def load_current_retention_anchor(
    *,
    trust_directory: str | Path,
    head_guard: RetentionAnchorHeadGuard,
    trust_store: ArchiveTrustStore,
    provider: Ed25519KeyProvider,
) -> RetentionAnchor | None:
    """Load only the immutable anchor selected by the configured monotonic head."""
    root = Path(trust_directory)
    if not root.is_absolute() or root.is_symlink() or not root.is_dir():
        raise ValueError("retention anchor trust directory must be an existing absolute real directory")
    head = head_guard.read_head()
    if head is None:
        return None
    target = root.resolve(strict=True) / _anchor_filename(head)
    if target.is_symlink() or not target.is_file():
        raise ValueError("trusted retention anchor selected by head guard is missing")
    anchor = verify_retention_anchor(target.read_bytes(), trust_store=trust_store, provider=provider)
    if anchor.generation != head.generation or anchor.sha256 != head.sha256:
        raise ValueError("retention anchor does not match independently protected head")
    return anchor


def retention_anchor_filename(head: RetentionAnchorHead) -> str:
    """Return the canonical immutable filename for a protected anchor head."""
    return _anchor_filename(head)

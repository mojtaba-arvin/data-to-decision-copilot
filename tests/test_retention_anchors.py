from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Any

import pytest

from d2d.core.archive_signatures import ArchiveTrustStore, TrustedArchiveKey
from d2d.core.retention_anchors import (
    RetentionAnchor,
    RetentionAnchorEnvelope,
    sign_retention_anchor,
    validate_retention_anchor,
    verify_retention_anchor,
)


class _TestProvider:
    def sign(self, key_id: str, message: bytes) -> bytes:
        return hashlib.sha512(key_id.encode("utf-8") + message).digest()

    def verify(self, public_key_pem: str, message: bytes, signature: bytes) -> bool:
        del public_key_pem
        expected = hashlib.sha512(b"anchor-key" + message).digest()
        return signature == expected


def _anchor_document() -> dict[str, Any]:
    digest_a = "a" * 64
    digest_b = "b" * 64
    return {
        "format_version": 1,
        "anchor_id": "anchor-001",
        "generation": 1,
        "previous_anchor_sha256": None,
        "pair_id": "rotation-pair-001",
        "verified_at_utc": "2026-12-01T10:00:00Z",
        "verification_evidence_sha256": "c" * 64,
        "verifier_version": "data-to-decision-copilot/0.1.0",
        "surviving_copies": [
            {
                "copy_id": "copy-a",
                "failure_domain": "host-a",
                "verification_evidence_sha256": digest_a,
            },
            {
                "copy_id": "copy-b",
                "failure_domain": "host-b",
                "verification_evidence_sha256": digest_b,
            },
        ],
        "journals": {
            "evidence": {
                "last_pruned_sequence": 10,
                "last_pruned_entry_sha256": "1" * 64,
                "last_pruned_manifest_sha256": "2" * 64,
                "first_retained_segment_id": "evidence-segment-11",
                "first_retained_first_sequence": 11,
                "first_retained_last_sequence": 20,
                "first_previous_sha256": "1" * 64,
                "previous_manifest_sha256": "2" * 64,
            },
            "decision_trace": {
                "last_pruned_sequence": 4,
                "last_pruned_entry_sha256": "3" * 64,
                "last_pruned_manifest_sha256": "4" * 64,
                "first_retained_segment_id": "trace-segment-5",
                "first_retained_first_sequence": 5,
                "first_retained_last_sequence": 8,
                "first_previous_sha256": "3" * 64,
                "previous_manifest_sha256": "4" * 64,
            },
        },
    }


def _trust_store() -> ArchiveTrustStore:
    return ArchiveTrustStore(
        generation=1,
        previous_sha256=None,
        keys=(
            TrustedArchiveKey(
                key_id="anchor-key",
                public_key_pem="-----BEGIN PUBLIC KEY-----\\nTEST\\n-----END PUBLIC KEY-----",
                status="active",
                created_at_utc="2026-12-01T00:00:00Z",
            ),
        ),
    )


def test_retention_anchor_requires_both_journals_and_matching_boundaries() -> None:
    document = _anchor_document()
    validate_retention_anchor(document)

    del document["journals"]["decision_trace"]
    with pytest.raises(ValueError, match="both journal kinds"):
        validate_retention_anchor(document)


def test_retention_anchor_rejects_mismatched_retained_predecessor() -> None:
    document = _anchor_document()
    document["journals"]["evidence"]["first_previous_sha256"] = "f" * 64

    with pytest.raises(ValueError, match="predecessor does not match"):
        validate_retention_anchor(document)


def test_retention_anchor_rejects_duplicate_failure_domains() -> None:
    document = _anchor_document()
    document["surviving_copies"][1]["failure_domain"] = "HOST-A"

    with pytest.raises(ValueError, match="unique IDs and failure domains"):
        validate_retention_anchor(document)


def test_signed_retention_anchor_round_trips_and_verifies() -> None:
    provider = _TestProvider()
    anchor = RetentionAnchor(_anchor_document())
    envelope = sign_retention_anchor(
        anchor,
        key_id="anchor-key",
        trust_store=_trust_store(),
        provider=provider,
        now=datetime(2026, 12, 1, 10, 5, tzinfo=UTC),
    )
    raw = envelope.to_bytes()
    decoded = RetentionAnchorEnvelope.from_bytes(raw)
    verified = verify_retention_anchor(
        raw,
        trust_store=_trust_store(),
        provider=provider,
    )

    assert decoded.anchor.sha256 == anchor.sha256
    assert verified.document == anchor.document


def test_signed_retention_anchor_rejects_tampering() -> None:
    provider = _TestProvider()
    envelope = sign_retention_anchor(
        RetentionAnchor(_anchor_document()),
        key_id="anchor-key",
        trust_store=_trust_store(),
        provider=provider,
    )
    document = json.loads(envelope.to_bytes())
    document["anchor"]["pair_id"] = "different-pair"
    tampered = json.dumps(
        document, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")

    with pytest.raises(ValueError, match="signature verification failed"):
        verify_retention_anchor(
            tampered,
            trust_store=_trust_store(),
            provider=provider,
        )


def test_signed_retention_anchor_rejects_noncanonical_envelope() -> None:
    document = {
        "format_version": 1,
        "anchor": _anchor_document(),
        "signature": {
            "algorithm": "Ed25519",
            "key_id": "anchor-key",
            "signed_at_utc": "2026-12-01T10:05:00Z",
            "signature_base64": "A" * 88,
        },
    }
    raw = json.dumps(document, indent=2).encode("utf-8")

    with pytest.raises(ValueError, match="canonical JSON"):
        RetentionAnchorEnvelope.from_bytes(raw)

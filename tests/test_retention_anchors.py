from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from d2d.core.archive_signatures import ArchiveTrustStore, TrustedArchiveKey
from d2d.core.retention_head_guard import FileRetentionAnchorHeadGuard
from d2d.core.retention_anchors import (
    RetentionAnchor,
    RetentionAnchorEnvelope,
    RetentionAnchorHead,
    load_current_retention_anchor,
    publish_retention_anchor,
    sign_retention_anchor,
    validate_retention_anchor,
    verify_retained_prefix_pair,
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



def test_retained_prefix_pair_uses_one_signed_anchor_for_both_journals(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from d2d.core import journal_chain

    provider = _TestProvider()
    envelope = sign_retention_anchor(
        RetentionAnchor(_anchor_document()),
        key_id="anchor-key",
        trust_store=_trust_store(),
        provider=provider,
        now=datetime(2026, 12, 1, 10, 5, tzinfo=UTC),
    )
    calls: list[dict[str, Any]] = []

    def fake_verify(segments: Any, **kwargs: Any) -> journal_chain.ArchiveChainReport:
        calls.append(kwargs)
        return journal_chain.ArchiveChainReport(
            valid=True, segments_checked=1, records_checked=2,
            last_sequence=20, head_sha256="e" * 64,
        )

    monkeypatch.setattr(journal_chain, "verify_archive_chain", fake_verify)

    def noop(path: Path, first: int, previous: str) -> None:
        del path, first, previous
        return None
    reports = verify_retained_prefix_pair(
        envelope.to_bytes(),
        segments={"evidence": (), "decision_trace": ()},
        schema_versions={"evidence": 1, "decision_trace": 1},
        verify_segments={"evidence": noop, "decision_trace": noop},
        trust_store=_trust_store(),
        provider=provider,
    )

    assert set(reports) == {"evidence", "decision_trace"}
    assert calls[0]["start_sequence"] == 11
    assert calls[0]["start_previous_sha256"] == "1" * 64
    assert calls[0]["start_manifest_sha256"] == "2" * 64
    assert calls[0]["expected_first_segment_id"] == "evidence-segment-11"
    assert calls[1]["start_sequence"] == 5
    assert calls[1]["start_previous_sha256"] == "3" * 64
    assert calls[1]["start_manifest_sha256"] == "4" * 64
    assert calls[1]["expected_first_segment_id"] == "trace-segment-5"
    assert all(call["anchor_id"] == "anchor-001" for call in calls)
    assert all(call["anchor_generation"] == 1 for call in calls)



class _MemoryHeadGuard:
    def __init__(self) -> None:
        self.current: RetentionAnchorHead | None = None

    def read_head(self) -> RetentionAnchorHead | None:
        return self.current

    def compare_and_swap(
        self,
        expected: RetentionAnchorHead | None,
        replacement: RetentionAnchorHead,
    ) -> bool:
        if self.current == replacement:
            return True
        if self.current != expected:
            return False
        self.current = replacement
        return True


def test_publish_retention_anchor_is_durable_read_back_verified_and_idempotent(
    tmp_path: Path,
) -> None:
    provider = _TestProvider()
    envelope = sign_retention_anchor(
        RetentionAnchor(_anchor_document()),
        key_id="anchor-key",
        trust_store=_trust_store(),
        provider=provider,
        now=datetime(2026, 12, 1, 10, 5, tzinfo=UTC),
    )
    trust_directory = tmp_path / "independent-trust"
    archive_directory = tmp_path / "archive-copy"
    trust_directory.mkdir()
    archive_directory.mkdir()
    guard = _MemoryHeadGuard()

    published = publish_retention_anchor(
        envelope.to_bytes(),
        trust_directory=trust_directory,
        protected_paths=[archive_directory],
        expected_head=None,
        head_guard=guard,
        trust_store=_trust_store(),
        provider=provider,
    )
    assert guard.read_head() == published
    assert (trust_directory / f"anchor-1-{published.sha256}.json").read_bytes() == envelope.to_bytes()
    loaded = load_current_retention_anchor(
        trust_directory=trust_directory,
        head_guard=guard,
        trust_store=_trust_store(),
        provider=provider,
    )
    assert loaded is not None
    assert loaded.sha256 == published.sha256

    # A retry after the external head CAS succeeded but the caller lost its response
    # must be safe and must not advance or overwrite the immutable generation.
    retried = publish_retention_anchor(
        envelope.to_bytes(),
        trust_directory=trust_directory,
        protected_paths=[archive_directory],
        expected_head=None,
        head_guard=guard,
        trust_store=_trust_store(),
        provider=provider,
    )
    assert retried == published
    assert guard.read_head() == published


def test_publish_retention_anchor_rejects_archive_local_trust_directory(
    tmp_path: Path,
) -> None:
    provider = _TestProvider()
    envelope = sign_retention_anchor(
        RetentionAnchor(_anchor_document()),
        key_id="anchor-key",
        trust_store=_trust_store(),
        provider=provider,
    )
    archive_directory = tmp_path / "archive"
    archive_directory.mkdir()
    with pytest.raises(ValueError, match="overlaps a protected archive path"):
        publish_retention_anchor(
            envelope.to_bytes(),
            trust_directory=archive_directory,
            protected_paths=[archive_directory / "segments"],
            expected_head=None,
            head_guard=_MemoryHeadGuard(),
            trust_store=_trust_store(),
            provider=provider,
        )


def test_publish_retention_anchor_rejects_stale_external_head(
    tmp_path: Path,
) -> None:
    provider = _TestProvider()
    envelope = sign_retention_anchor(
        RetentionAnchor(_anchor_document()),
        key_id="anchor-key",
        trust_store=_trust_store(),
        provider=provider,
    )
    trust_directory = tmp_path / "trust"
    trust_directory.mkdir()
    guard = _MemoryHeadGuard()
    guard.current = RetentionAnchorHead(2, "f" * 64)

    with pytest.raises(ValueError, match="precondition is stale"):
        publish_retention_anchor(
            envelope.to_bytes(),
            trust_directory=trust_directory,
            protected_paths=[tmp_path / "archive"],
            expected_head=None,
            head_guard=guard,
            trust_store=_trust_store(),
            provider=provider,
        )


class _InterruptedHeadGuard(_MemoryHeadGuard):
    def __init__(self, *, lose_response_after_commit: bool) -> None:
        super().__init__()
        self.lose_response_after_commit = lose_response_after_commit
        self.failed_once = False

    def compare_and_swap(
        self,
        expected: RetentionAnchorHead | None,
        replacement: RetentionAnchorHead,
    ) -> bool:
        if not self.failed_once:
            self.failed_once = True
            if self.lose_response_after_commit:
                assert super().compare_and_swap(expected, replacement)
            raise TimeoutError("simulated interruption during external head publication")
        return super().compare_and_swap(expected, replacement)


@pytest.mark.parametrize("lose_response_after_commit", [False, True])
def test_anchor_publication_recovers_from_head_write_interruption(
    tmp_path: Path, lose_response_after_commit: bool,
) -> None:
    provider = _TestProvider()
    envelope = sign_retention_anchor(
        RetentionAnchor(_anchor_document()),
        key_id="anchor-key",
        trust_store=_trust_store(),
        provider=provider,
        now=datetime(2026, 12, 1, 10, 5, tzinfo=UTC),
    )
    trust_directory = tmp_path / "independent-trust"
    archive_directory = tmp_path / "archive-copy"
    trust_directory.mkdir()
    archive_directory.mkdir()
    guard = _InterruptedHeadGuard(
        lose_response_after_commit=lose_response_after_commit
    )

    with pytest.raises(TimeoutError, match="external head publication"):
        publish_retention_anchor(
            envelope.to_bytes(),
            trust_directory=trust_directory,
            protected_paths=[archive_directory],
            expected_head=None,
            head_guard=guard,
            trust_store=_trust_store(),
            provider=provider,
        )

    targets = list(trust_directory.glob("anchor-1-*.json"))
    assert len(targets) == 1
    target = targets[0]
    assert target.is_file()
    if lose_response_after_commit:
        assert guard.read_head() is not None
    else:
        assert guard.read_head() is None

    recovered = publish_retention_anchor(
        envelope.to_bytes(),
        trust_directory=trust_directory,
        protected_paths=[archive_directory],
        expected_head=None,
        head_guard=guard,
        trust_store=_trust_store(),
        provider=provider,
    )
    assert guard.read_head() == recovered
    assert target.read_bytes() == envelope.to_bytes()
    loaded = load_current_retention_anchor(
        trust_directory=trust_directory,
        head_guard=guard,
        trust_store=_trust_store(),
        provider=provider,
    )
    assert loaded is not None
    assert loaded.sha256 == recovered.sha256


def test_anchor_publication_recovers_when_directory_fsync_is_interrupted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import os
    import stat

    provider = _TestProvider()
    envelope = sign_retention_anchor(
        RetentionAnchor(_anchor_document()),
        key_id="anchor-key",
        trust_store=_trust_store(),
        provider=provider,
        now=datetime(2026, 12, 1, 10, 5, tzinfo=UTC),
    )
    trust_directory = tmp_path / "independent-trust"
    archive_directory = tmp_path / "archive-copy"
    trust_directory.mkdir()
    archive_directory.mkdir()
    guard = _MemoryHeadGuard()
    real_fsync = os.fsync
    interrupted = False

    def fail_directory_sync_once(descriptor: int) -> None:
        nonlocal interrupted
        if stat.S_ISDIR(os.fstat(descriptor).st_mode) and not interrupted:
            interrupted = True
            raise OSError("simulated crash before directory durability confirmation")
        real_fsync(descriptor)

    monkeypatch.setattr("d2d.core.retention_anchors.os.fsync", fail_directory_sync_once)
    with pytest.raises(OSError, match="directory durability"):
        publish_retention_anchor(
            envelope.to_bytes(),
            trust_directory=trust_directory,
            protected_paths=[archive_directory],
            expected_head=None,
            head_guard=guard,
            trust_store=_trust_store(),
            provider=provider,
        )

    assert interrupted
    assert guard.read_head() is None
    assert len(list(trust_directory.glob("anchor-1-*.json"))) == 1

    monkeypatch.setattr("d2d.core.retention_anchors.os.fsync", real_fsync)
    recovered = publish_retention_anchor(
        envelope.to_bytes(),
        trust_directory=trust_directory,
        protected_paths=[archive_directory],
        expected_head=None,
        head_guard=guard,
        trust_store=_trust_store(),
        provider=provider,
    )
    assert guard.read_head() == recovered
    assert load_current_retention_anchor(
        trust_directory=trust_directory,
        head_guard=guard,
        trust_store=_trust_store(),
        provider=provider,
    ) is not None


def test_file_head_guard_integrates_with_anchor_publish_and_read_back(
    tmp_path: Path,
) -> None:
    provider = _TestProvider()
    envelope = sign_retention_anchor(
        RetentionAnchor(_anchor_document()),
        key_id="anchor-key",
        trust_store=_trust_store(),
        provider=provider,
        now=datetime(2026, 12, 1, 10, 5, tzinfo=UTC),
    )
    trust_directory = tmp_path / "independent-trust"
    archive_directory = tmp_path / "archive-copy"
    trust_directory.mkdir()
    archive_directory.mkdir()
    guard = FileRetentionAnchorHeadGuard(trust_directory)

    published = publish_retention_anchor(
        envelope.to_bytes(),
        trust_directory=trust_directory,
        protected_paths=[archive_directory],
        expected_head=None,
        head_guard=guard,
        trust_store=_trust_store(),
        provider=provider,
    )
    assert guard.read_head() == published

    loaded = load_current_retention_anchor(
        trust_directory=trust_directory,
        head_guard=guard,
        trust_store=_trust_store(),
        provider=provider,
    )
    assert loaded is not None
    assert loaded.sha256 == published.sha256

    retried = publish_retention_anchor(
        envelope.to_bytes(),
        trust_directory=trust_directory,
        protected_paths=[archive_directory],
        expected_head=None,
        head_guard=guard,
        trust_store=_trust_store(),
        provider=provider,
    )
    assert retried == published
    assert guard.read_head() == published

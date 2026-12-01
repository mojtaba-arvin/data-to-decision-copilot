from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from d2d.core.archive_signatures import (
    ArchiveTrustStore,
    OpenSSLEd25519KeyProvider,
    SignatureEnvelope,
    TrustedArchiveKey,
    sign_archive_manifest,
    verify_archive_manifest,
)


def _canonical(value: Any) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def _manifest(kind: str = "evidence") -> bytes:
    payload = {
        "format_version": 1,
        "journal_kind": kind,
        "database_file": f"{kind}.sqlite",
        "schema_version": 1,
        "records": 0,
        "first_sequence": None,
        "last_sequence": None,
        "first_entry_sha256": "0" * 64,
        "last_entry_sha256": "0" * 64,
        "database_bytes": 0,
        "database_sha256": "1" * 64,
    }
    digest = hashlib.sha256(_canonical(payload)).hexdigest()
    return _canonical({**payload, "manifest_sha256": digest}) + b"\n"


def _keypair(directory: Path, key_id: str) -> tuple[Path, str]:
    openssl = shutil.which("openssl")
    if openssl is None:
        pytest.skip("OpenSSL is not installed on this runner")
    private_key = directory / f"{key_id}.private.pem"
    public_key = directory / f"{key_id}.public.pem"
    try:
        subprocess.run(
            [openssl, "genpkey", "-algorithm", "ED25519", "-out", str(private_key)],
            capture_output=True,
            timeout=15,
            check=True,
        )
        subprocess.run(
            [
                openssl,
                "pkey",
                "-in",
                str(private_key),
                "-pubout",
                "-out",
                str(public_key),
            ],
            capture_output=True,
            timeout=15,
            check=True,
        )
    except subprocess.CalledProcessError as exc:
        pytest.skip(f"installed OpenSSL does not support Ed25519 key generation: {exc.stderr!r}")
    private_key.chmod(0o600)
    return private_key, public_key.read_text(encoding="ascii")


def _trust_store(
    path: Path, key_id: str, public_key_pem: str
) -> ArchiveTrustStore:
    return ArchiveTrustStore.create(
        path,
        [
            TrustedArchiveKey(
                key_id=key_id,
                public_key_pem=public_key_pem,
                status="active",
                created_at_utc="2026-12-01T00:00:00Z",
            )
        ],
    )


def test_ed25519_detached_signature_verifies_offline_and_round_trips(
    tmp_path: Path,
) -> None:
    private_key, public_key = _keypair(tmp_path, "signing-key-1")
    store = _trust_store(tmp_path / "trust.json", "signing-key-1", public_key)
    provider = OpenSSLEd25519KeyProvider({"signing-key-1": private_key})
    manifest = _manifest()

    envelope = sign_archive_manifest(
        manifest,
        journal_kind="evidence",
        key_id="signing-key-1",
        trust_store=store,
        provider=provider,
        now=datetime(2026, 12, 1, 8, 0, tzinfo=UTC),
    )
    decoded = SignatureEnvelope.from_bytes(envelope.to_bytes())
    report = verify_archive_manifest(
        manifest,
        decoded,
        journal_kind="evidence",
        trust_store=ArchiveTrustStore.load(tmp_path / "trust.json"),
        provider=provider,
    )

    assert decoded == envelope
    assert report.status == "valid"
    assert report.authentic is True
    assert report.key_id == "signing-key-1"
    assert report.manifest_sha256 == json.loads(manifest)["manifest_sha256"]


def test_unsigned_and_altered_manifests_are_never_reported_authentic(
    tmp_path: Path,
) -> None:
    private_key, public_key = _keypair(tmp_path, "signing-key-1")
    store = _trust_store(tmp_path / "trust.json", "signing-key-1", public_key)
    provider = OpenSSLEd25519KeyProvider({"signing-key-1": private_key})
    manifest = _manifest()
    envelope = sign_archive_manifest(
        manifest,
        journal_kind="evidence",
        key_id="signing-key-1",
        trust_store=store,
        provider=provider,
    )

    unsigned = verify_archive_manifest(
        manifest,
        None,
        journal_kind="evidence",
        trust_store=store,
        provider=provider,
    )
    altered_document = json.loads(manifest)
    altered_document["records"] = 1
    altered = _canonical(altered_document) + b"\n"
    altered_report = verify_archive_manifest(
        altered,
        envelope,
        journal_kind="evidence",
        trust_store=store,
        provider=provider,
    )

    assert unsigned.status == "unsigned"
    assert unsigned.authentic is False
    assert "not producer authenticity" in unsigned.reason
    assert altered_report.status == "invalid"
    assert altered_report.authentic is False


def test_wrong_journal_kind_and_wrong_key_id_fail_closed(tmp_path: Path) -> None:
    private_key, public_key = _keypair(tmp_path, "signing-key-1")
    store = _trust_store(tmp_path / "trust.json", "signing-key-1", public_key)
    provider = OpenSSLEd25519KeyProvider({"signing-key-1": private_key})
    manifest = _manifest()
    envelope = sign_archive_manifest(
        manifest,
        journal_kind="evidence",
        key_id="signing-key-1",
        trust_store=store,
        provider=provider,
    )

    wrong_kind = verify_archive_manifest(
        manifest,
        envelope,
        journal_kind="decision_trace",
        trust_store=store,
        provider=provider,
    )
    wrong_key_document = envelope.to_document()
    wrong_key_document["key_id"] = "unknown-key"
    unknown = verify_archive_manifest(
        manifest,
        wrong_key_document,
        journal_kind="evidence",
        trust_store=store,
        provider=provider,
    )

    assert wrong_kind.status == "invalid"
    assert unknown.status == "unknown_key"


def test_malformed_signature_envelopes_are_rejected(tmp_path: Path) -> None:
    private_key, public_key = _keypair(tmp_path, "signing-key-1")
    store = _trust_store(tmp_path / "trust.json", "signing-key-1", public_key)
    provider = OpenSSLEd25519KeyProvider({"signing-key-1": private_key})
    envelope = sign_archive_manifest(
        _manifest(),
        journal_kind="evidence",
        key_id="signing-key-1",
        trust_store=store,
        provider=provider,
    )
    malformed = envelope.to_document()
    malformed["signature_base64"] = "not-base64!"
    with pytest.raises(ValueError, match="base64 is malformed"):
        SignatureEnvelope.from_document(malformed)

    missing_field = envelope.to_document()
    del missing_field["key_id"]
    with pytest.raises(ValueError, match="fields are incomplete"):
        SignatureEnvelope.from_document(missing_field)


def test_trust_store_rotation_retirement_revocation_and_stale_update(
    tmp_path: Path,
) -> None:
    old_private, old_public = _keypair(tmp_path, "old-key")
    new_private, new_public = _keypair(tmp_path, "new-key")
    trust_path = tmp_path / "trust.json"
    store_v1 = _trust_store(trust_path, "old-key", old_public)
    provider = OpenSSLEd25519KeyProvider(
        {"old-key": old_private, "new-key": new_private}
    )
    manifest = _manifest()
    old_signature = sign_archive_manifest(
        manifest,
        journal_kind="evidence",
        key_id="old-key",
        trust_store=store_v1,
        provider=provider,
    )

    rotated = store_v1.rotate_key(
        "old-key",
        "new-key",
        new_public,
        now=datetime(2026, 12, 1, 9, 0, tzinfo=UTC),
    )
    store_v2 = rotated.publish(
        trust_path,
        expected_generation=store_v1.generation,
        expected_sha256=store_v1.document_sha256 or "",
    )
    old_still_trusted = verify_archive_manifest(
        manifest,
        old_signature,
        journal_kind="evidence",
        trust_store=store_v2,
        provider=provider,
    )
    with pytest.raises(ValueError, match="active trusted key"):
        sign_archive_manifest(
            manifest,
            journal_kind="evidence",
            key_id="old-key",
            trust_store=store_v2,
            provider=provider,
        )

    new_signature = sign_archive_manifest(
        manifest,
        journal_kind="evidence",
        key_id="new-key",
        trust_store=store_v2,
        provider=provider,
    )
    new_valid = verify_archive_manifest(
        manifest,
        new_signature,
        journal_kind="evidence",
        trust_store=store_v2,
        provider=provider,
    )
    assert old_still_trusted.status == "valid"
    assert new_valid.status == "valid"
    assert store_v2.generation == 2

    revoked = store_v2.revoke_key(
        "old-key", now=datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    )
    store_v3 = revoked.publish(
        trust_path,
        expected_generation=store_v2.generation,
        expected_sha256=store_v2.document_sha256 or "",
    )
    revoked_report = verify_archive_manifest(
        manifest,
        old_signature,
        journal_kind="evidence",
        trust_store=store_v3,
        provider=provider,
    )
    assert revoked_report.status == "revoked_key"
    assert store_v3.generation == 3

    with pytest.raises(RuntimeError, match="stale update"):
        rotated.publish(
            trust_path,
            expected_generation=store_v1.generation,
            expected_sha256=store_v1.document_sha256 or "",
        )


def test_trust_store_is_canonical_versioned_and_no_overwrite(tmp_path: Path) -> None:
    private_key, public_key = _keypair(tmp_path, "signing-key-1")
    del private_key
    path = tmp_path / "trust.json"
    store = _trust_store(path, "signing-key-1", public_key)
    loaded = ArchiveTrustStore.load(path)

    assert loaded.generation == 1
    assert loaded.document_sha256 == store.document_sha256
    with pytest.raises(FileExistsError, match="already exists"):
        ArchiveTrustStore.create(
            path,
            [
                TrustedArchiveKey(
                    key_id="another-key",
                    public_key_pem=public_key,
                    status="active",
                    created_at_utc="2026-12-01T00:00:00Z",
                )
            ],
        )

    document = json.loads(path.read_bytes())
    document["generation"] = 2
    path.write_bytes(_canonical(document))
    with pytest.raises(ValueError, match="previous trust-store"):
        ArchiveTrustStore.load(path)



def test_signature_with_another_known_key_id_is_invalid(tmp_path: Path) -> None:
    private_one, public_one = _keypair(tmp_path, "key-one")
    _private_two, public_two = _keypair(tmp_path, "key-two")
    store = ArchiveTrustStore.create(
        tmp_path / "trust.json",
        [
            TrustedArchiveKey(
                "key-one", public_one, "active", "2026-12-01T00:00:00Z"
            ),
            TrustedArchiveKey(
                "key-two", public_two, "active", "2026-12-01T00:00:00Z"
            ),
        ],
    )
    provider = OpenSSLEd25519KeyProvider({"key-one": private_one})
    manifest = _manifest()
    envelope = sign_archive_manifest(
        manifest,
        journal_kind="evidence",
        key_id="key-one",
        trust_store=store,
        provider=provider,
    )
    wrong_key = envelope.to_document()
    wrong_key["key_id"] = "key-two"

    report = verify_archive_manifest(
        manifest,
        wrong_key,
        journal_kind="evidence",
        trust_store=store,
        provider=provider,
    )
    assert report.status == "invalid"
    assert report.authentic is False

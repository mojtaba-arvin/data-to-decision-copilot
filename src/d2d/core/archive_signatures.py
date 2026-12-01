"""Detached Ed25519 signatures and offline archive trust-store lifecycle.

Private keys are supplied only through an explicit key-provider object. This
module never generates keys, persists private material, or performs network
key lookup. OpenSSL is an optional process-backed provider; HSM/KMS integrations
can implement the same protocol.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal, Protocol, cast
from uuid import uuid4

from d2d.core.journal_lock import journal_write_lock

_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_KEY_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
_MAX_TRUST_STORE_BYTES = 1024 * 1024
_MAX_SIGNATURE_ENVELOPE_BYTES = 16 * 1024
_SIGNATURE_LENGTH = 64

JournalKind = Literal["evidence", "decision_trace"]
KeyStatus = Literal["active", "retired", "revoked"]
VerificationStatus = Literal["valid", "unsigned", "invalid", "unknown_key", "revoked_key"]


@dataclass(frozen=True, slots=True)
class TrustedArchiveKey:
    key_id: str
    public_key_pem: str
    status: KeyStatus
    created_at_utc: str
    retired_at_utc: str | None = None
    revoked_at_utc: str | None = None
    algorithm: str = "Ed25519"


@dataclass(frozen=True, slots=True)
class SignatureEnvelope:
    format_version: int
    algorithm: str
    journal_kind: JournalKind
    key_id: str
    manifest_sha256: str
    signed_at_utc: str
    signature_base64: str

    def to_document(self) -> dict[str, Any]:
        return {
            "format_version": self.format_version,
            "algorithm": self.algorithm,
            "journal_kind": self.journal_kind,
            "key_id": self.key_id,
            "manifest_sha256": self.manifest_sha256,
            "signed_at_utc": self.signed_at_utc,
            "signature_base64": self.signature_base64,
        }

    def to_bytes(self) -> bytes:
        validated = SignatureEnvelope.from_document(self.to_document())
        return _canonical(validated.to_document())

    @classmethod
    def from_document(cls, document: Mapping[str, Any]) -> SignatureEnvelope:
        expected = {
            "format_version",
            "algorithm",
            "journal_kind",
            "key_id",
            "manifest_sha256",
            "signed_at_utc",
            "signature_base64",
        }
        if set(document) != expected:
            raise ValueError("archive signature envelope fields are incomplete or unexpected")
        version = document["format_version"]
        if not isinstance(version, int) or isinstance(version, bool) or version != 1:
            raise ValueError("unsupported archive signature envelope version")
        if document["algorithm"] != "Ed25519":
            raise ValueError("unsupported archive signature algorithm")
        kind = document["journal_kind"]
        if not isinstance(kind, str) or kind not in {"evidence", "decision_trace"}:
            raise ValueError("archive signature journal kind is invalid")
        key_id = document["key_id"]
        if not isinstance(key_id, str) or not _KEY_ID.fullmatch(key_id):
            raise ValueError("archive signature key ID is invalid")
        digest = _validate_sha256(document["manifest_sha256"], "manifest")
        signed_at = _parse_utc(document["signed_at_utc"])
        signature_text = document["signature_base64"]
        if not isinstance(signature_text, str):
            raise ValueError("archive signature bytes must be base64 text")
        try:
            signature = base64.b64decode(signature_text, validate=True)
        except (ValueError, TypeError) as exc:
            raise ValueError("archive signature base64 is malformed") from exc
        if len(signature) != _SIGNATURE_LENGTH:
            raise ValueError("Ed25519 signatures must be exactly 64 bytes")
        return cls(
            format_version=1,
            algorithm="Ed25519",
            journal_kind=cast(JournalKind, kind),
            key_id=key_id,
            manifest_sha256=digest,
            signed_at_utc=signed_at,
            signature_base64=signature_text,
        )

    @classmethod
    def from_bytes(cls, raw: bytes) -> SignatureEnvelope:
        if len(raw) > _MAX_SIGNATURE_ENVELOPE_BYTES:
            raise ValueError("archive signature envelope exceeds the size limit")
        try:
            document = json.loads(raw)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("archive signature envelope is invalid JSON") from exc
        if not isinstance(document, dict) or raw != _canonical(document):
            raise ValueError("archive signature envelope must be a canonical JSON object")
        return cls.from_document(cast(Mapping[str, Any], document))


@dataclass(frozen=True, slots=True)
class SignatureVerificationReport:
    status: VerificationStatus
    authentic: bool
    journal_kind: JournalKind
    manifest_sha256: str
    key_id: str | None
    algorithm: str | None
    reason: str


class Ed25519KeyProvider(Protocol):
    """Explicit signing/verification boundary for local files or external HSMs."""

    def sign(self, key_id: str, message: bytes) -> bytes: ...

    def verify(self, public_key_pem: str, message: bytes, signature: bytes) -> bool: ...


def _canonical(value: Any) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def _validate_sha256(value: object, field: str) -> str:
    if not isinstance(value, str) or not _SHA256.fullmatch(value):
        raise ValueError(f"{field} must be a lowercase SHA-256 digest")
    return value


def _parse_utc(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError("UTC timestamp is missing")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("UTC timestamp is invalid") from exc
    if parsed.tzinfo is None or parsed.utcoffset() != timedelta(0):
        raise ValueError("timestamp must use UTC")
    return parsed.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _now_utc(now: datetime | None = None) -> str:
    current = now or datetime.now(UTC)
    if current.tzinfo is None or current.utcoffset() != timedelta(0):
        raise ValueError("clock must be timezone-aware UTC")
    return _parse_utc(current.astimezone(UTC).isoformat().replace("+00:00", "Z"))


def _validate_public_key_pem(value: object) -> str:
    if (
        not isinstance(value, str)
        or not value.startswith("-----BEGIN PUBLIC KEY-----")
        or not value.strip().endswith("-----END PUBLIC KEY-----")
    ):
        raise ValueError("Ed25519 public key must be PEM SubjectPublicKeyInfo")
    return value


def _validate_key(key: TrustedArchiveKey) -> None:
    if type(key.key_id) is not str or not _KEY_ID.fullmatch(key.key_id):
        raise ValueError("trust-store key ID is invalid")
    if key.algorithm != "Ed25519":
        raise ValueError("trust-store key algorithm must be Ed25519")
    _validate_public_key_pem(key.public_key_pem)
    created = _parse_utc(key.created_at_utc)
    if type(key.status) is not str or key.status not in {"active", "retired", "revoked"}:
        raise ValueError("trust-store key status is invalid")
    if key.status == "active" and (
        key.retired_at_utc is not None or key.revoked_at_utc is not None
    ):
        raise ValueError("active trust-store keys cannot have retired/revoked timestamps")
    if key.status == "retired":
        if key.retired_at_utc is None or key.revoked_at_utc is not None:
            raise ValueError("retired trust-store key timestamps are inconsistent")
        if _parse_utc(key.retired_at_utc) < created:
            raise ValueError("key retirement cannot precede key creation")
    if key.status == "revoked":
        if key.revoked_at_utc is None:
            raise ValueError("revoked trust-store keys require a revocation timestamp")
        if _parse_utc(key.revoked_at_utc) < created:
            raise ValueError("key revocation cannot precede key creation")
        if key.retired_at_utc is not None and _parse_utc(key.retired_at_utc) < created:
            raise ValueError("key retirement cannot precede key creation")


def _key_document(key: TrustedArchiveKey) -> dict[str, Any]:
    _validate_key(key)
    return {
        "key_id": key.key_id,
        "algorithm": key.algorithm,
        "public_key_pem": key.public_key_pem,
        "status": key.status,
        "created_at_utc": _parse_utc(key.created_at_utc),
        "retired_at_utc": (
            _parse_utc(key.retired_at_utc) if key.retired_at_utc is not None else None
        ),
        "revoked_at_utc": (
            _parse_utc(key.revoked_at_utc) if key.revoked_at_utc is not None else None
        ),
    }


def _write_all(descriptor: int, data: bytes) -> None:
    remaining = memoryview(data)
    while remaining:
        written = os.write(descriptor, remaining)
        if written <= 0:
            raise OSError("short write while publishing archive trust store")
        remaining = remaining[written:]


def _sync_parent(path: Path) -> None:
    if os.name == "nt":
        return
    descriptor = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _atomic_publish(path: Path, data: bytes, *, replace_existing: bool) -> None:
    if len(data) > _MAX_TRUST_STORE_BYTES:
        raise ValueError("archive trust store exceeds the size limit")
    if os.name == "nt":
        temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
        descriptor = os.open(
            temporary,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0),
            0o644,
        )
        try:
            _write_all(descriptor, data)
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        try:
            import ctypes

            win_dll = ctypes.WinDLL
            kernel32 = win_dll("kernel32", use_last_error=True)
            move_file = kernel32.MoveFileExW
            move_file.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint32]
            move_file.restype = ctypes.c_int
            flags = 0x00000008 | (0x00000001 if replace_existing else 0)
            if not move_file(str(temporary), str(path), flags):
                error = ctypes.get_last_error()
                if error in {80, 183}:
                    raise FileExistsError(error, os.strerror(error), str(path))
                raise OSError(error, os.strerror(error), str(path))
        finally:
            if temporary.exists():
                temporary.unlink()
        return

    if not replace_existing:
        descriptor = os.open(
            path,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
            0o644,
        )
        try:
            _write_all(descriptor, data)
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    else:
        temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
        descriptor = os.open(
            temporary,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
            0o644,
        )
        try:
            _write_all(descriptor, data)
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        os.replace(temporary, path)
    _sync_parent(path)


@dataclass(frozen=True, slots=True)
class ArchiveTrustStore:
    generation: int
    previous_sha256: str | None
    keys: tuple[TrustedArchiveKey, ...]
    document_sha256: str | None = None

    def to_document(self) -> dict[str, Any]:
        return {
            "format_version": 1,
            "generation": self.generation,
            "previous_sha256": self.previous_sha256,
            "keys": [_key_document(key) for key in sorted(self.keys, key=lambda item: item.key_id)],
        }

    def to_bytes(self) -> bytes:
        _validate_trust_store(self)
        return _canonical(self.to_document())

    def find_key(self, key_id: str) -> TrustedArchiveKey | None:
        return next((key for key in self.keys if key.key_id == key_id), None)

    @classmethod
    def create(
        cls,
        path: str | Path,
        keys: Sequence[TrustedArchiveKey],
    ) -> ArchiveTrustStore:
        target = Path(path)
        if target.exists() or target.is_symlink():
            raise FileExistsError("archive trust store already exists")
        if not target.parent.is_dir():
            raise ValueError("archive trust-store directory must already exist")
        store = cls(generation=1, previous_sha256=None, keys=tuple(keys))
        if not any(key.status == "active" for key in store.keys):
            raise ValueError("initial archive trust store requires an active signing key")
        data = store.to_bytes()
        _atomic_publish(target, data, replace_existing=False)
        return cls.load(target)

    @classmethod
    def load(cls, path: str | Path) -> ArchiveTrustStore:
        target = Path(path)
        if target.is_symlink():
            raise ValueError("archive trust store must not be a symlink")
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        descriptor = os.open(target, flags)
        try:
            metadata = os.fstat(descriptor)
            if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
                raise ValueError("archive trust store must be a single-link regular file")
            if os.name != "nt" and stat.S_IMODE(metadata.st_mode) & 0o022:
                raise PermissionError("archive trust store must not be group/other writable")
            if metadata.st_size > _MAX_TRUST_STORE_BYTES:
                raise ValueError("archive trust store exceeds the size limit")
            chunks: list[bytes] = []
            total = 0
            while chunk := os.read(
                descriptor, min(8192, _MAX_TRUST_STORE_BYTES + 1 - total)
            ):
                chunks.append(chunk)
                total += len(chunk)
                if total > _MAX_TRUST_STORE_BYTES:
                    raise ValueError("archive trust store exceeds the size limit")
            raw = b"".join(chunks)
        finally:
            os.close(descriptor)
        if len(raw) > _MAX_TRUST_STORE_BYTES:
            raise ValueError("archive trust store exceeds the size limit")
        try:
            document = json.loads(raw)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("archive trust store is invalid JSON") from exc
        if not isinstance(document, dict) or raw != _canonical(document):
            raise ValueError("archive trust store must be a canonical JSON object")
        document = cast(dict[str, Any], document)
        if set(document) != {"format_version", "generation", "previous_sha256", "keys"}:
            raise ValueError("archive trust-store fields are incomplete or unexpected")
        if (
            not isinstance(document["format_version"], int)
            or isinstance(document["format_version"], bool)
            or document["format_version"] != 1
        ):
            raise ValueError("unsupported archive trust-store version")
        generation = document["generation"]
        if not isinstance(generation, int) or isinstance(generation, bool) or generation < 1:
            raise ValueError("archive trust-store generation is invalid")
        previous = document["previous_sha256"]
        if generation == 1:
            if previous is not None:
                raise ValueError("initial archive trust store cannot have a previous digest")
        else:
            _validate_sha256(previous, "previous trust-store")
        raw_keys = document["keys"]
        if not isinstance(raw_keys, list) or not raw_keys:
            raise ValueError("archive trust store must contain at least one public key")
        keys: list[TrustedArchiveKey] = []
        for raw_key in cast(list[Any], raw_keys):
            if not isinstance(raw_key, dict):
                raise ValueError("archive trust-store key record is malformed")
            key_data = cast(dict[str, Any], raw_key)
            if set(key_data) != {
                "key_id",
                "algorithm",
                "public_key_pem",
                "status",
                "created_at_utc",
                "retired_at_utc",
                "revoked_at_utc",
            }:
                raise ValueError("archive trust-store key record is malformed")
            key = TrustedArchiveKey(
                key_id=key_data["key_id"],
                public_key_pem=key_data["public_key_pem"],
                status=cast(KeyStatus, key_data["status"]),
                created_at_utc=key_data["created_at_utc"],
                retired_at_utc=key_data["retired_at_utc"],
                revoked_at_utc=key_data["revoked_at_utc"],
                algorithm=key_data["algorithm"],
            )
            _validate_key(key)
            keys.append(key)
        if len({key.key_id for key in keys}) != len(keys):
            raise ValueError("archive trust store contains duplicate key IDs")
        store = cls(
            generation=generation,
            previous_sha256=previous,
            keys=tuple(keys),
            document_sha256=hashlib.sha256(raw).hexdigest(),
        )
        _validate_trust_store(store)
        return store

    def rotate_key(
        self,
        old_key_id: str,
        new_key_id: str,
        new_public_key_pem: str,
        *,
        now: datetime | None = None,
    ) -> ArchiveTrustStore:
        if self.document_sha256 is None:
            raise ValueError("trust store must be loaded before it can be updated")
        if (
            type(new_key_id) is not str
            or not _KEY_ID.fullmatch(new_key_id)
            or self.find_key(new_key_id) is not None
        ):
            raise ValueError("new trust-store key ID is invalid or already exists")
        old_key = self.find_key(old_key_id)
        if old_key is None or old_key.status != "active":
            raise ValueError("only an active trusted key can be rotated")
        timestamp = _now_utc(now)
        updated = [
            replace(old_key, status="retired", retired_at_utc=timestamp),
            *[key for key in self.keys if key.key_id != old_key_id],
        ]
        updated.append(
            TrustedArchiveKey(
                key_id=new_key_id,
                public_key_pem=_validate_public_key_pem(new_public_key_pem),
                status="active",
                created_at_utc=timestamp,
            )
        )
        return ArchiveTrustStore(
            generation=self.generation + 1,
            previous_sha256=self.document_sha256,
            keys=tuple(updated),
        )

    def revoke_key(
        self,
        key_id: str,
        *,
        now: datetime | None = None,
    ) -> ArchiveTrustStore:
        if self.document_sha256 is None:
            raise ValueError("trust store must be loaded before it can be updated")
        key = self.find_key(key_id)
        if key is None:
            raise ValueError("cannot revoke an unknown archive key")
        if key.status == "revoked":
            raise ValueError("archive key is already revoked")
        timestamp = _now_utc(now)
        updated = [
            replace(key, status="revoked", revoked_at_utc=timestamp),
            *[item for item in self.keys if item.key_id != key_id],
        ]
        return ArchiveTrustStore(
            generation=self.generation + 1,
            previous_sha256=self.document_sha256,
            keys=tuple(updated),
        )

    def publish(
        self,
        path: str | Path,
        *,
        expected_generation: int,
        expected_sha256: str,
    ) -> ArchiveTrustStore:
        target = Path(path)
        if (
            type(expected_generation) is not int
            or expected_generation < 1
        ):
            raise ValueError("expected trust-store generation is invalid")
        _validate_sha256(expected_sha256, "expected trust-store")
        if self.generation != expected_generation + 1 or self.previous_sha256 != expected_sha256:
            raise ValueError("trust-store update must advance exactly one generation")
        data = self.to_bytes()
        with journal_write_lock(target):
            current = ArchiveTrustStore.load(target)
            if (
                current.generation != expected_generation
                or current.document_sha256 != expected_sha256
            ):
                raise RuntimeError("archive trust store changed; refusing stale update")
            _atomic_publish(target, data, replace_existing=True)
        return ArchiveTrustStore.load(target)


def _validate_trust_store(store: ArchiveTrustStore) -> None:
    if (
        type(store.generation) is not int
        or store.generation < 1
    ):
        raise ValueError("archive trust-store generation must be positive")
    if store.generation == 1 and store.previous_sha256 is not None:
        raise ValueError("initial archive trust store cannot have a previous digest")
    if store.generation > 1:
        _validate_sha256(store.previous_sha256, "previous trust-store")
    if not store.keys:
        raise ValueError("archive trust store must contain at least one public key")
    if len({key.key_id for key in store.keys}) != len(store.keys):
        raise ValueError("archive trust store contains duplicate key IDs")
    public_keys = {key.public_key_pem.strip() for key in store.keys}
    if len(public_keys) != len(store.keys):
        raise ValueError("archive trust store contains duplicate public keys")
    for key in store.keys:
        _validate_key(key)


class OpenSSLEd25519KeyProvider:
    """Ed25519 provider using an explicitly supplied private-key path and OpenSSL."""

    def __init__(
        self,
        private_key_paths: Mapping[str, str | Path],
        *,
        openssl_executable: str | None = None,
        timeout_seconds: float = 15.0,
    ) -> None:
        if not private_key_paths:
            raise ValueError("at least one explicit private key path is required")
        self._private_key_paths = {
            key_id: Path(path) for key_id, path in private_key_paths.items()
        }
        if any(not _KEY_ID.fullmatch(key_id) for key_id in self._private_key_paths):
            raise ValueError("private-key mapping contains an invalid key ID")
        executable = openssl_executable or "openssl"
        resolved_openssl = shutil.which(executable)
        if resolved_openssl is None:
            raise FileNotFoundError("OpenSSL executable was not found")
        self._openssl: str = resolved_openssl
        if timeout_seconds <= 0:
            raise ValueError("OpenSSL timeout must be positive")
        self._timeout_seconds = timeout_seconds

    @staticmethod
    def _validate_private_key(path: Path) -> None:
        if path.is_symlink() or not path.is_file():
            raise ValueError("Ed25519 private key must be a regular non-symlink file")
        metadata = path.stat()
        if os.name != "nt" and (
            metadata.st_uid != os.geteuid() or stat.S_IMODE(metadata.st_mode) & 0o077
        ):
            raise PermissionError("Ed25519 private key must be user-owned and mode 0600 or stricter")

    def sign(self, key_id: str, message: bytes) -> bytes:
        private_key = self._private_key_paths.get(key_id)
        if private_key is None:
            raise KeyError("no private key is configured for this key ID")
        self._validate_private_key(private_key)
        with tempfile.TemporaryDirectory(prefix="d2d-ed25519-sign-") as directory:
            root = Path(directory)
            message_path = root / "message.bin"
            signature_path = root / "signature.bin"
            message_path.write_bytes(message)
            result = subprocess.run(
                [
                    self._openssl,
                    "pkeyutl",
                    "-sign",
                    "-inkey",
                    str(private_key),
                    "-rawin",
                    "-in",
                    str(message_path),
                    "-out",
                    str(signature_path),
                ],
                capture_output=True,
                timeout=self._timeout_seconds,
                check=False,
            )
            if result.returncode != 0:
                raise RuntimeError("OpenSSL Ed25519 signing failed")
            signature = signature_path.read_bytes()
        if len(signature) != _SIGNATURE_LENGTH:
            raise RuntimeError("OpenSSL returned an invalid Ed25519 signature length")
        return signature

    def verify(self, public_key_pem: str, message: bytes, signature: bytes) -> bool:
        _validate_public_key_pem(public_key_pem)
        if len(signature) != _SIGNATURE_LENGTH:
            return False
        with tempfile.TemporaryDirectory(prefix="d2d-ed25519-verify-") as directory:
            root = Path(directory)
            message_path = root / "message.bin"
            signature_path = root / "signature.bin"
            public_key_path = root / "public.pem"
            message_path.write_bytes(message)
            signature_path.write_bytes(signature)
            public_key_path.write_text(public_key_pem, encoding="ascii")
            result = subprocess.run(
                [
                    self._openssl,
                    "pkeyutl",
                    "-verify",
                    "-pubin",
                    "-inkey",
                    str(public_key_path),
                    "-rawin",
                    "-in",
                    str(message_path),
                    "-sigfile",
                    str(signature_path),
                ],
                capture_output=True,
                timeout=self._timeout_seconds,
                check=False,
            )
        return result.returncode == 0


def _manifest_digest(manifest_bytes: bytes) -> tuple[str, JournalKind]:
    raw = manifest_bytes[:-1] if manifest_bytes.endswith(b"\n") else manifest_bytes
    if not raw or raw.endswith(b"\n"):
        raise ValueError("archive manifest must have at most one trailing newline")
    try:
        document = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("archive manifest is invalid JSON") from exc
    if not isinstance(document, dict) or raw != _canonical(document):
        raise ValueError("archive manifest must be canonical JSON")
    document = cast(dict[str, Any], document)
    version = document.get("format_version")
    if not isinstance(version, int) or isinstance(version, bool) or version != 1:
        raise ValueError("unsupported archive manifest format version")
    kind = document.get("journal_kind")
    if not isinstance(kind, str) or kind not in {"evidence", "decision_trace"}:
        raise ValueError("archive manifest journal kind is invalid")
    claimed = _validate_sha256(document.get("manifest_sha256"), "manifest")
    payload = {key: value for key, value in document.items() if key != "manifest_sha256"}
    actual = hashlib.sha256(_canonical(payload)).hexdigest()
    if claimed != actual:
        raise ValueError("archive manifest canonical digest mismatch")
    return claimed, cast(JournalKind, kind)


def _signature_message(
    *,
    journal_kind: JournalKind,
    key_id: str,
    manifest_sha256: str,
    signed_at_utc: str,
) -> bytes:
    return _canonical(
        {
            "format_version": 1,
            "algorithm": "Ed25519",
            "journal_kind": journal_kind,
            "key_id": key_id,
            "manifest_sha256": manifest_sha256,
            "signed_at_utc": signed_at_utc,
        }
    )


def sign_archive_manifest(
    manifest_bytes: bytes,
    *,
    journal_kind: JournalKind,
    key_id: str,
    trust_store: ArchiveTrustStore,
    provider: Ed25519KeyProvider,
    now: datetime | None = None,
) -> SignatureEnvelope:
    if journal_kind not in {"evidence", "decision_trace"}:
        raise ValueError("archive journal kind is invalid")
    _validate_trust_store(trust_store)
    key = trust_store.find_key(key_id)
    if key is None or key.status != "active":
        raise ValueError("archive signing requires an active trusted key")
    digest, manifest_kind = _manifest_digest(manifest_bytes)
    if manifest_kind != journal_kind:
        raise ValueError("archive manifest journal kind does not match the requested signature")
    signed_at = _now_utc(now)
    message = _signature_message(
        journal_kind=journal_kind,
        key_id=key_id,
        manifest_sha256=digest,
        signed_at_utc=signed_at,
    )
    signature = provider.sign(key_id, message)
    if len(signature) != _SIGNATURE_LENGTH:
        raise ValueError("Ed25519 key provider returned a signature with invalid length")
    return SignatureEnvelope(
        format_version=1,
        algorithm="Ed25519",
        journal_kind=journal_kind,
        key_id=key_id,
        manifest_sha256=digest,
        signed_at_utc=signed_at,
        signature_base64=base64.b64encode(signature).decode("ascii"),
    )


def verify_archive_manifest(
    manifest_bytes: bytes,
    envelope: SignatureEnvelope | Mapping[str, Any] | None,
    *,
    journal_kind: JournalKind,
    trust_store: ArchiveTrustStore,
    provider: Ed25519KeyProvider,
) -> SignatureVerificationReport:
    try:
        digest, manifest_kind = _manifest_digest(manifest_bytes)
    except ValueError as exc:
        return SignatureVerificationReport(
            "invalid",
            False,
            journal_kind,
            hashlib.sha256(manifest_bytes).hexdigest(),
            envelope.key_id if isinstance(envelope, SignatureEnvelope) else None,
            "Ed25519" if envelope is not None else None,
            str(exc),
        )
    if manifest_kind != journal_kind:
        return SignatureVerificationReport(
            "invalid",
            False,
            journal_kind,
            digest,
            None,
            None,
            "archive manifest journal kind does not match the requested journal",
        )
    if envelope is None:
        return SignatureVerificationReport(
            status="unsigned",
            authentic=False,
            journal_kind=journal_kind,
            manifest_sha256=digest,
            key_id=None,
            algorithm=None,
            reason="archive manifest is unsigned; hash-chain integrity is not producer authenticity",
        )
    signature_envelope = SignatureEnvelope.from_document(
        envelope.to_document() if isinstance(envelope, SignatureEnvelope) else envelope
    )
    if signature_envelope.journal_kind != journal_kind:
        return SignatureVerificationReport(
            "invalid",
            False,
            journal_kind,
            digest,
            signature_envelope.key_id,
            signature_envelope.algorithm,
            "signature journal kind does not match the manifest",
        )
    if signature_envelope.manifest_sha256 != digest:
        return SignatureVerificationReport(
            "invalid",
            False,
            journal_kind,
            digest,
            signature_envelope.key_id,
            signature_envelope.algorithm,
            "signature manifest digest does not match the supplied manifest",
        )
    _validate_trust_store(trust_store)
    key = trust_store.find_key(signature_envelope.key_id)
    if key is None:
        return SignatureVerificationReport(
            "unknown_key",
            False,
            journal_kind,
            digest,
            signature_envelope.key_id,
            signature_envelope.algorithm,
            "signature key ID is not present in the offline trust store",
        )
    if key.status == "revoked":
        return SignatureVerificationReport(
            "revoked_key",
            False,
            journal_kind,
            digest,
            key.key_id,
            signature_envelope.algorithm,
            "signature was made by a revoked key",
        )
    # signed_at is covered by the signature but is self-asserted; without a
    # trusted timestamp authority it is informational, not proof of signing time.
    signed_at = _parse_utc(signature_envelope.signed_at_utc)
    message = _signature_message(
        journal_kind=journal_kind,
        key_id=signature_envelope.key_id,
        manifest_sha256=digest,
        signed_at_utc=signed_at,
    )
    signature = base64.b64decode(signature_envelope.signature_base64, validate=True)
    valid = provider.verify(key.public_key_pem, message, signature)
    return SignatureVerificationReport(
        status="valid" if valid else "invalid",
        authentic=valid,
        journal_kind=journal_kind,
        manifest_sha256=digest,
        key_id=key.key_id,
        algorithm=signature_envelope.algorithm,
        reason=(
            "Ed25519 signature verified against the offline trust store"
            if valid
            else "Ed25519 signature verification failed"
        ),
    )

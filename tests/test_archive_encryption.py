from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

import pytest

from d2d.core.archive_encryption import decrypt_archive, encrypt_archive
from d2d.core.archive_transport import ArchiveObjectDescriptor, ArchiveTransportIntegrityError


def _fake_age(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
    del kwargs
    output = Path(command[command.index("--output") + 1])
    source = Path(command[-1])
    data = source.read_bytes()
    if "--encrypt" in command:
        output.write_bytes(b"AGE-TEST:" + data)
    else:
        if not data.startswith(b"AGE-TEST:"):
            return subprocess.CompletedProcess(command, 1)
        output.write_bytes(data.removeprefix(b"AGE-TEST:"))
    return subprocess.CompletedProcess(command, 0)

def test_age_encrypt_and_decrypt_verify_ciphertext_before_decrypt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(subprocess, "run", _fake_age)
    source = tmp_path / "bundle.tar"
    encrypted = tmp_path / "bundle.age"
    decrypted = tmp_path / "restored.tar"
    identity = tmp_path / "identity.txt"
    source.write_bytes(b"recovery bundle")
    identity.write_text("AGE-SECRET-IDENTITY", encoding="utf-8")
    identity.chmod(0o600)

    descriptor = encrypt_archive(source, encrypted, recipient="age1testrecipient")
    remote = ArchiveObjectDescriptor(
        object_key="runtime/bundle.age",
        version_id="v1",
        size_bytes=descriptor.size_bytes,
        sha256=descriptor.sha256,
    )
    decrypt_archive(encrypted, decrypted, identity_file=identity, expected_object=remote)
    assert decrypted.read_bytes() == source.read_bytes()

def test_age_decrypt_rejects_tampered_ciphertext_before_subprocess(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    called = False
    def fail_if_called(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        nonlocal called
        called = True
        return subprocess.CompletedProcess(command, 0)
    monkeypatch.setattr(subprocess, "run", fail_if_called)
    ciphertext = tmp_path / "bundle.age"
    identity = tmp_path / "identity.txt"
    destination = tmp_path / "restored.tar"
    ciphertext.write_bytes(b"tampered")
    identity.write_text("identity", encoding="utf-8")
    identity.chmod(0o600)
    descriptor = ArchiveObjectDescriptor("runtime/bundle.age", "v1", 10, hashlib.sha256(b"ciphertext").hexdigest())
    with pytest.raises(ArchiveTransportIntegrityError, match="size or SHA-256"):
        decrypt_archive(ciphertext, destination, identity_file=identity, expected_object=descriptor)
    assert not called

def test_age_encrypt_never_overwrites_existing_destination(tmp_path: Path) -> None:
    source = tmp_path / "bundle.tar"
    destination = tmp_path / "bundle.age"
    source.write_bytes(b"bundle")
    destination.write_bytes(b"existing")
    with pytest.raises(FileExistsError):
        encrypt_archive(source, destination, recipient="age1testrecipient")
    assert destination.read_bytes() == b"existing"
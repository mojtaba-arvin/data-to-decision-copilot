from __future__ import annotations

import hashlib
import os
import subprocess
import tempfile
from pathlib import Path

import boto3
from botocore.config import Config

from d2d.core.archive_encryption import decrypt_archive, encrypt_archive
from d2d.core.archive_transport import ArchiveObjectDescriptor
from d2d.core.s3_archive_transport import S3ArchiveTransport


def _run(arguments: list[str]) -> str:
    result = subprocess.run(
        arguments,
        check=True,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=15,
    )
    return result.stdout.strip()


def main() -> None:
    endpoint = os.environ.get("D2D_S3_ENDPOINT", "http://127.0.0.1:4566")
    client = boto3.client(
        "s3",
        endpoint_url=endpoint,
        region_name="us-east-1",
        aws_access_key_id=os.environ.get("AWS_ACCESS_KEY_ID", "test"),
        aws_secret_access_key=os.environ.get("AWS_SECRET_ACCESS_KEY", "test"),
        config=Config(connect_timeout=2, read_timeout=5, retries={"total_max_attempts": 1}),
    )
    bucket = "d2d-offhost-integration"
    client.create_bucket(Bucket=bucket)
    client.put_bucket_versioning(Bucket=bucket, VersioningConfiguration={"Status": "Enabled"})
    transport = S3ArchiveTransport(client=client, bucket=bucket)

    with tempfile.TemporaryDirectory(prefix="d2d-offhost-smoke-") as directory:
        root = Path(directory)
        source = root / "runtime.bundle"
        encrypted = root / "runtime.bundle.age"
        downloaded = root / "downloaded.bundle.age"
        restored = root / "restored.bundle"
        identity = root / "identity.txt"
        rotated_identity = root / "rotated-identity.txt"
        source.write_bytes(b"synthetic runtime recovery bundle for local S3 integration")

        _run(["age-keygen", "-o", str(identity)])
        _run(["age-keygen", "-o", str(rotated_identity)])
        identity.chmod(0o600)
        rotated_identity.chmod(0o600)
        recipient = _run(["age-keygen", "-y", str(identity)])
        rotated_recipient = _run(["age-keygen", "-y", str(rotated_identity)])

        encrypted_descriptor = encrypt_archive(source, encrypted, recipient=recipient, timeout_seconds=30)
        uploaded = transport.upload(
            encrypted,
            "runtime/backup.age",
            expected_sha256=encrypted_descriptor.sha256,
            timeout_seconds=30,
        )
        assert uploaded.size_bytes == encrypted_descriptor.size_bytes
        assert uploaded.version_id and uploaded.version_id != "null"
        inspected = transport.inspect(
            "runtime/backup.age", version_id=uploaded.version_id, timeout_seconds=30
        )
        assert inspected == uploaded
        transport.download(
            "runtime/backup.age",
            downloaded,
            version_id=uploaded.version_id,
            timeout_seconds=30,
        )
        remote = ArchiveObjectDescriptor(
            "runtime/backup.age",
            uploaded.version_id,
            uploaded.size_bytes,
            uploaded.sha256,
        )
        decrypt_archive(
            downloaded,
            restored,
            identity_file=identity,
            expected_object=remote,
            timeout_seconds=30,
        )
        assert restored.read_bytes() == source.read_bytes()

        # Exercise the actual S3 multipart API with one full-size part and a final tail.
        multipart_source = root / "multipart.age"
        multipart_download = root / "multipart-downloaded.age"
        multipart_payload = b"m" * (5 * 1024 * 1024) + b"final-part"
        multipart_source.write_bytes(multipart_payload)
        multipart_transport = S3ArchiveTransport(
            client=client,
            bucket=bucket,
            multipart_threshold_bytes=1,
            multipart_part_size_bytes=5 * 1024 * 1024,
        )
        multipart_uploaded = multipart_transport.upload(
            multipart_source,
            "runtime/multipart.age",
            expected_sha256=hashlib.sha256(multipart_payload).hexdigest(),
            timeout_seconds=30,
        )
        multipart_transport.download(
            "runtime/multipart.age",
            multipart_download,
            version_id=multipart_uploaded.version_id,
            timeout_seconds=30,
        )
        assert multipart_download.read_bytes() == multipart_payload

        wrong_key_output = root / "wrong-key-restored.bundle"
        try:
            decrypt_archive(
                downloaded,
                wrong_key_output,
                identity_file=rotated_identity,
                expected_object=remote,
                timeout_seconds=30,
            )
        except RuntimeError:
            pass
        else:
            raise AssertionError("age accepted a recipient identity that does not match the ciphertext")
        assert not wrong_key_output.exists()

        # Re-encrypting for a rotated recipient demonstrates externally managed
        # key rotation without persisting private key material in the bundle.
        rotated_ciphertext = root / "rotated.age"
        rotated_plaintext = root / "rotated-restored.bundle"
        rotated = encrypt_archive(
            source, rotated_ciphertext, recipient=rotated_recipient, timeout_seconds=30
        )
        rotated_object = ArchiveObjectDescriptor(
            "runtime/rotated.age",
            "local-version",
            rotated.size_bytes,
            rotated.sha256,
        )
        decrypt_archive(
            rotated_ciphertext,
            rotated_plaintext,
            identity_file=rotated_identity,
            expected_object=rotated_object,
            timeout_seconds=30,
        )
        assert rotated_plaintext.read_bytes() == source.read_bytes()

    print("PASS: age encryption, S3 versioned upload/download, integrity verification, and key rotation")


if __name__ == "__main__":
    main()
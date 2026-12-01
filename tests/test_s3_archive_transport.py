from __future__ import annotations

import hashlib
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from d2d.core.archive_transport import (
    ArchiveTransportIntegrityError,
    ArchiveTransportTransientError,
)
from d2d.core.s3_archive_transport import S3ArchiveTransport


class _S3NotFound(Exception):
    response = {"Error": {"Code": "NoSuchVersion"}}

class _FakeS3:
    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], tuple[bytes, dict[str, str]]] = {}
        self.next_version = 0
        self.versioning = "Enabled"
        self.multipart_uploads: dict[str, dict[str, Any]] = {}
        self.next_upload = 0
        self.fail_part = False
        self.fail_part_once = False
        self.fail_get_once = False
        self.fail_abort = False
        self.aborted_uploads = 0
        self.meta = SimpleNamespace(
            config=SimpleNamespace(
                connect_timeout=1,
                read_timeout=1,
                retries={"total_max_attempts": 1},
            )
        )

    def get_bucket_versioning(self, **kwargs: Any) -> dict[str, str]:
        del kwargs
        return {"Status": self.versioning}

    def put_object(self, **kwargs: Any) -> dict[str, str]:
        data = kwargs["Body"].read()
        self.next_version += 1
        version = f"version-{self.next_version}"
        self.objects[(kwargs["Key"], version)] = (data, kwargs["Metadata"])
        return {"VersionId": version}

    def head_object(self, **kwargs: Any) -> dict[str, Any]:
        version = kwargs.get("VersionId")
        if not isinstance(version, str):
            raise _S3NotFound("version is required")
        key = (kwargs["Key"], version)
        if key not in self.objects:
            raise _S3NotFound("not found")
        data, metadata = self.objects[key]
        return {"VersionId": key[1], "ContentLength": len(data), "Metadata": metadata}

    def get_object(self, **kwargs: Any) -> dict[str, Any]:
        if self.fail_get_once:
            self.fail_get_once = False
            raise TimeoutError("simulated transient download failure")
        data, _ = self.objects[(kwargs["Key"], kwargs["VersionId"])]
        return {"Body": BytesIO(data), "VersionId": kwargs["VersionId"]}

    def create_multipart_upload(self, **kwargs: Any) -> dict[str, str]:
        self.next_upload += 1
        upload_id = f"upload-{self.next_upload}"
        self.multipart_uploads[upload_id] = {
            "key": kwargs["Key"],
            "metadata": kwargs["Metadata"],
            "parts": {},
        }
        return {"UploadId": upload_id}

    def upload_part(self, **kwargs: Any) -> dict[str, str]:
        if self.fail_part_once:
            self.fail_part_once = False
            raise TimeoutError("simulated transient part failure")
        if self.fail_part:
            raise TimeoutError("simulated part failure")
        upload = self.multipart_uploads[kwargs["UploadId"]]
        payload = kwargs["Body"]
        upload["parts"][kwargs["PartNumber"]] = payload
        return {
            "ETag": f"etag-{kwargs['PartNumber']}",
            "ChecksumCRC32": f"checksum-{kwargs['PartNumber']}",
        }

    def complete_multipart_upload(self, **kwargs: Any) -> dict[str, str]:
        upload = self.multipart_uploads.pop(kwargs["UploadId"])
        data = b"".join(upload["parts"][part] for part in sorted(upload["parts"]))
        self.next_version += 1
        version = f"version-{self.next_version}"
        self.objects[(kwargs["Key"], version)] = (data, upload["metadata"])
        return {"VersionId": version}

    def abort_multipart_upload(self, **kwargs: Any) -> dict[str, str]:
        if self.fail_abort:
            raise RuntimeError("simulated abort failure")
        self.multipart_uploads.pop(kwargs["UploadId"], None)
        self.aborted_uploads += 1
        return {}

def test_s3_transport_upload_inspect_and_download_exact_version(tmp_path: Path) -> None:
    client = _FakeS3()
    transport = S3ArchiveTransport(client=client, bucket="d2d-archives")
    source = tmp_path / "bundle.age"
    source.write_bytes(b"encrypted-bundle")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    uploaded = transport.upload(source, "runtime/bundle.age", expected_sha256=digest, timeout_seconds=10)
    assert uploaded.version_id == "version-1"
    assert transport.inspect("runtime/bundle.age", version_id=uploaded.version_id, timeout_seconds=10) == uploaded
    downloaded = tmp_path / "download.age"
    assert transport.download("runtime/bundle.age", downloaded, version_id=uploaded.version_id, timeout_seconds=10) == uploaded
    assert downloaded.read_bytes() == source.read_bytes()

def test_s3_transport_requires_versioning_and_expected_digest(tmp_path: Path) -> None:
    client = _FakeS3()
    transport = S3ArchiveTransport(client=client, bucket="d2d-archives")
    source = tmp_path / "bundle.age"
    source.write_bytes(b"encrypted-bundle")
    with pytest.raises(ArchiveTransportIntegrityError, match="expected SHA-256"):
        transport.upload(source, "runtime/bundle.age", expected_sha256="0" * 64, timeout_seconds=10)
    client.versioning = "Suspended"
    with pytest.raises(ArchiveTransportIntegrityError, match="versioning"):
        transport.upload(source, "runtime/bundle.age", expected_sha256=hashlib.sha256(source.read_bytes()).hexdigest(), timeout_seconds=10)

def test_s3_transport_rejects_bad_timeout() -> None:
    transport = S3ArchiveTransport(client=_FakeS3(), bucket="d2d-archives")
    with pytest.raises(ValueError, match="timeout"):
        transport.inspect("runtime/bundle.age", timeout_seconds=0)


def test_s3_transport_requires_bounded_client_configuration() -> None:
    client = _FakeS3()
    client.meta.config.retries = {"total_max_attempts": 2}
    with pytest.raises(ValueError, match="exactly one SDK attempt"):
        S3ArchiveTransport(client=client, bucket="d2d-archives")


def test_s3_transport_uses_multipart_and_publishes_exact_version(tmp_path: Path) -> None:
    client = _FakeS3()
    transport = S3ArchiveTransport(
        client=client,
        bucket="d2d-archives",
        multipart_threshold_bytes=1,
        multipart_part_size_bytes=5 * 1024 * 1024,
    )
    source = tmp_path / "large-bundle.age"
    payload = b"a" * (5 * 1024 * 1024) + b"tail"
    source.write_bytes(payload)

    uploaded = transport.upload(
        source,
        "runtime/large-bundle.age",
        expected_sha256=hashlib.sha256(payload).hexdigest(),
        timeout_seconds=30,
    )

    assert uploaded.version_id == "version-1"
    assert client.multipart_uploads == {}
    assert client.objects[("runtime/large-bundle.age", uploaded.version_id)][0] == payload


def test_s3_transport_aborts_failed_multipart_upload(tmp_path: Path) -> None:
    client = _FakeS3()
    client.fail_part = True
    transport = S3ArchiveTransport(
        client=client,
        bucket="d2d-archives",
        multipart_threshold_bytes=1,
        multipart_part_size_bytes=5 * 1024 * 1024,
    )
    source = tmp_path / "large-bundle.age"
    source.write_bytes(b"payload")

    with pytest.raises(TimeoutError, match="part failure"):
        transport.upload(
            source,
            "runtime/failed.age",
            expected_sha256=hashlib.sha256(b"payload").hexdigest(),
            timeout_seconds=30,
        )

    assert client.multipart_uploads == {}
    assert client.aborted_uploads == 1


def test_s3_transport_surfaces_failed_multipart_cleanup(tmp_path: Path) -> None:
    client = _FakeS3()
    client.fail_part = True
    client.fail_abort = True
    transport = S3ArchiveTransport(
        client=client,
        bucket="d2d-archives",
        multipart_threshold_bytes=1,
        multipart_part_size_bytes=5 * 1024 * 1024,
    )
    source = tmp_path / "large-bundle.age"
    source.write_bytes(b"payload")

    with pytest.raises(ArchiveTransportTransientError, match="abort cleanup"):
        transport.upload(
            source,
            "runtime/failed-cleanup.age",
            expected_sha256=hashlib.sha256(b"payload").hexdigest(),
            timeout_seconds=30,
        )

    assert len(client.multipart_uploads) == 1


def test_s3_transport_validates_multipart_part_size() -> None:
    with pytest.raises(ValueError, match="part size"):
        S3ArchiveTransport(
            client=_FakeS3(),
            bucket="d2d-archives",
            multipart_part_size_bytes=1024,
        )


def test_s3_transport_retries_transient_multipart_part_once(tmp_path: Path) -> None:
    client = _FakeS3()
    client.fail_part_once = True
    transport = S3ArchiveTransport(
        client=client,
        bucket="d2d-archives",
        multipart_threshold_bytes=1,
        multipart_part_size_bytes=5 * 1024 * 1024,
    )
    source = tmp_path / "large-bundle.age"
    payload = b"retry-part"
    source.write_bytes(payload)

    uploaded = transport.upload(
        source,
        "runtime/retry-part.age",
        expected_sha256=hashlib.sha256(payload).hexdigest(),
        timeout_seconds=30,
    )

    assert uploaded.version_id == "version-1"
    assert client.multipart_uploads == {}


def test_s3_transport_retries_transient_exact_version_download(tmp_path: Path) -> None:
    client = _FakeS3()
    transport = S3ArchiveTransport(client=client, bucket="d2d-archives")
    source = tmp_path / "bundle.age"
    source.write_bytes(b"download-retry")
    uploaded = transport.upload(
        source,
        "runtime/download-retry.age",
        expected_sha256=hashlib.sha256(source.read_bytes()).hexdigest(),
        timeout_seconds=10,
    )
    client.fail_get_once = True
    destination = tmp_path / "restored.age"

    result = transport.download(
        "runtime/download-retry.age",
        destination,
        version_id=uploaded.version_id,
        timeout_seconds=10,
    )

    assert result == uploaded
    assert destination.read_bytes() == source.read_bytes()


def test_s3_transport_rejects_truncated_or_tampered_exact_version(tmp_path: Path) -> None:
    client = _FakeS3()
    transport = S3ArchiveTransport(client=client, bucket="d2d-archives")
    source = tmp_path / "bundle.age"
    source.write_bytes(b"complete-ciphertext")
    uploaded = transport.upload(
        source,
        "runtime/truncated.age",
        expected_sha256=hashlib.sha256(source.read_bytes()).hexdigest(),
        timeout_seconds=10,
    )
    client.objects[("runtime/truncated.age", uploaded.version_id)] = (
        b"short",
        {"sha256": uploaded.sha256},
    )
    destination = tmp_path / "truncated.age"

    with pytest.raises(ArchiveTransportIntegrityError, match="size or SHA-256"):
        transport.download(
            "runtime/truncated.age",
            destination,
            version_id=uploaded.version_id,
            timeout_seconds=10,
        )

    assert not destination.exists()

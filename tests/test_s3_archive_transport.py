from __future__ import annotations

import hashlib
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from d2d.core.archive_transport import ArchiveTransportIntegrityError
from d2d.core.s3_archive_transport import S3ArchiveTransport


class _S3NotFound(Exception):
    response = {"Error": {"Code": "NoSuchVersion"}}

class _FakeS3:
    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], tuple[bytes, dict[str, str]]] = {}
        self.next_version = 0
        self.versioning = "Enabled"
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
        data, _ = self.objects[(kwargs["Key"], kwargs["VersionId"])]
        return {"Body": BytesIO(data), "VersionId": kwargs["VersionId"]}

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

"""Version-pinned S3-compatible transport for already-encrypted archive objects."""
from __future__ import annotations

import base64
import hashlib
import math
import os
import tempfile
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Protocol, cast

from d2d.core.archive_transport import (
    ArchiveObjectDescriptor,
    ArchiveTransportIntegrityError,
    ArchiveTransportNotFoundError,
    ArchiveTransportTransientError,
    verify_download,
)


class S3Client(Protocol):
    """Minimal injected S3 client surface; configure finite SDK timeouts/retries."""

    meta: Any

    def get_bucket_versioning(self, **kwargs: Any) -> Mapping[str, Any]: ...

    def put_object(self, **kwargs: Any) -> Mapping[str, Any]: ...

    def head_object(self, **kwargs: Any) -> Mapping[str, Any]: ...

    def get_object(self, **kwargs: Any) -> Mapping[str, Any]: ...

    def create_multipart_upload(self, **kwargs: Any) -> Mapping[str, Any]: ...

    def upload_part(self, **kwargs: Any) -> Mapping[str, Any]: ...

    def complete_multipart_upload(self, **kwargs: Any) -> Mapping[str, Any]: ...

    def abort_multipart_upload(self, **kwargs: Any) -> Mapping[str, Any]: ...


def _error_code(error: Exception) -> str | None:
    response_value: object = getattr(error, "response", None)
    if not isinstance(response_value, Mapping):
        return None
    response = cast(Mapping[str, object], response_value)
    details_value = response.get("Error")
    if not isinstance(details_value, Mapping):
        return None
    details = cast(Mapping[str, object], details_value)
    code = details.get("Code")
    return code if isinstance(code, str) else None


def _is_transient(error: Exception) -> bool:
    if isinstance(error, (TimeoutError, ConnectionError)):
        return True
    return _error_code(error) in {
        "InternalError", "SlowDown", "ServiceUnavailable", "RequestTimeout",
        "RequestTimeoutException", "Throttling", "ThrottlingException",
        "500", "502", "503", "504",
    }


def _timeout(value: float) -> None:
    if (
        isinstance(value, bool)
        or not math.isfinite(value)
        or value <= 0
    ):
        raise ValueError("S3 operation timeout must be a finite positive number")


class S3ArchiveTransport:
    """Upload and retrieve exact S3 object versions; never trust ETag as a digest.

    The injected SDK client must use finite connect/read timeouts and bounded
    retries no greater than the caller operation budget. Bucket versioning
    must be enabled; unversioned/null-version uploads fail closed.
    """

    def __init__(
        self,
        *,
        client: S3Client,
        bucket: str,
        multipart_threshold_bytes: int = 64 * 1024 * 1024,
        multipart_part_size_bytes: int = 16 * 1024 * 1024,
        max_retries: int = 1,
    ) -> None:
        if not bucket.strip():
            raise ValueError("S3 archive bucket is required")
        config = getattr(getattr(client, "meta", None), "config", None)
        connect_timeout: object = getattr(config, "connect_timeout", None)
        read_timeout: object = getattr(config, "read_timeout", None)
        retries_value: object = getattr(config, "retries", None)
        if (
            isinstance(connect_timeout, bool)
            or not isinstance(connect_timeout, (int, float))
            or not math.isfinite(connect_timeout)
            or connect_timeout <= 0
            or isinstance(read_timeout, bool)
            or not isinstance(read_timeout, (int, float))
            or not math.isfinite(read_timeout)
            or read_timeout <= 0
            or not isinstance(retries_value, Mapping)
        ):
            raise ValueError(
                "S3 client must configure finite connect/read timeouts and exactly one SDK attempt"
            )
        retries = cast(Mapping[str, object], retries_value)
        if retries.get("total_max_attempts") != 1:
            raise ValueError(
                "S3 client must configure finite connect/read timeouts and exactly one SDK attempt"
            )
        if (
            isinstance(multipart_threshold_bytes, bool)
            or multipart_threshold_bytes < 1
        ):
            raise ValueError("S3 multipart threshold must be a positive integer")
        if (
            isinstance(multipart_part_size_bytes, bool)
            or not 5 * 1024 * 1024 <= multipart_part_size_bytes <= 5 * 1024 * 1024 * 1024
        ):
            raise ValueError("S3 multipart part size must be between 5 MiB and 5 GiB")
        self._connect_timeout = float(connect_timeout)
        self._read_timeout = float(read_timeout)
        self._client = client
        self._bucket = bucket
        self._multipart_threshold_bytes = multipart_threshold_bytes
        if isinstance(max_retries, bool) or not 0 <= max_retries <= 3:
            raise ValueError("S3 retry count must be between zero and three")
        self._multipart_part_size_bytes = multipart_part_size_bytes
        self._max_retries = max_retries

    def _check_budget(self, timeout_seconds: float) -> None:
        _timeout(timeout_seconds)
        if self._connect_timeout > timeout_seconds or self._read_timeout > timeout_seconds:
            raise ValueError("S3 client connect/read timeouts must not exceed the operation budget")

    def _versioning_enabled(self) -> None:
        response = self._client.get_bucket_versioning(Bucket=self._bucket)
        if response.get("Status") != "Enabled":
            raise ArchiveTransportIntegrityError("S3 bucket versioning must be enabled")

    def _multipart_upload(
        self,
        snapshot: Any,
        *,
        object_key: str,
        sha256: str,
        timeout_seconds: float,
    ) -> Mapping[str, Any]:
        created = self._client.create_multipart_upload(
            Bucket=self._bucket,
            Key=object_key,
            Metadata={"sha256": sha256},
            ChecksumAlgorithm="CRC32",
        )
        upload_id = created.get("UploadId")
        if not isinstance(upload_id, str) or not upload_id:
            raise ArchiveTransportIntegrityError("S3 did not return a multipart upload ID")
        upload = {"Bucket": self._bucket, "Key": object_key, "UploadId": upload_id}
        started = time.monotonic()
        parts: list[dict[str, object]] = []
        try:
            part_number = 1
            while chunk := snapshot.read(self._multipart_part_size_bytes):
                if part_number > 10000:
                    raise ValueError("S3 multipart upload exceeds the 10,000-part limit")
                if time.monotonic() - started > timeout_seconds:
                    raise ArchiveTransportTransientError("S3 multipart upload exceeded its operation budget")
                response: Mapping[str, Any] | None = None
                for attempt in range(self._max_retries + 1):
                    try:
                        response = self._client.upload_part(
                            **upload,
                            PartNumber=part_number,
                            Body=chunk,
                        )
                        break
                    except Exception as error:
                        if attempt >= self._max_retries or not _is_transient(error):
                            raise
                        if time.monotonic() - started > timeout_seconds:
                            raise ArchiveTransportTransientError(
                                "S3 multipart upload exceeded its operation budget"
                            ) from error
                if response is None:
                    raise ArchiveTransportTransientError("S3 multipart part was not uploaded")
                if time.monotonic() - started > timeout_seconds:
                    raise ArchiveTransportTransientError("S3 multipart upload exceeded its operation budget")
                etag = response.get("ETag")
                checksum = response.get("ChecksumCRC32")
                if not isinstance(etag, str) or not etag:
                    raise ArchiveTransportIntegrityError("S3 multipart part is missing its ETag")
                if not isinstance(checksum, str) or not checksum:
                    raise ArchiveTransportIntegrityError("S3 multipart part is missing its CRC32 checksum")
                parts.append({
                    "PartNumber": part_number,
                    "ETag": etag,
                    "ChecksumCRC32": checksum,
                })
                part_number += 1
            if not parts:
                raise ArchiveTransportIntegrityError("S3 multipart upload cannot be empty")
            completed = self._client.complete_multipart_upload(
                **upload,
                MultipartUpload={"Parts": parts},
            )
            if time.monotonic() - started > timeout_seconds:
                raise ArchiveTransportTransientError("S3 multipart upload exceeded its operation budget")
            return completed
        except Exception as error:
            try:
                self._client.abort_multipart_upload(**upload)
            except Exception:
                raise ArchiveTransportTransientError(
                    "S3 multipart upload failed and abort cleanup could not be confirmed; "
                    "configure a bucket lifecycle rule to remove abandoned multipart uploads"
                ) from error
            raise

    def upload(
        self,
        source: Path,
        object_key: str,
        *,
        expected_sha256: str,
        timeout_seconds: float,
    ) -> ArchiveObjectDescriptor:
        self._check_budget(timeout_seconds)
        if source.is_symlink() or not source.is_file():
            raise ValueError("archive upload source must be a regular, non-symlink file")
        ArchiveObjectDescriptor(object_key, "pending", 1, "a" * 64)
        self._versioning_enabled()
        with tempfile.TemporaryFile(mode="w+b") as snapshot:
            digest = hashlib.sha256()
            with source.open("rb") as original:
                for chunk in iter(lambda: original.read(1024 * 1024), b""):
                    digest.update(chunk)
                    snapshot.write(chunk)
            actual = digest.hexdigest()
            size = snapshot.tell()
            if actual != expected_sha256:
                raise ArchiveTransportIntegrityError(
                    "local archive digest does not match expected SHA-256"
                )
            descriptor = ArchiveObjectDescriptor(object_key, "pending", size, actual)
            snapshot.flush()
            os.fsync(snapshot.fileno())
            snapshot.seek(0)
            if size >= self._multipart_threshold_bytes:
                response = self._multipart_upload(
                    snapshot,
                    object_key=object_key,
                    sha256=actual,
                    timeout_seconds=timeout_seconds,
                )
            else:
                response = self._client.put_object(
                    Bucket=self._bucket,
                    Key=object_key,
                    Body=snapshot,
                    Metadata={"sha256": actual},
                    ChecksumSHA256=base64.b64encode(bytes.fromhex(actual)).decode("ascii"),
                )
        version = response.get("VersionId")
        if not isinstance(version, str) or not version or version == "null":
            raise ArchiveTransportIntegrityError(
                "S3 did not return an immutable object version ID"
            )
        uploaded = self.inspect(object_key, version_id=version, timeout_seconds=timeout_seconds)
        if uploaded is None or uploaded.sha256 != descriptor.sha256 or uploaded.size_bytes != descriptor.size_bytes:
            raise ArchiveTransportIntegrityError(
                "S3 object read-back identity does not match uploaded bytes"
            )
        return uploaded

    def inspect(
        self,
        object_key: str,
        *,
        version_id: str | None = None,
        timeout_seconds: float,
    ) -> ArchiveObjectDescriptor | None:
        self._check_budget(timeout_seconds)
        ArchiveObjectDescriptor(object_key, "pending", 1, "a" * 64)
        arguments: dict[str, Any] = {"Bucket": self._bucket, "Key": object_key}
        if version_id is not None:
            arguments["VersionId"] = version_id
        try:
            response = self._client.head_object(**arguments)
        except Exception as error:
            if _error_code(error) in {"404", "NoSuchKey", "NoSuchVersion", "NotFound"}:
                return None
            raise
        returned_version = response.get("VersionId")
        metadata_value: object = response.get("Metadata")
        size_value: object = response.get("ContentLength")
        if not isinstance(returned_version, str) or not returned_version or returned_version == "null":
            raise ArchiveTransportIntegrityError("S3 object is not backed by an immutable version")
        if version_id is not None and returned_version != version_id:
            raise ArchiveTransportIntegrityError("S3 returned a different object version")
        if not isinstance(metadata_value, Mapping):
            raise ArchiveTransportIntegrityError("S3 object is missing its SHA-256 metadata")
        metadata = cast(Mapping[str, object], metadata_value)
        sha256 = metadata.get("sha256")
        if not isinstance(sha256, str):
            raise ArchiveTransportIntegrityError("S3 object is missing its SHA-256 metadata")
        if isinstance(size_value, bool) or not isinstance(size_value, int) or size_value < 1:
            raise ArchiveTransportIntegrityError("S3 object size is invalid")
        return ArchiveObjectDescriptor(object_key, returned_version, size_value, sha256)

    def download(
        self,
        object_key: str,
        destination: Path,
        *,
        version_id: str,
        timeout_seconds: float,
    ) -> ArchiveObjectDescriptor:
        self._check_budget(timeout_seconds)
        if not version_id or version_id == "null":
            raise ValueError("an exact non-null S3 object version is required")
        descriptor = self.inspect(object_key, version_id=version_id, timeout_seconds=timeout_seconds)
        if descriptor is None:
            raise ArchiveTransportNotFoundError("requested S3 archive object version was not found")
        if destination.exists() or destination.is_symlink():
            raise FileExistsError("S3 download destination already exists")
        if not destination.parent.is_dir() or destination.parent.is_symlink():
            raise ValueError("S3 download parent must be an existing real directory")
        started = time.monotonic()
        last_error: Exception | None = None
        for attempt in range(self._max_retries + 1):
            body: Any = None
            try:
                response = self._client.get_object(
                    Bucket=self._bucket, Key=object_key, VersionId=version_id
                )
                if response.get("VersionId") != version_id:
                    raise ArchiveTransportIntegrityError(
                        "S3 download response did not match the requested version"
                    )
                body = response.get("Body")
                if body is None or not callable(getattr(body, "read", None)):
                    raise ArchiveTransportIntegrityError("S3 download response has no readable body")
                with destination.open("xb") as stream:
                    while chunk := body.read(1024 * 1024):
                        if time.monotonic() - started > timeout_seconds:
                            raise ArchiveTransportTransientError(
                                "S3 download exceeded its operation budget"
                            )
                        if not isinstance(chunk, bytes):
                            raise ArchiveTransportIntegrityError(
                                "S3 returned a non-byte object chunk"
                            )
                        stream.write(chunk)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.chmod(destination, 0o600)
                verify_download(destination, descriptor)
                return descriptor
            except ArchiveTransportIntegrityError:
                destination.unlink(missing_ok=True)
                raise
            except Exception as error:
                destination.unlink(missing_ok=True)
                last_error = error
                if attempt >= self._max_retries or not _is_transient(error):
                    break
                if time.monotonic() - started > timeout_seconds:
                    break
            finally:
                close = getattr(body, "close", None)
                if callable(close):
                    close()
        if last_error is not None and _is_transient(last_error):
            raise ArchiveTransportTransientError(
                "S3 exact-version download failed after the bounded retry budget"
            ) from last_error
        if last_error is not None:
            raise last_error
        raise ArchiveTransportTransientError("S3 exact-version download failed")
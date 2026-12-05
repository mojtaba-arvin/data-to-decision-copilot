"""Opt-in encrypted off-host runtime backup and verified restore orchestration."""
from __future__ import annotations

import math
import os
import shutil
import tarfile
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit

from d2d.core.archive_encryption import decrypt_archive, encrypt_archive
from d2d.core.archive_transport import ArchiveObjectDescriptor
from d2d.core.runtime_recovery import RuntimeRecoveryReport, backup_runtime, restore_runtime
from d2d.core.s3_archive_transport import S3ArchiveTransport

_BUNDLE_FILES = (
    "manifest.json",
    "catalog.duckdb",
    "evidence.sqlite",
    "decision-traces.sqlite",
    "query-history.sqlite",
)
_MAX_BUNDLE_BYTES = 100 * 1024 * 1024 * 1024


def validate_s3_endpoint_url(endpoint_url: str | None) -> None:
    """Allow HTTPS endpoints, or plain HTTP only for loopback development services."""
    if endpoint_url is None:
        return
    parsed = urlsplit(endpoint_url)
    host = parsed.hostname
    if (
        host is None
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("S3 endpoint URL must be an origin without credentials, path, query, or fragment")
    if parsed.scheme == "https":
        return
    if parsed.scheme == "http" and host.lower() in {"localhost", "127.0.0.1", "::1"}:
        return
    raise ValueError("S3 endpoint URL must use HTTPS; HTTP is allowed only for loopback test services")


@dataclass(frozen=True, slots=True)
class OffhostUploadReport:
    object_key: str
    version_id: str
    size_bytes: int
    sha256: str
    runtime_bundle_format: int
    artifacts_verified: int


@dataclass(frozen=True, slots=True)
class OffhostRestoreReport:
    object_key: str
    version_id: str
    ciphertext_size_bytes: int
    ciphertext_sha256: str
    runtime: RuntimeRecoveryReport


def _s3_client(
    *,
    endpoint_url: str | None,
    timeout_seconds: float,
    connect_timeout_seconds: float = 5.0,
    read_timeout_seconds: float = 10.0,
) -> Any:
    """Create an SDK client using the host's default workload credential chain."""
    try:
        import boto3  # type: ignore[reportMissingImports]
        from botocore.config import Config  # type: ignore[reportMissingImports]
    except ImportError as error:
        raise RuntimeError(
            "off-host archive commands require the optional boto3 dependency; "
            "install the optional S3 SDK with pip install 'boto3>=1.35,<2'; AWS credentials are needed only for an actual AWS destination"
        ) from error
    values = (timeout_seconds, connect_timeout_seconds, read_timeout_seconds)
    if any(not math.isfinite(value) or value <= 0 for value in values):
        raise ValueError("off-host operation and SDK timeouts must be finite and positive")
    if connect_timeout_seconds > timeout_seconds or read_timeout_seconds > timeout_seconds:
        raise ValueError("SDK connect/read timeouts must not exceed the operation timeout")
    boto3_module = cast(Any, boto3)
    client_factory = boto3_module.client
    config_factory = cast(Any, Config)
    return client_factory(
        "s3",
        endpoint_url=endpoint_url,
        config=config_factory(
            connect_timeout=connect_timeout_seconds,
            read_timeout=read_timeout_seconds,
            retries={"total_max_attempts": 1},
        ),
    )


def pack_runtime_bundle(bundle: Path, destination: Path) -> None:
    if bundle.is_symlink() or not bundle.is_dir():
        raise ValueError("runtime recovery bundle must be a regular directory")
    entries = {item.name for item in bundle.iterdir()}
    if entries != set(_BUNDLE_FILES):
        raise ValueError("runtime recovery bundle has missing or unexpected files")
    with tarfile.open(destination, mode="w") as archive:
        for name in _BUNDLE_FILES:
            source = bundle / name
            if source.is_symlink() or not source.is_file():
                raise ValueError("runtime recovery bundle contains an unsafe artifact")
            archive.add(source, arcname=name, recursive=False)


def unpack_runtime_bundle(archive_path: Path, destination: Path) -> None:
    """Extract only the five regular files in the runtime-bundle format."""
    if destination.exists() or destination.is_symlink():
        raise FileExistsError("runtime bundle extraction destination already exists")
    destination.mkdir(parents=True)
    try:
        with tarfile.open(archive_path, mode="r:") as archive:
            members = archive.getmembers()
            names = [member.name for member in members]
            if len(names) != len(set(names)) or set(names) != set(_BUNDLE_FILES):
                raise ValueError("off-host archive has duplicate, missing, or unexpected members")
            total = 0
            for member in members:
                if (
                    not member.isfile()
                    or member.issym()
                    or member.islnk()
                    or member.name not in _BUNDLE_FILES
                    or member.size < 1
                ):
                    raise ValueError("off-host archive contains an unsafe member")
                total += member.size
                if total > _MAX_BUNDLE_BYTES:
                    raise ValueError("off-host archive exceeds the supported bundle size")
            for member in members:
                source = archive.extractfile(member)
                if source is None:
                    raise ValueError("off-host archive member could not be read")
                target = destination / member.name
                with source, target.open("xb") as output:
                    shutil.copyfileobj(source, output, length=1024 * 1024)
                    output.flush()
                    os.fsync(output.fileno())
    except Exception:
        shutil.rmtree(destination, ignore_errors=True)
        raise


def upload_runtime_archive(
    *,
    catalog: str | Path,
    evidence_db: str | Path,
    trace_db: str | Path,
    history_db: str | Path,
    bucket: str,
    object_key: str,
    recipient: str,
    provider: str = "rules",
    model: str = "qwen3:8b",
    history_max_records: int | None = None,
    tenant_id: str | None = None,
    endpoint_url: str | None = None,
    timeout_seconds: float = 300.0,
) -> OffhostUploadReport:
    """Back up, package, encrypt, and upload ciphertext as a versioned S3 object."""
    if not bucket.strip():
        raise ValueError("off-host archive bucket is required")
    validate_s3_endpoint_url(endpoint_url)
    client = _s3_client(endpoint_url=endpoint_url, timeout_seconds=timeout_seconds)
    transport = S3ArchiveTransport(client=client, bucket=bucket)
    with tempfile.TemporaryDirectory(prefix="d2d-offhost-upload-") as directory:
        root = Path(directory)
        bundle = root / "bundle"
        report = backup_runtime(
            catalog=catalog,
            evidence_db=evidence_db,
            trace_db=trace_db,
            history_db=history_db,
            output=bundle,
            provider=provider,
            model=model,
            history_max_records=history_max_records,
            tenant_id=tenant_id,
        )
        tar_path = root / "runtime.tar"
        ciphertext = root / "runtime.tar.age"
        pack_runtime_bundle(bundle, tar_path)
        encrypted = encrypt_archive(
            tar_path, ciphertext, recipient=recipient, timeout_seconds=timeout_seconds
        )
        uploaded = transport.upload(
            ciphertext,
            object_key,
            expected_sha256=encrypted.sha256,
            timeout_seconds=timeout_seconds,
        )
    return OffhostUploadReport(
        object_key=uploaded.object_key,
        version_id=uploaded.version_id,
        size_bytes=uploaded.size_bytes,
        sha256=uploaded.sha256,
        runtime_bundle_format=report.format_version,
        artifacts_verified=report.artifacts_verified,
    )


def restore_offhost_archive(
    *,
    bucket: str,
    object_key: str,
    version_id: str,
    identity_file: str | Path,
    output: str | Path,
    tenant_id: str | None = None,
    endpoint_url: str | None = None,
    timeout_seconds: float = 300.0,
) -> OffhostRestoreReport:
    """Download one exact object version, verify ciphertext, decrypt, and verify restore."""
    if not bucket.strip() or not version_id or version_id == "null":
        raise ValueError("bucket and an exact non-null object version are required")
    client = _s3_client(endpoint_url=endpoint_url, timeout_seconds=timeout_seconds)
    transport = S3ArchiveTransport(client=client, bucket=bucket)
    descriptor = transport.inspect(
        object_key, version_id=version_id, timeout_seconds=timeout_seconds
    )
    if descriptor is None:
        raise FileNotFoundError("requested off-host archive object version was not found")
    with tempfile.TemporaryDirectory(prefix="d2d-offhost-restore-") as directory:
        root = Path(directory)
        ciphertext = root / "runtime.tar.age"
        tar_path = root / "runtime.tar"
        bundle = root / "bundle"
        transport.download(
            object_key, ciphertext, version_id=version_id, timeout_seconds=timeout_seconds
        )
        decrypt_archive(
            ciphertext,
            tar_path,
            identity_file=identity_file,
            expected_object=ArchiveObjectDescriptor(
                object_key=descriptor.object_key,
                version_id=descriptor.version_id,
                size_bytes=descriptor.size_bytes,
                sha256=descriptor.sha256,
            ),
            timeout_seconds=timeout_seconds,
        )
        unpack_runtime_bundle(tar_path, bundle)
        restored = restore_runtime(bundle, output, tenant_id=tenant_id)
    return OffhostRestoreReport(
        object_key=descriptor.object_key,
        version_id=descriptor.version_id,
        ciphertext_size_bytes=descriptor.size_bytes,
        ciphertext_sha256=descriptor.sha256,
        runtime=restored,
    )


def report_dict(report: OffhostUploadReport | OffhostRestoreReport) -> dict[str, object]:
    """Convert the public result to JSON-ready primitive fields."""
    return asdict(report)

from __future__ import annotations

import builtins
import io
import tarfile
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from d2d.cli import build_parser
from d2d.core.offhost_archive import (
    pack_runtime_bundle,
    unpack_runtime_bundle,
    upload_runtime_archive,
    validate_s3_endpoint_url,
)

_BUNDLE_FILES = (
    "manifest.json",
    "catalog.duckdb",
    "evidence.sqlite",
    "decision-traces.sqlite",
    "query-history.sqlite",
)


def _bundle(path: Path) -> Path:
    path.mkdir()
    for name in _BUNDLE_FILES:
        (path / name).write_bytes(name.encode("ascii"))
    return path


def test_runtime_bundle_tar_round_trip_uses_exact_artifact_set(tmp_path: Path) -> None:
    source = _bundle(tmp_path / "source")
    archive = tmp_path / "runtime.tar"
    destination = tmp_path / "restored"

    pack_runtime_bundle(source, archive)
    unpack_runtime_bundle(archive, destination)

    assert {item.name for item in destination.iterdir()} == set(_BUNDLE_FILES)
    for name in _BUNDLE_FILES:
        assert (destination / name).read_bytes() == (source / name).read_bytes()


def test_runtime_bundle_tar_rejects_path_traversal_and_cleans_staging(tmp_path: Path) -> None:
    archive = tmp_path / "malicious.tar"
    destination = tmp_path / "restored"
    with tarfile.open(archive, "w") as stream:
        member = tarfile.TarInfo("../outside.txt")
        member.size = 4
        stream.addfile(member, io.BytesIO(b"evil"))

    with pytest.raises(ValueError, match="duplicate, missing, or unexpected"):
        unpack_runtime_bundle(archive, destination)

    assert not destination.exists()
    assert not (tmp_path / "outside.txt").exists()


def test_runtime_bundle_tar_rejects_symlink_members(tmp_path: Path) -> None:
    archive = tmp_path / "symlink.tar"
    destination = tmp_path / "restored"
    with tarfile.open(archive, "w") as stream:
        for name in _BUNDLE_FILES:
            member = tarfile.TarInfo(name)
            if name == "catalog.duckdb":
                member.type = tarfile.SYMTYPE
                member.linkname = "/etc/passwd"
                stream.addfile(member)
            else:
                payload = name.encode("ascii")
                member.size = len(payload)
                stream.addfile(member, io.BytesIO(payload))

    with pytest.raises(ValueError, match="unsafe member"):
        unpack_runtime_bundle(archive, destination)

    assert not destination.exists()


def test_offhost_cli_exposes_upload_and_exact_version_restore() -> None:
    upload = build_parser().parse_args([
        "offhost", "upload",
        "--catalog", "catalog.duckdb",
        "--evidence-db", "evidence.sqlite",
        "--trace-db", "traces.sqlite",
        "--history-db", "history.sqlite",
        "--bucket", "archive-bucket",
        "--object-key", "runtime/backup.age",
        "--recipient", "age1publicrecipient",
    ])
    restore = build_parser().parse_args([
        "offhost", "restore",
        "--bucket", "archive-bucket",
        "--object-key", "runtime/backup.age",
        "--version-id", "exact-version",
        "--identity-file", "identity.txt",
        "--output", "restored-runtime",
    ])

    assert upload.command == "offhost"
    assert upload.offhost_action == "upload"
    assert upload.evidence_db == Path("evidence.sqlite")
    assert upload.tenant_id is None
    assert restore.offhost_action == "restore"
    assert restore.version_id == "exact-version"
    assert restore.tenant_id is None


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://s3.example.com",
        "http://localhost:4566",
        "http://127.0.0.1:4566",
        "http://[::1]:4566",
    ],
)
def test_offhost_endpoint_allowlist_accepts_secure_or_loopback(endpoint: str) -> None:
    validate_s3_endpoint_url(endpoint)


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://s3.example.com",
        "ftp://s3.example.com",
        "https://user:password@s3.example.com",
        "https://s3.example.com/private-prefix",
        "https://s3.example.com?token=secret",
    ],
)
def test_offhost_endpoint_allowlist_rejects_unsafe_destinations(endpoint: str) -> None:
    with pytest.raises(ValueError, match="S3 endpoint URL"):
        validate_s3_endpoint_url(endpoint)


def test_offhost_sdk_is_loaded_only_when_remote_operation_is_requested(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original_import = builtins.__import__

    def without_optional_sdk(*args: Any, **kwargs: Any) -> ModuleType:
        name = args[0] if args else kwargs.get("name")
        if name in {"boto3", "botocore.config"}:
            raise ModuleNotFoundError(f"No module named '{name}'")
        return original_import(*args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", without_optional_sdk)

    # The local CLI remains usable without importing the optional AWS SDK.
    assert build_parser().prog == "d2d"
    with pytest.raises(RuntimeError, match="optional S3 SDK.*AWS credentials"):
        upload_runtime_archive(
            catalog="unused.duckdb",
            evidence_db="unused-evidence.sqlite",
            trace_db="unused-traces.sqlite",
            history_db="unused-history.sqlite",
            bucket="archive-bucket",
            object_key="runtime/backup.age",
            recipient="age1publicrecipient",
        )

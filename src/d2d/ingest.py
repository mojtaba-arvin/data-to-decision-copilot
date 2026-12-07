"""Private, local-first import of explicit user-owned CSV and Parquet files."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from datetime import datetime, timezone
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any

import duckdb

from d2d.connectors.base import SchemaSnapshot
from d2d.connectors.files import FileDataSource, FileResourceMetadata


def _tool_version() -> str:
    try:
        return version("data-to-decision-copilot")
    except PackageNotFoundError:
        return "source-checkout"


def _hash_file(path: Path) -> tuple[int, str]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            size += len(chunk)
            digest.update(chunk)
    return size, digest.hexdigest()


def _sync_directory(path: Path) -> None:
    if not hasattr(os, "O_DIRECTORY"):
        return
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _quote_identifier(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def _verify_catalog(
    catalog: Path,
    resources: tuple[FileResourceMetadata, ...],
    schema: SchemaSnapshot,
) -> list[dict[str, Any]]:
    connection = duckdb.connect(
        str(catalog),
        read_only=True,
        config={
            "enable_external_access": "false",
            "allow_unsigned_extensions": "false",
            "autoinstall_known_extensions": "false",
            "autoload_known_extensions": "false",
            "threads": "1",
            "memory_limit": "256MB",
            "max_temp_directory_size": "0B",
        },
    )
    try:
        reports: list[dict[str, Any]] = []
        schemas = {item.table.name: item for item in schema.tables}
        for resource in resources:
            table = _quote_identifier(resource.table_name)
            result = connection.execute(
                f"SELECT COUNT(*) FROM main.{table}"
            ).fetchone()
            if result is None:
                raise RuntimeError("read-only catalog smoke query returned no result")
            row_count = int(result[0])
            table_schema = schemas[resource.table_name]
            reports.append(
                {
                    "resource_id": resource.resource_id,
                    "table_name": resource.table_name,
                    "row_count": row_count,
                    "columns": [
                        {
                            "name": column.name,
                            "data_type": column.data_type,
                            "nullable": column.nullable,
                            "ordinal_position": column.ordinal_position,
                        }
                        for column in table_schema.columns
                    ],
                }
            )
        return reports
    finally:
        connection.close()


def import_local_catalog(
    *,
    root: str | Path,
    files: tuple[str | Path, ...] | list[str | Path],
    output: str | Path,
    authorized: bool,
) -> dict[str, Any]:
    """Build and atomically publish a private catalog from explicit local files.

    The operator attestation is recorded as an assertion, not legal verification.
    Source bytes are snapshotted with no-follow descriptors by FileDataSource.
    """
    if not authorized:
        raise ValueError(
            "explicit authorization attestation is required before processing source files"
        )
    if not files:
        raise ValueError("at least one explicit --file is required")
    normalized_files = tuple(Path(item) for item in files)
    if len(set(normalized_files)) != len(normalized_files):
        raise ValueError("duplicate source file paths are not allowed")

    requested = Path(output).expanduser()
    if not requested.name or requested.name in {".", ".."}:
        raise ValueError("output must name a DuckDB catalog file")
    requested.parent.mkdir(parents=True, exist_ok=True)
    parent = requested.parent.resolve(strict=True)
    target = parent / requested.name
    manifest_target = target.with_name(target.name + ".provenance.json")
    if target.exists() or target.is_symlink():
        raise FileExistsError("catalog destination already exists")
    if manifest_target.exists() or manifest_target.is_symlink():
        raise FileExistsError("catalog provenance destination already exists")

    published_manifest = False
    published_catalog = False
    try:
        with tempfile.TemporaryDirectory(
            prefix=".d2d-ingest-", dir=parent
        ) as temporary_directory:
            staging = Path(temporary_directory)
            staged_catalog = staging / "catalog.duckdb"
            staged_manifest = staging / "catalog.provenance.json"

            with FileDataSource(root, files, catalog_path=staged_catalog) as source:
                schema = source.snapshot()
                resources = source.resource_metadata
                if len(resources) != len(files):
                    raise RuntimeError("source snapshot metadata is incomplete")

            table_reports = _verify_catalog(staged_catalog, resources, schema)
            catalog_size, catalog_digest = _hash_file(staged_catalog)
            os.chmod(staged_catalog, 0o600)

            manifest = {
                "schema_version": "1.0.0",
                "kind": "d2d-local-catalog",
                "package_id": catalog_digest,
                "intended_use": "local analytical query; not semantic qualification",
                "created_at": datetime.now(timezone.utc).isoformat(),
                "tool_version": _tool_version(),
                "authorization": {
                    "operator_attested": True,
                    "meaning": (
                        "operator assertion only; not legal verification or a "
                        "redistribution license"
                    ),
                },
                "resources": [
                    {
                        "resource_id": item.resource_id,
                        "media_type": item.media_type,
                        "size_bytes": item.size_bytes,
                        "sha256": item.sha256,
                        "table_name": item.table_name,
                    }
                    for item in resources
                ],
                "schema_fingerprint": schema.fingerprint,
                "tables": table_reports,
                "catalog": {
                    "resource_id": "catalog-0001",
                    "size_bytes": catalog_size,
                    "sha256": catalog_digest,
                },
            }
            encoded_manifest = (
                json.dumps(
                    manifest,
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                    allow_nan=False,
                )
                + "\n"
            ).encode("utf-8")
            with staged_manifest.open("xb") as stream:
                stream.write(encoded_manifest)
                stream.flush()
                os.fsync(stream.fileno())
            os.chmod(staged_manifest, 0o600)

            catalog_descriptor = os.open(staged_catalog, os.O_RDONLY)
            try:
                os.fsync(catalog_descriptor)
            finally:
                os.close(catalog_descriptor)

            # Publish the manifest first. The catalog link is the final commit
            # marker, so interruption cannot leave a catalog without provenance.
            os.link(staged_manifest, manifest_target)
            published_manifest = True
            _sync_directory(parent)
            os.link(staged_catalog, target)
            published_catalog = True
            _sync_directory(parent)

            return {
                "status": "imported",
                "resource_count": len(resources),
                "schema_fingerprint": schema.fingerprint,
                "catalog_sha256": catalog_digest,
                "catalog_size_bytes": catalog_size,
                "manifest_schema_version": manifest["schema_version"],
                "tables": table_reports,
            }
    except Exception:
        if published_catalog:
            target.unlink(missing_ok=True)
        if published_manifest:
            manifest_target.unlink(missing_ok=True)
        if published_catalog or published_manifest:
            _sync_directory(parent)
        raise

"""Private, local-first import of explicit user-owned CSV and Parquet files."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import tempfile
from collections.abc import Callable
from contextlib import ExitStack
from datetime import UTC, datetime
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any

from d2d.connectors.base import SchemaSnapshot
from d2d.connectors.duckdb import DuckDBConnector
from d2d.connectors.files import FileDataSource, FileResourceMetadata
from d2d.core.sql_executor import DuckDBQueryExecutor, ExecutionLimits
from d2d.storage_quota import StorageReservation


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
    """Verify the staged catalog through the same read-only runtime adapters."""
    with DuckDBConnector(catalog) as connector:
        discovered = connector.snapshot()
    actual_schemas = {item.table.name: item for item in discovered.tables}
    expected_schemas = {item.table.name: item for item in schema.tables}
    if set(actual_schemas) != set(expected_schemas):
        raise RuntimeError("staged catalog table set differs from the imported schema")

    for table_name, expected in expected_schemas.items():
        actual = actual_schemas[table_name]
        expected_columns = tuple(
            (item.name, item.data_type, item.nullable, item.ordinal_position)
            for item in expected.columns
        )
        actual_columns = tuple(
            (item.name, item.data_type, item.nullable, item.ordinal_position)
            for item in actual.columns
        )
        if actual_columns != expected_columns:
            raise RuntimeError(f"staged catalog schema mismatch for {table_name}")

    executor = DuckDBQueryExecutor(
        catalog,
        limits=ExecutionLimits(
            timeout_seconds=5.0,
            max_rows=1,
            max_bytes=1024,
            memory_limit="256MB",
        ),
    )

    async def count_rows() -> list[dict[str, Any]]:
        reports: list[dict[str, Any]] = []
        for resource in resources:
            table = _quote_identifier(resource.table_name)
            result = await executor.execute(
                f"SELECT COUNT(*) AS row_count FROM main.{table}"
            )
            if len(result.rows) != 1 or len(result.rows[0]) != 1:
                raise RuntimeError("read-only catalog smoke query returned an invalid result")
            table_schema = expected_schemas[resource.table_name]
            reports.append(
                {
                    "resource_id": resource.resource_id,
                    "table_name": resource.table_name,
                    "row_count": int(result.rows[0][0]),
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

    return asyncio.run(count_rows())


def import_local_catalog(
    *,
    root: str | Path,
    files: tuple[str | Path, ...] | list[str | Path],
    output: str | Path,
    authorized: bool,
    storage_admission: Callable[[int], StorageReservation] | None = None,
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
                "created_at": datetime.now(UTC).isoformat(),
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

            staged_bytes = staged_catalog.stat().st_size + staged_manifest.stat().st_size
            with ExitStack() as stack:
                if storage_admission is not None:
                    reservation = storage_admission(staged_bytes)
                    stack.enter_context(reservation)
                    reservation.ensure_covers(staged_bytes, "catalog ingestion")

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

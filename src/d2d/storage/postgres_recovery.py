"""Verified PostgreSQL 17 database and artifact recovery bundles.

The bundle is intentionally database-scoped: one tenant authority per database.
The controller holds the tenant fence row while pg_dump and artifact capture run,
then restores only into a separately provisioned empty database.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
import tarfile
import tempfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, cast
from uuid import UUID, uuid4

from d2d.storage.postgres import (
    FencingToken,
    PostgresFencedStore,
    StaleOwnerError,
    _validate_recovery_manifest,
)
from d2d.storage.postgres_outbox import FilesystemArtifactStore


BUNDLE_VERSION = 1
MANIFEST_NAME = "manifest.json"
DATABASE_DUMP = "database.dump"
_MAX_TOOL_TIMEOUT = 3600


@dataclass(frozen=True, slots=True)
class PostgresRecoveryBundleReport:
    path: str
    tenant_id: str
    snapshot_sha256: str
    artifacts_verified: int
    database_bytes: int


def _canonical(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _manifest_digest(value: dict[str, Any]) -> str:
    return hashlib.sha256(
        _canonical({key: item for key, item in value.items() if key != "manifest_sha256"})
    ).hexdigest()


def _postgres_environment(dsn: str) -> tuple[dict[str, str], str]:
    try:
        from psycopg.conninfo import conninfo_to_dict
    except ImportError as exc:
        raise RuntimeError("install psycopg[binary] to use PostgreSQL recovery") from exc
    values = conninfo_to_dict(dsn)
    database = values.pop("dbname", None)
    if not isinstance(database, str) or not database:
        raise ValueError("PostgreSQL recovery requires an explicit database name")
    mapping = {
        "user": "PGUSER",
        "password": "PGPASSWORD",
        "host": "PGHOST",
        "port": "PGPORT",
        "sslmode": "PGSSLMODE",
        "sslcert": "PGSSLCERT",
        "sslkey": "PGSSLKEY",
        "sslrootcert": "PGSSLROOTCERT",
        "connect_timeout": "PGCONNECT_TIMEOUT",
        "application_name": "PGAPPNAME",
        "options": "PGOPTIONS",
    }
    environment = os.environ.copy()
    for key, env_key in mapping.items():
        value = values.get(key)
        if value is not None:
            environment[env_key] = str(value)
    return environment, database


def _run_tool(
    executable: str, arguments: list[str], *, environment: dict[str, str], timeout: int
) -> str:
    if not 1 <= timeout <= _MAX_TOOL_TIMEOUT:
        raise ValueError("PostgreSQL recovery tool timeout is outside the supported range")
    try:
        result = subprocess.run(
            [executable, *arguments],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=environment,
            timeout=timeout,
        )
    except FileNotFoundError as exc:
        raise RuntimeError(f"required PostgreSQL utility is not installed: {executable}") from exc
    except subprocess.TimeoutExpired as exc:
        raise TimeoutError(f"{executable} exceeded its recovery timeout") from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()[-2000:]
        raise RuntimeError(f"{executable} failed with exit code {result.returncode}: {detail}")
    return result.stdout


def _tool_major(executable: str, environment: dict[str, str]) -> int:
    output = _run_tool(executable, ["--version"], environment=environment, timeout=30)
    words = output.split()
    if not words:
        raise RuntimeError(f"could not determine {executable} version")
    version = words[-1].split(".")
    try:
        return int(version[0])
    except ValueError as exc:
        raise RuntimeError(f"could not parse {executable} version") from exc


def _validate_database_scope(cursor: Any, tenant_id: str) -> None:
    cursor.execute(
        "SELECT tenant_id FROM d2d_tenant_fence ORDER BY tenant_id"
    )
    tenants = [str(row[0]) for row in cursor.fetchall()]
    if tenants != [tenant_id]:
        raise ValueError(
            "PostgreSQL recovery requires a dedicated database containing exactly "
            "the requested tenant authority"
        )
    cursor.execute("SELECT version FROM d2d_schema_migrations ORDER BY version")
    versions = [int(row[0]) for row in cursor.fetchall()]
    if versions != [1, 2, 3, 4, 5]:
        raise ValueError("PostgreSQL recovery requires schema migrations v1 through v5")
    cursor.execute(
        "SELECT COUNT(*) FROM d2d_artifact_outbox "
        "WHERE tenant_id = %s AND status = 'pending'",
        (tenant_id,),
    )
    if int(cursor.fetchone()[0]):
        raise ValueError("cannot back up PostgreSQL while artifact publication is pending")


def _recovery_manifest_from_cursor(
    cursor: Any, token: FencingToken, snapshot_sha256: str
) -> dict[str, Any]:
    cursor.execute(
        """
        SELECT stream_name, checkpoint_sequence, checkpoint_sha256
        FROM d2d_journal_checkpoints
        WHERE tenant_id = %s ORDER BY stream_name
        """,
        (token.tenant_id,),
    )
    checkpoints = {
        str(row[0]): {"sequence": int(row[1]), "sha256": str(row[2])}
        for row in cursor.fetchall()
    }
    if set(checkpoints) != {"evidence", "decision_trace"}:
        raise ValueError("both authoritative journal checkpoints are required")
    cursor.execute(
        """
        SELECT head_sha256, head_event_id, pending_event_id,
               pending_artifact_sha256
        FROM d2d_archive_heads WHERE tenant_id = %s
        """,
        (token.tenant_id,),
    )
    head = cursor.fetchone()
    if head is None or head[2] is not None or head[3] is not None:
        raise ValueError("archive head is missing or has a pending transition")
    manifest: dict[str, Any] = {
        "schema_version": 4,
        "tenant_id": token.tenant_id,
        "authority_epoch": str(token.authority_epoch),
        "generation": token.generation,
        "snapshot_sha256": snapshot_sha256,
        "journal_checkpoints": checkpoints,
        "archive_head": {
            "sha256": str(head[0]),
            "event_id": None if head[1] is None else str(head[1]),
        },
    }
    _validate_recovery_manifest(manifest, token, snapshot_sha256)
    return manifest


def create_postgres_recovery_bundle(
    *,
    dsn: str,
    store: PostgresFencedStore,
    token: FencingToken,
    artifact_store: FilesystemArtifactStore,
    output: str | Path,
    timeout_seconds: int = 900,
) -> PostgresRecoveryBundleReport:
    """Capture a fenced, verified custom-format database dump and referenced artifacts."""
    target = Path(output)
    if target.exists() or target.is_symlink():
        raise FileExistsError("recovery bundle destination already exists")
    target.parent.mkdir(parents=True, exist_ok=True)
    environment, database = _postgres_environment(dsn)
    pg_dump_major = _tool_major("pg_dump", environment)
    if pg_dump_major != 17:
        raise RuntimeError("PostgreSQL 17 pg_dump is required for the PostgreSQL 17 profile")

    database_bytes = 0
    with tempfile.TemporaryDirectory(prefix=".d2d-pg-backup-", dir=target.parent) as temp:
        staging = Path(temp)
        dump_path = staging / DATABASE_DUMP
        artifacts_dir = staging / "artifacts"
        artifacts_dir.mkdir(mode=0o700)
        with store.fenced_transaction(token) as cursor:
            _validate_database_scope(cursor, token.tenant_id)
            cursor.execute(
                """
                SELECT event_id, artifact_key, artifact_sha256
                FROM d2d_artifact_outbox
                WHERE tenant_id = %s AND status = 'published'
                ORDER BY event_id
                """,
                (token.tenant_id,),
            )
            artifact_rows = cursor.fetchall()
            # The fence-row lock blocks every cooperating tenant mutation until the
            # database dump, manifest, and immutable artifact bytes are captured.
            _run_tool(
                "pg_dump",
                [
                    "--format=custom",
                    "--no-owner",
                    "--no-acl",
                    f"--file={dump_path}",
                    f"--dbname={database}",
                ],
                environment=environment,
                timeout=timeout_seconds,
            )
            database_bytes = dump_path.stat().st_size
            snapshot_sha256 = _sha256(dump_path)
            recovery_manifest = _recovery_manifest_from_cursor(
                cursor, token, snapshot_sha256
            )
            artifact_entries: list[dict[str, Any]] = []
            for event_id_value, key_value, digest_value in artifact_rows:
                event_id = str(event_id_value)
                artifact_key = str(key_value)
                digest = str(digest_value)
                source = artifact_store.published_path(token.tenant_id, artifact_key)
                if (
                    source.is_symlink()
                    or not source.is_file()
                    or _sha256(source) != digest
                ):
                    raise ValueError(
                        f"published artifact is missing or corrupt: {event_id}"
                    )
                relative = PurePosixPath("artifacts") / PurePosixPath(artifact_key)
                destination = staging.joinpath(*relative.parts)
                destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                shutil.copyfile(source, destination)
                if _sha256(destination) != digest:
                    raise ValueError(f"artifact changed while backing up: {event_id}")
                artifact_entries.append(
                    {
                        "event_id": event_id,
                        "artifact_key": artifact_key,
                        "sha256": digest,
                        "bytes": destination.stat().st_size,
                        "path": relative.as_posix(),
                    }
                )

        envelope: dict[str, Any] = {
            "bundle_version": BUNDLE_VERSION,
            "tenant_id": token.tenant_id,
            "database_dump": {
                "file": DATABASE_DUMP,
                "bytes": dump_path.stat().st_size,
                "sha256": snapshot_sha256,
            },
            "artifacts": artifact_entries,
            "recovery_manifest": recovery_manifest,
        }
        envelope["manifest_sha256"] = _manifest_digest(envelope)
        (staging / MANIFEST_NAME).write_bytes(_canonical(envelope) + b"\n")
        with tarfile.open(target.with_suffix(target.suffix + ".tmp"), "w:gz") as archive:
            for path in sorted(staging.rglob("*")):
                if path.is_file() and not path.is_symlink():
                    archive.add(path, arcname=path.relative_to(staging).as_posix(), recursive=False)
        temporary_archive = target.with_suffix(target.suffix + ".tmp")
        with temporary_archive.open("rb") as stream:
            os.fsync(stream.fileno())
        os.link(temporary_archive, target)
        temporary_archive.unlink()
        directory_fd = os.open(target.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)

    return PostgresRecoveryBundleReport(
        path=str(target),
        tenant_id=token.tenant_id,
        snapshot_sha256=snapshot_sha256,
        artifacts_verified=len(artifact_entries),
        database_bytes=database_bytes,
    )


def _read_bundle(bundle: str | Path, destination: Path) -> dict[str, Any]:
    source = Path(bundle)
    if source.is_symlink() or not source.is_file():
        raise ValueError("PostgreSQL recovery bundle must be a regular file")
    with tarfile.open(source, "r:gz") as archive:
        members = archive.getmembers()
        names: set[str] = set()
        for member in members:
            path = PurePosixPath(member.name)
            if (
                path.is_absolute()
                or not path.parts
                or any(part in {"", ".", ".."} for part in path.parts)
                or not member.isfile()
                or member.issym()
                or member.islnk()
            ):
                raise ValueError("recovery bundle contains an unsafe archive member")
            if member.name in names:
                raise ValueError("recovery bundle contains duplicate paths")
            names.add(member.name)
        if MANIFEST_NAME not in names or DATABASE_DUMP not in names:
            raise ValueError("recovery bundle is missing its manifest or database dump")
        for member in members:
            output = destination.joinpath(*PurePosixPath(member.name).parts)
            output.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            stream = archive.extractfile(member)
            if stream is None:
                raise ValueError("recovery bundle member cannot be read")
            with stream, output.open("xb") as writer:
                shutil.copyfileobj(stream, writer)
    manifest_value = json.loads((destination / MANIFEST_NAME).read_bytes())
    if not isinstance(manifest_value, dict):
        raise ValueError("recovery bundle manifest must be an object")
    manifest = cast(dict[str, Any], manifest_value)
    if set(manifest) != {
        "bundle_version", "tenant_id", "database_dump", "artifacts",
        "recovery_manifest", "manifest_sha256",
    }:
        raise ValueError("recovery bundle manifest fields are invalid")
    if manifest["bundle_version"] != BUNDLE_VERSION:
        raise ValueError("unsupported PostgreSQL recovery bundle version")
    if manifest["manifest_sha256"] != _manifest_digest(manifest):
        raise ValueError("recovery bundle manifest digest mismatch")
    dump = manifest["database_dump"]
    dump_path = destination / DATABASE_DUMP
    if (
        not isinstance(dump, dict)
        or set(dump) != {"file", "bytes", "sha256"}
        or dump["file"] != DATABASE_DUMP
        or dump["bytes"] != dump_path.stat().st_size
        or dump["sha256"] != _sha256(dump_path)
    ):
        raise ValueError("PostgreSQL database dump digest or size mismatch")
    expected = {MANIFEST_NAME, DATABASE_DUMP}
    for item in manifest["artifacts"]:
        if not isinstance(item, dict) or set(item) != {
            "event_id", "artifact_key", "sha256", "bytes", "path"
        }:
            raise ValueError("recovery artifact manifest entry is invalid")
        relative = PurePosixPath(str(item["path"]))
        if (
            relative.is_absolute()
            or not relative.parts
            or relative.parts[0] != "artifacts"
            or any(part in {"", ".", ".."} for part in relative.parts)
            or relative.as_posix() != f"artifacts/{item['artifact_key']}"
        ):
            raise ValueError("recovery artifact path is unsafe")
        path = destination.joinpath(*relative.parts)
        if (
            path.is_symlink()
            or not path.is_file()
            or path.stat().st_size != item["bytes"]
            or _sha256(path) != item["sha256"]
        ):
            raise ValueError("recovery artifact bytes failed digest verification")
        expected.add(relative.as_posix())
    actual = {
        path.relative_to(destination).as_posix()
        for path in destination.rglob("*")
        if path.is_file()
    }
    if actual != expected:
        raise ValueError("recovery bundle contains missing or unexpected files")
    recovery_manifest = manifest["recovery_manifest"]
    if not isinstance(recovery_manifest, dict):
        raise ValueError("recovery authority manifest is invalid")
    if recovery_manifest.get("tenant_id") != manifest["tenant_id"]:
        raise ValueError("recovery bundle tenant identity mismatch")
    if recovery_manifest.get("snapshot_sha256") != dump["sha256"]:
        raise ValueError("recovery snapshot digest does not match the database dump")
    return manifest


def verify_postgres_recovery_bundle(
    bundle: str | Path, *, timeout_seconds: int = 300
) -> PostgresRecoveryBundleReport:
    """Verify archive safety, all byte digests, and PostgreSQL custom-dump readability."""
    with tempfile.TemporaryDirectory(prefix="d2d-pg-verify-") as temp:
        root = Path(temp)
        manifest = _read_bundle(bundle, root)
        environment, _ = _postgres_environment("dbname=postgres")
        pg_restore_major = _tool_major("pg_restore", environment)
        if pg_restore_major != 17:
            raise RuntimeError("PostgreSQL 17 pg_restore is required for the PostgreSQL 17 profile")
        _run_tool(
            "pg_restore",
            ["--list", str(root / DATABASE_DUMP)],
            environment=environment,
            timeout=timeout_seconds,
        )
        dump = manifest["database_dump"]
        return PostgresRecoveryBundleReport(
            path=str(bundle),
            tenant_id=str(manifest["tenant_id"]),
            snapshot_sha256=str(dump["sha256"]),
            artifacts_verified=len(manifest["artifacts"]),
            database_bytes=int(dump["bytes"]),
        )


def restore_postgres_recovery_bundle(
    *,
    bundle: str | Path,
    target_dsn: str,
    artifact_root: str | Path,
    timeout_seconds: int = 900,
    recovery_id: UUID | None = None,
) -> FencingToken:
    """Restore into a separately provisioned empty database and rotate its authority epoch."""
    with tempfile.TemporaryDirectory(prefix="d2d-pg-restore-") as temp:
        root = Path(temp)
        manifest = _read_bundle(bundle, root)
        environment, database = _postgres_environment(target_dsn)
        pg_restore_major = _tool_major("pg_restore", environment)
        if pg_restore_major != 17:
            raise RuntimeError("PostgreSQL 17 pg_restore is required for the PostgreSQL 17 profile")
        try:
            import psycopg
        except ImportError as exc:
            raise RuntimeError("install psycopg[binary] to use PostgreSQL recovery") from exc
        with psycopg.connect(target_dsn) as connection:
            count = connection.execute(
                """
                SELECT COUNT(*) FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname NOT IN ('pg_catalog', 'information_schema')
                  AND c.relkind IN ('r', 'p', 'v', 'm', 'S', 'f')
                """
            ).fetchone()[0]
        if int(count):
            raise ValueError("PostgreSQL recovery target database is not empty")
        _run_tool(
            "pg_restore",
            ["--list", str(root / DATABASE_DUMP)],
            environment=environment,
            timeout=timeout_seconds,
        )
        tenant_id = str(manifest["tenant_id"])
        artifact_store = FilesystemArtifactStore(artifact_root)
        tenant_root = artifact_store.root / tenant_id
        if tenant_root.exists() and any(tenant_root.iterdir()):
            raise FileExistsError("recovery artifact destination is not empty")
        _run_tool(
            "pg_restore",
            [
                "--clean", "--if-exists", "--no-owner", "--no-acl",
                "--exit-on-error", f"--dbname={database}",
                str(root / DATABASE_DUMP),
            ],
            environment=environment,
            timeout=timeout_seconds,
        )
        for item in manifest["artifacts"]:
            source = root / str(item["path"])
            staged = artifact_store.stage(
                tenant_id, str(item["event_id"]), str(item["artifact_key"]),
                source, expected_sha256=str(item["sha256"]),
            )
            artifact_store.publish(
                tenant_id, str(item["event_id"]), str(item["artifact_key"]),
                expected_sha256=str(item["sha256"]),
            )
            if not artifact_store.verify_published(
                tenant_id, str(item["artifact_key"]), str(item["sha256"])
            ):
                raise ValueError("restored artifact failed post-publication verification")
            artifact_store.cleanup_staged(
                tenant_id, str(item["event_id"]), str(item["artifact_key"]),
                expected_sha256=str(item["sha256"]),
            )

        store = PostgresFencedStore(target_dsn)
        with store._connect() as connection:
            connection.execute(
                """
                UPDATE d2d_tenant_fence
                SET lease_expires_at = clock_timestamp() - INTERVAL '1 second'
                WHERE tenant_id = %s AND authority_epoch = %s
                """,
                (
                    tenant_id,
                    UUID(str(manifest["recovery_manifest"]["authority_epoch"])),
                ),
            )
        token = store.acquire_fence(
            tenant_id=tenant_id, owner_id=uuid4(), lease_seconds=60
        )
        return store.rotate_authority_epoch(
            token,
            recovery_id=recovery_id or uuid4(),
            manifest=manifest["recovery_manifest"],
            verified_snapshot_sha256=str(manifest["database_dump"]["sha256"]),
        )

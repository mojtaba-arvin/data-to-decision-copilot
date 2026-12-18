"""Verified PostgreSQL 17 database and artifact recovery bundles.

The bundle is intentionally database-scoped: one tenant authority per database.
The controller holds the tenant fence row while pg_dump and artifact capture run,
then restores only into a separately provisioned empty database.
"""
from __future__ import annotations

import hashlib
import importlib
import json
import os
import re
import shutil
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
    validate_recovery_manifest,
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
        conninfo_module = cast(Any, importlib.import_module("psycopg.conninfo"))
    except ImportError as exc:
        raise RuntimeError("install psycopg[binary] to use PostgreSQL recovery") from exc
    values = cast(dict[str, str | None], conninfo_module.conninfo_to_dict(dsn))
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
    unsupported = {
        key for key, value in values.items()
        if key not in {*mapping, "dbname"} and value not in (None, "")
    }
    if unsupported:
        raise ValueError(
            "unsupported PostgreSQL recovery connection parameters: "
            + ", ".join(sorted(unsupported))
        )
    environment = os.environ.copy()
    for env_key in tuple(environment):
        if env_key.startswith("PG"):
            environment.pop(env_key)
    for key, env_key in mapping.items():
        value = values.get(key)
        if value is not None:
            environment[env_key] = str(value)
    return environment, database


def run_postgres_utility(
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
    output = run_postgres_utility(executable, ["--version"], environment=environment, timeout=30)
    match = re.search(r"\b(\d+)\.\d+(?:\.\d+)?\b", output)
    if match is None:
        raise RuntimeError(f"could not parse {executable} version")
    return int(match.group(1))


def _postgres_utility(name: str, environment: dict[str, str]) -> str:
    candidates: list[str] = []
    versioned = Path("/usr/lib/postgresql/17/bin") / name
    if versioned.is_file():
        candidates.append(str(versioned))
    for candidate in (shutil.which(f"{name}-17"), shutil.which(name)):
        if candidate is not None and candidate not in candidates:
            candidates.append(candidate)
    for candidate in candidates:
        try:
            if _tool_major(candidate, environment) == 17:
                return candidate
        except RuntimeError:
            continue
    raise RuntimeError(f"PostgreSQL 17 {name} utility is required")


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
    validate_recovery_manifest(manifest, token, snapshot_sha256)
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
    if not 1 <= timeout_seconds <= _MAX_TOOL_TIMEOUT - 60:
        raise ValueError("backup timeout must leave a 60-second lease safety margin")
    environment, database = _postgres_environment(dsn)
    if getattr(store, "_connection_factory", None) is not None:
        raise ValueError("PostgreSQL recovery requires a DSN-backed fenced store")
    if getattr(store, "_dsn", None) != dsn:
        raise ValueError("pg_dump DSN must exactly match the fenced store connection DSN")
    pg_dump = _postgres_utility("pg_dump", environment)
    token = store.renew_fence(
        token, lease_seconds=timeout_seconds + 60
    )

    database_bytes = 0
    with tempfile.TemporaryDirectory(prefix=".d2d-pg-backup-", dir=target.parent) as temp:
        staging = Path(temp)
        dump_path = staging / DATABASE_DUMP
        artifacts_dir = staging / "artifacts"
        artifacts_dir.mkdir(mode=0o700)
        with store.fenced_transaction(token) as cursor:
            cursor.execute("SHOW server_version_num")
            if int(cursor.fetchone()[0]) // 10000 != 17:
                raise RuntimeError("PostgreSQL 17 server is required for recovery bundles")
            cursor.execute("SELECT current_database()")
            if str(cursor.fetchone()[0]) != database:
                raise ValueError("pg_dump database does not match the fenced store database")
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
            run_postgres_utility(
                pg_dump,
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
            captured_artifacts: dict[str, str] = {}
            for event_id_value, key_value, digest_value in artifact_rows:
                event_id = str(event_id_value)
                artifact_key = str(key_value)
                digest = str(digest_value)
                previous_digest = captured_artifacts.get(artifact_key)
                if previous_digest is not None:
                    if previous_digest != digest:
                        raise ValueError(
                            "one immutable artifact key is bound to multiple digests"
                        )
                    continue
                captured_artifacts[artifact_key] = digest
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
            "source_database": database,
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
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{target.name}.", suffix=".tmp", dir=target.parent
        )
        os.close(descriptor)
        temporary_archive = Path(temporary_name)
        try:
            with tarfile.open(temporary_archive, "w:gz") as archive:
                for path in sorted(staging.rglob("*")):
                    if path.is_file() and not path.is_symlink():
                        archive.add(
                            path,
                            arcname=path.relative_to(staging).as_posix(),
                            recursive=False,
                        )
            if os.name == "posix":
                os.chmod(temporary_archive, 0o600)
            with temporary_archive.open("rb") as stream:
                os.fsync(stream.fileno())
            os.link(temporary_archive, target)
        finally:
            temporary_archive.unlink(missing_ok=True)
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
        "bundle_version", "tenant_id", "source_database", "database_dump",
        "artifacts", "recovery_manifest", "manifest_sha256",
    }:
        raise ValueError("recovery bundle manifest fields are invalid")
    if manifest["bundle_version"] != BUNDLE_VERSION:
        raise ValueError("unsupported PostgreSQL recovery bundle version")
    if manifest["manifest_sha256"] != _manifest_digest(manifest):
        raise ValueError("recovery bundle manifest digest mismatch")
    dump_value = manifest["database_dump"]
    if not isinstance(dump_value, dict):
        raise ValueError("PostgreSQL database dump manifest is invalid")
    dump = cast(dict[str, Any], dump_value)
    dump_path = destination / DATABASE_DUMP
    if (
        set(dump) != {"file", "bytes", "sha256"}
        or dump["file"] != DATABASE_DUMP
        or dump["bytes"] != dump_path.stat().st_size
        or dump["sha256"] != _sha256(dump_path)
    ):
        raise ValueError("PostgreSQL database dump digest or size mismatch")
    expected = {MANIFEST_NAME, DATABASE_DUMP}
    artifacts_value = manifest["artifacts"]
    if not isinstance(artifacts_value, list):
        raise ValueError("recovery artifact manifest must be a list")
    artifacts = cast(list[dict[str, Any]], artifacts_value)
    for item_value in artifacts:
        if not isinstance(item_value, dict):
            raise ValueError("recovery artifact manifest entry is invalid")
        item = cast(dict[str, Any], item_value)
        if set(item) != {"event_id", "artifact_key", "sha256", "bytes", "path"}:
            raise ValueError("recovery artifact manifest entry is invalid")
        artifact_key = str(item["artifact_key"])
        relative = PurePosixPath(str(item["path"]))
        if (
            not artifact_key
            or artifact_key.startswith("/")
            or "\\" in artifact_key
            or any(part in {"", ".", ".."} for part in artifact_key.split("/"))
            or relative.is_absolute()
            or not relative.parts
            or relative.parts[0] != "artifacts"
            or any(part in {"", ".", ".."} for part in relative.parts)
            or relative.as_posix() != f"artifacts/{artifact_key}"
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
    recovery_manifest_value = manifest["recovery_manifest"]
    if not isinstance(recovery_manifest_value, dict):
        raise ValueError("recovery authority manifest is invalid")
    recovery_manifest = cast(dict[str, Any], recovery_manifest_value)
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
        pg_restore = _postgres_utility("pg_restore", environment)
        run_postgres_utility(
            pg_restore,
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


def _recovery_marker_path(artifact_store: FilesystemArtifactStore, tenant_id: str) -> Path:
    staging = artifact_store.root / ".recovery-staging"
    if staging.exists() and staging.is_symlink():
        raise ValueError("recovery marker directory must not be a symlink")
    staging.mkdir(mode=0o700, exist_ok=True)
    if staging.is_symlink() or not staging.is_dir():
        raise ValueError("recovery marker directory is unsafe")
    if os.name == "posix" and staging.stat().st_mode & 0o077:
        raise ValueError("recovery marker directory must be owner-private")
    identity = hashlib.sha256(tenant_id.encode("utf-8")).hexdigest()
    return staging / f"{identity}.json"


def _write_recovery_marker(path: Path, marker: dict[str, Any]) -> None:
    encoded = _canonical(marker) + b"\n"
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    temporary = Path(temporary_name)
    try:
        if os.name == "posix":
            os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory_fd = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        temporary.unlink(missing_ok=True)


def _load_recovery_marker(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    if path.is_symlink() or not path.is_file():
        raise ValueError("recovery marker is missing or unsafe")
    value_raw = json.loads(path.read_bytes())
    if not isinstance(value_raw, dict):
        raise ValueError("recovery marker must be an object")
    value = cast(dict[str, Any], value_raw)
    if set(value) != {
        "version", "tenant_id", "target_database", "bundle_sha256",
        "recovery_id", "phase"
    }:
        raise ValueError("recovery marker fields are invalid")
    if value["version"] != 1 or value["phase"] not in {
        "started", "database_restored", "artifacts_restored", "authority_rotated"
    }:
        raise ValueError("recovery marker version or phase is invalid")
    UUID(str(value["recovery_id"]))
    return value


def _completed_recovery(
    psycopg_module: Any,
    dsn: str,
    *,
    tenant_id: str,
    recovery_id: UUID,
    recovery_manifest: dict[str, Any],
    snapshot_sha256: str,
) -> FencingToken | None:
    manifest_sha256 = hashlib.sha256(_canonical(recovery_manifest)).hexdigest()
    with psycopg_module.connect(dsn) as connection:
        exists = connection.execute(
            "SELECT to_regclass('public.d2d_recovery_operations')"
        ).fetchone()
        if exists is None or exists[0] is None:
            return None
        record = connection.execute(
            """
            SELECT tenant_id, manifest_sha256, snapshot_sha256,
                   target_epoch, target_generation, target_owner_id
            FROM d2d_recovery_operations
            WHERE recovery_id = %s
            """,
            (recovery_id,),
        ).fetchone()
        if record is None:
            return None
        if (
            str(record[0]) != tenant_id
            or str(record[1]) != manifest_sha256
            or str(record[2]) != snapshot_sha256
        ):
            raise ValueError("recovery ID is already bound to another snapshot or manifest")
        current = connection.execute(
            """
            SELECT authority_epoch, generation, owner_id,
                   lease_expires_at > clock_timestamp()
            FROM d2d_tenant_fence WHERE tenant_id = %s
            """,
            (tenant_id,),
        ).fetchone()
    if (
        current is None
        or current[0] != record[3]
        or int(current[1]) != int(record[4])
        or current[2] != record[5]
    ):
        raise StaleOwnerError("completed recovery authority has since advanced")
    if not bool(current[3]):
        raise StaleOwnerError(
            "recovery committed but its lease expired; acquire a new owner through normal startup"
        )
    return FencingToken(tenant_id, current[0], int(current[1]), current[2])


def restore_postgres_recovery_bundle(
    *,
    bundle: str | Path,
    target_dsn: str,
    artifact_root: str | Path,
    timeout_seconds: int = 900,
    recovery_id: UUID | None = None,
) -> FencingToken:
    """Restartably restore into an isolated database and rotate its authority epoch.

    The recovery marker binds retries to one exact bundle and recovery ID. If a
    process dies during pg_restore, the same bundle is replayed with --clean into
    the isolated target. Immutable artifact publication is idempotent. If the
    authority transition committed but its acknowledgement was lost, the durable
    recovery-operation row returns the already-rotated token without replaying
    the database restore.
    """
    with tempfile.TemporaryDirectory(prefix="d2d-pg-restore-") as temp:
        root = Path(temp)
        manifest = _read_bundle(bundle, root)
        environment, database = _postgres_environment(target_dsn)
        pg_restore = _postgres_utility("pg_restore", environment)
        if database == manifest["source_database"]:
            raise ValueError("recovery target database must differ from the source database name")
        tenant_id = str(manifest["tenant_id"])
        snapshot_sha256 = str(manifest["database_dump"]["sha256"])
        recovery_manifest = cast(dict[str, Any], manifest["recovery_manifest"])
        artifact_store = FilesystemArtifactStore(artifact_root)
        tenant_root = artifact_store.tenant_root(tenant_id)
        marker_path = _recovery_marker_path(artifact_store, tenant_id)
        try:
            psycopg_module = cast(Any, importlib.import_module("psycopg"))
        except ImportError as exc:
            raise RuntimeError("install psycopg[binary] to use PostgreSQL recovery") from exc
        with psycopg_module.connect(target_dsn) as connection:
            server_version = int(connection.execute("SHOW server_version_num").fetchone()[0])
            if server_version // 10000 != 17:
                raise RuntimeError("PostgreSQL 17 server is required for recovery restore")
            current_database = connection.execute("SELECT current_database()").fetchone()[0]
            if str(current_database) != database:
                raise ValueError("restore DSN database name did not match the connected database")
            count = connection.execute(
                """
                SELECT
                    (SELECT COUNT(*) FROM pg_class c
                     JOIN pg_namespace n ON n.oid = c.relnamespace
                     WHERE n.nspname <> 'information_schema'
                       AND n.nspname !~ '^pg_'
                       AND c.relkind IN ('r', 'p', 'v', 'm', 'S', 'f'))
                    + (SELECT COUNT(*) FROM pg_namespace
                       WHERE nspname NOT IN ('information_schema', 'public')
                         AND nspname !~ '^pg_')
                    + (SELECT COUNT(*) FROM pg_proc p
                       JOIN pg_namespace n ON n.oid = p.pronamespace
                       WHERE n.nspname <> 'information_schema'
                         AND n.nspname !~ '^pg_')
                """
            ).fetchone()[0]
        marker = _load_recovery_marker(marker_path)
        if int(count) and marker is None:
            raise ValueError("PostgreSQL recovery target is non-empty without a matching recovery marker")
        bundle_sha256 = _sha256(Path(bundle))
        if marker is not None:
            if (
                marker["tenant_id"] != tenant_id
                or marker["target_database"] != database
                or marker["bundle_sha256"] != bundle_sha256
            ):
                raise ValueError("recovery marker belongs to a different tenant or bundle")
            marker_recovery_id = UUID(str(marker["recovery_id"]))
            if recovery_id is not None and recovery_id != marker_recovery_id:
                raise ValueError("retry recovery ID does not match the durable recovery marker")
            recovery_id = marker_recovery_id
        else:
            recovery_id = recovery_id or uuid4()
            marker = {
                "version": 1,
                "tenant_id": tenant_id,
                "target_database": database,
                "bundle_sha256": bundle_sha256,
                "recovery_id": str(recovery_id),
                "phase": "started",
            }
            _write_recovery_marker(marker_path, marker)

        store = PostgresFencedStore(target_dsn)
        completed = _completed_recovery(
            psycopg_module,
            target_dsn,
            tenant_id=tenant_id,
            recovery_id=recovery_id,
            recovery_manifest=recovery_manifest,
            snapshot_sha256=snapshot_sha256,
        )
        if completed is not None:
            marker["phase"] = "authority_rotated"
            _write_recovery_marker(marker_path, marker)
            return completed
        if marker["phase"] == "authority_rotated":
            raise RuntimeError("recovery marker reports completion but no durable recovery record exists")

        expected_artifacts = {
            str(item["artifact_key"]): str(item["sha256"])
            for item in manifest["artifacts"]
        }
        if tenant_root.exists():
            if tenant_root.is_symlink() or not tenant_root.is_dir():
                raise ValueError("recovery artifact destination is unsafe")
            for path in tenant_root.rglob("*"):
                if path.is_symlink():
                    raise ValueError("recovery artifact destination contains a symlink")
                if path.is_file():
                    key = path.relative_to(tenant_root).as_posix()
                    if key not in expected_artifacts or _sha256(path) != expected_artifacts[key]:
                        raise ValueError("recovery artifact destination contains unexpected or conflicting bytes")

        run_postgres_utility(
            pg_restore,
            ["--list", str(root / DATABASE_DUMP)],
            environment=environment,
            timeout=timeout_seconds,
        )
        run_postgres_utility(
            pg_restore,
            [
                "--clean", "--if-exists", "--no-owner", "--no-acl",
                "--exit-on-error", f"--dbname={database}",
                str(root / DATABASE_DUMP),
            ],
            environment=environment,
            timeout=timeout_seconds,
        )
        marker["phase"] = "database_restored"
        _write_recovery_marker(marker_path, marker)

        for item in manifest["artifacts"]:
            source = root / str(item["path"])
            artifact_store.stage(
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
        marker["phase"] = "artifacts_restored"
        _write_recovery_marker(marker_path, marker)

        with psycopg_module.connect(target_dsn) as connection:
            result = connection.execute(
                """
                UPDATE d2d_tenant_fence
                SET lease_expires_at = clock_timestamp() - INTERVAL '1 second'
                WHERE tenant_id = %s AND authority_epoch = %s
                """,
                (tenant_id, UUID(str(recovery_manifest["authority_epoch"]))),
            )
            if result.rowcount != 1:
                raise StaleOwnerError("restored tenant authority does not match the recovery manifest")
        token = store.acquire_fence(
            tenant_id=tenant_id, owner_id=uuid4(), lease_seconds=60
        )
        restored_token = store.rotate_authority_epoch(
            token,
            recovery_id=recovery_id,
            manifest=recovery_manifest,
            verified_snapshot_sha256=snapshot_sha256,
        )
        marker["phase"] = "authority_rotated"
        _write_recovery_marker(marker_path, marker)
        return restored_token

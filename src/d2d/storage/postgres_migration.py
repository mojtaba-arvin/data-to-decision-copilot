"""Offline migration of verified SQLite journals into a fenced PostgreSQL tenant."""
from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import tempfile
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import d2d.core.decision_trace_store as trace_store_module
import d2d.core.evidence_store as evidence_store_module
from d2d.core.journal_rotation_coordinator import load_verified_trusted_checkpoints
from d2d.query_history import QUERY_HISTORY_SCHEMA_VERSION, verify_history_database
from d2d.storage.postgres import GENESIS, FencingToken, PostgresFencedStore, canonical_payload


@dataclass(frozen=True, slots=True)
class PostgresMigrationReport:
    """Path-redacted result of one verified SQLite-to-PostgreSQL import."""

    source_sha256: str
    imported: bool
    evidence_records: int
    trace_records: int
    query_history_records: int
    evidence_checkpoint: tuple[int, str]
    trace_checkpoint: tuple[int, str]
    manifest: dict[str, Any]


def _snapshot_digest(
    path_value: str | Path,
) -> tuple[Path, str, int, tuple[tuple[int, int, int], ...]]:
    supplied = Path(path_value)
    if supplied.is_symlink() or not supplied.is_file():
        raise ValueError("migration source must be an existing regular, non-symlink SQLite snapshot")
    path = supplied.resolve(strict=True)
    wal_path = Path(f"{path}-wal")
    shm_path = Path(f"{path}-shm")
    if shm_path.exists() and (shm_path.is_symlink() or not shm_path.is_file()):
        raise ValueError("SQLite shared-memory sidecar must be a regular file")
    file_paths = [path] + ([wal_path] if wal_path.exists() else [])
    components: list[tuple[str, str, int]] = []
    identities: list[tuple[int, int, int]] = []
    total_bytes = 0
    for component in file_paths:
        if component.is_symlink() or not component.is_file():
            raise ValueError("SQLite snapshot and sidecars must be regular files")
        before = component.stat()
        digest = hashlib.sha256()
        with component.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        after = component.stat()
        before_identity = (before.st_size, before.st_mtime_ns, before.st_ino)
        after_identity = (after.st_size, after.st_mtime_ns, after.st_ino)
        if before_identity != after_identity:
            raise RuntimeError("SQLite migration snapshot changed while it was being read")
        suffix = component.name[len(path.name):]
        components.append((suffix, digest.hexdigest(), int(after.st_size)))
        identities.append(after_identity)
        total_bytes += int(after.st_size)
    composite = json.dumps(
        components,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return path, hashlib.sha256(composite.encode("utf-8")).hexdigest(), total_bytes, tuple(identities)



def verify_postgres_runtime_sources(
    evidence_database: str | Path,
    trace_database: str | Path,
    query_history_database: str | Path,
    *,
    store: PostgresFencedStore,
    token: FencingToken,
) -> None:
    """Fail closed if local SQLite sources are not the exact snapshots imported to PostgreSQL.

    New tenants with no SQLite source files need no import. If any source database
    exists, all three must exist and their current snapshot digests must match the
    sole fenced PostgreSQL migration manifest. This prevents silently ignoring
    local writes made after an import.
    """
    sources = {
        "evidence": Path(evidence_database),
        "trace": Path(trace_database),
        "query_history": Path(query_history_database),
    }

    def source_present(path: Path) -> bool:
        return any(
            candidate.exists() or candidate.is_symlink()
            for candidate in (
                path,
                Path(f"{path}-wal"),
                Path(f"{path}-shm"),
            )
        )

    present = {name: source_present(path) for name, path in sources.items()}
    if not any(present.values()):
        return
    if not all(present.values()):
        raise RuntimeError(
            "PostgreSQL startup found an incomplete SQLite source set; restore all "
            "three snapshots and complete the verified migration before switching"
        )

    manifest = store.get_migration_manifest(token)
    if manifest is None:
        raise RuntimeError(
            "PostgreSQL startup found SQLite source files without a verified migration "
            "manifest; run migrate_sqlite_journals_to_postgres before switching"
        )
    raw_source_document = manifest.get("source")
    if (
        manifest.get("format_version") != 1
        or manifest.get("destination_schema_version") != 2
        or manifest.get("tenant_id_sha256")
        != hashlib.sha256(token.tenant_id.encode("utf-8")).hexdigest()
        or not isinstance(raw_source_document, dict)
    ):
        raise RuntimeError("PostgreSQL SQLite migration manifest is incompatible or untrusted")
    source_document = cast(dict[str, Any], raw_source_document)
    source_sha256 = manifest.get("source_sha256")
    if source_sha256 != canonical_payload(source_document)[1]:
        raise RuntimeError("PostgreSQL SQLite migration manifest digest is invalid")

    for name, path in sources.items():
        _, observed_sha256, observed_bytes, _ = _snapshot_digest(path)
        if (
            observed_sha256 != source_document.get(f"{name}_sha256")
            or observed_bytes != source_document.get(f"{name}_bytes")
        ):
            raise RuntimeError(
                f"{name} SQLite source changed after verified PostgreSQL import; "
                "refusing to ignore newer local data"
            )


def _copy_snapshot(path: Path, destination: Path) -> Path:
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, destination)
    wal_source = Path(f"{path}-wal")
    if wal_source.exists():
        shutil.copy2(wal_source, Path(f"{destination}-wal"))
    copied_digest = _snapshot_digest(destination)
    original_digest = _snapshot_digest(path)
    if copied_digest[1:3] != original_digest[1:3]:
        raise RuntimeError("SQLite snapshot copy does not match its source digest")
    return destination


def _read_journal(
    path: Path,
    *,
    kind: str,
) -> tuple[tuple[int, str], list[tuple[int, str, dict[str, Any], str, str, str]]]:
    table = "evidence_journal" if kind == "evidence" else "decision_trace_journal"
    id_column = "evidence_id" if kind == "evidence" else "trace_id"
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as connection:
        connection.row_factory = sqlite3.Row
        checkpoint = (
            evidence_store_module.read_evidence_checkpoint(connection)
            if kind == "evidence"
            else trace_store_module.read_trace_checkpoint(connection)
        )
        rows = connection.execute(
            f"""
            SELECT sequence, {id_column}, payload, record_sha256,
                   previous_sha256, entry_sha256
            FROM {table} ORDER BY sequence
            """
        ).fetchall()
    records: list[tuple[int, str, dict[str, Any], str, str, str]] = []
    for row in rows:
        payload = json.loads(str(row["payload"]))
        if not isinstance(payload, dict):
            raise ValueError(f"{kind} SQLite payload must be a JSON object")
        records.append(
            (
                int(row["sequence"]),
                str(row[id_column]),
                cast(dict[str, Any], payload),
                str(row["record_sha256"]),
                str(row["previous_sha256"]),
                str(row["entry_sha256"]),
            )
        )
    return checkpoint, records


def _read_query_history(
    path: Path,
) -> tuple[list[tuple[int, str, dict[str, Any], str]], int]:
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as connection:
        connection.row_factory = sqlite3.Row
        rows = connection.execute(
            """
            SELECT sequence, question, evidence_id, evidence_sequence,
                   schema_fingerprint, planner_reference, created_at
            FROM query_history ORDER BY sequence
            """
        ).fetchall()
        try:
            sequence_row = connection.execute(
                "SELECT seq FROM sqlite_sequence WHERE name = 'query_history'"
            ).fetchone()
        except sqlite3.OperationalError:
            sequence_row = None
        next_sequence = (
            int(sequence_row["seq"])
            if sequence_row is not None
            else max((int(row["sequence"]) for row in rows), default=0)
        )
    records: list[tuple[int, str, dict[str, Any], str]] = []
    for row in rows:
        evidence_id = str(row["evidence_id"])
        payload: dict[str, Any] = {
            "question": str(row["question"]),
            "evidence_id": evidence_id,
            "evidence_sequence": int(row["evidence_sequence"]),
            "schema_fingerprint": str(row["schema_fingerprint"]),
            "planner_reference": str(row["planner_reference"]),
            "created_at": str(row["created_at"]),
        }
        records.append(
            (
                int(row["sequence"]),
                evidence_id,
                payload,
                canonical_payload(payload)[1],
            )
        )
    return records, next_sequence


def migrate_sqlite_journals_to_postgres(
    evidence_database: str | Path,
    trace_database: str | Path,
    query_history_database: str | Path,
    *,
    store: PostgresFencedStore,
    token: FencingToken,
    max_history_records: int | None = None,
) -> PostgresMigrationReport:
    """Verify immutable SQLite snapshots and atomically import one complete tenant set.

    Evidence and DecisionTrace inputs must be full, genesis-based journals.
    Restore rotated/non-genesis journal pairs through the verified paired-archive
    restore workflow before supplying their reconstructed full snapshots here.
    The input files are never modified or deleted. Verification runs on private
    copies of the source database and any committed WAL file.
    """
    if max_history_records is not None and max_history_records < 1:
        raise ValueError("max_history_records must be positive when configured")
    evidence_path, evidence_sha, evidence_bytes, evidence_identity = _snapshot_digest(
        evidence_database
    )
    trace_path, trace_sha, trace_bytes, trace_identity = _snapshot_digest(trace_database)
    history_path, history_sha, history_bytes, history_identity = _snapshot_digest(
        query_history_database
    )
    if len({evidence_path, trace_path, history_path}) != 3:
        raise ValueError("Evidence, DecisionTrace, and Query History snapshots must be distinct")

    with tempfile.TemporaryDirectory(prefix="d2d-postgres-migration-") as temporary_root:
        temporary = Path(temporary_root)
        evidence_copy = _copy_snapshot(evidence_path, temporary / "evidence.sqlite")
        trace_copy = _copy_snapshot(trace_path, temporary / "trace.sqlite")
        history_copy = _copy_snapshot(history_path, temporary / "query-history.sqlite")

        current_sources = (
            _snapshot_digest(evidence_path),
            _snapshot_digest(trace_path),
            _snapshot_digest(history_path),
        )
        expected_sources = (
            (evidence_sha, evidence_bytes, evidence_identity),
            (trace_sha, trace_bytes, trace_identity),
            (history_sha, history_bytes, history_identity),
        )
        for observed, expected in zip(current_sources, expected_sources, strict=True):
            if (observed[1], observed[2], observed[3]) != expected:
                raise RuntimeError("SQLite migration source changed while snapshots were copied")

        evidence_copy_digest = _snapshot_digest(evidence_copy)
        trace_copy_digest = _snapshot_digest(trace_copy)
        history_copy_digest = _snapshot_digest(history_copy)
        if (
            evidence_copy_digest[1:3] != (evidence_sha, evidence_bytes)
            or trace_copy_digest[1:3] != (trace_sha, trace_bytes)
            or history_copy_digest[1:3] != (history_sha, history_bytes)
        ):
            raise RuntimeError("private SQLite snapshot copy differs from the verified source")

        evidence_checkpoint, trace_checkpoint = load_verified_trusted_checkpoints(
            evidence_copy, trace_copy, None
        )
        if evidence_checkpoint != (0, GENESIS) or trace_checkpoint != (0, GENESIS):
            raise RuntimeError(
                "migration requires full genesis-based SQLite journals; restore the paired archive chain first"
            )

        from d2d.core.decision_trace_store import SQLiteDecisionTraceStore
        from d2d.core.evidence_store import SQLiteEvidenceStore

        sqlite_evidence_store = SQLiteEvidenceStore(
            evidence_copy, trusted_checkpoint=evidence_checkpoint
        )
        sqlite_trace_store = SQLiteDecisionTraceStore(
            trace_copy, trusted_checkpoint=trace_checkpoint
        )
        evidence_report = sqlite_evidence_store.verify()
        if not evidence_report.valid:
            raise ValueError(f"Evidence snapshot verification failed: {evidence_report.error}")
        trace_report = sqlite_trace_store.verify(evidence_store=sqlite_evidence_store)
        if not trace_report.valid:
            raise ValueError(f"DecisionTrace snapshot verification failed: {trace_report.error}")

        history_report = verify_history_database(history_copy)
        if not history_report.valid:
            raise ValueError(f"Query History snapshot verification failed: {history_report.error}")

        evidence_checkpoint, evidence_records = _read_journal(
            evidence_copy, kind="evidence"
        )
        trace_checkpoint, trace_records = _read_journal(
            trace_copy, kind="decision_trace"
        )
        history_records, history_next_sequence = _read_query_history(history_copy)
        if max_history_records is not None and len(history_records) > max_history_records:
            raise ValueError(
                "source Query History exceeds the configured PostgreSQL retention bound"
            )

        source_document: dict[str, Any] = {
            "evidence_sha256": evidence_sha,
            "evidence_bytes": evidence_bytes,
            "trace_sha256": trace_sha,
            "trace_bytes": trace_bytes,
            "query_history_sha256": history_sha,
            "query_history_bytes": history_bytes,
            "evidence_schema_version": evidence_store_module.SCHEMA_VERSION,
            "trace_schema_version": trace_store_module.SCHEMA_VERSION,
            "query_history_schema_version": QUERY_HISTORY_SCHEMA_VERSION,
            "evidence_checkpoint": {
                "sequence": evidence_checkpoint[0],
                "sha256": evidence_checkpoint[1],
            },
            "trace_checkpoint": {
                "sequence": trace_checkpoint[0],
                "sha256": trace_checkpoint[1],
            },
            "evidence_records": len(evidence_records),
            "trace_records": len(trace_records),
            "query_history_records": len(history_records),
            "query_history_next_sequence": history_next_sequence,
            "query_history_max_records": max_history_records,
        }
        source_sha256 = canonical_payload(source_document)[1]
        manifest: dict[str, Any] = {
            "format_version": 1,
            "source_sha256": source_sha256,
            "source": source_document,
            "destination_schema_version": 2,
            "tenant_id_sha256": hashlib.sha256(token.tenant_id.encode("utf-8")).hexdigest(),
        }
        imported = store.import_journal_bundle(
            token,
            source_sha256=source_sha256,
            manifest=manifest,
            evidence_checkpoint=evidence_checkpoint,
            evidence_records=evidence_records,
            trace_checkpoint=trace_checkpoint,
            trace_records=trace_records,
            query_history_records=history_records,
            query_history_next_sequence=history_next_sequence,
        )

        from d2d.storage.postgres_adapters import (
            PostgresDecisionTraceStore,
            PostgresEvidenceStore,
        )

        evidence_adapter = PostgresEvidenceStore(store, lambda: token)
        trace_adapter = PostgresDecisionTraceStore(store, lambda: token)
        evidence_verification = evidence_adapter.verify()
        if not evidence_verification.valid:
            raise RuntimeError(
                f"PostgreSQL Evidence verification failed after import: {evidence_verification.error}"
            )
        trace_verification = trace_adapter.verify(evidence_store=evidence_adapter)
        if not trace_verification.valid:
            raise RuntimeError(
                f"PostgreSQL DecisionTrace verification failed after import: {trace_verification.error}"
            )

        if imported:
            expected_evidence = [
                (sequence, record_id, dict(payload), record_hash, previous, entry)
                for sequence, record_id, payload, record_hash, previous, entry in evidence_records
            ]
            expected_traces = [
                (sequence, record_id, dict(payload), record_hash, previous, entry)
                for sequence, record_id, payload, record_hash, previous, entry in trace_records
            ]
            expected_history = [
                (sequence, evidence_id, dict(payload), record_hash)
                for sequence, evidence_id, payload, record_hash in history_records
            ]
            if store.list_journal_records(token, "evidence") != expected_evidence:
                raise RuntimeError("PostgreSQL Evidence destination differs from the verified source snapshot")
            if store.list_journal_records(token, "decision_trace") != expected_traces:
                raise RuntimeError("PostgreSQL DecisionTrace destination differs from the verified source snapshot")
            if store.list_records(token, "query_history") != expected_history:
                raise RuntimeError("PostgreSQL Query History destination differs from the verified source snapshot")
        else:
            for _, evidence_id, payload, record_hash in store.list_records(token, "query_history"):
                if canonical_payload(payload)[1] != record_hash:
                    raise RuntimeError(
                        f"PostgreSQL Query History record digest mismatch for {evidence_id}"
                    )

        return PostgresMigrationReport(
            source_sha256=source_sha256,
            imported=imported,
            evidence_records=len(evidence_records),
            trace_records=len(trace_records),
            query_history_records=len(history_records),
            evidence_checkpoint=evidence_checkpoint,
            trace_checkpoint=trace_checkpoint,
            manifest=manifest,
        )

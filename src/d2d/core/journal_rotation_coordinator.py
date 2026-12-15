"""Crash-recoverable paired journal rotation and startup trust loading."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import stat
import tempfile
from collections.abc import Callable, Sequence
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

from d2d.core.decision_trace import DecisionTrace
from d2d.core.decision_trace_store import SQLiteDecisionTraceStore, read_trace_checkpoint
from d2d.core.evidence import Evidence
from d2d.core.evidence_store import (
    SQLiteEvidenceStore,
    VerificationReport,
    read_evidence_checkpoint,
)
from d2d.core.journal_chain import GENESIS, create_archive_segment_manifest
from d2d.core.journal_quiescence import locked_journal_quiescence
from d2d.core.journal_restore import (
    PairedJournalRestoreReport,
    fsync_directory,
    fsync_file,
    rename_directory_no_replace,
    restore_paired_journals,
    write_genesis_segment_manifest,
)
from d2d.core.journal_rotation import RotationIntentLog, RotationIntentReport
from d2d.storage_quota import StorageQuotaExceededError, StorageReservation

StoreCheckpoint = tuple[int, str]
FaultInjector = Callable[[str], None] | None


@dataclass(frozen=True, slots=True)
class TrustedJournalCheckpoints:
    """Archive-authenticated checkpoints accepted for the active journal pair."""

    evidence: StoreCheckpoint
    trace: StoreCheckpoint
    evidence_manifest_sha256: str
    trace_manifest_sha256: str
    archive_report: PairedJournalRestoreReport | None


@dataclass(frozen=True, slots=True)
class PairedRotationReport:
    """Result of one completed or intentionally skipped paired rotation."""

    rotated: bool
    rotation_id: str | None
    phase: str
    evidence_checkpoint: StoreCheckpoint
    trace_checkpoint: StoreCheckpoint
    evidence_manifest_sha256: str
    trace_manifest_sha256: str
    published_directory: str | None
    next_action: str


class _ArchiveBackedEvidenceReader:
    """Resolve active evidence first, then immutable evidence restored from archives."""

    def __init__(
        self,
        active: SQLiteEvidenceStore,
        archived: SQLiteEvidenceStore,
    ) -> None:
        self.active = active
        self.archived = archived
        self._active_report = active.verify()
        self._archive_report = archived.verify()

    def verify(self) -> VerificationReport:
        if not self._active_report.valid:
            return self._active_report
        if not self._archive_report.valid:
            return VerificationReport(False, 0, "archived evidence chain is invalid")
        return self._active_report

    def get(self, evidence_id: str) -> Evidence | None:
        record = self.active.get(evidence_id)
        return record if record is not None else self.archived.get(evidence_id)

    def append(self, evidence: Evidence) -> int:
        return self.active.append(evidence)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _ensure_database(path_value: str | Path) -> Path:
    supplied = Path(path_value)
    if supplied.is_symlink() or not supplied.is_file():
        raise ValueError(f"journal database must be an existing regular file: {supplied}")
    return supplied.resolve(strict=True)


def _connect(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(path, timeout=10.0, isolation_level=None)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA busy_timeout = 10000")
    return connection


def _read_persisted_checkpoint(kind: str, path: Path) -> StoreCheckpoint:
    with closing(_connect(path)) as connection:
        return (
            read_evidence_checkpoint(connection)
            if kind == "evidence"
            else read_trace_checkpoint(connection)
        )


def _read_head(
    kind: str,
    path: Path,
    fallback: StoreCheckpoint,
) -> StoreCheckpoint:
    table = "evidence_journal" if kind == "evidence" else "decision_trace_journal"
    with closing(_connect(path)) as connection:
        row = connection.execute(
            f"SELECT sequence, entry_sha256 FROM {table} ORDER BY sequence DESC LIMIT 1"
        ).fetchone()
    if row is None:
        return fallback
    return int(row["sequence"]), str(row["entry_sha256"])


def _hash_at_sequence(kind: str, path: Path, sequence: int) -> str:
    if sequence == 0:
        return GENESIS
    table = "evidence_journal" if kind == "evidence" else "decision_trace_journal"
    with closing(_connect(path)) as connection:
        row = connection.execute(
            f"SELECT entry_sha256 FROM {table} WHERE sequence = ?",
            (sequence,),
        ).fetchone()
    if row is None:
        raise ValueError(f"{kind} active journal is missing archived sequence {sequence}")
    return str(row["entry_sha256"])


def _has_published_manifests(archive_root: Path) -> bool:
    return any(
        path.is_file()
        and not any(part.startswith(".") for part in path.relative_to(archive_root).parts)
        for path in archive_root.rglob("*.manifest.json")
    )


def _pending_intents(archive_root: Path) -> list[tuple[Path, Any]]:
    pending: list[tuple[Path, Any]] = []
    for intent_path in sorted(archive_root.glob("rotation-*/rotation-intent.jsonl")):
        report = RotationIntentLog.read(intent_path)
        if report.phase != "completed":
            pending.append((intent_path, report))
    return pending


def _load_archive_state(
    evidence_database: str | Path,
    trace_database: str | Path,
    archive_directory: str | Path | None,
) -> TrustedJournalCheckpoints:
    evidence_path = _ensure_database(evidence_database)
    trace_path = _ensure_database(trace_database)
    if evidence_path == trace_path or os.path.samefile(evidence_path, trace_path):
        raise ValueError("Evidence and DecisionTrace databases must be distinct")

    evidence_checkpoint = _read_persisted_checkpoint("evidence", evidence_path)
    trace_checkpoint = _read_persisted_checkpoint("trace", trace_path)

    archive_root: Path | None = None
    archive_report: PairedJournalRestoreReport | None = None
    evidence_manifest = GENESIS
    trace_manifest = GENESIS
    if archive_directory is not None:
        supplied_root = Path(archive_directory)
        if supplied_root.is_symlink():
            raise ValueError("journal archive root must not be a symlink")
        archive_root = supplied_root.resolve(strict=False)
        if archive_root.exists() and not archive_root.is_dir():
            raise ValueError("journal archive root must be a directory")
        if archive_root.exists():
            if os.name != "nt" and archive_root.stat().st_mode & 0o022:
                raise PermissionError("archive root must not be group/other writable")
            pending = _pending_intents(archive_root)
            if pending:
                raise RuntimeError(
                    "an interrupted journal rotation requires operator recovery before startup"
                )
            if _has_published_manifests(archive_root):
                with tempfile.TemporaryDirectory(prefix="d2d-paired-trust-") as temporary:
                    destination = Path(temporary) / "restored"
                    archive_report = restore_paired_journals(
                        archive_root,
                        archive_root,
                        destination,
                    )
                evidence_manifest = archive_report.evidence_manifest_sha256
                trace_manifest = archive_report.trace_manifest_sha256
        elif evidence_checkpoint[0] > 0 or trace_checkpoint[0] > 0:
            raise RuntimeError("non-genesis active checkpoints require a verified paired archive root")

    if archive_report is None:
        if evidence_checkpoint[0] > 0 or trace_checkpoint[0] > 0:
            raise RuntimeError("non-genesis active checkpoints require a verified paired archive chain")
    else:
        for kind, checkpoint, records, head in (
            (
                "evidence",
                evidence_checkpoint,
                archive_report.evidence_records_restored,
                archive_report.evidence_head_sha256,
            ),
            (
                "trace",
                trace_checkpoint,
                archive_report.trace_records_restored,
                archive_report.trace_head_sha256,
            ),
        ):
            if checkpoint[0] > 0:
                if checkpoint != (records, head):
                    raise RuntimeError(
                        f"{kind} active checkpoint does not match the independently verified archive head"
                    )
            else:
                active_head = _read_head(
                    kind,
                    evidence_path if kind == "evidence" else trace_path,
                    checkpoint,
                )
                if records > active_head[0]:
                    raise RuntimeError(f"{kind} active journal is behind its verified archive head")
                if _hash_at_sequence(
                    kind,
                    evidence_path if kind == "evidence" else trace_path,
                    records,
                ) != head:
                    raise RuntimeError(
                        f"{kind} active journal prefix does not match its verified archive chain"
                    )

    evidence_store = SQLiteEvidenceStore(
        evidence_path,
        trusted_checkpoint=evidence_checkpoint,
    )
    trace_store = SQLiteDecisionTraceStore(
        trace_path,
        trusted_checkpoint=trace_checkpoint,
    )
    evidence_verification = evidence_store.verify()
    if not evidence_verification.valid:
        raise RuntimeError(f"active Evidence journal verification failed: {evidence_verification.error}")

    if archive_root is not None and archive_report is not None:
        with tempfile.TemporaryDirectory(prefix="d2d-active-trace-trust-") as temporary:
            destination = Path(temporary) / "restored"
            restore_paired_journals(archive_root, archive_root, destination)
            archived_evidence = SQLiteEvidenceStore(destination / "evidence.sqlite")
            evidence_reader = _ArchiveBackedEvidenceReader(evidence_store, archived_evidence)
            trace_verification = trace_store.verify(evidence_store=evidence_reader)
    else:
        trace_verification = trace_store.verify(evidence_store=evidence_store)
    if not trace_verification.valid:
        raise RuntimeError(f"active DecisionTrace journal verification failed: {trace_verification.error}")

    return TrustedJournalCheckpoints(
        evidence=evidence_checkpoint,
        trace=trace_checkpoint,
        evidence_manifest_sha256=evidence_manifest,
        trace_manifest_sha256=trace_manifest,
        archive_report=archive_report,
    )


def load_verified_trusted_checkpoints(
    evidence_database: str | Path,
    trace_database: str | Path,
    archive_directory: str | Path | None,
) -> tuple[StoreCheckpoint, StoreCheckpoint]:
    """Load non-genesis trust only from a fully verified paired archive chain.

    Genesis databases remain self-verifying. A non-genesis checkpoint, a missing
    archive head, a mismatched archive head, or an unfinished rotation fails closed.
    """
    state = _load_archive_state(evidence_database, trace_database, archive_directory)
    return state.evidence, state.trace


def _checkpoint_database(kind: str, path: Path) -> str:
    store = SQLiteEvidenceStore(path) if kind == "evidence" else SQLiteDecisionTraceStore(path)
    with closing(_connect(path)) as checkpoint_connection:
        checkpoint = (
            read_evidence_checkpoint(checkpoint_connection)
            if kind == "evidence"
            else read_trace_checkpoint(checkpoint_connection)
        )
    if checkpoint == (0, GENESIS):
        store.initialize_checkpoint_metadata_unlocked()
    connection = sqlite3.connect(path, timeout=30.0, isolation_level=None)
    try:
        connection.execute("PRAGMA busy_timeout = 30000")
        mode = str(connection.execute("PRAGMA journal_mode").fetchone()[0]).lower()
        if mode not in {"delete", "wal"}:
            raise ValueError(f"unsupported SQLite journal mode for rotation: {mode}")
        if mode == "wal":
            result = connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            if result is None:
                raise RuntimeError("SQLite WAL checkpoint returned no status")
            busy, log_frames, checkpointed_frames = (int(value) for value in result)
            if busy != 0 or (log_frames >= 0 and checkpointed_frames != log_frames):
                raise RuntimeError("SQLite WAL checkpoint could not flush all committed frames")
    finally:
        connection.close()
    for suffix in ("-wal", "-shm"):
        if Path(f"{path}{suffix}").exists():
            raise RuntimeError("rotation requires closed SQLite WAL/SHM sidecars")
    fsync_file(path)
    return mode


def _set_empty_checkpoint(
    kind: str,
    path: Path,
    checkpoint: StoreCheckpoint,
    journal_mode: str,
) -> None:
    store_class = SQLiteEvidenceStore if kind == "evidence" else SQLiteDecisionTraceStore
    metadata_table = "journal_meta" if kind == "evidence" else "trace_store_meta"
    journal_table = "evidence_journal" if kind == "evidence" else "decision_trace_journal"
    store = store_class(path)
    store.initialize_checkpoint_metadata()
    with closing(_connect(path)) as connection:
        actual_mode = str(
            connection.execute(f"PRAGMA journal_mode={journal_mode.upper()}").fetchone()[0]
        ).lower()
        if actual_mode != journal_mode:
            raise RuntimeError(f"could not preserve SQLite journal mode {journal_mode}")
        connection.execute("BEGIN IMMEDIATE")
        try:
            count = int(connection.execute(f"SELECT COUNT(*) FROM {journal_table}").fetchone()[0])
            current = (
                read_evidence_checkpoint(connection)
                if kind == "evidence"
                else read_trace_checkpoint(connection)
            )
            if count != 0 or current != (0, GENESIS):
                raise RuntimeError("replacement journal must be a new empty genesis database")
            for key, value in (
                ("checkpoint_sequence", str(checkpoint[0])),
                ("checkpoint_sha256", checkpoint[1]),
            ):
                cursor = connection.execute(
                    f"UPDATE {metadata_table} SET value = ? WHERE key = ?",
                    (value, key),
                )
                if cursor.rowcount != 1:
                    raise RuntimeError("replacement checkpoint metadata is incomplete")
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        if journal_mode == "wal":
            result = connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            if result is None or int(result[0]) != 0:
                raise RuntimeError("replacement SQLite WAL checkpoint failed")

    for suffix in ("-wal", "-shm"):
        if Path(f"{path}{suffix}").exists():
            raise RuntimeError("replacement journal has unexpected WAL/SHM sidecars")
    if os.name != "nt":
        path.chmod(stat.S_IRUSR | stat.S_IWUSR)
    fsync_file(path)
    replacement_store = store_class(path, trusted_checkpoint=checkpoint)
    verification = replacement_store.verify()
    if not verification.valid:
        raise RuntimeError(f"replacement {kind} checkpoint verification failed: {verification.error}")


def _create_tail_snapshot(
    kind: str,
    source: Path,
    destination: Path,
    checkpoint: StoreCheckpoint,
    journal_mode: str,
) -> None:
    _set_empty_checkpoint(kind, destination, checkpoint, journal_mode)
    table = "evidence_journal" if kind == "evidence" else "decision_trace_journal"
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as connection:
        rows = connection.execute(
            f"SELECT payload FROM {table} WHERE sequence > ? ORDER BY sequence",
            (checkpoint[0],),
        ).fetchall()
    if kind == "evidence":
        store = SQLiteEvidenceStore(destination, trusted_checkpoint=checkpoint)
        for (payload,) in rows:
            store.append(Evidence.model_validate_json(str(payload)))
    else:
        store = SQLiteDecisionTraceStore(destination, trusted_checkpoint=checkpoint)
        for (payload,) in rows:
            store.append(DecisionTrace.model_validate_json(str(payload)))
    verification = store.verify()
    if not verification.valid:
        raise RuntimeError(f"reconstructed {kind} tail snapshot is invalid: {verification.error}")
    if _read_head(kind, source, checkpoint) != _read_head(kind, destination, checkpoint):
        raise RuntimeError(f"reconstructed {kind} tail snapshot changed the journal head")


def _snapshot_segment(
    kind: str,
    source: Path,
    destination: Path,
    active_checkpoint: StoreCheckpoint,
    base_checkpoint: StoreCheckpoint,
    journal_mode: str,
) -> None:
    store_class = SQLiteEvidenceStore if kind == "evidence" else SQLiteDecisionTraceStore
    if active_checkpoint == base_checkpoint:
        store = store_class(source, trusted_checkpoint=base_checkpoint)
        store.backup(destination)
    else:
        _create_tail_snapshot(
            kind,
            source,
            destination,
            base_checkpoint,
            journal_mode,
        )
    if os.name != "nt":
        destination.chmod(stat.S_IRUSR | stat.S_IWUSR)
    fsync_file(destination)


def _create_segments_and_replacements(
    prepared: dict[str, Any],
    *,
    rotation_id: str,
    created_at_utc: str,
    fault_injector: FaultInjector,
    storage_reservation: StorageReservation | None = None,
) -> Path:
    rotation_directory = Path(str(prepared["archive_directory"]))
    published_directory = rotation_directory / "segments"
    staging_directory = rotation_directory / ".segments-staging"
    if published_directory.exists():
        return published_directory
    if staging_directory.exists():
        if staging_directory.is_symlink() or not staging_directory.is_dir():
            raise RuntimeError("unexpected rotation staging path")
        shutil.rmtree(staging_directory)

    sources = {
        "evidence": Path(str(prepared["evidence_database"])),
        "trace": Path(str(prepared["trace_database"])),
    }
    if storage_reservation is not None:
        requested_bytes = (
            sources["evidence"].stat().st_size
            + sources["trace"].stat().st_size
            + (1 << 20)
        )
        storage_reservation.extend(requested_bytes)
    staging_directory.mkdir(mode=0o700)
    active_checkpoints = {
        "evidence": _read_persisted_checkpoint("evidence", sources["evidence"]),
        "trace": _read_persisted_checkpoint("trace", sources["trace"]),
    }
    base_checkpoints = {
        "evidence": (
            int(prepared["evidence_checkpoint_sequence"]),
            str(prepared["evidence_checkpoint_sha256"]),
        ),
        "trace": (
            int(prepared["trace_checkpoint_sequence"]),
            str(prepared["trace_checkpoint_sha256"]),
        ),
    }
    base_manifests = {
        "evidence": str(prepared["evidence_checkpoint_manifest_sha256"]),
        "trace": str(prepared["trace_checkpoint_manifest_sha256"]),
    }
    journal_modes = {
        "evidence": str(prepared["evidence_journal_mode"]),
        "trace": str(prepared["trace_journal_mode"]),
    }
    next_checkpoints: dict[str, StoreCheckpoint] = {}

    for kind in ("evidence", "trace"):
        source = sources[kind]
        base = base_checkpoints[kind]
        active_checkpoint = active_checkpoints[kind]
        head = _read_head(kind, source, base)
        if head[0] < base[0] or (head[0] == base[0] and head[1] != base[1]):
            raise RuntimeError(f"{kind} active head is behind or mismatched with its archive checkpoint")
        next_checkpoints[kind] = head

        needs_segment = head[0] > base[0]
        needs_empty_genesis = (
            head == (0, GENESIS) and base == (0, GENESIS) and base_manifests[kind] == GENESIS
        )
        if not needs_segment and not needs_empty_genesis:
            continue

        database_name = f"{kind}-segment.sqlite"
        database_path = staging_directory / database_name
        manifest_path = staging_directory / f"{kind}.manifest.json"
        _snapshot_segment(
            kind,
            source,
            database_path,
            active_checkpoint,
            base,
            journal_modes[kind],
        )
        if needs_segment:
            store_class = SQLiteEvidenceStore if kind == "evidence" else SQLiteDecisionTraceStore
            report = create_archive_segment_manifest(
                database_path,
                manifest_path,
                journal_kind="evidence" if kind == "evidence" else "decision_trace",
                schema_version=1,
                first_sequence=base[0] + 1,
                previous_sha256=base[1],
                previous_manifest_sha256=base_manifests[kind],
                verify_segment=lambda path, first, previous, cls=store_class, cp=base: cls(
                    path, trusted_checkpoint=cp
                ).verify_segment(start_sequence=first, previous_sha256=previous),
                rotation_id=rotation_id,
                created_at_utc=created_at_utc,
            )
            if not report:
                raise RuntimeError(f"{kind} segment manifest creation failed")
        else:
            write_genesis_segment_manifest(
                database_path,
                manifest_path,
                journal_kind="evidence" if kind == "evidence" else "decision_trace",
                schema_version=1,
            )
        fsync_file(manifest_path)

    for kind in ("evidence", "trace"):
        replacement_path = staging_directory / (
            "evidence-active.sqlite" if kind == "evidence" else "trace-active.sqlite"
        )
        _set_empty_checkpoint(
            kind,
            replacement_path,
            next_checkpoints[kind],
            journal_modes[kind],
        )

    for path in staging_directory.iterdir():
        if path.is_file():
            fsync_file(path)
    fsync_directory(staging_directory)
    if storage_reservation is not None:
        staged_bytes = sum(
            item.stat().st_size
            for item in staging_directory.iterdir()
            if item.is_file() and not item.is_symlink()
        )
        intent_path = rotation_directory / "rotation-intent.jsonl"
        intent_bytes = intent_path.stat().st_size
        # The intent log grows by a few bounded phase records after publication.
        try:
            storage_reservation.ensure_covers(
                staged_bytes + intent_bytes + (64 * 1024),
                "paired journal archive",
            )
        except StorageQuotaExceededError:
            shutil.rmtree(staging_directory)
            raise
    _inject(fault_injector, "after_snapshot")
    rename_directory_no_replace(staging_directory, published_directory)
    fsync_directory(rotation_directory)
    _inject(fault_injector, "after_segments_directory_published")
    return published_directory


def _inject(fault_injector: FaultInjector, point: str) -> None:
    if fault_injector is not None:
        fault_injector(point)


def _quiescence_context(
    acknowledgement_path: str | Path,
    evidence_path: Path,
    trace_path: Path,
    *,
    now: datetime | None,
    process_provider: Callable[[], Any] | None,
    acknowledgement_reader_sids: Sequence[str],
) -> Any:
    if process_provider is None:
        return locked_journal_quiescence(
            acknowledgement_path,
            evidence_path,
            trace_path,
            now=now,
            acknowledgement_reader_sids=acknowledgement_reader_sids,
        )
    return locked_journal_quiescence(
        acknowledgement_path,
        evidence_path,
        trace_path,
        now=now,
        process_provider=process_provider,
        acknowledgement_reader_sids=acknowledgement_reader_sids,
    )


def _published_payload(
    prepared: dict[str, Any],
    published_directory: Path,
    *,
    rotation_id: str,
    created_at_utc: str,
) -> dict[str, Any]:
    checkpoints: dict[str, StoreCheckpoint] = {}
    manifests: dict[str, str] = {}
    for kind, journal_kind in (
        ("evidence", "evidence"),
        ("trace", "decision_trace"),
    ):
        prior_checkpoint = (
            int(prepared[f"{kind}_checkpoint_sequence"]),
            str(prepared[f"{kind}_checkpoint_sha256"]),
        )
        prior_manifest = str(prepared[f"{kind}_checkpoint_manifest_sha256"])
        candidates: list[dict[str, Any]] = []
        for manifest_path in published_directory.glob("*.manifest.json"):
            if manifest_path.is_symlink() or not manifest_path.is_file():
                raise RuntimeError("published rotation manifest is not a regular file")
            document = json.loads(manifest_path.read_bytes())
            if not isinstance(document, dict):
                raise RuntimeError("published rotation manifest must be an object")
            manifest_document = cast(dict[str, Any], document)
            if manifest_document.get("journal_kind") == journal_kind:
                empty_genesis = (
                    manifest_document.get("first_sequence") == 1
                    and manifest_document.get("last_sequence") == 0
                    and manifest_document.get("records") == 0
                )
                if empty_genesis:
                    if (
                        manifest_document.get("format_version") != 2
                        or "rotation_id" in manifest_document
                        or "created_at_utc" in manifest_document
                    ):
                        raise RuntimeError("empty genesis manifest has unexpected rotation provenance")
                elif (
                    manifest_document.get("format_version") != 3
                    or manifest_document.get("rotation_id") != rotation_id
                    or manifest_document.get("created_at_utc") != created_at_utc
                ):
                    raise RuntimeError(
                        "published rotation manifest provenance does not match its durable intent"
                    )
                candidates.append(manifest_document)
        if len(candidates) > 1:
            raise RuntimeError(f"multiple new {kind} manifests in one paired rotation")
        if candidates:
            manifest = candidates[0]
            checkpoints[kind] = (
                int(manifest["last_sequence"]),
                str(manifest["last_entry_sha256"]),
            )
            manifests[kind] = str(manifest["manifest_sha256"])
        else:
            checkpoints[kind] = prior_checkpoint
            manifests[kind] = prior_manifest

    archive_root = Path(str(prepared["archive_directory"])).parent
    with tempfile.TemporaryDirectory(prefix="d2d-rotation-verify-") as temporary:
        verified = restore_paired_journals(
            archive_root,
            archive_root,
            Path(temporary) / "restored",
        )
    if (
        verified.evidence_records_restored != checkpoints["evidence"][0]
        or verified.evidence_head_sha256 != checkpoints["evidence"][1]
        or verified.evidence_manifest_sha256 != manifests["evidence"]
        or verified.trace_records_restored != checkpoints["trace"][0]
        or verified.trace_head_sha256 != checkpoints["trace"][1]
        or verified.trace_manifest_sha256 != manifests["trace"]
    ):
        raise RuntimeError("published paired archive heads do not match the rotation checkpoints")

    evidence_replacement = published_directory / "evidence-active.sqlite"
    trace_replacement = published_directory / "trace-active.sqlite"
    return {
        "published_directory": str(published_directory.resolve()),
        "evidence_manifest_sha256": manifests["evidence"],
        "trace_manifest_sha256": manifests["trace"],
        "evidence_next_checkpoint_sequence": checkpoints["evidence"][0],
        "evidence_next_checkpoint_sha256": checkpoints["evidence"][1],
        "trace_next_checkpoint_sequence": checkpoints["trace"][0],
        "trace_next_checkpoint_sha256": checkpoints["trace"][1],
        "evidence_replacement_path": str(evidence_replacement.resolve()),
        "trace_replacement_path": str(trace_replacement.resolve()),
        "evidence_replacement_sha256": _sha256_file(evidence_replacement),
        "trace_replacement_sha256": _sha256_file(trace_replacement),
    }


def _atomic_replace_active(
    replacement: Path,
    active: Path,
    *,
    rotation_id: str,
) -> None:
    if replacement.is_symlink() or not replacement.is_file():
        raise RuntimeError("published replacement journal is missing or unsafe")
    if active.is_symlink() or not active.is_file():
        raise RuntimeError("active journal is missing or unsafe")
    for suffix in ("-wal", "-shm"):
        if Path(f"{active}{suffix}").exists():
            raise RuntimeError("cannot replace an active journal with SQLite sidecars present")
    temporary = active.with_name(f".{active.name}.{rotation_id}.replace-tmp")
    if temporary.exists() or temporary.is_symlink():
        if temporary.is_dir():
            raise RuntimeError("unexpected directory at active journal replacement path")
        temporary.unlink()
    shutil.copyfile(replacement, temporary)
    if os.name != "nt":
        temporary.chmod(stat.S_IRUSR | stat.S_IWUSR)
    fsync_file(temporary)
    os.replace(temporary, active)
    fsync_file(active)
    fsync_directory(active.parent)
    for suffix in ("-wal", "-shm"):
        if Path(f"{active}{suffix}").exists():
            raise RuntimeError("SQLite sidecars appeared during atomic journal replacement")


def _resume_intent_unlocked(
    intent_path: Path,
    *,
    fault_injector: FaultInjector = None,
    storage_reservation: StorageReservation | None = None,
) -> RotationIntentReport:
    report = RotationIntentLog.read(intent_path)
    prepared = report.prepared_payload
    published_directory = Path(str(prepared["archive_directory"])) / "segments"
    if storage_reservation is not None and published_directory.exists():
        # A published segment set is already included in measured usage; reserve
        # only bounded growth of the durable intent log during completion.
        storage_reservation.extend(64 * 1024)
    if report.phase == "prepared":
        if not published_directory.exists():
            _create_segments_and_replacements(
                prepared,
                rotation_id=report.rotation_id,
                created_at_utc=report.created_at_utc,
                fault_injector=fault_injector,
                storage_reservation=storage_reservation,
            )
        payload = _published_payload(
            prepared,
            published_directory,
            rotation_id=report.rotation_id,
            created_at_utc=report.created_at_utc,
        )
        report = RotationIntentLog.append(intent_path, "segments_published", payload)
        _inject(fault_injector, "after_segments_published")

    while report.next_action != "done":
        prepared = report.prepared_payload
        published = report.published_payload
        if published is None:
            raise RuntimeError("rotation intent is missing a required durable phase")
        rotation_id = report.rotation_id
        if report.next_action == "replace_evidence":
            _atomic_replace_active(
                Path(str(published["evidence_replacement_path"])),
                Path(str(prepared["evidence_database"])),
                rotation_id=rotation_id,
            )
            _inject(fault_injector, "after_evidence_replaced")
            report = RotationIntentLog.append(
                intent_path,
                "evidence_replaced",
                {"evidence_active_sha256": str(published["evidence_replacement_sha256"])},
            )
        elif report.next_action == "record_evidence_replaced":
            report = RotationIntentLog.append(
                intent_path,
                "evidence_replaced",
                {"evidence_active_sha256": str(published["evidence_replacement_sha256"])},
            )
        elif report.next_action == "replace_trace":
            _atomic_replace_active(
                Path(str(published["trace_replacement_path"])),
                Path(str(prepared["trace_database"])),
                rotation_id=rotation_id,
            )
            _inject(fault_injector, "after_trace_replaced")
            report = RotationIntentLog.append(
                intent_path,
                "trace_replaced",
                {"trace_active_sha256": str(published["trace_replacement_sha256"])},
            )
        elif report.next_action == "record_trace_replaced":
            report = RotationIntentLog.append(
                intent_path,
                "trace_replaced",
                {"trace_active_sha256": str(published["trace_replacement_sha256"])},
            )
        elif report.next_action == "complete":
            report = RotationIntentLog.append(
                intent_path,
                "completed",
                {
                    "evidence_active_sha256": str(published["evidence_replacement_sha256"]),
                    "trace_active_sha256": str(published["trace_replacement_sha256"]),
                },
            )
            _inject(fault_injector, "after_completed")
        else:
            raise RuntimeError(f"unsupported rotation recovery action: {report.next_action}")

    return report


def _rotation_report(report: RotationIntentReport) -> PairedRotationReport:
    prepared = report.prepared_payload
    published = report.published_payload
    if published is None:
        return PairedRotationReport(
            rotated=False,
            rotation_id=report.rotation_id,
            phase=report.phase,
            evidence_checkpoint=(
                int(prepared["evidence_checkpoint_sequence"]),
                str(prepared["evidence_checkpoint_sha256"]),
            ),
            trace_checkpoint=(
                int(prepared["trace_checkpoint_sequence"]),
                str(prepared["trace_checkpoint_sha256"]),
            ),
            evidence_manifest_sha256=str(prepared["evidence_checkpoint_manifest_sha256"]),
            trace_manifest_sha256=str(prepared["trace_checkpoint_manifest_sha256"]),
            published_directory=None,
            next_action=report.next_action,
        )
    return PairedRotationReport(
        rotated=True,
        rotation_id=report.rotation_id,
        phase=report.phase,
        evidence_checkpoint=(
            int(published["evidence_next_checkpoint_sequence"]),
            str(published["evidence_next_checkpoint_sha256"]),
        ),
        trace_checkpoint=(
            int(published["trace_next_checkpoint_sequence"]),
            str(published["trace_next_checkpoint_sha256"]),
        ),
        evidence_manifest_sha256=str(published["evidence_manifest_sha256"]),
        trace_manifest_sha256=str(published["trace_manifest_sha256"]),
        published_directory=str(published["published_directory"]),
        next_action=report.next_action,
    )


def _archive_root(path_value: str | Path) -> Path:
    supplied = Path(path_value)
    if supplied.is_symlink():
        raise ValueError("journal archive root must not be a symlink")
    root = supplied.resolve(strict=False)
    if root.exists() and not root.is_dir():
        raise ValueError("journal archive root must be a directory")
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    if os.name != "nt":
        mode = stat.S_IMODE(root.stat().st_mode)
        if mode & 0o022:
            raise PermissionError("journal archive root must not be group/other writable")
    return root


def rotate_paired_journals(
    evidence_database: str | Path,
    trace_database: str | Path,
    archive_directory: str | Path,
    acknowledgement_path: str | Path,
    *,
    now: datetime | None = None,
    process_provider: Callable[[], Any] | None = None,
    acknowledgement_reader_sids: Sequence[str] = (),
    fault_injector: FaultInjector = None,
    storage_reservation: StorageReservation | None = None,
) -> PairedRotationReport:
    """Snapshot, publish, and atomically replace both active journals under quiescence."""
    evidence_path = _ensure_database(evidence_database)
    trace_path = _ensure_database(trace_database)
    archive_root = _archive_root(archive_directory)
    if evidence_path == trace_path or os.path.samefile(evidence_path, trace_path):
        raise ValueError("Evidence and DecisionTrace databases must be distinct")

    with _quiescence_context(
        acknowledgement_path,
        evidence_path,
        trace_path,
        now=now,
        process_provider=process_provider,
        acknowledgement_reader_sids=acknowledgement_reader_sids,
    ):
        if _pending_intents(archive_root):
            raise RuntimeError("recover the existing interrupted rotation before starting another")
        evidence_mode = _checkpoint_database("evidence", evidence_path)
        trace_mode = _checkpoint_database("trace", trace_path)
        state = _load_archive_state(evidence_path, trace_path, archive_root)
        evidence_persisted = state.evidence
        trace_persisted = state.trace
        archive_report = state.archive_report

        if archive_report is None:
            evidence_base = (0, GENESIS)
            trace_base = (0, GENESIS)
            evidence_manifest = GENESIS
            trace_manifest = GENESIS
        else:
            evidence_base = (
                archive_report.evidence_records_restored,
                archive_report.evidence_head_sha256,
            )
            trace_base = (
                archive_report.trace_records_restored,
                archive_report.trace_head_sha256,
            )
            evidence_manifest = archive_report.evidence_manifest_sha256
            trace_manifest = archive_report.trace_manifest_sha256

        evidence_head = _read_head("evidence", evidence_path, evidence_base)
        trace_head = _read_head("trace", trace_path, trace_base)
        if evidence_head[0] < evidence_base[0] or trace_head[0] < trace_base[0]:
            raise RuntimeError("active journal is behind its verified archive checkpoint")
        if evidence_head[0] == evidence_base[0] and evidence_head[1] != evidence_base[1]:
            raise RuntimeError("active Evidence head conflicts with archive checkpoint")
        if trace_head[0] == trace_base[0] and trace_head[1] != trace_base[1]:
            raise RuntimeError("active DecisionTrace head conflicts with archive checkpoint")

        needs_rotation = (
            evidence_persisted != evidence_base
            or trace_persisted != trace_base
            or evidence_head != evidence_base
            or trace_head != trace_base
        )
        if not needs_rotation:
            return PairedRotationReport(
                rotated=False,
                rotation_id=None,
                phase="no_changes",
                evidence_checkpoint=evidence_base,
                trace_checkpoint=trace_base,
                evidence_manifest_sha256=evidence_manifest,
                trace_manifest_sha256=trace_manifest,
                published_directory=None,
                next_action="done",
            )

        rotation_id = uuid4().hex
        rotation_directory = archive_root / f"rotation-{rotation_id}"
        rotation_directory.mkdir(mode=0o700)
        prepared = {
            "evidence_database": str(evidence_path),
            "trace_database": str(trace_path),
            "archive_directory": str(rotation_directory.resolve()),
            "evidence_checkpoint_sequence": evidence_base[0],
            "evidence_checkpoint_sha256": evidence_base[1],
            "evidence_checkpoint_manifest_sha256": evidence_manifest,
            "evidence_journal_mode": evidence_mode,
            "trace_checkpoint_sequence": trace_base[0],
            "trace_checkpoint_sha256": trace_base[1],
            "trace_checkpoint_manifest_sha256": trace_manifest,
            "trace_journal_mode": trace_mode,
            "evidence_source_database_sha256": _sha256_file(evidence_path),
            "trace_source_database_sha256": _sha256_file(trace_path),
        }
        intent_path = rotation_directory / "rotation-intent.jsonl"
        RotationIntentLog.create(
            intent_path,
            prepared=prepared,
            rotation_id=rotation_id,
            now=now,
        )
        _inject(fault_injector, "after_prepared")
        try:
            report = _resume_intent_unlocked(
                intent_path,
                fault_injector=fault_injector,
                storage_reservation=storage_reservation,
            )
        except StorageQuotaExceededError:
            shutil.rmtree(rotation_directory)
            fsync_directory(archive_root)
            raise
        _load_archive_state(evidence_path, trace_path, archive_root)
        return _rotation_report(report)


def recover_paired_journal_rotations(
    evidence_database: str | Path,
    trace_database: str | Path,
    archive_directory: str | Path,
    acknowledgement_path: str | Path,
    *,
    now: datetime | None = None,
    process_provider: Callable[[], Any] | None = None,
    acknowledgement_reader_sids: Sequence[str] = (),
    fault_injector: FaultInjector = None,
    storage_reservation: StorageReservation | None = None,
) -> tuple[PairedRotationReport, ...]:
    """Idempotently finish every pending rotation after operator-confirmed quiescence."""
    evidence_path = _ensure_database(evidence_database)
    trace_path = _ensure_database(trace_database)
    archive_root = _archive_root(archive_directory)
    completed: list[PairedRotationReport] = []
    with _quiescence_context(
        acknowledgement_path,
        evidence_path,
        trace_path,
        now=now,
        process_provider=process_provider,
        acknowledgement_reader_sids=acknowledgement_reader_sids,
    ):
        pending = _pending_intents(archive_root)
        if len(pending) > 1:
            raise RuntimeError("multiple incomplete rotations found; refusing ambiguous recovery")
        for intent_path, report in pending:
            prepared = report.prepared_payload
            if (
                Path(str(prepared["evidence_database"])).resolve() != evidence_path
                or Path(str(prepared["trace_database"])).resolve() != trace_path
            ):
                raise RuntimeError("pending rotation belongs to a different active journal pair")
            resumed = _resume_intent_unlocked(
                intent_path,
                fault_injector=fault_injector,
                storage_reservation=storage_reservation,
            )
            _load_archive_state(evidence_path, trace_path, archive_root)
            completed.append(_rotation_report(resumed))
    return tuple(completed)

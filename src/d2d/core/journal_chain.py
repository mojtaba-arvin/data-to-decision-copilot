"""Offline verification of ordered, checkpoint-linked journal archive segments.

The verifier delegates record-level validation to the journal store. It owns
manifest integrity, artifact integrity, ordering, and cross-segment links.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import tempfile
from collections.abc import Callable, Sequence
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal, Protocol, cast
from uuid import uuid4

JournalKind = Literal["evidence", "decision_trace"]
GENESIS = "0" * 64
_TABLES = {
    "evidence": ("evidence_journal", "journal_meta"),
    "decision_trace": ("decision_trace_journal", "trace_store_meta"),
}
_SEGMENT_FIELDS_V2 = {
    "format_version", "journal_kind", "database_file", "schema_version",
    "segment_id", "first_sequence", "last_sequence", "records",
    "first_previous_sha256", "first_entry_sha256", "last_entry_sha256",
    "previous_manifest_sha256", "database_bytes", "database_sha256",
    "manifest_sha256",
}
_SEGMENT_FIELDS_V3 = _SEGMENT_FIELDS_V2 | {"rotation_id", "created_at_utc"}
_ROTATION_ID = re.compile(r"[0-9a-f]{32}\Z")


class SegmentVerification(Protocol):
    @property
    def valid(self) -> bool: ...

    @property
    def records_checked(self) -> int: ...


@dataclass(frozen=True, slots=True)
class ArchiveChainRestoreReport:
    """Result of reconstructing a full journal from verified archive segments."""

    destination: str
    segments_checked: int
    records_restored: int
    last_sequence: int
    head_sha256: str
    manifest_sha256: str | None
    earliest_recoverable_sequence: int = 1
    retained_prefix: bool = False
    anchor_id: str | None = None
    anchor_generation: int | None = None


@dataclass(frozen=True, slots=True)
class ArchiveSegmentMetadata:
    """Immutable identity and optional rotation provenance for one verified segment."""

    segment_id: str
    journal_kind: JournalKind
    first_sequence: int
    last_sequence: int
    manifest_sha256: str
    rotation_id: str | None = None
    created_at_utc: str | None = None


@dataclass(frozen=True, slots=True)
class ArchiveChainReport:
    """Result of verifying an ordered set of immutable archive segments."""

    valid: bool
    segments_checked: int
    records_checked: int
    last_sequence: int
    head_sha256: str
    manifest_sha256: str | None = None
    error: str | None = None
    earliest_recoverable_sequence: int = 1
    retained_prefix: bool = False
    anchor_id: str | None = None
    anchor_generation: int | None = None
    segment_metadata: tuple[ArchiveSegmentMetadata, ...] = ()


def _canonical(value: Any) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def create_archive_segment_manifest(
    database_path: str | Path,
    manifest_path: str | Path,
    *,
    journal_kind: JournalKind,
    schema_version: int,
    first_sequence: int,
    previous_sha256: str,
    previous_manifest_sha256: str,
    verify_segment: Callable[[Path, int, str], SegmentVerification],
    rotation_id: str | None = None,
    created_at_utc: str | None = None,
) -> str:
    """Create an immutable v2 legacy or v3 rotation-linked segment manifest.

    The caller must create the database with SQLite's online backup API while
    holding the journal writer lock. This function validates the explicit
    predecessor checkpoint and every record before publishing a canonical,
    no-overwrite manifest. It never mutates the snapshot or active journal.
    """
    supplied_database = Path(database_path)
    supplied_manifest = Path(manifest_path)
    if supplied_database.is_symlink() or not supplied_database.is_file():
        raise ValueError("segment database must be an existing regular, non-symlink file")
    database = supplied_database.resolve(strict=True)
    if supplied_manifest.is_symlink():
        raise FileExistsError("segment manifest destination must not be a symlink")
    manifest = supplied_manifest.resolve(strict=False)
    if manifest.exists():
        raise FileExistsError(f"segment manifest already exists: {manifest}")
    if database == manifest:
        raise ValueError("segment manifest destination must differ from its database")
    if journal_kind not in _TABLES:
        raise ValueError("unsupported journal kind")
    if schema_version < 1:
        raise ValueError("schema_version must be positive")
    if isinstance(first_sequence, bool) or first_sequence < 1:
        raise ValueError("first_sequence must be a positive integer")
    predecessor = _digest(previous_sha256, "previous entry hash")
    previous_manifest = _digest(previous_manifest_sha256, "previous manifest digest")
    if (rotation_id is None) != (created_at_utc is None):
        raise ValueError("rotation_id and created_at_utc must be supplied together")
    if rotation_id is not None:
        if not isinstance(rotation_id, str) or not _ROTATION_ID.fullmatch(rotation_id):
            raise ValueError("rotation_id must be 32 lowercase hexadecimal characters")
        created_at_utc = _rotation_timestamp(created_at_utc)

    table_name, meta_table = _TABLES[journal_kind]
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as connection:
        metadata = {
            str(key): str(value)
            for key, value in connection.execute(
                f"SELECT key, value FROM {meta_table} WHERE key IN "
                "('schema_version', 'checkpoint_schema_version', "
                "'checkpoint_sequence', 'checkpoint_sha256')"
            ).fetchall()
        }
        count, first, last = connection.execute(
            f"SELECT COUNT(*), MIN(sequence), MAX(sequence) FROM {table_name}"
        ).fetchone()
        first_row = connection.execute(
            f"SELECT previous_sha256, entry_sha256 FROM {table_name} "
            "ORDER BY sequence ASC LIMIT 1"
        ).fetchone()
        last_row = connection.execute(
            f"SELECT entry_sha256 FROM {table_name} ORDER BY sequence DESC LIMIT 1"
        ).fetchone()

    if metadata.get("schema_version") != str(schema_version):
        raise ValueError("segment database schema metadata mismatch")
    checkpoint_keys = {
        "checkpoint_schema_version", "checkpoint_sequence", "checkpoint_sha256"
    }
    present = checkpoint_keys.intersection(metadata)
    if present != checkpoint_keys or metadata["checkpoint_schema_version"] != "1":
        raise ValueError("segment has incomplete or unsupported checkpoint metadata")
    try:
        checkpoint_sequence = int(metadata["checkpoint_sequence"])
    except ValueError as exc:
        raise ValueError("segment checkpoint sequence is invalid") from exc
    checkpoint_hash = _digest(metadata["checkpoint_sha256"], "checkpoint hash")
    if checkpoint_sequence != first_sequence - 1 or checkpoint_hash != predecessor:
        raise ValueError("segment checkpoint does not match supplied predecessor")

    records = int(count)
    if records < 1 or first is None or last is None:
        raise ValueError("non-genesis archive segments must contain at least one record")
    first_value, last_value = int(first), int(last)
    if first_value != first_sequence or last_value - first_value + 1 != records:
        raise ValueError("segment database sequence range is not contiguous")
    if first_row is None or str(first_row[0]) != predecessor or last_row is None:
        raise ValueError("segment database boundary checkpoint mismatch")
    first_entry = _digest(first_row[1], "first entry hash")
    last_entry = _digest(last_row[0], "last entry hash")

    snapshot_bytes = database.stat().st_size
    snapshot_digest = _sha256_file(database)
    report = verify_segment(database, first_sequence, predecessor)
    if not report.valid or report.records_checked != records:
        raise ValueError("segment database failed independent record verification")
    if (
        database.stat().st_size != snapshot_bytes
        or _sha256_file(database) != snapshot_digest
    ):
        raise ValueError("segment database changed during manifest verification")

    payload: dict[str, Any] = {
        "format_version": 3 if rotation_id is not None else 2,
        "journal_kind": journal_kind,
        "database_file": database.name,
        "schema_version": schema_version,
        "segment_id": f"{journal_kind}-{uuid4().hex}",
        "first_sequence": first_value,
        "last_sequence": last_value,
        "records": records,
        "first_previous_sha256": predecessor,
        "first_entry_sha256": first_entry,
        "last_entry_sha256": last_entry,
        "previous_manifest_sha256": previous_manifest,
        "database_bytes": snapshot_bytes,
        "database_sha256": snapshot_digest,
    }
    if rotation_id is not None:
        payload["rotation_id"] = rotation_id
        payload["created_at_utc"] = created_at_utc
    document = {
        **payload,
        "manifest_sha256": hashlib.sha256(_canonical(payload)).hexdigest(),
    }
    manifest.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{manifest.name}.", suffix=".manifest-tmp", dir=manifest.parent
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(_canonical(document) + b"\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temporary, manifest)
        temporary.unlink()
        if os.name != "nt":
            directory_fd = os.open(
                manifest.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
            )
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
    finally:
        temporary.unlink(missing_ok=True)
    return str(document["manifest_sha256"])


def _rotation_timestamp(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError("segment creation timestamp is missing")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("segment creation timestamp is invalid") from exc
    if parsed.tzinfo is None or parsed.utcoffset() != timedelta(0):
        raise ValueError("segment creation timestamp must use UTC")
    normalized = parsed.astimezone(UTC).isoformat().replace("+00:00", "Z")
    if value != normalized:
        raise ValueError("segment creation timestamp must be canonical UTC")
    return normalized


def _digest(value: object, field: str) -> str:
    if (
        not isinstance(value, str)
        or len(value) != 64
        or any(character not in "0123456789abcdef" for character in value)
    ):
        raise ValueError(f"invalid {field}")
    return value


def verify_archive_chain(
    segments: Sequence[tuple[str | Path, str | Path]],
    *,
    journal_kind: JournalKind,
    schema_version: int,
    verify_segment: Callable[[Path, int, str], SegmentVerification],
    start_sequence: int = 1,
    start_previous_sha256: str = GENESIS,
    start_manifest_sha256: str = GENESIS,
    expected_first_segment_id: str | None = None,
    anchor_id: str | None = None,
    anchor_generation: int | None = None,
) -> ArchiveChainReport:
    """Verify manifests, SQLite bytes, record ranges, and cross-segment continuity.

    Segments must be supplied oldest first. The callback must validate every
    record using the declared first sequence and predecessor hash. A genesis-only
    journal verifier is not sufficient.
    """
    try:
        if not segments:
            raise ValueError("archive chain must contain at least one segment")
        if journal_kind not in ("evidence", "decision_trace"):
            raise ValueError("unsupported journal kind")
        if schema_version < 1:
            raise ValueError("schema_version must be positive")

        if isinstance(start_sequence, bool) or start_sequence < 1:
            raise ValueError('start_sequence must be a positive integer')
        expected_sequence = start_sequence
        expected_previous = _digest(start_previous_sha256, 'starting predecessor hash')
        expected_manifest = _digest(start_manifest_sha256, 'starting manifest digest')
        if start_sequence == 1 and (expected_previous != GENESIS or expected_manifest != GENESIS):
            raise ValueError('genesis verification must start from genesis hashes')
        if anchor_generation is not None and (isinstance(anchor_generation, bool) or anchor_generation < 1):
            raise ValueError('anchor generation must be positive')
        total_records = 0
        seen_ids: set[str] = set()
        segment_metadata: list[ArchiveSegmentMetadata] = []
        final_manifest: str | None = None

        for index, (database_value, manifest_value) in enumerate(segments, start=1):
            database = Path(database_value).resolve()
            manifest_path = Path(manifest_value).resolve()
            if not database.is_file() or not manifest_path.is_file():
                raise ValueError(f"segment {index}: database and manifest must exist")
            raw = manifest_path.read_bytes()
            parsed = json.loads(raw)
            if not isinstance(parsed, dict):
                raise ValueError(f"segment {index}: manifest must be an object")
            document = cast(dict[str, Any], parsed)
            format_version = document.get("format_version")
            if (
                not isinstance(format_version, int)
                or isinstance(format_version, bool)
                or format_version not in {2, 3}
            ):
                raise ValueError(f"segment {index}: unsupported manifest format version")
            expected_fields = _SEGMENT_FIELDS_V3 if format_version == 3 else _SEGMENT_FIELDS_V2
            if set(document) != expected_fields:
                raise ValueError(
                    f"segment {index}: manifest fields do not match format version {format_version}"
                )
            if raw.rstrip(b"\n") != _canonical(document):
                raise ValueError(f"segment {index}: manifest is not canonical JSON")
            if document["journal_kind"] != journal_kind:
                raise ValueError(f"segment {index}: journal kind mismatch")
            if document["database_file"] != database.name:
                raise ValueError(f"segment {index}: database filename mismatch")
            if document["schema_version"] != schema_version:
                raise ValueError(f"segment {index}: schema version mismatch")

            rotation_id: str | None = None
            created_at: str | None = None
            if format_version == 3:
                candidate_rotation_id = document["rotation_id"]
                if not isinstance(candidate_rotation_id, str) or not _ROTATION_ID.fullmatch(candidate_rotation_id):
                    raise ValueError(f"segment {index}: invalid rotation ID")
                rotation_id = candidate_rotation_id
                created_at = _rotation_timestamp(document["created_at_utc"])

            segment_id = document["segment_id"]
            if not isinstance(segment_id, str) or not segment_id.strip() or segment_id in seen_ids:
                raise ValueError(f"segment {index}: missing or duplicate segment ID")
            seen_ids.add(segment_id)
            if index == 1 and expected_first_segment_id is not None and segment_id != expected_first_segment_id:
                raise ValueError('first retained segment ID does not match trusted anchor')

            first, last, records = (
                document["first_sequence"], document["last_sequence"], document["records"]
            )
            if (
                not isinstance(first, int) or isinstance(first, bool)
                or not isinstance(last, int) or isinstance(last, bool)
                or not isinstance(records, int) or isinstance(records, bool)
            ):
                raise ValueError(f"segment {index}: invalid sequence range")
            empty_genesis = first == 1 and last == 0 and records == 0
            nonempty_range = (
                first >= 1 and last >= first and records == last - first + 1
            )
            if not empty_genesis and not nonempty_range:
                raise ValueError(f"segment {index}: invalid sequence range")

            first_previous = _digest(document["first_previous_sha256"], "first predecessor hash")
            first_entry = _digest(document["first_entry_sha256"], "first entry hash")
            last_entry = _digest(document["last_entry_sha256"], "last entry hash")
            previous_manifest = _digest(
                document["previous_manifest_sha256"], "previous manifest digest"
            )
            claimed_manifest = _digest(document["manifest_sha256"], "manifest digest")
            payload = {key: value for key, value in document.items() if key != "manifest_sha256"}
            actual_manifest = hashlib.sha256(_canonical(payload)).hexdigest()
            if claimed_manifest != actual_manifest:
                raise ValueError(f"segment {index}: manifest digest mismatch")

            if empty_genesis:
                if (
                    index != 1
                    or start_sequence != 1
                    or first_previous != GENESIS
                    or first_entry != GENESIS
                    or last_entry != GENESIS
                ):
                    raise ValueError("an empty genesis segment must be first and unique")
            else:
                if first != expected_sequence:
                    raise ValueError(
                        f"segment {index}: sequence gap, overlap, or reordered segment"
                    )
                if first_previous != expected_previous:
                    raise ValueError(f"segment {index}: cross-segment entry hash mismatch")
            if previous_manifest != expected_manifest:
                raise ValueError(f"segment {index}: previous manifest link mismatch")
            database_bytes = document["database_bytes"]
            if (
                not isinstance(database_bytes, int)
                or isinstance(database_bytes, bool)
                or database_bytes < 1
                or database_bytes != database.stat().st_size
            ):
                raise ValueError(f"segment {index}: database size mismatch")
            database_digest = _digest(document["database_sha256"], "database digest")
            if database_digest != _sha256_file(database):
                raise ValueError(f"segment {index}: database digest mismatch")

            report = verify_segment(database, first, first_previous)
            if not report.valid:
                raise ValueError(f"segment {index}: journal segment verification failed")
            if report.records_checked != records:
                raise ValueError(f"segment {index}: verifier record count mismatch")

            table = "evidence_journal" if journal_kind == "evidence" else "decision_trace_journal"
            with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as connection:
                bounds = connection.execute(
                    f"SELECT MIN(sequence), MAX(sequence), "
                    f"MIN(CASE WHEN sequence = ? THEN entry_sha256 END), "
                    f"MIN(CASE WHEN sequence = ? THEN entry_sha256 END) FROM {table}",
                    (first, last),
                ).fetchone()
            if empty_genesis:
                if (
                    bounds is None
                    or bounds[0] is not None
                    or bounds[1] is not None
                    or first_entry != GENESIS
                    or last_entry != GENESIS
                ):
                    raise ValueError(f"segment {index}: empty database bounds mismatch")
            else:
                if bounds is None or bounds[0] != first or bounds[1] != last:
                    raise ValueError(f"segment {index}: database sequence bounds mismatch")
                if bounds[2] != first_entry or bounds[3] != last_entry:
                    raise ValueError(f"segment {index}: database boundary hash mismatch")
            _verify_segment_checkpoint(
                database,
                journal_kind=journal_kind,
                schema_version=schema_version,
                first_sequence=first,
                previous_sha256=first_previous,
            )

            total_records += records
            expected_sequence = last + 1
            expected_previous = last_entry
            expected_manifest = claimed_manifest
            final_manifest = claimed_manifest
            segment_metadata.append(
                ArchiveSegmentMetadata(
                    segment_id=segment_id,
                    journal_kind=journal_kind,
                    first_sequence=first,
                    last_sequence=last,
                    manifest_sha256=claimed_manifest,
                    rotation_id=rotation_id,
                    created_at_utc=created_at,
                )
            )

        return ArchiveChainReport(
            valid=True, segments_checked=len(segments), records_checked=total_records,
            last_sequence=expected_sequence - 1, head_sha256=expected_previous,
            manifest_sha256=final_manifest,
            earliest_recoverable_sequence=start_sequence,
            retained_prefix=start_sequence > 1,
            anchor_id=anchor_id,
            anchor_generation=anchor_generation,
            segment_metadata=tuple(segment_metadata),
        )
    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError, sqlite3.Error) as exc:
        return ArchiveChainReport(
            valid=False, segments_checked=0, records_checked=0, last_sequence=0,
            head_sha256=GENESIS, error=str(exc),
            earliest_recoverable_sequence=start_sequence if not isinstance(start_sequence, bool) and start_sequence > 0 else 1,
            retained_prefix=start_sequence > 1 and not isinstance(start_sequence, bool),
            anchor_id=anchor_id,
            anchor_generation=anchor_generation,
        )


def _verify_segment_checkpoint(
    database: Path,
    *,
    journal_kind: JournalKind,
    schema_version: int,
    first_sequence: int,
    previous_sha256: str,
) -> None:
    """Require persisted checkpoint metadata to match the manifest boundary."""
    _, meta_table = _TABLES[journal_kind]
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as connection:
        rows = connection.execute(
            f"SELECT key, value FROM {meta_table} WHERE key IN "
            "('schema_version', 'checkpoint_schema_version', "
            "'checkpoint_sequence', 'checkpoint_sha256')"
        ).fetchall()
    metadata = {str(key): str(value) for key, value in rows}
    if metadata.get("schema_version") != str(schema_version):
        raise ValueError("segment database schema metadata mismatch")
    checkpoint_keys = {
        "checkpoint_schema_version", "checkpoint_sequence", "checkpoint_sha256",
    }
    present = checkpoint_keys.intersection(metadata)
    if not present:
        checkpoint_sequence, checkpoint_hash = 0, GENESIS
    elif present != checkpoint_keys or metadata["checkpoint_schema_version"] != "1":
        raise ValueError("segment has incomplete or unsupported checkpoint metadata")
    else:
        try:
            checkpoint_sequence = int(metadata["checkpoint_sequence"])
        except ValueError as exc:
            raise ValueError("segment checkpoint sequence is invalid") from exc
        checkpoint_hash = _digest(metadata["checkpoint_sha256"], "checkpoint hash")
    if checkpoint_sequence != first_sequence - 1 or checkpoint_hash != previous_sha256:
        raise ValueError("segment checkpoint does not match manifest predecessor")


def restore_archive_chain(
    segments: Sequence[tuple[str | Path, str | Path]],
    destination: str | Path,
    *,
    journal_kind: JournalKind,
    schema_version: int,
    verify_segment: Callable[[Path, int, str], SegmentVerification],
    start_sequence: int = 1,
    start_previous_sha256: str = GENESIS,
    start_manifest_sha256: str = GENESIS,
    expected_first_segment_id: str | None = None,
    anchor_id: str | None = None,
    anchor_generation: int | None = None,
) -> ArchiveChainRestoreReport:
    """Reconstruct a complete genesis-to-head journal at a new destination.

    Later segment records are appended to a staged copy of the first segment.
    Historical hashes and checkpoint metadata are preserved, and the complete
    reconstructed journal is verified before atomic no-overwrite publication.
    """
    target = Path(destination).resolve()
    source_paths = {
        Path(artifact).resolve()
        for segment in segments
        for artifact in segment
    }
    if target in source_paths:
        raise ValueError("restore destination must differ from every archive artifact")
    if target.exists():
        raise FileExistsError(f"restore destination already exists: {target}")

    chain_report = verify_archive_chain(
        segments,
        journal_kind=journal_kind,
        schema_version=schema_version,
        verify_segment=verify_segment,
        start_sequence=start_sequence,
        start_previous_sha256=start_previous_sha256,
        start_manifest_sha256=start_manifest_sha256,
        expected_first_segment_id=expected_first_segment_id,
        anchor_id=anchor_id,
        anchor_generation=anchor_generation,
    )
    if not chain_report.valid:
        raise ValueError(f"cannot restore an invalid archive chain: {chain_report.error}")

    table_name, _ = _TABLES[journal_kind]
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix=".d2d-chain-restore-", dir=target.parent
    ) as stage_directory:
        staged = Path(stage_directory) / target.name
        first_database = Path(segments[0][0]).resolve()
        source_uri = first_database.as_uri() + "?mode=ro"
        with (
            closing(sqlite3.connect(source_uri, uri=True)) as source,
            closing(sqlite3.connect(staged)) as backup,
        ):
            source.backup(backup)

        with closing(sqlite3.connect(staged, uri=True)) as restored:
            for index, (database_value, _) in enumerate(segments[1:], start=2):
                archive_uri = Path(database_value).resolve().as_uri() + "?mode=ro"
                restored.execute(
                    "ATTACH DATABASE ? AS archive_segment", (archive_uri,)
                )
                try:
                    main_columns = restored.execute(
                        f"PRAGMA main.table_info({table_name})"
                    ).fetchall()
                    archive_columns = restored.execute(
                        f"PRAGMA archive_segment.table_info({table_name})"
                    ).fetchall()

                    def signature(
                        rows: list[tuple[Any, ...]],
                    ) -> tuple[tuple[str, str, int, int], ...]:
                        return tuple(
                            (str(row[1]), str(row[2]), int(row[3]), int(row[5]))
                            for row in rows
                        )

                    if not main_columns or signature(main_columns) != signature(archive_columns):
                        raise ValueError(
                            f"segment {index}: journal table schema differs from first segment"
                        )
                    restored.execute("BEGIN IMMEDIATE")
                    restored.execute(
                        f"INSERT INTO main.{table_name} "
                        f"SELECT * FROM archive_segment.{table_name}"
                    )
                    restored.commit()
                except BaseException:
                    restored.rollback()
                    raise
                finally:
                    restored.execute("DETACH DATABASE archive_segment")

            count, first, last, head = restored.execute(
                f"SELECT COUNT(*), MIN(sequence), MAX(sequence), "
                f"(SELECT entry_sha256 FROM {table_name} ORDER BY sequence DESC LIMIT 1) "
                f"FROM {table_name}"
            ).fetchone()
            if chain_report.records_checked == 0:
                if (
                    int(count) != 0
                    or first is not None
                    or last is not None
                    or head is not None
                    or chain_report.head_sha256 != GENESIS
                ):
                    raise ValueError(
                        "reconstructed empty journal bounds do not match archive chain"
                    )
            elif (
                int(count) != chain_report.records_checked
                or first != start_sequence
                or last != chain_report.last_sequence
                or str(head) != chain_report.head_sha256
            ):
                raise ValueError(
                    "reconstructed journal bounds or head do not match archive chain"
                )

        restored_report = verify_segment(staged, start_sequence, start_previous_sha256)
        if (
            not restored_report.valid
            or restored_report.records_checked != chain_report.records_checked
        ):
            raise ValueError("reconstructed full journal failed independent verification")

        final_chain_report = verify_archive_chain(
            segments,
            journal_kind=journal_kind,
            schema_version=schema_version,
            verify_segment=verify_segment,
            start_sequence=start_sequence,
            start_previous_sha256=start_previous_sha256,
            start_manifest_sha256=start_manifest_sha256,
            expected_first_segment_id=expected_first_segment_id,
            anchor_id=anchor_id,
            anchor_generation=anchor_generation,
        )
        if (
            not final_chain_report.valid
            or final_chain_report.head_sha256 != chain_report.head_sha256
            or final_chain_report.records_checked != chain_report.records_checked
            or final_chain_report.manifest_sha256 != chain_report.manifest_sha256
        ):
            raise ValueError("archive chain changed during restore")

        with staged.open("r+b") as stream:
            os.fsync(stream.fileno())
        if os.name == "nt":
            import ctypes

            win_dll = ctypes.WinDLL
            win_error = ctypes.WinError
            get_last_error = ctypes.get_last_error
            kernel32 = win_dll("kernel32", use_last_error=True)
            move_file_ex = kernel32.MoveFileExW
            move_file_ex.argtypes = [
                ctypes.c_wchar_p,
                ctypes.c_wchar_p,
                ctypes.c_uint32,
            ]
            move_file_ex.restype = ctypes.c_int
            if not move_file_ex(str(staged), str(target), 0x00000008):
                raise win_error(get_last_error())
        else:
            os.link(staged, target)
            directory_fd = os.open(
                target.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
            )
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)

    return ArchiveChainRestoreReport(
        destination=str(target),
        segments_checked=chain_report.segments_checked,
        records_restored=chain_report.records_checked,
        last_sequence=chain_report.last_sequence,
        head_sha256=chain_report.head_sha256,
        manifest_sha256=chain_report.manifest_sha256,
        earliest_recoverable_sequence=chain_report.earliest_recoverable_sequence,
        retained_prefix=chain_report.retained_prefix,
        anchor_id=chain_report.anchor_id,
        anchor_generation=chain_report.anchor_generation,
    )

from __future__ import annotations

import hashlib
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from d2d.core.journal_rotation import GENESIS, RotationIntentLog


def _prepared(directory: Path) -> tuple[Path, dict[str, Any]]:
    archive = directory / "archive"
    archive.mkdir()
    evidence = directory / "evidence.sqlite"
    traces = directory / "traces.sqlite"
    evidence.touch()
    traces.touch()
    intent = archive / "rotation-intent.jsonl"
    payload: dict[str, Any] = {
        "evidence_database": str(evidence.resolve()),
        "trace_database": str(traces.resolve()),
        "archive_directory": str(archive.resolve()),
        "evidence_checkpoint_sequence": 0,
        "evidence_checkpoint_sha256": GENESIS,
        "evidence_checkpoint_manifest_sha256": GENESIS,
        "evidence_journal_mode": "delete",
        "trace_checkpoint_sequence": 0,
        "trace_checkpoint_sha256": GENESIS,
        "trace_checkpoint_manifest_sha256": GENESIS,
        "trace_journal_mode": "delete",
        "evidence_source_database_sha256": hashlib.sha256(evidence.read_bytes()).hexdigest(),
        "trace_source_database_sha256": hashlib.sha256(traces.read_bytes()).hexdigest(),
    }
    return intent, payload


def _published(directory: Path) -> dict[str, Any]:
    published = directory / "archive" / "segment-000001"
    published.mkdir()
    evidence_replacement = published / "evidence-active.sqlite"
    trace_replacement = published / "trace-active.sqlite"
    evidence_replacement.write_bytes(b"empty active Evidence database")
    trace_replacement.write_bytes(b"empty active DecisionTrace database")
    for kind, sequence, entry_hash, manifest_hash in (
        ("evidence", 12, "3" * 64, "1" * 64),
        ("decision_trace", 7, "4" * 64, "2" * 64),
    ):
        document = {
            "journal_kind": kind,
            "manifest_sha256": manifest_hash,
            "previous_manifest_sha256": GENESIS,
            "first_sequence": 1,
            "last_sequence": sequence,
            "first_previous_sha256": GENESIS,
            "last_entry_sha256": entry_hash,
            "records": sequence,
        }
        (published / f"{kind}.manifest.json").write_text(
            json.dumps(document, sort_keys=True, separators=(",", ":")) + "\n",
            encoding="utf-8",
        )
    return {
        "published_directory": str(published.resolve()),
        "evidence_manifest_sha256": "1" * 64,
        "trace_manifest_sha256": "2" * 64,
        "evidence_next_checkpoint_sequence": 12,
        "evidence_next_checkpoint_sha256": "3" * 64,
        "trace_next_checkpoint_sequence": 7,
        "trace_next_checkpoint_sha256": "4" * 64,
        "evidence_replacement_path": str(evidence_replacement.resolve()),
        "trace_replacement_path": str(trace_replacement.resolve()),
        "evidence_replacement_sha256": hashlib.sha256(
            evidence_replacement.read_bytes()
        ).hexdigest(),
        "trace_replacement_sha256": hashlib.sha256(trace_replacement.read_bytes()).hexdigest(),
    }


def test_rotation_intent_records_ordered_durable_phases_and_recovery_action(
    tmp_path: Path,
) -> None:
    intent, prepared = _prepared(tmp_path)
    now = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)

    report = RotationIntentLog.create(
        intent, prepared=prepared, rotation_id="a" * 32, now=now
    )
    assert report.phase == "prepared"
    assert report.sequence == 1
    assert report.next_action == "publish_segments"

    segments = _published(tmp_path)
    report = RotationIntentLog.append(intent, "segments_published", segments, now=now)
    assert report.phase == "segments_published"
    assert report.sequence == 2
    assert report.next_action == "replace_evidence"

    # Repeating the same acknowledged transition is idempotent.
    repeated = RotationIntentLog.append(intent, "segments_published", segments, now=now)
    assert repeated.sequence == report.sequence
    assert repeated.event_sha256 == report.event_sha256

    with pytest.raises(ValueError, match="not yet the published replacement"):
        RotationIntentLog.append(
            intent,
            "evidence_replaced",
            {"evidence_active_sha256": segments["evidence_replacement_sha256"]},
            now=now,
        )

    evidence_active = Path(prepared["evidence_database"])
    evidence_replacement = Path(segments["evidence_replacement_path"])
    evidence_active.write_bytes(evidence_replacement.read_bytes())
    recovered_evidence = RotationIntentLog.read(intent)
    assert recovered_evidence.next_action == "record_evidence_replaced"
    assert recovered_evidence.prepared_payload == prepared
    assert recovered_evidence.published_payload == segments

    report = RotationIntentLog.append(
        intent,
        "evidence_replaced",
        {"evidence_active_sha256": segments["evidence_replacement_sha256"]},
        now=now,
    )
    assert report.next_action == "replace_trace"
    with pytest.raises(ValueError, match="not yet the published replacement"):
        RotationIntentLog.append(
            intent,
            "trace_replaced",
            {"trace_active_sha256": segments["trace_replacement_sha256"]},
            now=now,
        )
    trace_active = Path(prepared["trace_database"])
    trace_replacement = Path(segments["trace_replacement_path"])
    trace_active.write_bytes(trace_replacement.read_bytes())
    assert RotationIntentLog.read(intent).next_action == "record_trace_replaced"
    report = RotationIntentLog.append(
        intent,
        "trace_replaced",
        {"trace_active_sha256": segments["trace_replacement_sha256"]},
        now=now,
    )
    assert report.next_action == "complete"
    report = RotationIntentLog.append(
        intent,
        "completed",
        {
            "evidence_active_sha256": segments["evidence_replacement_sha256"],
            "trace_active_sha256": segments["trace_replacement_sha256"],
        },
        now=now,
    )

    assert report.phase == "completed"
    assert report.sequence == 5
    assert report.next_action == "done"
    assert RotationIntentLog.read(intent) == report

    # Later application writes may change active files; a completed ledger stays readable.
    evidence_active.write_bytes(evidence_active.read_bytes() + b"next journal entry")
    trace_active.write_bytes(trace_active.read_bytes() + b"next trace entry")
    assert RotationIntentLog.read(intent).phase == "completed"


def test_rotation_intent_rejects_skipped_or_conflicting_transitions(
    tmp_path: Path,
) -> None:
    intent, prepared = _prepared(tmp_path)
    RotationIntentLog.create(intent, prepared=prepared, rotation_id="b" * 32)

    with pytest.raises(ValueError, match="transition is invalid"):
        RotationIntentLog.append(
            intent, "evidence_replaced", {"evidence_database_sha256": "5" * 64}
        )

    segments = _published(tmp_path)
    RotationIntentLog.append(intent, "segments_published", segments)
    conflicting = dict(segments)
    conflicting["evidence_manifest_sha256"] = "9" * 64
    with pytest.raises(ValueError, match="different data"):
        RotationIntentLog.append(intent, "segments_published", conflicting)


def test_rotation_intent_rejects_tampering_and_incomplete_final_event(
    tmp_path: Path,
) -> None:
    intent, prepared = _prepared(tmp_path)
    RotationIntentLog.create(intent, prepared=prepared, rotation_id="c" * 32)

    event = json.loads(intent.read_text(encoding="utf-8").splitlines()[0])
    event["payload"]["evidence_checkpoint_sequence"] = 1
    intent.write_text(
        json.dumps(event, sort_keys=True, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="event digest mismatch"):
        RotationIntentLog.read(intent)

    second_directory = tmp_path / "second"
    second_directory.mkdir()
    intent, prepared = _prepared(second_directory)
    RotationIntentLog.create(intent, prepared=prepared, rotation_id="d" * 32)
    with intent.open("ab") as stream:
        stream.write(b'{"partial":')
    with pytest.raises(ValueError, match="incomplete final event"):
        RotationIntentLog.read(intent)


def test_rotation_intent_requires_distinct_journals_and_genesis_hashes(
    tmp_path: Path,
) -> None:
    intent, prepared = _prepared(tmp_path)
    invalid = dict(prepared)
    invalid["trace_database"] = invalid["evidence_database"]
    with pytest.raises(ValueError, match="must be distinct"):
        RotationIntentLog.create(intent, prepared=invalid)

    invalid = dict(prepared)
    invalid["evidence_checkpoint_sha256"] = "1" * 64
    with pytest.raises(ValueError, match="genesis Evidence checkpoint"):
        RotationIntentLog.create(intent, prepared=invalid)


def test_rotation_intent_requires_published_segments_inside_archive(
    tmp_path: Path,
) -> None:
    intent, prepared = _prepared(tmp_path)
    RotationIntentLog.create(intent, prepared=prepared)
    outside = tmp_path / "outside-segment"
    outside.mkdir()
    payload = _published(tmp_path)
    original_published = Path(payload["published_directory"])
    for manifest_path in original_published.glob("*.manifest.json"):
        (outside / manifest_path.name).write_bytes(manifest_path.read_bytes())
    evidence_replacement = outside / "evidence-active.sqlite"
    trace_replacement = outside / "trace-active.sqlite"
    evidence_replacement.write_bytes(b"empty active Evidence database")
    trace_replacement.write_bytes(b"empty active DecisionTrace database")
    payload["published_directory"] = str(outside.resolve())
    payload["evidence_replacement_path"] = str(evidence_replacement.resolve())
    payload["trace_replacement_path"] = str(trace_replacement.resolve())
    payload["evidence_replacement_sha256"] = hashlib.sha256(
        evidence_replacement.read_bytes()
    ).hexdigest()
    payload["trace_replacement_sha256"] = hashlib.sha256(
        trace_replacement.read_bytes()
    ).hexdigest()

    with pytest.raises(ValueError, match="inside the archive directory"):
        RotationIntentLog.append(intent, "segments_published", payload)


def test_rotation_intent_is_no_overwrite_and_requires_utc_clock(
    tmp_path: Path,
) -> None:
    intent, prepared = _prepared(tmp_path)
    RotationIntentLog.create(intent, prepared=prepared)

    with pytest.raises(FileExistsError, match="already exists"):
        RotationIntentLog.create(intent, prepared=prepared)

    other_intent = intent.with_name("naive-clock.jsonl")
    with pytest.raises(ValueError, match="timezone-aware UTC"):
        RotationIntentLog.create(
            other_intent,
            prepared=prepared,
            now=datetime(2026, 12, 1, 8, 0),
        )



def test_rotation_intent_rejects_hardlinked_journal_paths(tmp_path: Path) -> None:
    intent, prepared = _prepared(tmp_path)
    evidence = Path(prepared["evidence_database"])
    hardlink = tmp_path / "trace-hardlink.sqlite"
    try:
        os.link(evidence, hardlink)
    except OSError as exc:
        pytest.skip(f"filesystem does not support hard links: {exc}")

    invalid = dict(prepared)
    invalid["trace_database"] = str(hardlink.resolve())
    with pytest.raises(ValueError, match="must be distinct"):
        RotationIntentLog.create(intent, prepared=invalid)



def test_rotation_intent_rejects_pending_wal_and_source_digest_mismatch(
    tmp_path: Path,
) -> None:
    intent, prepared = _prepared(tmp_path)
    wal = Path(f"{prepared['evidence_database']}-wal")
    wal.write_bytes(b"pending WAL data")
    with pytest.raises(ValueError, match="no SQLite WAL/SHM sidecars"):
        RotationIntentLog.create(intent, prepared=prepared)

    wal.unlink()
    invalid = dict(prepared)
    invalid["evidence_source_database_sha256"] = "9" * 64
    with pytest.raises(ValueError, match="does not match the active file"):
        RotationIntentLog.create(intent, prepared=invalid)



def test_rotation_intent_rejects_replacement_digest_mismatch(tmp_path: Path) -> None:
    intent, prepared = _prepared(tmp_path)
    RotationIntentLog.create(intent, prepared=prepared)
    segments = _published(tmp_path)
    segments["evidence_replacement_sha256"] = "9" * 64

    with pytest.raises(ValueError, match="replacement database digest mismatch"):
        RotationIntentLog.append(intent, "segments_published", segments)


def test_rotation_intent_rejects_unexpected_active_database_during_recovery(
    tmp_path: Path,
) -> None:
    intent, prepared = _prepared(tmp_path)
    RotationIntentLog.create(intent, prepared=prepared)
    segments = _published(tmp_path)
    RotationIntentLog.append(intent, "segments_published", segments)

    evidence_active = Path(prepared["evidence_database"])
    original = evidence_active.read_bytes()
    evidence_active.write_bytes(b"unexpected third state")

    with pytest.raises(ValueError, match="matches neither source nor published replacement"):
        RotationIntentLog.read(intent)

    evidence_active.write_bytes(original)
    assert RotationIntentLog.read(intent).next_action == "replace_evidence"

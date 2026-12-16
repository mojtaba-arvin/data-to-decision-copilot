from __future__ import annotations

import hashlib
import json
import os
import shutil
import socket
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from d2d.core.archive_copy_verification import verify_anchor_aware_archive_copies
from d2d.core.archive_signatures import ArchiveTrustStore, TrustedArchiveKey
from d2d.core.contracts import Confidence, Decision, DecisionClaim
from d2d.core.decision_trace import create_decision_trace
from d2d.core.decision_trace_store import SQLiteDecisionTraceStore
from d2d.core.evidence import create_execution_evidence
from d2d.core.evidence_store import SQLiteEvidenceStore
from d2d.core.journal_quiescence import canonical_json
from d2d.core.journal_restore import backup_paired_journals
from d2d.core.journal_rotation_coordinator import (
    load_verified_trusted_checkpoints,
    rotate_paired_journals,
)
from d2d.core.retention_anchors import RetentionAnchor, sign_retention_anchor
from d2d.core.sql_executor import QueryResult


class _TestProvider:
    def sign(self, key_id: str, message: bytes) -> bytes:
        return hashlib.sha512(key_id.encode("utf-8") + message).digest()

    def verify(self, public_key_pem: str, message: bytes, signature: bytes) -> bool:
        del public_key_pem
        return signature == hashlib.sha512(b"anchor-key" + message).digest()


def _trust_store() -> ArchiveTrustStore:
    return ArchiveTrustStore(
        generation=1,
        previous_sha256=None,
        keys=(
            TrustedArchiveKey(
                key_id="anchor-key",
                public_key_pem="-----BEGIN PUBLIC KEY-----\\nTEST\\n-----END PUBLIC KEY-----",
                status="active",
                created_at_utc="2026-12-01T00:00:00Z",
            ),
        ),
    )


def _maintenance_ack(
    path: Path,
    *,
    evidence: Path,
    trace: Path,
    now: datetime,
) -> None:
    document: dict[str, object] = {
        "format_version": 1,
        "host_id": socket.gethostname(),
        "operator": "retention-test@example.invalid",
        "maintenance_ticket": "CHG-ROTATION-001",
        "issued_at_utc": (now - timedelta(minutes=1)).isoformat().replace("+00:00", "Z"),
        "expires_at_utc": (now + timedelta(hours=2)).isoformat().replace("+00:00", "Z"),
        "evidence_database": str(evidence.resolve()),
        "trace_database": str(trace.resolve()),
        "known_d2d_writers_stopped": True,
        "external_sqlite_writers_stopped": True,
        "automatic_restart_disabled": True,
    }
    path.write_bytes(canonical_json(document) + b"\\n")
    if os.name != "nt":
        path.chmod(0o600)


def _append_evidence(
    path: Path,
    *,
    checkpoint: tuple[int, str] | None,
    ordinal: int,
) -> None:
    store = SQLiteEvidenceStore(path, trusted_checkpoint=checkpoint)
    evidence = create_execution_evidence(
        sql="SELECT 7 AS value",
        dialect="duckdb",
        result=QueryResult(
            columns=("value",),
            rows=((7,),),
            captured_rows=1,
            output_bytes=8,
            truncated=False,
        ),
        source_id="warehouse",
        schema_fingerprint="a" * 64,
        execution_ms=1.0,
        data_version=f"snapshot-{ordinal}",
    )
    store.append(evidence)
    assert store.verify().valid


def _append_trace(
    evidence_path: Path,
    trace_path: Path,
    *,
    evidence_checkpoint: tuple[int, str] | None,
    trace_checkpoint: tuple[int, str] | None,
    ordinal: int,
) -> None:
    evidence_store = SQLiteEvidenceStore(
        evidence_path,
        trusted_checkpoint=evidence_checkpoint,
    )
    connection = sqlite3.connect(evidence_path)
    try:
        row = connection.execute(
            "SELECT evidence_id FROM evidence_journal ORDER BY sequence DESC LIMIT 1"
        ).fetchone()
    finally:
        connection.close()
    assert row is not None
    evidence_id = str(row[0])
    decision = Decision(
        action=f"Review replenishment {ordinal}",
        rationale="Observed stock is below the configured threshold.",
        evidence_ids=(evidence_id,),
        confidence=Confidence.MEDIUM,
    )
    claim = DecisionClaim(
        claim_id=f"claim-stock-{ordinal}",
        statement="Observed stock is below the configured threshold.",
        evidence_ids=(evidence_id,),
    )
    trace = create_decision_trace(
        question="Which items need replenishment review?",
        decision=decision,
        claims=(claim,),
        planner_version="planner-1.2.0",
        policy_version="inventory-policy-3",
        evidence_store=evidence_store,
    )
    SQLiteDecisionTraceStore(
        trace_path,
        trusted_checkpoint=trace_checkpoint,
    ).append(trace)


def _two_rotation_archive(root: Path) -> tuple[Path, dict[str, list[dict[str, Any]]]]:
    root.mkdir(parents=True)
    evidence = root / "evidence.sqlite"
    trace = root / "trace.sqlite"
    SQLiteEvidenceStore(evidence)
    SQLiteDecisionTraceStore(trace)
    archive = root / "archive"
    backup_paired_journals(evidence, trace, archive)

    acknowledgement = root / "maintenance-ack.json"
    base = datetime(2027, 1, 1, 1, 0, tzinfo=UTC)
    for ordinal in (1, 2):
        evidence_checkpoint, trace_checkpoint = load_verified_trusted_checkpoints(
            evidence,
            trace,
            archive,
        )
        _append_evidence(
            evidence,
            checkpoint=evidence_checkpoint,
            ordinal=ordinal,
        )
        _append_trace(
            evidence,
            trace,
            evidence_checkpoint=evidence_checkpoint,
            trace_checkpoint=trace_checkpoint,
            ordinal=ordinal,
        )
        rotation_time = base + timedelta(minutes=ordinal)
        _maintenance_ack(
            acknowledgement,
            evidence=evidence,
            trace=trace,
            now=rotation_time,
        )
        rotate_paired_journals(
            evidence,
            trace,
            archive,
            acknowledgement,
            now=rotation_time,
            process_provider=lambda: [],
        )

    manifests: dict[str, list[dict[str, Any]]] = {
        "evidence": [],
        "decision_trace": [],
    }
    for path in archive.rglob("*.manifest.json"):
        document = json.loads(path.read_text(encoding="utf-8"))
        kind = document.get("journal_kind")
        if kind in manifests:
            manifests[kind].append(document)
    for values in manifests.values():
        values.sort(key=lambda item: (item["first_sequence"], item["last_sequence"]))
    evidence_rotations = [item for item in manifests["evidence"] if item.get("rotation_id")]
    trace_rotations = [item for item in manifests["decision_trace"] if item.get("rotation_id")]
    assert len(evidence_rotations) == len(trace_rotations) == 2
    assert [item["rotation_id"] for item in evidence_rotations] == [
        item["rotation_id"] for item in trace_rotations
    ]
    paired = {
        "evidence": evidence_rotations,
        "decision_trace": trace_rotations,
    }
    return archive, paired


def _anchor_document(
    *,
    generation: int,
    pair_id: str,
    evidence: dict[str, Any],
    trace: dict[str, Any],
    previous_anchor_sha256: str | None,
    last_pruned_evidence: tuple[int, str, str],
    last_pruned_trace: tuple[int, str, str],
    verified_at_utc: str,
) -> dict[str, Any]:
    return {
        "format_version": 1,
        "anchor_id": f"anchor-generation-{generation}",
        "generation": generation,
        "previous_anchor_sha256": previous_anchor_sha256,
        "pair_id": pair_id,
        "verified_at_utc": verified_at_utc,
        "verification_evidence_sha256": "c" * 64,
        "verifier_version": "data-to-decision-copilot/0.1.0",
        "surviving_copies": [
            {
                "copy_id": "secondary",
                "failure_domain": "rack-b",
                "verification_evidence_sha256": "d" * 64,
            },
            {
                "copy_id": "tertiary",
                "failure_domain": "rack-c",
                "verification_evidence_sha256": "e" * 64,
            },
        ],
        "journals": {
            "evidence": {
                "last_pruned_sequence": last_pruned_evidence[0],
                "last_pruned_entry_sha256": last_pruned_evidence[1],
                "last_pruned_manifest_sha256": last_pruned_evidence[2],
                "first_retained_segment_id": evidence["segment_id"],
                "first_retained_first_sequence": evidence["first_sequence"],
                "first_retained_last_sequence": evidence["last_sequence"],
                "first_previous_sha256": evidence["first_previous_sha256"],
                "previous_manifest_sha256": evidence["previous_manifest_sha256"],
            },
            "decision_trace": {
                "last_pruned_sequence": last_pruned_trace[0],
                "last_pruned_entry_sha256": last_pruned_trace[1],
                "last_pruned_manifest_sha256": last_pruned_trace[2],
                "first_retained_segment_id": trace["segment_id"],
                "first_retained_first_sequence": trace["first_sequence"],
                "first_retained_last_sequence": trace["last_sequence"],
                "first_previous_sha256": trace["first_previous_sha256"],
                "previous_manifest_sha256": trace["previous_manifest_sha256"],
            },
        },
    }


def _write_anchor_chain(
    trust_directory: Path,
    paired: dict[str, list[dict[str, Any]]],
) -> bytes:
    trust_directory.mkdir(mode=0o700)
    provider = _TestProvider()
    trust_store = _trust_store()
    evidence_first, evidence_second = paired["evidence"]
    trace_first, trace_second = paired["decision_trace"]

    first = sign_retention_anchor(
        RetentionAnchor(
            _anchor_document(
                generation=1,
                pair_id=evidence_first["rotation_id"],
                evidence=evidence_first,
                trace=trace_first,
                previous_anchor_sha256=None,
                last_pruned_evidence=(
                    evidence_first["first_sequence"] - 1,
                    evidence_first["first_previous_sha256"],
                    evidence_first["previous_manifest_sha256"],
                ),
                last_pruned_trace=(
                    trace_first["first_sequence"] - 1,
                    trace_first["first_previous_sha256"],
                    trace_first["previous_manifest_sha256"],
                ),
                verified_at_utc="2027-01-01T02:00:00Z",
            )
        ),
        key_id="anchor-key",
        trust_store=trust_store,
        provider=provider,
        now=datetime(2027, 1, 1, 2, 0, tzinfo=UTC),
    )
    first_sha256 = hashlib.sha256(first.to_bytes()).hexdigest()
    first_path = trust_directory / f"anchor-1-{first_sha256}.json"
    first_path.write_bytes(first.to_bytes())
    if os.name != "nt":
        first_path.chmod(0o600)

    second = sign_retention_anchor(
        RetentionAnchor(
            _anchor_document(
                generation=2,
                pair_id=evidence_second["rotation_id"],
                evidence=evidence_second,
                trace=trace_second,
                previous_anchor_sha256=first_sha256,
                last_pruned_evidence=(
                    evidence_first["last_sequence"],
                    evidence_first["last_entry_sha256"],
                    evidence_first["manifest_sha256"],
                ),
                last_pruned_trace=(
                    trace_first["last_sequence"],
                    trace_first["last_entry_sha256"],
                    trace_first["manifest_sha256"],
                ),
                verified_at_utc="2027-01-01T02:01:00Z",
            )
        ),
        key_id="anchor-key",
        trust_store=trust_store,
        provider=provider,
        now=datetime(2027, 1, 1, 2, 1, tzinfo=UTC),
    )
    second_sha256 = hashlib.sha256(second.to_bytes()).hexdigest()
    second_path = trust_directory / f"anchor-2-{second_sha256}.json"
    second_path.write_bytes(second.to_bytes())
    if os.name != "nt":
        second_path.chmod(0o600)
    return second.to_bytes()


def _registry(path: Path, primary: Path, secondary: Path, tertiary: Path) -> Path:
    document = {
        "schema_version": 1,
        "minimum_verified_copies": 2,
        "require_distinct_devices": False,
        "require_distinct_failure_domains": True,
        "copies": [
            {
                "copy_id": "primary",
                "archive_root": str(primary),
                "failure_domain": "rack-a",
                "placement_claim": "primary",
            },
            {
                "copy_id": "secondary",
                "archive_root": str(secondary),
                "failure_domain": "rack-b",
                "placement_claim": "local",
            },
            {
                "copy_id": "tertiary",
                "archive_root": str(tertiary),
                "failure_domain": "rack-c",
                "placement_claim": "local",
            },
        ],
    }
    path.write_text(json.dumps(document), encoding="utf-8")
    if os.name != "nt":
        path.chmod(0o600)
    return path


def _copies_fixture(tmp_path: Path, *, leave_pruned_pair: bool) -> tuple[
    Path, Path, Path, Path, Path, bytes, dict[str, list[dict[str, Any]]]
]:
    archive, paired = _two_rotation_archive(tmp_path / "source")
    primary = tmp_path / "primary"
    secondary = tmp_path / "secondary"
    tertiary = tmp_path / "tertiary"
    shutil.copytree(archive, primary)
    shutil.copytree(archive, secondary)
    shutil.copytree(archive, tertiary)

    if not leave_pruned_pair:
        first_rotation = paired["evidence"][0]["rotation_id"]
        first_manifest = next(
            path
            for path in primary.rglob("*.manifest.json")
            if json.loads(path.read_text(encoding="utf-8")).get("rotation_id") == first_rotation
            and json.loads(path.read_text(encoding="utf-8")).get("journal_kind") == "evidence"
        )
        trace_manifest = next(
            path
            for path in primary.rglob("*.manifest.json")
            if json.loads(path.read_text(encoding="utf-8")).get("rotation_id") == first_rotation
            and json.loads(path.read_text(encoding="utf-8")).get("journal_kind") == "decision_trace"
        )
        assert trace_manifest.parent == first_manifest.parent
        shutil.rmtree(first_manifest.parent)

    trust_directory = tmp_path / "anchor-trust"
    current_anchor_raw = _write_anchor_chain(trust_directory, paired)
    registry = _registry(tmp_path / "copy-registry.json", primary, secondary, tertiary)
    evidence_directory = tmp_path / "verification-evidence"
    evidence_directory.mkdir(mode=0o700)
    return registry, evidence_directory, trust_directory, primary, secondary, current_anchor_raw, paired


def test_anchor_aware_verification_accepts_pruned_primary_and_legacy_prefix(
    tmp_path: Path,
) -> None:
    registry, evidence_directory, trust_directory, _primary, _secondary, anchor_raw, paired = (
        _copies_fixture(tmp_path, leave_pruned_pair=False)
    )
    report = verify_anchor_aware_archive_copies(
        registry,
        evidence_directory,
        anchor_raw,
        trust_directory=trust_directory,
        trust_store=_trust_store(),
        provider=_TestProvider(),
        now=datetime(2027, 1, 1, 2, 5, tzinfo=UTC),
    )

    assert report.copies_verified == 3
    assert report.primary_copy_id == "primary"
    assert report.primary_unanchored_prefix_segment_ids == ()
    assert set(report.primary_index) == {
        paired["evidence"][1]["segment_id"],
        paired["decision_trace"][1]["segment_id"],
    }
    document = json.loads(Path(report.evidence_path).read_text(encoding="utf-8"))
    assert document["event"] == "anchor_aware_archive_copy_verification"
    assert [item["generation"] for item in document["anchor_history"]] == [1, 2]
    assert document["primary_unanchored_prefix_segment_ids"] == []
    assert document["primary_legacy_prefix_segment_ids"]


def test_anchor_aware_verification_surfaces_published_anchor_with_undeleted_pair(
    tmp_path: Path,
) -> None:
    registry, evidence_directory, trust_directory, _primary, _secondary, anchor_raw, paired = (
        _copies_fixture(tmp_path, leave_pruned_pair=True)
    )
    report = verify_anchor_aware_archive_copies(
        registry,
        evidence_directory,
        anchor_raw,
        trust_directory=trust_directory,
        trust_store=_trust_store(),
        provider=_TestProvider(),
        now=datetime(2027, 1, 1, 2, 6, tzinfo=UTC),
    )

    assert set(report.primary_unanchored_prefix_segment_ids) == {
        f"evidence:{paired['evidence'][0]['segment_id']}",
        f"decision_trace:{paired['decision_trace'][0]['segment_id']}",
    }
    document = json.loads(Path(report.evidence_path).read_text(encoding="utf-8"))
    assert set(document["primary_unanchored_prefix_segment_ids"]) == set(
        report.primary_unanchored_prefix_segment_ids
    )

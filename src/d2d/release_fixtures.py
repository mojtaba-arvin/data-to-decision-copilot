"""Capture immutable schema/data fixtures from an installed first-release wheel."""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sqlite3
import tempfile
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from typing import Any

from d2d.core.contracts import (
    ClaimKind,
    Confidence,
    Decision,
    DecisionClaim,
    DecisionTrace,
    Evidence,
    EvidenceBinding,
    EvidenceStatus,
)
from d2d.core.decision_trace_store import SQLiteDecisionTraceStore
from d2d.core.evidence_store import SQLiteEvidenceStore
from d2d.query_history import (
    QueryHistoryItem,
    SQLiteQueryHistoryStore,
    verify_history_database,
)


def _canonical_digest(value: Any) -> str:
    payload = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _schema_version(path: Path, table: str, key: str = "schema_version") -> int:
    with sqlite3.connect(path) as connection:
        row = connection.execute(
            f"SELECT value FROM {table} WHERE key = ?", (key,)
        ).fetchone()
    if row is None:
        raise RuntimeError(f"missing schema version in {path.name}")
    return int(row[0])


def capture_fixtures(
    output_dir: Path,
    *,
    release_tag: str,
    source_commit: str,
    wheel_path: Path | None = None,
) -> dict[str, object]:
    """Build and verify representative SQLite fixtures from the installed package."""
    package_version = version("data-to-decision-copilot")
    if len(source_commit) != 40 or any(char not in "0123456789abcdef" for char in source_commit):
        raise ValueError("source_commit must be a full lowercase 40-character Git commit SHA")
    if release_tag.removeprefix("v") != package_version:
        raise ValueError(
            f"release tag {release_tag!r} does not match installed package {package_version!r}"
        )
    if output_dir.exists():
        raise FileExistsError(f"fixture output directory already exists: {output_dir}")
    output_dir.parent.mkdir(parents=True, exist_ok=True)
    staging_dir = Path(tempfile.mkdtemp(
        prefix=f".{output_dir.name}.capture-", dir=output_dir.parent
    ))
    working_dir = staging_dir / ".capture-work"
    working_dir.mkdir()
    evidence_source = working_dir / "evidence.sqlite"
    trace_source = working_dir / "trace.sqlite"
    history_source = working_dir / "history.sqlite"
    evidence_fixture = staging_dir / "evidence.sqlite"
    trace_fixture = staging_dir / "decision-trace.sqlite"
    history_fixture = staging_dir / "query-history.sqlite"

    try:
        sql = "SELECT 42 AS answer"
        query_sha256 = hashlib.sha256(sql.encode("utf-8")).hexdigest()
        schema_fingerprint = hashlib.sha256(b"release-fixture-schema-v1").hexdigest()
        source_id = "release-fixture-source"
        data_version = "release-fixture-data-v1"
        columns = ("answer",)
        rows = ((42,),)
        result = {
            "columns": columns,
            "rows": rows,
            "captured_rows": 1,
            "output_bytes": 64,
            "truncated": False,
        }
        result_sha256 = _canonical_digest(result)
        created_at = datetime.now(UTC)

        evidence_store = SQLiteEvidenceStore(evidence_source)
        evidence = Evidence(
            evidence_id="release-fixture-evidence-0001",
            sql=sql,
            dialect="duckdb",
            status=EvidenceStatus.EXECUTED,
            columns=columns,
            rows=rows,
            row_count=1,
            execution_ms=1.0,
            data_version=data_version,
            source_id=source_id,
            schema_fingerprint=schema_fingerprint,
            query_sha256=query_sha256,
            result_sha256=result_sha256,
            executed_at=created_at,
            output_bytes=64,
            truncated=False,
        )
        evidence_sequence = evidence_store.append(evidence)
        evidence_report = evidence_store.verify()
        if not evidence_report.valid or evidence_report.records_checked != 1:
            raise RuntimeError("release evidence fixture failed source verification")
        evidence_store.backup(evidence_fixture)

        trace_store = SQLiteDecisionTraceStore(trace_source)
        decision = Decision(
            action="retain",
            rationale="The release fixture contains one verified execution record.",
            evidence_ids=(evidence.evidence_id,),
            confidence=Confidence.HIGH,
        )
        claim = DecisionClaim(
            claim_id="release-fixture-claim-0001",
            statement="The fixture query returned one row.",
            evidence_ids=(evidence.evidence_id,),
            kind=ClaimKind.FACT,
        )
        binding = EvidenceBinding(
            evidence_id=evidence.evidence_id,
            query_sha256=query_sha256,
            result_sha256=result_sha256,
            source_id=source_id,
            schema_fingerprint=schema_fingerprint,
            data_version=data_version,
        )
        trace = DecisionTrace(
            trace_id="release-fixture-trace-0001",
            question="How many fixture rows were returned?",
            planner_version="release-fixture-planner-v1",
            policy_version="release-fixture-policy-v1",
            created_at=created_at,
            decision=decision,
            claims=(claim,),
            evidence=(binding,),
            trace_sha256="0" * 64,
        )
        trace = trace.model_copy(update={
            "trace_sha256": _canonical_digest(
                trace.model_dump(mode="json", exclude={"trace_sha256"})
            )
        })
        trace_store.append(trace)
        trace_report = trace_store.verify(evidence_store=evidence_store)
        if not trace_report.valid or trace_report.records_checked != 1:
            raise RuntimeError("release decision-trace fixture failed source verification")
        trace_store.backup(trace_fixture)

        history_store = SQLiteQueryHistoryStore(history_source)
        history_store.append(QueryHistoryItem(
            question="How many fixture rows were returned?",
            evidence_id=evidence.evidence_id,
            evidence_sequence=evidence_sequence,
            schema_fingerprint=schema_fingerprint,
            planner_reference="release-fixture-planner-v1",
            created_at=created_at.isoformat(),
        ))
        history_report = history_store.verify()
        if not history_report.valid or history_report.records_checked != 1:
            raise RuntimeError("release query-history fixture failed source verification")
        history_store.backup(history_fixture)
        history_store.close()

        evidence_copy = SQLiteEvidenceStore(evidence_fixture)
        evidence_copy_report = evidence_copy.verify()
        trace_copy = SQLiteDecisionTraceStore(trace_fixture)
        trace_copy_report = trace_copy.verify(evidence_store=evidence_copy)
        history_copy_report = verify_history_database(history_fixture)
        if not evidence_copy_report.valid or evidence_copy_report.records_checked != 1:
            raise RuntimeError("captured evidence fixture failed reopen verification")
        if not trace_copy_report.valid or trace_copy_report.records_checked != 1:
            raise RuntimeError("captured decision-trace fixture failed reopen verification")
        if not history_copy_report.valid or history_copy_report.records_checked != 1:
            raise RuntimeError("captured query-history fixture failed reopen verification")

        fixtures = {
            "evidence.sqlite": {
                "sha256": _file_sha256(evidence_fixture),
                "bytes": evidence_fixture.stat().st_size,
                "records": evidence_copy_report.records_checked,
                "schema_version": _schema_version(evidence_fixture, "journal_meta"),
            },
            "decision-trace.sqlite": {
                "sha256": _file_sha256(trace_fixture),
                "bytes": trace_fixture.stat().st_size,
                "records": trace_copy_report.records_checked,
                "schema_version": _schema_version(trace_fixture, "trace_store_meta"),
            },
            "query-history.sqlite": {
                "sha256": _file_sha256(history_fixture),
                "bytes": history_fixture.stat().st_size,
                "records": history_copy_report.records_checked,
                "schema_version": _schema_version(history_fixture, "query_history_meta"),
            },
        }
        wheel_digest = _file_sha256(wheel_path) if wheel_path is not None else None
        manifest: dict[str, object] = {
            "format_version": 1,
            "release_tag": release_tag,
            "package_version": package_version,
            "source_commit": source_commit,
            "captured_at": datetime.now(UTC).isoformat(),
            "wheel_sha256": wheel_digest,
            "fixture_kind": "synthetic release-owned schema and migration baseline",
            "fixtures": fixtures,
            "verification": {
                "evidence_source": evidence_report.valid,
                "trace_source": trace_report.valid,
                "history_source": history_report.valid,
                "evidence_reopen": evidence_copy_report.valid,
                "trace_reopen": trace_copy_report.valid,
                "history_reopen": history_copy_report.valid,
            },
        }
        (staging_dir / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
            encoding="utf-8",
        )
        staging_dir.replace(output_dir)
        return manifest
    finally:
        shutil.rmtree(working_dir, ignore_errors=True)
        if staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release-tag", required=True)
    parser.add_argument("--source-commit", required=True)
    parser.add_argument("--wheel", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    manifest = capture_fixtures(
        args.output,
        release_tag=args.release_tag,
        source_commit=args.source_commit,
        wheel_path=args.wheel,
    )
    print(json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

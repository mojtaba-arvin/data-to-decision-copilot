"""Verify immutable prior-release SQLite fixtures with the candidate package."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import tarfile
import tempfile
from pathlib import Path, PurePosixPath
from typing import cast

from d2d.core.decision_trace_store import SQLiteDecisionTraceStore
from d2d.core.evidence_store import SQLiteEvidenceStore
from d2d.core.journal_restore import backup_paired_journals, restore_paired_journals
from d2d.query_history import SQLiteQueryHistoryStore

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_FIXTURE_FILES = {
    "evidence.sqlite",
    "decision-trace.sqlite",
    "query-history.sqlite",
}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_checksum(archive: Path, checksum_file: Path) -> None:
    fields = checksum_file.read_text(encoding="utf-8").strip().split()
    if len(fields) != 2 or not _SHA256.fullmatch(fields[0]):
        raise ValueError("fixture checksum sidecar has an invalid format")
    if fields[1].lstrip("*") != archive.name:
        raise ValueError("fixture checksum sidecar names a different archive")
    if _sha256(archive) != fields[0]:
        raise ValueError("fixture archive SHA-256 does not match its release sidecar")


def extract_archive_safely(archive: Path, destination: Path) -> None:
    destination.mkdir(parents=True, exist_ok=False)
    root = destination.resolve(strict=True)
    with tarfile.open(archive, "r:gz") as bundle:
        members = bundle.getmembers()
        for member in members:
            relative = PurePosixPath(member.name)
            if relative.is_absolute() or ".." in relative.parts:
                raise ValueError("fixture archive contains a path traversal entry")
            if not (member.isfile() or member.isdir()):
                raise ValueError("fixture archive may contain only regular files and directories")
            target = destination.joinpath(*(
                part for part in relative.parts if part not in {"", "."}
            ))
            if not target.resolve(strict=False).is_relative_to(root):
                raise ValueError("fixture archive entry escapes the extraction directory")
        bundle.extractall(destination, members=members, filter="data")


def _load_manifest(root: Path, expected_tag: str) -> dict[str, object]:
    manifest_path = root / "manifest.json"
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise ValueError("fixture archive is missing a regular manifest.json")
    parsed = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(parsed, dict) or not all(isinstance(key, str) for key in parsed):
        raise ValueError("fixture manifest must be a JSON object with string keys")
    value = cast(dict[str, object], parsed)
    if value.get("format_version") != 1:
        raise ValueError("unsupported fixture manifest format")
    if value.get("release_tag") != expected_tag:
        raise ValueError("fixture manifest release tag does not match its release asset")
    expected_version = expected_tag.removeprefix("v")
    if value.get("package_version") != expected_version:
        raise ValueError("fixture manifest package version does not match its release tag")
    source_commit = value.get("source_commit")
    if not isinstance(source_commit, str) or re.fullmatch(r"[0-9a-f]{40}", source_commit) is None:
        raise ValueError("fixture manifest source commit is invalid")
    wheel_digest = value.get("wheel_sha256")
    if not isinstance(wheel_digest, str) or _SHA256.fullmatch(wheel_digest) is None:
        raise ValueError("fixture manifest published wheel digest is invalid")
    fixtures_value = value.get("fixtures")
    if not isinstance(fixtures_value, dict) or not all(
        isinstance(key, str) for key in fixtures_value
    ):
        raise ValueError("fixture manifest must identify the complete three-database baseline")
    fixtures = cast(dict[str, object], fixtures_value)
    if set(fixtures) != _FIXTURE_FILES:
        raise ValueError("fixture manifest must identify the complete three-database baseline")
    verification_value = value.get("verification")
    if not isinstance(verification_value, dict) or not all(
        isinstance(key, str) for key in verification_value
    ):
        raise ValueError("fixture manifest does not contain complete capture verification")
    verification = cast(dict[str, object], verification_value)
    if not all(
        verification.get(key) is True
        for key in (
            "evidence_source",
            "trace_source",
            "history_source",
            "evidence_reopen",
            "trace_reopen",
            "history_reopen",
        )
    ):
        raise ValueError("fixture manifest does not contain complete capture verification")
    for filename in sorted(_FIXTURE_FILES):
        metadata_value = fixtures.get(filename)
        if not isinstance(metadata_value, dict) or not all(
            isinstance(key, str) for key in metadata_value
        ):
            raise ValueError(f"fixture manifest entry is invalid: {filename}")
        metadata = cast(dict[str, object], metadata_value)
        expected_sha = metadata.get("sha256")
        expected_bytes = metadata.get("bytes")
        if not isinstance(expected_sha, str) or _SHA256.fullmatch(expected_sha) is None:
            raise ValueError(f"fixture digest is invalid: {filename}")
        if isinstance(expected_bytes, bool) or not isinstance(expected_bytes, int) or expected_bytes < 1:
            raise ValueError(f"fixture size is invalid: {filename}")
        path = root / filename
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"fixture database is missing or unsafe: {filename}")
        if path.stat().st_size != expected_bytes or _sha256(path) != expected_sha:
            raise ValueError(f"fixture database does not match its immutable manifest: {filename}")
    return value


def verify_fixture_archive(
    archive: Path,
    checksum_file: Path,
    *,
    expected_tag: str,
    work_parent: Path,
) -> dict[str, object]:
    """Open, verify, back up, and restore one prior-release fixture set."""
    verify_checksum(archive, checksum_file)
    with tempfile.TemporaryDirectory(prefix="d2d-release-compat-", dir=work_parent) as temp:
        root = Path(temp)
        extracted = root / "extracted"
        extract_archive_safely(archive, extracted)
        manifest = _load_manifest(extracted, expected_tag)

        working = root / "working"
        working.mkdir()
        evidence_path = working / "evidence.sqlite"
        trace_path = working / "decision-trace.sqlite"
        history_path = working / "query-history.sqlite"
        for filename, destination in (
            ("evidence.sqlite", evidence_path),
            ("decision-trace.sqlite", trace_path),
            ("query-history.sqlite", history_path),
        ):
            shutil.copyfile(extracted / filename, destination)

        evidence = SQLiteEvidenceStore(evidence_path)
        traces = SQLiteDecisionTraceStore(trace_path)
        history = SQLiteQueryHistoryStore(history_path)
        try:
            evidence_report = evidence.verify()
            if not evidence_report.valid:
                raise ValueError(f"{expected_tag} Evidence fixture failed: {evidence_report.error}")
            trace_report = traces.verify(evidence_store=evidence)
            if not trace_report.valid:
                raise ValueError(f"{expected_tag} DecisionTrace fixture failed: {trace_report.error}")
            history_report = history.verify()
            if not history_report.valid:
                raise ValueError(f"{expected_tag} query-history fixture failed: {history_report.error}")

            fixtures_value = manifest["fixtures"]
            if not isinstance(fixtures_value, dict) or not all(
                isinstance(key, str) for key in fixtures_value
            ):
                raise ValueError("fixture manifest has an invalid database map")
            fixtures = cast(dict[str, object], fixtures_value)
            expected_records = {
                "evidence.sqlite": evidence_report.records_checked,
                "decision-trace.sqlite": trace_report.records_checked,
                "query-history.sqlite": history_report.records_checked,
            }
            for filename, count in expected_records.items():
                entry_value = fixtures[filename]
                if not isinstance(entry_value, dict) or not all(
                    isinstance(key, str) for key in entry_value
                ):
                    raise ValueError(f"{expected_tag} fixture entry is invalid: {filename}")
                entry = cast(dict[str, object], entry_value)
                if entry.get("records") != count:
                    raise ValueError(f"{expected_tag} record count changed: {filename}")

            history_backup = working / "query-history.backup.sqlite"
            history_backup_report = history.backup(history_backup)
            if history_backup_report.records != expected_records["query-history.sqlite"]:
                raise ValueError(f"{expected_tag} query-history backup lost records")
        finally:
            history.close()

        paired_backup = root / "paired-backup"
        paired_backup_report = backup_paired_journals(evidence_path, trace_path, paired_backup)
        if (
            paired_backup_report.evidence_records != expected_records["evidence.sqlite"]
            or paired_backup_report.trace_records != expected_records["decision-trace.sqlite"]
        ):
            raise ValueError(f"{expected_tag} paired-journal backup lost records")
        restored_directory = root / "restored"
        restore_report = restore_paired_journals(
            paired_backup / "evidence",
            paired_backup / "traces",
            restored_directory,
        )
        if (
            restore_report.evidence_records_restored != expected_records["evidence.sqlite"]
            or restore_report.trace_records_restored != expected_records["decision-trace.sqlite"]
        ):
            raise ValueError(f"{expected_tag} paired-journal restore lost records")
        restored_evidence = SQLiteEvidenceStore(restored_directory / "evidence.sqlite")
        restored_traces = SQLiteDecisionTraceStore(restored_directory / "decision-traces.sqlite")
        restored_evidence_report = restored_evidence.verify()
        restored_trace_report = restored_traces.verify(evidence_store=restored_evidence)
        if not restored_evidence_report.valid or not restored_trace_report.valid:
            raise ValueError(f"{expected_tag} paired-journal restore failed verification")

        restored_history_path = root / "restored-query-history.sqlite"
        shutil.copyfile(history_backup, restored_history_path)
        restored_history = SQLiteQueryHistoryStore(restored_history_path)
        try:
            restored_history_report = restored_history.verify()
            if not restored_history_report.valid:
                raise ValueError(f"{expected_tag} query-history restore failed verification")
            if restored_history_report.records_checked != expected_records["query-history.sqlite"]:
                raise ValueError(f"{expected_tag} query-history restore lost records")
        finally:
            restored_history.close()

        if restored_evidence_report.records_checked != expected_records["evidence.sqlite"]:
            raise ValueError(f"{expected_tag} Evidence restore lost records")
        if restored_trace_report.records_checked != expected_records["decision-trace.sqlite"]:
            raise ValueError(f"{expected_tag} DecisionTrace restore lost records")
        fixture_hashes: dict[str, str] = {}
        for name, metadata_value in fixtures.items():
            if not isinstance(metadata_value, dict) or not all(
                isinstance(key, str) for key in metadata_value
            ):
                raise ValueError(f"{expected_tag} fixture metadata is invalid: {name}")
            metadata = cast(dict[str, object], metadata_value)
            digest = metadata.get("sha256")
            if not isinstance(digest, str):
                raise ValueError(f"{expected_tag} fixture digest is invalid: {name}")
            fixture_hashes[name] = digest
        return {
            "release_tag": expected_tag,
            "source_commit": manifest["source_commit"],
            "evidence_records": restored_evidence_report.records_checked,
            "decision_trace_records": restored_trace_report.records_checked,
            "query_history_records": restored_history_report.records_checked,
            "paired_backup_restore": "passed",
            "query_history_backup_restore": "passed",
            "fixture_sha256": fixture_hashes,
        }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--checksum", type=Path, required=True)
    parser.add_argument("--release-tag", required=True)
    parser.add_argument("--work-parent", type=Path, required=True)
    args = parser.parse_args()
    args.work_parent.mkdir(parents=True, exist_ok=True)
    result = verify_fixture_archive(
        args.archive,
        args.checksum,
        expected_tag=args.release_tag,
        work_parent=args.work_parent,
    )
    print(json.dumps(result, sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

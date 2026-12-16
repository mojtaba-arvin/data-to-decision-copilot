"""Policy-driven, restart-safe deletion of complete paired archive segments.

The executor is storage-provider neutral. It operates on local/self-hosted
archive paths and requires trusted verifier callbacks; no AWS account or cloud
service is required. Local mode does not claim resistance to a privileged host
administrator rolling back the entire local trust state.
"""
from __future__ import annotations

import hashlib
import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from d2d.core.journal_lock import journal_write_lock
from d2d.core.retention_audit import (
    RetentionDeletionCompletion,
    RetentionDeletionIntent,
    RetentionDeletionJournal,
    RetentionSegmentRef,
)
from d2d.core.retention_policy import (
    RetentionCandidate,
    RetentionPolicy,
    assess_retention_candidate,
    retention_candidate_plan_sha256,
)

SegmentFileResolver = Callable[[RetentionSegmentRef], tuple[Path, ...]]
EvidenceVerifier = Callable[[RetentionDeletionIntent], bool]


@dataclass(frozen=True, slots=True)
class RetentionDeletionResult:
    deletion_id: str
    deleted_segment_ids: tuple[str, ...]
    completed_at_utc: str
    already_completed: bool = False


def _utc_now(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() != timedelta(0):
        raise ValueError("now_utc must be timezone-aware UTC")
    return value.astimezone(UTC)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _fsync_directory(path: Path) -> None:
    if os.name == "nt":
        return
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


class RetentionDeletionExecutor:
    """Execute one exact, durable deletion intent and reconcile interrupted retries.

    `resolve_segment_files` returns the segment data file first, followed by
    its manifest/sidecar files. The first file must match the segment SHA-256.
    Sidecars are unlinked before the data file so a crash cannot leave a published
    manifest pointing to a missing database. The verifier callbacks independently
    re-read and validate the target anchor/chain and surviving copies; returning
    false fails closed. The retained prefix is checked before intent and after deletion.
    """

    def __init__(
        self,
        *,
        journal: RetentionDeletionJournal,
        archive_root: str | Path,
        resolve_segment_files: SegmentFileResolver,
        verify_deletion_evidence: EvidenceVerifier,
        verify_surviving_copies: EvidenceVerifier,
        verify_retained_prefix: EvidenceVerifier,
    ) -> None:
        self.journal = journal
        supplied_root = Path(archive_root)
        if supplied_root.is_symlink() or not supplied_root.is_dir():
            raise ValueError("archive_root must be an existing, non-symlink directory")
        self.archive_root = supplied_root.resolve(strict=True)
        self.resolve_segment_files = resolve_segment_files
        self.verify_deletion_evidence = verify_deletion_evidence
        self.verify_surviving_copies = verify_surviving_copies
        self.verify_retained_prefix = verify_retained_prefix

    def _resolve_targets(
        self, segments: tuple[RetentionSegmentRef, ...]
    ) -> tuple[tuple[RetentionSegmentRef, tuple[Path, ...]], ...]:
        resolved: list[tuple[RetentionSegmentRef, tuple[Path, ...]]] = []
        all_paths: set[Path] = set()
        for segment in segments:
            supplied = self.resolve_segment_files(segment)
            if not supplied:
                raise ValueError("each retention segment must resolve to data and manifest files")
            paths: list[Path] = []
            for item in supplied:
                path = Path(item)
                if path.is_symlink():
                    raise ValueError("retention segment paths must not be symlinks")
                resolved_path = path.resolve(strict=False)
                try:
                    resolved_path.relative_to(self.archive_root)
                except ValueError as exc:
                    raise ValueError("retention segment path escapes archive_root") from exc
                cursor = path
                while cursor != self.archive_root and cursor != cursor.parent:
                    if cursor.is_symlink():
                        raise ValueError("retention segment path contains a symlink")
                    cursor = cursor.parent
                if resolved_path in all_paths:
                    raise ValueError("retention segment paths must be unique")
                all_paths.add(resolved_path)
                paths.append(resolved_path)
            resolved.append((segment, tuple(paths)))
        return tuple(resolved)

    def _validate_existing_files(
        self,
        targets: tuple[tuple[RetentionSegmentRef, tuple[Path, ...]], ...],
        *,
        allow_missing: bool,
    ) -> None:
        for segment, paths in targets:
            data_path = paths[0]
            if not data_path.exists():
                if not allow_missing:
                    raise FileNotFoundError("retention segment data file is missing before intent")
            else:
                if not data_path.is_file():
                    raise ValueError("retention segment data path is not a regular file")
                if _sha256_file(data_path) != segment.sha256:
                    raise ValueError("retention segment data digest does not match the approved intent")
            for sidecar in paths[1:]:
                if not sidecar.exists():
                    if allow_missing:
                        continue
                    raise FileNotFoundError("retention segment manifest/sidecar is missing before intent")
                if not sidecar.is_file():
                    raise ValueError("retention segment manifest/sidecar is not a regular file")

    def execute(
        self,
        policy: RetentionPolicy,
        candidate: RetentionCandidate,
        intent: RetentionDeletionIntent,
        *,
        now_utc: datetime,
    ) -> RetentionDeletionResult:
        """Delete only the exact segment files named by a valid, unexpired intent.

        A pending intent is the recovery record after a crash. Missing files are
        accepted only when that exact intent is already durable; existing files
        must still match the approved digest before they are unlinked.
        """
        now = _utc_now(now_utc)
        if not self.journal.verify().valid:
            raise RuntimeError("retention audit journal is invalid")

        # A separate executor lock serializes deletion attempts without nesting
        # the journal's own cross-process write lock.
        with journal_write_lock(f"{self.journal.path}.executor"):
            intent_exists = self.journal.has_event(intent.deletion_id, "intent")
            completion_exists = self.journal.has_event(intent.deletion_id, "completion")
            targets = self._resolve_targets(intent.segments)
            if completion_exists:
                # A completed deletion is an immutable fact. Verify the exact
                # recorded intent and ensure no files reappeared, but do not
                # require an expired approval or today's policy to authorize
                # an operation that has already happened.
                self.journal.record_intent(intent)
                if any(path.exists() for _segment, paths in targets for path in paths):
                    raise RuntimeError("completed retention segment files unexpectedly reappeared")
                return RetentionDeletionResult(
                    deletion_id=intent.deletion_id,
                    deleted_segment_ids=tuple(item.segment_id for item in intent.segments),
                    completed_at_utc=now.isoformat().replace("+00:00", "Z"),
                    already_completed=True,
                )

            if not policy.automatic_deletion_enabled:
                raise ValueError("automatic retention deletion is disabled by policy")
            if candidate.pair_id != intent.pair_id:
                raise ValueError("retention candidate does not match the deletion intent")
            if policy.policy_id != intent.policy_id or policy.revision != intent.policy_revision:
                raise ValueError("retention policy identity does not match the deletion intent")
            if policy.sha256 != intent.policy_sha256:
                raise ValueError("retention policy digest does not match the deletion intent")
            expires = datetime.fromisoformat(intent.plan_expires_at_utc.replace("Z", "+00:00"))
            if expires.tzinfo is None or expires.utcoffset() != timedelta(0):
                raise ValueError("retention plan expiry must use UTC")
            if now >= expires:
                raise ValueError("retention approval plan has expired")
            assessment = assess_retention_candidate(policy, candidate, now_utc=now)
            if not assessment.deletion_permitted:
                raise ValueError(
                    "retention candidate is not eligible: "
                    + ",".join(assessment.blockers or assessment.execution_blockers)
                )
            expected_plan = retention_candidate_plan_sha256(
                policy,
                candidate,
                intent.segments,
                intent.plan_expires_at_utc,
                current_anchor=intent.current_anchor,
                next_anchor=intent.next_anchor,
            )
            if expected_plan != intent.plan_sha256:
                raise ValueError("deletion intent plan digest does not match current evidence")
            self._validate_existing_files(targets, allow_missing=intent_exists)

            if not self.verify_deletion_evidence(intent):
                raise RuntimeError("anchor/segment evidence verification failed; archive data retained")
            if not self.verify_surviving_copies(intent):
                raise RuntimeError("surviving-copy verification failed; archive data retained")

            # Verify the exact post-deletion retained prefix while every source
            # segment is still present. A bad next anchor must never be discovered
            # only after the old segments have already been unlinked.
            if not self.verify_retained_prefix(intent):
                raise RuntimeError(
                    "retained-prefix verification failed before deletion; archive data retained"
                )

            # The first durable intent is written only after every target file,
            # the next retained prefix, and surviving copies have been verified.
            self.journal.record_intent(intent)
            for _segment, paths in targets:
                # Remove manifests/sidecars first. If the process crashes between
                # unlink operations, discovery sees an absent segment rather than
                # a published manifest whose database has disappeared.
                ordered_paths = (*reversed(paths[1:]), paths[0])
                for path in ordered_paths:
                    if path.exists():
                        path.unlink()
                        _fsync_directory(path.parent)

            if not self.verify_surviving_copies(intent):
                raise RuntimeError("surviving-copy re-verification failed after deletion")
            if not self.verify_retained_prefix(intent):
                raise RuntimeError("retained-prefix verification failed after deletion")

            completed = now.isoformat().replace("+00:00", "Z")
            deleted_ids = tuple(item.segment_id for item in intent.segments)
            self.journal.record_completion(
                RetentionDeletionCompletion(
                    deletion_id=intent.deletion_id,
                    completed_at_utc=completed,
                    deleted_segment_ids=deleted_ids,
                )
            )
            return RetentionDeletionResult(
                deletion_id=intent.deletion_id,
                deleted_segment_ids=deleted_ids,
                completed_at_utc=completed,
                already_completed=False,
            )

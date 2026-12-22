"""Fenced publication of Evidence and DecisionTrace archive pairs.

The filesystem is deliberately treated as an immutable artifact transport. The
PostgreSQL paired-rotation head is the only authority that makes a pair visible.
"""

from __future__ import annotations

import hashlib
import json
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, TypeAlias, cast
from uuid import uuid4

from d2d.storage.postgres import (
    ArtifactHeadConflictError,
    FencingToken,
    PostgresPairedRotationIntent,
    StaleOwnerError,
    journal_entry_digest,
    canonical_payload,
)
from d2d.storage.postgres_outbox import (
    ArtifactFileConflictError,
    FilesystemArtifactStore,
)


JournalRecord: TypeAlias = tuple[int, str, dict[str, Any], str, str, str]
JournalTail: TypeAlias = tuple[int, str, list[JournalRecord]]
PairedJournalSnapshot: TypeAlias = dict[str, JournalTail]


@dataclass(frozen=True, slots=True)
class PairedRotationReconciliationReport:
    published_rotation_ids: tuple[str, ...]
    superseded_rotation_ids: tuple[str, ...]
    pending_rotation_ids: tuple[str, ...]
    failed_rotation_ids: tuple[str, ...]
    corrupt_rotation_ids: tuple[str, ...] = ()
    orphan_rotation_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class PostgresPairedRotationReport:
    """Outcome of one PostgreSQL-authoritative paired journal rotation."""

    rotated: bool
    rotation_id: str | None
    evidence_checkpoint: tuple[int, str]
    trace_checkpoint: tuple[int, str]
    paired_head_sha256: str
    reconciliation: PairedRotationReconciliationReport


class PairedRotationHead(Protocol):
    @property
    def last_rotation_id(self) -> str | None: ...

    @property
    def paired_head_sha256(self) -> str: ...

    @property
    def evidence_checkpoint(self) -> tuple[int, str]: ...

    @property
    def trace_checkpoint(self) -> tuple[int, str]: ...


class _PairedRotationStore(Protocol):
    def list_pending_paired_rotation_intents(
        self, token: FencingToken
    ) -> list[PostgresPairedRotationIntent]: ...

    def stage_paired_rotation_intent(
        self,
        token: FencingToken,
        *,
        rotation_id: str,
        expected_prior_head_sha256: str,
        evidence_target_checkpoint: tuple[int, str],
        trace_target_checkpoint: tuple[int, str],
        evidence_artifact_sha256: str,
        evidence_artifact_key: str,
        trace_artifact_sha256: str,
        trace_artifact_key: str,
        pair_manifest_sha256: str,
    ) -> bool: ...

    def publish_paired_rotation_head(
        self,
        token: FencingToken,
        *,
        rotation_id: str,
        verified_evidence_sha256: str,
        verified_trace_sha256: str,
    ) -> bool: ...

    def read_paired_journal_snapshot(
        self, token: FencingToken
    ) -> PairedJournalSnapshot: ...

    def get_paired_rotation_head(self, token: FencingToken) -> _PairedRotationHead: ...



def _digest(path: Path) -> str:
    if path.is_symlink() or not path.is_file():
        raise ValueError("paired rotation source must be a regular file")
    value = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(chunk)
    return value.hexdigest()


def paired_rotation_manifest_bytes(
    *,
    tenant_id: str,
    rotation_id: str,
    expected_prior_head_sha256: str,
    evidence_prior_checkpoint: tuple[int, str],
    evidence_target_checkpoint: tuple[int, str],
    evidence_artifact_sha256: str,
    evidence_artifact_key: str,
    trace_prior_checkpoint: tuple[int, str],
    trace_target_checkpoint: tuple[int, str],
    trace_artifact_sha256: str,
    trace_artifact_key: str,
) -> bytes:
    """Serialize the immutable, versioned manifest for one journal pair."""
    for digest in (
        expected_prior_head_sha256,
        evidence_artifact_sha256,
        trace_artifact_sha256,
    ):
        if len(digest) != 64 or any(
            character not in "0123456789abcdef" for character in digest
        ):
            raise ValueError("paired rotation artifact digest is invalid")

    def checkpoint(value: tuple[int, str]) -> dict[str, int | str]:
        sequence, digest = value
        if sequence < 0 or len(digest) != 64 or any(
            character not in "0123456789abcdef" for character in digest
        ):
            raise ValueError("paired rotation checkpoint is invalid")
        return {"sequence": sequence, "sha256": digest}

    payload = {
        "schema_version": 1,
        "tenant_id": tenant_id,
        "rotation_id": rotation_id,
        "expected_prior_head_sha256": expected_prior_head_sha256,
        "artifacts": {
            "evidence": {
                "artifact_key": evidence_artifact_key,
                "sha256": evidence_artifact_sha256,
                "prior_checkpoint": checkpoint(evidence_prior_checkpoint),
                "target_checkpoint": checkpoint(evidence_target_checkpoint),
            },
            "decision_trace": {
                "artifact_key": trace_artifact_key,
                "sha256": trace_artifact_sha256,
                "prior_checkpoint": checkpoint(trace_prior_checkpoint),
                "target_checkpoint": checkpoint(trace_target_checkpoint),
            },
        },
    }
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    return encoded.encode("utf-8")


class PostgresPairedRotationPublisher:
    """Stage and publish a journal pair behind one fenced PostgreSQL head."""

    def __init__(
        self,
        store: _PairedRotationStore,
        token_provider: Callable[[], FencingToken],
        artifact_store: FilesystemArtifactStore,
        *,
        tenant_id: str,
    ) -> None:
        if not tenant_id.strip():
            raise ValueError("tenant_id must not be empty")
        self.store = store
        self.token_provider = token_provider
        self.artifact_store = artifact_store
        self.tenant_id = tenant_id

    def verify_authoritative_head(self) -> _PairedRotationHead:
        """Fail closed unless the PostgreSQL head and all immutable pair artifacts agree.

        PostgreSQL is authoritative. A manifest or segment file that is not
        digest-bound to the current fenced head is never treated as committed
        journal state.
        """
        token = self._token()
        head = self.store.get_paired_rotation_head(token)
        genesis = "0" * 64
        if getattr(head, "pending_rotation_id", None) is not None:
            raise RuntimeError("paired journal rotation has an unresolved pending intent")
        if head.last_rotation_id is None:
            if (
                head.paired_head_sha256 != genesis
                or head.evidence_checkpoint != (0, genesis)
                or head.trace_checkpoint != (0, genesis)
            ):
                raise RuntimeError("unrotated PostgreSQL paired head is not at genesis")
            return head

        manifest_key = f"rotation-manifests/{head.last_rotation_id}.json"
        manifest_digest = head.paired_head_sha256
        if (
            len(manifest_digest) != 64
            or any(character not in "0123456789abcdef" for character in manifest_digest)
            or not self.artifact_store.verify_published(
                self.tenant_id, manifest_key, manifest_digest
            )
        ):
            raise ArtifactFileConflictError(
                "authoritative paired-rotation manifest is missing or corrupt"
            )
        manifest_path = self.artifact_store.published_path(
            self.tenant_id, manifest_key
        )
        if manifest_path.is_symlink() or not manifest_path.is_file():
            raise ArtifactFileConflictError(
                "authoritative paired-rotation manifest is not a regular file"
            )
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ArtifactFileConflictError(
                "authoritative paired-rotation manifest cannot be decoded"
            ) from exc
        if not isinstance(manifest, dict):
            raise ArtifactFileConflictError(
                "authoritative paired-rotation manifest has an invalid shape"
            )
        manifest = cast(dict[str, Any], manifest)
        artifacts = manifest.get("artifacts")
        prior_head = manifest.get("expected_prior_head_sha256")
        if (
            manifest.get("schema_version") != 1
            or manifest.get("tenant_id") != self.tenant_id
            or manifest.get("rotation_id") != head.last_rotation_id
            or not isinstance(prior_head, str)
            or len(prior_head) != 64
            or any(character not in "0123456789abcdef" for character in prior_head)
            or not isinstance(artifacts, dict)
        ):
            raise ArtifactFileConflictError(
                "authoritative paired-rotation manifest metadata is inconsistent"
            )
        artifacts = cast(dict[str, Any], artifacts)

        for name, checkpoint in (
            ("evidence", head.evidence_checkpoint),
            ("decision_trace", head.trace_checkpoint),
        ):
            artifact = artifacts.get(name)
            if not isinstance(artifact, dict):
                raise ArtifactFileConflictError(
                    "authoritative paired-rotation manifest is missing a journal artifact"
                )
            artifact = cast(dict[str, Any], artifact)
            artifact_key = artifact.get("artifact_key")
            artifact_digest = artifact.get("sha256")
            target_checkpoint = artifact.get("target_checkpoint")
            if not isinstance(target_checkpoint, dict):
                raise ArtifactFileConflictError(
                    "authoritative paired-rotation artifact checkpoint has an invalid shape"
                )
            target_checkpoint = cast(dict[str, Any], target_checkpoint)
            if (
                not isinstance(artifact_key, str)
                or not isinstance(artifact_digest, str)
                or len(artifact_digest) != 64
                or any(character not in "0123456789abcdef" for character in artifact_digest)
                or not isinstance(target_checkpoint, dict)
                or type(target_checkpoint.get("sequence")) is not int
                or target_checkpoint.get("sequence") != checkpoint[0]
                or target_checkpoint.get("sha256") != checkpoint[1]
                or not self.artifact_store.verify_published(
                    self.tenant_id, artifact_key, artifact_digest
                )
            ):
                raise ArtifactFileConflictError(
                    "authoritative paired-rotation artifact or checkpoint is missing, corrupt, or inconsistent"
                )
        return head

    def _token(self) -> FencingToken:
        token = self.token_provider()
        if token.tenant_id != self.tenant_id:
            raise ValueError("paired rotation token belongs to another tenant")
        return token

    def publish_pair(
        self,
        *,
        rotation_id: str,
        expected_prior_head_sha256: str,
        evidence_source: Path,
        evidence_target: Path,
        evidence_target_checkpoint: tuple[int, str],
        trace_source: Path,
        trace_target: Path,
        trace_target_checkpoint: tuple[int, str],
        pair_manifest_sha256: str | None = None,
    ) -> bool:
        """Idempotently stage, publish, verify, and atomically acknowledge a pair.

        A crash during any artifact publication is safe: retrying with the
        same rotation identity verifies/reuses immutable bytes, then advances
        the authoritative paired head only after all three artifacts are present.
        """
        token = self._token()
        evidence_key = self.artifact_store.artifact_key_for_target(
            self.tenant_id, evidence_target
        )
        trace_key = self.artifact_store.artifact_key_for_target(
            self.tenant_id, trace_target
        )
        evidence_digest = _digest(evidence_source)
        trace_digest = _digest(trace_source)
        current_head = self.store.get_paired_rotation_head(token)
        if current_head.last_rotation_id == rotation_id:
            manifest_key = f"rotation-manifests/{rotation_id}.json"
            if pair_manifest_sha256 is not None and (
                pair_manifest_sha256 != current_head.paired_head_sha256
            ):
                raise ArtifactFileConflictError(
                    "rotation id already names a different authoritative manifest"
                )
            if not self.artifact_store.verify_published(
                self.tenant_id, manifest_key, current_head.paired_head_sha256
            ):
                raise ArtifactFileConflictError(
                    "authoritative paired-rotation manifest is missing or corrupt"
                )
            manifest_path = self.artifact_store.published_path(
                self.tenant_id, manifest_key
            )
            try:
                existing_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ArtifactFileConflictError(
                    "authoritative paired-rotation manifest cannot be decoded"
                ) from exc
            if not isinstance(existing_manifest, dict):
                raise ArtifactFileConflictError(
                    "authoritative paired-rotation manifest has an invalid shape"
                )
            existing_manifest = cast(dict[str, Any], existing_manifest)
            raw_artifacts = existing_manifest.get("artifacts")
            if not isinstance(raw_artifacts, dict):
                raise ArtifactFileConflictError(
                    "authoritative paired-rotation manifest has invalid artifacts"
                )
            existing_artifacts = cast(dict[str, Any], raw_artifacts)
            raw_evidence = existing_artifacts.get("evidence")
            raw_trace = existing_artifacts.get("decision_trace")
            if not isinstance(raw_evidence, dict) or not isinstance(raw_trace, dict):
                raise ArtifactFileConflictError(
                    "authoritative paired-rotation manifest has invalid artifacts"
                )
            evidence_manifest = cast(dict[str, Any], raw_evidence)
            trace_manifest = cast(dict[str, Any], raw_trace)
            if (
                existing_manifest.get("schema_version") != 1
                or existing_manifest.get("tenant_id") != self.tenant_id
                or existing_manifest.get("rotation_id") != rotation_id
                or existing_manifest.get("expected_prior_head_sha256")
                != expected_prior_head_sha256
                or evidence_manifest.get("artifact_key") != evidence_key
                or evidence_manifest.get("sha256") != evidence_digest
                or evidence_manifest.get("target_checkpoint")
                != {
                    "sequence": evidence_target_checkpoint[0],
                    "sha256": evidence_target_checkpoint[1],
                }
                or trace_manifest.get("artifact_key") != trace_key
                or trace_manifest.get("sha256") != trace_digest
                or trace_manifest.get("target_checkpoint")
                != {
                    "sequence": trace_target_checkpoint[0],
                    "sha256": trace_target_checkpoint[1],
                }
            ):
                raise ArtifactFileConflictError(
                    "rotation id was retried with different manifest inputs"
                )
            if not self.artifact_store.verify_published(
                self.tenant_id, evidence_key, evidence_digest
            ) or not self.artifact_store.verify_published(
                self.tenant_id, trace_key, trace_digest
            ):
                raise ArtifactFileConflictError(
                    "authoritative paired-rotation artifact is missing or corrupt"
                )
            self.artifact_store.cleanup_staged(
                self.tenant_id, rotation_id, evidence_key,
                expected_sha256=evidence_digest,
            )
            self.artifact_store.cleanup_staged(
                self.tenant_id, rotation_id, trace_key,
                expected_sha256=trace_digest,
            )
            self.artifact_store.cleanup_staged(
                self.tenant_id, rotation_id, manifest_key,
                expected_sha256=current_head.paired_head_sha256,
            )
            return False

        evidence_prior_checkpoint = current_head.evidence_checkpoint
        trace_prior_checkpoint = current_head.trace_checkpoint
        manifest_key = f"rotation-manifests/{rotation_id}.json"
        manifest_bytes = paired_rotation_manifest_bytes(
            tenant_id=self.tenant_id,
            rotation_id=rotation_id,
            expected_prior_head_sha256=expected_prior_head_sha256,
            evidence_prior_checkpoint=evidence_prior_checkpoint,
            evidence_target_checkpoint=evidence_target_checkpoint,
            evidence_artifact_sha256=evidence_digest,
            evidence_artifact_key=evidence_key,
            trace_prior_checkpoint=trace_prior_checkpoint,
            trace_target_checkpoint=trace_target_checkpoint,
            trace_artifact_sha256=trace_digest,
            trace_artifact_key=trace_key,
        )
        manifest_digest = hashlib.sha256(manifest_bytes).hexdigest()
        if pair_manifest_sha256 is not None and pair_manifest_sha256 != manifest_digest:
            raise ValueError("paired rotation manifest digest does not match its canonical content")

        self.artifact_store.stage(
            self.tenant_id, rotation_id, evidence_key, evidence_source,
            expected_sha256=evidence_digest,
        )
        self.artifact_store.stage(
            self.tenant_id, rotation_id, trace_key, trace_source,
            expected_sha256=trace_digest,
        )
        self.artifact_store.stage_bytes(
            self.tenant_id,
            rotation_id,
            manifest_key,
            manifest_bytes,
            expected_sha256=manifest_digest,
        )

        self.store.stage_paired_rotation_intent(
            token,
            rotation_id=rotation_id,
            expected_prior_head_sha256=expected_prior_head_sha256,
            evidence_target_checkpoint=evidence_target_checkpoint,
            trace_target_checkpoint=trace_target_checkpoint,
            evidence_artifact_sha256=evidence_digest,
            evidence_artifact_key=evidence_key,
            trace_artifact_sha256=trace_digest,
            trace_artifact_key=trace_key,
            pair_manifest_sha256=manifest_digest,
        )

        self.artifact_store.publish(
            self.tenant_id, rotation_id, evidence_key,
            expected_sha256=evidence_digest,
        )
        self.artifact_store.publish(
            self.tenant_id, rotation_id, trace_key,
            expected_sha256=trace_digest,
        )
        self.artifact_store.publish(
            self.tenant_id, rotation_id, manifest_key,
            expected_sha256=manifest_digest,
        )
        if not self.artifact_store.verify_published(
            self.tenant_id, evidence_key, evidence_digest
        ) or not self.artifact_store.verify_published(
            self.tenant_id, trace_key, trace_digest
        ) or not self.artifact_store.verify_published(
            self.tenant_id, manifest_key, manifest_digest
        ):
            raise RuntimeError("paired rotation artifacts and manifest failed post-publication verification")

        advanced = self.store.publish_paired_rotation_head(
            token,
            rotation_id=rotation_id,
            verified_evidence_sha256=evidence_digest,
            verified_trace_sha256=trace_digest,
        )
        head = self.store.get_paired_rotation_head(token)
        if head.last_rotation_id != rotation_id or (
            head.paired_head_sha256 != manifest_digest
        ):
            raise RuntimeError("paired rotation is not the authoritative published head")

        self.artifact_store.cleanup_staged(
            self.tenant_id, rotation_id, evidence_key,
            expected_sha256=evidence_digest,
        )
        self.artifact_store.cleanup_staged(
            self.tenant_id, rotation_id, trace_key,
            expected_sha256=trace_digest,
        )
        self.artifact_store.cleanup_staged(
            self.tenant_id, rotation_id, manifest_key,
            expected_sha256=manifest_digest,
        )
        return advanced

    def _ensure_published(
        self, rotation_id: str, artifact_key: str, expected_sha256: str
    ) -> None:
        published = self.artifact_store.published_path(
            self.tenant_id, artifact_key
        )
        staged = self.artifact_store.staged_path(
            self.tenant_id, rotation_id, artifact_key
        )
        if published.exists() or published.is_symlink():
            if not self.artifact_store.verify_published(
                self.tenant_id, artifact_key, expected_sha256
            ):
                raise ArtifactFileConflictError(
                    "published paired artifact is unsafe or has conflicting bytes"
                )
            return
        if staged.exists() or staged.is_symlink():
            if not self.artifact_store.verify_staged(
                self.tenant_id, rotation_id, artifact_key, expected_sha256
            ):
                raise ArtifactFileConflictError(
                    "staged paired artifact is unsafe or has conflicting bytes"
                )
            self.artifact_store.publish(
                self.tenant_id,
                rotation_id,
                artifact_key,
                expected_sha256=expected_sha256,
            )
            if not self.artifact_store.verify_published(
                self.tenant_id, artifact_key, expected_sha256
            ):
                raise ArtifactFileConflictError(
                    "published paired artifact failed digest verification"
                )
            return
        raise FileNotFoundError(
            "paired rotation has neither a staged nor published artifact"
        )

    def _ensure_manifest_published(self, intent: PostgresPairedRotationIntent) -> None:
        manifest_key = f"rotation-manifests/{intent.rotation_id}.json"
        manifest_bytes = paired_rotation_manifest_bytes(
            tenant_id=intent.tenant_id,
            rotation_id=intent.rotation_id,
            expected_prior_head_sha256=intent.expected_prior_head_sha256,
            evidence_prior_checkpoint=intent.evidence_prior_checkpoint,
            evidence_target_checkpoint=intent.evidence_target_checkpoint,
            evidence_artifact_sha256=intent.evidence_artifact_sha256,
            evidence_artifact_key=intent.evidence_artifact_key,
            trace_prior_checkpoint=intent.trace_prior_checkpoint,
            trace_target_checkpoint=intent.trace_target_checkpoint,
            trace_artifact_sha256=intent.trace_artifact_sha256,
            trace_artifact_key=intent.trace_artifact_key,
        )
        if hashlib.sha256(manifest_bytes).hexdigest() != intent.pair_manifest_sha256:
            raise ValueError("pending paired-rotation manifest digest is inconsistent")

        published = self.artifact_store.published_path(intent.tenant_id, manifest_key)
        if published.exists() or published.is_symlink():
            if not self.artifact_store.verify_published(
                intent.tenant_id, manifest_key, intent.pair_manifest_sha256
            ):
                raise ArtifactFileConflictError(
                    "published paired-rotation manifest is unsafe or conflicting"
                )
            return

        # The manifest is fully derivable from the fenced database intent. If
        # its staging file was lost, rebuild only these canonical bytes.
        self.artifact_store.stage_bytes(
            intent.tenant_id,
            intent.rotation_id,
            manifest_key,
            manifest_bytes,
            expected_sha256=intent.pair_manifest_sha256,
        )
        self.artifact_store.publish(
            intent.tenant_id,
            intent.rotation_id,
            manifest_key,
            expected_sha256=intent.pair_manifest_sha256,
        )
        if not self.artifact_store.verify_published(
            intent.tenant_id, manifest_key, intent.pair_manifest_sha256
        ):
            raise ArtifactFileConflictError(
                "published paired-rotation manifest failed digest verification"
            )

    def reconcile_pending(self) -> PairedRotationReconciliationReport:
        """Resume durable pair intents after restart using the current fenced owner.

        Only complete, digest-verified pairs can advance the PostgreSQL head.
        Stale reservations are superseded by the store transaction; missing or
        conflicting bytes never become authoritative.
        """
        token = self._token()
        published: list[str] = []
        superseded: list[str] = []
        pending: list[str] = []
        failed: list[str] = []
        corrupt: list[str] = []

        intents = self.store.list_pending_paired_rotation_intents(token)
        for intent in intents:
            if (
                intent.authority_epoch != token.authority_epoch
                or intent.generation != token.generation
                or intent.owner_id != token.owner_id
            ):
                # The store validates the replacement token, then atomically
                # marks this old reservation superseded and releases its head.
                self.store.publish_paired_rotation_head(
                    token,
                    rotation_id=intent.rotation_id,
                    verified_evidence_sha256=intent.evidence_artifact_sha256,
                    verified_trace_sha256=intent.trace_artifact_sha256,
                )
                superseded.append(intent.rotation_id)
                continue

            try:
                self._ensure_published(
                    intent.rotation_id,
                    intent.evidence_artifact_key,
                    intent.evidence_artifact_sha256,
                )
                self._ensure_published(
                    intent.rotation_id,
                    intent.trace_artifact_key,
                    intent.trace_artifact_sha256,
                )
                self._ensure_manifest_published(intent)
                self.store.publish_paired_rotation_head(
                    token,
                    rotation_id=intent.rotation_id,
                    verified_evidence_sha256=intent.evidence_artifact_sha256,
                    verified_trace_sha256=intent.trace_artifact_sha256,
                )
                head = self.store.get_paired_rotation_head(token)
                if (
                    head.last_rotation_id == intent.rotation_id
                    and head.paired_head_sha256 == intent.pair_manifest_sha256
                ):
                    published.append(intent.rotation_id)
                    self.artifact_store.cleanup_staged(
                        self.tenant_id,
                        intent.rotation_id,
                        intent.evidence_artifact_key,
                        expected_sha256=intent.evidence_artifact_sha256,
                    )
                    self.artifact_store.cleanup_staged(
                        self.tenant_id,
                        intent.rotation_id,
                        intent.trace_artifact_key,
                        expected_sha256=intent.trace_artifact_sha256,
                    )
                    self.artifact_store.cleanup_staged(
                        self.tenant_id,
                        intent.rotation_id,
                        f"rotation-manifests/{intent.rotation_id}.json",
                        expected_sha256=intent.pair_manifest_sha256,
                    )
                else:
                    superseded.append(intent.rotation_id)
            except StaleOwnerError:
                raise
            except FileNotFoundError:
                pending.append(intent.rotation_id)
            except (ArtifactFileConflictError, ValueError):
                failed.append(intent.rotation_id)
                corrupt.append(intent.rotation_id)
            except (ArtifactHeadConflictError, OSError):
                pending.append(intent.rotation_id)

        staged_ids = set(self.artifact_store.staged_event_ids(self.tenant_id))
        orphan_ids = staged_ids - set(pending) - set(failed)
        return PairedRotationReconciliationReport(
            published_rotation_ids=tuple(sorted(set(published))),
            superseded_rotation_ids=tuple(sorted(set(superseded))),
            pending_rotation_ids=tuple(sorted(set(pending))),
            failed_rotation_ids=tuple(sorted(set(failed))),
            corrupt_rotation_ids=tuple(sorted(set(corrupt))),
            orphan_rotation_ids=tuple(sorted(orphan_ids)),
        )


def _serialize_snapshot_tail(
    stream: str,
    snapshot: JournalTail,
) -> tuple[bytes, tuple[int, str]]:
    """Validate and canonically encode one unarchived PostgreSQL journal tail."""
    checkpoint_sequence, checkpoint_sha256, records = snapshot
    sequence = checkpoint_sequence
    previous_sha256 = checkpoint_sha256
    lines: list[str] = []
    for (
        record_sequence,
        record_id,
        payload,
        record_sha256,
        recorded_previous_sha256,
        entry_sha256,
    ) in records:
        if record_sequence != sequence + 1:
            raise RuntimeError(f"{stream} journal snapshot has a sequence gap")
        if recorded_previous_sha256 != previous_sha256:
            raise RuntimeError(f"{stream} journal snapshot has a broken hash chain")
        if canonical_payload(payload)[1] != record_sha256:
            raise RuntimeError(f"{stream} journal snapshot record digest is invalid")
        expected_entry_sha256 = journal_entry_digest(
            stream,
            record_sequence,
            record_id,
            record_sha256,
            recorded_previous_sha256,
        )
        if expected_entry_sha256 != entry_sha256:
            raise RuntimeError(f"{stream} journal snapshot entry digest is invalid")
        lines.append(
            json.dumps(
                {
                    "schema_version": 1,
                    "stream": stream,
                    "sequence": record_sequence,
                    "record_id": record_id,
                    "payload": payload,
                    "record_sha256": record_sha256,
                    "previous_sha256": recorded_previous_sha256,
                    "entry_sha256": entry_sha256,
                },
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            )
        )
        sequence = record_sequence
        previous_sha256 = entry_sha256
    encoded = ("\n".join(lines) + ("\n" if lines else "")).encode("utf-8")
    return encoded, (sequence, previous_sha256)


class PostgresPairedRotationCoordinator:
    """Create coherent paired snapshots and publish them behind one fenced head."""

    def __init__(
        self,
        store: _PairedRotationStore,
        token_provider: Callable[[], FencingToken],
        artifact_store: FilesystemArtifactStore,
        publisher: PostgresPairedRotationPublisher,
        *,
        tenant_id: str,
    ) -> None:
        if not tenant_id.strip():
            raise ValueError("tenant_id must not be empty")
        self.store = store
        self.token_provider = token_provider
        self.artifact_store = artifact_store
        self.publisher = publisher
        self.tenant_id = tenant_id

    def rotate(self) -> PostgresPairedRotationReport:
        """Rotate both current PostgreSQL journal tails as one authoritative pair.

        The database snapshot is coherent across Evidence and DecisionTrace.
        Immutable artifacts are staged outside PostgreSQL; only the fenced
        paired-head transaction makes them authoritative. The embedded SQLite
        coordinator and its active-file replacement path are never invoked.
        """
        reconciliation = self.publisher.reconcile_pending()
        if (
            reconciliation.pending_rotation_ids
            or reconciliation.failed_rotation_ids
            or reconciliation.corrupt_rotation_ids
        ):
            raise RuntimeError(
                "cannot start a new paired rotation while prior intents are unresolved"
            )
        head = self.publisher.verify_authoritative_head()
        token = self.token_provider()
        if token.tenant_id != self.tenant_id:
            raise ValueError("paired rotation token belongs to another tenant")
        snapshots: PairedJournalSnapshot = self.store.read_paired_journal_snapshot(token)
        if set(snapshots) != {"evidence", "decision_trace"}:
            raise RuntimeError("paired PostgreSQL snapshot must contain both journal streams")
        evidence_snapshot = snapshots["evidence"]
        trace_snapshot = snapshots["decision_trace"]
        if (
            (evidence_snapshot[0], evidence_snapshot[1]) != head.evidence_checkpoint
            or (trace_snapshot[0], trace_snapshot[1]) != head.trace_checkpoint
        ):
            raise ArtifactHeadConflictError(
                "paired journal snapshot checkpoints changed relative to the authoritative head"
            )
        evidence_bytes, evidence_target_checkpoint = _serialize_snapshot_tail(
            "evidence", evidence_snapshot
        )
        trace_bytes, trace_target_checkpoint = _serialize_snapshot_tail(
            "decision_trace", trace_snapshot
        )
        if not evidence_snapshot[2] and not trace_snapshot[2]:
            return PostgresPairedRotationReport(
                rotated=False,
                rotation_id=None,
                evidence_checkpoint=head.evidence_checkpoint,
                trace_checkpoint=head.trace_checkpoint,
                paired_head_sha256=head.paired_head_sha256,
                reconciliation=reconciliation,
            )

        rotation_id = uuid4().hex
        tenant_root = self.artifact_store.tenant_root(self.tenant_id)
        evidence_target = (
            tenant_root / "journal-segments" / "evidence" / f"rotation-{rotation_id}.jsonl"
        )
        trace_target = (
            tenant_root / "journal-segments" / "decision-trace" / f"rotation-{rotation_id}.jsonl"
        )
        with tempfile.TemporaryDirectory(
            prefix="d2d-paired-rotation-", dir=self.artifact_store.root
        ) as temporary:
            temporary_root = Path(temporary)
            evidence_source = temporary_root / "evidence.jsonl"
            trace_source = temporary_root / "decision-trace.jsonl"
            evidence_source.write_bytes(evidence_bytes)
            trace_source.write_bytes(trace_bytes)
            self.publisher.publish_pair(
                rotation_id=rotation_id,
                expected_prior_head_sha256=head.paired_head_sha256,
                evidence_source=evidence_source,
                evidence_target=evidence_target,
                evidence_target_checkpoint=evidence_target_checkpoint,
                trace_source=trace_source,
                trace_target=trace_target,
                trace_target_checkpoint=trace_target_checkpoint,
            )

        published_head = self.publisher.verify_authoritative_head()
        if (
            published_head.last_rotation_id != rotation_id
            or published_head.evidence_checkpoint != evidence_target_checkpoint
            or published_head.trace_checkpoint != trace_target_checkpoint
        ):
            raise RuntimeError("paired PostgreSQL rotation did not reach its expected authoritative head")
        return PostgresPairedRotationReport(
            rotated=True,
            rotation_id=rotation_id,
            evidence_checkpoint=published_head.evidence_checkpoint,
            trace_checkpoint=published_head.trace_checkpoint,
            paired_head_sha256=published_head.paired_head_sha256,
            reconciliation=reconciliation,
        )

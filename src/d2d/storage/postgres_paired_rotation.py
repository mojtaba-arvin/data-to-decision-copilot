"""Fenced publication of Evidence and DecisionTrace archive pairs.

The filesystem is deliberately treated as an immutable artifact transport. The
PostgreSQL paired-rotation head is the only authority that makes a pair visible.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

from d2d.storage.postgres import FencingToken
from d2d.storage.postgres_outbox import FilesystemArtifactStore


class _PairedRotationHead(Protocol):
    @property
    def last_rotation_id(self) -> str | None: ...

    @property
    def paired_head_sha256(self) -> str: ...


class _PairedRotationStore(Protocol):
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

    def get_paired_rotation_head(self, token: FencingToken) -> _PairedRotationHead: ...



def _digest(path: Path) -> str:
    if path.is_symlink() or not path.is_file():
        raise ValueError("paired rotation source must be a regular file")
    value = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(chunk)
    return value.hexdigest()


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
        pair_manifest_sha256: str,
    ) -> bool:
        """Idempotently stage, publish, verify, and atomically acknowledge a pair.

        A crash after either filesystem publication is safe: retrying with the
        same rotation identity verifies/reuses immutable bytes, then advances
        the authoritative paired head only after both files are present.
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

        self.artifact_store.stage(
            self.tenant_id, rotation_id, evidence_key, evidence_source,
            expected_sha256=evidence_digest,
        )
        self.artifact_store.stage(
            self.tenant_id, rotation_id, trace_key, trace_source,
            expected_sha256=trace_digest,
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
            pair_manifest_sha256=pair_manifest_sha256,
        )

        self.artifact_store.publish(
            self.tenant_id, rotation_id, evidence_key,
            expected_sha256=evidence_digest,
        )
        self.artifact_store.publish(
            self.tenant_id, rotation_id, trace_key,
            expected_sha256=trace_digest,
        )
        if not self.artifact_store.verify_published(
            self.tenant_id, evidence_key, evidence_digest
        ) or not self.artifact_store.verify_published(
            self.tenant_id, trace_key, trace_digest
        ):
            raise RuntimeError("paired rotation artifacts failed post-publication verification")

        advanced = self.store.publish_paired_rotation_head(
            token,
            rotation_id=rotation_id,
            verified_evidence_sha256=evidence_digest,
            verified_trace_sha256=trace_digest,
        )
        head = self.store.get_paired_rotation_head(token)
        if head.last_rotation_id != rotation_id or (
            head.paired_head_sha256 != pair_manifest_sha256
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
        return advanced

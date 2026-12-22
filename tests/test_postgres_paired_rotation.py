from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

import d2d.storage.postgres_adapters as postgres_adapters
from d2d.core.contracts import Confidence, Decision, DecisionClaim
from d2d.core.decision_trace import create_decision_trace
from d2d.core.evidence import create_execution_evidence
from d2d.core.evidence_store import SQLiteEvidenceStore
from d2d.core.sql_executor import QueryResult
from d2d.storage.postgres import (
    GENESIS,
    ArtifactHeadConflictError,
    FencingToken,
    PostgresFencedStore,
    PostgresPairedRotationIntent,
    canonical_payload,
    journal_entry_digest,
)
from d2d.storage.postgres_outbox import ArtifactFileConflictError, FilesystemArtifactStore
from d2d.storage.postgres_paired_rotation import (
    PairedJournalSnapshot,
    PostgresPairedRotationCoordinator,
    PostgresPairedRotationPublisher,
    paired_rotation_manifest_bytes,
)


@dataclass(frozen=True)
class _Head:
    last_rotation_id: str | None
    paired_head_sha256: str
    evidence_checkpoint: tuple[int, str]
    trace_checkpoint: tuple[int, str]


class _Store:
    def __init__(self, token: FencingToken, *, fail_first_ack: bool = False) -> None:
        self.token = token
        self.fail_first_ack = fail_first_ack
        self.intent: dict[str, Any] | None = None
        self.last_rotation_id: str | None = None
        self.paired_head_sha256 = "0" * 64
        self.evidence_checkpoint = (0, GENESIS)
        self.trace_checkpoint = (0, GENESIS)
        self.prior_evidence_checkpoint = (0, GENESIS)
        self.prior_trace_checkpoint = (0, GENESIS)
        self.ack_attempts = 0
        self.snapshot: PairedJournalSnapshot = {
            "evidence": (0, GENESIS, []),
            "decision_trace": (0, GENESIS, []),
        }

    def read_paired_journal_snapshot(
        self, token: FencingToken
    ) -> PairedJournalSnapshot:
        assert token == self.token
        return self.snapshot

    def list_pending_paired_rotation_intents(
        self, token: FencingToken
    ) -> list[PostgresPairedRotationIntent]:
        assert token == self.token
        if self.intent is None or self.last_rotation_id == self.intent["rotation_id"]:
            return []
        values = self.intent
        return [
            PostgresPairedRotationIntent(
                rotation_id=str(values["rotation_id"]),
                tenant_id=token.tenant_id,
                authority_epoch=token.authority_epoch,
                generation=token.generation,
                owner_id=token.owner_id,
                expected_prior_head_sha256=str(values["expected_prior_head_sha256"]),
                evidence_prior_checkpoint=self.prior_evidence_checkpoint,
                trace_prior_checkpoint=self.prior_trace_checkpoint,
                evidence_target_checkpoint=values["evidence_target_checkpoint"],
                trace_target_checkpoint=values["trace_target_checkpoint"],
                evidence_artifact_sha256=str(values["evidence_artifact_sha256"]),
                evidence_artifact_key=str(values["evidence_artifact_key"]),
                trace_artifact_sha256=str(values["trace_artifact_sha256"]),
                trace_artifact_key=str(values["trace_artifact_key"]),
                pair_manifest_sha256=str(values["pair_manifest_sha256"]),
                status="pending",
            )
        ]

    def stage_paired_rotation_intent(self, token: FencingToken, **values: Any) -> bool:
        assert token == self.token
        if self.intent is not None:
            assert self.intent == values
            return False
        self.prior_evidence_checkpoint = self.evidence_checkpoint
        self.prior_trace_checkpoint = self.trace_checkpoint
        self.intent = values
        return True

    def publish_paired_rotation_head(
        self,
        token: FencingToken,
        *,
        rotation_id: str,
        verified_evidence_sha256: str,
        verified_trace_sha256: str,
    ) -> bool:
        assert token == self.token
        assert self.intent is not None
        assert self.intent["evidence_artifact_sha256"] == verified_evidence_sha256
        assert self.intent["trace_artifact_sha256"] == verified_trace_sha256
        self.ack_attempts += 1
        if self.fail_first_ack and self.ack_attempts == 1:
            raise OSError("simulated lost acknowledgement")
        self.last_rotation_id = rotation_id
        self.paired_head_sha256 = str(self.intent["pair_manifest_sha256"])
        self.evidence_checkpoint = self.intent["evidence_target_checkpoint"]
        self.trace_checkpoint = self.intent["trace_target_checkpoint"]
        return True

    def get_paired_rotation_head(self, token: FencingToken) -> _Head:
        assert token == self.token
        return _Head(
            last_rotation_id=self.last_rotation_id,
            paired_head_sha256=self.paired_head_sha256,
            evidence_checkpoint=self.evidence_checkpoint,
            trace_checkpoint=self.trace_checkpoint,
        )


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _publish(
    publisher: PostgresPairedRotationPublisher,
    root: Path,
    evidence: Path,
    trace: Path,
    *,
    rotation_id: str = "rotation-1",
) -> bool:
    return publisher.publish_pair(
        rotation_id=rotation_id,
        expected_prior_head_sha256="0" * 64,
        evidence_source=evidence,
        evidence_target=root / "tenant-a" / "evidence" / "segment.bin",
        evidence_target_checkpoint=(3, "1" * 64),
        trace_source=trace,
        trace_target=root / "tenant-a" / "trace" / "segment.bin",
        trace_target_checkpoint=(2, "2" * 64),
        pair_manifest_sha256=None,
    )


def test_postgres_adapter_startup_reconciles_and_verifies_paired_head(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = FencingToken("tenant-a", uuid4(), 1, uuid4())

    class _Store:
        def apply_schema(self) -> None:
            return None

        def initialize_or_acquire_fence(self, **kwargs: Any) -> FencingToken:
            return token

        def list_pending_paired_rotation_intents(
            self, supplied_token: FencingToken
        ) -> list[Any]:
            assert supplied_token == token
            return []

        def get_paired_rotation_head(self, supplied_token: FencingToken) -> _Head:
            assert supplied_token == token
            return _Head(
                last_rotation_id=None,
                paired_head_sha256="0" * 64,
                evidence_checkpoint=(0, GENESIS),
                trace_checkpoint=(0, GENESIS),
            )

    class _LeaseKeeper:
        def __init__(
            self, store: object, initial_token: FencingToken, *, lease_seconds: int
        ) -> None:
            assert initial_token == token
            assert lease_seconds == 30
            self.closed = False

        def current_token(self) -> FencingToken:
            return token

        def close(self) -> None:
            self.closed = True

    store = _Store()

    def fake_store_factory(dsn: str) -> _Store:
        assert dsn == "postgresql://test.invalid/d2d"
        return store

    monkeypatch.setattr(
        postgres_adapters, "PostgresFencedStore", fake_store_factory
    )
    monkeypatch.setattr(postgres_adapters, "PostgresLeaseKeeper", _LeaseKeeper)

    adapters = postgres_adapters.create_postgres_storage_adapters(
        "postgresql://test.invalid/d2d",
        tenant_id="tenant-a",
        artifact_root=tmp_path / "artifacts",
    )

    assert adapters.paired_rotation_publisher is not None
    assert adapters.verify_paired_rotation_head().last_rotation_id is None
    adapters.close()


def test_postgres_rotation_coordinator_publishes_one_coherent_pair(
    tmp_path: Path,
) -> None:
    token = FencingToken("tenant-a", uuid4(), 1, uuid4())
    store = _Store(token)
    payload = {"evidence_id": "ev-1", "result": {"rows": [[1]]}}
    record_sha256 = canonical_payload(payload)[1]
    entry_sha256 = journaljournal_entry_digest(
        "evidence", 1, "ev-1", record_sha256, GENESIS
    )
    store.snapshot = {
        "evidence": (
            0,
            GENESIS,
            [(1, "ev-1", payload, record_sha256, GENESIS, entry_sha256)],
        ),
        "decision_trace": (0, GENESIS, []),
    }
    artifacts = FilesystemArtifactStore(tmp_path / "artifacts")
    publisher = PostgresPairedRotationPublisher(
        store, lambda: token, artifacts, tenant_id="tenant-a"
    )
    coordinator = PostgresPairedRotationCoordinator(
        store, lambda: token, artifacts, publisher, tenant_id="tenant-a"
    )

    report = coordinator.rotate()

    assert report.rotated is True
    assert report.rotation_id is not None
    assert report.evidence_checkpoint == (1, entry_sha256)
    assert report.trace_checkpoint == (0, GENESIS)
    assert store.last_rotation_id == report.rotation_id
    evidence_key = (
        f"journal-segments/evidence/rotation-{report.rotation_id}.jsonl"
    )
    trace_key = (
        f"journal-segments/decision-trace/rotation-{report.rotation_id}.jsonl"
    )
    evidence_path = artifacts.published_path("tenant-a", evidence_key)
    trace_path = artifacts.published_path("tenant-a", trace_key)
    manifest_path = artifacts.published_path(
        "tenant-a", f"rotation-manifests/{report.rotation_id}.json"
    )
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert json.loads(evidence_path.read_text(encoding="utf-8"))["entry_sha256"] == entry_sha256
    assert manifest["artifacts"]["evidence"]["sha256"] == hashlib.sha256(
        evidence_path.read_bytes()
    ).hexdigest()
    assert manifest["artifacts"]["decision_trace"]["sha256"] == hashlib.sha256(
        trace_path.read_bytes()
    ).hexdigest()
    assert trace_path.read_bytes() == b""


def test_postgres_rotation_coordinator_returns_noop_for_empty_tails(
    tmp_path: Path,
) -> None:
    token = FencingToken("tenant-a", uuid4(), 1, uuid4())
    store = _Store(token)
    artifacts = FilesystemArtifactStore(tmp_path / "artifacts")
    publisher = PostgresPairedRotationPublisher(
        store, lambda: token, artifacts, tenant_id="tenant-a"
    )
    coordinator = PostgresPairedRotationCoordinator(
        store, lambda: token, artifacts, publisher, tenant_id="tenant-a"
    )

    report = coordinator.rotate()

    assert report.rotated is False
    assert report.rotation_id is None
    assert report.evidence_checkpoint == (0, GENESIS)
    assert report.trace_checkpoint == (0, GENESIS)


def test_postgres_rotation_coordinator_rejects_broken_snapshot_chain(
    tmp_path: Path,
) -> None:
    token = FencingToken("tenant-a", uuid4(), 1, uuid4())
    store = _Store(token)
    payload = {"evidence_id": "ev-1"}
    record_sha256 = canonical_payload(payload)[1]
    entry_sha256 = _entry_digest(
        "evidence", 1, "ev-1", record_sha256, "f" * 64
    )
    store.snapshot = {
        "evidence": (
            0,
            GENESIS,
            [(1, "ev-1", payload, record_sha256, "f" * 64, entry_sha256)],
        ),
        "decision_trace": (0, GENESIS, []),
    }
    artifacts = FilesystemArtifactStore(tmp_path / "artifacts")
    publisher = PostgresPairedRotationPublisher(
        store, lambda: token, artifacts, tenant_id="tenant-a"
    )
    coordinator = PostgresPairedRotationCoordinator(
        store, lambda: token, artifacts, publisher, tenant_id="tenant-a"
    )

    with pytest.raises(RuntimeError, match="broken hash chain"):
        coordinator.rotate()

    assert store.last_rotation_id is None


def test_verify_authoritative_paired_head_accepts_genesis(tmp_path: Path) -> None:
    token = FencingToken("tenant-a", uuid4(), 1, uuid4())
    store = _Store(token)
    artifacts = FilesystemArtifactStore(tmp_path / "artifacts")
    publisher = PostgresPairedRotationPublisher(
        store, lambda: token, artifacts, tenant_id="tenant-a"
    )

    head = publisher.verify_authoritative_head()

    assert head.last_rotation_id is None
    assert head.paired_head_sha256 == "0" * 64
    assert head.evidence_checkpoint == (0, GENESIS)
    assert head.trace_checkpoint == (0, GENESIS)


def test_verify_authoritative_paired_head_checks_manifest_and_artifacts(
    tmp_path: Path,
) -> None:
    token = FencingToken("tenant-a", uuid4(), 1, uuid4())
    store = _Store(token)
    artifacts = FilesystemArtifactStore(tmp_path / "artifacts")
    evidence = tmp_path / "evidence.bin"
    trace = tmp_path / "trace.bin"
    evidence.write_bytes(b"evidence segment")
    trace.write_bytes(b"trace segment")
    publisher = PostgresPairedRotationPublisher(
        store, lambda: token, artifacts, tenant_id="tenant-a"
    )

    _publish(publisher, artifacts.root, evidence, trace)

    head = publisher.verify_authoritative_head()

    assert head.last_rotation_id == "rotation-1"
    assert head.paired_head_sha256 == store.paired_head_sha256


def test_verify_authoritative_paired_head_rejects_corrupt_manifest(
    tmp_path: Path,
) -> None:
    token = FencingToken("tenant-a", uuid4(), 1, uuid4())
    store = _Store(token)
    artifacts = FilesystemArtifactStore(tmp_path / "artifacts")
    evidence = tmp_path / "evidence.bin"
    trace = tmp_path / "trace.bin"
    evidence.write_bytes(b"evidence segment")
    trace.write_bytes(b"trace segment")
    publisher = PostgresPairedRotationPublisher(
        store, lambda: token, artifacts, tenant_id="tenant-a"
    )
    _publish(publisher, artifacts.root, evidence, trace)
    manifest = artifacts.published_path(
        "tenant-a", "rotation-manifests/rotation-1.json"
    )
    manifest.chmod(0o600)
    manifest.write_text("{}", encoding="utf-8")

    with pytest.raises(ArtifactFileConflictError, match="manifest is missing or corrupt"):
        publisher.verify_authoritative_head()


def test_verify_authoritative_paired_head_rejects_missing_journal_artifact(
    tmp_path: Path,
) -> None:
    token = FencingToken("tenant-a", uuid4(), 1, uuid4())
    store = _Store(token)
    artifacts = FilesystemArtifactStore(tmp_path / "artifacts")
    evidence = tmp_path / "evidence.bin"
    trace = tmp_path / "trace.bin"
    evidence.write_bytes(b"evidence segment")
    trace.write_bytes(b"trace segment")
    publisher = PostgresPairedRotationPublisher(
        store, lambda: token, artifacts, tenant_id="tenant-a"
    )
    _publish(publisher, artifacts.root, evidence, trace)
    artifacts.published_path("tenant-a", "evidence/segment.bin").unlink()

    with pytest.raises(
        ArtifactFileConflictError,
        match="artifact or checkpoint is missing, corrupt, or inconsistent",
    ):
        publisher.verify_authoritative_head()


def test_paired_rotation_publishes_both_artifacts_before_advancing_head(
    tmp_path: Path,
) -> None:
    token = FencingToken("tenant-a", uuid4(), 1, uuid4())
    store = _Store(token)
    store.evidence_checkpoint = (1, "a" * 64)
    store.trace_checkpoint = (1, "b" * 64)
    artifacts = FilesystemArtifactStore(tmp_path / "artifacts")
    evidence = tmp_path / "evidence.bin"
    trace = tmp_path / "trace.bin"
    evidence.write_bytes(b"evidence segment")
    trace.write_bytes(b"trace segment")
    publisher = PostgresPairedRotationPublisher(
        store, lambda: token, artifacts, tenant_id="tenant-a"
    )

    assert _publish(publisher, artifacts.root, evidence, trace)
    assert artifacts.verify_published(
        "tenant-a", "evidence/segment.bin", _sha(evidence)
    )
    assert artifacts.verify_published("tenant-a", "trace/segment.bin", _sha(trace))
    assert store.last_rotation_id == "rotation-1"
    assert store.intent is not None
    assert store.intent is not None
    assert store.paired_head_sha256 == store.intent["pair_manifest_sha256"]
    manifest = json.loads(
        artifacts.published_path(
            "tenant-a", "rotation-manifests/rotation-1.json"
        ).read_text(encoding="utf-8")
    )
    assert manifest["artifacts"]["evidence"]["prior_checkpoint"] == {
        "sequence": 1,
        "sha256": "a" * 64,
    }
    assert manifest["artifacts"]["decision_trace"]["prior_checkpoint"] == {
        "sequence": 1,
        "sha256": "b" * 64,
    }


def test_paired_rotation_retry_recovers_after_first_publication_and_lost_ack(
    tmp_path: Path,
) -> None:
    token = FencingToken("tenant-a", uuid4(), 1, uuid4())
    store = _Store(token, fail_first_ack=True)
    artifacts = FilesystemArtifactStore(tmp_path / "artifacts")
    evidence = tmp_path / "evidence.bin"
    trace = tmp_path / "trace.bin"
    evidence.write_bytes(b"evidence segment")
    trace.write_bytes(b"trace segment")
    publisher = PostgresPairedRotationPublisher(
        store, lambda: token, artifacts, tenant_id="tenant-a"
    )

    with pytest.raises(OSError, match="lost acknowledgement"):
        _publish(publisher, artifacts.root, evidence, trace)

    assert artifacts.verify_published(
        "tenant-a", "evidence/segment.bin", _sha(evidence)
    )
    assert artifacts.verify_published("tenant-a", "trace/segment.bin", _sha(trace))

    assert _publish(publisher, artifacts.root, evidence, trace)
    assert store.ack_attempts == 2
    assert store.last_rotation_id == "rotation-1"
    assert store.intent is not None
    assert store.paired_head_sha256 == store.intent["pair_manifest_sha256"]


def test_paired_rotation_rejects_sources_that_are_not_regular_files(
    tmp_path: Path,
) -> None:
    token = FencingToken("tenant-a", uuid4(), 1, uuid4())
    store = _Store(token)
    artifacts = FilesystemArtifactStore(tmp_path / "artifacts")
    source = tmp_path / "missing.bin"
    publisher = PostgresPairedRotationPublisher(
        store, lambda: token, artifacts, tenant_id="tenant-a"
    )

    with pytest.raises(ValueError, match="regular file"):
        _publish(publisher, artifacts.root, source, source)
    assert store.intent is None


@pytest.mark.parametrize("fail_at", [1, 2, 3])
def test_paired_rotation_reconciles_pending_pair_after_process_restart(
    tmp_path: Path, fail_at: int
) -> None:
    class FailAtPublishStore(FilesystemArtifactStore):
        def __init__(self, root: Path, fail_at: int) -> None:
            super().__init__(root)
            self.fail_at = fail_at
            self.publish_calls = 0

        def publish(
            self,
            tenant_id: str,
            event_id: str,
            artifact_key: str,
            *,
            expected_sha256: str,
        ) -> bool:
            self.publish_calls += 1
            if self.publish_calls == self.fail_at:
                raise OSError("simulated crash during paired artifact publication")
            return super().publish(
                tenant_id,
                event_id,
                artifact_key,
                expected_sha256=expected_sha256,
            )

    token = FencingToken("tenant-a", uuid4(), 1, uuid4())
    store = _Store(token)
    artifacts = FailAtPublishStore(tmp_path / "artifacts", fail_at)
    evidence = tmp_path / "evidence.bin"
    trace = tmp_path / "trace.bin"
    evidence.write_bytes(b"evidence segment")
    trace.write_bytes(b"trace segment")
    publisher = PostgresPairedRotationPublisher(
        store, lambda: token, artifacts, tenant_id="tenant-a"
    )

    with pytest.raises(OSError, match="simulated crash"):
        _publish(publisher, artifacts.root, evidence, trace)

    assert store.last_rotation_id is None
    if fail_at == 3:
        # The manifest can be rebuilt from the committed, fenced DB intent.
        artifacts.staged_path(
            "tenant-a", "rotation-1", "rotation-manifests/rotation-1.json"
        ).unlink()

    report = publisher.reconcile_pending()

    assert report.published_rotation_ids == ("rotation-1",)
    assert report.pending_rotation_ids == ()
    assert report.failed_rotation_ids == ()
    assert store.last_rotation_id == "rotation-1"
    assert store.intent is not None
    assert store.paired_head_sha256 == store.intent["pair_manifest_sha256"]
    assert not artifacts.staged_path(
        "tenant-a", "rotation-1", "evidence/segment.bin"
    ).exists()
    assert not artifacts.staged_path(
        "tenant-a", "rotation-1", "trace/segment.bin"
    ).exists()
    assert not artifacts.staged_path(
        "tenant-a", "rotation-1", "rotation-manifests/rotation-1.json"
    ).exists()
    assert artifacts.verify_published(
        "tenant-a",
        "rotation-manifests/rotation-1.json",
        store.paired_head_sha256,
    )


def test_paired_rotation_reconciliation_rejects_corrupt_manifest(
    tmp_path: Path,
) -> None:
    class FailManifestPublishStore(FilesystemArtifactStore):
        def publish(
            self,
            tenant_id: str,
            event_id: str,
            artifact_key: str,
            *,
            expected_sha256: str,
        ) -> bool:
            if artifact_key.startswith("rotation-manifests/"):
                raise OSError("simulated interruption before manifest publication")
            return super().publish(
                tenant_id,
                event_id,
                artifact_key,
                expected_sha256=expected_sha256,
            )

    token = FencingToken("tenant-a", uuid4(), 1, uuid4())
    store = _Store(token)
    artifacts = FailManifestPublishStore(tmp_path / "artifacts")
    evidence = tmp_path / "evidence.bin"
    trace = tmp_path / "trace.bin"
    evidence.write_bytes(b"evidence segment")
    trace.write_bytes(b"trace segment")
    publisher = PostgresPairedRotationPublisher(
        store, lambda: token, artifacts, tenant_id="tenant-a"
    )

    with pytest.raises(OSError, match="before manifest publication"):
        _publish(publisher, artifacts.root, evidence, trace)
    assert store.last_rotation_id is None

    manifest_path = artifacts.published_path(
        "tenant-a", "rotation-manifests/rotation-1.json"
    )
    manifest_path.write_bytes(b"conflicting manifest bytes")
    report = publisher.reconcile_pending()

    assert report.failed_rotation_ids == ("rotation-1",)
    assert report.corrupt_rotation_ids == ("rotation-1",)
    assert report.orphan_rotation_ids == ()
    assert report.published_rotation_ids == ()
    assert store.last_rotation_id is None


def test_paired_rotation_reconciliation_reports_orphan_staging(
    tmp_path: Path,
) -> None:
    token = FencingToken("tenant-a", uuid4(), 1, uuid4())
    store = _Store(token)
    artifacts = FilesystemArtifactStore(tmp_path / "artifacts")
    content = b"staged without a durable PostgreSQL intent"
    digest = hashlib.sha256(content).hexdigest()
    artifacts.stage_bytes(
        "tenant-a",
        "orphan-rotation",
        "evidence/segment.bin",
        content,
        expected_sha256=digest,
    )
    publisher = PostgresPairedRotationPublisher(
        store, lambda: token, artifacts, tenant_id="tenant-a"
    )

    report = publisher.reconcile_pending()

    assert report.published_rotation_ids == ()
    assert report.pending_rotation_ids == ()
    assert report.failed_rotation_ids == ()
    assert report.corrupt_rotation_ids == ()
    assert report.orphan_rotation_ids == ("orphan-rotation",)


def test_paired_rotation_retry_after_authoritative_commit_is_idempotent(
    tmp_path: Path,
) -> None:
    token = FencingToken("tenant-a", uuid4(), 1, uuid4())
    store = _Store(token)
    artifacts = FilesystemArtifactStore(tmp_path / "artifacts")
    evidence = tmp_path / "evidence.bin"
    trace = tmp_path / "trace.bin"
    evidence.write_bytes(b"evidence segment")
    trace.write_bytes(b"trace segment")
    publisher = PostgresPairedRotationPublisher(
        store, lambda: token, artifacts, tenant_id="tenant-a"
    )

    assert _publish(publisher, artifacts.root, evidence, trace)
    assert not _publish(publisher, artifacts.root, evidence, trace)
    assert store.ack_attempts == 1
    assert store.last_rotation_id == "rotation-1"


def test_paired_rotation_rejects_mismatched_manifest_digest(
    tmp_path: Path,
) -> None:
    token = FencingToken("tenant-a", uuid4(), 1, uuid4())
    store = _Store(token)
    artifacts = FilesystemArtifactStore(tmp_path / "artifacts")
    evidence = tmp_path / "evidence.bin"
    trace = tmp_path / "trace.bin"
    evidence.write_bytes(b"evidence segment")
    trace.write_bytes(b"trace segment")
    publisher = PostgresPairedRotationPublisher(
        store, lambda: token, artifacts, tenant_id="tenant-a"
    )

    with pytest.raises(ValueError, match="manifest digest"):
        publisher.publish_pair(
            rotation_id="rotation-1",
            expected_prior_head_sha256=GENESIS,
            evidence_source=evidence,
            evidence_target=artifacts.root / "tenant-a" / "evidence" / "segment.bin",
            evidence_target_checkpoint=(3, "1" * 64),
            trace_source=trace,
            trace_target=artifacts.root / "tenant-a" / "trace" / "segment.bin",
            trace_target_checkpoint=(2, "2" * 64),
            pair_manifest_sha256="f" * 64,
        )
    assert store.intent is None


def test_paired_rotation_publisher_advances_real_postgres_head(
    tmp_path: Path,
) -> None:
    dsn = os.getenv("D2D_TEST_POSTGRES_DSN") or os.getenv("DATABASE_URL")
    if not dsn:
        pytest.skip("D2D_TEST_POSTGRES_DSN is not configured")

    tenant_id = f"paired-{uuid4().hex}"
    store = PostgresFencedStore(dsn)
    store.apply_schema()
    token = store.initialize_tenant(
        tenant_id=tenant_id,
        authority_epoch=uuid4(),
        owner_id=uuid4(),
        lease_seconds=120,
    )
    prior_head = store.get_paired_rotation_head(token)
    checkpoints = store.read_paired_journal_checkpoints(token)
    assert checkpoints == {
        "evidence": (0, GENESIS),
        "decision_trace": (0, GENESIS),
    }
    local_evidence = SQLiteEvidenceStore(tmp_path / "source-evidence.sqlite")
    evidence_item = create_execution_evidence(
        sql="SELECT 1 AS value",
        dialect="postgres",
        result=QueryResult(
            columns=("value",),
            rows=((1,),),
            captured_rows=1,
            output_bytes=8,
            truncated=False,
        ),
        source_id="test-source",
        schema_fingerprint="d" * 64,
        execution_ms=1.0,
    )
    local_evidence.append(evidence_item)
    decision = Decision(
        action="Review the result",
        rationale="The test evidence is available.",
        evidence_ids=(evidence_item.evidence_id,),
        confidence=Confidence.MEDIUM,
    )
    claim = DecisionClaim(
        claim_id="claim-1",
        statement="The test evidence is available.",
        evidence_ids=(evidence_item.evidence_id,),
    )
    trace_item = create_decision_trace(
        question="What should be reviewed?",
        decision=decision,
        claims=(claim,),
        planner_version="planner-test",
        policy_version="policy-test",
        evidence_store=local_evidence,
    )
    store.append_evidence(
        token, evidence_item.evidence_id, evidence_item.model_dump(mode="json")
    )
    store.append_decision_trace(
        token, trace_item.trace_id, trace_item.model_dump(mode="json")
    )
    evidence_record = store.list_journal_records(token, "evidence")[-1]
    trace_record = store.list_journal_records(token, "decision_trace")[-1]
    evidence_target_checkpoint = (evidence_record[0], evidence_record[5])
    trace_target_checkpoint = (trace_record[0], trace_record[5])
    evidence_snapshot = store.read_journal_snapshot(token, "evidence")
    trace_snapshot = store.read_journal_snapshot(token, "decision_trace")
    assert evidence_snapshot[0:2] == (0, GENESIS)
    assert trace_snapshot[0:2] == (0, GENESIS)
    assert len(evidence_snapshot[2]) == 1
    assert len(trace_snapshot[2]) == 1
    artifacts = FilesystemArtifactStore(tmp_path / "artifacts")
    tenant_root = artifacts.tenant_root(tenant_id)
    evidence_source = tmp_path / "evidence.bin"
    trace_source = tmp_path / "trace.bin"
    evidence_source.write_bytes(b"postgres-backed evidence segment")
    trace_source.write_bytes(b"postgres-backed decision trace segment")
    rotation_id = f"rotation-{uuid4().hex}"
    publisher = PostgresPairedRotationPublisher(
        store, lambda: token, artifacts, tenant_id=tenant_id
    )

    evidence_key = artifacts.artifact_key_for_target(
        tenant_id, tenant_root / "evidence" / "segment.bin"
    )
    trace_key = artifacts.artifact_key_for_target(
        tenant_id, tenant_root / "trace" / "segment.bin"
    )
    evidence_digest = _sha(evidence_source)
    trace_digest = _sha(trace_source)
    manifest_digest = hashlib.sha256(
        paired_rotation_manifest_bytes(
            tenant_id=tenant_id,
            rotation_id=rotation_id,
            expected_prior_head_sha256=prior_head.paired_head_sha256,
            evidence_prior_checkpoint=prior_head.evidence_checkpoint,
            evidence_target_checkpoint=evidence_target_checkpoint,
            evidence_artifact_sha256=evidence_digest,
            evidence_artifact_key=evidence_key,
            trace_prior_checkpoint=prior_head.trace_checkpoint,
            trace_target_checkpoint=trace_target_checkpoint,
            trace_artifact_sha256=trace_digest,
            trace_artifact_key=trace_key,
        )
    ).hexdigest()
    with pytest.raises(ArtifactHeadConflictError, match="current journal head"):
        store.stage_paired_rotation_intent(
            token,
            rotation_id=rotation_id,
            expected_prior_head_sha256=prior_head.paired_head_sha256,
            evidence_target_checkpoint=prior_head.evidence_checkpoint,
            trace_target_checkpoint=prior_head.trace_checkpoint,
            evidence_artifact_sha256=evidence_digest,
            evidence_artifact_key=evidence_key,
            trace_artifact_sha256=trace_digest,
            trace_artifact_key=trace_key,
            pair_manifest_sha256=manifest_digest,
        )
    store.stage_paired_rotation_intent(
        token,
        rotation_id=rotation_id,
        expected_prior_head_sha256=prior_head.paired_head_sha256,
        evidence_target_checkpoint=evidence_target_checkpoint,
        trace_target_checkpoint=trace_target_checkpoint,
        evidence_artifact_sha256=evidence_digest,
        evidence_artifact_key=evidence_key,
        trace_artifact_sha256=trace_digest,
        trace_artifact_key=trace_key,
        pair_manifest_sha256=manifest_digest,
    )
    pending = store.list_pending_paired_rotation_intents(token)
    assert len(pending) == 1
    assert pending[0].rotation_id == rotation_id
    assert (
        pending[0].evidence_target_checkpoint == evidence_target_checkpoint
    )
    assert (
        pending[0].trace_target_checkpoint == trace_target_checkpoint
    )
    assert pending[0].evidence_artifact_sha256 == evidence_digest
    assert pending[0].trace_artifact_sha256 == trace_digest

    assert publisher.publish_pair(
        rotation_id=rotation_id,
        expected_prior_head_sha256=prior_head.paired_head_sha256,
        evidence_source=evidence_source,
        evidence_target=tenant_root / "evidence" / "segment.bin",
        evidence_target_checkpoint=evidence_target_checkpoint,
        trace_source=trace_source,
        trace_target=tenant_root / "trace" / "segment.bin",
        trace_target_checkpoint=trace_target_checkpoint,
        pair_manifest_sha256=manifest_digest,
    )

    head = store.get_paired_rotation_head(token)
    assert head.last_rotation_id == rotation_id
    assert head.paired_head_sha256 == manifest_digest
    store.apply_schema()
    assert store.read_paired_journal_checkpoints(token) == {
        "evidence": evidence_target_checkpoint,
        "decision_trace": trace_target_checkpoint,
    }
    assert head.evidence_checkpoint == evidence_target_checkpoint
    assert head.trace_checkpoint == trace_target_checkpoint
    evidence_checkpoint, evidence_previous, evidence_tail = store.read_journal_snapshot(
        token, "evidence"
    )
    trace_checkpoint, trace_previous, trace_tail = store.read_journal_snapshot(
        token, "decision_trace"
    )
    assert (evidence_checkpoint, evidence_previous, evidence_tail) == (
        evidence_target_checkpoint[0],
        evidence_target_checkpoint[1],
        [],
    )
    assert (trace_checkpoint, trace_previous, trace_tail) == (
        trace_target_checkpoint[0],
        trace_target_checkpoint[1],
        [],
    )
    next_evidence_item = create_execution_evidence(
        sql="SELECT 2 AS value",
        dialect="postgres",
        result=QueryResult(
            columns=("value",),
            rows=((2,),),
            captured_rows=1,
            output_bytes=8,
            truncated=False,
        ),
        source_id="test-source",
        schema_fingerprint="d" * 64,
        execution_ms=1.0,
    )
    local_evidence.append(next_evidence_item)
    next_decision = Decision(
        action="Review the second result",
        rationale="The second test evidence is available.",
        evidence_ids=(next_evidence_item.evidence_id,),
        confidence=Confidence.MEDIUM,
    )
    next_claim = DecisionClaim(
        claim_id="claim-2",
        statement="The second test evidence is available.",
        evidence_ids=(next_evidence_item.evidence_id,),
    )
    next_trace_item = create_decision_trace(
        question="What should be reviewed next?",
        decision=next_decision,
        claims=(next_claim,),
        planner_version="planner-test",
        policy_version="policy-test",
        evidence_store=local_evidence,
    )
    store.append_evidence(
        token, next_evidence_item.evidence_id, next_evidence_item.model_dump(mode="json")
    )
    store.append_decision_trace(
        token, next_trace_item.trace_id, next_trace_item.model_dump(mode="json")
    )
    next_evidence = store.read_journal_snapshot(token, "evidence")
    next_trace = store.read_journal_snapshot(token, "decision_trace")
    assert next_evidence[0:2] == evidence_target_checkpoint
    assert len(next_evidence[2]) == 1
    assert next_evidence[2][0][0] == evidence_target_checkpoint[0] + 1
    assert next_evidence[2][0][4] == evidence_target_checkpoint[1]
    assert next_trace[0:2] == trace_target_checkpoint
    assert len(next_trace[2]) == 1
    assert next_trace[2][0][0] == trace_target_checkpoint[0] + 1
    assert next_trace[2][0][4] == trace_target_checkpoint[1]
    assert artifacts.verify_published(
        tenant_id, "evidence/segment.bin", hashlib.sha256(evidence_source.read_bytes()).hexdigest()
    )
    assert artifacts.verify_published(
        tenant_id, "trace/segment.bin", hashlib.sha256(trace_source.read_bytes()).hexdigest()
    )
    assert artifacts.verify_published(
        tenant_id, f"rotation-manifests/{rotation_id}.json", manifest_digest
    )


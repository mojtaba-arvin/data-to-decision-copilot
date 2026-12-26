"""Opt-in integration tests for PostgreSQL-authoritative tenant persistence."""
from __future__ import annotations

import asyncio
import hashlib
import importlib
import multiprocessing
import os
import queue
import select
import socket
import socketserver
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

import duckdb
import pytest

import d2d.storage.postgres_recovery as postgres_recovery_module
from d2d.application import build_service
from d2d.core.contracts import (
    Alternative,
    ClaimKind,
    Confidence,
    Decision,
    DecisionClaim,
    DecisionTrace,
    Evidence,
)
from d2d.core.decision_trace import create_decision_trace
from d2d.core.decision_trace_store import SQLiteDecisionTraceStore
from d2d.core.evidence import create_execution_evidence
from d2d.core.evidence_store import SQLiteEvidenceStore
from d2d.core.journal_archive import create_archive_manifest
from d2d.core.journal_chain import create_archive_segment_manifest
from d2d.core.journal_restore import restore_paired_journals
from d2d.core.sql_executor import QueryResult
from d2d.protocols import (
    EvidenceStore,
    QueryHistoryStore,
    TraceStore,
    require_adapter_capabilities,
)
from d2d.query_history import QueryHistoryItem, SQLiteQueryHistoryStore
from d2d.storage.postgres import (
    GENESIS,
    FencingToken,
    PostgresFencedStore,
    StaleOwnerError,
    canonical_payload,
)
from d2d.storage.postgres_adapters import (
    PostgresDecisionTraceStore,
    PostgresEvidenceStore,
    PostgresLeaseKeeper,
    PostgresQueryHistoryStore,
)
from d2d.storage.postgres_migration import (
    migrate_sqlite_journals_to_postgres,
    verify_postgres_runtime_sources,
)
from d2d.storage.postgres_outbox import (
    FilesystemArtifactStore,
    PostgresArtifactOutboxPublisher,
)
from d2d.storage.postgres_paired_rotation import (
    PostgresPairedRotationCoordinator,
    PostgresPairedRotationPublisher,
)
from d2d.storage.postgres_recovery import (
    create_postgres_recovery_bundle,
    restore_postgres_recovery_bundle,
    verify_postgres_recovery_bundle,
)

DSN = os.getenv("D2D_TEST_POSTGRES_DSN") or os.getenv("DATABASE_URL")
pytestmark = pytest.mark.skipif(not DSN, reason="D2D_TEST_POSTGRES_DSN is not configured")
StoreFixture = tuple[PostgresFencedStore, FencingToken, Any]


class _CommitAcknowledgementLoss:
    def __init__(self, transaction: Any, state: list[bool]) -> None:
        self._transaction = transaction
        self._state = state

    def __enter__(self) -> Any:
        return self._transaction.__enter__()

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> Any:
        result = self._transaction.__exit__(exc_type, exc, traceback)
        if exc_type is None and not self._state[0]:
            self._state[0] = True
            raise OSError("simulated lost acknowledgement after PostgreSQL commit")
        return result


class _CommitAcknowledgementLossConnection:
    def __init__(self, connection: Any, state: list[bool]) -> None:
        self._connection = connection
        self._state = state

    def transaction(self) -> _CommitAcknowledgementLoss:
        return _CommitAcknowledgementLoss(self._connection.transaction(), self._state)

    def cursor(self) -> Any:
        return self._connection.cursor()

    def close(self) -> None:
        self._connection.close()


def _connect() -> Any:
    if DSN is None:
        pytest.skip("D2D_TEST_POSTGRES_DSN is not configured")
    driver = importlib.import_module("psycopg")
    connect: Callable[..., Any] = driver.connect
    return connect(DSN)


@pytest.fixture
def store_and_token() -> Iterator[StoreFixture]:
    if DSN is None:
        pytest.skip("D2D_TEST_POSTGRES_DSN is not configured")
    try:
        driver = importlib.import_module("psycopg")
    except ImportError:
        pytest.skip("psycopg is not installed")
    store = PostgresFencedStore(DSN)
    store.apply_schema()
    tenant_id = f"test-{uuid4()}"
    token = store.initialize_tenant(
        tenant_id=tenant_id, authority_epoch=uuid4(), owner_id=uuid4(), lease_seconds=60
    )
    yield store, token, driver.errors.UniqueViolation



def make_evidence(value: int = 7) -> Evidence:
    return create_execution_evidence(
        sql=f"SELECT {value} AS value",
        dialect="duckdb",
        result=QueryResult(
            columns=("value",),
            rows=((value,),),
            captured_rows=1,
            output_bytes=20,
            truncated=False,
        ),
        source_id="postgres-test-source",
        schema_fingerprint="d" * 64,
        execution_ms=1.0,
    )


def make_trace(evidence_store: EvidenceStore, value: int = 7) -> DecisionTrace:
    evidence = make_evidence(value)
    evidence_store.append(evidence)
    decision = Decision(
        action="Review replenishment",
        rationale="Observed stock is below the configured threshold.",
        evidence_ids=(evidence.evidence_id,),
        confidence=Confidence.MEDIUM,
    )
    claim = DecisionClaim(
        claim_id=f"claim-{value}",
        statement="Observed stock is below the configured threshold.",
        evidence_ids=(evidence.evidence_id,),
    )
    return create_decision_trace(
        question="Which items need replenishment review?",
        decision=decision,
        claims=(claim,),
        planner_version="planner-1.2.0",
        policy_version="inventory-policy-3",
        evidence_store=evidence_store,
    )


def test_schema_is_repeatable_and_initial_authority_cannot_be_reset(
    store_and_token: StoreFixture,
) -> None:
    store, token, unique_violation = store_and_token
    store.apply_schema()
    with pytest.raises(unique_violation):
        store.initialize_tenant(
            tenant_id=token.tenant_id,
            authority_epoch=uuid4(),
            owner_id=uuid4(),
            lease_seconds=60,
        )
    with _connect() as connection:
        versions = [
            int(row[0])
            for row in connection.execute(
                "SELECT version FROM d2d_schema_migrations ORDER BY version"
            ).fetchall()
        ]
    assert versions == [1, 2, 3, 4, 5, 6]
    assert store.get_archive_head(token).head_sha256 == GENESIS
    paired_head = store.get_paired_rotation_head(token)
    assert paired_head.paired_head_sha256 == GENESIS
    assert paired_head.evidence_checkpoint == (0, GENESIS)
    assert paired_head.trace_checkpoint == (0, GENESIS)




def test_paired_journal_checkpoints_are_read_under_one_fenced_snapshot(
    store_and_token: StoreFixture,
) -> None:
    store, token, _ = store_and_token

    assert store.read_paired_journal_checkpoints(token) == {
        "decision_trace": (0, GENESIS),
        "evidence": (0, GENESIS),
    }

    with _connect() as connection:
        connection.execute(
            """
            UPDATE d2d_tenant_fence
            SET lease_expires_at = clock_timestamp() - INTERVAL '1 second'
            WHERE tenant_id = %s
            """,
            (token.tenant_id,),
        )

    replacement = store.acquire_fence(
        tenant_id=token.tenant_id, owner_id=uuid4(), lease_seconds=60
    )
    with pytest.raises(StaleOwnerError):
        store.read_paired_journal_checkpoints(token)
    assert store.read_paired_journal_checkpoints(replacement) == {
        "decision_trace": (0, GENESIS),
        "evidence": (0, GENESIS),
    }


def test_paired_journal_snapshot_reads_both_tails_under_one_fenced_snapshot(
    store_and_token: StoreFixture, tmp_path: Path
) -> None:
    store, token, _ = store_and_token
    local_evidence = SQLiteEvidenceStore(tmp_path / "trace-evidence.sqlite")
    evidence = make_evidence(43)
    local_evidence.append(evidence)
    decision = Decision(
        action="Review replenishment",
        rationale="Observed stock is below the configured threshold.",
        evidence_ids=(evidence.evidence_id,),
        confidence=Confidence.MEDIUM,
    )
    claim = DecisionClaim(
        claim_id="claim-43",
        statement="Observed stock is below the configured threshold.",
        evidence_ids=(evidence.evidence_id,),
    )
    trace = create_decision_trace(
        question="Which items need replenishment review?",
        decision=decision,
        claims=(claim,),
        planner_version="planner-1.2.0",
        policy_version="inventory-policy-3",
        evidence_store=local_evidence,
    )

    store.append_evidence(
        token, evidence.evidence_id, evidence.model_dump(mode="json")
    )
    store.append_decision_trace(
        token, trace.trace_id, trace.model_dump(mode="json")
    )

    snapshot = store.read_paired_journal_snapshot(token)
    assert snapshot["evidence"][:2] == (0, GENESIS)
    assert snapshot["decision_trace"][:2] == (0, GENESIS)
    assert len(snapshot["evidence"][2]) == 1
    assert len(snapshot["decision_trace"][2]) == 1
    assert snapshot["evidence"][2][0][0:2] == (1, evidence.evidence_id)
    assert snapshot["decision_trace"][2][0][0:2] == (1, trace.trace_id)

    with _connect() as connection:
        connection.execute(
            """
            UPDATE d2d_tenant_fence
            SET lease_expires_at = clock_timestamp() - INTERVAL '1 second'
            WHERE tenant_id = %s
            """,
            (token.tenant_id,),
        )
    replacement = store.acquire_fence(
        tenant_id=token.tenant_id, owner_id=uuid4(), lease_seconds=60
    )
    with pytest.raises(StaleOwnerError):
        store.read_paired_journal_snapshot(token)
    recovered = store.read_paired_journal_snapshot(replacement)
    assert recovered["evidence"][2][0][1] == evidence.evidence_id
    assert recovered["decision_trace"][2][0][1] == trace.trace_id



def test_paired_rotation_reservation_and_publication_advance_both_checkpoints_atomically(
    store_and_token: StoreFixture,
) -> None:
    store, token, _ = store_and_token
    intent: dict[str, Any] = {
        "rotation_id": f"rotation-{uuid4().hex}",
        "expected_prior_head_sha256": GENESIS,
        "evidence_target_checkpoint": (0, GENESIS),
        "trace_target_checkpoint": (0, GENESIS),
        "evidence_artifact_sha256": "a" * 64,
        "evidence_artifact_key": "rotation-1/evidence.json",
        "trace_artifact_sha256": "b" * 64,
        "trace_artifact_key": "rotation-1/decision-trace.json",
        "pair_manifest_sha256": "c" * 64,
    }

    assert store.stage_paired_rotation_intent(
        token,
        rotation_id=intent["rotation_id"],
        expected_prior_head_sha256=intent["expected_prior_head_sha256"],
        evidence_target_checkpoint=intent["evidence_target_checkpoint"],
        trace_target_checkpoint=intent["trace_target_checkpoint"],
        evidence_artifact_sha256=intent["evidence_artifact_sha256"],
        evidence_artifact_key=intent["evidence_artifact_key"],
        trace_artifact_sha256=intent["trace_artifact_sha256"],
        trace_artifact_key=intent["trace_artifact_key"],
        pair_manifest_sha256=intent["pair_manifest_sha256"],
    )
    assert not store.stage_paired_rotation_intent(
        token,
        rotation_id=intent["rotation_id"],
        expected_prior_head_sha256=intent["expected_prior_head_sha256"],
        evidence_target_checkpoint=intent["evidence_target_checkpoint"],
        trace_target_checkpoint=intent["trace_target_checkpoint"],
        evidence_artifact_sha256=intent["evidence_artifact_sha256"],
        evidence_artifact_key=intent["evidence_artifact_key"],
        trace_artifact_sha256=intent["trace_artifact_sha256"],
        trace_artifact_key=intent["trace_artifact_key"],
        pair_manifest_sha256=intent["pair_manifest_sha256"],
    )
    pending = store.get_paired_rotation_head(token)
    assert pending.paired_head_sha256 == GENESIS
    assert pending.pending_rotation_id == intent["rotation_id"]
    assert pending.evidence_checkpoint == (0, GENESIS)
    assert pending.trace_checkpoint == (0, GENESIS)

    with pytest.raises(ValueError, match="verified paired artifact digests"):
        store.publish_paired_rotation_head(
            token,
            rotation_id=intent["rotation_id"],
            verified_evidence_sha256="a" * 64,
            verified_trace_sha256="d" * 64,
        )
    assert store.publish_paired_rotation_head(
        token,
        rotation_id=intent["rotation_id"],
        verified_evidence_sha256="a" * 64,
        verified_trace_sha256="b" * 64,
    )
    assert not store.publish_paired_rotation_head(
        token,
        rotation_id=intent["rotation_id"],
        verified_evidence_sha256="a" * 64,
        verified_trace_sha256="b" * 64,
    )
    published = store.get_paired_rotation_head(token)
    assert published.paired_head_sha256 == "c" * 64
    assert published.last_rotation_id == intent["rotation_id"]
    assert published.pending_rotation_id is None
    assert published.evidence_checkpoint == (0, GENESIS)
    assert published.trace_checkpoint == (0, GENESIS)


def test_paired_rotation_reservation_rejects_stale_owner(
    store_and_token: StoreFixture,
) -> None:
    store, token, _ = store_and_token
    intent: dict[str, Any] = {
        "rotation_id": f"rotation-{uuid4().hex}",
        "expected_prior_head_sha256": GENESIS,
        "evidence_target_checkpoint": (0, GENESIS),
        "trace_target_checkpoint": (0, GENESIS),
        "evidence_artifact_sha256": "a" * 64,
        "evidence_artifact_key": "rotation-2/evidence.json",
        "trace_artifact_sha256": "b" * 64,
        "trace_artifact_key": "rotation-2/decision-trace.json",
        "pair_manifest_sha256": "c" * 64,
    }
    assert store.stage_paired_rotation_intent(
        token,
        rotation_id=intent["rotation_id"],
        expected_prior_head_sha256=intent["expected_prior_head_sha256"],
        evidence_target_checkpoint=intent["evidence_target_checkpoint"],
        trace_target_checkpoint=intent["trace_target_checkpoint"],
        evidence_artifact_sha256=intent["evidence_artifact_sha256"],
        evidence_artifact_key=intent["evidence_artifact_key"],
        trace_artifact_sha256=intent["trace_artifact_sha256"],
        trace_artifact_key=intent["trace_artifact_key"],
        pair_manifest_sha256=intent["pair_manifest_sha256"],
    )

    with _connect() as connection:
        connection.execute(
            "UPDATE d2d_tenant_fence SET lease_expires_at = clock_timestamp() - INTERVAL '1 second' WHERE tenant_id = %s",
            (token.tenant_id,),
        )
    replacement = store.acquire_fence(
        tenant_id=token.tenant_id, owner_id=uuid4(), lease_seconds=60
    )
    with pytest.raises(StaleOwnerError):
        store.publish_paired_rotation_head(
            token,
            rotation_id=intent["rotation_id"],
            verified_evidence_sha256="a" * 64,
            verified_trace_sha256="b" * 64,
        )
    assert store.get_paired_rotation_head(replacement).pending_rotation_id == intent["rotation_id"]

    # A new owner may not publish bytes reserved by a previous owner. The old
    # reservation is superseded and must be staged again under the new token.
    assert not store.publish_paired_rotation_head(
        replacement,
        rotation_id=intent["rotation_id"],
        verified_evidence_sha256="a" * 64,
        verified_trace_sha256="b" * 64,
    )
    assert store.get_paired_rotation_head(replacement).pending_rotation_id is None
    with _connect() as connection:
        status = connection.execute(
            "SELECT status, last_error_code FROM d2d_paired_rotation_intents WHERE rotation_id = %s",
            (intent["rotation_id"],),
        ).fetchone()
    assert tuple(status) == ("superseded", "stale_reservation_owner")


def test_postgres_paired_rotation_coordinator_advances_both_journals_atomically(
    store_and_token: StoreFixture, tmp_path: Path
) -> None:
    store, token, _ = store_and_token
    evidence_store = PostgresEvidenceStore(store, lambda: token)
    trace_store = PostgresDecisionTraceStore(store, lambda: token)
    evidence_store.append(make_evidence(8101))
    trace_store.append(make_trace(evidence_store, 8102))
    artifacts = FilesystemArtifactStore(tmp_path / "paired-artifacts")
    publisher = PostgresPairedRotationPublisher(
        store, lambda: token, artifacts, tenant_id=token.tenant_id
    )
    coordinator = PostgresPairedRotationCoordinator(
        store, lambda: token, artifacts, publisher, tenant_id=token.tenant_id
    )

    report = coordinator.rotate()

    head = store.get_paired_rotation_head(token)
    snapshot = store.read_paired_journal_snapshot(token)
    assert report.rotated is True
    assert report.rotation_id == head.last_rotation_id
    assert head.pending_rotation_id is None
    assert head.evidence_checkpoint == report.evidence_checkpoint
    assert head.trace_checkpoint == report.trace_checkpoint
    assert snapshot["evidence"][:2] == head.evidence_checkpoint
    assert snapshot["decision_trace"][:2] == head.trace_checkpoint
    assert snapshot["evidence"][2] == []
    assert snapshot["decision_trace"][2] == []
    assert evidence_store.verify().valid
    assert trace_store.verify().valid
    assert publisher.verify_authoritative_head().last_rotation_id == report.rotation_id

    repeated = coordinator.rotate()
    assert repeated.rotated is False
    assert repeated.rotation_id is None
    assert store.get_paired_rotation_head(token).last_rotation_id == report.rotation_id


def test_postgres_paired_rotation_recovers_after_first_artifact_publication(
    store_and_token: StoreFixture,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, token, _ = store_and_token
    evidence_store = PostgresEvidenceStore(store, lambda: token)
    trace_store = PostgresDecisionTraceStore(store, lambda: token)
    evidence_store.append(make_evidence(8201))
    trace_store.append(make_trace(evidence_store, 8202))
    artifacts = FilesystemArtifactStore(tmp_path / "paired-artifacts")
    publisher = PostgresPairedRotationPublisher(
        store, lambda: token, artifacts, tenant_id=token.tenant_id
    )
    coordinator = PostgresPairedRotationCoordinator(
        store, lambda: token, artifacts, publisher, tenant_id=token.tenant_id
    )
    original_publish = artifacts.publish
    publish_calls = 0

    def fail_after_first_publication(*args: Any, **kwargs: Any) -> Any:
        nonlocal publish_calls
        publish_calls += 1
        if publish_calls == 2:
            raise OSError("simulated process crash after first paired artifact")
        return original_publish(*args, **kwargs)

    monkeypatch.setattr(artifacts, "publish", fail_after_first_publication)
    with pytest.raises(OSError, match="simulated process crash"):
        coordinator.rotate()

    pending_head = store.get_paired_rotation_head(token)
    assert pending_head.pending_rotation_id is not None
    pending = store.list_pending_paired_rotation_intents(token)
    assert len(pending) == 1
    assert artifacts.verify_published(
        token.tenant_id,
        pending[0].evidence_artifact_key,
        pending[0].evidence_artifact_sha256,
    )
    assert not artifacts.verify_published(
        token.tenant_id,
        pending[0].trace_artifact_key,
        pending[0].trace_artifact_sha256,
    )

    monkeypatch.setattr(artifacts, "publish", original_publish)
    restarted_publisher = PostgresPairedRotationPublisher(
        store, lambda: token, artifacts, tenant_id=token.tenant_id
    )
    recovery = restarted_publisher.reconcile_pending()
    recovered_head = store.get_paired_rotation_head(token)
    assert pending[0].rotation_id in recovery.published_rotation_ids
    assert recovered_head.pending_rotation_id is None
    assert recovered_head.last_rotation_id == pending[0].rotation_id
    assert restarted_publisher.verify_authoritative_head().last_rotation_id == pending[0].rotation_id
    assert evidence_store.verify().valid
    assert trace_store.verify().valid


def test_postgres_paired_rotation_restarts_under_new_owner_after_stale_reservation(
    store_and_token: StoreFixture,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, old_token, _ = store_and_token
    evidence_store = PostgresEvidenceStore(store, lambda: old_token)
    trace_store = PostgresDecisionTraceStore(store, lambda: old_token)
    evidence_store.append(make_evidence(8301))
    trace_store.append(make_trace(evidence_store, 8302))
    artifacts = FilesystemArtifactStore(tmp_path / "paired-artifacts")
    old_publisher = PostgresPairedRotationPublisher(
        store, lambda: old_token, artifacts, tenant_id=old_token.tenant_id
    )
    old_coordinator = PostgresPairedRotationCoordinator(
        store, lambda: old_token, artifacts, old_publisher, tenant_id=old_token.tenant_id
    )
    original_publish = artifacts.publish

    def fail_before_first_publication(*args: Any, **kwargs: Any) -> Any:
        raise OSError("simulated owner crash before artifact publication")

    monkeypatch.setattr(artifacts, "publish", fail_before_first_publication)
    with pytest.raises(OSError, match="simulated owner crash"):
        old_coordinator.rotate()
    pending = store.list_pending_paired_rotation_intents(old_token)
    assert len(pending) == 1
    old_rotation_id = pending[0].rotation_id

    with _connect() as connection:
        connection.execute(
            "UPDATE d2d_tenant_fence SET lease_expires_at = clock_timestamp() - INTERVAL '1 second' WHERE tenant_id = %s",
            (old_token.tenant_id,),
        )
    new_token = store.acquire_fence(
        tenant_id=old_token.tenant_id, owner_id=uuid4(), lease_seconds=60
    )
    monkeypatch.setattr(artifacts, "publish", original_publish)
    new_evidence_store = PostgresEvidenceStore(store, lambda: new_token)
    new_trace_store = PostgresDecisionTraceStore(store, lambda: new_token)
    new_publisher = PostgresPairedRotationPublisher(
        store, lambda: new_token, artifacts, tenant_id=new_token.tenant_id
    )
    new_coordinator = PostgresPairedRotationCoordinator(
        store, lambda: new_token, artifacts, new_publisher, tenant_id=new_token.tenant_id
    )

    report = new_coordinator.rotate()

    head = store.get_paired_rotation_head(new_token)
    assert old_rotation_id in report.reconciliation.superseded_rotation_ids
    assert report.rotated is True
    assert report.rotation_id != old_rotation_id
    assert head.pending_rotation_id is None
    assert head.last_rotation_id == report.rotation_id
    assert new_publisher.verify_authoritative_head().last_rotation_id == report.rotation_id
    with pytest.raises(StaleOwnerError):
        old_publisher.verify_authoritative_head()
    assert new_evidence_store.verify().valid
    assert new_trace_store.verify().valid


def test_ambiguous_commit_retry_is_idempotent_and_rejects_identity_reuse(
    store_and_token: StoreFixture, tmp_path: Path
) -> None:
    store, token, unique_violation = store_and_token

    evidence = make_evidence(9515)
    evidence_payload = evidence.model_dump(mode="json")
    first_sequence = store.append_evidence(
        token, evidence.evidence_id, evidence_payload
    )
    assert store.append_evidence(
        token, evidence.evidence_id, evidence_payload
    ) == first_sequence == 1
    conflicting_evidence = dict(evidence_payload)
    conflicting_evidence["data_version"] = "different-source-version"
    with pytest.raises(unique_violation):
        store.append_evidence(token, evidence.evidence_id, conflicting_evidence)
    assert store.count_records(token, "evidence") == 1

    trace = make_trace(SQLiteEvidenceStore(tmp_path / "trace-evidence.sqlite"), 9516)
    trace_payload = trace.model_dump(mode="json")
    trace_sequence = store.append_decision_trace(
        token, trace.trace_id, trace_payload
    )
    assert store.append_decision_trace(
        token, trace.trace_id, trace_payload
    ) == trace_sequence == 1
    conflicting_trace = dict(trace_payload)
    conflicting_trace["policy_version"] = "different-policy"
    conflicting_trace["trace_sha256"] = canonical_payload(
        {
            key: value
            for key, value in conflicting_trace.items()
            if key != "trace_sha256"
        }
    )[1]
    with pytest.raises(unique_violation):
        store.append_decision_trace(token, trace.trace_id, conflicting_trace)
    assert store.count_records(token, "decision_trace") == 1

    history_evidence = make_evidence(9517)
    history_sequence = store.append_evidence(
        token,
        history_evidence.evidence_id,
        history_evidence.model_dump(mode="json"),
    )
    history_payload = {
        "question": "count rows",
        "evidence_id": history_evidence.evidence_id,
        "evidence_sequence": history_sequence,
        "schema_fingerprint": "a" * 64,
        "planner_reference": "rules@1",
        "created_at": "2026-12-18T00:00:00+00:00",
    }
    assert store.append_query_history(
        token, history_evidence.evidence_id, history_payload
    ) == 1
    assert store.append_query_history(
        token, history_evidence.evidence_id, history_payload
    ) == 1
    conflicting_history = dict(history_payload)
    conflicting_history["question"] = "different question"
    with pytest.raises(ValueError, match="different content"):
        store.append_query_history(
            token, history_evidence.evidence_id, conflicting_history
        )
    assert store.count_records(token, "query_history") == 1


def test_lost_commit_acknowledgement_retries_without_duplicate_mutation(
    store_and_token: StoreFixture,
) -> None:
    store, token, _ = store_and_token
    state = [False]
    ambiguous_store = PostgresFencedStore(
        "",
        connection_factory=lambda: _CommitAcknowledgementLossConnection(
            _connect(), state
        ),
    )
    evidence = make_evidence(9518)
    payload = evidence.model_dump(mode="json")
    with pytest.raises(OSError, match="lost acknowledgement"):
        ambiguous_store.append_evidence(token, evidence.evidence_id, payload)

    # The first transaction committed despite the simulated lost response.
    # Retrying the same source identity returns the original sequence.
    assert store.append_evidence(token, evidence.evidence_id, payload) == 1
    assert store.count_records(token, "evidence") == 1


def test_query_history_retry_stays_idempotent_after_retention_prunes_record(
    store_and_token: StoreFixture,
) -> None:
    store, token, _ = store_and_token
    first_evidence = make_evidence(9520)
    second_evidence = make_evidence(9521)
    first_evidence_sequence = store.append_evidence(
        token, first_evidence.evidence_id, first_evidence.model_dump(mode="json")
    )
    second_evidence_sequence = store.append_evidence(
        token, second_evidence.evidence_id, second_evidence.model_dump(mode="json")
    )
    first = {
        "question": "first query",
        "evidence_id": first_evidence.evidence_id,
        "evidence_sequence": first_evidence_sequence,
        "schema_fingerprint": "a" * 64,
        "planner_reference": "rules@1",
        "created_at": "2026-12-18T00:00:00+00:00",
    }
    second = {
        "question": "second query",
        "evidence_id": second_evidence.evidence_id,
        "evidence_sequence": second_evidence_sequence,
        "schema_fingerprint": "b" * 64,
        "planner_reference": "rules@1",
        "created_at": "2026-12-18T00:00:01+00:00",
    }
    assert store.append_query_history(
        token, first_evidence.evidence_id, first, max_records=1
    ) == 1
    assert store.append_query_history(
        token, second_evidence.evidence_id, second, max_records=1
    ) == 2
    assert store.count_records(token, "query_history") == 1

    # A late retry after retention pruning must not recreate the old record.
    assert store.append_query_history(
        token, first_evidence.evidence_id, first, max_records=1
    ) == 1
    assert store.count_records(token, "query_history") == 1
    with _connect() as connection:
        row = connection.execute(
            "SELECT evidence_id FROM d2d_query_history_records WHERE tenant_id = %s",
            (token.tenant_id,),
        ).fetchone()
    assert row == (second_evidence.evidence_id,)


def _recovery_manifest(token: FencingToken, snapshot_sha256: str) -> dict[str, Any]:
    with _connect() as connection:
        checkpoints = {
            str(row[0]): {"sequence": int(row[1]), "sha256": str(row[2])}
            for row in connection.execute(
                """
                SELECT stream_name, checkpoint_sequence, checkpoint_sha256
                FROM d2d_journal_checkpoints
                WHERE tenant_id = %s ORDER BY stream_name
                """,
                (token.tenant_id,),
            ).fetchall()
        }
        head = connection.execute(
            """
            SELECT head_sha256, head_event_id FROM d2d_archive_heads
            WHERE tenant_id = %s
            """,
            (token.tenant_id,),
        ).fetchone()
    assert head is not None
    return {
        "schema_version": 4,
        "tenant_id": token.tenant_id,
        "authority_epoch": str(token.authority_epoch),
        "generation": token.generation,
        "snapshot_sha256": snapshot_sha256,
        "journal_checkpoints": checkpoints,
        "archive_head": {
            "sha256": str(head[0]),
            "event_id": None if head[1] is None else str(head[1]),
        },
    }


def test_build_recovery_manifest_captures_fenced_postgres_state(
    store_and_token: StoreFixture,
) -> None:
    store, token, _ = store_and_token
    snapshot_sha256 = "a" * 64

    manifest = store.build_recovery_manifest(
        token, snapshot_sha256=snapshot_sha256
    )

    assert manifest == _recovery_manifest(token, snapshot_sha256)


def test_build_recovery_manifest_rejects_pending_artifact_publication(
    store_and_token: StoreFixture,
) -> None:
    store, token, _ = store_and_token
    store.stage_artifact_intent(
        token,
        event_id=str(uuid4()),
        expected_prior_head=GENESIS,
        artifact_sha256="b" * 64,
        artifact_key="recovery/pending.bin",
    )

    with pytest.raises(RuntimeError, match="artifact publication is pending"):
        store.build_recovery_manifest(
            token, snapshot_sha256="c" * 64
        )


def test_recovery_rotates_authority_epoch_atomically_and_is_idempotent(
    store_and_token: StoreFixture,
) -> None:
    store, old_token, _ = store_and_token
    snapshot_sha256 = "a" * 64
    manifest = _recovery_manifest(old_token, snapshot_sha256)
    recovery_id = uuid4()

    new_token = store.rotate_authority_epoch(
        old_token,
        recovery_id=recovery_id,
        manifest=manifest,
        verified_snapshot_sha256=snapshot_sha256,
        lease_seconds=60,
    )

    assert new_token.tenant_id == old_token.tenant_id
    assert new_token.authority_epoch != old_token.authority_epoch
    assert new_token.generation == old_token.generation + 1
    with pytest.raises(StaleOwnerError):
        store.append_evidence(old_token, "pre-recovery-write", {"value": "rejected"})
    post_recovery_evidence = make_evidence(9501)
    assert store.append_evidence(
        new_token,
        post_recovery_evidence.evidence_id,
        post_recovery_evidence.model_dump(mode="json"),
    ) == 1

    repeated = store.rotate_authority_epoch(
        old_token,
        recovery_id=recovery_id,
        manifest=manifest,
        verified_snapshot_sha256=snapshot_sha256,
        lease_seconds=60,
    )
    assert repeated == new_token
    with _connect() as connection:
        rows = connection.execute(
            """
            SELECT COUNT(*) FROM d2d_recovery_operations
            WHERE recovery_id = %s AND tenant_id = %s
            """,
            (recovery_id, old_token.tenant_id),
        ).fetchone()
    assert rows == (1,)


def test_recovery_rejects_mismatched_snapshot_before_authority_change(
    store_and_token: StoreFixture,
) -> None:
    store, token, _ = store_and_token
    manifest = _recovery_manifest(token, "b" * 64)
    with pytest.raises(ValueError, match="does not match"):
        store.rotate_authority_epoch(
            token,
            recovery_id=uuid4(),
            manifest=manifest,
            verified_snapshot_sha256="c" * 64,
        )
    current_evidence = make_evidence(9502)
    assert store.append_evidence(
        token, current_evidence.evidence_id, current_evidence.model_dump(mode="json")
    ) == 1



def test_recovery_accepts_fresh_lease_generation_after_snapshot_restore(
    store_and_token: StoreFixture,
) -> None:
    store, snapshot_token, _ = store_and_token
    snapshot_sha256 = "e" * 64
    manifest = _recovery_manifest(snapshot_token, snapshot_sha256)
    with _connect() as connection:
        connection.execute(
            "UPDATE d2d_tenant_fence SET lease_expires_at = clock_timestamp() - INTERVAL '1 second' WHERE tenant_id = %s",
            (snapshot_token.tenant_id,),
        )
    restored_lease = store.acquire_fence(
        tenant_id=snapshot_token.tenant_id, owner_id=uuid4(), lease_seconds=60
    )
    assert restored_lease.generation == snapshot_token.generation + 1
    recovered = store.rotate_authority_epoch(
        restored_lease,
        recovery_id=uuid4(),
        manifest=manifest,
        verified_snapshot_sha256=snapshot_sha256,
        lease_seconds=60,
    )
    assert recovered.authority_epoch != snapshot_token.authority_epoch
    assert recovered.generation == restored_lease.generation + 1

def test_recovery_rejects_manifest_checkpoint_drift_without_rotating_authority(
    store_and_token: StoreFixture,
) -> None:
    store, token, _ = store_and_token
    manifest = _recovery_manifest(token, "d" * 64)
    manifest["journal_checkpoints"]["evidence"]["sequence"] = 1
    with pytest.raises(ValueError, match="checkpoints"):
        store.rotate_authority_epoch(
            token,
            recovery_id=uuid4(),
            manifest=manifest,
            verified_snapshot_sha256="d" * 64,
        )
    current_evidence = make_evidence(9503)
    assert store.append_evidence(
        token, current_evidence.evidence_id, current_evidence.model_dump(mode="json")
    ) == 1



def test_recovery_supersedes_pending_outbox_and_rejects_old_publisher(
    store_and_token: StoreFixture, tmp_path: Path
) -> None:
    store, token, _ = store_and_token
    event_id = str(uuid4())
    with _connect() as connection:
        connection.execute(
            """
            INSERT INTO d2d_artifact_outbox (
                event_id, tenant_id, authority_epoch, generation, owner_id,
                expected_prior_head, artifact_sha256, status, artifact_key
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, 'pending', %s)
            """,
            (event_id, token.tenant_id, token.authority_epoch, token.generation,
             token.owner_id, GENESIS, "f" * 64, "recovery-artifact.bin"),
        )
        connection.execute(
            """
            UPDATE d2d_archive_heads
            SET pending_event_id = %s, pending_artifact_sha256 = %s
            WHERE tenant_id = %s
            """,
            (event_id, "f" * 64, token.tenant_id),
        )
    snapshot_sha256 = "f" * 64
    manifest = _recovery_manifest(token, snapshot_sha256)
    recovered = store.rotate_authority_epoch(
        token, recovery_id=uuid4(), manifest=manifest,
        verified_snapshot_sha256=snapshot_sha256, lease_seconds=60,
    )
    assert recovered.authority_epoch != token.authority_epoch
    with _connect() as connection:
        outbox = connection.execute(
            "SELECT status, last_error_code FROM d2d_artifact_outbox WHERE event_id = %s",
            (event_id,),
        ).fetchone()
        head = connection.execute(
            "SELECT pending_event_id, pending_artifact_sha256 FROM d2d_archive_heads WHERE tenant_id = %s",
            (token.tenant_id,),
        ).fetchone()
    assert outbox == ("superseded", "authority_epoch_changed")
    assert head == (None, None)
    publisher = PostgresArtifactOutboxPublisher(
        store, lambda: token, FilesystemArtifactStore(tmp_path / "artifacts"),
        tenant_id=token.tenant_id,
    )
    with pytest.raises(StaleOwnerError):
        publisher.reconcile_pending()


def test_recovery_transition_rolls_back_record_and_outbox_on_injected_crash(
    store_and_token: StoreFixture,
) -> None:
    store, token, _ = store_and_token
    snapshot_sha256 = "9" * 64
    manifest = _recovery_manifest(token, snapshot_sha256)
    recovery_id = uuid4()
    with _connect() as connection:
        connection.execute(
            """
            CREATE OR REPLACE FUNCTION d2d_test_abort_recovery_transition()
            RETURNS TRIGGER LANGUAGE plpgsql AS $d2d$
            BEGIN
                RAISE EXCEPTION 'injected recovery crash before authority commit';
            END;
            $d2d$;
            """
        )
        connection.execute(
            """
            CREATE TRIGGER d2d_test_abort_recovery_transition
            BEFORE UPDATE ON d2d_tenant_fence
            FOR EACH ROW EXECUTE FUNCTION d2d_test_abort_recovery_transition()
            """
        )
    try:
        driver = importlib.import_module("psycopg")
        with pytest.raises(driver.Error, match="injected recovery crash"):
            store.rotate_authority_epoch(
                token, recovery_id=recovery_id, manifest=manifest,
                verified_snapshot_sha256=snapshot_sha256, lease_seconds=60,
            )
    finally:
        with _connect() as connection:
            connection.execute("DROP TRIGGER IF EXISTS d2d_test_abort_recovery_transition ON d2d_tenant_fence")
            connection.execute("DROP FUNCTION IF EXISTS d2d_test_abort_recovery_transition()")
    with _connect() as connection:
        operation = connection.execute(
            "SELECT COUNT(*) FROM d2d_recovery_operations WHERE recovery_id = %s",
            (recovery_id,),
        ).fetchone()
        fence = connection.execute(
            "SELECT authority_epoch, generation, owner_id FROM d2d_tenant_fence WHERE tenant_id = %s",
            (token.tenant_id,),
        ).fetchone()
    assert operation == (0,)
    assert fence == (token.authority_epoch, token.generation, token.owner_id)
    still_current = make_evidence(9504)
    assert store.append_evidence(
        token, still_current.evidence_id, still_current.model_dump(mode="json")
    ) == 1


def _paused_owner_after_connection_loss(
    dsn: str, token: FencingToken, ready: Any, resume: Any, outcomes: Any
) -> None:
    store = PostgresFencedStore(dsn)
    try:
        with store.fenced_transaction(token) as cursor:
            cursor.execute("SELECT pg_backend_pid()")
            ready.put(int(cursor.fetchone()[0]))
            if not resume.wait(timeout=30):
                outcomes.put(("resume_timeout", None))
                return
    except Exception:
        # The parent deliberately terminates this backend while the transaction is open.
        pass
    evidence = make_evidence(9511)
    try:
        store.append_evidence(
            token, evidence.evidence_id, evidence.model_dump(mode="json")
        )
    except StaleOwnerError:
        outcomes.put(("stale_rejected", evidence.evidence_id))
    else:
        outcomes.put(("stale_committed", evidence.evidence_id))


def test_paused_process_cannot_resume_after_backend_loss_and_new_generation(
    store_and_token: StoreFixture,
) -> None:
    store, token, _ = store_and_token
    if DSN is None:
        pytest.skip("D2D_TEST_POSTGRES_DSN is not configured")
    context = multiprocessing.get_context("spawn")
    ready = context.Queue()
    resume = context.Event()
    outcomes = context.Queue()
    process = context.Process(
        target=_paused_owner_after_connection_loss,
        args=(DSN, token, ready, resume, outcomes),
    )
    process.start()
    try:
        backend_pid = ready.get(timeout=15)
        with _connect() as connection:
            terminated = connection.execute(
                "SELECT pg_terminate_backend(%s)", (backend_pid,)
            ).fetchone()
        assert terminated == (True,)
        with _connect() as connection:
            connection.execute(
                "UPDATE d2d_tenant_fence SET lease_expires_at = clock_timestamp() - INTERVAL '1 second' WHERE tenant_id = %s",
                (token.tenant_id,),
            )
        new_token = store.acquire_fence(
            tenant_id=token.tenant_id, owner_id=uuid4(), lease_seconds=60
        )
        assert new_token.generation == token.generation + 1
        resume.set()
        outcome, evidence_id = outcomes.get(timeout=15)
        assert outcome == "stale_rejected"
        process.join(timeout=15)
        assert process.exitcode == 0
        with _connect() as connection:
            count = connection.execute(
                "SELECT COUNT(*) FROM d2d_evidence_records WHERE tenant_id = %s AND evidence_id = %s",
                (token.tenant_id, evidence_id),
            ).fetchone()
        assert count == (0,)
        fresh = make_evidence(9512)
        assert store.append_evidence(
            new_token, fresh.evidence_id, fresh.model_dump(mode="json")
        ) == 1
    finally:
        resume.set()
        if process.is_alive():
            process.terminate()
            process.join(timeout=5)


class _TcpPartitionProxy(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, address: tuple[str, int], upstream: tuple[str, int], partitioned: threading.Event):
        self.upstream = upstream
        self.partitioned = partitioned
        super().__init__(address, _TcpPartitionHandler)


class _TcpPartitionHandler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        server = cast(_TcpPartitionProxy, self.server)
        upstream = socket.create_connection(server.upstream, timeout=5)
        sockets = (self.request, upstream)
        try:
            while not server.partitioned.is_set():
                readable, _, exceptional = select.select(sockets, (), sockets, 0.05)
                if exceptional:
                    return
                for source in readable:
                    payload = source.recv(65536)
                    if not payload:
                        return
                    destination = upstream if source is self.request else self.request
                    destination.sendall(payload)
        finally:
            upstream.close()


def _proxy_dsn(dsn: str, port: int) -> str:
    parsed = urlsplit(dsn)
    auth = parsed.netloc.rsplit("@", 1)[0] if "@" in parsed.netloc else ""
    netloc = f"{auth}@127.0.0.1:{port}" if auth else f"127.0.0.1:{port}"
    return urlunsplit((parsed.scheme, netloc, parsed.path, parsed.query, parsed.fragment))


def test_tcp_partition_disconnects_paused_owner_and_rejects_reconnect(
    store_and_token: StoreFixture,
) -> None:
    store, token, _ = store_and_token
    if DSN is None:
        pytest.skip("D2D_TEST_POSTGRES_DSN is not configured")
    parsed = urlsplit(DSN)
    if parsed.hostname is None:
        pytest.skip("PostgreSQL DSN must provide a TCP hostname for the fault proxy")
    partitioned = threading.Event()
    proxy = _TcpPartitionProxy((
        "127.0.0.1", 0
    ), (parsed.hostname, parsed.port or 5432), partitioned)
    proxy_thread = threading.Thread(target=proxy.serve_forever, daemon=True)
    proxy_thread.start()
    context = multiprocessing.get_context("spawn")
    ready = context.Queue()
    resume = context.Event()
    outcomes = context.Queue()
    process = context.Process(
        target=_paused_owner_after_connection_loss,
        args=(_proxy_dsn(DSN, proxy.server_address[1]), token, ready, resume, outcomes),
    )
    process.start()
    try:
        backend_pid = ready.get(timeout=15)
        partitioned.set()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            with _connect() as connection:
                active = connection.execute(
                    "SELECT EXISTS (SELECT 1 FROM pg_stat_activity WHERE pid = %s)",
                    (backend_pid,),
                ).fetchone()
            if active == (False,):
                break
            time.sleep(0.05)
        else:
            raise AssertionError("partition proxy did not release the PostgreSQL backend")
        with _connect() as connection:
            connection.execute(
                "UPDATE d2d_tenant_fence SET lease_expires_at = clock_timestamp() - INTERVAL '1 second' WHERE tenant_id = %s",
                (token.tenant_id,),
            )
        new_token = store.acquire_fence(
            tenant_id=token.tenant_id, owner_id=uuid4(), lease_seconds=60
        )
        assert new_token.generation == token.generation + 1
        partitioned.clear()
        resume.set()
        outcome, evidence_id = outcomes.get(timeout=15)
        assert outcome == "stale_rejected"
        process.join(timeout=15)
        assert process.exitcode == 0
        with _connect() as connection:
            count = connection.execute(
                "SELECT COUNT(*) FROM d2d_evidence_records WHERE tenant_id = %s AND evidence_id = %s",
                (token.tenant_id, evidence_id),
            ).fetchone()
        assert count == (0,)
        fresh = make_evidence(9513)
        assert store.append_evidence(
            new_token, fresh.evidence_id, fresh.model_dump(mode="json")
        ) == 1
    finally:
        resume.set()
        partitioned.clear()
        if process.is_alive():
            process.terminate()
            process.join(timeout=5)
        proxy.shutdown()
        proxy.server_close()
        proxy_thread.join(timeout=5)

def test_fenced_append_persists_all_relational_streams(
    store_and_token: StoreFixture,
) -> None:
    store, token, _ = store_and_token
    evidence_adapter = PostgresEvidenceStore(store, lambda: token)
    trace_adapter = PostgresDecisionTraceStore(store, lambda: token)
    evidence_record = make_evidence(1)
    assert evidence_adapter.append(evidence_record) == 1
    trace = make_trace(evidence_adapter, value=2)
    assert trace_adapter.append(trace) == 1
    assert store.append_query_history(
        token,
        evidence_record.evidence_id,
        {
            "question": "count rows",
            "evidence_sequence": 1,
            "schema_fingerprint": "d" * 64,
            "planner_reference": "planner@1",
            "created_at": "2026-12-17T00:00:00+00:00",
        },
    ) == 1

    with _connect() as connection:
        evidence = connection.execute(
            "SELECT payload->>'query_sha256' FROM d2d_evidence_records WHERE tenant_id = %s ORDER BY sequence LIMIT 1",
            (token.tenant_id,),
        ).fetchone()
        trace_count = connection.execute(
            "SELECT COUNT(*) FROM d2d_decision_trace_records WHERE tenant_id = %s",
            (token.tenant_id,),
        ).fetchone()[0]
        history_count = connection.execute(
            "SELECT COUNT(*) FROM d2d_query_history_records WHERE tenant_id = %s",
            (token.tenant_id,),
        ).fetchone()[0]
    assert evidence == (evidence_record.query_sha256,)
    assert trace_count == 1
    assert history_count == 1


def test_duplicate_append_rolls_back_sequence_allocation(
    store_and_token: StoreFixture,
) -> None:
    store, token, unique_violation = store_and_token
    first = make_evidence(1)
    first_payload = first.model_dump(mode="json")
    assert store.append_evidence(token, first.evidence_id, first_payload) == 1
    duplicate = make_evidence(2).model_dump(mode="json")
    duplicate["evidence_id"] = first.evidence_id
    with pytest.raises(unique_violation):
        store.append_evidence(token, first.evidence_id, duplicate)
    next_record = make_evidence(3)
    assert store.append_evidence(
        token, next_record.evidence_id, next_record.model_dump(mode="json")
    ) == 2


def test_query_history_retention_is_applied_in_the_same_transaction(
    store_and_token: StoreFixture,
) -> None:
    store, token, _ = store_and_token
    for index in range(1, 4):
        evidence = make_evidence(index)
        store.append_evidence(
            token, evidence.evidence_id, evidence.model_dump(mode="json")
        )
        store.append_query_history(
            token,
            evidence.evidence_id,
            {
                "question": f"query-{index}",
                "evidence_sequence": index,
                "schema_fingerprint": "b" * 64,
                "planner_reference": "planner@1",
                "created_at": f"2026-12-17T00:00:0{index}+00:00",
            },
            max_records=2,
        )
    with _connect() as connection:
        rows = connection.execute(
            """
            SELECT sequence FROM d2d_query_history_records
            WHERE tenant_id = %s ORDER BY sequence
            """,
            (token.tenant_id,),
        ).fetchall()
    assert rows == [(2,), (3,)]




def test_postgres_adapters_implement_runtime_protocols_and_preserve_contracts(
    store_and_token: StoreFixture,
) -> None:
    store, token, _ = store_and_token
    def token_provider() -> FencingToken:
        return token
    evidence_store = PostgresEvidenceStore(store, token_provider)
    trace_store = PostgresDecisionTraceStore(store, token_provider)
    history_store = PostgresQueryHistoryStore(
        store, token_provider, max_records=2
    )

    assert isinstance(evidence_store, EvidenceStore)
    assert isinstance(trace_store, TraceStore)
    assert isinstance(history_store, QueryHistoryStore)
    require_adapter_capabilities(
        evidence_store,
        tenant_scoping=True,
        transactional_writes=True,
        durable_append=True,
        isolation_scope="tenant",
    )
    require_adapter_capabilities(
        trace_store,
        tenant_scoping=True,
        transactional_writes=True,
        durable_append=True,
        isolation_scope="tenant",
    )
    require_adapter_capabilities(
        history_store,
        tenant_scoping=True,
        transactional_writes=True,
        durable_append=True,
        bounded_execution=True,
        isolation_scope="tenant",
    )

    evidence = make_evidence()
    assert evidence_store.append(evidence) == 1
    assert evidence_store.get(evidence.evidence_id) == evidence
    assert evidence_store.count() == 1
    assert evidence_store.verify().valid

    trace = make_trace(evidence_store, value=8)
    assert trace_store.append(trace) == 1
    assert trace_store.get(trace.trace_id) == trace
    report = trace_store.verify(evidence_store=evidence_store)
    assert report.valid
    assert report.records_checked == 1
    assert report.evidence_checked == 1
    assert trace_store.replay(trace.trace_id, evidence_store=evidence_store) == trace
    assert trace_store.list(limit=1, evidence_store=evidence_store) == [trace]

    for index in range(1, 4):
        history_store.append(
            QueryHistoryItem(
                question=f"count rows {index}",
                evidence_id=evidence.evidence_id,
                evidence_sequence=1,
                schema_fingerprint="d" * 64,
                planner_reference="planner@1",
                created_at=f"2026-12-17T00:00:0{index}+00:00",
            )
        )
    history = history_store.list(limit=2)
    assert [item.question for item in history] == ["count rows 3", "count rows 2"]
    history_store.close()




def test_verified_sqlite_journals_import_atomically_and_idempotently(
    store_and_token: StoreFixture, tmp_path: Path
) -> None:
    store, token, _ = store_and_token
    evidence_path = tmp_path / "evidence.sqlite"
    trace_path = tmp_path / "trace.sqlite"
    history_path = tmp_path / "history.sqlite"
    sqlite_evidence = SQLiteEvidenceStore(evidence_path)
    sqlite_trace = SQLiteDecisionTraceStore(trace_path)
    sqlite_history = SQLiteQueryHistoryStore(history_path, max_records=2)

    evidence = make_evidence(101)
    sqlite_evidence.append(evidence)
    trace = make_trace(sqlite_evidence, value=102)
    sqlite_trace.append(trace)
    for index in range(1, 4):
        sqlite_history.append(
            QueryHistoryItem(
                question=f"import query {index}",
                evidence_id=evidence.evidence_id,
                evidence_sequence=1,
                schema_fingerprint="d" * 64,
                planner_reference="planner@1",
                created_at=f"2026-12-17T00:00:0{index}+00:00",
            )
        )
    sqlite_history.close()
    source_hashes_before = tuple(
        hashlib.sha256(path.read_bytes()).hexdigest()
        for path in (evidence_path, trace_path, history_path)
    )

    report = migrate_sqlite_journals_to_postgres(
        evidence_path,
        trace_path,
        history_path,
        store=store,
        token=token,
        max_history_records=2,
    )
    assert report.imported
    assert (report.evidence_records, report.trace_records, report.query_history_records) == (
        2, 1, 2
    )

    evidence_adapter = PostgresEvidenceStore(store, lambda: token)
    trace_adapter = PostgresDecisionTraceStore(store, lambda: token)
    history_adapter = PostgresQueryHistoryStore(store, lambda: token, max_records=2)
    assert evidence_adapter.verify().valid
    assert evidence_adapter.count() == 2
    assert evidence_adapter.get(evidence.evidence_id) == evidence
    trace_report = trace_adapter.verify(evidence_store=evidence_adapter)
    assert trace_report.valid
    assert trace_report.records_checked == 1
    assert trace_adapter.replay(trace.trace_id, evidence_store=evidence_adapter) == trace
    assert [item.question for item in history_adapter.list(limit=2)] == [
        "import query 3",
        "import query 2",
    ]
    history_adapter.append(
        QueryHistoryItem(
            question="post-import sequence",
            evidence_id=evidence.evidence_id,
            evidence_sequence=1,
            schema_fingerprint="d" * 64,
            planner_reference="planner@1",
            created_at="2026-12-17T00:00:05+00:00",
        )
    )
    assert [row[0] for row in store.list_records(token, "query_history")] == [3, 4]

    repeated = migrate_sqlite_journals_to_postgres(
        evidence_path,
        trace_path,
        history_path,
        store=store,
        token=token,
        max_history_records=2,
    )
    assert not repeated.imported
    source_hashes_after = tuple(
        hashlib.sha256(path.read_bytes()).hexdigest()
        for path in (evidence_path, trace_path, history_path)
    )
    assert source_hashes_after == source_hashes_before

    changed_history = SQLiteQueryHistoryStore(history_path, max_records=3)
    changed_history.append(
        QueryHistoryItem(
            question="externally changed source",
            evidence_id=evidence.evidence_id,
            evidence_sequence=1,
            schema_fingerprint="d" * 64,
            planner_reference="planner@1",
            created_at="2026-12-17T00:00:04+00:00",
        )
    )
    changed_history.close()
    with pytest.raises(ValueError, match="empty PostgreSQL tenant"):
        migrate_sqlite_journals_to_postgres(
            evidence_path,
            trace_path,
            history_path,
            store=store,
            token=token,
            max_history_records=3,
        )





def test_sqlite_import_accepts_verified_paired_archive_restore(
    store_and_token: StoreFixture, tmp_path: Path
) -> None:
    store, token, _ = store_and_token
    evidence_path = tmp_path / "source-evidence.sqlite"
    trace_path = tmp_path / "source-traces.sqlite"
    history_path = tmp_path / "source-history.sqlite"
    evidence_store = SQLiteEvidenceStore(evidence_path)
    trace_store = SQLiteDecisionTraceStore(trace_path)
    history_store = SQLiteQueryHistoryStore(history_path)

    first_evidence = make_evidence(601)
    evidence_store.append(first_evidence)
    trace = make_trace(evidence_store, value=602)
    trace_store.append(trace)
    evidence_store.initialize_checkpoint_metadata()
    trace_store.initialize_checkpoint_metadata()
    history_store.append(
        QueryHistoryItem(
            question="archive restored query",
            evidence_id=first_evidence.evidence_id,
            evidence_sequence=1,
            schema_fingerprint="e" * 64,
            planner_reference="planner@1",
            created_at="2026-12-17T00:00:00+00:00",
        )
    )
    history_store.close()

    evidence_archive = tmp_path / "evidence-archive"
    trace_archive = tmp_path / "trace-archive"
    evidence_archive.mkdir()
    trace_archive.mkdir()
    evidence_segment = evidence_archive / "segment-00000001.sqlite"
    trace_segment = trace_archive / "segment-00000001.sqlite"
    with sqlite3.connect(evidence_path) as source, sqlite3.connect(evidence_segment) as target:
        source.backup(target)
    with sqlite3.connect(trace_path) as source, sqlite3.connect(trace_segment) as target:
        source.backup(target)

    rotation_id = uuid4().hex
    created_at = "2026-12-17T00:00:00Z"

    def verify_evidence_segment(
        path: Path, first_sequence: int, previous_sha256: str
    ) -> Any:
        segment_store = SQLiteEvidenceStore(
            path,
            trusted_checkpoint=(first_sequence - 1, previous_sha256),
        )
        return segment_store.verify_segment(
            start_sequence=first_sequence,
            previous_sha256=previous_sha256,
        )

    def verify_trace_segment(
        path: Path, first_sequence: int, previous_sha256: str
    ) -> Any:
        segment_store = SQLiteDecisionTraceStore(
            path,
            trusted_checkpoint=(first_sequence - 1, previous_sha256),
        )
        return segment_store.verify_segment(
            start_sequence=first_sequence,
            previous_sha256=previous_sha256,
        )

    create_archive_segment_manifest(
        evidence_segment,
        evidence_archive / "segment-00000001.manifest.json",
        journal_kind="evidence",
        schema_version=1,
        first_sequence=1,
        previous_sha256=GENESIS,
        previous_manifest_sha256=GENESIS,
        verify_segment=verify_evidence_segment,
        rotation_id=rotation_id,
        created_at_utc=created_at,
    )
    create_archive_segment_manifest(
        trace_segment,
        trace_archive / "segment-00000001.manifest.json",
        journal_kind="decision_trace",
        schema_version=1,
        first_sequence=1,
        previous_sha256=GENESIS,
        previous_manifest_sha256=GENESIS,
        verify_segment=verify_trace_segment,
        rotation_id=rotation_id,
        created_at_utc=created_at,
    )

    restored = tmp_path / "restored-paired-journals"
    restore_paired_journals(evidence_archive, trace_archive, restored)
    report = migrate_sqlite_journals_to_postgres(
        restored / "evidence.sqlite",
        restored / "decision-traces.sqlite",
        history_path,
        store=store,
        token=token,
        max_history_records=500,
    )
    assert report.imported
    assert report.evidence_records == 2
    assert report.trace_records == 1
    assert report.query_history_records == 1


def test_sqlite_import_rejects_untrusted_non_genesis_checkpoint(
    store_and_token: StoreFixture, tmp_path: Path
) -> None:
    store, token, _ = store_and_token
    evidence_path = tmp_path / "evidence-non-genesis.sqlite"
    trace_path = tmp_path / "trace-genesis.sqlite"
    history_path = tmp_path / "history-empty.sqlite"
    evidence_source = SQLiteEvidenceStore(evidence_path)
    evidence_source.initialize_checkpoint_metadata()
    SQLiteDecisionTraceStore(trace_path)
    history = SQLiteQueryHistoryStore(history_path)
    history.close()
    with sqlite3.connect(evidence_path) as connection:
        connection.execute(
            "UPDATE journal_meta SET value = ? WHERE key = 'checkpoint_sequence'",
            ("9",),
        )
        connection.execute(
            "UPDATE journal_meta SET value = ? WHERE key = 'checkpoint_sha256'",
            ("a" * 64,),
        )

    with pytest.raises(RuntimeError, match="non-genesis"):
        migrate_sqlite_journals_to_postgres(
            evidence_path,
            trace_path,
            history_path,
            store=store,
            token=token,
        )
    assert store.count_records(token, "evidence") == 0
    assert store.count_records(token, "decision_trace") == 0
    assert store.count_records(token, "query_history") == 0


def test_postgres_outbox_publishes_archive_manifest_and_is_idempotent(
    store_and_token: StoreFixture, tmp_path: Path
) -> None:
    store, token, _ = store_and_token
    source = tmp_path / "live-evidence.sqlite"
    snapshot = tmp_path / "snapshot-evidence.sqlite"
    SQLiteEvidenceStore(source).backup(snapshot)
    artifact_store = FilesystemArtifactStore(tmp_path / "artifact-root")
    publisher = PostgresArtifactOutboxPublisher(
        store, lambda: token, artifact_store, tenant_id=token.tenant_id
    )
    manifest = artifact_store.root / token.tenant_id / "snapshots" / "evidence.manifest.json"

    first = create_archive_manifest(
        snapshot,
        manifest,
        journal_kind="evidence",
        schema_version=1,
        verify=lambda path: SQLiteEvidenceStore(path).verify(),
        outbox_publisher=publisher,
        event_id="archive-event-1",
        expected_prior_head=GENESIS,
    )
    second = create_archive_manifest(
        snapshot,
        manifest,
        journal_kind="evidence",
        schema_version=1,
        verify=lambda path: SQLiteEvidenceStore(path).verify(),
        outbox_publisher=publisher,
        event_id="archive-event-1",
        expected_prior_head=GENESIS,
    )

    artifact_digest = hashlib.sha256(manifest.read_bytes()).hexdigest()
    head = store.get_archive_head(token)
    events = store.list_artifact_outbox(token)
    assert first.valid and second.valid
    assert head.head_sha256 == artifact_digest
    assert head.head_event_id == "archive-event-1"
    assert head.pending_event_id is None
    assert len(events) == 1
    assert events[0].status == "published"
    assert events[0].artifact_sha256 == artifact_digest
    assert not artifact_store.staged_path(
        token.tenant_id, "archive-event-1", "snapshots/evidence.manifest.json"
    ).exists()


def test_postgres_outbox_reconciles_committed_intent_after_process_restart(
    store_and_token: StoreFixture, tmp_path: Path
) -> None:
    store, token, _ = store_and_token
    artifact_store = FilesystemArtifactStore(tmp_path / "artifact-root")
    source = tmp_path / "restart-artifact.bin"
    source.write_bytes(b"durable staged payload")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    key = "snapshots/restart.bin"
    artifact_store.stage(
        token.tenant_id, "archive-event-restart", key, source,
        expected_sha256=digest,
    )
    store.stage_artifact_intent(
        token,
        event_id="archive-event-restart",
        expected_prior_head=GENESIS,
        artifact_sha256=digest,
        artifact_key=key,
    )
    assert not artifact_store.published_path(token.tenant_id, key).exists()

    restarted_publisher = PostgresArtifactOutboxPublisher(
        store, lambda: token, artifact_store, tenant_id=token.tenant_id
    )
    report = restarted_publisher.reconcile_pending()
    head = store.get_archive_head(token)
    assert "archive-event-restart" in report.published_event_ids
    assert head.head_sha256 == digest
    assert head.head_event_id == "archive-event-restart"
    assert artifact_store.verify_published(token.tenant_id, key, digest)
    assert not artifact_store.staged_path(
        token.tenant_id, "archive-event-restart", key
    ).exists()


def test_postgres_outbox_reconciles_after_publish_before_ack_and_rejects_stale_owner(
    store_and_token: StoreFixture, tmp_path: Path
) -> None:
    store, old_token, _ = store_and_token
    artifact_store = FilesystemArtifactStore(tmp_path / "artifact-root")
    source = tmp_path / "artifact.bin"
    source.write_bytes(b"immutable archive payload")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    key = "segments/segment-1.bin"
    artifact_store.stage(
        old_token.tenant_id,
        "archive-event-2",
        key,
        source,
        expected_sha256=digest,
    )
    store.stage_artifact_intent(
        old_token,
        event_id="archive-event-2",
        expected_prior_head=GENESIS,
        artifact_sha256=digest,
        artifact_key=key,
    )
    artifact_store.publish(
        old_token.tenant_id,
        "archive-event-2",
        key,
        expected_sha256=digest,
    )

    with _connect() as connection:
        connection.execute(
            """
            UPDATE d2d_tenant_fence
            SET lease_expires_at = clock_timestamp() - INTERVAL '1 second'
            WHERE tenant_id = %s
            """,
            (old_token.tenant_id,),
        )
    new_token = store.acquire_fence(
        tenant_id=old_token.tenant_id, owner_id=uuid4(), lease_seconds=60
    )
    with pytest.raises(StaleOwnerError):
        store.publish_artifact_head(old_token, event_id="archive-event-2")

    publisher = PostgresArtifactOutboxPublisher(
        store, lambda: new_token, artifact_store, tenant_id=new_token.tenant_id
    )
    report = publisher.reconcile_pending()
    head = store.get_archive_head(new_token)
    assert "archive-event-2" in report.published_event_ids
    assert head.head_sha256 == digest
    assert head.head_event_id == "archive-event-2"
    assert head.pending_event_id is None


def test_postgres_outbox_reports_missing_and_corrupt_artifacts_without_advancing_head(
    store_and_token: StoreFixture, tmp_path: Path
) -> None:
    store, token, _ = store_and_token
    artifact_store = FilesystemArtifactStore(tmp_path / "artifact-root")
    source = tmp_path / "artifact.bin"
    source.write_bytes(b"expected payload")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    publisher = PostgresArtifactOutboxPublisher(
        store, lambda: token, artifact_store, tenant_id=token.tenant_id
    )

    artifact_store.stage(
        token.tenant_id,
        "archive-event-3",
        "segments/segment-3.bin",
        source,
        expected_sha256=digest,
    )
    store.stage_artifact_intent(
        token,
        event_id="archive-event-3",
        expected_prior_head=GENESIS,
        artifact_sha256=digest,
        artifact_key="segments/segment-3.bin",
    )
    staged = artifact_store.staged_path(
        token.tenant_id, "archive-event-3", "segments/segment-3.bin"
    )
    staged.chmod(0o600)
    staged.write_bytes(b"tampered payload")

    report = publisher.reconcile_pending()
    head = store.get_archive_head(token)
    event = next(
        item for item in store.list_artifact_outbox(token)
        if item.event_id == "archive-event-3"
    )
    assert "archive-event-3" in report.failed_event_ids
    assert event.status == "failed"
    assert event.last_error_code == "artifact_digest_mismatch"
    assert head.head_sha256 == GENESIS
    assert head.pending_event_id is None


def test_postgres_outbox_reconciliation_detects_corrupt_published_artifacts(
    store_and_token: StoreFixture, tmp_path: Path
) -> None:
    store, token, _ = store_and_token
    artifact_store = FilesystemArtifactStore(tmp_path / "artifact-root")
    source = tmp_path / "published.bin"
    source.write_bytes(b"published bytes")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    publisher = PostgresArtifactOutboxPublisher(
        store, lambda: token, artifact_store, tenant_id=token.tenant_id
    )
    publisher.publish_artifact(
        source,
        artifact_store.root / token.tenant_id / "published.bin",
        event_id="archive-event-corrupt-after-publish",
        expected_prior_head=GENESIS,
    )
    published = artifact_store.published_path(token.tenant_id, "published.bin")
    published.chmod(0o600)
    published.write_bytes(b"corrupted after acknowledgement")

    report = publisher.reconcile_pending()
    assert "archive-event-corrupt-after-publish" in report.corrupt_published_event_ids
    assert published.read_bytes() == b"corrupted after acknowledgement"
    assert store.get_archive_head(token).head_sha256 == digest


def test_postgres_outbox_missing_artifact_becomes_durable_failure(
    store_and_token: StoreFixture, tmp_path: Path
) -> None:
    store, token, _ = store_and_token
    publisher = PostgresArtifactOutboxPublisher(
        store,
        lambda: token,
        FilesystemArtifactStore(tmp_path / "artifact-root"),
        tenant_id=token.tenant_id,
    )
    store.stage_artifact_intent(
        token,
        event_id="archive-event-missing",
        expected_prior_head=GENESIS,
        artifact_sha256="a" * 64,
        artifact_key="missing/manifest.json",
    )

    report = publisher.reconcile_pending()
    event = next(
        item for item in store.list_artifact_outbox(token)
        if item.event_id == "archive-event-missing"
    )
    head = store.get_archive_head(token)
    assert "archive-event-missing" in report.failed_event_ids
    assert event.status == "failed"
    assert event.last_error_code == "artifact_missing"
    assert head.head_sha256 == GENESIS
    assert head.pending_event_id is None


def test_postgres_outbox_rejects_event_identity_and_artifact_key_reuse(
    store_and_token: StoreFixture,
) -> None:
    store, token, _ = store_and_token
    store.stage_artifact_intent(
        token,
        event_id="archive-event-identity",
        expected_prior_head=GENESIS,
        artifact_sha256="b" * 64,
        artifact_key="manifests/current.json",
    )
    head = store.get_archive_head(token)
    assert head.head_sha256 == GENESIS
    assert head.pending_event_id == "archive-event-identity"
    assert head.pending_artifact_sha256 == "b" * 64

    with pytest.raises(ValueError, match="already bound"):
        store.stage_artifact_intent(
            token,
            event_id="archive-event-identity",
            expected_prior_head=GENESIS,
            artifact_sha256="c" * 64,
            artifact_key="manifests/current.json",
        )
    with pytest.raises(ValueError, match="already bound"):
        store.stage_artifact_intent(
            token,
            event_id="archive-event-identity-2",
            expected_prior_head=GENESIS,
            artifact_sha256="b" * 64,
            artifact_key="manifests/current.json",
        )


def test_postgres_outbox_reconciliation_reports_uncommitted_staged_orphans(
    store_and_token: StoreFixture, tmp_path: Path
) -> None:
    store, token, _ = store_and_token
    artifact_store = FilesystemArtifactStore(tmp_path / "artifact-root")
    source = tmp_path / "orphan.bin"
    source.write_bytes(b"orphaned staged bytes")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    artifact_store.stage(
        token.tenant_id,
        "orphan-event",
        "orphan.bin",
        source,
        expected_sha256=digest,
    )
    # No PostgreSQL intent is committed: reconciliation must report, never delete it.
    publisher = PostgresArtifactOutboxPublisher(
        store, lambda: token, artifact_store, tenant_id=token.tenant_id
    )
    report = publisher.reconcile_pending()
    assert any("orphan-event" in key for key in report.orphan_staged_keys)
    assert artifact_store.staged_path(
        token.tenant_id, "orphan-event", "orphan.bin"
    ).is_file()


def test_schema_v2_pending_outbox_rows_without_artifact_keys_fail_closed(
    store_and_token: StoreFixture,
) -> None:
    store, token, _ = store_and_token
    with _connect() as connection:
        connection.execute(
            """
            INSERT INTO d2d_artifact_outbox (
                event_id, tenant_id, authority_epoch, generation, owner_id,
                expected_prior_head, artifact_sha256, status
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, 'pending')
            """,
            (
                "legacy-outbox-event",
                token.tenant_id,
                token.authority_epoch,
                token.generation,
                token.owner_id,
                GENESIS,
                "d" * 64,
            ),
        )
        connection.execute(
            "DELETE FROM d2d_schema_migrations WHERE version = 3"
        )

    store.apply_schema()
    event = next(
        item for item in store.list_artifact_outbox(token)
        if item.event_id == "legacy-outbox-event"
    )
    assert event.status == "failed"
    assert event.last_error_code == "artifact_key_missing"


def test_schema_v1_data_upgrades_to_checkpoint_linked_hash_chains(
    store_and_token: StoreFixture,
) -> None:
    store, token, _ = store_and_token
    evidence_adapter = PostgresEvidenceStore(store, lambda: token)
    trace_adapter = PostgresDecisionTraceStore(store, lambda: token)
    evidence = make_evidence(501)
    evidence_adapter.append(evidence)
    trace = make_trace(evidence_adapter, value=502)
    trace_adapter.append(trace)

    with _connect() as connection:
        connection.execute(
            "DROP TRIGGER d2d_evidence_no_update_delete ON d2d_evidence_records"
        )
        connection.execute(
            "DROP TRIGGER d2d_trace_no_update_delete ON d2d_decision_trace_records"
        )
        connection.execute(
            """
            ALTER TABLE d2d_evidence_records
            DROP COLUMN previous_sha256, DROP COLUMN entry_sha256
            """
        )
        connection.execute(
            """
            ALTER TABLE d2d_decision_trace_records
            DROP COLUMN previous_sha256, DROP COLUMN entry_sha256
            """
        )
        connection.execute("DELETE FROM d2d_schema_migrations WHERE version = 2")

    store.apply_schema()
    assert evidence_adapter.verify().valid
    report = trace_adapter.verify(evidence_store=evidence_adapter)
    assert report.valid
    assert report.records_checked == 1
    assert store.read_journal_checkpoint(token, "evidence") == (0, GENESIS)
    assert store.read_journal_checkpoint(token, "decision_trace") == (0, GENESIS)


def test_sqlite_import_rolls_back_all_streams_on_invalid_trace_hash(
    store_and_token: StoreFixture,
) -> None:
    store, token, _ = store_and_token
    evidence_payload = {"value": "valid record"}
    evidence_hash = canonical_payload(evidence_payload)[1]
    evidence_entry = canonical_payload(
        {
            "schema_version": 1,
            "sequence": 1,
            "evidence_id": "evidence-import",
            "record_sha256": evidence_hash,
            "previous_sha256": GENESIS,
        }
    )[1]
    trace_payload = {"value": "invalid trace"}
    trace_hash = canonical_payload(trace_payload)[1]

    with pytest.raises(ValueError, match="entry-hash mismatch"):
        store.import_journal_bundle(
            token,
            source_sha256="a" * 64,
            manifest={
                "format_version": 1,
                "source_sha256": "a" * 64,
                "tenant_id_sha256": hashlib.sha256(token.tenant_id.encode("utf-8")).hexdigest(),
            },
            evidence_checkpoint=(0, GENESIS),
            evidence_records=[
                (
                    1,
                    "evidence-import",
                    evidence_payload,
                    evidence_hash,
                    GENESIS,
                    evidence_entry,
                )
            ],
            trace_checkpoint=(0, GENESIS),
            trace_records=[
                (
                    1,
                    "trace-import",
                    trace_payload,
                    trace_hash,
                    GENESIS,
                    "f" * 64,
                )
            ],
            query_history_records=[],
            query_history_next_sequence=0,
        )

    assert store.count_records(token, "evidence") == 0
    assert store.count_records(token, "decision_trace") == 0
    assert store.count_records(token, "query_history") == 0
    assert store.read_journal_checkpoint(token, "evidence") == (0, GENESIS)
    assert store.read_journal_checkpoint(token, "decision_trace") == (0, GENESIS)


def test_postgres_lease_keeper_fails_closed_after_renewal_loss(
    store_and_token: StoreFixture,
) -> None:
    store, token, _ = store_and_token
    keeper = PostgresLeaseKeeper(store, token, lease_seconds=1)
    try:
        with _connect() as connection:
            connection.execute(
                "UPDATE d2d_tenant_fence SET lease_expires_at = clock_timestamp() - INTERVAL '1 second' WHERE tenant_id = %s",
                (token.tenant_id,),
            )
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            try:
                keeper.current_token()
            except StaleOwnerError as exc:
                assert "renewal failed" in str(exc)
                break
            time.sleep(0.1)
        else:
            pytest.fail("lease keeper did not fail closed after renewal loss")
    finally:
        keeper.close()


def test_postgres_adapters_isolate_records_by_tenant(
    store_and_token: StoreFixture,
) -> None:
    store, first_token, _ = store_and_token
    second_token = store.initialize_tenant(
        tenant_id=f"other-{uuid4()}",
        authority_epoch=uuid4(),
        owner_id=uuid4(),
        lease_seconds=60,
    )
    first_store = PostgresEvidenceStore(store, lambda: first_token)
    second_store = PostgresEvidenceStore(store, lambda: second_token)
    first_evidence = make_evidence(31)
    second_evidence = make_evidence(32)

    first_store.append(first_evidence)
    second_store.append(second_evidence)

    assert first_store.count() == 1
    assert second_store.count() == 1
    assert first_store.get(first_evidence.evidence_id) == first_evidence
    assert first_store.get(second_evidence.evidence_id) is None
    assert second_store.get(second_evidence.evidence_id) == second_evidence
    assert first_store.verify().valid
    assert second_store.verify().valid


def test_query_history_rejects_result_rows(store_and_token: StoreFixture) -> None:
    store, token, _ = store_and_token
    with pytest.raises(ValueError, match="non-metadata fields"):
        store.append_query_history(
            token,
            "evidence-rows",
            {
                "question": "count rows",
                "evidence_sequence": 1,
                "schema_fingerprint": "c" * 64,
                "planner_reference": "planner@1",
                "created_at": "2026-12-17T00:00:00+00:00",
                "rows": [[1, "private-result"]],
            },
        )

def test_new_generation_rejects_stale_owner_at_mutation_boundary(
    store_and_token: StoreFixture,
) -> None:
    store, token, _ = store_and_token
    with _connect() as connection:
        connection.execute(
            "UPDATE d2d_tenant_fence SET lease_expires_at = clock_timestamp() - INTERVAL '1 second' WHERE tenant_id = %s",
            (token.tenant_id,),
        )
    successor = store.acquire_fence(
        tenant_id=token.tenant_id, owner_id=uuid4(), lease_seconds=60
    )
    with pytest.raises(StaleOwnerError):
        store.append_evidence(token, "stale-record", {"value": "must not commit"})
    current_record = make_evidence(4)
    assert store.append_evidence(
        successor, current_record.evidence_id, current_record.model_dump(mode="json")
    ) == 1


def test_fence_row_lock_serializes_owner_transfer_through_commit(
    store_and_token: StoreFixture,
) -> None:
    store, token, _ = store_and_token
    with _connect() as connection:
        connection.execute(
            "UPDATE d2d_tenant_fence SET lease_expires_at = clock_timestamp() + INTERVAL '150 milliseconds' WHERE tenant_id = %s",
            (token.tenant_id,),
        )

    locked = threading.Event()

    def hold_fence_transaction() -> None:
        with store.fenced_transaction(token):
            locked.set()
            time.sleep(0.35)

    def acquire_successor() -> tuple[FencingToken, float]:
        started = time.monotonic()
        return store.acquire_fence(
            tenant_id=token.tenant_id, owner_id=uuid4(), lease_seconds=60
        ), time.monotonic() - started

    with ThreadPoolExecutor(max_workers=2) as executor:
        holder = executor.submit(hold_fence_transaction)
        assert locked.wait(timeout=5)
        successor_future = executor.submit(acquire_successor)
        time.sleep(0.1)
        assert not successor_future.done()
        holder.result(timeout=5)
        successor, elapsed = successor_future.result(timeout=5)

    assert successor.generation == token.generation + 1
    assert elapsed >= 0.25


def test_build_service_postgres_profile_persists_query_evidence_trace_and_history(
    tmp_path: Path,
) -> None:
    if DSN is None:
        pytest.skip("D2D_TEST_POSTGRES_DSN is not configured")

    catalog = tmp_path / "catalog.duckdb"
    connection = duckdb.connect(str(catalog))
    connection.execute("CREATE TABLE sales (id INTEGER)")
    connection.execute("INSERT INTO sales VALUES (1), (2)")
    connection.close()

    tenant_id = f"runtime-{uuid4()}"
    service = build_service(
        catalog_path=str(catalog),
        evidence_path=str(tmp_path / "evidence.sqlite"),
        history_path=str(tmp_path / "history.sqlite"),
        trace_path=str(tmp_path / "traces.sqlite"),
        journal_archive_dir=tmp_path / "archives",
        storage_backend="postgres",
        postgres_dsn=DSN,
        postgres_tenant_id=tenant_id,
        postgres_lease_seconds=60,
    )
    try:
        response = asyncio.run(service.query("count rows in sales"))
        assert response["rows"] == [[2]]
        evidence_id = str(response["evidence_id"])
        assert service.get_evidence(evidence_id) is not None
        assert service.verify_evidence().valid
        assert service.history(limit=1)[0]["question"] == "count rows in sales"

        proposal = Decision(
            action="Review current sales",
            rationale="The query returned two sales rows.",
            evidence_ids=(evidence_id,),
            confidence=Confidence.MEDIUM,
            alternatives=(
                Alternative(
                    action="Keep the current approach",
                    trade_off="Could miss a change in the next observation.",
                ),
            ),
            reversal_conditions=("Reconsider after the next verified sales query.",),
        )
        claim = DecisionClaim(
            claim_id="sales-count",
            statement="The sales query returned a count of 2.",
            evidence_ids=(evidence_id,),
            kind=ClaimKind.FACT,
        )
        decision_result = service.decide(
            question="count rows in sales",
            evidence_id=evidence_id,
            decision=proposal.model_dump(mode="json"),
            claims=[claim.model_dump(mode="json")],
        )
        trace_payload = cast(dict[str, object], decision_result["trace"])
        trace_id = str(trace_payload["trace_id"])
        assert service.get_trace(trace_id) is not None
        assert service.verify_traces().valid
    finally:
        service.close()

    # Schema re-entry must use the same legacy-compatible digest as trace
    # creation/verification, including when optional context fields are present.
    PostgresFencedStore(DSN).apply_schema()

    with _connect() as connection:
        evidence_count = connection.execute(
            "SELECT COUNT(*) FROM d2d_evidence_records WHERE tenant_id = %s",
            (tenant_id,),
        ).fetchone()[0]
        trace_count = connection.execute(
            "SELECT COUNT(*) FROM d2d_decision_trace_records WHERE tenant_id = %s",
            (tenant_id,),
        ).fetchone()[0]
        history_count = connection.execute(
            "SELECT COUNT(*) FROM d2d_query_history_records WHERE tenant_id = %s",
            (tenant_id,),
        ).fetchone()[0]
    assert evidence_count == 1
    assert trace_count == 1
    assert history_count == 1


def test_runtime_profile_requires_a_matching_sqlite_migration_manifest(
    store_and_token: StoreFixture, tmp_path: Path
) -> None:
    store, token, _ = store_and_token
    evidence_path = tmp_path / "evidence.sqlite"
    trace_path = tmp_path / "trace.sqlite"
    history_path = tmp_path / "history.sqlite"
    evidence_store = SQLiteEvidenceStore(evidence_path)
    trace_store = SQLiteDecisionTraceStore(trace_path)
    evidence_store.initialize_checkpoint_metadata()
    trace_store.initialize_checkpoint_metadata()
    SQLiteQueryHistoryStore(history_path)

    with pytest.raises(RuntimeError, match="without a verified migration manifest"):
        verify_postgres_runtime_sources(
            evidence_path,
            trace_path,
            history_path,
            store=store,
            token=token,
        )

    report = migrate_sqlite_journals_to_postgres(
        evidence_path,
        trace_path,
        history_path,
        store=store,
        token=token,
    )
    assert report.imported is True
    verify_postgres_runtime_sources(
        evidence_path,
        trace_path,
        history_path,
        store=store,
        token=token,
    )

    history_store = SQLiteQueryHistoryStore(history_path)
    history_store.append(
        QueryHistoryItem(
            question="a post-migration SQLite write",
            evidence_id="evidence-not-imported",
            evidence_sequence=1,
            schema_fingerprint="e" * 64,
            planner_reference="planner@1",
            created_at="2026-12-17T00:00:00+00:00",
        )
    )
    with pytest.raises(RuntimeError, match="changed after verified PostgreSQL import"):
        verify_postgres_runtime_sources(
            evidence_path,
            trace_path,
            history_path,
            store=store,
            token=token,
        )


class _TcpBlackholeProxy(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        address: tuple[str, int],
        upstream: tuple[str, int],
        blackhole: threading.Event,
    ) -> None:
        self.upstream = upstream
        self.blackhole = blackhole
        super().__init__(address, _TcpBlackholeHandler)


class _TcpBlackholeHandler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        server = cast(_TcpBlackholeProxy, self.server)
        upstream = socket.create_connection(server.upstream, timeout=5)
        sockets = (self.request, upstream)
        try:
            while True:
                readable, _, exceptional = select.select(sockets, (), sockets, 0.05)
                if exceptional:
                    return
                for source in readable:
                    payload = source.recv(65536)
                    if not payload:
                        return
                    if server.blackhole.is_set():
                        # Consume packets without forwarding or closing either socket.
                        continue
                    destination = upstream if source is self.request else self.request
                    destination.sendall(payload)
        finally:
            upstream.close()


def _owner_blocked_by_silent_blackhole(
    dsn: str, token: FencingToken, ready: Any, issue_query: Any, outcomes: Any
) -> None:
    store = PostgresFencedStore(dsn)
    try:
        with store.fenced_transaction(token) as cursor:
            cursor.execute("SELECT pg_backend_pid()")
            ready.put(int(cursor.fetchone()[0]))
            if not issue_query.wait(timeout=30):
                outcomes.put("query_not_requested")
                return
            # The proxy silently drops this request while keeping both TCP sockets open.
            cursor.execute("SELECT 1")
            outcomes.put("query_unexpectedly_completed")
    except Exception as exc:
        outcomes.put(type(exc).__name__)


def test_silent_tcp_blackhole_cannot_authorize_overlapping_owner(
    store_and_token: StoreFixture,
) -> None:
    store, token, _ = store_and_token
    if DSN is None:
        pytest.skip("D2D_TEST_POSTGRES_DSN is not configured")
    parsed = urlsplit(DSN)
    if parsed.hostname is None:
        pytest.skip("PostgreSQL DSN must provide a TCP hostname for the fault proxy")

    blackhole = threading.Event()
    proxy = _TcpBlackholeProxy(
        ("127.0.0.1", 0),
        (parsed.hostname, parsed.port or 5432),
        blackhole,
    )
    proxy_thread = threading.Thread(target=proxy.serve_forever, daemon=True)
    proxy_thread.start()
    context = multiprocessing.get_context("spawn")
    ready = context.Queue()
    issue_query = context.Event()
    outcomes = context.Queue()
    process = context.Process(
        target=_owner_blocked_by_silent_blackhole,
        args=(_proxy_dsn(DSN, proxy.server_address[1]), token, ready, issue_query, outcomes),
    )
    process.start()
    try:
        backend_pid = ready.get(timeout=15)
        blackhole.set()
        issue_query.set()
        time.sleep(0.5)
        with pytest.raises(queue.Empty):
            outcomes.get(timeout=0.1)

        # A silent partition leaves the server transaction holding its fence row.
        # The owner is terminated before a new generation may be acquired.
        with _connect() as connection:
            active = connection.execute(
                "SELECT EXISTS (SELECT 1 FROM pg_stat_activity WHERE pid = %s)",
                (backend_pid,),
            ).fetchone()
        assert active == (True,)

        process.kill()
        process.join(timeout=10)
        assert process.exitcode is not None and process.exitcode < 0
        blackhole.clear()

        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            with _connect() as connection:
                active = connection.execute(
                    "SELECT EXISTS (SELECT 1 FROM pg_stat_activity WHERE pid = %s)",
                    (backend_pid,),
                ).fetchone()
            if active == (False,):
                break
            time.sleep(0.05)
        else:
            raise AssertionError("terminated blackholed owner retained its PostgreSQL backend")

        with _connect() as connection:
            connection.execute(
                "UPDATE d2d_tenant_fence SET lease_expires_at = clock_timestamp() - INTERVAL '1 second' WHERE tenant_id = %s",
                (token.tenant_id,),
            )
        new_token = store.acquire_fence(
            tenant_id=token.tenant_id, owner_id=uuid4(), lease_seconds=60
        )
        assert new_token.generation == token.generation + 1
        fresh = make_evidence(9519)
        assert store.append_evidence(
            new_token, fresh.evidence_id, fresh.model_dump(mode="json")
        ) == 1
        with _connect() as connection:
            count = connection.execute(
                "SELECT COUNT(*) FROM d2d_evidence_records WHERE tenant_id = %s",
                (token.tenant_id,),
            ).fetchone()
        assert count == (1,)
    finally:
        if process.is_alive():
            process.kill()
            process.join(timeout=5)
        blackhole.clear()
        proxy.shutdown()
        proxy.server_close()
        proxy_thread.join(timeout=5)


def test_postgres_recovery_bundle_round_trips_database_and_artifact_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if DSN is None:
        pytest.skip("D2D_TEST_POSTGRES_DSN is not configured")
    driver = importlib.import_module("psycopg")
    make_conninfo = importlib.import_module("psycopg.conninfo").make_conninfo
    source_database = f"d2d_recovery_source_{uuid4().hex}"
    target_database = f"d2d_recovery_target_{uuid4().hex}"
    admin_dsn = make_conninfo(DSN, dbname="postgres")
    with driver.connect(admin_dsn, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{source_database}"')
        admin.execute(f'CREATE DATABASE "{target_database}"')
    source_dsn = make_conninfo(DSN, dbname=source_database)
    target_dsn = make_conninfo(DSN, dbname=target_database)
    source_artifacts = FilesystemArtifactStore(tmp_path / "source-artifacts")
    target_artifacts = tmp_path / "restored-artifacts"
    bundle = tmp_path / "tenant-recovery.tar.gz"
    try:
        source_store = PostgresFencedStore(source_dsn)
        source_store.apply_schema()
        tenant_id = f"recovery-{uuid4().hex}"
        source_token = source_store.initialize_tenant(
            tenant_id=tenant_id,
            authority_epoch=uuid4(),
            owner_id=uuid4(),
            lease_seconds=60,
        )
        evidence = make_evidence(9522)
        source_store.append_evidence(
            source_token, evidence.evidence_id, evidence.model_dump(mode="json")
        )

        artifact_source = tmp_path / "archive-manifest.json"
        artifact_source.write_bytes(b'{"archive":"verified","version":1}')
        artifact_key = "archives/manifest.json"
        publisher = PostgresArtifactOutboxPublisher(
            source_store,
            lambda: source_token,
            source_artifacts,
            tenant_id=tenant_id,
        )
        publisher.publish_artifact(
            artifact_source,
            source_artifacts.root / tenant_id / artifact_key,
            event_id="recovery-artifact-1",
            expected_prior_head=GENESIS,
        )

        report = create_postgres_recovery_bundle(
            dsn=source_dsn,
            store=source_store,
            token=source_token,
            artifact_store=source_artifacts,
            output=bundle,
        )
        assert report.tenant_id == tenant_id
        assert report.artifacts_verified == 1
        verified = verify_postgres_recovery_bundle(bundle)
        assert verified.snapshot_sha256 == report.snapshot_sha256
        assert verified.database_bytes > 0

        original_run_tool = postgres_recovery_module.run_postgres_utility
        crash_after_database_restore = [False]

        def fail_after_database_restore(
            executable: str,
            arguments: list[str],
            *,
            environment: dict[str, str],
            timeout: int,
        ) -> str:
            result = original_run_tool(
                executable, arguments, environment=environment, timeout=timeout
            )
            if (
                Path(executable).name == "pg_restore"
                and f"--dbname={target_database}" in arguments
                and not crash_after_database_restore[0]
            ):
                crash_after_database_restore[0] = True
                raise RuntimeError("simulated crash after database restore")
            return result

        monkeypatch.setattr(
            postgres_recovery_module, "run_postgres_utility", fail_after_database_restore
        )
        with pytest.raises(RuntimeError, match="simulated crash after database restore"):
            restore_postgres_recovery_bundle(
                bundle=bundle,
                target_dsn=target_dsn,
                artifact_root=target_artifacts,
            )
        monkeypatch.setattr(postgres_recovery_module, "run_postgres_utility", original_run_tool)

        original_publish = FilesystemArtifactStore.publish

        def fail_after_artifact_publish(
            self: FilesystemArtifactStore, *args: Any, **kwargs: Any
        ) -> bool:
            original_publish(self, *args, **kwargs)
            raise RuntimeError("simulated crash after artifact publication")

        monkeypatch.setattr(
            FilesystemArtifactStore, "publish", fail_after_artifact_publish
        )
        with pytest.raises(RuntimeError, match="simulated crash after artifact publication"):
            restore_postgres_recovery_bundle(
                bundle=bundle,
                target_dsn=target_dsn,
                artifact_root=target_artifacts,
            )
        monkeypatch.setattr(FilesystemArtifactStore, "publish", original_publish)

        original_rotate = PostgresFencedStore.rotate_authority_epoch

        def fail_before_authority_commit(
            self: PostgresFencedStore, *args: Any, **kwargs: Any
        ) -> FencingToken:
            raise RuntimeError("simulated crash before authority transition")

        monkeypatch.setattr(
            PostgresFencedStore, "rotate_authority_epoch", fail_before_authority_commit
        )
        with pytest.raises(RuntimeError, match="simulated crash before authority transition"):
            restore_postgres_recovery_bundle(
                bundle=bundle,
                target_dsn=target_dsn,
                artifact_root=target_artifacts,
            )
        monkeypatch.setattr(
            PostgresFencedStore, "rotate_authority_epoch", original_rotate
        )

        def fail_after_authority_commit(
            self: PostgresFencedStore, *args: Any, **kwargs: Any
        ) -> FencingToken:
            original_rotate(self, *args, **kwargs)
            raise RuntimeError("simulated lost recovery acknowledgement")

        monkeypatch.setattr(
            PostgresFencedStore, "rotate_authority_epoch", fail_after_authority_commit
        )
        with pytest.raises(RuntimeError, match="simulated lost recovery acknowledgement"):
            restore_postgres_recovery_bundle(
                bundle=bundle,
                target_dsn=target_dsn,
                artifact_root=target_artifacts,
            )
        monkeypatch.setattr(
            PostgresFencedStore, "rotate_authority_epoch", original_rotate
        )

        # The recovery row is the durable acknowledgement when the caller lost
        # the response after the epoch transition committed.
        restored_token = restore_postgres_recovery_bundle(
            bundle=bundle,
            target_dsn=target_dsn,
            artifact_root=target_artifacts,
        )
        assert restored_token.tenant_id == tenant_id
        assert restored_token.authority_epoch != source_token.authority_epoch
        restored_store = PostgresFencedStore(target_dsn)
        assert restored_store.count_records(restored_token, "evidence") == 1
        assert restored_store.get_archive_head(restored_token).head_event_id == (
            "recovery-artifact-1"
        )
        restored_artifacts_store = FilesystemArtifactStore(target_artifacts)
        assert restored_artifacts_store.verify_published(
            tenant_id,
            artifact_key,
            hashlib.sha256(artifact_source.read_bytes()).hexdigest(),
        )
    finally:
        with driver.connect(admin_dsn, autocommit=True) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{source_database}" WITH (FORCE)')
            admin.execute(f'DROP DATABASE IF EXISTS "{target_database}" WITH (FORCE)')

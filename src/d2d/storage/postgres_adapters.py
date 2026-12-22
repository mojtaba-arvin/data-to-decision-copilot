"""Runtime protocol adapters backed by the optional fenced PostgreSQL store."""
from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from threading import Event, Lock, Thread
from typing import Any
from uuid import UUID, uuid4

from d2d.core.contracts import DecisionTrace, Evidence
from d2d.core.decision_trace import verify_decision_trace
from d2d.core.decision_trace_store import TraceStoreVerificationReport
from d2d.core.evidence_store import VerificationReport, validate_evidence
from d2d.protocols import AdapterCapabilities, EvidenceReader
from d2d.query_history import QueryHistoryItem
from d2d.storage.postgres import (
    FencingToken,
    PostgresFencedStore,
    StaleOwnerError,
)
from d2d.storage.postgres_outbox import FilesystemArtifactStore
from d2d.storage.postgres_paired_rotation import (
    PairedRotationHead,
    PairedRotationReconciliationReport,
    PostgresPairedRotationCoordinator,
    PostgresPairedRotationPublisher,
    PostgresPairedRotationReport,
)

TokenProvider = Callable[[], FencingToken]


def _digest(payload: dict[str, Any]) -> str:
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
        allow_nan=False,
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _journal_entry_digest(
    stream: str,
    sequence: int,
    record_id: str,
    record_sha256: str,
    previous_sha256: str,
) -> str:
    payload = {
        "schema_version": 1,
        "sequence": sequence,
        "evidence_id" if stream == "evidence" else "trace_id": record_id,
        "record_sha256": record_sha256,
        "previous_sha256": previous_sha256,
    }
    return _digest(payload)


def _trace_payload(trace: DecisionTrace) -> dict[str, Any]:
    return trace.model_dump(mode="json")


def _trace_digest(trace: DecisionTrace) -> str:
    return _digest(trace.model_dump(mode="json", exclude={"trace_sha256"}))


class PostgresLeaseKeeper:
    """Renew one tenant lease and fail all adapter operations after renewal loss."""

    def __init__(
        self,
        store: PostgresFencedStore,
        token: FencingToken,
        *,
        lease_seconds: int = 30,
    ) -> None:
        if not 1 <= lease_seconds <= 3600:
            raise ValueError("lease_seconds must be between 1 and 3600")
        self._store = store
        self._token = token
        self._lease_seconds = lease_seconds
        self._interval = max(0.1, lease_seconds / 3)
        self._lock = Lock()
        self._stop = Event()
        self._closed = False
        self._error: Exception | None = None
        self._thread = Thread(
            target=self._renew_loop,
            name=f"d2d-postgres-lease-{token.tenant_id}",
            daemon=True,
        )
        self._thread.start()

    def current_token(self) -> FencingToken:
        with self._lock:
            if self._closed:
                raise StaleOwnerError("PostgreSQL tenant lease keeper is closed")
            if self._error is not None:
                raise StaleOwnerError(
                    "PostgreSQL tenant lease renewal failed; storage is unavailable"
                ) from self._error
            return self._token

    def _renew_loop(self) -> None:
        while not self._stop.wait(self._interval):
            try:
                token = self.current_token()
                renewed = self._store.renew_fence(
                    token, lease_seconds=self._lease_seconds
                )
            except Exception as exc:
                with self._lock:
                    self._error = exc
                return
            with self._lock:
                if self._closed:
                    return
                self._token = renewed

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=self._interval + 1)


class PostgresEvidenceStore:
    """EvidenceStore protocol adapter with tenant-scoped fenced append and reads."""

    def __init__(
        self, store: PostgresFencedStore, token_provider: TokenProvider
    ) -> None:
        self._store = store
        self._token_provider = token_provider

    @property
    def capabilities(self) -> AdapterCapabilities:
        return AdapterCapabilities(
            adapter_id="d2d.postgresql-evidence-store",
            version="1",
            tenant_scoping=True,
            transactional_writes=True,
            durable_append=True,
            isolation_scope="tenant",
            limitations=(
                "Evidence verification checks checkpoint-linked hash chains; archive segment anchoring is not yet implemented.",
                "PostgreSQL storage is opt-in and does not replace the embedded SQLite default.",
            ),
        )

    def append(self, evidence: Evidence) -> int:
        validate_evidence(evidence)
        return self._store.append_evidence(
            self._token_provider(),
            evidence.evidence_id,
            evidence.model_dump(mode="json"),
        )

    def get(self, evidence_id: str) -> Evidence | None:
        record = self._store.get_record(
            self._token_provider(), "evidence", evidence_id
        )
        if record is None:
            return None
        _, payload, _ = record
        return Evidence.model_validate(payload)

    def count(self) -> int:
        return self._store.count_records(self._token_provider(), "evidence")

    def verify(self) -> VerificationReport:
        token = self._token_provider()
        checkpoint_sequence, previous_hash, records = self._store.read_journal_snapshot(
            token, "evidence"
        )
        for expected_sequence, record in enumerate(
            records, start=checkpoint_sequence + 1
        ):
            (
                sequence, evidence_id, payload, record_sha256,
                stored_previous, stored_entry,
            ) = record
            checked = expected_sequence - checkpoint_sequence - 1
            if sequence != expected_sequence:
                return VerificationReport(False, checked, "non-contiguous evidence sequence")
            if stored_previous != previous_hash:
                return VerificationReport(False, checked, "evidence previous-hash mismatch")
            try:
                evidence = Evidence.model_validate(payload)
                validate_evidence(evidence)
            except (TypeError, ValueError) as exc:
                return VerificationReport(False, checked, f"invalid evidence: {exc}")
            if evidence.evidence_id != evidence_id:
                return VerificationReport(False, checked, "evidence ID mismatch")
            if _digest(payload) != record_sha256:
                return VerificationReport(False, checked, "record digest mismatch")
            expected_entry = _journal_entry_digest(
                "evidence", sequence, evidence_id, record_sha256, previous_hash
            )
            if stored_entry != expected_entry:
                return VerificationReport(False, checked, "evidence entry-hash mismatch")
            previous_hash = stored_entry
        return VerificationReport(True, len(records))


class PostgresDecisionTraceStore:
    """TraceStore protocol adapter with fenced persistence and evidence-aware replay."""

    def __init__(
        self, store: PostgresFencedStore, token_provider: TokenProvider
    ) -> None:
        self._store = store
        self._token_provider = token_provider

    @property
    def capabilities(self) -> AdapterCapabilities:
        return AdapterCapabilities(
            adapter_id="d2d.postgresql-decision-trace-store",
            version="1",
            tenant_scoping=True,
            transactional_writes=True,
            durable_append=True,
            isolation_scope="tenant",
            limitations=(
                "Trace verification checks checkpoint-linked hash chains; archive segment anchoring is not yet implemented.",
                "PostgreSQL storage is opt-in and does not replace the embedded SQLite default.",
            ),
        )

    def append(self, trace: DecisionTrace) -> int:
        if _trace_digest(trace) != trace.trace_sha256:
            raise ValueError("decision trace digest mismatch")
        return self._store.append_decision_trace(
            self._token_provider(), trace.trace_id, _trace_payload(trace)
        )

    def get(self, trace_id: str) -> DecisionTrace | None:
        record = self._store.get_record(
            self._token_provider(), "decision_trace", trace_id
        )
        if record is None:
            return None
        _, payload, _ = record
        return DecisionTrace.model_validate(payload)

    def count(self) -> int:
        return self._store.count_records(self._token_provider(), "decision_trace")

    def verify(
        self,
        *,
        evidence_store: EvidenceReader | None = None,
        expected_schema_fingerprints: dict[str, str] | None = None,
    ) -> TraceStoreVerificationReport:
        token = self._token_provider()
        checkpoint_sequence, previous_hash, records = self._store.read_journal_snapshot(
            token, "decision_trace"
        )
        evidence_checked = 0
        for expected_sequence, record in enumerate(
            records, start=checkpoint_sequence + 1
        ):
            (
                sequence, trace_id, payload, record_sha256,
                stored_previous, stored_entry,
            ) = record
            checked = expected_sequence - checkpoint_sequence - 1
            if sequence != expected_sequence:
                return TraceStoreVerificationReport(
                    False, checked, evidence_checked,
                    "non-contiguous decision trace sequence",
                )
            if stored_previous != previous_hash:
                return TraceStoreVerificationReport(
                    False, checked, evidence_checked,
                    "decision trace previous-hash mismatch",
                )
            try:
                trace = DecisionTrace.model_validate(payload)
            except (TypeError, ValueError) as exc:
                return TraceStoreVerificationReport(
                    False, checked, evidence_checked, f"invalid trace: {exc}"
                )
            if trace.trace_id != trace_id:
                return TraceStoreVerificationReport(
                    False, checked, evidence_checked, "trace ID mismatch"
                )
            if _trace_digest(trace) != trace.trace_sha256:
                return TraceStoreVerificationReport(
                    False, checked, evidence_checked,
                    "decision trace digest mismatch",
                )
            if _digest(payload) != record_sha256:
                return TraceStoreVerificationReport(
                    False, checked, evidence_checked, "record digest mismatch"
                )
            expected_entry = _journal_entry_digest(
                "decision_trace", sequence, trace_id, record_sha256, previous_hash
            )
            if stored_entry != expected_entry:
                return TraceStoreVerificationReport(
                    False, checked, evidence_checked,
                    "decision trace entry-hash mismatch",
                )
            if evidence_store is not None:
                report = verify_decision_trace(
                    trace,
                    evidence_store=evidence_store,
                    expected_schema_fingerprints=expected_schema_fingerprints,
                )
                if not report.valid:
                    return TraceStoreVerificationReport(
                        False,
                        expected_sequence - checkpoint_sequence,
                        evidence_checked + report.evidence_checked,
                        f"trace {trace.trace_id}: {report.error}",
                    )
                evidence_checked += report.evidence_checked
            previous_hash = stored_entry
        return TraceStoreVerificationReport(True, len(records), evidence_checked)

    def list(
        self,
        *,
        limit: int = 100,
        evidence_store: EvidenceReader | None = None,
    ) -> list[DecisionTrace]:
        if not 1 <= limit <= 1_000:
            raise ValueError("trace list limit must be between 1 and 1000")
        report = self.verify(evidence_store=evidence_store)
        if not report.valid:
            raise ValueError(f"decision trace journal verification failed: {report.error}")
        records = self._store.list_records(
            self._token_provider(),
            "decision_trace",
            limit=limit,
            descending=True,
        )
        return [DecisionTrace.model_validate(payload) for _, _, payload, _ in records]

    def replay(
        self,
        trace_id: str,
        *,
        evidence_store: EvidenceReader,
        expected_schema_fingerprints: dict[str, str] | None = None,
    ) -> DecisionTrace:
        trace = self.get(trace_id)
        if trace is None:
            raise KeyError(f"decision trace not found: {trace_id}")
        report = self.verify(
            evidence_store=evidence_store,
            expected_schema_fingerprints=expected_schema_fingerprints,
        )
        if not report.valid:
            raise ValueError(f"decision trace replay verification failed: {report.error}")
        return trace


class PostgresQueryHistoryStore:
    """QueryHistoryStore protocol adapter; only metadata fields are persisted."""

    def __init__(
        self,
        store: PostgresFencedStore,
        token_provider: TokenProvider,
        *,
        max_records: int | None = None,
        close_callback: Callable[[], None] | None = None,
    ) -> None:
        if max_records is not None and max_records < 1:
            raise ValueError("max_records must be positive when configured")
        self._store = store
        self._token_provider = token_provider
        self._max_records = max_records
        self._close_callback = close_callback
        self._closed = False

    @property
    def max_records(self) -> int | None:
        return self._max_records

    @property
    def capabilities(self) -> AdapterCapabilities:
        return AdapterCapabilities(
            adapter_id="d2d.postgresql-query-history-store",
            version="1",
            tenant_scoping=True,
            transactional_writes=True,
            durable_append=True,
            bounded_execution=self._max_records is not None,
            isolation_scope="tenant",
            limitations=(
                "History is unbounded unless max_records is configured.",
                "PostgreSQL storage is opt-in and does not replace the embedded SQLite default.",
            ),
        )

    def append(self, item: QueryHistoryItem) -> None:
        self._store.append_query_history(
            self._token_provider(),
            item.evidence_id,
            item.as_dict(),
            max_records=self._max_records,
        )

    def list(self, *, limit: int = 100) -> list[QueryHistoryItem]:
        if not 1 <= limit <= 1_000:
            raise ValueError("history limit must be between 1 and 1000")
        if self._max_records is not None and limit > self._max_records:
            raise ValueError("history limit cannot exceed the configured retention bound")
        records = self._store.list_records(
            self._token_provider(),
            "query_history",
            limit=limit,
            descending=True,
        )
        return [QueryHistoryItem(**payload) for _, _, payload, _ in records]

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._close_callback is not None:
            self._close_callback()


@dataclass(slots=True)
class PostgresStorageAdapters:
    """One tenant's protocol adapters and the lease keeper that owns their token."""

    store: PostgresFencedStore
    evidence_store: PostgresEvidenceStore
    trace_store: PostgresDecisionTraceStore
    history_store: PostgresQueryHistoryStore
    lease_keeper: PostgresLeaseKeeper
    paired_rotation_publisher: PostgresPairedRotationPublisher | None = None
    paired_rotation_coordinator: PostgresPairedRotationCoordinator | None = None

    def current_token(self) -> FencingToken:
        return self.lease_keeper.current_token()

    def verify_paired_rotation_head(self) -> PairedRotationHead:
        """Verify the authoritative PostgreSQL head and its immutable artifacts."""
        if self.paired_rotation_publisher is None:
            raise RuntimeError("PostgreSQL paired-rotation artifact storage is not configured")
        return self.paired_rotation_publisher.verify_authoritative_head()

    def reconcile_paired_rotations(self) -> PairedRotationReconciliationReport:
        """Resume pending paired artifact publication under the current fence."""
        if self.paired_rotation_publisher is None:
            raise RuntimeError("PostgreSQL paired-rotation artifact storage is not configured")
        return self.paired_rotation_publisher.reconcile_pending()

    def rotate_paired_journals(self) -> PostgresPairedRotationReport:
        """Create and publish one coherent PostgreSQL Evidence/DecisionTrace pair."""
        if self.paired_rotation_coordinator is None:
            raise RuntimeError("PostgreSQL paired-rotation artifact storage is not configured")
        return self.paired_rotation_coordinator.rotate()

    def close(self) -> None:
        self.history_store.close()


def create_postgres_storage_adapters(
    dsn: str,
    *,
    tenant_id: str,
    max_history_records: int | None = None,
    lease_seconds: int = 30,
    owner_id: UUID | None = None,
    authority_epoch: UUID | None = None,
    artifact_root: str | Path | None = None,
) -> PostgresStorageAdapters:
    """Initialize/acquire one tenant and return protocol adapters with lease renewal."""
    if max_history_records is not None and max_history_records < 1:
        raise ValueError("max_history_records must be positive when configured")
    store = PostgresFencedStore(dsn)
    store.apply_schema()
    token = store.initialize_or_acquire_fence(
        tenant_id=tenant_id,
        owner_id=owner_id or uuid4(),
        authority_epoch=authority_epoch or uuid4(),
        lease_seconds=lease_seconds,
    )
    lease_keeper = PostgresLeaseKeeper(
        store, token, lease_seconds=lease_seconds
    )
    token_provider = lease_keeper.current_token
    paired_rotation_publisher: PostgresPairedRotationPublisher | None = None
    paired_rotation_coordinator: PostgresPairedRotationCoordinator | None = None
    try:
        if artifact_root is not None:
            artifact_store = FilesystemArtifactStore(Path(artifact_root))
            paired_rotation_publisher = PostgresPairedRotationPublisher(
                store,
                token_provider,
                artifact_store,
                tenant_id=tenant_id,
            )
            reconciliation = paired_rotation_publisher.reconcile_pending()
            if (
                reconciliation.pending_rotation_ids
                or reconciliation.failed_rotation_ids
                or reconciliation.corrupt_rotation_ids
            ):
                raise RuntimeError(
                    "PostgreSQL paired journal rotation recovery is incomplete; "
                    "refusing to start with unresolved or corrupt authoritative state"
                )
            paired_rotation_publisher.verify_authoritative_head()
            paired_rotation_coordinator = PostgresPairedRotationCoordinator(
                store,
                token_provider,
                artifact_store,
                paired_rotation_publisher,
                tenant_id=tenant_id,
            )
        return PostgresStorageAdapters(
            store=store,
            evidence_store=PostgresEvidenceStore(store, token_provider),
            trace_store=PostgresDecisionTraceStore(store, token_provider),
            history_store=PostgresQueryHistoryStore(
                store,
                token_provider,
                max_records=max_history_records,
                close_callback=lease_keeper.close,
            ),
            lease_keeper=lease_keeper,
            paired_rotation_publisher=paired_rotation_publisher,
            paired_rotation_coordinator=paired_rotation_coordinator,
        )
    except BaseException:
        lease_keeper.close()
        raise

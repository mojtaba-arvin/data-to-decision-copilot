from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from d2d.connectors.base import SchemaSnapshot, TableInfo, TableSchema
from d2d.connectors.source_contracts import (
    SourceCapabilities,
    SourceChangeType,
    SourceCursor,
    SourceIdentity,
    SourceProvenance,
    SourceReadError,
    SourceReadPage,
    SourceReadRequest,
    SourceRecordChange,
    SourceSnapshot,
    source_snapshot_digest,
)
from d2d.testing.conformance import (
    ConformanceError,
    assert_incremental_source_conforms,
)

NOW = datetime(2026, 12, 26, 0, 0, tzinfo=UTC)
SCHEMA_FINGERPRINT = "a" * 64
RESULT_SHA = "b" * 64
IDENTITY = SourceIdentity(
    source_id="source.sales",
    provider_id="provider.reference",
    provider_version="1.0.0",
    reference="https://docs.example.invalid/source-contract",
)
SCHEMA = SchemaSnapshot(tables=(), fingerprint=SCHEMA_FINGERPRINT)
WATERMARK = "watermark-2026-12-25"
SNAPSHOT_ID = source_snapshot_digest(
    IDENTITY,
    schema_fingerprint=SCHEMA_FINGERPRINT,
    watermark=WATERMARK,
)


class FakeIncrementalSource:
    def __init__(
        self,
        *,
        delay_seconds: float = 0.0,
        provider_id: str = IDENTITY.provider_id,
        capabilities: SourceCapabilities | None = None,
    ) -> None:
        self.delay_seconds = delay_seconds
        self.provider_id = provider_id
        self._capabilities = capabilities or SourceCapabilities(
            full_read=True,
            incremental_read=True,
            pagination=True,
            idempotency=True,
            deletions=True,
            corrections=True,
            schema_evolution=True,
            max_page_size=50,
            max_timeout_seconds=2.0,
            rate_limit_per_minute=60,
        )
        self._snapshot = SourceSnapshot(
            identity=IDENTITY,
            schema=SCHEMA,
            snapshot_id=SNAPSHOT_ID,
            created_at=NOW,
            watermark=WATERMARK,
        )

    @property
    def identity(self) -> SourceIdentity:
        return IDENTITY

    @property
    def capabilities(self) -> SourceCapabilities:
        return self._capabilities

    def list_tables(self, *, include_views: bool = False) -> tuple[TableInfo, ...]:
        del include_views
        return ()

    def describe_table(self, schema: str, table: str) -> TableSchema:
        raise LookupError(f"unknown relation {schema}.{table}")

    def snapshot(self, *, include_views: bool = False) -> SchemaSnapshot:
        del include_views
        return SCHEMA

    def source_snapshot(self, *, include_views: bool = False) -> SourceSnapshot:
        del include_views
        return self._snapshot

    async def read_page(self, request: SourceReadRequest) -> SourceReadPage:
        if self.delay_seconds:
            await asyncio.sleep(self.delay_seconds)
        if request.mode == "full" and request.cursor is None:
            records = (
                self._record(
                    request,
                    record_id="record-1",
                    record_version="1",
                    change_type="upsert",
                    effective_at=NOW,
                    observed_at=NOW + timedelta(minutes=2),
                    payload={"amount": 100, "currency": "USD"},
                ),
            )
            next_cursor = SourceCursor(
                source_id=IDENTITY.source_id,
                snapshot_id=SNAPSHOT_ID,
                schema_fingerprint=SCHEMA_FINGERPRINT,
                page_sequence=1,
                token="opaque-full-cursor",
            )
            has_more = True
        elif request.mode == "full":
            records = (
                self._record(
                    request,
                    record_id="record-2",
                    record_version="1",
                    change_type="upsert",
                    effective_at=NOW,
                    observed_at=NOW + timedelta(minutes=2),
                    payload={"amount": 125, "currency": "USD"},
                ),
            )
            next_cursor = None
            has_more = False
        else:
            records = (
                self._record(
                    request,
                    record_id="record-1",
                    record_version="2",
                    previous_version="1",
                    change_type="correction",
                    effective_at=NOW - timedelta(days=1),
                    observed_at=NOW + timedelta(minutes=3),
                    payload={"amount": 105, "currency": "USD"},
                ),
                self._record(
                    request,
                    record_id="record-2",
                    record_version="2",
                    previous_version="1",
                    change_type="delete",
                    effective_at=NOW - timedelta(days=1),
                    observed_at=NOW + timedelta(minutes=3),
                    payload=None,
                ),
            )
            next_cursor = None
            has_more = False
        return SourceReadPage(
            source_id=IDENTITY.source_id,
            snapshot_id=SNAPSHOT_ID,
            schema_fingerprint=SCHEMA_FINGERPRINT,
            request_id=request.request_id,
            idempotency_key=request.idempotency_key,
            page_sequence=request.expected_page_sequence,
            records=records,
            fetched_at=NOW + timedelta(minutes=4),
            has_more=has_more,
            next_cursor=next_cursor,
            watermark=request.watermark or WATERMARK,
            rate_limit_remaining=9,
            rate_limit_reset_at=NOW + timedelta(minutes=5),
        )

    def _record(
        self,
        request: SourceReadRequest,
        *,
        record_id: str,
        record_version: str,
        change_type: SourceChangeType,
        effective_at: datetime,
        observed_at: datetime,
        payload: dict[str, object] | None,
        previous_version: str | None = None,
    ) -> SourceRecordChange:
        provenance = SourceProvenance(
            source_id=IDENTITY.source_id,
            provider_id=self.provider_id,
            provider_version=IDENTITY.provider_version,
            snapshot_id=SNAPSHOT_ID,
            schema_fingerprint=SCHEMA_FINGERPRINT,
            record_id=record_id,
            record_version=record_version,
            request_id=request.request_id,
            idempotency_key=request.idempotency_key,
            observed_at=observed_at,
            effective_at=effective_at,
            cursor_sha256=request.cursor.token_sha256 if request.cursor else None,
        )
        return SourceRecordChange(
            record_id=record_id,
            change_type=change_type,
            record_version=record_version,
            previous_version=previous_version,
            payload=payload,
            effective_at=effective_at,
            observed_at=observed_at,
            provenance=provenance,
        )


def _requests() -> tuple[SourceReadRequest, SourceReadRequest]:
    full = SourceReadRequest(
        source_id=IDENTITY.source_id,
        snapshot_id=SNAPSHOT_ID,
        schema_fingerprint=SCHEMA_FINGERPRINT,
        mode="full",
        page_size=10,
        timeout_seconds=1.0,
        request_id="request-full",
        idempotency_key="idempotency-full",
    )
    incremental = SourceReadRequest(
        source_id=IDENTITY.source_id,
        snapshot_id=SNAPSHOT_ID,
        schema_fingerprint=SCHEMA_FINGERPRINT,
        mode="incremental",
        page_size=10,
        timeout_seconds=1.0,
        request_id="request-incremental",
        idempotency_key="idempotency-incremental",
        watermark=WATERMARK,
    )
    return full, incremental


def test_source_snapshot_identity_is_deterministic_and_schema_bound():
    first = source_snapshot_digest(
        IDENTITY,
        schema_fingerprint=SCHEMA_FINGERPRINT,
        watermark=WATERMARK,
    )
    same = source_snapshot_digest(
        IDENTITY,
        schema_fingerprint=SCHEMA_FINGERPRINT,
        watermark=WATERMARK,
    )
    changed_schema = source_snapshot_digest(
        IDENTITY,
        schema_fingerprint=RESULT_SHA,
        watermark=WATERMARK,
    )
    changed_watermark = source_snapshot_digest(
        IDENTITY,
        schema_fingerprint=SCHEMA_FINGERPRINT,
        watermark="watermark-next",
    )

    assert first == same == SNAPSHOT_ID
    assert changed_schema != first
    assert changed_watermark != first
    with pytest.raises(ValueError, match="snapshot_id"):
        SourceSnapshot(
            identity=IDENTITY,
            schema=SCHEMA,
            snapshot_id="0" * 64,
            created_at=NOW,
            watermark=WATERMARK,
        )


def test_source_capabilities_and_request_cursor_ownership_fail_closed():
    with pytest.raises(ValueError, match="idempotent replay"):
        SourceCapabilities(incremental_read=True, idempotency=False)
    with pytest.raises(ValueError, match="require incremental reads"):
        SourceCapabilities(deletions=True, incremental_read=False)

    cursor = SourceCursor(
        source_id=IDENTITY.source_id,
        snapshot_id=SNAPSHOT_ID,
        schema_fingerprint=SCHEMA_FINGERPRINT,
        page_sequence=1,
        token="opaque-cursor",
    )
    with pytest.raises(ValueError, match="not owned"):
        SourceReadRequest(
            source_id="source.other",
            snapshot_id=SNAPSHOT_ID,
            schema_fingerprint=SCHEMA_FINGERPRINT,
            mode="full",
            page_size=10,
            timeout_seconds=1,
            request_id="request",
            idempotency_key="key",
            cursor=cursor,
        )
    full, _ = _requests()
    wrong_sequence = SourceCursor(
        source_id=IDENTITY.source_id,
        snapshot_id=SNAPSHOT_ID,
        schema_fingerprint=SCHEMA_FINGERPRINT,
        page_sequence=2,
        token="wrong-sequence",
    )
    with pytest.raises(ValueError, match="next-page cursor"):
        full.for_next_page(wrong_sequence)


def test_change_contract_preserves_late_effective_time_and_tombstones():
    source = FakeIncrementalSource()
    _, incremental = _requests()
    page = asyncio.run(source.read_page(incremental))
    correction, deletion = page.records

    assert correction.change_type == "correction"
    assert correction.effective_at < correction.observed_at
    assert correction.previous_version == "1"
    assert deletion.change_type == "delete"
    assert deletion.payload is None
    assert deletion.previous_version == "1"
    bad_delete_provenance = SourceProvenance(
        source_id=IDENTITY.source_id,
        provider_id=IDENTITY.provider_id,
        provider_version=IDENTITY.provider_version,
        snapshot_id=SNAPSHOT_ID,
        schema_fingerprint=SCHEMA_FINGERPRINT,
        record_id="bad-delete",
        record_version="2",
        request_id=incremental.request_id,
        idempotency_key=incremental.idempotency_key,
        observed_at=NOW,
        effective_at=NOW,
    )
    with pytest.raises(ValueError, match="deletions require"):
        SourceRecordChange(
            record_id="bad-delete",
            change_type="delete",
            record_version="2",
            previous_version="1",
            payload={"unexpected": True},
            effective_at=NOW,
            observed_at=NOW,
            provenance=bad_delete_provenance,
        )


def test_source_read_errors_encode_retry_and_schema_evolution_semantics():
    error = SourceReadError(
        code="rate_limited",
        source_id=IDENTITY.source_id,
        request_id="request-rate-limit",
        safe_message="provider rate limit reached",
        retryable=True,
        retry_after_seconds=2.5,
    )
    assert error.retryable is True
    assert error.retry_after_seconds == 2.5
    with pytest.raises(ValueError, match="retry delay"):
        SourceReadError(
            code="rate_limited",
            source_id=IDENTITY.source_id,
            request_id="request-rate-limit",
            safe_message="provider rate limit reached",
            retryable=True,
        )
    with pytest.raises(ValueError, match="not retryable"):
        SourceReadError(
            code="schema_changed",
            source_id=IDENTITY.source_id,
            request_id="request-schema-change",
            safe_message="rediscover schema and create a new snapshot",
            retryable=True,
        )


def test_incremental_source_conformance_checks_replay_pagination_and_provenance():
    full, incremental = _requests()
    report = asyncio.run(
        assert_incremental_source_conforms(
            FakeIncrementalSource(),
            full_request=full,
            incremental_request=incremental,
        )
    )

    assert report.adapter == "FakeIncrementalSource"
    assert report.records_checked == 4
    assert {
        "snapshot-stability",
        "full-read",
        "incremental-read",
        "idempotent-replay",
        "pagination",
        "cursor-ownership",
        "record-provenance",
        "change-semantics",
    }.issubset(report.checks)


def test_incremental_source_conformance_rejects_unbound_provenance():
    full, incremental = _requests()
    with pytest.raises(ConformanceError, match="record provenance"):
        asyncio.run(
            assert_incremental_source_conforms(
                FakeIncrementalSource(provider_id="provider.wrong"),
                full_request=full,
                incremental_request=incremental,
            )
        )


def test_incremental_source_conformance_enforces_timeout_and_propagates_cancellation():
    full, incremental = _requests()
    short_request = SourceReadRequest(
        source_id=full.source_id,
        snapshot_id=full.snapshot_id,
        schema_fingerprint=full.schema_fingerprint,
        mode="full",
        page_size=full.page_size,
        timeout_seconds=0.01,
        request_id=full.request_id,
        idempotency_key=full.idempotency_key,
    )
    with pytest.raises(ConformanceError, match="timeout-bound"):
        asyncio.run(
            assert_incremental_source_conforms(
                FakeIncrementalSource(delay_seconds=0.1),
                full_request=short_request,
                incremental_request=incremental,
            )
        )

    async def cancel_probe() -> None:
        task = asyncio.create_task(
            assert_incremental_source_conforms(
                FakeIncrementalSource(delay_seconds=1.0),
                full_request=full,
                incremental_request=incremental,
            )
        )
        await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancel_probe())

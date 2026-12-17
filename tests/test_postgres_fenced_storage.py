"""Opt-in integration tests for PostgreSQL-authoritative tenant persistence."""
from __future__ import annotations

import importlib
import os
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from uuid import uuid4

import pytest

from d2d.storage.postgres import FencingToken, PostgresFencedStore, StaleOwnerError

DSN = os.getenv("D2D_TEST_POSTGRES_DSN") or os.getenv("DATABASE_URL")
pytestmark = pytest.mark.skipif(not DSN, reason="D2D_TEST_POSTGRES_DSN is not configured")
StoreFixture = tuple[PostgresFencedStore, FencingToken, Any]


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


def test_fenced_append_persists_all_relational_streams(
    store_and_token: StoreFixture,
) -> None:
    store, token, _ = store_and_token
    assert store.append_evidence(token, "evidence-1", {"query_sha256": "a" * 64}) == 1
    assert store.append_decision_trace(token, "trace-1", {"evidence_id": "evidence-1"}) == 1
    assert store.append_query_history(
        token,
        "evidence-1",
        {
            "question": "count rows",
            "evidence_sequence": 1,
            "schema_fingerprint": "a" * 64,
            "planner_reference": "planner@1",
            "created_at": "2026-12-17T00:00:00+00:00",
        },
    ) == 1

    with _connect() as connection:
        evidence = connection.execute(
            "SELECT payload->>'query_sha256' FROM d2d_evidence_records WHERE tenant_id = %s",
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
    assert evidence == ("a" * 64,)
    assert trace_count == 1
    assert history_count == 1


def test_duplicate_append_rolls_back_sequence_allocation(
    store_and_token: StoreFixture,
) -> None:
    store, token, unique_violation = store_and_token
    assert store.append_evidence(token, "same-id", {"value": 1}) == 1
    with pytest.raises(unique_violation):
        store.append_evidence(token, "same-id", {"value": 2})
    assert store.append_evidence(token, "next-id", {"value": 3}) == 2


def test_query_history_retention_is_applied_in_the_same_transaction(
    store_and_token: StoreFixture,
) -> None:
    store, token, _ = store_and_token
    for index in range(1, 4):
        store.append_query_history(
            token,
            f"evidence-{index}",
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
    assert store.append_evidence(successor, "current-record", {"value": "accepted"}) == 1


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

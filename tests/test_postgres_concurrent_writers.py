"""Independent-process PostgreSQL write-concurrency qualification.

This proves transaction serialization for concurrent workers sharing one active
fencing generation. It is not evidence that multiple distinct owners or hosts
may serve concurrently; the deployment contract remains single-owner.
"""
from __future__ import annotations

import multiprocessing
import os
import time
from typing import Any
from uuid import uuid4

import pytest

from d2d.core.evidence import create_execution_evidence
from d2d.core.sql_executor import QueryResult
from d2d.core.sql_executor import QueryResult
from d2d.storage.postgres import FencingToken, PostgresFencedStore
from d2d.storage.postgres_adapters import PostgresEvidenceStore, PostgresLeaseKeeper

DSN = os.getenv("D2D_TEST_POSTGRES_DSN") or os.getenv("DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not DSN, reason="D2D_TEST_POSTGRES_DSN is not configured"
)


def _concurrent_writer(
    dsn: str,
    token: FencingToken,
    worker: int,
    writes: int,
    outcomes: Any,
) -> None:
    store = PostgresFencedStore(dsn)
    appended: list[tuple[str, int]] = []
    try:
        for ordinal in range(writes):
            evidence = create_execution_evidence(
                sql=f"SELECT {worker * writes + ordinal} AS value",
                dialect="duckdb",
                result=QueryResult(
                    columns=("value",),
                    rows=((worker * writes + ordinal,),),
                    captured_rows=1,
                    output_bytes=24,
                    truncated=False,
                ),
                source_id=f"concurrent-worker-{worker}",
                schema_fingerprint="e" * 64,
                execution_ms=1.0,
            )
            sequence = store.append_evidence(
                token,
                evidence.evidence_id,
                evidence.model_dump(mode="json"),
            )
            appended.append((evidence.evidence_id, sequence))
        outcomes.put((worker, appended, None))
    except Exception as exc:
        outcomes.put((worker, appended, f"{type(exc).__name__}: {exc}"))
        raise


def test_independent_process_writers_preserve_contiguous_evidence_journal() -> None:
    assert DSN is not None
    store = PostgresFencedStore(DSN)
    store.apply_schema()
    token = store.initialize_tenant(
        tenant_id=f"concurrent-{uuid4()}",
        authority_epoch=uuid4(),
        owner_id=uuid4(),
        lease_seconds=180,
    )

    worker_count = 4
    writes_per_worker = 12
    expected_count = worker_count * writes_per_worker
    context = multiprocessing.get_context("spawn")
    outcomes = context.Queue()
    processes = [
        context.Process(
            target=_concurrent_writer,
            args=(DSN, token, worker, writes_per_worker, outcomes),
        )
        for worker in range(worker_count)
    ]

    try:
        for process in processes:
            process.start()
        for process in processes:
            process.join(timeout=60)
            assert not process.is_alive(), "concurrent PostgreSQL writer exceeded 60 seconds"
            assert process.exitcode == 0

        batches = [outcomes.get(timeout=5) for _ in processes]
        assert all(error is None for _, _, error in batches), batches
        assert {worker for worker, _, _ in batches} == set(range(worker_count))

        appended = [item for _, batch, _ in batches for item in batch]
        assert len(appended) == expected_count
        assert len({record_id for record_id, _ in appended}) == expected_count
        assert sorted(sequence for _, sequence in appended) == list(
            range(1, expected_count + 1)
        )

        records = store.list_records(token, "evidence")
        assert len(records) == expected_count
        assert [record[0] for record in records] == list(
            range(1, expected_count + 1)
        )
        assert store.count_records(token, "evidence") == expected_count
        verification = PostgresEvidenceStore(store, lambda: token).verify()
        assert verification.valid
    finally:
        for process in processes:
            if process.is_alive():
                process.kill()
                process.join(timeout=5)
        for process in processes:
            if process.exitcode is None:
                process.join(timeout=1)
        outcomes.close()
        outcomes.join_thread()



def _sustained_writer(
    dsn: str, token: FencingToken, worker: int, stop: Any, outcomes: Any
) -> None:
    store = PostgresFencedStore(dsn)
    count = 0
    try:
        while not stop.is_set():
            evidence = create_execution_evidence(
                sql=f"SELECT {worker * 1_000_000 + count} AS value",
                dialect="duckdb",
                result=QueryResult(
                    columns=("value",),
                    rows=((worker * 1_000_000 + count,),),
                    captured_rows=1,
                    output_bytes=24,
                    truncated=False,
                ),
                source_id=f"sustained-worker-{worker}",
                schema_fingerprint="f" * 64,
                execution_ms=1.0,
            )
            store.append_evidence(
                token, evidence.evidence_id, evidence.model_dump(mode="json")
            )
            count += 1
        outcomes.put((worker, count, None))
    except Exception as exc:
        outcomes.put((worker, count, f"{type(exc).__name__}: {exc}"))
        raise


def test_sustained_concurrent_writes_survive_repeated_lease_renewal() -> None:
    assert DSN is not None
    store = PostgresFencedStore(DSN)
    store.apply_schema()
    token = store.initialize_tenant(
        tenant_id=f"sustained-{uuid4()}",
        authority_epoch=uuid4(),
        owner_id=uuid4(),
        lease_seconds=6,
    )
    keeper = PostgresLeaseKeeper(store, token, lease_seconds=6)
    context = multiprocessing.get_context("spawn")
    stop = context.Event()
    outcomes = context.Queue()
    worker_count = 6
    processes = [
        context.Process(
            target=_sustained_writer,
            args=(DSN, token, worker, stop, outcomes),
        )
        for worker in range(worker_count)
    ]
    try:
        for process in processes:
            process.start()
        soak_seconds = int(os.getenv("D2D_TEST_POSTGRES_SOAK_SECONDS", "30"))
        if not 30 <= soak_seconds <= 900:
            raise ValueError("D2D_TEST_POSTGRES_SOAK_SECONDS must be between 30 and 900")
        deadline = time.monotonic() + soak_seconds
        renewals_observed = 0
        while time.monotonic() < deadline:
            keeper.current_token()
            renewals_observed += 1
            time.sleep(0.25)
        assert renewals_observed >= soak_seconds * 4

        stop.set()
        for process in processes:
            process.join(timeout=45)
            if process.is_alive():
                process.kill()
                process.join(timeout=5)
        assert all(process.exitcode == 0 for process in processes)

        final_token = keeper.current_token()
        batches = [outcomes.get(timeout=10) for _ in processes]
        assert all(error is None for _, _, error in batches), batches
        assert {worker for worker, _, _ in batches} == set(range(worker_count))
        assert sum(count for _, count, _ in batches) >= worker_count
        records = store.list_records(final_token, "evidence")
        assert len(records) == sum(count for _, count, _ in batches)
        assert [record[0] for record in records] == list(range(1, len(records) + 1))
        assert store.count_records(final_token, "evidence") == len(records)
        verification = PostgresEvidenceStore(store, keeper.current_token).verify()
        assert verification.valid
    finally:
        stop.set()
        for process in processes:
            if process.is_alive():
                process.kill()
                process.join(timeout=5)
        keeper.close()
        outcomes.close()
        outcomes.join_thread()

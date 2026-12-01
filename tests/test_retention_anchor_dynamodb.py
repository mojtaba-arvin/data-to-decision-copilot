from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from typing import Any

import pytest

from d2d.core.retention_anchor_dynamodb import DynamoDBRetentionAnchorHeadGuard
from d2d.core.retention_anchors import RetentionAnchorHead


class _ConditionalFailure(Exception):
    response = {"Error": {"Code": "ConditionalCheckFailedException"}}

class _FakeDynamoDB:
    def __init__(self) -> None:
        self.item: dict[str, Any] | None = None
        self.lock = threading.Lock()
        self.lose_next_response = False
        self.fail_reads = False
        self.fail_writes = False
        self.consistent_reads: list[bool] = []
        self.meta = SimpleNamespace(
            config=SimpleNamespace(
                connect_timeout=1,
                read_timeout=1,
                retries={"total_max_attempts": 1},
            )
        )

    def get_item(self, **kwargs: Any) -> dict[str, Any]:
        if self.fail_reads:
            raise TimeoutError("simulated provider read outage")
        self.consistent_reads.append(kwargs["ConsistentRead"])
        with self.lock:
            return {"Item": dict(self.item)} if self.item is not None else {}

    def put_item(self, **kwargs: Any) -> dict[str, Any]:
        if self.fail_writes:
            raise TimeoutError("simulated provider write outage")
        with self.lock:
            condition = kwargs["ConditionExpression"]
            values = kwargs.get("ExpressionAttributeValues", {})
            if "attribute_not_exists" in condition:
                if self.item is not None:
                    raise _ConditionalFailure
            elif (
                self.item is None
                or self.item["generation"]["N"] != values[":generation"]["N"]
                or self.item["sha256"]["S"] != values[":sha256"]["S"]
            ):
                raise _ConditionalFailure
            self.item = dict(kwargs["Item"])
            if self.lose_next_response:
                self.lose_next_response = False
                raise TimeoutError("simulated lost response")
        return {}

def _head(generation: int, digest: str) -> RetentionAnchorHead:
    return RetentionAnchorHead(generation, digest * 64)

def _guard(client: _FakeDynamoDB) -> DynamoDBRetentionAnchorHeadGuard:
    return DynamoDBRetentionAnchorHeadGuard(client=client, table_name="retention-anchor-heads")

def test_read_head_uses_strong_consistency_and_validates_shape() -> None:
    client = _FakeDynamoDB()
    guard = _guard(client)
    assert guard.read_head() is None
    assert client.consistent_reads == [True]
    client.item = {
        "guard_id": {"S": "retention-anchor-head"},
        "generation": {"N": "3"},
        "sha256": {"S": "a" * 64},
    }
    assert guard.read_head() == _head(3, "a")

def test_compare_and_swap_creates_and_advances_head() -> None:
    client = _FakeDynamoDB()
    guard = _guard(client)
    first, second = _head(1, "a"), _head(2, "b")
    assert guard.compare_and_swap(None, first)
    assert guard.compare_and_swap(first, second)
    assert guard.read_head() == second

def test_compare_and_swap_rejects_stale_generation_and_fork() -> None:
    client = _FakeDynamoDB()
    guard = _guard(client)
    first = _head(1, "a")
    assert guard.compare_and_swap(None, first)
    assert not guard.compare_and_swap(None, _head(1, "b"))
    assert not guard.compare_and_swap(_head(1, "b"), _head(2, "c"))
    assert guard.read_head() == first

def test_compare_and_swap_is_idempotent_after_lost_success_response() -> None:
    client = _FakeDynamoDB()
    guard = _guard(client)
    first = _head(1, "a")
    client.lose_next_response = True
    with pytest.raises(TimeoutError, match="lost response"):
        guard.compare_and_swap(None, first)
    assert guard.compare_and_swap(None, first)
    assert guard.read_head() == first

def test_concurrent_initial_writers_have_exactly_one_winner() -> None:
    client = _FakeDynamoDB()
    guard = _guard(client)
    candidates = [_head(1, "a"), _head(1, "b")]
    def attempt(candidate: RetentionAnchorHead) -> bool:
        return guard.compare_and_swap(None, candidate)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, candidates))
    assert sorted(results) == [False, True]
    assert guard.read_head() in candidates

def test_malformed_stored_head_fails_closed() -> None:
    client = _FakeDynamoDB()
    client.item = {
        "guard_id": {"S": "retention-anchor-head"},
        "generation": {"N": "0"},
        "sha256": {"S": "a" * 64},
    }
    with pytest.raises(ValueError, match="out of range"):
        _guard(client).read_head()

def test_table_name_is_required() -> None:
    with pytest.raises(ValueError, match="table name"):
        DynamoDBRetentionAnchorHeadGuard(client=_FakeDynamoDB(), table_name=" ")


def test_client_requires_bounded_sdk_requests() -> None:
    client = _FakeDynamoDB()
    client.meta.config.retries = {"total_max_attempts": 2}
    with pytest.raises(ValueError, match="exactly one SDK attempt"):
        DynamoDBRetentionAnchorHeadGuard(client=client, table_name="retention-anchor-heads")


def test_compare_and_swap_rejects_skipped_or_rollback_generations() -> None:
    client = _FakeDynamoDB()
    guard = _guard(client)
    first = _head(1, "a")
    assert guard.compare_and_swap(None, first)

    with pytest.raises(ValueError, match="advance by exactly one"):
        guard.compare_and_swap(first, _head(3, "c"))
    with pytest.raises(ValueError, match="advance by exactly one"):
        guard.compare_and_swap(first, _head(1, "b"))

    empty_client = _FakeDynamoDB()
    with pytest.raises(ValueError, match="first.*generation must be one"):
        _guard(empty_client).compare_and_swap(None, _head(2, "b"))

    assert guard.read_head() == first


def test_provider_read_outage_propagates_without_local_fallback() -> None:
    client = _FakeDynamoDB()
    client.fail_reads = True

    with pytest.raises(TimeoutError, match="provider read outage"):
        _guard(client).read_head()

    assert client.item is None


def test_provider_write_outage_fails_closed_without_advancing_head() -> None:
    client = _FakeDynamoDB()
    client.fail_writes = True

    with pytest.raises(TimeoutError, match="provider write outage"):
        _guard(client).compare_and_swap(None, _head(1, "a"))

    assert client.item is None

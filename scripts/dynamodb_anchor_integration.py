from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Protocol

import boto3
from botocore.config import Config

from d2d.core.retention_anchor_dynamodb import DynamoDBRetentionAnchorHeadGuard
from d2d.core.retention_anchors import RetentionAnchorHead


class _DynamoDBClient(Protocol):
    meta: Any

    def get_item(self, **kwargs: Any) -> Any: ...

    def put_item(self, **kwargs: Any) -> Any: ...


class _LostResponseClient:
    def __init__(self, client: _DynamoDBClient) -> None:
        self._client = client
        self.meta = client.meta
        self._lose_next_response = True

    def get_item(self, **kwargs: Any) -> Any:
        return self._client.get_item(**kwargs)

    def put_item(self, **kwargs: Any) -> Any:
        response = self._client.put_item(**kwargs)
        if self._lose_next_response:
            self._lose_next_response = False
            raise TimeoutError("simulated lost successful response")
        return response


def main() -> None:
    client = boto3.client(
        "dynamodb",
        endpoint_url=os.environ.get("D2D_DYNAMODB_ENDPOINT", "http://127.0.0.1:4566"),
        region_name="us-east-1",
        aws_access_key_id=os.environ.get("AWS_ACCESS_KEY_ID", "test"),
        aws_secret_access_key=os.environ.get("AWS_SECRET_ACCESS_KEY", "test"),
        config=Config(connect_timeout=2, read_timeout=5, retries={"total_max_attempts": 1}),
    )
    table = "d2d-retention-anchor-heads"
    client.create_table(
        TableName=table,
        KeySchema=[{"AttributeName": "guard_id", "KeyType": "HASH"}],
        AttributeDefinitions=[{"AttributeName": "guard_id", "AttributeType": "S"}],
        BillingMode="PAY_PER_REQUEST",
    )
    client.get_waiter("table_exists").wait(TableName=table)
    first_guard = DynamoDBRetentionAnchorHeadGuard(client=client, table_name=table)
    second_guard = DynamoDBRetentionAnchorHeadGuard(client=client, table_name=table)
    first = RetentionAnchorHead(1, "a" * 64)
    fork = RetentionAnchorHead(1, "b" * 64)

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(
            pool.map(
                lambda candidate: first_guard.compare_and_swap(None, candidate),
                [first, fork],
            )
        )
    assert sorted(outcomes) == [False, True]
    current = first_guard.read_head()
    assert current in (first, fork)
    assert not second_guard.compare_and_swap(None, RetentionAnchorHead(1, "c" * 64))

    client.delete_item(TableName=table, Key={"guard_id": {"S": "retention-anchor-head"}})
    lost_response_guard = DynamoDBRetentionAnchorHeadGuard(
        client=_LostResponseClient(client), table_name=table
    )
    replacement = RetentionAnchorHead(3, "d" * 64)
    try:
        lost_response_guard.compare_and_swap(None, replacement)
    except TimeoutError:
        pass
    else:
        raise AssertionError("lost-response fixture did not raise")
    assert lost_response_guard.compare_and_swap(None, replacement)
    assert first_guard.read_head() == replacement
    next_head = RetentionAnchorHead(4, "e" * 64)
    assert second_guard.compare_and_swap(replacement, next_head)
    assert not first_guard.compare_and_swap(replacement, RetentionAnchorHead(5, "f" * 64))
    assert first_guard.read_head() == next_head

    print("PASS: DynamoDB strong reads, concurrent CAS, stale writer rejection, and lost-response retry")


if __name__ == "__main__":
    main()
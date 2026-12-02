"""One-shot AWS DynamoDB CAS qualification against a pre-provisioned disposable table.

This script never creates or deletes a table. It mutates the fixed retention
head, so the target must be empty and dedicated to this disposable drill.
"""
from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Protocol

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from d2d.core.retention_anchor_dynamodb import DynamoDBRetentionAnchorHeadGuard
from d2d.core.retention_anchors import RetentionAnchorHead


class _DynamoDBClient(Protocol):
    meta: Any

    def get_item(self, **kwargs: Any) -> Any: ...
    def put_item(self, **kwargs: Any) -> Any: ...


class _LoseNextResponse:
    def __init__(self, client: _DynamoDBClient) -> None:
        self._client = client
        self.meta = client.meta
        self._lose = True

    def get_item(self, **kwargs: Any) -> Any:
        return self._client.get_item(**kwargs)

    def put_item(self, **kwargs: Any) -> Any:
        result = self._client.put_item(**kwargs)
        if self._lose:
            self._lose = False
            raise TimeoutError("qualification simulated a lost successful response")
        return result


def _head(generation: int, marker: str) -> RetentionAnchorHead:
    return RetentionAnchorHead(generation, marker * 64)


def main() -> None:
    table = os.environ.get("D2D_AWS_GUARD_TABLE", "")
    region = os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION")
    if not table or not region:
        raise SystemExit("set D2D_AWS_GUARD_TABLE and AWS_REGION")
    client = boto3.client(
        "dynamodb",
        region_name=region,
        config=Config(
            connect_timeout=3,
            read_timeout=5,
            retries={"total_max_attempts": 1},
        ),
    )
    identity = boto3.client("sts", region_name=region).get_caller_identity()
    print(f"Workload principal account={identity['Account']} arn={identity['Arn']}")
    guard = DynamoDBRetentionAnchorHeadGuard(client=client, table_name=table)
    if guard.read_head() is not None:
        raise SystemExit(
            "retention-anchor head already exists; provision a fresh dedicated disposable qualification table"
        )

    first = _head(1, "a")
    if not guard.compare_and_swap(None, first):
        raise AssertionError("initial head creation lost unexpectedly")
    candidates = [_head(2, "b"), _head(2, "c")]
    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(lambda item: guard.compare_and_swap(first, item), candidates))
    if sorted(outcomes) != [False, True]:
        raise AssertionError(f"concurrent CAS must have one winner, got {outcomes}")
    current = guard.read_head()
    if current not in candidates:
        raise AssertionError("stored head is not either concurrent candidate")

    replacement = _head(3, "d")
    retry_guard = DynamoDBRetentionAnchorHeadGuard(
        client=_LoseNextResponse(client), table_name=table
    )
    try:
        retry_guard.compare_and_swap(current, replacement)
    except TimeoutError:
        pass
    else:
        raise AssertionError("lost-response wrapper did not interrupt the first response")
    if not retry_guard.compare_and_swap(current, replacement):
        raise AssertionError("idempotent retry did not recognize the committed replacement")
    if guard.read_head() != replacement:
        raise AssertionError("replacement head is not durable after retry")

    # The disposable table must contain no application data beyond the guard.
    # This request must be denied by the workload role's IAM policy.
    try:
        client.delete_item(
            TableName=table,
            Key={"guard_id": {"S": "qualification-nonexistent-item"}},
        )
    except ClientError as error:
        code = error.response.get("Error", {}).get("Code")
        if code not in {"AccessDeniedException", "AccessDenied", "UnauthorizedOperation"}:
            raise
    else:
        raise AssertionError("workload principal unexpectedly has dynamodb:DeleteItem")

    print("PASS: strong read, initial CAS, concurrent writer exclusion, stale/fork rejection, lost-response retry, DeleteItem denied")


if __name__ == "__main__":
    main()

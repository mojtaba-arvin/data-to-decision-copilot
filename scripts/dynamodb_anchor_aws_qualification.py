"""One-shot AWS DynamoDB CAS qualification against a pre-provisioned disposable table.

This script never creates or deletes a table. It mutates the fixed retention
head, so the target must be empty and dedicated to this disposable drill.
"""
from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Protocol, cast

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


def _validate_table_contract(
    table_value: object,
    *,
    table_name: str,
    region: str,
    admin_account: str,
) -> dict[str, Any]:
    if not isinstance(table_value, dict):
        raise AssertionError("administrator could not read DynamoDB table metadata")
    table = cast(dict[str, Any], table_value)
    arn = table.get("TableArn")
    if not isinstance(arn, str):
        raise AssertionError("DynamoDB table ARN is missing")
    arn_parts = arn.split(":", 5)
    if (
        len(arn_parts) != 6
        or arn_parts[0] != "arn"
        or arn_parts[2] != "dynamodb"
        or arn_parts[3] != region
        or arn_parts[4] != admin_account
        or arn_parts[5] != "table/" + table_name
    ):
        raise AssertionError(
            "DynamoDB table ARN does not match the configured region, administrator account, and table"
        )
    if table.get("TableStatus") != "ACTIVE":
        raise AssertionError("DynamoDB qualification table must be ACTIVE")
    if table.get("KeySchema") != [{"AttributeName": "guard_id", "KeyType": "HASH"}]:
        raise AssertionError("DynamoDB qualification table must have only the guard_id partition key")
    if table.get("AttributeDefinitions") != [
        {"AttributeName": "guard_id", "AttributeType": "S"}
    ]:
        raise AssertionError("DynamoDB guard_id partition key must be a String with no sort key")
    return table


def main() -> None:
    import boto3
    from botocore.config import Config
    from botocore.exceptions import ClientError

    table = os.environ.get("D2D_AWS_GUARD_TABLE", "")
    region = os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION")
    workload_profile = os.environ.get("D2D_AWS_GUARD_WORKLOAD_PROFILE", "")
    admin_profile = os.environ.get("D2D_AWS_GUARD_ADMIN_PROFILE", "")
    if not table or not region or not workload_profile or not admin_profile:
        raise SystemExit(
            "set D2D_AWS_GUARD_TABLE, AWS_REGION, "
            "D2D_AWS_GUARD_WORKLOAD_PROFILE, and D2D_AWS_GUARD_ADMIN_PROFILE"
        )
    config = Config(
        connect_timeout=3,
        read_timeout=5,
        retries={"total_max_attempts": 1},
    )
    workload_session = boto3.Session(profile_name=workload_profile)
    admin_session = boto3.Session(profile_name=admin_profile)
    client = workload_session.client("dynamodb", region_name=region, config=config)
    admin_client = admin_session.client("dynamodb", region_name=region, config=config)
    workload_identity = workload_session.client("sts", region_name=region).get_caller_identity()
    admin_identity = admin_session.client("sts", region_name=region).get_caller_identity()
    if workload_identity["Account"] == admin_identity["Account"]:
        raise SystemExit(
            "automated qualification requires workload and table-administration principals "
            "in separate AWS accounts; same-account security boundaries require a separately "
            "reviewed manual evidence package"
        )
    if workload_identity["Arn"] == admin_identity["Arn"]:
        raise SystemExit("workload and table-administration principals must be distinct")
    print(
        f"Workload principal account={workload_identity['Account']} "
        f"arn={workload_identity['Arn']}"
    )
    print(
        f"Independent administrator account={admin_identity['Account']} "
        f"arn={admin_identity['Arn']}"
    )

    table_response = admin_client.describe_table(TableName=table)
    table_value = _validate_table_contract(
        table_response.get("Table"),
        table_name=table,
        region=region,
        admin_account=admin_identity["Account"],
    )
    if table_value.get("DeletionProtectionEnabled") is not True:
        raise AssertionError("DynamoDB table deletion protection is not enabled")
    encryption = table_value.get("SSEDescription")
    if not isinstance(encryption, dict) or encryption.get("Status") != "ENABLED":
        raise AssertionError("DynamoDB server-side encryption is not enabled")
    backups = admin_client.describe_continuous_backups(TableName=table)
    backup_description = backups.get("ContinuousBackupsDescription")
    if not isinstance(backup_description, dict):
        raise AssertionError("administrator could not read continuous-backup status")
    recovery = backup_description.get("PointInTimeRecoveryDescription")
    if not isinstance(recovery, dict) or recovery.get("PointInTimeRecoveryStatus") != "ENABLED":
        raise AssertionError("DynamoDB point-in-time recovery is not enabled")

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

    print("PASS: separate AWS accounts, deletion protection, SSE, PITR, strong read, initial CAS, concurrent writer exclusion, stale/fork rejection, lost-response retry, DeleteItem denied")


if __name__ == "__main__":
    main()

"""AWS DynamoDB adapter for independently administered retention-anchor heads.

The table must be protected by a separate administrative boundary. DynamoDB
conditional writes provide atomic compare-and-swap; strongly consistent reads
prevent callers from accepting a stale table replica as the current head.
"""
from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any, Protocol, cast

from d2d.core.retention_anchors import RetentionAnchorHead

_TABLE_KEY = "retention-anchor-head"


def validate_dynamodb_table_metadata(
    table_value: object,
    *,
    table_name: str,
    region: str,
    admin_account: str,
) -> dict[str, Any]:
    """Fail closed unless AWS metadata identifies the exact expected guard table."""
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


def validate_dynamodb_encryption_metadata(
    encryption_value: object,
    *,
    expected_kms_key_arn: str,
    region: str,
    admin_account: str,
) -> dict[str, Any]:
    """Require DynamoDB SSE-KMS with the exact independently administered key."""
    if not isinstance(encryption_value, dict):
        raise AssertionError("DynamoDB SSE-KMS metadata is missing")
    encryption = cast(dict[str, Any], encryption_value)
    if encryption.get("Status") != "ENABLED":
        raise AssertionError("DynamoDB server-side encryption is not enabled")
    if encryption.get("SSEType") != "KMS":
        raise AssertionError("DynamoDB guard table must use SSE-KMS, not an AWS-owned key")
    expected_parts = expected_kms_key_arn.split(":", 5)
    if (
        len(expected_parts) != 6
        or expected_parts[0] != "arn"
        or expected_parts[1] not in {"aws", "aws-us-gov", "aws-cn"}
        or expected_parts[2] != "kms"
        or expected_parts[3] != region
        or expected_parts[4] != admin_account
        or not expected_parts[5].startswith("key/")
        or not expected_parts[5][4:]
    ):
        raise AssertionError(
            "expected KMS key ARN must identify a key in the configured region "
            "and administrator account"
        )
    if encryption.get("KMSMasterKeyArn") != expected_kms_key_arn:
        raise AssertionError("DynamoDB guard table is not encrypted with the exact approved KMS key ARN")
    return encryption


class DynamoDBClient(Protocol):
    """Minimal subset of the boto3 DynamoDB client used by this adapter."""

    meta: Any

    def get_item(self, **kwargs: Any) -> Mapping[str, Any]: ...

    def put_item(self, **kwargs: Any) -> Mapping[str, Any]: ...


def _conditional_check_failed(error: Exception) -> bool:
    response_value: object = getattr(error, "response", None)
    if not isinstance(response_value, Mapping):
        return False
    response = cast(Mapping[str, object], response_value)
    details_value = response.get("Error")
    if not isinstance(details_value, Mapping):
        return False
    details = cast(Mapping[str, object], details_value)
    return details.get("Code") == "ConditionalCheckFailedException"


class DynamoDBRetentionAnchorHeadGuard:
    """Store one monotonic anchor head in a DynamoDB table.

    The table must have a string partition key named guard_id and no sort
    key. The AWS client is injected so credential acquisition remains under
    the host normal AWS SDK credential chain and outside this package.
    """

    def __init__(self, *, client: DynamoDBClient, table_name: str) -> None:
        if not table_name.strip():
            raise ValueError("DynamoDB retention-anchor table name is required")
        config = getattr(getattr(client, "meta", None), "config", None)
        connect_timeout: object = getattr(config, "connect_timeout", None)
        read_timeout: object = getattr(config, "read_timeout", None)
        retries_value: object = getattr(config, "retries", None)
        if (
            isinstance(connect_timeout, bool)
            or not isinstance(connect_timeout, (int, float))
            or not math.isfinite(connect_timeout)
            or connect_timeout <= 0
            or isinstance(read_timeout, bool)
            or not isinstance(read_timeout, (int, float))
            or not math.isfinite(read_timeout)
            or read_timeout <= 0
            or not isinstance(retries_value, Mapping)
        ):
            raise ValueError(
                "DynamoDB client must configure finite connect/read timeouts and exactly one SDK attempt"
            )
        retries = cast(Mapping[str, object], retries_value)
        if retries.get("total_max_attempts") != 1:
            raise ValueError(
                "DynamoDB client must configure finite connect/read timeouts and exactly one SDK attempt"
            )
        self._client = client
        self._table_name = table_name

    def read_head(self) -> RetentionAnchorHead | None:
        response = self._client.get_item(
            TableName=self._table_name,
            Key={"guard_id": {"S": _TABLE_KEY}},
            ConsistentRead=True,
        )
        item_value: object = response.get("Item")
        if item_value is None:
            return None
        if not isinstance(item_value, Mapping):
            raise ValueError("DynamoDB retention-anchor head item has an invalid shape")
        item = cast(Mapping[str, object], item_value)
        if set(item) != {"guard_id", "generation", "sha256"}:
            raise ValueError("DynamoDB retention-anchor head item has an invalid shape")
        key_value = item["guard_id"]
        generation_value = item["generation"]
        digest_value = item["sha256"]
        if not isinstance(key_value, Mapping):
            raise ValueError("DynamoDB retention-anchor head key is invalid")
        key = cast(Mapping[str, object], key_value)
        if key.get("S") != _TABLE_KEY:
            raise ValueError("DynamoDB retention-anchor head key is invalid")
        if not isinstance(generation_value, Mapping):
            raise ValueError("DynamoDB retention-anchor generation is invalid")
        generation = cast(Mapping[str, object], generation_value)
        number = generation.get("N")
        if not isinstance(number, str) or not number.isascii() or not number.isdecimal():
            raise ValueError("DynamoDB retention-anchor generation is invalid")
        if not isinstance(digest_value, Mapping):
            raise ValueError("DynamoDB retention-anchor digest is invalid")
        digest = cast(Mapping[str, object], digest_value)
        sha256 = digest.get("S")
        if not isinstance(sha256, str):
            raise ValueError("DynamoDB retention-anchor digest is invalid")
        return RetentionAnchorHead(int(number), sha256)

    def compare_and_swap(
        self,
        expected: RetentionAnchorHead | None,
        replacement: RetentionAnchorHead,
    ) -> bool:
        current = self.read_head()
        if current == replacement:
            return True
        if current != expected:
            return False
        if expected is None:
            if replacement.generation != 1:
                raise ValueError("first DynamoDB retention-anchor generation must be one")
        elif replacement.generation != expected.generation + 1:
            raise ValueError("DynamoDB retention-anchor generation must advance by exactly one")
        names: dict[str, str] = {}
        arguments: dict[str, Any] = {
            "TableName": self._table_name,
            "Item": {
                "guard_id": {"S": _TABLE_KEY},
                "generation": {"N": str(replacement.generation)},
                "sha256": {"S": replacement.sha256},
            },
            "ExpressionAttributeNames": names,
        }
        if expected is None:
            names["#guard_id"] = "guard_id"
            arguments["ConditionExpression"] = "attribute_not_exists(#guard_id)"
        else:
            names.update({"#generation": "generation", "#sha256": "sha256"})
            arguments["ConditionExpression"] = "#generation = :generation AND #sha256 = :sha256"
            arguments["ExpressionAttributeValues"] = {
                ":generation": {"N": str(expected.generation)},
                ":sha256": {"S": expected.sha256},
            }
        try:
            self._client.put_item(**arguments)
        except Exception as error:
            if _conditional_check_failed(error):
                return False
            # A transport error may follow a committed write. Propagate it;
            # retry is safe because the replacement is then the current head.
            raise
        return True
"""AWS DynamoDB adapter for independently administered retention-anchor heads.

The table must be protected by a separate administrative boundary. DynamoDB
conditional writes provide atomic compare-and-swap; strongly consistent reads
prevent callers from accepting a stale table replica as the current head.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol

from d2d.core.retention_anchors import RetentionAnchorHead

_TABLE_KEY = "retention-anchor-head"

class DynamoDBClient(Protocol):
    """Minimal subset of the boto3 DynamoDB client used by this adapter."""
    def get_item(self, **kwargs: Any) -> Mapping[str, Any]: ...
    def put_item(self, **kwargs: Any) -> Mapping[str, Any]: ...

def _conditional_check_failed(error: Exception) -> bool:
    response = getattr(error, "response", None)
    if not isinstance(response, Mapping):
        return False
    details = response.get("Error")
    return isinstance(details, Mapping) and details.get("Code") == "ConditionalCheckFailedException"

class DynamoDBRetentionAnchorHeadGuard:
    """Store one monotonic anchor head in a DynamoDB table.

    The table must have a string partition key named guard_id and no sort
    key. The AWS client is injected so credential acquisition remains under
    the host normal AWS SDK credential chain and outside this package.
    """
    def __init__(self, *, client: DynamoDBClient, table_name: str) -> None:
        if not isinstance(table_name, str) or not table_name.strip():
            raise ValueError("DynamoDB retention-anchor table name is required")
        self._client = client
        self._table_name = table_name

    def read_head(self) -> RetentionAnchorHead | None:
        response = self._client.get_item(
            TableName=self._table_name,
            Key={"guard_id": {"S": _TABLE_KEY}},
            ConsistentRead=True,
        )
        item = response.get("Item")
        if item is None:
            return None
        if not isinstance(item, Mapping) or set(item) != {"guard_id", "generation", "sha256"}:
            raise ValueError("DynamoDB retention-anchor head item has an invalid shape")
        key = item["guard_id"]
        generation = item["generation"]
        digest = item["sha256"]
        if not isinstance(key, Mapping) or key.get("S") != _TABLE_KEY:
            raise ValueError("DynamoDB retention-anchor head key is invalid")
        if not isinstance(generation, Mapping) or not isinstance(generation.get("N"), str):
            raise ValueError("DynamoDB retention-anchor generation is invalid")
        if not isinstance(digest, Mapping) or not isinstance(digest.get("S"), str):
            raise ValueError("DynamoDB retention-anchor digest is invalid")
        number = generation["N"]
        if not number.isascii() or not number.isdecimal():
            raise ValueError("DynamoDB retention-anchor generation is invalid")
        return RetentionAnchorHead(int(number), digest["S"])

    def compare_and_swap(self, expected: RetentionAnchorHead | None, replacement: RetentionAnchorHead) -> bool:
        current = self.read_head()
        if current == replacement:
            return True
        if current != expected:
            return False
        names = {"#guard_id": "guard_id"}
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
from __future__ import annotations

from copy import deepcopy

import pytest

from d2d.core.retention_anchor_dynamodb import (
    validate_dynamodb_encryption_metadata,
    validate_dynamodb_table_metadata,
)


def _table() -> dict[str, object]:
    return {
        "TableArn": "arn:aws:dynamodb:eu-central-1:123456789012:table/d2d-guard-test",
        "TableStatus": "ACTIVE",
        "KeySchema": [{"AttributeName": "guard_id", "KeyType": "HASH"}],
        "AttributeDefinitions": [{"AttributeName": "guard_id", "AttributeType": "S"}],
        "SSEDescription": {
            "Status": "ENABLED",
            "SSEType": "KMS",
            "KMSMasterKeyArn": "arn:aws:kms:eu-central-1:123456789012:key/11111111-2222-3333-4444-555555555555",
        },
    }


def test_qualification_requires_exact_active_table_identity_and_schema() -> None:
    result = validate_dynamodb_table_metadata(
        _table(),
        table_name="d2d-guard-test",
        region="eu-central-1",
        admin_account="123456789012",
    )
    assert result["TableStatus"] == "ACTIVE"


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("TableArn", "arn:aws:dynamodb:eu-west-1:123456789012:table/d2d-guard-test", "ARN"),
        ("TableArn", "arn:aws:dynamodb:eu-central-1:999999999999:table/d2d-guard-test", "ARN"),
        ("TableArn", "arn:aws:dynamodb:eu-central-1:123456789012:table/other", "ARN"),
        ("TableStatus", "CREATING", "ACTIVE"),
        ("KeySchema", [
            {"AttributeName": "guard_id", "KeyType": "HASH"},
            {"AttributeName": "sort", "KeyType": "RANGE"},
        ], "partition key"),
        ("AttributeDefinitions", [{"AttributeName": "guard_id", "AttributeType": "N"}], "String"),
    ],
)
def test_qualification_rejects_wrong_table_identity_or_schema(
    field: str, value: object, message: str
) -> None:
    metadata = deepcopy(_table())
    metadata[field] = value
    with pytest.raises(AssertionError, match=message):
        validate_dynamodb_table_metadata(
            metadata,
            table_name="d2d-guard-test",
            region="eu-central-1",
            admin_account="123456789012",
        )


def test_qualification_requires_exact_independent_kms_key() -> None:
    result = validate_dynamodb_encryption_metadata(
        {
            "Status": "ENABLED",
            "SSEType": "KMS",
            "KMSMasterKeyArn": "arn:aws:kms:eu-central-1:123456789012:key/11111111-2222-3333-4444-555555555555",
        },
        expected_kms_key_arn="arn:aws:kms:eu-central-1:123456789012:key/11111111-2222-3333-4444-555555555555",
        region="eu-central-1",
        admin_account="123456789012",
    )
    assert result["SSEType"] == "KMS"


@pytest.mark.parametrize(
    ("metadata", "expected_arn", "message"),
    [
        (
            {"Status": "ENABLED", "SSEType": "AES256"},
            "arn:aws:kms:eu-central-1:123456789012:key/11111111-2222-3333-4444-555555555555",
            "SSE-KMS",
        ),
        (
            {"Status": "DISABLED", "SSEType": "KMS", "KMSMasterKeyArn": "arn:aws:kms:eu-central-1:123456789012:key/11111111-2222-3333-4444-555555555555"},
            "arn:aws:kms:eu-central-1:123456789012:key/11111111-2222-3333-4444-555555555555",
            "not enabled",
        ),
        (
            {"Status": "ENABLED", "SSEType": "KMS", "KMSMasterKeyArn": "arn:aws:kms:eu-central-1:999999999999:key/11111111-2222-3333-4444-555555555555"},
            "arn:aws:kms:eu-central-1:123456789012:key/11111111-2222-3333-4444-555555555555",
            "exact approved KMS",
        ),
        (
            {"Status": "ENABLED", "SSEType": "KMS", "KMSMasterKeyArn": "arn:aws:kms:eu-west-1:123456789012:key/11111111-2222-3333-4444-555555555555"},
            "arn:aws:kms:eu-west-1:123456789012:key/11111111-2222-3333-4444-555555555555",
            "configured region",
        ),
    ],
)
def test_qualification_rejects_non_kms_or_unapproved_key(
    metadata: dict[str, object], expected_arn: str, message: str
) -> None:
    with pytest.raises(AssertionError, match=message):
        validate_dynamodb_encryption_metadata(
            metadata,
            expected_kms_key_arn=expected_arn,
            region="eu-central-1",
            admin_account="123456789012",
        )


def test_qualification_rejects_missing_encryption_metadata() -> None:
    with pytest.raises(AssertionError, match="metadata is missing"):
        validate_dynamodb_encryption_metadata(
            None,
            expected_kms_key_arn="arn:aws:kms:eu-central-1:123456789012:key/11111111-2222-3333-4444-555555555555",
            region="eu-central-1",
            admin_account="123456789012",
        )

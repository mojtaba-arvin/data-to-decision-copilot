from __future__ import annotations

import pytest

from d2d.aws_s3_qualification_checks import (
    check_object_lock,
    has_abort_incomplete_multipart,
    has_no_public_allow,
    has_s3_data_event,
    has_tls_deny,
    public_access_blocked,
)


def test_requires_all_public_access_blocks() -> None:
    assert public_access_blocked({
        "BlockPublicAcls": True,
        "IgnorePublicAcls": True,
        "BlockPublicPolicy": True,
        "RestrictPublicBuckets": True,
    })
    assert not public_access_blocked({
        "BlockPublicAcls": True,
        "IgnorePublicAcls": True,
        "BlockPublicPolicy": False,
        "RestrictPublicBuckets": True,
    })


def test_requires_transport_security_deny_and_no_public_allow() -> None:
    policy = {
        "Statement": [
            {
                "Effect": "Deny",
                "Principal": "*",
                "Action": "s3:*",
                "Resource": ["arn:aws:s3:::archive-bucket", "arn:aws:s3:::archive-bucket/*"],
                "Condition": {"Bool": {"aws:SecureTransport": "false"}},
            },
            {
                "Effect": "Allow",
                "Principal": {"AWS": "arn:aws:iam::111122223333:role/workload"},
                "Action": ["s3:PutObject"],
                "Resource": "arn:aws:s3:::archive-bucket/archives/*",
            },
        ],
    }
    assert has_tls_deny(policy, "arn:aws:s3:::archive-bucket")
    assert has_no_public_allow(policy)
    policy["Statement"].append({
        "Effect": "Allow", "Principal": "*", "Action": "s3:GetObject",
        "Resource": "arn:aws:s3:::archive-bucket/*",
    })
    assert not has_no_public_allow(policy)


def test_requires_abort_incomplete_multipart_lifecycle() -> None:
    assert has_abort_incomplete_multipart({
        "Rules": [{
            "Status": "Enabled",
            "AbortIncompleteMultipartUpload": {"DaysAfterInitiation": 7},
        }],
    })
    assert not has_abort_incomplete_multipart({"Rules": []})


def test_requires_cloudtrail_data_events_for_exact_prefix() -> None:
    selectors = {
        "EventSelectors": [{
            "DataResources": [{
                "Type": "AWS::S3::Object",
                "Values": ["arn:aws:s3:::archive-bucket/archives/"],
            }],
        }],
    }
    assert has_s3_data_event(
        selectors, "arn:aws:s3:::archive-bucket", "archives"
    )
    assert not has_s3_data_event(
        selectors, "arn:aws:s3:::archive-bucket", "other"
    )


def test_object_lock_must_match_operator_declaration() -> None:
    assert check_object_lock(None, mode="none", days=0) == {
        "enabled": False, "declared_mode": "none",
    }
    config = {
        "ObjectLockConfiguration": {
            "ObjectLockEnabled": "Enabled",
            "Rule": {"DefaultRetention": {"Mode": "GOVERNANCE", "Days": 30}},
        },
    }
    assert check_object_lock(config, mode="GOVERNANCE", days=30)["enabled"] is True


def test_public_principal_lists_are_rejected() -> None:
    policy = {
        "Statement": [{
            "Effect": "Allow",
            "Principal": {"AWS": ["*", "arn:aws:iam::111122223333:role/other"]},
            "Action": "s3:GetObject",
            "Resource": "arn:aws:s3:::archive-bucket/*",
        }],
    }
    assert not has_no_public_allow(policy)


def test_aws_s3_qualification_cli_accepts_canonical_object_lock_modes() -> None:
    from d2d.aws_s3_qualification_cli import build_parser

    common = [
        "--bucket", "archive-bucket",
        "--prefix", "archives",
        "--region", "us-east-1",
        "--guard-account-id", "111122223333",
        "--admin-profile", "archive-admin",
        "--workload-profile", "workload",
        "--workload-admin-profile", "workload-admin",
        "--workload-role-arn", "arn:aws:iam::444455556666:role/archive-writer",
        "--cloudtrail-trail-arn", "arn:aws:cloudtrail:us-east-1:111122223333:trail/archive",
        "--object-lock-days", "30",
        "--age-recipient", "age1example",
        "--age-identity-file", "identity.txt",
        "--restore-output", "restore-output",
        "--report-output", "report.json",
    ]

    for mode in ("GOVERNANCE", "COMPLIANCE"):
        parsed = build_parser().parse_args([*common, "--object-lock-mode", mode])
        assert parsed.object_lock_mode == mode

    with pytest.raises(SystemExit):
        build_parser().parse_args([*common, "--object-lock-mode", "governance"])

def test_tls_deny_rejects_lookalike_bucket_and_incomplete_coverage() -> None:
    base = {
        "Effect": "Deny",
        "Principal": "*",
        "Action": "s3:*",
        "Condition": {"Bool": {"aws:SecureTransport": "false"}},
    }
    lookalike = {
        "Statement": [{
            **base,
            "Resource": [
                "arn:aws:s3:::archive-bucket-evil",
                "arn:aws:s3:::archive-bucket-evil/*",
            ],
        }],
    }
    missing_objects = {
        "Statement": [{
            **base,
            "Resource": "arn:aws:s3:::archive-bucket",
        }],
    }
    missing_bucket = {
        "Statement": [{
            **base,
            "Resource": "arn:aws:s3:::archive-bucket/*",
        }],
    }

    assert not has_tls_deny(lookalike, "arn:aws:s3:::archive-bucket")
    assert not has_tls_deny(missing_objects, "arn:aws:s3:::archive-bucket")
    assert not has_tls_deny(missing_bucket, "arn:aws:s3:::archive-bucket")


def test_tls_deny_requires_s3_actions_and_false_transport_condition() -> None:
    statement = {
        "Effect": "Deny",
        "Principal": "*",
        "Action": "s3:GetObject",
        "Resource": [
            "arn:aws:s3:::archive-bucket",
            "arn:aws:s3:::archive-bucket/*",
        ],
        "Condition": {"Bool": {"aws:SecureTransport": "false"}},
    }
    assert not has_tls_deny(
        {"Statement": [statement]}, "arn:aws:s3:::archive-bucket"
    )

    statement["Action"] = "s3:*"
    statement["Condition"] = {
        "Bool": {"aws:SecureTransport": "false"},
        "BoolIfExists": {"aws:SecureTransport": "true"},
    }
    assert not has_tls_deny(
        {"Statement": [statement]}, "arn:aws:s3:::archive-bucket"
    )


def test_tls_deny_accepts_bool_if_exists_and_exact_resources() -> None:
    policy = {
        "Statement": [{
            "Effect": "Deny",
            "Principal": "*",
            "Action": ["s3:*"],
            "Resource": [
                "arn:aws:s3:::archive-bucket",
                "arn:aws:s3:::archive-bucket/*",
            ],
            "Condition": {"BoolIfExists": {"aws:SecureTransport": False}},
        }],
    }
    assert has_tls_deny(policy, "arn:aws:s3:::archive-bucket")


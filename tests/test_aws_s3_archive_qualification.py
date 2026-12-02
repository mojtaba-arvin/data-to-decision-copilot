from __future__ import annotations

from scripts.aws_s3_archive_qualification import (
    _check_object_lock,
    _has_abort_incomplete_multipart,
    _has_no_public_allow,
    _has_s3_data_event,
    _has_tls_deny,
    _public_access_blocked,
)


def test_requires_all_public_access_blocks() -> None:
    assert _public_access_blocked({
        "BlockPublicAcls": True,
        "IgnorePublicAcls": True,
        "BlockPublicPolicy": True,
        "RestrictPublicBuckets": True,
    })
    assert not _public_access_blocked({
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
    assert _has_tls_deny(policy, "arn:aws:s3:::archive-bucket")
    assert _has_no_public_allow(policy)
    policy["Statement"].append({
        "Effect": "Allow", "Principal": "*", "Action": "s3:GetObject",
        "Resource": "arn:aws:s3:::archive-bucket/*",
    })
    assert not _has_no_public_allow(policy)


def test_requires_abort_incomplete_multipart_lifecycle() -> None:
    assert _has_abort_incomplete_multipart({
        "Rules": [{
            "Status": "Enabled",
            "AbortIncompleteMultipartUpload": {"DaysAfterInitiation": 7},
        }],
    })
    assert not _has_abort_incomplete_multipart({"Rules": []})


def test_requires_cloudtrail_data_events_for_exact_prefix() -> None:
    selectors = {
        "EventSelectors": [{
            "DataResources": [{
                "Type": "AWS::S3::Object",
                "Values": ["arn:aws:s3:::archive-bucket/archives/"],
            }],
        }],
    }
    assert _has_s3_data_event(
        selectors, "arn:aws:s3:::archive-bucket", "archives"
    )
    assert not _has_s3_data_event(
        selectors, "arn:aws:s3:::archive-bucket", "other"
    )


def test_object_lock_must_match_operator_declaration() -> None:
    assert _check_object_lock(None, mode="none", days=0) == {
        "enabled": False, "declared_mode": "none",
    }
    config = {
        "ObjectLockConfiguration": {
            "ObjectLockEnabled": "Enabled",
            "Rule": {"DefaultRetention": {"Mode": "GOVERNANCE", "Days": 30}},
        },
    }
    assert _check_object_lock(config, mode="GOVERNANCE", days=30)["enabled"] is True


def test_public_principal_lists_are_rejected() -> None:
    policy = {
        "Statement": [{
            "Effect": "Allow",
            "Principal": {"AWS": ["*", "arn:aws:iam::111122223333:role/other"]},
            "Action": "s3:GetObject",
            "Resource": "arn:aws:s3:::archive-bucket/*",
        }],
    }
    assert not _has_no_public_allow(policy)

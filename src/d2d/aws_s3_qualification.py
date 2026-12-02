"""Qualify a real AWS S3 archive account and exact-version runtime restore.

This is an operator-run, destructive-free drill: it creates a uniquely named
object and never deletes any remote object or version.
"""
from __future__ import annotations

import argparse
import json
import os
import tempfile
from datetime import UTC, datetime, timedelta
from importlib import import_module
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import duckdb

from d2d.core.decision_trace_store import SQLiteDecisionTraceStore
from d2d.core.evidence_store import SQLiteEvidenceStore
from d2d.core.offhost_archive import restore_offhost_archive, upload_runtime_archive
from d2d.query_history import SQLiteQueryHistoryStore

_MULTIPART_THRESHOLD = 64 * 1024 * 1024


def _error_code(error: Exception) -> str | None:
    response = getattr(error, "response", None)
    if not isinstance(response, dict):
        return None
    details = response.get("Error")
    if not isinstance(details, dict):
        return None
    code = details.get("Code")
    return code if isinstance(code, str) else None


def public_access_blocked(value: dict[str, Any]) -> bool:
    return all(
        value.get(key) is True
        for key in (
            "BlockPublicAcls",
            "IgnorePublicAcls",
            "BlockPublicPolicy",
            "RestrictPublicBuckets",
        )
    )


def _is_public_principal(principal: object) -> bool:
    if principal == "*":
        return True
    if isinstance(principal, dict):
        aws_principal = principal.get("AWS")
        if aws_principal == "*":
            return True
        if isinstance(aws_principal, list) and "*" in aws_principal:
            return True
    return False


def has_tls_deny(policy: dict[str, Any], bucket_arn: str) -> bool:
    statements = policy.get("Statement", [])
    if isinstance(statements, dict):
        statements = [statements]
    if not isinstance(statements, list):
        return False
    for statement in statements:
        if not isinstance(statement, dict) or statement.get("Effect") != "Deny":
            continue
        if not _is_public_principal(statement.get("Principal")):
            continue
        condition = statement.get("Condition", {})
        if not isinstance(condition, dict):
            continue
        secure = condition.get("Bool", {})
        if not isinstance(secure, dict):
            secure = condition.get("BoolIfExists", {})
        if not isinstance(secure, dict):
            continue
        transport = secure.get("aws:SecureTransport")
        resources = statement.get("Resource", [])
        if isinstance(resources, str):
            resources = [resources]
        if (
            transport in (False, "false", "False")
            and isinstance(resources, list)
            and any(
                isinstance(resource, str) and resource.startswith(bucket_arn)
                for resource in resources
            )
        ):
            return True
    return False


def has_no_public_allow(policy: dict[str, Any]) -> bool:
    statements = policy.get("Statement", [])
    if isinstance(statements, dict):
        statements = [statements]
    if not isinstance(statements, list):
        return False
    for statement in statements:
        if not isinstance(statement, dict) or statement.get("Effect") != "Allow":
            continue
        principal = statement.get("Principal")
        if _is_public_principal(principal):
            return False
    return True


def has_abort_incomplete_multipart(lifecycle: dict[str, Any]) -> bool:
    rules = lifecycle.get("Rules", [])
    if not isinstance(rules, list):
        return False
    return any(
        isinstance(rule, dict)
        and rule.get("Status") == "Enabled"
        and isinstance(rule.get("AbortIncompleteMultipartUpload"), dict)
        and int(rule["AbortIncompleteMultipartUpload"].get("DaysAfterInitiation", 0)) >= 1
        for rule in rules
    )


def has_s3_data_event(selectors: dict[str, Any], bucket_arn: str, prefix: str) -> bool:
    expected = f"{bucket_arn}/{prefix.strip('/')}/"
    for selector in selectors.get("EventSelectors", []):
        if not isinstance(selector, dict):
            continue
        for resource in selector.get("DataResources", []):
            if not isinstance(resource, dict) or resource.get("Type") != "AWS::S3::Object":
                continue
            values = resource.get("Values", [])
            if isinstance(values, list) and any(
                isinstance(value, str) and value.startswith(expected) for value in values
            ):
                return True
    for selector in selectors.get("AdvancedEventSelectors", []):
        if not isinstance(selector, dict):
            continue
        fields = selector.get("FieldSelectors", [])
        if not isinstance(fields, list):
            continue
        resource_type = False
        resource_prefix = False
        for field in fields:
            if not isinstance(field, dict):
                continue
            if field.get("Field") == "resources.type":
                equals = field.get("Equals", [])
                resource_type = isinstance(equals, list) and "AWS::S3::Object" in equals
            if field.get("Field") == "resources.ARN":
                resource_prefix = any(
                    isinstance(value, str) and value.startswith(expected)
                    for value in field.get("StartsWith", [])
                )
        if resource_type and resource_prefix:
            return True
    return False


def check_object_lock(
    configuration: dict[str, Any] | None, *, mode: str, days: int
) -> dict[str, object]:
    if mode == "none":
        if configuration and configuration.get("ObjectLockConfiguration", {}).get("Rule"):
            raise RuntimeError("bucket has default Object Lock retention but operator declared none")
        return {"enabled": bool(configuration), "declared_mode": "none"}
    if configuration is None:
        raise RuntimeError("operator requires Object Lock but bucket has no Object Lock configuration")
    lock = configuration.get("ObjectLockConfiguration", {})
    rule = lock.get("Rule", {}) if isinstance(lock, dict) else {}
    retention = rule.get("DefaultRetention", {}) if isinstance(rule, dict) else {}
    if not isinstance(retention, dict):
        raise RuntimeError("Object Lock default retention is missing")
    if retention.get("Mode") != mode or retention.get("Days") != days:
        raise RuntimeError("Object Lock default retention does not match the data-owner declaration")
    return {"enabled": True, "mode": mode, "days": days}


def _require_allowed(iam: Any, role_arn: str, action: str, resource: str, expected: bool) -> str:
    response = iam.simulate_principal_policy(
        PolicySourceArn=role_arn,
        ActionNames=[action],
        ResourceArns=[resource],
    )
    results = response.get("EvaluationResults", [])
    if not results:
        raise RuntimeError(f"IAM simulation returned no result for {action}")
    decision = results[0].get("EvalDecision")
    allowed = decision == "allowed"
    if allowed is not expected:
        expectation = "allowed" if expected else "denied"
        raise RuntimeError(f"workload IAM simulation expected {action} to be {expectation}, got {decision}")
    return str(decision)


def _create_synthetic_runtime(root: Path) -> tuple[Path, Path, Path, Path]:
    catalog = root / "catalog.duckdb"
    connection = duckdb.connect(str(catalog))
    connection.execute("CREATE TABLE qualification_payload(payload BLOB)")
    connection.execute(
        "INSERT INTO qualification_payload VALUES (?)",
        [os.urandom(72 * 1024 * 1024)],
    )
    connection.close()
    if catalog.stat().st_size < _MULTIPART_THRESHOLD:
        raise RuntimeError("synthetic catalog did not reach the multipart threshold")
    evidence = root / "evidence.sqlite"
    traces = root / "decision-traces.sqlite"
    history = root / "query-history.sqlite"
    SQLiteEvidenceStore(evidence)
    SQLiteDecisionTraceStore(traces)
    history_store = SQLiteQueryHistoryStore(history)
    history_store.close()
    return catalog, evidence, traces, history


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bucket", required=True)
    parser.add_argument("--prefix", required=True)
    parser.add_argument("--region", required=True)
    parser.add_argument("--guard-account-id", required=True)
    parser.add_argument("--admin-profile", required=True)
    parser.add_argument("--workload-profile", required=True)
    parser.add_argument("--workload-admin-profile", required=True)
    parser.add_argument("--workload-role-arn", required=True)
    parser.add_argument("--cloudtrail-trail-arn", required=True)
    parser.add_argument("--object-lock-mode", choices=("governance", "compliance", "none"), required=True)
    parser.add_argument("--object-lock-days", type=int, default=0)
    parser.add_argument("--age-recipient", required=True)
    parser.add_argument("--age-identity-file", type=Path, required=True)
    parser.add_argument("--restore-output", type=Path, required=True)
    parser.add_argument("--report-output", type=Path, required=True)
    args = parser.parse_args()

    if args.object_lock_mode == "none" and args.object_lock_days != 0:
        raise SystemExit("--object-lock-days must be 0 when object-lock-mode is none")
    if args.object_lock_mode != "none" and args.object_lock_days < 1:
        raise SystemExit("--object-lock-days must be positive when Object Lock is enabled")
    if args.restore_output.exists() or args.restore_output.is_symlink():
        raise SystemExit("restore output must be a fresh, nonexistent directory")
    if args.report_output.exists() or args.report_output.is_symlink():
        raise SystemExit("report output must be a fresh, nonexistent file")
    if not args.age_identity_file.is_file() or args.age_identity_file.is_symlink():
        raise SystemExit("age identity must be a regular, non-symlink file")

    try:
        boto3 = cast(Any, import_module("boto3"))
        botocore_config = cast(Any, import_module("botocore.config"))
        config_type = botocore_config.Config
    except ImportError as error:
        raise SystemExit("install optional boto3/botocore before running this qualification") from error

    admin_session = boto3.Session(profile_name=args.admin_profile, region_name=args.region)
    workload_session = boto3.Session(profile_name=args.workload_profile, region_name=args.region)
    workload_admin_session = boto3.Session(profile_name=args.workload_admin_profile, region_name=args.region)
    admin_identity = admin_session.client("sts").get_caller_identity()
    workload_identity = workload_session.client("sts").get_caller_identity()
    workload_admin_identity = workload_admin_session.client("sts").get_caller_identity()
    if admin_identity["Account"] != args.guard_account_id:
        raise RuntimeError("admin profile is not in the declared archive/guard account")
    if workload_identity["Account"] == args.guard_account_id:
        raise RuntimeError("workload and archive administration must use separate AWS accounts")
    if workload_admin_identity["Account"] != workload_identity["Account"]:
        raise RuntimeError("workload IAM administrator must be in the workload account")
    if workload_admin_identity["Arn"] == workload_identity["Arn"]:
        raise RuntimeError("workload IAM simulation must use a separate administrator principal")
    if "assumed-role/" not in workload_identity["Arn"]:
        raise RuntimeError("workload credentials must resolve to an assumed IAM role")
    if not args.workload_role_arn.startswith(f"arn:aws:iam::{workload_identity['Account']}:role/"):
        raise RuntimeError("workload role ARN does not match the workload caller account")

    admin_s3 = admin_session.client(
        "s3", config=config_type(connect_timeout=3, read_timeout=5, retries={"total_max_attempts": 1})
    )
    bucket_arn = f"arn:aws:s3:::{args.bucket}"
    bucket_location = admin_s3.get_bucket_location(Bucket=args.bucket).get("LocationConstraint")
    actual_region = (
        "us-east-1" if bucket_location in (None, "US")
        else "eu-west-1" if bucket_location == "EU"
        else bucket_location
    )
    if actual_region != args.region:
        raise RuntimeError(f"bucket region mismatch: expected {args.region}, got {actual_region}")
    if not admin_s3.meta.endpoint_url.startswith("https://"):
        raise RuntimeError("AWS S3 endpoint must use HTTPS")

    versioning = admin_s3.get_bucket_versioning(Bucket=args.bucket)
    if versioning.get("Status") != "Enabled":
        raise RuntimeError("S3 bucket versioning must be enabled")
    encryption = admin_s3.get_bucket_encryption(Bucket=args.bucket)
    encryption_rules = encryption.get("ServerSideEncryptionConfiguration", {}).get("Rules", [])
    if not any(
        rule.get("ApplyServerSideEncryptionByDefault", {}).get("SSEAlgorithm") == "aws:kms"
        for rule in encryption_rules if isinstance(rule, dict)
    ):
        raise RuntimeError("bucket default server-side encryption must use SSE-KMS")
    public_block = admin_s3.get_public_access_block(Bucket=args.bucket).get("PublicAccessBlockConfiguration", {})
    if not public_access_blocked(public_block):
        raise RuntimeError("all four S3 public-access-block settings must be enabled")

    policy_response = admin_s3.get_bucket_policy(Bucket=args.bucket)
    bucket_policy = json.loads(policy_response["Policy"])
    if not has_tls_deny(bucket_policy, bucket_arn):
        raise RuntimeError("bucket policy must deny requests without aws:SecureTransport")
    if not has_no_public_allow(bucket_policy):
        raise RuntimeError("bucket policy contains a public Allow principal")

    lifecycle = admin_s3.get_bucket_lifecycle_configuration(Bucket=args.bucket)
    if not has_abort_incomplete_multipart(lifecycle):
        raise RuntimeError("bucket lifecycle must abort incomplete multipart uploads")

    lock_configuration: dict[str, Any] | None
    try:
        lock_configuration = admin_s3.get_object_lock_configuration(Bucket=args.bucket)
    except Exception as error:
        if _error_code(error) in {"NoSuchObjectLockConfiguration", "ObjectLockConfigurationNotFoundError"}:
            lock_configuration = None
        else:
            raise
    lock_evidence = check_object_lock(
        lock_configuration,
        mode=args.object_lock_mode,
        days=args.object_lock_days,
    )

    cloudtrail = admin_session.client("cloudtrail")
    selectors = cloudtrail.get_event_selectors(TrailName=args.cloudtrail_trail_arn)
    if not has_s3_data_event(selectors, bucket_arn, args.prefix):
        raise RuntimeError("CloudTrail must capture S3 object data events for the exact archive prefix")

    iam = workload_admin_session.client("iam")
    object_resource = f"{bucket_arn}/{args.prefix.strip('/')}/qualification/*"
    iam_decisions = {
        "s3:GetBucketVersioning": _require_allowed(
            iam, args.workload_role_arn, "s3:GetBucketVersioning", bucket_arn, True
        ),
        "s3:PutObject": _require_allowed(
            iam, args.workload_role_arn, "s3:PutObject", object_resource, True
        ),
        "s3:GetObjectVersion": _require_allowed(
            iam, args.workload_role_arn, "s3:GetObjectVersion", object_resource, True
        ),
        "s3:AbortMultipartUpload": _require_allowed(
            iam, args.workload_role_arn, "s3:AbortMultipartUpload", object_resource, True
        ),
        "s3:DeleteObjectVersion": _require_allowed(
            iam, args.workload_role_arn, "s3:DeleteObjectVersion", object_resource, False
        ),
        "s3:PutBucketPolicy": _require_allowed(
            iam, args.workload_role_arn, "s3:PutBucketPolicy", bucket_arn, False
        ),
        "s3:PutLifecycleConfiguration": _require_allowed(
            iam, args.workload_role_arn, "s3:PutLifecycleConfiguration", bucket_arn, False
        ),
    }

    workload_s3 = workload_session.client(
        "s3", config=config_type(connect_timeout=3, read_timeout=5, retries={"total_max_attempts": 1})
    )
    if not workload_s3.meta.endpoint_url.startswith("https://"):
        raise RuntimeError("workload S3 endpoint must use HTTPS")

    previous_environment = {
        key: os.environ.get(key)
        for key in ("AWS_PROFILE", "AWS_REGION", "AWS_DEFAULT_REGION")
    }
    os.environ["AWS_PROFILE"] = args.workload_profile
    os.environ["AWS_REGION"] = args.region
    os.environ["AWS_DEFAULT_REGION"] = args.region
    object_key = f"{args.prefix.strip('/')}/qualification/{uuid4().hex}/runtime.tar.age"
    try:
        with tempfile.TemporaryDirectory(prefix="d2d-aws-s3-qualification-") as directory:
            root = Path(directory)
            catalog, evidence, traces, history = _create_synthetic_runtime(root)
            uploaded = upload_runtime_archive(
                catalog=catalog,
                evidence_db=evidence,
                trace_db=traces,
                history_db=history,
                bucket=args.bucket,
                object_key=object_key,
                recipient=args.age_recipient,
                timeout_seconds=900,
            )
            if uploaded.version_id in {"", "null"} or uploaded.size_bytes < _MULTIPART_THRESHOLD:
                raise RuntimeError("qualification upload did not produce a versioned multipart object")
            retention_evidence: dict[str, object] | None = None
            if args.object_lock_mode != "none":
                object_retention = admin_s3.get_object_retention(
                    Bucket=args.bucket,
                    Key=object_key,
                    VersionId=uploaded.version_id,
                ).get("Retention", {})
                retain_until = object_retention.get("RetainUntilDate")
                if object_retention.get("Mode") != args.object_lock_mode:
                    raise RuntimeError("uploaded object retention mode does not match the data-owner declaration")
                if not isinstance(retain_until, datetime) or retain_until < (
                    datetime.now(UTC) + timedelta(days=args.object_lock_days - 1)
                ):
                    raise RuntimeError("uploaded object retention expiry is shorter than declared")
                retention_evidence = {
                    "mode": object_retention["Mode"],
                    "retain_until": retain_until.isoformat(),
                }
            legal_hold = "NOT_CONFIGURED"
            if lock_evidence.get("enabled") is True:
                legal_hold = admin_s3.get_object_legal_hold(
                    Bucket=args.bucket,
                    Key=object_key,
                    VersionId=uploaded.version_id,
                ).get("LegalHold", {}).get("Status", "UNKNOWN")
            restored = restore_offhost_archive(
                bucket=args.bucket,
                object_key=object_key,
                version_id=uploaded.version_id,
                identity_file=args.age_identity_file,
                output=args.restore_output,
                timeout_seconds=900,
            )
            if restored.runtime.artifacts_verified != 4:
                raise RuntimeError("fresh-host runtime restore did not verify all four artifacts")
            report: dict[str, object] = {
                "format_version": 1,
                "captured_at": datetime.now(UTC).isoformat(),
                "admin_identity": {
                    "account": admin_identity["Account"],
                    "arn": admin_identity["Arn"],
                },
                "workload_identity": {
                    "account": workload_identity["Account"],
                    "arn": workload_identity["Arn"],
                },
                "workload_admin_identity": {
                    "account": workload_admin_identity["Account"],
                    "arn": workload_admin_identity["Arn"],
                },
                "bucket": args.bucket,
                "bucket_arn": bucket_arn,
                "prefix": args.prefix,
                "region": args.region,
                "versioning": versioning,
                "sse_kms": encryption_rules,
                "public_access_block": public_block,
                "tls_deny_verified": True,
                "no_public_allow_verified": True,
                "abort_incomplete_multipart_verified": True,
                "object_lock": lock_evidence,
                "uploaded_object_retention": retention_evidence,
                "uploaded_object_legal_hold": legal_hold,
                "cloudtrail_data_events_verified": True,
                "iam_simulation": iam_decisions,
                "upload": {
                    "object_key": uploaded.object_key,
                    "version_id": uploaded.version_id,
                    "ciphertext_size_bytes": uploaded.size_bytes,
                    "ciphertext_sha256": uploaded.sha256,
                    "runtime_bundle_format": uploaded.runtime_bundle_format,
                    "artifacts_verified_before_upload": uploaded.artifacts_verified,
                },
                "restore": {
                    "ciphertext_sha256": restored.ciphertext_sha256,
                    "artifacts_verified": restored.runtime.artifacts_verified,
                    "evidence_records": restored.runtime.evidence_records,
                    "decision_trace_records": restored.runtime.decision_trace_records,
                    "query_history_records": restored.runtime.query_history_records,
                },
                "scope_limitations": [
                    "No network interruption was injected.",
                    "No workload-role credential revocation/rotation was performed.",
                    "No age recipient rotation was performed.",
                    "No production object, deletion, or retention policy was changed.",
                ],
            }
    finally:
        for key, previous_value in previous_environment.items():
            if previous_value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = previous_value

    args.report_output.parent.mkdir(parents=True, exist_ok=True)
    args.report_output.write_text(
        json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

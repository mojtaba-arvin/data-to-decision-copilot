"""Typed, pure validation helpers for real AWS S3 archive qualification."""
from __future__ import annotations

from collections.abc import Mapping
from typing import cast


def _mapping(value: object) -> Mapping[str, object] | None:
    if not isinstance(value, dict):
        return None
    return cast(dict[str, object], value)


def _is_public_principal(principal: object) -> bool:
    if principal == "*":
        return True
    principal_map = _mapping(principal)
    if principal_map is None:
        return False
    aws_principal = principal_map.get("AWS")
    if aws_principal == "*":
        return True
    if isinstance(aws_principal, list):
        return any(item == "*" for item in cast(list[object], aws_principal))
    return False


def public_access_blocked(value: Mapping[str, object]) -> bool:
    return all(
        value.get(key) is True
        for key in (
            "BlockPublicAcls",
            "IgnorePublicAcls",
            "BlockPublicPolicy",
            "RestrictPublicBuckets",
        )
    )


def has_tls_deny(policy: Mapping[str, object], bucket_arn: str) -> bool:
    raw_statements = policy.get("Statement", [])
    if isinstance(raw_statements, dict):
        statements: list[object] = [raw_statements]
    elif isinstance(raw_statements, list):
        statements = cast(list[object], raw_statements)
    else:
        return False
    for raw_statement in statements:
        statement = _mapping(raw_statement)
        if statement is None or statement.get("Effect") != "Deny":
            continue
        if not _is_public_principal(statement.get("Principal")):
            continue
        raw_actions = statement.get("Action", [])
        actions = [raw_actions] if isinstance(raw_actions, str) else raw_actions
        if not isinstance(actions, list) or not any(
            isinstance(action, str) and action.lower() in {"*", "s3:*"}
            for action in cast(list[object], actions)
        ):
            continue
        condition = _mapping(statement.get("Condition"))
        if condition is None:
            continue
        transport_values: list[object] = []
        for operator in ("Bool", "BoolIfExists"):
            values = _mapping(condition.get(operator))
            if values is not None and "aws:SecureTransport" in values:
                transport_values.append(values["aws:SecureTransport"])
        if not transport_values or any(
            value not in (False, "false", "False") for value in transport_values
        ):
            continue
        raw_resources = statement.get("Resource", [])
        resources = [raw_resources] if isinstance(raw_resources, str) else raw_resources
        if not isinstance(resources, list):
            continue
        resource_values = {
            resource for resource in cast(list[object], resources)
            if isinstance(resource, str)
        }
        if {bucket_arn, f"{bucket_arn}/*"}.issubset(resource_values):
            return True
    return False


def has_no_public_allow(policy: Mapping[str, object]) -> bool:
    raw_statements = policy.get("Statement", [])
    if isinstance(raw_statements, dict):
        statements: list[object] = [raw_statements]
    elif isinstance(raw_statements, list):
        statements = cast(list[object], raw_statements)
    else:
        return False
    for raw_statement in statements:
        statement = _mapping(raw_statement)
        if statement is None or statement.get("Effect") != "Allow":
            continue
        if _is_public_principal(statement.get("Principal")):
            return False
    return True


def has_abort_incomplete_multipart(lifecycle: Mapping[str, object]) -> bool:
    raw_rules = lifecycle.get("Rules", [])
    if not isinstance(raw_rules, list):
        return False
    for raw_rule in cast(list[object], raw_rules):
        rule = _mapping(raw_rule)
        if rule is None or rule.get("Status") != "Enabled":
            continue
        abort = _mapping(rule.get("AbortIncompleteMultipartUpload"))
        if abort is None:
            continue
        days = abort.get("DaysAfterInitiation")
        if isinstance(days, int) and not isinstance(days, bool) and days >= 1:
            return True
    return False


def has_s3_data_event(
    selectors: Mapping[str, object], bucket_arn: str, prefix: str
) -> bool:
    expected = f"{bucket_arn}/{prefix.strip('/')}/"
    raw_event_selectors = selectors.get("EventSelectors", [])
    if isinstance(raw_event_selectors, list):
        for raw_selector in cast(list[object], raw_event_selectors):
            selector = _mapping(raw_selector)
            if selector is None:
                continue
            raw_resources = selector.get("DataResources", [])
            if not isinstance(raw_resources, list):
                continue
            for raw_resource in cast(list[object], raw_resources):
                resource = _mapping(raw_resource)
                if resource is None or resource.get("Type") != "AWS::S3::Object":
                    continue
                values = resource.get("Values", [])
                if isinstance(values, list) and any(
                    isinstance(value, str) and value.startswith(expected)
                    for value in cast(list[object], values)
                ):
                    return True

    raw_advanced = selectors.get("AdvancedEventSelectors", [])
    if not isinstance(raw_advanced, list):
        return False
    for raw_selector in cast(list[object], raw_advanced):
        selector = _mapping(raw_selector)
        if selector is None:
            continue
        raw_fields = selector.get("FieldSelectors", [])
        if not isinstance(raw_fields, list):
            continue
        resource_type = False
        resource_prefix = False
        for raw_field in cast(list[object], raw_fields):
            field = _mapping(raw_field)
            if field is None:
                continue
            if field.get("Field") == "resources.type":
                equals = field.get("Equals", [])
                resource_type = (
                    isinstance(equals, list)
                    and "AWS::S3::Object" in cast(list[object], equals)
                )
            if field.get("Field") == "resources.ARN":
                starts_with = field.get("StartsWith", [])
                resource_prefix = isinstance(starts_with, list) and any(
                    isinstance(value, str) and value.startswith(expected)
                    for value in cast(list[object], starts_with)
                )
        if resource_type and resource_prefix:
            return True
    return False


def check_object_lock(
    configuration: Mapping[str, object] | None, *, mode: str, days: int
) -> dict[str, object]:
    object_lock = _mapping(configuration.get("ObjectLockConfiguration")) if configuration else None
    rule = _mapping(object_lock.get("Rule")) if object_lock else None
    if mode == "none":
        if rule is not None:
            raise RuntimeError("bucket has default Object Lock retention but operator declared none")
        return {"enabled": object_lock is not None, "declared_mode": "none"}
    if object_lock is None:
        raise RuntimeError("operator requires Object Lock but bucket has no Object Lock configuration")
    retention = _mapping(rule.get("DefaultRetention")) if rule else None
    if retention is None:
        raise RuntimeError("Object Lock default retention is missing")
    if retention.get("Mode") != mode or retention.get("Days") != days:
        raise RuntimeError("Object Lock default retention does not match the data-owner declaration")
    return {"enabled": True, "mode": mode, "days": days}

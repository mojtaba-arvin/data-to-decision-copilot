import hashlib
import json
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from d2d.core.contracts import Evidence, EvidenceStatus
from d2d.core.data_quality import (
    AllowedUnitRule,
    evaluate_quality,
    FreshnessRule,
    QualityLimits,
    QualityRelationData,
    QualityRuleSet,
    QualitySeverity,
    QualitySource,
    QualityStatus,
    RangeRule,
    ReconciliationRule,
    ReferentialIntegrityRule,
    RequiredValuesRule,
    SumConsistencyRule,
    TemporalGapRule,
    UniqueKeyRule,
)


SCHEMA_FINGERPRINT = "a" * 64
SEMANTIC_FINGERPRINT = "b" * 64


def _evidence(
    source_id: str,
    evidence_id: str,
    columns: tuple[str, ...],
    rows: tuple[tuple[object, ...], ...],
    *,
    truncated: bool = False,
) -> Evidence:
    sql = "SELECT bounded_fixture"
    output_bytes = len(json.dumps(rows, default=str, sort_keys=True).encode("utf-8"))
    result_payload = {
        "columns": columns,
        "rows": rows,
        "captured_rows": len(rows),
        "output_bytes": output_bytes,
        "truncated": truncated,
    }
    canonical_result = json.dumps(
        result_payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
        allow_nan=False,
    ).encode("utf-8")
    return Evidence(
        evidence_id=evidence_id,
        sql=sql,
        dialect="duckdb",
        status=EvidenceStatus.EXECUTED,
        columns=columns,
        rows=rows,
        row_count=len(rows),
        source_id=source_id,
        schema_fingerprint=SCHEMA_FINGERPRINT,
        semantic_fingerprint=SEMANTIC_FINGERPRINT,
        query_sha256=hashlib.sha256(sql.encode("utf-8")).hexdigest(),
        result_sha256=hashlib.sha256(canonical_result).hexdigest(),
        executed_at=datetime(2026, 1, 1, tzinfo=UTC),
        output_bytes=output_bytes,
        truncated=truncated,
    )


def _source(
    source_id: str,
    relations: tuple[QualityRelationData, ...],
    *,
    dataset_fingerprint: str = "d" * 64,
) -> QualitySource:
    return QualitySource(
        source_id=source_id,
        dataset_fingerprint=dataset_fingerprint,
        schema_fingerprint=SCHEMA_FINGERPRINT,
        semantic_fingerprint=SEMANTIC_FINGERPRINT,
        relations=relations,
    )


def test_domain_rules_report_missing_duplicate_range_unit_and_total_violations_without_raw_values():
    evidence = _evidence(
        "erp",
        "orders-evidence-v1",
        ("order_id", "amount", "unit", "total", "part_a", "part_b", "customer_name"),
        (
            (1, Decimal("120"), "kg", Decimal("10"), Decimal("4"), Decimal("5"), "private-customer"),
            (1, Decimal("-1"), "lb", Decimal("8"), Decimal("2"), Decimal("2"), "private-customer"),
            (None, Decimal("50"), "stone", Decimal("5"), Decimal("2"), Decimal("2"), "private-customer"),
            (3, None, "kg", Decimal("4"), Decimal("2"), Decimal("2"), "private-customer"),
        ),
    )
    source = _source("erp", (QualityRelationData(relation="orders", evidence=evidence),))
    rules = QualityRuleSet(
        rule_set_id="orders-quality",
        version="1.0.0",
        rules=(
            RequiredValuesRule(
                rule_id="orders.required",
                version="1.0.0",
                description="Order ID and amount are required.",
                grain="order",
                source_id="erp",
                relation="orders",
                columns=("order_id", "amount"),
            ),
            UniqueKeyRule(
                rule_id="orders.unique",
                version="1.0.0",
                description="Order ID is unique.",
                source_id="erp",
                relation="orders",
                columns=("order_id",),
            ),
            RangeRule(
                rule_id="orders.amount-range",
                version="1.0.0",
                description="Amounts are between zero and one hundred.",
                source_id="erp",
                relation="orders",
                column="amount",
                minimum=Decimal("0"),
                maximum=Decimal("100"),
            ),
            AllowedUnitRule(
                rule_id="orders.unit",
                version="1.0.0",
                description="Only kilograms and grams are accepted.",
                source_id="erp",
                relation="orders",
                unit_column="unit",
                allowed_units=("kg", "g"),
            ),
            SumConsistencyRule(
                rule_id="orders.total",
                version="1.0.0",
                description="Total equals the sum of its components.",
                source_id="erp",
                relation="orders",
                total_column="total",
                component_columns=("part_a", "part_b"),
            ),
        ),
    )

    assessment = evaluate_quality(
        rules,
        (source,),
        evaluated_at=datetime(2026, 1, 1, 6, tzinfo=UTC),
    )
    findings = {item.rule_id: item for item in assessment.findings}

    assert assessment.status is QualityStatus.FAIL
    assert assessment.complete is True
    assert findings["orders.required"].affected_rows == 2
    assert findings["orders.unique"].affected_rows == 1
    assert findings["orders.amount-range"].affected_rows == 2
    assert findings["orders.unit"].affected_rows == 2
    assert findings["orders.total"].affected_rows == 3
    assert assessment.sources[0].dataset_fingerprint == "d" * 64
    assert assessment.sources[0].evidence[0].evidence_id == "orders-evidence-v1"
    assert findings["orders.required"].evidence_ids == ("orders-evidence-v1",)
    assert findings["orders.required"].grain == "order"
    assert findings["orders.required"].remediation_guidance
    assert len(assessment.rule_set_sha256) == 64
    assert assessment.limits.max_rows_per_relation == 100_000
    assert "private-customer" not in assessment.model_dump_json()


def test_freshness_and_temporal_gap_rules_require_aware_timestamps_and_report_gaps():
    evidence = _evidence(
        "telemetry",
        "telemetry-evidence-v1",
        ("device_id", "observed_at"),
        (
            ("device-a", "2026-01-01T00:00:00Z"),
            ("device-a", "2026-01-01T01:00:00Z"),
            ("device-a", "2026-01-01T05:00:00Z"),
            ("device-a", "2026-01-01T05:30:00"),
        ),
    )
    source = _source(
        "telemetry",
        (QualityRelationData(relation="readings", evidence=evidence),),
    )
    rules = QualityRuleSet(
        rule_set_id="telemetry-quality",
        version="1.0.0",
        rules=(
            FreshnessRule(
                rule_id="telemetry.freshness",
                version="1.0.0",
                description="Readings must be no older than one hour.",
                source_id="telemetry",
                relation="readings",
                timestamp_column="observed_at",
                max_age_seconds=3600,
            ),
            TemporalGapRule(
                rule_id="telemetry.gaps",
                version="1.0.0",
                description="Readings must not have gaps longer than two hours.",
                source_id="telemetry",
                relation="readings",
                timestamp_column="observed_at",
                expected_interval_seconds=3600,
                max_gap_seconds=7200,
                group_by=("device_id",),
            ),
        ),
    )

    assessment = evaluate_quality(
        rules,
        (source,),
        evaluated_at=datetime(2026, 1, 1, 6, tzinfo=UTC),
    )
    findings = {item.rule_id: item for item in assessment.findings}

    assert findings["telemetry.freshness"].affected_rows == 3
    assert findings["telemetry.gaps"].affected_rows == 2
    assert assessment.status is QualityStatus.FAIL


def test_referential_integrity_and_cross_source_reconciliation_are_keyed_and_bounded():
    erp = _source(
        "erp",
        (
            QualityRelationData(
                relation="orders",
                evidence=_evidence(
                    "erp", "orders-v1", ("customer_id",), ((1,), (2,), (None,))
                ),
            ),
            QualityRelationData(
                relation="sales",
                evidence=_evidence(
                    "erp",
                    "sales-v1",
                    ("customer_id", "amount"),
                    ((1, Decimal("10")), (2, Decimal("20"))),
                ),
            ),
        ),
    )
    ledger = _source(
        "ledger",
        (
            QualityRelationData(
                relation="customers",
                evidence=_evidence("ledger", "customers-v1", ("id",), ((1,), (3,))),
            ),
            QualityRelationData(
                relation="entries",
                evidence=_evidence(
                    "ledger",
                    "entries-v1",
                    ("customer_id", "amount"),
                    ((1, Decimal("10.05")), (3, Decimal("30"))),
                ),
            ),
        ),
    )
    rules = QualityRuleSet(
        rule_set_id="finance-quality",
        version="1.0.0",
        rules=(
            ReferentialIntegrityRule(
                rule_id="orders.customer-reference",
                version="1.0.0",
                description="Every order customer must exist.",
                grain="order",
                child_source_id="erp",
                child_relation="orders",
                child_columns=("customer_id",),
                parent_source_id="ledger",
                parent_relation="customers",
                parent_columns=("id",),
            ),
            ReconciliationRule(
                rule_id="sales.ledger-reconciliation",
                version="1.0.0",
                description="Sales and ledger amounts reconcile within ten cents.",
                grain="customer",
                left_source_id="erp",
                left_relation="sales",
                left_key_columns=("customer_id",),
                left_value_column="amount",
                right_source_id="ledger",
                right_relation="entries",
                right_key_columns=("customer_id",),
                right_value_column="amount",
                absolute_tolerance=Decimal("0.1"),
            ),
        ),
    )

    assessment = evaluate_quality(
        rules,
        (erp, ledger),
        evaluated_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    findings = {item.rule_id: item for item in assessment.findings}

    assert findings["orders.customer-reference"].affected_rows == 2
    assert findings["sales.ledger-reconciliation"].affected_rows == 2
    assert findings["sales.ledger-reconciliation"].grain == "customer"
    assert assessment.status is QualityStatus.FAIL
    assert len(assessment.sources) == 2


def test_incomplete_evidence_and_resource_limits_abstain_instead_of_passing():
    evidence = _evidence(
        "erp", "orders-truncated", ("order_id",), ((1,), (2,)), truncated=True
    )
    source = _source("erp", (QualityRelationData(relation="orders", evidence=evidence),))
    rule = RequiredValuesRule(
        rule_id="orders.required",
        version="1.0.0",
        description="Order ID is required.",
        source_id="erp",
        relation="orders",
        columns=("order_id",),
    )
    rules = QualityRuleSet(rule_set_id="orders-quality", version="1.0.0", rules=(rule,))

    truncated = evaluate_quality(
        rules, (source,), evaluated_at=datetime(2026, 1, 1, tzinfo=UTC)
    )
    limited = evaluate_quality(
        rules,
        (source.model_copy(update={
            "relations": (QualityRelationData(
                relation="orders",
                evidence=evidence.model_copy(update={"truncated": False}),
            ),),
        }),),
        evaluated_at=datetime(2026, 1, 1, tzinfo=UTC),
        limits=QualityLimits(max_rows_per_relation=1),
    )

    assert truncated.findings[0].code == "EVIDENCE_TRUNCATED"
    assert truncated.status is QualityStatus.UNKNOWN
    assert truncated.complete is False
    assert limited.findings[0].code == "ROW_LIMIT_EXCEEDED"
    assert limited.status is QualityStatus.UNKNOWN
    assert limited.complete is False


def test_missing_relation_and_finding_limit_are_explicitly_incomplete():
    evidence = _evidence("erp", "orders-v1", ("order_id",), ((1,),))
    source = _source("erp", (QualityRelationData(relation="orders", evidence=evidence),))
    missing = RequiredValuesRule(
        rule_id="orders.missing",
        version="1.0.0",
        description="Missing relation is not treated as passing.",
        source_id="erp",
        relation="invoices",
        columns=("invoice_id",),
    )
    second = RequiredValuesRule(
        rule_id="orders.required",
        version="1.0.0",
        description="Order ID is required.",
        source_id="erp",
        relation="orders",
        columns=("order_id",),
    )
    rules = QualityRuleSet(
        rule_set_id="orders-quality",
        version="1.0.0",
        rules=(missing, second),
    )

    assessment = evaluate_quality(
        rules,
        (source,),
        evaluated_at=datetime(2026, 1, 1, tzinfo=UTC),
        limits=QualityLimits(max_findings=1),
    )

    assert len(assessment.findings) == 1
    assert assessment.findings[0].code == "RELATION_NOT_AVAILABLE"
    assert assessment.complete is False
    assert assessment.incomplete_reason is not None
    assert "finding_limit_exceeded" in assessment.incomplete_reason
    assert "one_or_more_rules_could_not_be_evaluated" in assessment.incomplete_reason
    assert assessment.status is QualityStatus.UNKNOWN


def test_assessment_fingerprint_is_deterministic_and_binds_source_versions():
    evidence = _evidence("erp", "orders-v1", ("order_id",), ((1,),))
    source = _source("erp", (QualityRelationData(relation="orders", evidence=evidence),))
    rules = QualityRuleSet(
        rule_set_id="orders-quality",
        version="1.0.0",
        rules=(
            RequiredValuesRule(
                rule_id="orders.required",
                version="1.0.0",
                description="Order ID is required.",
                source_id="erp",
                relation="orders",
                columns=("order_id",),
            ),
        ),
    )
    evaluated_at = datetime(2026, 1, 1, tzinfo=UTC)

    first = evaluate_quality(rules, (source,), evaluated_at=evaluated_at)
    second = evaluate_quality(rules, (source,), evaluated_at=evaluated_at)
    changed_source = source.model_copy(update={"dataset_fingerprint": "e" * 64})
    changed = evaluate_quality(rules, (changed_source,), evaluated_at=evaluated_at)

    assert first.result_sha256 == second.result_sha256
    assert first.result_sha256 != changed.result_sha256
    assert len(first.result_sha256) == 64


def test_rule_contract_rejects_duplicate_ids_and_mismatched_relationship_keys():
    rule = RequiredValuesRule(
        rule_id="orders.required",
        version="1.0.0",
        description="Order ID is required.",
        source_id="erp",
        relation="orders",
        columns=("order_id",),
    )
    with pytest.raises(ValueError, match="quality rule IDs must be unique"):
        QualityRuleSet(
            rule_set_id="orders-quality",
            version="1.0.0",
            rules=(rule, rule),
        )
    with pytest.raises(ValueError, match="equal width"):
        ReferentialIntegrityRule(
            rule_id="orders.customer-reference",
            version="1.0.0",
            description="Customer keys must align.",
            child_source_id="erp",
            child_relation="orders",
            child_columns=("customer_id", "region_id"),
            parent_source_id="crm",
            parent_relation="customers",
            parent_columns=("id",),
        )


def test_evaluation_rejects_naive_clock_values():
    evidence = _evidence("erp", "orders-v1", ("order_id",), ((1,),))
    source = _source("erp", (QualityRelationData(relation="orders", evidence=evidence),))
    rule = RequiredValuesRule(
        rule_id="orders.required",
        version="1.0.0",
        description="Order ID is required.",
        source_id="erp",
        relation="orders",
        columns=("order_id",),
    )
    rules = QualityRuleSet(rule_set_id="orders-quality", version="1.0.0", rules=(rule,))

    with pytest.raises(ValueError, match="timezone-aware"):
        evaluate_quality(rules, (source,), evaluated_at=datetime(2026, 1, 1))


def test_warning_findings_remain_warnings_and_unique_key_limits_abstain():
    evidence = _evidence(
        "erp",
        "unit-evidence-v1",
        ("order_id", "unit"),
        ((1, "lb"), (2, "kg")),
    )
    source = _source("erp", (QualityRelationData(relation="orders", evidence=evidence),))
    rules = QualityRuleSet(
        rule_set_id="orders-quality",
        version="1.0.0",
        rules=(
            AllowedUnitRule(
                rule_id="orders.unit-warning",
                version="1.0.0",
                description="Units outside the allowlist are warnings.",
                source_id="erp",
                relation="orders",
                unit_column="unit",
                allowed_units=("kg",),
                severity=QualitySeverity.WARNING,
            ),
        ),
    )
    warning = evaluate_quality(
        rules, (source,), evaluated_at=datetime(2026, 1, 1, tzinfo=UTC)
    )
    assert warning.status is QualityStatus.WARN
    assert warning.findings[0].status is QualityStatus.WARN
    assert warning.complete is True

    unique_rules = QualityRuleSet(
        rule_set_id="orders-unique",
        version="1.0.0",
        rules=(
            UniqueKeyRule(
                rule_id="orders.unique",
                version="1.0.0",
                description="Order IDs are unique.",
                source_id="erp",
                relation="orders",
                columns=("order_id",),
            ),
        ),
    )
    limited = evaluate_quality(
        unique_rules,
        (source,),
        evaluated_at=datetime(2026, 1, 1, tzinfo=UTC),
        limits=QualityLimits(max_unique_keys=1),
    )
    assert limited.findings[0].code == "UNIQUE_KEY_LIMIT_EXCEEDED"
    assert limited.status is QualityStatus.UNKNOWN
    assert limited.complete is False


def test_aggregate_row_and_byte_limits_return_unknown_before_evaluating_rules():
    evidence = _evidence("erp", "orders-aggregate-limit", ("order_id",), ((1,), (2,)))
    source = _source("erp", (QualityRelationData(relation="orders", evidence=evidence),))
    rules = QualityRuleSet(
        rule_set_id="orders-quality",
        version="1.0.0",
        rules=(
            RequiredValuesRule(
                rule_id="orders.required",
                version="1.0.0",
                description="Order ID is required.",
                source_id="erp",
                relation="orders",
                columns=("order_id",),
            ),
        ),
    )

    row_limited = evaluate_quality(
        rules,
        (source,),
        evaluated_at=datetime(2026, 1, 1, tzinfo=UTC),
        limits=QualityLimits(max_total_rows=1),
    )
    byte_limited = evaluate_quality(
        rules,
        (source,),
        evaluated_at=datetime(2026, 1, 1, tzinfo=UTC),
        limits=QualityLimits(max_total_output_bytes=1),
    )

    assert row_limited.findings[0].rule_id == "system.resource-limit"
    assert row_limited.findings[0].code == "TOTAL_INPUT_LIMIT_EXCEEDED"
    assert row_limited.findings[0].evidence_ids == ("orders-aggregate-limit",)
    assert row_limited.incomplete_reason == "total_row_limit_exceeded"
    assert row_limited.status is QualityStatus.UNKNOWN
    assert row_limited.complete is False
    assert byte_limited.incomplete_reason == "total_output_bytes_limit_exceeded"
    assert byte_limited.status is QualityStatus.UNKNOWN
    assert byte_limited.complete is False


@pytest.mark.parametrize("digest_field", ["query_sha256", "result_sha256"])
def test_invalid_evidence_content_digest_abstains(digest_field: str) -> None:
    evidence = _evidence(
        "erp",
        "tampered-evidence-v1",
        ("order_id",),
        ((1,),),
    ).model_copy(update={digest_field: "0" * 64})
    source = _source(
        "erp",
        (QualityRelationData(relation="orders", evidence=evidence),),
    )
    rule_set = QualityRuleSet(
        rule_set_id="orders-quality",
        version="1.0.0",
        rules=(
            RequiredValuesRule(
                rule_id="orders.required",
                version="1.0.0",
                description="Order ID is required.",
                source_id="erp",
                relation="orders",
                columns=("order_id",),
            ),
        ),
    )

    assessment = evaluate_quality(
        rule_set,
        (source,),
        evaluated_at=datetime(2026, 1, 2, tzinfo=UTC),
    )

    assert assessment.status is QualityStatus.UNKNOWN
    assert assessment.complete is False
    assert assessment.findings[0].code == "EVIDENCE_HASH_INVALID"


def test_mismatched_evidence_snapshot_returns_unknown_instead_of_raising_or_passing():
    evidence = _evidence("erp", "orders-mismatched-schema", ("order_id",), ((1,),))
    mismatched = evidence.model_copy(update={"schema_fingerprint": "c" * 64})
    source = _source(
        "erp",
        (QualityRelationData(relation="orders", evidence=mismatched),),
    )
    rules = QualityRuleSet(
        rule_set_id="orders-quality",
        version="1.0.0",
        rules=(
            RequiredValuesRule(
                rule_id="orders.required",
                version="1.0.0",
                description="Order ID is required.",
                source_id="erp",
                relation="orders",
                columns=("order_id",),
            ),
        ),
    )

    assessment = evaluate_quality(
        rules, (source,), evaluated_at=datetime(2026, 1, 1, tzinfo=UTC)
    )

    assert assessment.findings[0].code == "EVIDENCE_SNAPSHOT_MISMATCH"
    assert assessment.findings[0].status is QualityStatus.UNKNOWN
    assert assessment.complete is False

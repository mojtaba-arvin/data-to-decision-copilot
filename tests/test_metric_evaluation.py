import hashlib
import json
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from d2d.connectors.base import ColumnInfo, SchemaSnapshot, TableInfo, TableSchema
from d2d.core.contracts import Evidence, EvidenceStatus
from d2d.core.data_quality import (
    QualityAssessment,
    QualityRelationData,
    QualityRuleSet,
    QualitySource,
    QualityStatus,
    RequiredValuesRule,
    evaluate_quality,
)
from d2d.core.metric_evaluation import (
    MetricEvaluationError,
    MetricSourceData,
    MetricTransformationReference,
    evaluate_metric,
)
from d2d.core.sql_guard import validate_read_only_sql
from d2d.core.semantic_model import (
    CanonicalDataType,
    MappingStatus,
    MetricAggregate,
    MetricAggregateFunction,
    MetricBinary,
    MetricBinaryOperator,
    MetricCalendar,
    MetricCompatibility,
    MetricDefinition,
    MetricExclusion,
    MetricExpression,
    MetricFieldRef,
    MetricFilter,
    MetricFilterOperator,
    MetricNullHandling,
    MetricZeroHandling,
    NullBehavior,
    SemanticAttribute,
    SemanticAttributeMapping,
    SemanticEntity,
    SemanticEntityMapping,
    SemanticModel,
    SemanticName,
    TimeRole,
)

SCHEMA_FINGERPRINT = "a" * 64
DATASET_FINGERPRINT = "d" * 64
EVALUATED_AT = datetime(2026, 1, 3, tzinfo=UTC)
RELATION = "main.orders"


def _snapshot() -> SchemaSnapshot:
    return SchemaSnapshot(
        tables=(
            TableSchema(
                table=TableInfo(
                    catalog="warehouse",
                    schema="main",
                    name="orders",
                    table_type="BASE TABLE",
                ),
                columns=(
                    ColumnInfo("order_id", "INTEGER", False, 1),
                    ColumnInfo("quantity", "DECIMAL(12,2)", False, 2),
                    ColumnInfo("unit_price", "DECIMAL(12,2)", True, 3),
                    ColumnInfo("status", "VARCHAR", False, 4),
                    ColumnInfo("region", "VARCHAR", False, 5),
                    ColumnInfo("occurred_at", "TIMESTAMP WITH TIME ZONE", False, 6),
                ),
            ),
        ),
        fingerprint=SCHEMA_FINGERPRINT,
    )


def _semantic_entity() -> SemanticEntity:
    grain = "one row per order"
    return SemanticEntity(
        entity_id="sales.order",
        names=(SemanticName(locale="en", value="Order"),),
        description="One commercial order.",
        grain=grain,
        approved=True,
        attributes=(
            SemanticAttribute(
                attribute_id="order.id",
                names=(SemanticName(locale="en", value="Order ID"),),
                description="Stable order identifier.",
                data_type=CanonicalDataType.INTEGER,
                required=True,
                null_behavior=NullBehavior.ERROR,
                approved=True,
            ),
            SemanticAttribute(
                attribute_id="order.quantity",
                names=(SemanticName(locale="en", value="Quantity"),),
                description="Number of units in the order.",
                data_type=CanonicalDataType.DECIMAL,
                unit="unit",
                null_behavior=NullBehavior.IGNORE,
                approved=True,
            ),
            SemanticAttribute(
                attribute_id="order.unit_price",
                names=(SemanticName(locale="en", value="Unit price"),),
                description="Price per unit.",
                data_type=CanonicalDataType.DECIMAL,
                unit="currency",
                currency="USD",
                null_behavior=NullBehavior.IGNORE,
                approved=True,
            ),
            SemanticAttribute(
                attribute_id="order.status",
                names=(SemanticName(locale="en", value="Order status"),),
                description="Source order status.",
                data_type=CanonicalDataType.STRING,
                null_behavior=NullBehavior.IGNORE,
                approved=True,
            ),
            SemanticAttribute(
                attribute_id="order.region",
                names=(SemanticName(locale="en", value="Region"),),
                description="Commercial reporting region.",
                data_type=CanonicalDataType.STRING,
                null_behavior=NullBehavior.IGNORE,
                approved=True,
            ),
            SemanticAttribute(
                attribute_id="order.occurred_at",
                names=(SemanticName(locale="en", value="Order event time"),),
                description="Time the order event occurred.",
                data_type=CanonicalDataType.TIMESTAMP,
                timezone="UTC",
                time_role=TimeRole.EVENT_TIME,
                null_behavior=NullBehavior.IGNORE,
                approved=True,
            ),
        ),
    )


def _entity_mapping() -> SemanticEntityMapping:
    return SemanticEntityMapping(
        mapping_id="mapping.orders.identity",
        source_relation=RELATION,
        source_key="order_id",
        source_grain="one row per order",
        canonical_entity_id="sales.order",
        canonical_key="order.id",
        confidence=0.99,
        status=MappingStatus.APPROVED,
    )


def _attribute_mappings() -> tuple[SemanticAttributeMapping, ...]:
    grain = "one row per order"
    return (
        SemanticAttributeMapping(
            mapping_id="mapping.orders.quantity",
            source_relation=RELATION,
            source_field="quantity",
            source_type="DECIMAL(12,2)",
            source_unit="unit",
            source_null_behavior=NullBehavior.IGNORE,
            source_grain=grain,
            canonical_entity_id="sales.order",
            canonical_attribute_id="order.quantity",
            confidence=0.99,
            status=MappingStatus.APPROVED,
        ),
        SemanticAttributeMapping(
            mapping_id="mapping.orders.unit-price",
            source_relation=RELATION,
            source_field="unit_price",
            source_type="DECIMAL(12,2)",
            source_unit="currency",
            source_currency="USD",
            source_null_behavior=NullBehavior.IGNORE,
            source_grain=grain,
            canonical_entity_id="sales.order",
            canonical_attribute_id="order.unit_price",
            confidence=0.99,
            status=MappingStatus.APPROVED,
        ),
        SemanticAttributeMapping(
            mapping_id="mapping.orders.status",
            source_relation=RELATION,
            source_field="status",
            source_type="VARCHAR",
            source_null_behavior=NullBehavior.IGNORE,
            source_grain=grain,
            canonical_entity_id="sales.order",
            canonical_attribute_id="order.status",
            confidence=0.99,
            status=MappingStatus.APPROVED,
        ),
        SemanticAttributeMapping(
            mapping_id="mapping.orders.region",
            source_relation=RELATION,
            source_field="region",
            source_type="VARCHAR",
            source_null_behavior=NullBehavior.IGNORE,
            source_grain=grain,
            canonical_entity_id="sales.order",
            canonical_attribute_id="order.region",
            confidence=0.99,
            status=MappingStatus.APPROVED,
        ),
        SemanticAttributeMapping(
            mapping_id="mapping.orders.occurred-at",
            source_relation=RELATION,
            source_field="occurred_at",
            source_type="TIMESTAMP WITH TIME ZONE",
            source_timezone="UTC",
            source_time_role=TimeRole.EVENT_TIME,
            source_null_behavior=NullBehavior.IGNORE,
            source_grain=grain,
            canonical_entity_id="sales.order",
            canonical_attribute_id="order.occurred_at",
            confidence=0.99,
            status=MappingStatus.APPROVED,
        ),
    )


def _default_formula():
    return MetricAggregate(
        function=MetricAggregateFunction.SUM,
        operand=MetricBinary(
            operator=MetricBinaryOperator.MULTIPLY,
            left=MetricFieldRef(attribute_id="order.quantity"),
            right=MetricFieldRef(attribute_id="order.unit_price"),
        ),
    )


def _metric_fixture(
    rows: tuple[tuple[object, ...], ...],
    *,
    formula: MetricExpression | None = None,
    dimensions: tuple[str, ...] = ("order.region", "order.occurred_at"),
    time_dimension_id: str | None = "order.occurred_at",
    calendar: MetricCalendar = MetricCalendar.DAY,
    timezone: str | None = "Europe/Amsterdam",
    filters: tuple[MetricFilter, ...] = (),
    exclusions: tuple[MetricExclusion, ...] = (),
    null_handling: MetricNullHandling = MetricNullHandling.IGNORE,
    zero_handling: MetricZeroHandling = MetricZeroHandling.NULL,
    compatibility: MetricCompatibility = MetricCompatibility.BACKWARD_COMPATIBLE,
    deprecated_at: datetime | None = None,
    deprecation_message: str | None = None,
    required_quality_columns: tuple[str, ...] = ("order_id", "quantity"),
    metric_id: str = "sales.gross-revenue",
    unit: str = "currency",
    query_plan_sha256: str | None = "f" * 64,
) -> tuple[MetricDefinition, SemanticModel, SchemaSnapshot, QualitySource, QualityRuleSet, Evidence]:
    snapshot = _snapshot()
    mapping_ids = (
        "mapping.orders.identity",
        "mapping.orders.quantity",
        "mapping.orders.unit-price",
        "mapping.orders.status",
        "mapping.orders.region",
        "mapping.orders.occurred-at",
    )
    definition = MetricDefinition(
        metric_id=metric_id,
        version="1.0.0",
        names=(SemanticName(locale="en", value="Gross revenue"),),
        synonyms=("gross sales",),
        owner="finance",
        description="Gross revenue for paid and cancelled orders, excluding cancellations.",
        canonical_entity_id="sales.order",
        source_relation=RELATION,
        grain="one row per order",
        formula=formula or _default_formula(),
        dimensions=dimensions,
        time_dimension_id=time_dimension_id,
        calendar=calendar,
        timezone=timezone,
        unit=unit,
        currency="USD",
        filters=filters,
        exclusions=exclusions,
        null_handling=null_handling,
        zero_handling=zero_handling,
        required_mapping_ids=mapping_ids,
        required_quality_rule_ids=("orders.required",),
        effective_from=datetime(2026, 1, 1, tzinfo=UTC),
        approved=True,
        compatibility=compatibility,
        deprecated_at=deprecated_at,
        deprecation_message=deprecation_message,
    )
    mapping_id_by_attribute = {
        "order.id": "mapping.orders.identity",
        "order.quantity": "mapping.orders.quantity",
        "order.unit_price": "mapping.orders.unit-price",
        "order.status": "mapping.orders.status",
        "order.region": "mapping.orders.region",
        "order.occurred_at": "mapping.orders.occurred-at",
    }
    exact_mapping_ids = ("mapping.orders.identity",) + tuple(
        mapping_id_by_attribute[item]
        for item in sorted(definition.referenced_attribute_ids)
    )
    definition = definition.model_copy(update={"required_mapping_ids": exact_mapping_ids})
    model = SemanticModel(
        model_id="erp.semantic",
        version="1.0.0",
        schema_fingerprint=snapshot.fingerprint,
        source_system_id="erp",
        dataset_fingerprint=DATASET_FINGERPRINT,
        entities=(_semantic_entity(),),
        entity_mappings=(_entity_mapping(),),
        attribute_mappings=_attribute_mappings(),
        metric_definitions=(definition,),
    )
    columns = ("order_id", "quantity", "unit_price", "status", "region", "occurred_at")
    sql = "SELECT bounded_order_evidence"
    stored_sql = sql
    if query_plan_sha256 is not None:
        stored_sql = f"{sql}\\n/* d2d-query-plan-sha256:{query_plan_sha256} */"
    canonical_query = validate_read_only_sql(stored_sql, dialect="duckdb").sql
    output_bytes = len(json.dumps(rows, default=str, sort_keys=True).encode("utf-8"))
    result_payload: dict[str, object] = {
        "columns": columns,
        "rows": rows,
        "captured_rows": len(rows),
        "output_bytes": output_bytes,
        "truncated": False,
    }
    canonical_result = json.dumps(
        result_payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
        allow_nan=False,
    ).encode("utf-8")
    evidence = Evidence(
        evidence_id="orders-evidence-v1",
        sql=stored_sql,
        dialect="duckdb",
        status=EvidenceStatus.EXECUTED,
        columns=columns,
        rows=rows,
        row_count=len(rows),
        source_id="erp",
        schema_fingerprint=snapshot.fingerprint,
        semantic_fingerprint=model.fingerprint,
        query_sha256=hashlib.sha256(canonical_query.encode("utf-8")).hexdigest(),
        result_sha256=hashlib.sha256(canonical_result).hexdigest(),
        executed_at=EVALUATED_AT,
        output_bytes=output_bytes,
        truncated=False,
    )
    quality_source = QualitySource(
        source_id="erp",
        dataset_fingerprint=DATASET_FINGERPRINT,
        schema_fingerprint=snapshot.fingerprint,
        semantic_fingerprint=model.fingerprint,
        relations=(QualityRelationData(relation=RELATION, evidence=evidence),),
    )
    quality_rules = QualityRuleSet(
        rule_set_id="orders-quality",
        version="1.0.0",
        rules=(
            RequiredValuesRule(
                rule_id="orders.required",
                version="1.0.0",
                description="Order identifier and quantity are required.",
                source_id="erp",
                relation=RELATION,
                columns=required_quality_columns,
            ),
        ),
    )
    return definition, model, snapshot, quality_source, quality_rules, evidence


def _quality_assessment(
    quality_source: QualitySource,
    quality_rules: QualityRuleSet,
) -> QualityAssessment:
    return evaluate_quality(
        quality_rules,
        (quality_source,),
        evaluated_at=EVALUATED_AT,
    )


def test_metric_aggregates_filters_exclusions_and_local_calendar_days():
    rows = (
        (1, Decimal("2"), Decimal("10"), "paid", "north", datetime(2026, 1, 1, 23, 30, tzinfo=UTC)),
        (2, Decimal("3"), Decimal("10"), "paid", "north", datetime(2026, 1, 2, 0, 30, tzinfo=UTC)),
        (3, Decimal("1"), Decimal("100"), "cancelled", "north", datetime(2026, 1, 2, 0, 45, tzinfo=UTC)),
        (4, Decimal("4"), Decimal("5"), "pending", "south", datetime(2026, 1, 2, 1, 0, tzinfo=UTC)),
        (5, Decimal("4"), Decimal("5"), "paid", "south", datetime(2026, 1, 2, 1, 30, tzinfo=UTC)),
    )
    definition, model, snapshot, quality_source, quality_rules, evidence = _metric_fixture(
        rows,
        filters=(
            MetricFilter(
                attribute_id="order.status",
                operator=MetricFilterOperator.IN,
                value=("paid", "cancelled"),
            ),
        ),
        exclusions=(
            MetricExclusion(
                predicate=MetricFilter(
                    attribute_id="order.status",
                    operator=MetricFilterOperator.EQ,
                    value="cancelled",
                ),
                reason="Cancelled orders are excluded from revenue.",
            ),
        ),
    )
    quality = _quality_assessment(quality_source, quality_rules)

    result = evaluate_metric(
        definition,
        semantic_model=model,
        snapshot=snapshot,
        dataset_fingerprint=DATASET_FINGERPRINT,
        quality_assessment=quality,
        source=MetricSourceData(source_relation=RELATION, evidence=evidence),
        evaluated_at=EVALUATED_AT,
    )

    actual = {
        (row.dimensions[0].value, row.dimensions[1].value): row.value
        for row in result.rows
    }
    assert actual == {
        ("north", datetime(2026, 1, 2, tzinfo=UTC).date()): Decimal("50"),
        ("south", datetime(2026, 1, 2, tzinfo=UTC).date()): Decimal("20"),
    }
    assert result.currency == "USD"
    assert result.unit == "currency"
    assert result.grain == "one row per order"
    assert result.required_quality_rule_ids == ("orders.required",)
    assert result.evidence_query_sha256 == evidence.query_sha256
    assert result.timezone == "Europe/Amsterdam"
    assert result.calendar is MetricCalendar.DAY
    assert result.semantic_model_id == model.model_id
    assert result.semantic_model_version == model.version
    assert result.quality_result_sha256 == quality.result_sha256
    assert result.evidence_result_sha256 == evidence.result_sha256
    assert result.query_plan_sha256 == evidence.query_plan_sha256
    assert result.lineage_complete is True
    assert result.verification_state == "complete"
    assert result.entity_lineage.mapping_id == "mapping.orders.identity"
    assert {item.canonical_attribute_id for item in result.field_lineage} == set(
        definition.referenced_attribute_ids
    )
    assert len(result.metric_definition_sha256) == 64
    assert len(result.result_sha256) == 64
    repeated = evaluate_metric(
        definition,
        semantic_model=model,
        snapshot=snapshot,
        dataset_fingerprint=DATASET_FINGERPRINT,
        quality_assessment=quality,
        source=MetricSourceData(source_relation=RELATION, evidence=evidence),
        evaluated_at=EVALUATED_AT,
    )
    assert repeated.result_sha256 == result.result_sha256


def test_metric_lineage_is_partial_when_query_plan_or_permitted_record_refs_are_missing():
    rows = (
        (1, Decimal("2"), Decimal("10"), "paid", "north", datetime(2026, 1, 2, 0, 0, tzinfo=UTC)),
    )
    definition, model, snapshot, quality_source, quality_rules, evidence = _metric_fixture(
        rows, query_plan_sha256=None
    )
    quality = _quality_assessment(quality_source, quality_rules)
    result = evaluate_metric(
        definition,
        semantic_model=model,
        snapshot=snapshot,
        dataset_fingerprint=DATASET_FINGERPRINT,
        quality_assessment=quality,
        source=MetricSourceData(
            source_relation=RELATION,
            evidence=evidence,
            source_record_refs_permitted=True,
        ),
        evaluated_at=EVALUATED_AT,
    )
    assert result.lineage_complete is False
    assert result.verification_state == "partial"
    assert result.missing_lineage == ("query_plan_sha256", "source_record_ref_hmacs")


def test_metric_lineage_traces_fields_transformations_and_hmac_record_refs():
    rows = (
        (1, Decimal("2"), Decimal("10"), "paid", "north", datetime(2026, 1, 2, 0, 0, tzinfo=UTC)),
        (2, Decimal("3"), Decimal("10"), "paid", "south", datetime(2026, 1, 2, 0, 0, tzinfo=UTC)),
    )
    definition, model, snapshot, quality_source, quality_rules, evidence = _metric_fixture(
        rows,
        dimensions=("order.region",),
        time_dimension_id=None,
        calendar=MetricCalendar.RAW,
        timezone=None,
    )
    changed_mappings = tuple(
        item.model_copy(update={
            "transformation": "normalize-quantity",
            "transformation_version": "1.2.0",
        })
        if item.mapping_id == "mapping.orders.quantity"
        else item
        for item in model.attribute_mappings
    )
    transformed_model = model.model_copy(update={"attribute_mappings": changed_mappings})
    stale_quality = _quality_assessment(quality_source, quality_rules)
    with pytest.raises(MetricEvaluationError, match="semantic fingerprint is stale"):
        evaluate_metric(
            definition,
            semantic_model=transformed_model,
            snapshot=snapshot,
            dataset_fingerprint=DATASET_FINGERPRINT,
            quality_assessment=stale_quality,
            source=MetricSourceData(source_relation=RELATION, evidence=evidence),
            evaluated_at=EVALUATED_AT,
        )

    transformed_evidence = evidence.model_copy(
        update={"semantic_fingerprint": transformed_model.fingerprint}
    )
    assert transformed_evidence.result_sha256 is not None
    transformed_quality_source = quality_source.model_copy(update={
        "semantic_fingerprint": transformed_model.fingerprint,
        "relations": (
            QualityRelationData(relation=RELATION, evidence=transformed_evidence),
        ),
    })
    quality = _quality_assessment(transformed_quality_source, quality_rules)
    references = (
        MetricTransformationReference(
            mapping_id="mapping.orders.quantity",
            transformation_id="normalize-quantity",
            transformation_version="1.2.0",
            execution_record_sha256="e" * 64,
            source_dataset_fingerprint=DATASET_FINGERPRINT,
            output_evidence_id=transformed_evidence.evidence_id,
            output_result_sha256=transformed_evidence.result_sha256,
        ),
    )
    source_refs = ("hmac-sha256:" + "a" * 64, "hmac-sha256:" + "b" * 64)
    source = MetricSourceData(
        source_relation=RELATION,
        evidence=transformed_evidence,
        source_record_refs_permitted=True,
        source_record_ref_hmacs=source_refs,
        transformation_references=references,
    )
    result = evaluate_metric(
        definition,
        semantic_model=transformed_model,
        snapshot=snapshot,
        dataset_fingerprint=DATASET_FINGERPRINT,
        quality_assessment=quality,
        source=source,
        evaluated_at=EVALUATED_AT,
    )
    quantity = next(item for item in result.field_lineage if item.canonical_attribute_id == "order.quantity")
    assert quantity.mapping_id == "mapping.orders.quantity"
    assert quantity.source_field == "quantity"
    assert quantity.transformation_id == "normalize-quantity"
    assert quantity.transformation_version == "1.2.0"
    assert quantity.transformation_reference_status == "caller_reference_unverified"
    assert result.rows[0].source_record_ref_hmacs == (source_refs[0],)
    assert result.rows[1].source_record_ref_hmacs == (source_refs[1],)
    assert result.lineage_complete is False
    assert result.verification_state == "partial"
    assert result.missing_lineage == ("external_transformation_execution_verification",)
    assert "customer-1" not in repr(result)
    wrong_reference = references[0].model_copy(update={"transformation_version": "9.9.9"})
    with pytest.raises(MetricEvaluationError, match="transformation reference is missing or mismatched"):
        evaluate_metric(
            definition,
            semantic_model=transformed_model,
            snapshot=snapshot,
            dataset_fingerprint=DATASET_FINGERPRINT,
            quality_assessment=quality,
            source=source.model_copy(update={"transformation_references": (wrong_reference,)}),
            evaluated_at=EVALUATED_AT,
        )


def test_metric_source_record_references_reject_raw_ids_and_unapproved_policy():
    rows = (
        (1, Decimal("2"), Decimal("10"), "paid", "north", datetime(2026, 1, 2, 0, 0, tzinfo=UTC)),
    )
    _, _, _, _, _, evidence = _metric_fixture(rows)
    with pytest.raises(ValueError, match="opaque HMAC-SHA256"):
        MetricSourceData(
            source_relation=RELATION,
            evidence=evidence,
            source_record_refs_permitted=True,
            source_record_ref_hmacs=("customer-1",),
        )
    with pytest.raises(ValueError, match="forbidden by the supplied policy"):
        MetricSourceData(
            source_relation=RELATION,
            evidence=evidence,
            source_record_ref_hmacs=("hmac-sha256:" + "a" * 64,),
        )


def test_metric_requires_the_exact_quality_assessed_evidence_and_passing_rules():
    rows = (
        (1, Decimal("2"), Decimal("10"), "paid", "north", datetime(2026, 1, 2, 0, 0, tzinfo=UTC)),
    )
    definition, model, snapshot, quality_source, quality_rules, evidence = _metric_fixture(rows)
    different_evidence = evidence.model_copy(update={"evidence_id": "different-evidence"})
    different_source = quality_source.model_copy(update={
        "relations": (QualityRelationData(relation=RELATION, evidence=different_evidence),),
    })
    mismatched_quality = _quality_assessment(different_source, quality_rules)

    with pytest.raises(MetricEvaluationError, match="does not match the quality-assessed evidence"):
        evaluate_metric(
            definition,
            semantic_model=model,
            snapshot=snapshot,
            dataset_fingerprint=DATASET_FINGERPRINT,
            quality_assessment=mismatched_quality,
            source=MetricSourceData(source_relation=RELATION, evidence=evidence),
            evaluated_at=EVALUATED_AT,
        )

    failing_rows = (
        (None, Decimal("2"), Decimal("10"), "paid", "north", datetime(2026, 1, 2, 0, 0, tzinfo=UTC)),
    )
    _, failing_model, failing_snapshot, failing_source, failing_rules, failing_evidence = _metric_fixture(
        failing_rows
    )
    failing_quality = _quality_assessment(failing_source, failing_rules)
    assert failing_quality.status is QualityStatus.FAIL
    with pytest.raises(MetricEvaluationError, match="quality assessment is incomplete or failing"):
        evaluate_metric(
            definition,
            semantic_model=failing_model,
            snapshot=failing_snapshot,
            dataset_fingerprint=DATASET_FINGERPRINT,
            quality_assessment=failing_quality,
            source=MetricSourceData(source_relation=RELATION, evidence=failing_evidence),
            evaluated_at=EVALUATED_AT,
        )


def test_metric_null_and_zero_policies_are_explicit():
    formula = MetricBinary(
        operator=MetricBinaryOperator.DIVIDE,
        left=MetricAggregate(
            function=MetricAggregateFunction.SUM,
            operand=MetricFieldRef(attribute_id="order.unit_price"),
        ),
        right=MetricAggregate(
            function=MetricAggregateFunction.SUM,
            operand=MetricFieldRef(attribute_id="order.quantity"),
        ),
    )
    zero_rows = (
        (1, Decimal("0"), Decimal("10"), "paid", "north", datetime(2026, 1, 2, 0, 0, tzinfo=UTC)),
    )
    zero_definition, zero_model, zero_snapshot, zero_source, zero_rules, zero_evidence = _metric_fixture(
        zero_rows,
        formula=formula,
        dimensions=(),
        time_dimension_id=None,
        calendar=MetricCalendar.RAW,
        timezone=None,
        zero_handling=MetricZeroHandling.ZERO,
        unit="currency_per_unit",
    )
    zero_quality = _quality_assessment(zero_source, zero_rules)
    zero_result = evaluate_metric(
        zero_definition,
        semantic_model=zero_model,
        snapshot=zero_snapshot,
        dataset_fingerprint=DATASET_FINGERPRINT,
        quality_assessment=zero_quality,
        source=MetricSourceData(source_relation=RELATION, evidence=zero_evidence),
        evaluated_at=EVALUATED_AT,
    )
    assert zero_result.rows[0].value == Decimal("0")

    null_rows = (
        (2, Decimal("1"), None, "paid", "north", datetime(2026, 1, 2, 0, 0, tzinfo=UTC)),
    )
    null_definition, null_model, null_snapshot, null_source, null_rules, null_evidence = _metric_fixture(
        null_rows,
        formula=formula,
        dimensions=(),
        time_dimension_id=None,
        calendar=MetricCalendar.RAW,
        timezone=None,
        null_handling=MetricNullHandling.PROPAGATE,
        unit="currency_per_unit",
    )
    null_quality = _quality_assessment(null_source, null_rules)
    null_result = evaluate_metric(
        null_definition,
        semantic_model=null_model,
        snapshot=null_snapshot,
        dataset_fingerprint=DATASET_FINGERPRINT,
        quality_assessment=null_quality,
        source=MetricSourceData(source_relation=RELATION, evidence=null_evidence),
        evaluated_at=EVALUATED_AT,
    )
    assert null_result.rows[0].value is None


def test_metric_version_resolution_honors_effective_and_deprecation_windows():
    rows = (
        (1, Decimal("1"), Decimal("5"), "paid", "north", datetime(2026, 1, 2, 0, 0, tzinfo=UTC)),
    )
    definition, model, _, _, _, _ = _metric_fixture(
        rows,
        compatibility=MetricCompatibility.DEPRECATED,
        deprecated_at=datetime(2026, 1, 2, tzinfo=UTC),
        deprecation_message="Use sales.gross-revenue@1.1.0.",
    )

    assert model.resolve_metric_definition(
        definition.metric_id,
        definition.version,
        evaluated_at=datetime(2026, 1, 1, 12, tzinfo=UTC),
    ) == definition
    assert model.resolve_metric_definition(
        definition.metric_id,
        definition.version,
        evaluated_at=EVALUATED_AT,
    ) is None


def test_approved_metric_definitions_require_approved_source_mappings():
    rows = (
        (1, Decimal("1"), Decimal("5"), "paid", "north", datetime(2026, 1, 2, 0, 0, tzinfo=UTC)),
    )
    definition, model, _, _, _, _ = _metric_fixture(rows)
    changed = [
        item.model_copy(update={"status": MappingStatus.UNRESOLVED})
        if item.mapping_id == "mapping.orders.unit-price"
        else item
        for item in model.attribute_mappings
    ]
    with pytest.raises(ValueError, match="approved metrics require approved canonical attributes and mappings"):
        SemanticModel(
            model_id=model.model_id,
            version=model.version,
            schema_fingerprint=model.schema_fingerprint,
            source_system_id=model.source_system_id,
            dataset_fingerprint=model.dataset_fingerprint,
            entities=model.entities,
            entity_mappings=model.entity_mappings,
            attribute_mappings=tuple(changed),
            metric_definitions=(definition,),
        )


def test_metric_formula_is_typed_and_calendar_contract_is_explicit():
    rows = (
        (1, Decimal("1"), Decimal("5"), "paid", "north", datetime(2026, 1, 2, 0, 0, tzinfo=UTC)),
    )
    definition, _, _, _, _, _ = _metric_fixture(rows)
    payload = definition.model_dump(mode="python")
    payload["formula"] = "SUM(unit_price)"
    with pytest.raises(ValueError):
        MetricDefinition.model_validate(payload)

    calendar_payload = definition.model_dump(mode="python")
    calendar_payload["time_dimension_id"] = None
    calendar_payload["timezone"] = None
    with pytest.raises(ValueError, match="calendar bucketing requires a time dimension and timezone"):
        MetricDefinition.model_validate(calendar_payload)


def test_metric_rejects_tampered_evidence_rows_even_when_quality_binding_is_unchanged():
    rows = (
        (1, Decimal("2"), Decimal("10"), "paid", "north", datetime(2026, 1, 2, 0, 0, tzinfo=UTC)),
    )
    definition, model, snapshot, quality_source, quality_rules, evidence = _metric_fixture(rows)
    quality = _quality_assessment(quality_source, quality_rules)
    changed_row = (
        evidence.rows[0][0],
        evidence.rows[0][1],
        Decimal("999"),
        *evidence.rows[0][3:],
    )
    tampered_evidence = evidence.model_copy(update={"rows": (changed_row,)})

    with pytest.raises(MetricEvaluationError, match="digest does not match"):
        evaluate_metric(
            definition,
            semantic_model=model,
            snapshot=snapshot,
            dataset_fingerprint=DATASET_FINGERPRINT,
            quality_assessment=quality,
            source=MetricSourceData(source_relation=RELATION, evidence=tampered_evidence),
            evaluated_at=EVALUATED_AT,
        )


def test_metric_requires_exact_reference_for_source_mapping_transformations():
    rows = (
        (1, Decimal("2"), Decimal("10"), "paid", "north", datetime(2026, 1, 2, 0, 0, tzinfo=UTC)),
    )
    definition, model, snapshot, quality_source, quality_rules, evidence = _metric_fixture(rows)
    transformed_mapping = model.attribute_mappings[0].model_copy(
        update={"transformation": "normalize-quantity", "transformation_version": "1.0.0"}
    )
    transformed_model = model.model_copy(
        update={"attribute_mappings": (transformed_mapping, *model.attribute_mappings[1:])}
    )
    transformed_evidence = evidence.model_copy(
        update={"semantic_fingerprint": transformed_model.fingerprint}
    )
    transformed_source = quality_source.model_copy(
        update={
            "semantic_fingerprint": transformed_model.fingerprint,
            "relations": (QualityRelationData(relation=RELATION, evidence=transformed_evidence),),
        }
    )
    quality = _quality_assessment(transformed_source, quality_rules)

    with pytest.raises(MetricEvaluationError, match="transformation reference is missing or mismatched"):
        evaluate_metric(
            definition,
            semantic_model=transformed_model,
            snapshot=snapshot,
            dataset_fingerprint=DATASET_FINGERPRINT,
            quality_assessment=quality,
            source=MetricSourceData(source_relation=RELATION, evidence=transformed_evidence),
            evaluated_at=EVALUATED_AT,
        )

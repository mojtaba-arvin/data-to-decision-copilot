from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from d2d.connectors.base import ColumnInfo, SchemaSnapshot, TableInfo, TableSchema
from d2d.core.canonical_mapping import (
    AttributeMapping,
    CanonicalDataType,
    CanonicalMappingDocument,
    CanonicalRelationship,
    EntityKeyRole,
    EntityMapping,
    MappingCardinality,
    MappingStatus,
    ReferentialIntegrityExpectation,
    TimeRole,
)


def schema_snapshot(*, orders_customer_nullable: bool = False) -> SchemaSnapshot:
    return SchemaSnapshot(
        tables=(
            TableSchema(
                table=TableInfo(
                    catalog="demo",
                    schema="main",
                    name="customers",
                    table_type="BASE TABLE",
                ),
                columns=(
                    ColumnInfo("customer_id", "BIGINT", False, 1),
                    ColumnInfo("name", "VARCHAR", True, 2),
                    ColumnInfo("region", "VARCHAR", True, 3),
                    ColumnInfo("created_at", "TIMESTAMP", True, 4),
                ),
            ),
            TableSchema(
                table=TableInfo(
                    catalog="demo",
                    schema="main",
                    name="orders",
                    table_type="BASE TABLE",
                ),
                columns=(
                    ColumnInfo("order_id", "BIGINT", False, 1),
                    ColumnInfo("customer_id", "BIGINT", orders_customer_nullable, 2),
                    ColumnInfo("amount", "DECIMAL", True, 3),
                    ColumnInfo("created_at", "TIMESTAMP WITH TIME ZONE", False, 4),
                    ColumnInfo("ingested_at", "TIMESTAMP WITH TIME ZONE", False, 5),
                ),
            ),
        ),
        fingerprint="a" * 64,
    )


def mapping_document(
    *,
    dataset_fingerprint: str = "b" * 64,
    schema_fingerprint: str = "a" * 64,
    attribute_status: MappingStatus = MappingStatus.APPROVED,
) -> CanonicalMappingDocument:
    return CanonicalMappingDocument(
        mapping_id="retail-v1",
        version="1.0.0",
        source_system_id="erp.primary",
        dataset_id="sales-snapshot-2026-12",
        dataset_fingerprint=dataset_fingerprint,
        schema_fingerprint=schema_fingerprint,
        entities=(
            EntityMapping(
                source_relation="main.customers",
                source_key="customer_id",
                source_key_type="BIGINT",
                canonical_entity="customer",
                canonical_key="id",
                canonical_key_type=CanonicalDataType.INTEGER,
                source_grain="one row per customer",
                canonical_grain="one row per customer",
                confidence=0.99,
                status=MappingStatus.APPROVED,
            ),
            EntityMapping(
                source_relation="main.orders",
                source_key="order_id",
                source_key_type="BIGINT",
                canonical_entity="order",
                canonical_key="id",
                canonical_key_type=CanonicalDataType.INTEGER,
                source_grain="one row per order",
                canonical_grain="one row per order",
                confidence=0.99,
                status=MappingStatus.APPROVED,
            ),
            EntityMapping(
                source_relation="main.orders",
                source_key="customer_id",
                source_key_type="BIGINT",
                source_key_role=EntityKeyRole.FOREIGN,
                canonical_entity="order",
                canonical_key="customer_id",
                canonical_key_type=CanonicalDataType.INTEGER,
                source_grain="one row per order",
                canonical_grain="one row per order",
                source_key_role=EntityKeyRole.FOREIGN,
                confidence=0.99,
                status=MappingStatus.APPROVED,
            ),
        ),
        attributes=(
            AttributeMapping(
                source_relation="main.customers",
                source_field="name",
                canonical_entity="customer",
                canonical_attribute="display_name",
                source_type="VARCHAR",
                canonical_type="string",
                null_semantics="unknown",
                grain="one row per customer",
                transformation_version="varchar-to-string-v1",
                confidence=1.0,
                status=attribute_status,
            ),
        ),
        relationships=(
            CanonicalRelationship(
                relationship_id="order-customer",
                left_entity="order",
                left_key="customer_id",
                right_entity="customer",
                right_key="id",
                cardinality=MappingCardinality.MANY_TO_ONE,
                referential_integrity=ReferentialIntegrityExpectation.REQUIRED,
            ),
        ),
    )


def test_mapping_is_deterministic_and_bound_to_exact_dataset_and_schema() -> None:
    first = mapping_document()
    second = mapping_document()
    first.validate_against(schema_snapshot(), dataset_fingerprint="b" * 64)

    assert first.fingerprint == second.fingerprint
    with pytest.raises(ValueError, match="dataset fingerprint"):
        first.validate_against(schema_snapshot(), dataset_fingerprint="c" * 64)
    with pytest.raises(ValueError, match="schema fingerprint"):
        mapping_document(schema_fingerprint="d" * 64).validate_against(
            schema_snapshot(), dataset_fingerprint="b" * 64
        )


def test_approved_attribute_resolves_and_unresolved_attribute_abstains() -> None:
    approved = mapping_document()
    unresolved = mapping_document(attribute_status=MappingStatus.UNRESOLVED)

    assert approved.resolve_attribute("main.customers", "name") is not None
    assert unresolved.resolve_attribute("main.customers", "name") is None
    with pytest.raises(ValueError, match="unresolved canonical field"):
        unresolved.require_resolved_attributes([("main.customers", "name")])


def test_duplicate_approved_source_fields_are_rejected_as_ambiguous() -> None:
    item = mapping_document().attributes[0]
    with pytest.raises(ValidationError, match="ambiguous source fields"):
        CanonicalMappingDocument(
            mapping_id="retail-v1",
            version="1.0.0",
            source_system_id="erp.primary",
            dataset_id="sales",
            dataset_fingerprint="b" * 64,
            schema_fingerprint="a" * 64,
            attributes=(item, item),
        )


def test_unknown_source_fields_and_unapproved_relationship_keys_fail_closed() -> None:
    document = mapping_document()
    invalid = document.model_copy(
        update={
            "attributes": (
                document.attributes[0].model_copy(update={"source_field": "missing_field"}),
            )
        }
    )
    with pytest.raises(ValueError, match="unknown or ambiguous source field"):
        invalid.validate_against(schema_snapshot(), dataset_fingerprint="b" * 64)

    invalid_relationship = document.model_copy(
        update={
            "relationships": (
                document.relationships[0].model_copy(update={"right_key": "unknown"}),
            )
        }
    )
    with pytest.raises(ValueError, match="unknown right canonical key"):
        invalid_relationship.validate_against(
            schema_snapshot(), dataset_fingerprint="b" * 64
        )


def test_approved_attributes_require_approved_entity_mapping() -> None:
    document = mapping_document()
    invalid = document.model_copy(
        update={
            "entities": (
                document.entities[0].model_copy(update={"status": MappingStatus.UNRESOLVED}),
                document.entities[1],
            )
        }
    )
    with pytest.raises(ValueError, match="no approved canonical entity key"):
        invalid.validate_against(schema_snapshot(), dataset_fingerprint="b" * 64)


def test_unit_and_currency_mismatches_require_explicit_transformations() -> None:
    with pytest.raises(ValidationError, match="currency mismatch|currency"):
        AttributeMapping(
            source_relation="main.orders",
            source_field="amount",
            canonical_entity="order",
            canonical_attribute="amount",
            source_type="DECIMAL",
            canonical_type=CanonicalDataType.DECIMAL,
            source_currency="USD",
            canonical_currency="EUR",
            null_semantics="unknown",
            grain="one row per order",
            transformation_version="identity-v1",
            confidence=1.0,
            status=MappingStatus.APPROVED,
        )
    with pytest.raises(ValidationError, match="unit mismatch|unit"):
        AttributeMapping(
            source_relation="main.orders",
            source_field="weight",
            canonical_entity="order",
            canonical_attribute="weight",
            source_type="DECIMAL",
            canonical_type=CanonicalDataType.DECIMAL,
            source_unit="kg",
            canonical_unit="lb",
            null_semantics="unknown",
            grain="one row per order",
            transformation_version="identity-v1",
            confidence=1.0,
            status=MappingStatus.APPROVED,
        )


def test_mapping_confidence_is_bounded() -> None:
    with pytest.raises(ValidationError):
        AttributeMapping(
            source_relation="main.orders",
            source_field="amount",
            canonical_entity="order",
            canonical_attribute="amount",
            source_type="DECIMAL",
            canonical_type=CanonicalDataType.DECIMAL,
            null_semantics="unknown",
            grain="one row per order",
            transformation_version="identity-v1",
            confidence=1.2,
        )


def test_timestamp_mapping_normalizes_to_canonical_timezone() -> None:
    document = mapping_document()
    timestamp = AttributeMapping(
        source_relation="main.orders",
        source_field="created_at",
        canonical_entity="order",
        canonical_attribute="occurred_at",
        source_type="TIMESTAMP WITH TIME ZONE",
        canonical_type=CanonicalDataType.TIMESTAMP,
        source_timezone="America/New_York",
        canonical_timezone="UTC",
        source_time_role=TimeRole.EVENT_TIME,
        canonical_time_role=TimeRole.EVENT_TIME,
        null_semantics="unknown",
        grain="one row per order",
        transformation_version="timezone-normalization-v1",
        confidence=1.0,
        status=MappingStatus.APPROVED,
    )
    document = document.model_copy(
        update={"attributes": (*document.attributes, timestamp)}
    )
    normalized = document.normalize_timestamp(
        "main.orders",
        "created_at",
        datetime(2026, 1, 15, 12, 0, tzinfo=ZoneInfo("America/New_York")),
        snapshot=schema_snapshot(),
        dataset_fingerprint="b" * 64,
    )
    assert normalized == datetime(2026, 1, 15, 17, 0, tzinfo=timezone.utc)


def test_ingestion_time_cannot_be_mapped_as_event_time() -> None:
    with pytest.raises(ValidationError, match="not interchangeable"):
        AttributeMapping(
            source_relation="main.orders",
            source_field="created_at",
            canonical_entity="order",
            canonical_attribute="event_at",
            source_type="TIMESTAMP WITH TIME ZONE",
            canonical_type=CanonicalDataType.TIMESTAMP,
            source_timezone="UTC",
            canonical_timezone="UTC",
            source_time_role=TimeRole.INGESTION_TIME,
            canonical_time_role=TimeRole.EVENT_TIME,
            null_semantics="unknown",
            grain="one row per order",
            transformation_version="role-conversion-v1",
            confidence=1.0,
            status=MappingStatus.APPROVED,
        )


def test_unresolved_ambiguous_source_fields_abstain() -> None:
    document = mapping_document(attribute_status=MappingStatus.UNRESOLVED)
    alternate = document.attributes[0].model_copy(
        update={"canonical_attribute": "display_name_alternate"}
    )
    ambiguous = document.model_copy(update={"attributes": (document.attributes[0], alternate)})
    assert ambiguous.resolve_attribute("MAIN.CUSTOMERS", "NAME") is None
    with pytest.raises(ValueError, match="unresolved canonical field"):
        ambiguous.require_resolved_attributes([("main.customers", "name")])


def test_time_roles_and_timezone_conversion_are_explicit() -> None:
    document = mapping_document()
    timestamp_mapping = AttributeMapping(
        source_relation="main.orders",
        source_field="created_at",
        canonical_entity="order",
        canonical_attribute="occurred_at",
        source_type="TIMESTAMP WITH TIME ZONE",
        canonical_type=CanonicalDataType.TIMESTAMP,
        source_timezone="Europe/Amsterdam",
        canonical_timezone="UTC",
        source_time_role=TimeRole.EVENT_TIME,
        canonical_time_role=TimeRole.EVENT_TIME,
        null_semantics="unknown",
        grain="one row per order",
        transformation_version="timezone-normalize-v1",
        confidence=0.99,
        status=MappingStatus.APPROVED,
    )
    mapped = document.model_copy(update={"attributes": (timestamp_mapping,)})
    snapshot = schema_snapshot()
    mapped.validate_against(snapshot, dataset_fingerprint="b" * 64)

    source_time = datetime(2026, 1, 15, 12, 0, tzinfo=ZoneInfo("Europe/Amsterdam"))
    normalized = mapped.normalize_timestamp(
        "main.orders",
        "created_at",
        source_time,
        snapshot=snapshot,
        dataset_fingerprint="b" * 64,
    )
    assert normalized == datetime(2026, 1, 15, 11, 0, tzinfo=timezone.utc)

    with pytest.raises(ValueError, match="dataset fingerprint"):
        mapped.normalize_timestamp(
            "main.orders",
            "created_at",
            source_time,
            snapshot=snapshot,
            dataset_fingerprint="c" * 64,
        )
    with pytest.raises(ValueError, match="offset does not match"):
        mapped.normalize_timestamp(
            "main.orders",
            "created_at",
            datetime(2026, 1, 15, 12, 0, tzinfo=timezone.utc),
            snapshot=snapshot,
            dataset_fingerprint="b" * 64,
        )


def test_event_time_and_ingestion_time_are_not_interchangeable() -> None:
    with pytest.raises(ValidationError, match="not interchangeable"):
        AttributeMapping(
            source_relation="main.orders",
            source_field="created_at",
            canonical_entity="order",
            canonical_attribute="received_at",
            source_type="TIMESTAMP WITH TIME ZONE",
            canonical_type=CanonicalDataType.TIMESTAMP,
            source_timezone="Europe/Amsterdam",
            canonical_timezone="UTC",
            source_time_role=TimeRole.EVENT_TIME,
            canonical_time_role=TimeRole.INGESTION_TIME,
            null_semantics="unknown",
            grain="one row per order",
            transformation_version="timezone-normalize-v1",
            confidence=0.99,
            status=MappingStatus.APPROVED,
        )


def test_grain_mismatch_requires_a_versioned_transformation() -> None:
    with pytest.raises(ValidationError, match="grain mismatch"):
        AttributeMapping(
            source_relation="main.orders",
            source_field="amount",
            canonical_entity="order",
            canonical_attribute="amount",
            source_type="DECIMAL",
            canonical_type=CanonicalDataType.DECIMAL,
            null_semantics="unknown",
            grain="one row per order",
            source_grain="one row per order line",
            canonical_grain="one row per order",
            transformation_version="identity-v1",
            confidence=0.99,
            status=MappingStatus.APPROVED,
        )
    AttributeMapping(
        source_relation="main.orders",
        source_field="amount",
        canonical_entity="order",
        canonical_attribute="amount",
        source_type="DECIMAL",
        canonical_type=CanonicalDataType.DECIMAL,
        null_semantics="unknown",
        grain="one row per order",
        source_grain="one row per order line",
        canonical_grain="one row per order",
        transformation_version="order-line-aggregation-v1",
        confidence=0.99,
        status=MappingStatus.APPROVED,
    )


def test_source_type_drift_is_rejected_for_entity_and_attribute_keys() -> None:
    document = mapping_document()
    entity = document.entities[0].model_copy(update={"source_key_type": "VARCHAR"})
    invalid_entity = document.model_copy(update={"entities": (entity, *document.entities[1:])})
    with pytest.raises(ValueError, match="source key type drifted"):
        invalid_entity.validate_against(schema_snapshot(), dataset_fingerprint="b" * 64)

    attribute = document.attributes[0].model_copy(update={"source_type": "DECIMAL"})
    invalid_attribute = document.model_copy(update={"attributes": (attribute,)})
    with pytest.raises(ValueError, match="source type drifted"):
        invalid_attribute.validate_against(schema_snapshot(), dataset_fingerprint="b" * 64)


def test_required_relationship_rejects_nullable_foreign_key() -> None:
    with pytest.raises(ValueError, match="required referential relationship uses nullable"):
        mapping_document().validate_against(
            schema_snapshot(orders_customer_nullable=True),
            dataset_fingerprint="b" * 64,
        )


def test_relationship_effective_period_requires_aware_ordered_timestamps() -> None:
    with pytest.raises(ValidationError, match="timezone-aware"):
        CanonicalRelationship(
            relationship_id="order-customer-period",
            left_entity="order",
            left_key="customer_id",
            right_entity="customer",
            right_key="id",
            cardinality=MappingCardinality.MANY_TO_ONE,
            effective_from=datetime(2026, 1, 1),
        )
    with pytest.raises(ValidationError, match="must precede"):
        CanonicalRelationship(
            relationship_id="order-customer-period",
            left_entity="order",
            left_key="customer_id",
            right_entity="customer",
            right_key="id",
            cardinality=MappingCardinality.MANY_TO_ONE,
            effective_from=datetime(2026, 2, 1, tzinfo=timezone.utc),
            effective_to=datetime(2026, 1, 1, tzinfo=timezone.utc),
        )


def test_approved_entity_mapping_requires_explicit_confidence() -> None:
    with pytest.raises(ValidationError, match="explicit confidence"):
        EntityMapping(
            source_relation="main.orders",
            source_key="order_id",
            source_key_type="BIGINT",
            canonical_entity="order",
            canonical_key="id",
            canonical_key_type=CanonicalDataType.INTEGER,
            source_grain="one row per order",
            canonical_grain="one row per order",
            status=MappingStatus.APPROVED,
        )

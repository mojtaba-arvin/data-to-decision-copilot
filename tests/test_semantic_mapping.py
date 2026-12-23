from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from d2d.connectors.base import ColumnInfo, SchemaSnapshot, TableInfo, TableSchema
from d2d.core.semantic_model import (
    CanonicalDataType,
    MappingStatus,
    NullBehavior,
    ReferentialIntegrityExpectation,
    RelationshipCardinality,
    SemanticAttribute,
    SemanticAttributeMapping,
    SemanticEntity,
    SemanticEntityMapping,
    SemanticMetric,
    SemanticModel,
    SemanticName,
    SemanticRelationship,
    TimeRole,
)


SCHEMA_FINGERPRINT = "a" * 64
DATASET_FINGERPRINT = "b" * 64


def _snapshot(
    *,
    fingerprint: str = SCHEMA_FINGERPRINT,
    customer_key_type: str = "INTEGER",
    customer_key_nullable: bool = True,
) -> SchemaSnapshot:
    return SchemaSnapshot(
        tables=(
            TableSchema(
                table=TableInfo(
                    catalog="warehouse", schema="main", name="orders", table_type="BASE TABLE",
                ),
                columns=(
                    ColumnInfo("order_id", "INTEGER", False, 1),
                    ColumnInfo("amount", "DECIMAL(12,2)", False, 2),
                    ColumnInfo("created_at", "TIMESTAMP WITH TIME ZONE", False, 3),
                    ColumnInfo("ingested_at", "TIMESTAMP WITH TIME ZONE", False, 4),
                    ColumnInfo("customer_id", customer_key_type, customer_key_nullable, 5),
                ),
            ),
            TableSchema(
                table=TableInfo(
                    catalog="warehouse", schema="main", name="customers", table_type="BASE TABLE",
                ),
                columns=(ColumnInfo("id", "INTEGER", False, 1),),
            ),
        ),
        fingerprint=fingerprint,
    )


def _entities() -> tuple[SemanticEntity, ...]:
    order = SemanticEntity(
        entity_id="sales.order",
        names=(SemanticName(locale="en", value="Order"),),
        description="One commercial order.",
        grain="one row per order",
        approved=True,
        attributes=(
            SemanticAttribute(
                attribute_id="order.id",
                names=(SemanticName(locale="en", value="Order ID"),),
                description="Stable order identifier.",
                data_type=CanonicalDataType.INTEGER,
                required=True,
                approved=True,
            ),
            SemanticAttribute(
                attribute_id="order.net_revenue",
                names=(SemanticName(locale="en", value="Net revenue"),),
                description="Revenue after returns.",
                data_type=CanonicalDataType.DECIMAL,
                synonyms=("revenue",),
                unit="currency",
                currency="USD",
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
                approved=True,
            ),
            SemanticAttribute(
                attribute_id="order.received_at",
                names=(SemanticName(locale="en", value="Ingestion time"),),
                description="Time the source record was ingested.",
                data_type=CanonicalDataType.TIMESTAMP,
                timezone="UTC",
                time_role=TimeRole.INGESTION_TIME,
                approved=True,
            ),
        ),
    )
    customer = SemanticEntity(
        entity_id="sales.customer",
        names=(SemanticName(locale="en", value="Customer"),),
        description="A customer identity.",
        grain="one row per customer",
        approved=True,
        attributes=(
            SemanticAttribute(
                attribute_id="customer.id",
                names=(SemanticName(locale="en", value="Customer ID"),),
                description="Stable customer identifier.",
                data_type=CanonicalDataType.INTEGER,
                required=True,
                approved=True,
            ),
        ),
    )
    return order, customer


def _entity_mappings() -> tuple[SemanticEntityMapping, ...]:
    return (
        SemanticEntityMapping(
            mapping_id="mapping.orders.identity",
            source_relation="main.orders",
            source_key="order_id",
            source_grain="one row per order",
            canonical_entity_id="sales.order",
            canonical_key="order.id",
            confidence=0.99,
            status=MappingStatus.APPROVED,
        ),
        SemanticEntityMapping(
            mapping_id="mapping.customers.identity",
            source_relation="main.customers",
            source_key="id",
            source_grain="one row per customer",
            canonical_entity_id="sales.customer",
            canonical_key="customer.id",
            confidence=0.99,
            status=MappingStatus.APPROVED,
        ),
    )


def _attribute_mappings() -> tuple[SemanticAttributeMapping, ...]:
    return (
        SemanticAttributeMapping(
            mapping_id="mapping.orders.amount",
            source_relation="main.orders",
            source_field="amount",
            source_type="DECIMAL(12,2)",
            source_unit="currency",
            source_currency="USD",
            source_null_behavior=NullBehavior.IGNORE,
            source_grain="one row per order",
            canonical_entity_id="sales.order",
            canonical_attribute_id="order.net_revenue",
            confidence=0.98,
            status=MappingStatus.APPROVED,
        ),
        SemanticAttributeMapping(
            mapping_id="mapping.orders.created-at",
            source_relation="main.orders",
            source_field="created_at",
            source_type="TIMESTAMP WITH TIME ZONE",
            source_timezone="Europe/Amsterdam",
            source_time_role=TimeRole.EVENT_TIME,
            source_grain="one row per order",
            canonical_entity_id="sales.order",
            canonical_attribute_id="order.occurred_at",
            confidence=0.95,
            status=MappingStatus.APPROVED,
            transformation="timezone.normalize",
            transformation_version="1.0.0",
        ),
        SemanticAttributeMapping(
            mapping_id="mapping.orders.ingested-at",
            source_relation="main.orders",
            source_field="ingested_at",
            source_type="TIMESTAMP WITH TIME ZONE",
            source_timezone="UTC",
            source_time_role=TimeRole.INGESTION_TIME,
            source_grain="one row per order",
            canonical_entity_id="sales.order",
            canonical_attribute_id="order.received_at",
            confidence=0.99,
            status=MappingStatus.APPROVED,
        ),
    )


def _relationship(
    *,
    expectation: ReferentialIntegrityExpectation = ReferentialIntegrityExpectation.OPTIONAL,
) -> SemanticRelationship:
    return SemanticRelationship(
        relationship_id="orders.customer",
        left_relation="main.orders",
        left_key="customer_id",
        right_relation="main.customers",
        right_key="id",
        cardinality=RelationshipCardinality.MANY_TO_ONE,
        referential_integrity=expectation,
        approved=True,
    )


def _model(
    *,
    attribute_mappings: tuple[SemanticAttributeMapping, ...] | None = None,
    entity_mappings: tuple[SemanticEntityMapping, ...] | None = None,
    relationships: tuple[SemanticRelationship, ...] | None = None,
    schema_fingerprint: str = SCHEMA_FINGERPRINT,
    required_mapping_ids: tuple[str, ...] = (
        "mapping.orders.identity",
        "mapping.orders.amount",
    ),
) -> SemanticModel:
    return SemanticModel(
        model_id="finance.core",
        version="1.0.0",
        schema_fingerprint=schema_fingerprint,
        source_system_id="erp.primary",
        dataset_fingerprint=DATASET_FINGERPRINT,
        entities=_entities(),
        entity_mappings=entity_mappings if entity_mappings is not None else _entity_mappings(),
        attribute_mappings=attribute_mappings if attribute_mappings is not None else _attribute_mappings(),
        relationships=relationships if relationships is not None else (_relationship(),),
        metrics=(
            SemanticMetric(
                metric_id="finance.net_revenue",
                names=(SemanticName(locale="en", value="Net revenue"),),
                description="Approved net revenue.",
                expression="SUM(orders.amount)",
                owner="finance",
                approved=True,
                required_mapping_ids=required_mapping_ids,
            ),
        ),
    )


def test_mapping_fingerprint_is_deterministic_and_versioned() -> None:
    first = _model()
    second = _model()
    assert first.fingerprint == second.fingerprint
    assert len(first.fingerprint) == 64
    assert first.fingerprint != first.model_copy(update={"version": "1.0.1"}).fingerprint


def test_mapping_replay_requires_exact_dataset_and_schema_fingerprints() -> None:
    model = _model()
    snapshot = _snapshot()
    assert model.is_compatible_with(snapshot, dataset_fingerprint=DATASET_FINGERPRINT)
    assert not model.is_compatible_with(snapshot, dataset_fingerprint="c" * 64)
    assert not model.is_compatible_with(snapshot)
    assert not model.is_compatible_with(_snapshot(fingerprint="c" * 64), dataset_fingerprint=DATASET_FINGERPRINT)
    with pytest.raises(ValueError, match="dataset fingerprint is required"):
        model.validate_against(snapshot)
    with pytest.raises(ValueError, match="dataset fingerprint is stale"):
        model.validate_against(snapshot, dataset_fingerprint="c" * 64)
    model.validate_against(snapshot, dataset_fingerprint=DATASET_FINGERPRINT)


def test_source_alias_resolves_to_one_explicit_canonical_attribute() -> None:
    model = _model()
    mapping = model.resolve_attribute("MAIN.ORDERS", "AMOUNT")
    assert mapping is not None
    assert mapping.canonical_entity_id == "sales.order"
    assert mapping.canonical_attribute_id == "order.net_revenue"
    assert model.resolve_metric(
        "Net revenue",
        locale="en",
        snapshot=_snapshot(),
        dataset_fingerprint=DATASET_FINGERPRINT,
    ) == model.metrics[0]


def test_ambiguous_source_field_stays_unresolved_and_blocks_dependent_metric() -> None:
    mappings = list(_attribute_mappings())
    mappings[0] = mappings[0].model_copy(update={"status": MappingStatus.UNRESOLVED})
    mappings.append(
        SemanticAttributeMapping(
            mapping_id="mapping.orders.amount-alternate",
            source_relation="main.orders",
            source_field="amount",
            source_type="DECIMAL(12,2)",
            source_unit="currency",
            source_currency="USD",
            source_null_behavior=NullBehavior.IGNORE,
            source_grain="one row per order",
            canonical_entity_id="sales.order",
            canonical_attribute_id="order.id",
            confidence=0.25,
            status=MappingStatus.UNRESOLVED,
        )
    )
    model = _model(attribute_mappings=tuple(mappings))
    assert model.resolve_attribute("main.orders", "amount") is None
    assert model.resolve_metric(
        "Net revenue",
        locale="en",
        snapshot=_snapshot(),
        dataset_fingerprint=DATASET_FINGERPRINT,
    ) is None


def test_conflicting_approved_entity_key_mappings_are_rejected() -> None:
    mappings = list(_entity_mappings())
    mappings.append(
        mappings[0].model_copy(
            update={
                "mapping_id": "mapping.orders.identity-conflict",
                "canonical_entity_id": "sales.customer",
                "canonical_key": "customer.id",
            }
        )
    )
    with pytest.raises(ValueError, match="ambiguous source entity keys"):
        _model(entity_mappings=tuple(mappings))


def test_conflicting_approved_mappings_for_one_source_field_are_rejected() -> None:
    mappings = list(_attribute_mappings())
    mappings.append(
        mappings[0].model_copy(
            update={
                "mapping_id": "mapping.orders.amount-conflict",
                "canonical_attribute_id": "order.id",
            }
        )
    )
    with pytest.raises(ValueError, match="ambiguous source fields"):
        _model(attribute_mappings=tuple(mappings))


def test_unit_and_currency_mismatch_requires_explicit_versioned_transformation() -> None:
    mappings = list(_attribute_mappings())
    mappings[0] = mappings[0].model_copy(update={"source_currency": "EUR"})
    with pytest.raises(ValueError, match="versioned transformation"):
        _model(attribute_mappings=tuple(mappings)).validate_against(
            _snapshot(), dataset_fingerprint=DATASET_FINGERPRINT,
        )

    mappings[0] = mappings[0].model_copy(
        update={
            "source_currency": "EUR",
            "transformation": "currency.convert",
            "transformation_version": "1.0.0",
        }
    )
    _model(attribute_mappings=tuple(mappings)).validate_against(
        _snapshot(), dataset_fingerprint=DATASET_FINGERPRINT,
    )



def test_unit_mismatch_requires_explicit_versioned_transformation() -> None:
    mappings = list(_attribute_mappings())
    mappings[0] = mappings[0].model_copy(update={"source_unit": "thousands_of_USD"})
    with pytest.raises(ValueError, match="versioned transformation"):
        _model(attribute_mappings=tuple(mappings)).validate_against(
            _snapshot(), dataset_fingerprint=DATASET_FINGERPRINT,
        )

    mappings[0] = mappings[0].model_copy(
        update={
            "source_unit": "thousands_of_USD",
            "transformation": "unit.scale",
            "transformation_version": "1.0.0",
        }
    )
    _model(attribute_mappings=tuple(mappings)).validate_against(
        _snapshot(), dataset_fingerprint=DATASET_FINGERPRINT,
    )


def test_unknown_source_unit_cannot_be_inferred() -> None:
    mappings = list(_attribute_mappings())
    mappings[0] = mappings[0].model_copy(update={"source_unit": None})
    with pytest.raises(ValueError, match="cannot infer an unknown source unit"):
        _model(attribute_mappings=tuple(mappings)).validate_against(
            _snapshot(), dataset_fingerprint=DATASET_FINGERPRINT,
        )

def test_unknown_source_currency_cannot_be_inferred() -> None:
    mappings = list(_attribute_mappings())
    mappings[0] = mappings[0].model_copy(update={"source_currency": None})
    with pytest.raises(ValueError, match="cannot infer an unknown source currency"):
        _model(attribute_mappings=tuple(mappings)).validate_against(
            _snapshot(), dataset_fingerprint=DATASET_FINGERPRINT,
        )


def test_timezone_conversion_preserves_instant_and_time_role() -> None:
    model = _model()
    source_time = datetime(2026, 1, 15, 12, 0, tzinfo=ZoneInfo("Europe/Amsterdam"))
    normalized = model.normalize_timestamp(
        "main.orders", "created_at", source_time,
        snapshot=_snapshot(), dataset_fingerprint=DATASET_FINGERPRINT,
    )
    assert normalized == datetime(2026, 1, 15, 11, 0, tzinfo=timezone.utc)
    assert normalized.tzinfo == timezone.utc


def test_timezone_conversion_requires_explicit_transformation_version() -> None:
    mappings = list(_attribute_mappings())
    mappings[1] = mappings[1].model_copy(
        update={"transformation": None, "transformation_version": None}
    )
    with pytest.raises(ValueError, match="versioned transformation"):
        _model(attribute_mappings=tuple(mappings)).validate_against(
            _snapshot(), dataset_fingerprint=DATASET_FINGERPRINT,
        )


def test_event_time_and_ingestion_time_are_not_interchangeable() -> None:
    mappings = list(_attribute_mappings())
    mappings[1] = mappings[1].model_copy(
        update={
            "canonical_attribute_id": "order.received_at",
            "transformation": "timestamp.convert",
            "transformation_version": "1.0.0",
        }
    )
    with pytest.raises(ValueError, match="not interchangeable"):
        _model(attribute_mappings=tuple(mappings)).validate_against(
            _snapshot(), dataset_fingerprint=DATASET_FINGERPRINT,
        )


def test_unknown_fields_and_source_type_drift_are_rejected() -> None:
    mappings = list(_attribute_mappings())
    mappings[0] = mappings[0].model_copy(update={"source_field": "missing_amount"})
    with pytest.raises(ValueError, match="unknown source field"):
        _model(attribute_mappings=tuple(mappings)).validate_against(
            _snapshot(), dataset_fingerprint=DATASET_FINGERPRINT,
        )

    mappings = list(_attribute_mappings())
    mappings[0] = mappings[0].model_copy(update={"source_type": "VARCHAR"})
    with pytest.raises(ValueError, match="source type drifted"):
        _model(attribute_mappings=tuple(mappings)).validate_against(
            _snapshot(), dataset_fingerprint=DATASET_FINGERPRINT,
        )



def test_entity_grain_mismatch_requires_versioned_transformation() -> None:
    mappings = list(_entity_mappings())
    mappings[0] = mappings[0].model_copy(update={"source_grain": "one row per order line"})
    with pytest.raises(ValueError, match="entity grain mismatch"):
        _model(entity_mappings=tuple(mappings)).validate_against(
            _snapshot(), dataset_fingerprint=DATASET_FINGERPRINT,
        )

    mappings[0] = mappings[0].model_copy(
        update={
            "transformation": "entity.aggregate",
            "transformation_version": "1.0.0",
        }
    )
    _model(entity_mappings=tuple(mappings)).validate_against(
        _snapshot(), dataset_fingerprint=DATASET_FINGERPRINT,
    )


def test_attribute_grain_mismatch_requires_versioned_transformation() -> None:
    mappings = list(_attribute_mappings())
    mappings[0] = mappings[0].model_copy(update={"source_grain": "one row per order line"})
    with pytest.raises(ValueError, match="versioned transformation"):
        _model(attribute_mappings=tuple(mappings)).validate_against(
            _snapshot(), dataset_fingerprint=DATASET_FINGERPRINT,
        )

    mappings[0] = mappings[0].model_copy(
        update={
            "transformation": "grain.aggregate",
            "transformation_version": "1.0.0",
        }
    )
    _model(attribute_mappings=tuple(mappings)).validate_against(
        _snapshot(), dataset_fingerprint=DATASET_FINGERPRINT,
    )

def test_required_referential_integrity_rejects_nullable_keys() -> None:
    model = _model(relationships=(_relationship(expectation=ReferentialIntegrityExpectation.REQUIRED),))
    with pytest.raises(ValueError, match="nullable keys"):
        model.validate_against(_snapshot(), dataset_fingerprint=DATASET_FINGERPRINT)


def test_relationship_key_types_must_be_compatible() -> None:
    model = _model(schema_fingerprint="c" * 64)
    with pytest.raises(ValueError, match="key types are incompatible"):
        model.validate_against(
            _snapshot(fingerprint="c" * 64, customer_key_type="VARCHAR"),
            dataset_fingerprint=DATASET_FINGERPRINT,
        )


def test_approved_entity_and_attribute_mappings_require_approved_targets() -> None:
    entities = list(_entities())
    entities[0] = entities[0].model_copy(update={"approved": False})
    model = SemanticModel(
        model_id="finance.core",
        version="1.0.0",
        schema_fingerprint=SCHEMA_FINGERPRINT,
        source_system_id="erp.primary",
        dataset_fingerprint=DATASET_FINGERPRINT,
        entities=tuple(entities),
        entity_mappings=_entity_mappings(),
        attribute_mappings=_attribute_mappings(),
    )
    with pytest.raises(ValueError, match="approved canonical entity"):
        model.validate_against(_snapshot(), dataset_fingerprint=DATASET_FINGERPRINT)


def test_timezones_must_be_valid_iana_names_and_relationship_periods_ordered() -> None:
    with pytest.raises(ValueError, match="valid IANA timezone"):
        SemanticAttribute(
            attribute_id="order.event",
            names=(SemanticName(locale="en", value="Event"),),
            description="Event time.",
            data_type=CanonicalDataType.TIMESTAMP,
            timezone="Not/AZone",
            time_role=TimeRole.EVENT_TIME,
        )
    with pytest.raises(ValueError, match="timezone-aware"):
        SemanticRelationship(
            relationship_id="orders.customer",
            left_relation="main.orders",
            left_key="customer_id",
            right_relation="main.customers",
            right_key="id",
            cardinality=RelationshipCardinality.MANY_TO_ONE,
            effective_from=datetime(2026, 1, 1),
        )
    with pytest.raises(ValueError, match="must precede"):
        SemanticRelationship(
            relationship_id="orders.customer",
            left_relation="main.orders",
            left_key="customer_id",
            right_relation="main.customers",
            right_key="id",
            cardinality=RelationshipCardinality.MANY_TO_ONE,
            effective_from=datetime(2026, 2, 1, tzinfo=timezone.utc),
            effective_to=datetime(2026, 1, 1, tzinfo=timezone.utc),
        )


def test_canonical_attribute_name_resolution_is_locale_aware_and_unambiguous() -> None:
    model = _model()
    resolved = model.resolve_canonical_attribute("revenue")
    assert resolved is not None
    entity, attribute = resolved
    assert entity.entity_id == "sales.order"
    assert attribute.attribute_id == "order.net_revenue"
    localized = model.resolve_canonical_attribute("Net revenue", locale="en")
    assert localized is not None
    assert localized[0].entity_id == "sales.order"
    assert localized[1].attribute_id == "order.net_revenue"
    assert model.resolve_canonical_attribute("Net revenue", locale="fr") is None

    duplicate = SemanticEntity(
        entity_id="sales.other",
        names=(SemanticName(locale="en", value="Other entity"),),
        description="A second entity with an intentionally ambiguous revenue attribute.",
        grain="one row per other entity",
        approved=True,
        attributes=(
            SemanticAttribute(
                attribute_id="other.revenue",
                names=(SemanticName(locale="en", value="Other revenue"),),
                description="Another revenue definition.",
                data_type=CanonicalDataType.DECIMAL,
                synonyms=("revenue",),
                approved=True,
            ),
        ),
    )
    ambiguous = model.model_copy(update={"entities": (*model.entities, duplicate)})
    assert ambiguous.resolve_canonical_attribute("revenue") is None


def test_metric_dependencies_must_include_the_source_entity_mapping() -> None:
    with pytest.raises(ValueError, match="source entity mapping"):
        _model(required_mapping_ids=("mapping.orders.amount",))


def test_entity_mapping_resolution_fails_closed_when_ambiguous() -> None:
    model = _model()
    resolved = model.resolve_entity_mapping("main.orders", "sales.order")
    assert resolved is not None
    assert resolved.mapping_id == "mapping.orders.identity"

    duplicate = model.entity_mappings[0].model_copy(
        update={
            "mapping_id": "mapping.orders.identity-alternate",
            "source_key": "external_order_id",
            "status": MappingStatus.UNRESOLVED,
        }
    )
    ambiguous = model.model_copy(
        update={"entity_mappings": (*model.entity_mappings, duplicate)}
    )
    assert ambiguous.resolve_entity_mapping("main.orders", "sales.order") is None

    with pytest.raises(ValueError, match="exactly one matching source entity mapping"):
        _model(entity_mappings=(*model.entity_mappings, duplicate))

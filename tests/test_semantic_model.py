from __future__ import annotations

import pytest

from d2d.connectors.base import ColumnInfo, SchemaSnapshot, TableInfo, TableSchema
from d2d.core.semantic_model import (
    NullBehavior,
    RelationshipCardinality,
    SemanticMetric,
    SemanticModel,
    SemanticName,
    SemanticRelationship,
)


def _metric(metric_id: str, synonym: str = "revenue") -> SemanticMetric:
    return SemanticMetric(
        metric_id=metric_id,
        names=(
            SemanticName(locale="en", value="Net revenue"),
            SemanticName(locale="fa", value="درآمد خالص"),
        ),
        description="Recognized net revenue after returns.",
        expression="SUM(orders.net_amount)",
        synonyms=(synonym,),
        unit="money",
        currency="USD",
        time_column="orders.created_at",
        null_behavior=NullBehavior.IGNORE,
        owner="finance",
        approved=True,
    )


def _model(metrics: tuple[SemanticMetric, ...] = ()) -> SemanticModel:
    return SemanticModel(
        model_id="finance.core",
        version="1.2.0",
        schema_fingerprint="a" * 64,
        metrics=metrics or (_metric("finance.net_revenue"),),
        relationships=(
            SemanticRelationship(
                relationship_id="orders.customer",
                left_relation="main.orders",
                left_key="customer_id",
                right_relation="main.customers",
                right_key="id",
                cardinality=RelationshipCardinality.MANY_TO_ONE,
                approved=True,
            ),
        ),
    )


def test_semantic_fingerprint_is_deterministic_and_versioned() -> None:
    first = _model()
    second = _model()
    assert first.fingerprint == second.fingerprint
    assert len(first.fingerprint) == 64
    assert first.fingerprint != _model((_metric("finance.net_revenue"),)).model_copy(
        update={"version": "1.2.1"}
    ).fingerprint


def test_metric_resolution_preserves_locale_and_abstains_on_ambiguity() -> None:
    model = _model()
    assert model.resolve_metric("revenue") == model.metrics[0]
    assert model.resolve_metric("درآمد خالص", locale="fa") == model.metrics[0]
    assert model.resolve_metric("Net revenue", locale="fa") is None
    ambiguous = _model((_metric("finance.net_revenue"), _metric("sales.revenue")))
    assert ambiguous.resolve_metric("revenue") is None


def test_unapproved_metrics_are_never_resolved() -> None:
    metric = _metric("finance.net_revenue").model_copy(update={"approved": False})
    assert _model((metric,)).resolve_metric("revenue") is None


def test_schema_drift_invalidates_semantic_model() -> None:
    model = _model()
    snapshot = SchemaSnapshot(tables=(), fingerprint="a" * 64)
    changed = SchemaSnapshot(tables=(), fingerprint="b" * 64)
    assert model.is_compatible_with(snapshot)
    assert not model.is_compatible_with(changed)


def test_relationship_endpoints_are_checked_against_exact_schema() -> None:
    snapshot = SchemaSnapshot(
        tables=(
            TableSchema(
                table=TableInfo(catalog="db", schema="main", name="orders", table_type="BASE TABLE"),
                columns=(ColumnInfo(name="customer_id", data_type="INTEGER", nullable=False, ordinal_position=1),),
            ),
            TableSchema(
                table=TableInfo(catalog="db", schema="main", name="customers", table_type="BASE TABLE"),
                columns=(ColumnInfo(name="id", data_type="INTEGER", nullable=False, ordinal_position=1),),
            ),
        ),
        fingerprint="a" * 64,
    )
    model = _model()
    model.validate_against(snapshot)
    invalid = model.model_copy(update={
        "relationships": (
            model.relationships[0].model_copy(update={"right_key": "missing_id"}),
        ),
    })
    with pytest.raises(ValueError, match="unknown relation or key"):
        invalid.validate_against(snapshot)


def test_duplicate_ids_and_invalid_relationships_are_rejected() -> None:
    with pytest.raises(ValueError, match="metric identifiers must be unique"):
        _model((_metric("finance.net_revenue"), _metric("finance.net_revenue")))
    with pytest.raises(ValueError, match="endpoints must be distinct"):
        SemanticRelationship(
            relationship_id="same.endpoint",
            left_relation="orders",
            left_key="id",
            right_relation="orders",
            right_key="id",
            cardinality=RelationshipCardinality.ONE_TO_ONE,
        )

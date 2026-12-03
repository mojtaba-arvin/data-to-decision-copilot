from __future__ import annotations

import asyncio
from pathlib import Path

import duckdb
import pytest

from d2d.connectors.base import ColumnInfo, SchemaSnapshot, TableInfo, TableSchema
from d2d.connectors.duckdb import DuckDBConnector
from d2d.core.evidence_store import SQLiteEvidenceStore
from d2d.core.query_contracts import (
    AggregateFunction,
    AggregateSpec,
    ColumnRef,
    FilterOperator,
    JoinSpec,
    QueryFilter,
    QueryPlan,
    TableRef,
)
from d2d.core.query_planning import (
    QueryPlannerIdentity,
    QueryPlanningError,
    QueryPlanningRuntime,
    compile_query_plan,
)
from d2d.core.semantic_model import (
    RelationshipCardinality,
    SemanticModel,
    SemanticRelationship,
)
from d2d.core.sql_executor import DuckDBQueryExecutor


def _snapshot() -> SchemaSnapshot:
    return SchemaSnapshot(
        tables=(
            TableSchema(
                table=TableInfo("db", "main", "orders", "BASE TABLE"),
                columns=(
                    ColumnInfo("id", "INTEGER", False, 1),
                    ColumnInfo("customer_id", "INTEGER", False, 2),
                    ColumnInfo("amount", "INTEGER", False, 3),
                ),
            ),
            TableSchema(
                table=TableInfo("db", "main", "customers", "BASE TABLE"),
                columns=(
                    ColumnInfo("id", "INTEGER", False, 1),
                    ColumnInfo("name", "VARCHAR", False, 2),
                    ColumnInfo("country", "VARCHAR", False, 3),
                ),
            ),
        ),
        fingerprint="a" * 64,
    )


def _model(snapshot: SchemaSnapshot) -> SemanticModel:
    return SemanticModel(
        model_id="sales.core",
        version="1.0.0",
        schema_fingerprint=snapshot.fingerprint,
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


def _plan(snapshot: SchemaSnapshot, model: SemanticModel) -> QueryPlan:
    customer_name = ColumnRef(
        relation=TableRef(schema_name="main", table_name="customers"),
        column_name="name",
    )
    order_amount = ColumnRef(
        relation=TableRef(schema_name="main", table_name="orders"),
        column_name="amount",
    )
    return QueryPlan(
        schema_name="main",
        table_name="orders",
        schema_fingerprint=snapshot.fingerprint,
        semantic_fingerprint=model.fingerprint,
        columns=(customer_name,),
        aggregates=(AggregateSpec(function=AggregateFunction.SUM, column=order_amount, alias="revenue"),),
        group_by=(customer_name,),
        filters=(
            QueryFilter(
                column=ColumnRef(
                    relation=TableRef(schema_name="main", table_name="customers"),
                    column_name="country",
                ),
                operator=FilterOperator.EQ,
                value="US",
            ),
        ),
        joins=(JoinSpec(relationship_id="orders.customer", target=TableRef(
            schema_name="main", table_name="customers"
        )),),
        limit=10,
    )


def test_join_compiler_uses_approved_relationship_and_bound_values() -> None:
    snapshot = _snapshot()
    model = _model(snapshot)
    compiled = compile_query_plan(
        _plan(snapshot, model), snapshot=snapshot, source_id="sales", semantic_model=model
    )
    assert "INNER JOIN" in compiled.sql
    assert '"t0"."customer_id" = "t1"."id"' in compiled.sql
    assert compiled.parameters == ("US", 10)
    assert compiled.semantic_fingerprint == model.fingerprint


def test_join_compiler_rejects_missing_model_and_stale_fingerprint() -> None:
    snapshot = _snapshot()
    model = _model(snapshot)
    plan = _plan(snapshot, model)
    with pytest.raises(QueryPlanningError, match="configured semantic model"):
        compile_query_plan(plan, snapshot=snapshot, source_id="sales")
    with pytest.raises(QueryPlanningError, match="fingerprint is missing or stale"):
        compile_query_plan(
            plan.model_copy(update={"semantic_fingerprint": "0" * 64}),
            snapshot=snapshot,
            source_id="sales",
            semantic_model=model,
        )


def test_join_compiler_rejects_unapproved_and_disconnected_edges() -> None:
    snapshot = _snapshot()
    model = _model(snapshot)
    unapproved = model.model_copy(update={
        "relationships": (model.relationships[0].model_copy(update={"approved": False}),)
    })
    with pytest.raises(QueryPlanningError, match="unknown or unapproved"):
        compile_query_plan(
            _plan(snapshot, unapproved), snapshot=snapshot, source_id="sales",
            semantic_model=unapproved,
        )
    disconnected = _plan(snapshot, model).model_copy(update={
        "joins": (JoinSpec(
            relationship_id="orders.customer",
            target=TableRef(schema_name="main", table_name="orders"),
        ),)
    })
    with pytest.raises(QueryPlanningError, match="already present"):
        compile_query_plan(
            disconnected, snapshot=snapshot, source_id="sales", semantic_model=model
        )


def test_join_compiler_requires_explicit_fanout_policy() -> None:
    snapshot = _snapshot()
    model = model_with_fanout(snapshot)
    plan = _plan(snapshot, model).model_copy(update={
        "joins": (JoinSpec(
            relationship_id="orders.customer",
            target=TableRef(schema_name="main", table_name="customers"),
        ),)
    })
    # Reorienting a one-to-many relationship from its one side to its many side
    # requires the caller to acknowledge row multiplication.
    relationship = model.relationships[0].model_copy(update={
        "left_relation": "main.orders",
        "left_key": "customer_id",
        "right_relation": "main.customers",
        "right_key": "id",
        "cardinality": RelationshipCardinality.ONE_TO_MANY,
    })
    model = model.model_copy(update={"relationships": (relationship,)})
    plan = plan.model_copy(update={"semantic_fingerprint": model.fingerprint})
    with pytest.raises(QueryPlanningError, match="allow_fanout"):
        compile_query_plan(plan, snapshot=snapshot, source_id="sales", semantic_model=model)


def model_with_fanout(snapshot: SchemaSnapshot) -> SemanticModel:
    return _model(snapshot)


def test_runtime_executes_join_and_persists_semantic_provenance(tmp_path: Path) -> None:
    async def scenario() -> None:
        database = tmp_path / "joined.duckdb"
        connection = duckdb.connect(str(database))
        connection.execute("CREATE TABLE orders (id INTEGER, customer_id INTEGER, amount INTEGER)")
        connection.execute("CREATE TABLE customers (id INTEGER, name VARCHAR, country VARCHAR)")
        connection.execute("INSERT INTO orders VALUES (1, 10, 20), (2, 10, 30), (3, 11, 40)")
        connection.execute("INSERT INTO customers VALUES (10, 'Ada', 'US'), (11, 'Linus', 'CA')")
        connection.close()
        source = DuckDBConnector(database)
        source.open()
        store = SQLiteEvidenceStore(tmp_path / "joined-evidence.sqlite")
        try:
            snapshot = source.snapshot()
            model = _model(snapshot)
            plan = _plan(snapshot, model)
            runtime = QueryPlanningRuntime(
                source_id="sales",
                data_source=source,
                executor=DuckDBQueryExecutor(database),
                evidence_store=store,
                semantic_model=model,
            )

            class FixedPlanner:
                @property
                def identity(self) -> QueryPlannerIdentity:
                    return QueryPlannerIdentity(
                        planner_id="join-test",
                        version="1",
                        artifact_sha256="1" * 64,
                        prompt_sha256="2" * 64,
                    )

                def plan(self, question: str, current: SchemaSnapshot) -> QueryPlan:
                    assert current.fingerprint == snapshot.fingerprint
                    return plan

            result = await runtime.run("revenue by customer", FixedPlanner())
            assert result.result.columns == ("name", "revenue")
            assert result.result.rows == (("Ada", 50),)
            evidence = store.get(result.evidence_id)
            assert evidence is not None
            assert evidence.semantic_fingerprint == model.fingerprint
            assert store.verify().valid
        finally:
            source.close()

    asyncio.run(scenario())


def test_join_compiler_covers_cardinality_and_fanout_policy() -> None:
    snapshot = _snapshot()
    for cardinality in (
        RelationshipCardinality.ONE_TO_ONE,
        RelationshipCardinality.MANY_TO_ONE,
    ):
        model = _model(snapshot).model_copy(update={
            "relationships": (
                _model(snapshot).relationships[0].model_copy(update={"cardinality": cardinality}),
            )
        })
        plan = _plan(snapshot, model).model_copy(update={"semantic_fingerprint": model.fingerprint})
        compiled = compile_query_plan(
            plan, snapshot=snapshot, source_id="sales", semantic_model=model
        )
        assert "INNER JOIN" in compiled.sql

    model = _model(snapshot).model_copy(update={
        "relationships": (
            _model(snapshot).relationships[0].model_copy(update={
                "cardinality": RelationshipCardinality.ONE_TO_MANY
            }),
        )
    })
    plan = _plan(snapshot, model).model_copy(update={
        "semantic_fingerprint": model.fingerprint,
        "allow_fanout": True,
    })
    compiled = compile_query_plan(
        plan, snapshot=snapshot, source_id="sales", semantic_model=model
    )
    assert "INNER JOIN" in compiled.sql

    many_to_many = model.model_copy(update={
        "relationships": (
            model.relationships[0].model_copy(update={
                "cardinality": RelationshipCardinality.MANY_TO_MANY
            }),
        )
    })
    rejected = plan.model_copy(update={"semantic_fingerprint": many_to_many.fingerprint})
    with pytest.raises(QueryPlanningError, match="many-to-many"):
        compile_query_plan(
            rejected, snapshot=snapshot, source_id="sales", semantic_model=many_to_many
        )


def test_join_compiler_supports_multi_hop_and_qualified_time_filters() -> None:
    snapshot = SchemaSnapshot(
        tables=(
            TableSchema(
                table=TableInfo("db", "main", "orders", "BASE TABLE"),
                columns=(
                    ColumnInfo("id", "INTEGER", False, 1),
                    ColumnInfo("customer_id", "INTEGER", False, 2),
                    ColumnInfo("amount", "INTEGER", False, 3),
                    ColumnInfo("created_at", "TIMESTAMP", False, 4),
                ),
            ),
            TableSchema(
                table=TableInfo("db", "main", "customers", "BASE TABLE"),
                columns=(
                    ColumnInfo("id", "INTEGER", False, 1),
                    ColumnInfo("name", "VARCHAR", False, 2),
                    ColumnInfo("country", "VARCHAR", True, 3),
                    ColumnInfo("region_id", "INTEGER", False, 4),
                ),
            ),
            TableSchema(
                table=TableInfo("db", "main", "regions", "BASE TABLE"),
                columns=(
                    ColumnInfo("id", "INTEGER", False, 1),
                    ColumnInfo("name", "VARCHAR", False, 2),
                ),
            ),
        ),
        fingerprint="b" * 64,
    )
    model = SemanticModel(
        model_id="sales.multi-hop",
        version="1.0.0",
        schema_fingerprint=snapshot.fingerprint,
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
            SemanticRelationship(
                relationship_id="customers.region",
                left_relation="main.customers",
                left_key="region_id",
                right_relation="main.regions",
                right_key="id",
                cardinality=RelationshipCardinality.MANY_TO_ONE,
                approved=True,
            ),
        ),
    )
    region_name = ColumnRef(
        relation=TableRef(schema_name="main", table_name="regions"),
        column_name="name",
    )
    order_amount = ColumnRef(
        relation=TableRef(schema_name="main", table_name="orders"),
        column_name="amount",
    )
    customer_country = ColumnRef(
        relation=TableRef(schema_name="main", table_name="customers"),
        column_name="country",
    )
    order_created_at = ColumnRef(
        relation=TableRef(schema_name="main", table_name="orders"),
        column_name="created_at",
    )
    plan = QueryPlan(
        schema_name="main",
        table_name="orders",
        schema_fingerprint=snapshot.fingerprint,
        semantic_fingerprint=model.fingerprint,
        columns=(region_name,),
        aggregates=(AggregateSpec(
            function=AggregateFunction.SUM, column=order_amount, alias="revenue"
        ),),
        group_by=(region_name,),
        filters=(
            QueryFilter(
                column=order_created_at, operator=FilterOperator.GTE, value="2026-01-01"
            ),
            QueryFilter(
                column=customer_country, operator=FilterOperator.IS_NOT_NULL
            ),
        ),
        joins=(
            JoinSpec(
                relationship_id="orders.customer",
                target=TableRef(schema_name="main", table_name="customers"),
            ),
            JoinSpec(
                relationship_id="customers.region",
                target=TableRef(schema_name="main", table_name="regions"),
            ),
        ),
        limit=20,
    )
    compiled = compile_query_plan(
        plan, snapshot=snapshot, source_id="sales", semantic_model=model
    )
    assert compiled.sql.count("INNER JOIN") == 2
    assert '"t1"."region_id" = "t2"."id"' in compiled.sql
    assert "IS NOT NULL" in compiled.sql
    assert compiled.parameters == ("2026-01-01", 20)

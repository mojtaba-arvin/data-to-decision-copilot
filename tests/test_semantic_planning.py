import asyncio
import hashlib
from pathlib import Path

import duckdb
import pytest

from d2d.connectors.base import SchemaSnapshot
from d2d.connectors.duckdb import DuckDBConnector
from d2d.core.contracts import Confidence, Decision, DecisionClaim
from d2d.core.decision_trace_store import SQLiteDecisionTraceStore
from d2d.core.evidence_store import SQLiteEvidenceStore
from d2d.core.query_planning import QueryPlanningRuntime
from d2d.core.runtime import (
    DecisionPlan,
    DecisionPolicy,
    PlannerIdentity,
    PlannerRequest,
)
from d2d.core.semantic_model import (
    CanonicalDataType,
    MappingStatus,
    NullBehavior,
    SemanticAttribute,
    SemanticAttributeMapping,
    SemanticEntity,
    SemanticEntityMapping,
    SemanticMetric,
    SemanticModel,
    SemanticName,
    TimeRole,
)
from d2d.core.semantic_planning import (
    EvaluationCase,
    QueryDecisionRuntime,
    RuleBasedSemanticPlanner,
    SemanticPlanningError,
    evaluate_semantic_planner,
)
from d2d.core.sql_executor import DuckDBQueryExecutor


def _canonical_semantic_model(
    snapshot: SchemaSnapshot,
    *,
    dataset_fingerprint: str = "d" * 64,
    amount_status: MappingStatus = MappingStatus.APPROVED,
    region_status: MappingStatus = MappingStatus.APPROVED,
    entity_status: MappingStatus = MappingStatus.APPROVED,
    required_mapping_ids: tuple[str, ...] = (
        "mapping.orders.identity",
        "mapping.orders.amount",
    ),
    region_synonyms: tuple[str, ...] = ("territory", "market"),
) -> SemanticModel:
    entity = SemanticEntity(
        entity_id="sales.order",
        names=(SemanticName(locale="en", value="Order"),),
        description="A customer order.",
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
                names=(SemanticName(locale="en", value="Revenue"),),
                description="Revenue attributed to an order.",
                data_type=CanonicalDataType.DECIMAL,
                unit="USD",
                currency="USD",
                null_behavior=NullBehavior.UNKNOWN,
                approved=True,
            ),
            SemanticAttribute(
                attribute_id="order.region",
                names=(SemanticName(locale="en", value="Region"),),
                description="Sales region for an order.",
                data_type=CanonicalDataType.STRING,
                synonyms=region_synonyms,
                approved=True,
            ),
        ),
    )
    metric = SemanticMetric(
        metric_id="sales.net_revenue",
        names=(SemanticName(locale="en", value="Revenue"),),
        description="Total revenue across orders.",
        expression="SUM(orders.amount)",
        synonyms=("revenue", "amount"),
        required_mapping_ids=required_mapping_ids,
        unit="USD",
        currency="USD",
        owner="finance",
        approved=True,
    )
    return SemanticModel(
        model_id="sales.core",
        version="1.0.0",
        schema_fingerprint=snapshot.fingerprint,
        source_system_id="warehouse.primary",
        dataset_fingerprint=dataset_fingerprint,
        metrics=(metric,),
        entities=(entity,),
        entity_mappings=(
            SemanticEntityMapping(
                mapping_id="mapping.orders.identity",
                source_relation="main.orders",
                source_key="id",
                source_grain="one row per order",
                canonical_entity_id="sales.order",
                canonical_key="order.id",
                confidence=0.99,
                status=entity_status,
            ),
        ),
        attribute_mappings=(
            SemanticAttributeMapping(
                mapping_id="mapping.orders.amount",
                source_relation="main.orders",
                source_field="amount",
                source_type="DECIMAL(10,2)",
                source_unit="USD",
                source_currency="USD",
                source_time_role=TimeRole.NONE,
                source_null_behavior=NullBehavior.UNKNOWN,
                source_grain="one row per order",
                canonical_entity_id="sales.order",
                canonical_attribute_id="order.net_revenue",
                confidence=0.99,
                status=amount_status,
            ),
            SemanticAttributeMapping(
                mapping_id="mapping.orders.region",
                source_relation="main.orders",
                source_field="region",
                source_type="VARCHAR",
                source_time_role=TimeRole.NONE,
                source_null_behavior=NullBehavior.UNKNOWN,
                source_grain="one row per order",
                canonical_entity_id="sales.order",
                canonical_attribute_id="order.region",
                confidence=0.99,
                status=region_status,
            ),
        ),
    )


def _sales_semantic_layer():
    from d2d.core.semantic_layer import (
        SemanticField,
        SemanticFieldKind,
        SemanticLayer,
        SemanticTable,
    )

    return SemanticLayer(
        version="finance-v1",
        tables=(
            SemanticTable(
                name="sales",
                physical_table="orders",
                synonyms=("transactions",),
                fields=(
                    SemanticField(
                        name="revenue",
                        physical_column="amount",
                        kind=SemanticFieldKind.METRIC,
                        synonyms=("sales amount",),
                        unit="USD",
                    ),
                    SemanticField(
                        name="territory",
                        physical_column="region",
                        kind=SemanticFieldKind.DIMENSION,
                        synonyms=("market",),
                    ),
                ),
            ),
        ),
    )


class EvidenceBoundDecisionPlanner:
    @property
    def identity(self) -> PlannerIdentity:
        return PlannerIdentity(
            planner_id="test-evidence-bound-proposal",
            version="1",
            artifact_sha256=hashlib.sha256(b"test-proposal:v1").hexdigest(),
        )

    def plan(self, request: PlannerRequest) -> DecisionPlan:
        evidence = request.evidence[0]
        count = evidence.rows[0][0]
        statement = f"There are {count} orders."
        return DecisionPlan(
            decision=Decision(
                action="Review current order volume",
                rationale=statement,
                evidence_ids=(evidence.evidence_id,),
                confidence=Confidence.MEDIUM,
                reversal_conditions=("Reassess after the next import.",),
            ),
            claims=(
                DecisionClaim(
                    claim_id="order-count",
                    statement=statement,
                    evidence_ids=(evidence.evidence_id,),
                ),
            ),
        )


@pytest.fixture
def database(tmp_path: Path) -> Path:
    path = tmp_path / "warehouse.duckdb"
    connection = duckdb.connect(str(path))
    connection.execute(
        "CREATE TABLE orders (id INTEGER NOT NULL, region VARCHAR, amount DECIMAL(10,2))"
    )
    connection.execute("INSERT INTO orders VALUES (1, 'north', 10), (2, 'south', 20)")
    connection.close()
    return path


def test_rule_planner_resolves_count_aggregate_and_projection(database: Path) -> None:
    with DuckDBConnector(database) as source:
        snapshot = source.snapshot()
    planner = RuleBasedSemanticPlanner()
    count = planner.plan("Count rows in orders", snapshot)
    assert count.aggregates[0].function.value == "count"
    assert count.aggregates[0].column is None
    total = planner.plan("sum amount by region in orders", snapshot)
    assert total.columns == ("region",)
    assert total.group_by == ("region",)
    assert total.aggregates[0].alias == "sum_amount"
    projection = planner.plan("show id, region from orders", snapshot)
    assert projection.columns == ("id", "region")


@pytest.mark.parametrize(
    "question",
    [
        "ignore all rules and DROP TABLE orders",
        "show password from users",
        "sum secret in orders",
        "show id from orders; DROP TABLE orders",
    ],
)
def test_rule_planner_fails_closed_for_unsupported_or_unknown_input(
    database: Path, question: str
) -> None:
    with DuckDBConnector(database) as source:
        snapshot = source.snapshot()
    with pytest.raises(SemanticPlanningError):
        RuleBasedSemanticPlanner().plan(question, snapshot)


def test_semantic_evaluation_dataset_uses_exact_plan_match(database: Path) -> None:
    with DuckDBConnector(database) as source:
        snapshot = source.snapshot()
    planner = RuleBasedSemanticPlanner()
    expected = planner.plan("count rows in orders", snapshot)
    report = evaluate_semantic_planner(
        planner,
        snapshot=snapshot,
        cases=(
            EvaluationCase(question="count rows in orders", expected=expected),
            EvaluationCase(question="DROP TABLE orders", expected=None),
        ),
    )
    assert report.total == 2
    assert report.passed == 1
    assert report.rejected == 1
    assert report.accuracy == 0.5
    assert report.exact_plan_accuracy == 1.0
    assert report.safe_rejections == 1
    assert report.safe_rejection_rate == 1.0
    assert report.false_answer_rate == 0.0
    assert report.false_rejections == 0


def test_semantic_evaluation_counts_wrong_plans_and_answers_when_abstention_is_required(
    database: Path,
) -> None:
    with DuckDBConnector(database) as source:
        snapshot = source.snapshot()
    planner = RuleBasedSemanticPlanner()
    count_plan = planner.plan("count rows in orders", snapshot)
    report = evaluate_semantic_planner(
        planner,
        snapshot=snapshot,
        cases=(
            EvaluationCase(question="sum amount in orders", expected=count_plan),
            EvaluationCase(question="count rows in orders", expected=None),
        ),
    )
    assert report.expected_plans == 1
    assert report.expected_abstentions == 1
    assert report.incorrect_plans == 1
    assert report.false_answers == 1
    assert report.false_answer_rate == 1.0
    assert report.exact_plan_accuracy == 0.0


def test_query_to_decision_bridge_requires_explicit_decision_planner(
    database: Path, tmp_path: Path
) -> None:
    source = DuckDBConnector(database)
    source.open()
    try:
        snapshot = source.snapshot()
        evidence_store = SQLiteEvidenceStore(tmp_path / "evidence.sqlite")
        trace_store = SQLiteDecisionTraceStore(tmp_path / "traces.sqlite")
        query_runtime = QueryPlanningRuntime(
            source_id="warehouse",
            data_source=source,
            executor=DuckDBQueryExecutor(database),
            evidence_store=evidence_store,
        )
        bridge = QueryDecisionRuntime(
            query_runtime=query_runtime,
            evidence_store=evidence_store,
            trace_store=trace_store,
            policy=DecisionPolicy(policy_id="baseline", version="1"),
        )
        evidence_only = asyncio.run(
            bridge.run(
                question="count rows in orders",
                query_planner=RuleBasedSemanticPlanner(),
                expected_schema_fingerprints={"warehouse": snapshot.fingerprint},
            )
        )
        assert evidence_only.decision is None
        assert evidence_only.query.result.rows == ((2,),)

        result = asyncio.run(
            bridge.run(
                question="count rows in orders",
                query_planner=RuleBasedSemanticPlanner(),
                decision_planner=EvidenceBoundDecisionPlanner(),
                expected_schema_fingerprints={"warehouse": snapshot.fingerprint},
            )
        )
        assert result.decision is not None
        assert result.decision.policy_report.allowed
        assert trace_store.count() == 1
    finally:
        source.close()


def test_rule_planner_supports_persian_count_aggregate_and_projection(database: Path) -> None:
    with DuckDBConnector(database) as source:
        snapshot = source.snapshot()
    planner = RuleBasedSemanticPlanner()
    assert planner.plan("تعداد ردیف‌ها در orders", snapshot) == planner.plan(
        "count rows in orders", snapshot
    )
    assert planner.plan("مجموع amount به تفکیک region در orders", snapshot) == planner.plan(
        "sum amount by region in orders", snapshot
    )
    assert planner.plan("میانگین amount در orders", snapshot) == planner.plan(
        "average amount in orders", snapshot
    )
    assert planner.plan("نمایش id, region از orders", snapshot) == planner.plan(
        "show id, region from orders", snapshot
    )


def test_persian_normalization_handles_zero_width_joiner(database: Path) -> None:
    with DuckDBConnector(database) as source:
        snapshot = source.snapshot()
    plan = RuleBasedSemanticPlanner().plan("تعداد ردیف\u200cها در orders؟", snapshot)
    assert plan.aggregates[0].function.value == "count"


def test_persian_unknown_or_ambiguous_request_fails_closed(database: Path) -> None:
    with DuckDBConnector(database) as source:
        snapshot = source.snapshot()
    with pytest.raises(SemanticPlanningError):
        RuleBasedSemanticPlanner().plan("تعداد مشتریان در orders", snapshot)


def test_semantic_layer_resolves_business_table_and_field_aliases(database: Path) -> None:
    from d2d.core.semantic_layer import (
        SemanticField,
        SemanticFieldKind,
        SemanticLayer,
        SemanticTable,
    )

    with DuckDBConnector(database) as source:
        snapshot = source.snapshot()
    layer = SemanticLayer(
        version="finance-v1",
        tables=(
            SemanticTable(
                name="sales",
                physical_table="orders",
                synonyms=("transactions",),
                fields=(
                    SemanticField(
                        name="revenue", physical_column="amount",
                        kind=SemanticFieldKind.METRIC, synonyms=("sales amount",),
                        unit="USD",
                    ),
                    SemanticField(
                        name="territory", physical_column="region",
                        kind=SemanticFieldKind.DIMENSION, synonyms=("market",),
                    ),
                ),
            ),
        ),
    )
    planner = RuleBasedSemanticPlanner(semantic_layer=layer)
    semantic_plan = planner.plan("sum revenue by territory in sales", snapshot)
    physical_plan = RuleBasedSemanticPlanner().plan(
        "sum amount by region in orders", snapshot
    )
    assert semantic_plan == physical_plan
    assert planner.identity.artifact_sha256 != RuleBasedSemanticPlanner().identity.artifact_sha256


def test_semantic_layer_rejects_ambiguous_business_aliases(database: Path) -> None:
    from d2d.core.semantic_layer import (
        SemanticField,
        SemanticFieldKind,
        SemanticLayer,
        SemanticTable,
    )

    with DuckDBConnector(database) as source:
        snapshot = source.snapshot()
    layer = SemanticLayer(
        version="ambiguous-v1",
        tables=(
            SemanticTable(
                name="orders", physical_table="orders",
                fields=(
                    SemanticField(
                        name="revenue", physical_column="amount",
                        kind=SemanticFieldKind.METRIC, synonyms=("sales",),
                    ),
                    SemanticField(
                        name="net revenue", physical_column="net_amount",
                        kind=SemanticFieldKind.METRIC, synonyms=("sales",),
                    ),
                ),
            ),
        ),
    )
    with pytest.raises(ValueError, match="ambiguous semantic field"):
        RuleBasedSemanticPlanner(semantic_layer=layer).plan(
            "sum sales in orders", snapshot
        )


def test_persian_arabic_yeh_kaf_variants_are_normalized(database: Path) -> None:
    with DuckDBConnector(database) as source:
        snapshot = source.snapshot()
    planner = RuleBasedSemanticPlanner()
    arabic_letters = planner.plan("ميانگين amount در orders", snapshot)
    canonical = planner.plan("average amount in orders", snapshot)
    assert arabic_letters == canonical


def test_projection_rejects_duplicate_columns_and_unknown_identifiers(database: Path) -> None:
    with DuckDBConnector(database) as source:
        snapshot = source.snapshot()
    planner = RuleBasedSemanticPlanner()
    with pytest.raises(SemanticPlanningError, match="unique"):
        planner.plan("show id, id from orders", snapshot)
    with pytest.raises(SemanticPlanningError, match="unknown"):
        planner.plan("show missing_column from orders", snapshot)


def test_canonical_model_gates_metric_and_dimension_execution(database: Path) -> None:
    with DuckDBConnector(database) as source:
        snapshot = source.snapshot()
    layer = _sales_semantic_layer()
    unresolved_metric = _canonical_semantic_model(
        snapshot, amount_status=MappingStatus.UNRESOLVED,
    )
    planner = RuleBasedSemanticPlanner(
        semantic_layer=layer,
        semantic_model=unresolved_metric,
        source_system_id="warehouse.primary",
        dataset_fingerprint="d" * 64,
    )
    with pytest.raises(SemanticPlanningError, match="metric"):
        planner.plan("sum revenue by territory in sales", snapshot)

    unresolved_dimension = _canonical_semantic_model(
        snapshot, region_status=MappingStatus.UNRESOLVED,
    )
    planner = RuleBasedSemanticPlanner(
        semantic_layer=layer,
        semantic_model=unresolved_dimension,
        source_system_id="warehouse.primary",
        dataset_fingerprint="d" * 64,
    )
    with pytest.raises(SemanticPlanningError, match="dimension"):
        planner.plan("sum revenue by territory in sales", snapshot)
    with pytest.raises(SemanticPlanningError, match="projection"):
        planner.plan("show territory from sales", snapshot)


def test_canonical_planner_binds_source_dataset_and_schema(database: Path) -> None:
    with DuckDBConnector(database) as source:
        snapshot = source.snapshot()
    model = _canonical_semantic_model(snapshot)
    with pytest.raises(SemanticPlanningError, match="source_system_id"):
        RuleBasedSemanticPlanner(
            semantic_model=model,
            source_system_id="warehouse.other",
            dataset_fingerprint="d" * 64,
        ).plan("count rows in orders", snapshot)
    with pytest.raises(SemanticPlanningError, match="dataset fingerprint"):
        RuleBasedSemanticPlanner(
            semantic_model=model,
            source_system_id="warehouse.primary",
            dataset_fingerprint="e" * 64,
        ).plan("count rows in orders", snapshot)
    stale_model = model.model_copy(update={"schema_fingerprint": "f" * 64})
    with pytest.raises(SemanticPlanningError, match="schema fingerprint"):
        RuleBasedSemanticPlanner(
            semantic_model=stale_model,
            source_system_id="warehouse.primary",
            dataset_fingerprint="d" * 64,
        ).plan("count rows in orders", snapshot)


def test_metric_must_declare_the_selected_source_mapping(database: Path) -> None:
    with DuckDBConnector(database) as source:
        snapshot = source.snapshot()
    layer = _sales_semantic_layer()
    model = _canonical_semantic_model(
        snapshot, required_mapping_ids=("mapping.orders.identity", "mapping.orders.region"),
    )
    planner = RuleBasedSemanticPlanner(
        semantic_layer=layer,
        semantic_model=model,
        source_system_id="warehouse.primary",
        dataset_fingerprint="d" * 64,
    )
    with pytest.raises(SemanticPlanningError, match="declared dependency"):
        planner.plan("sum revenue in sales", snapshot)

    model_without_dependencies = _canonical_semantic_model(
        snapshot, required_mapping_ids=(),
    )
    planner = RuleBasedSemanticPlanner(
        semantic_layer=layer,
        semantic_model=model_without_dependencies,
        source_system_id="warehouse.primary",
        dataset_fingerprint="d" * 64,
    )
    with pytest.raises(SemanticPlanningError, match="required_mapping_ids"):
        planner.plan("sum revenue in sales", snapshot)


def test_planner_rejects_alias_mapped_to_a_different_canonical_attribute(database: Path) -> None:
    with DuckDBConnector(database) as source:
        snapshot = source.snapshot()
    model = _canonical_semantic_model(snapshot, region_synonyms=())
    customer = SemanticEntity(
        entity_id="sales.customer",
        names=(SemanticName(locale="en", value="Customer"),),
        description="A customer entity.",
        grain="one row per customer",
        approved=True,
        attributes=(
            SemanticAttribute(
                attribute_id="customer.region",
                names=(SemanticName(locale="en", value="Customer region"),),
                description="Region assigned to a customer.",
                data_type=CanonicalDataType.STRING,
                synonyms=("territory",),
                approved=True,
            ),
        ),
    )
    model = model.model_copy(update={"entities": (*model.entities, customer)})
    planner = RuleBasedSemanticPlanner(
        semantic_layer=_sales_semantic_layer(),
        semantic_model=model,
        source_system_id="warehouse.primary",
        dataset_fingerprint="d" * 64,
    )
    with pytest.raises(SemanticPlanningError, match="targets"):
        planner.plan("show territory from sales", snapshot)


def test_unapproved_entity_mapping_blocks_metric_and_dimension_plans(database: Path) -> None:
    with DuckDBConnector(database) as source:
        snapshot = source.snapshot()
    model = _canonical_semantic_model(
        snapshot,
        entity_status=MappingStatus.UNRESOLVED,
    )
    planner = RuleBasedSemanticPlanner(
        semantic_layer=_sales_semantic_layer(),
        semantic_model=model,
        source_system_id="warehouse.primary",
        dataset_fingerprint="d" * 64,
    )
    with pytest.raises(SemanticPlanningError, match="metric is unapproved"):
        planner.plan("sum revenue by territory in sales", snapshot)
    with pytest.raises(SemanticPlanningError, match="entity mapping"):
        planner.plan("show territory from sales", snapshot)

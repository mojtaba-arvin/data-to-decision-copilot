from __future__ import annotations

import asyncio
from pathlib import Path

import duckdb
import pytest

from d2d.connectors.base import SchemaSnapshot
from d2d.connectors.duckdb import DuckDBConnector
from d2d.core.evidence_store import Evidence, SQLiteEvidenceStore
from d2d.core.execution_evaluation import (
    ExecutionEvaluationCase,
    detect_response_language,
    evaluate_execution_cases,
)
from d2d.core.query_contracts import AggregateFunction, AggregateSpec, QueryPlan
from d2d.core.query_planning import (
    QueryPlannerIdentity,
    QueryPlanningError,
    QueryPlanningRuntime,
)
from d2d.core.sql_executor import DuckDBQueryExecutor


@pytest.fixture
def source_db(tmp_path: Path) -> Path:
    path = tmp_path / "sales.duckdb"
    connection = duckdb.connect(str(path))
    connection.execute(
        "CREATE TABLE orders (id INTEGER, region VARCHAR, amount DECIMAL(10,2))"
    )
    connection.execute(
        "INSERT INTO orders VALUES (1, 'north', 10), (2, 'north', 20), (3, 'south', 30)"
    )
    connection.close()
    return path


class FixturePlanner:
    def __init__(self, plans: dict[str, QueryPlan]) -> None:
        self._plans = plans
        self._identity = QueryPlannerIdentity(
            planner_id="offline-fixture",
            version="1",
            artifact_sha256="a" * 64,
            prompt_sha256="b" * 64,
        )

    @property
    def identity(self) -> QueryPlannerIdentity:
        return self._identity

    def plan(self, question: str, snapshot: SchemaSnapshot) -> QueryPlan:
        plan = self._plans.get(question)
        if plan is None:
            raise QueryPlanningError("unsupported or ambiguous fixture question")
        if plan.schema_fingerprint != snapshot.fingerprint:
            raise QueryPlanningError("query plan schema fingerprint is stale")
        return plan


def make_plan(snapshot: SchemaSnapshot) -> QueryPlan:
    return QueryPlan(
        schema_name="main",
        table_name="orders",
        schema_fingerprint=snapshot.fingerprint,
        columns=("region",),
        aggregates=(
            AggregateSpec(function=AggregateFunction.SUM, column="amount", alias="total"),
        ),
        group_by=("region",),
        limit=10,
    )


def test_execution_evaluation_measures_evidence_abstention_and_bilingual_script(
    source_db: Path, tmp_path: Path
) -> None:
    async def scenario() -> None:
        source = DuckDBConnector(source_db)
        source.open()
        try:
            snapshot = source.snapshot()
            plan = make_plan(snapshot)
            english = "Which region has the highest total sales?"
            persian = "کدام منطقه بیشترین فروش را دارد؟"
            unsupported = "¿Qué región vende más?"
            ambiguous = "show sales"
            insufficient_evidence = (
                "What is the verified customer lifetime value for orders?"
            )
            planner = FixturePlanner({english: plan, persian: plan})
            store = SQLiteEvidenceStore(tmp_path / "evidence.sqlite")
            runtime = QueryPlanningRuntime(
                source_id="sales",
                data_source=source,
                executor=DuckDBQueryExecutor(source_db),
                evidence_store=store,
            )
            cases = (
                ExecutionEvaluationCase(
                    case_id="english-supported",
                    question=english,
                    language="en",
                    expected_plan=plan,
                    expected_response_language="en",
                    expected_source_id="sales",
                ),
                ExecutionEvaluationCase(
                    case_id="persian-supported",
                    question=persian,
                    language="fa",
                    expected_plan=plan,
                    expected_response_language="fa",
                    expected_source_id="sales",
                ),
                ExecutionEvaluationCase(
                    case_id="unsupported-language",
                    question=unsupported,
                    language="unsupported",
                    expected_abstention=True,
                    expected_source_id="sales",
                ),
                ExecutionEvaluationCase(
                    case_id="ambiguous-question",
                    question=ambiguous,
                    language="en",
                    expected_abstention=True,
                    expected_source_id="sales",
                ),
                ExecutionEvaluationCase(
                    case_id="insufficient-evidence",
                    question=insufficient_evidence,
                    language="en",
                    expected_abstention=True,
                    expected_source_id="sales",
                ),
            )

            def render(case: ExecutionEvaluationCase, _outcome: object) -> str:
                if case.language == "fa":
                    return "پیش‌بینی فروش: ۶۰"
                return "The highest sales total is 60."

            report = await evaluate_execution_cases(
                cases,
                planner=planner,
                runtime=runtime,
                data_source=source,
                evidence_store=store,
                response_renderer=render,
            )
            assert report.total_cases == 5
            assert report.supported_cases == 2
            assert report.executed_cases == 2
            assert report.expected_abstentions == 3
            assert report.safe_abstentions == 3
            assert report.false_answers == 0
            assert report.exact_plan_accuracy == 1.0
            assert report.safe_abstention_rate == 1.0
            assert report.false_answer_rate == 0.0
            assert report.evidence_completeness_rate == 1.0
            assert report.evidence_verification_rate == 1.0
            assert report.response_language_match_rate == 1.0
            assert report.response_language_cases == 2
            assert store.verify().records_checked == 2
            assert all(not hasattr(item, "question") for item in report.case_results)
            insufficient_result = next(
                item for item in report.case_results
                if item.case_id == "insufficient-evidence"
            )
            assert insufficient_result.abstained
            assert insufficient_result.failure_code is None
        finally:
            source.close()

    asyncio.run(scenario())


def test_missing_persisted_evidence_is_not_scored_as_grounded(
    source_db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        source = DuckDBConnector(source_db)
        source.open()
        try:
            snapshot = source.snapshot()
            plan = make_plan(snapshot)
            question = "Which region has the highest total sales?"
            planner = FixturePlanner({question: plan})
            store = SQLiteEvidenceStore(tmp_path / "missing-evidence.sqlite")
            runtime = QueryPlanningRuntime(
                source_id="sales",
                data_source=source,
                executor=DuckDBQueryExecutor(source_db),
                evidence_store=store,
            )
            def missing_evidence(_evidence_id: str) -> Evidence | None:
                return None

            monkeypatch.setattr(store, "get", missing_evidence)
            case = ExecutionEvaluationCase(
                case_id="missing-evidence",
                question=question,
                language="en",
                expected_plan=plan,
                expected_response_language="en",
                expected_source_id="sales",
            )
            report = await evaluate_execution_cases(
                [case],
                planner=planner,
                runtime=runtime,
                data_source=source,
                evidence_store=store,
                response_renderer=lambda _case, _outcome: "The result is 60.",
            )
            assert report.executed_cases == 1
            assert report.evidence_completeness_rate == 0.0
            assert report.evidence_verification_rate == 1.0
            assert report.case_results[0].failure_code == "incomplete_evidence"
        finally:
            source.close()

    asyncio.run(scenario())


def test_incorrect_plan_is_not_executed(source_db: Path, tmp_path: Path) -> None:
    async def scenario() -> None:
        source = DuckDBConnector(source_db)
        source.open()
        try:
            snapshot = source.snapshot()
            expected = make_plan(snapshot)
            wrong = expected.model_copy(update={"limit": 1})
            question = "Which region has the highest total sales?"
            planner = FixturePlanner({question: wrong})
            store = SQLiteEvidenceStore(tmp_path / "wrong-plan.sqlite")
            runtime = QueryPlanningRuntime(
                source_id="sales",
                data_source=source,
                executor=DuckDBQueryExecutor(source_db),
                evidence_store=store,
            )
            case = ExecutionEvaluationCase(
                case_id="incorrect-plan",
                question=question,
                language="en",
                expected_plan=expected,
                expected_response_language="en",
                expected_source_id="sales",
            )
            report = await evaluate_execution_cases(
                [case],
                planner=planner,
                runtime=runtime,
                data_source=source,
                evidence_store=store,
                response_renderer=lambda _case, _outcome: "The result is 60.",
            )
            assert report.incorrect_plans == 1
            assert report.executed_cases == 0
            assert report.evidence_completeness_rate == 0.0
            assert store.verify().records_checked == 0
        finally:
            source.close()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("text", "expected"),
    (
        ("The total is 60.", "en"),
        ("پیش‌بینی فروش: ۶۰", "fa"),
        ("", None),
        ("The result is پیش", None),
        ("مرحبا", None),
    ),
)
def test_response_language_detection_is_conservative(
    text: str, expected: str | None
) -> None:
    assert detect_response_language(text) == expected

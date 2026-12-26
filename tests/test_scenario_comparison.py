from datetime import UTC, datetime
from decimal import Decimal
from typing import Literal

import pytest
from pydantic import ValidationError

from d2d.core.contracts import DecisionAssumption
from d2d.core.metric_evaluation import (
    MetricEntityLineage,
    MetricFieldLineage,
    MetricResult,
    MetricResultRow,
    metric_result_digest,
)
from d2d.core.scenario_comparison import (
    Scenario,
    ScenarioComparisonRequest,
    ScenarioConstraintAssessment,
    ScenarioMetricObservation,
    ScenarioParameter,
    ScenarioUncertainty,
    compare_scenarios,
)
from d2d.core.semantic_model import MetricCalendar


def _metric_result(
    value: Decimal | None,
    *,
    evaluated_at: datetime = datetime(2026, 1, 1, tzinfo=UTC),
    metric_version: str = "1.0.0",
    unit: str | None = "USD",
    currency: str | None = "USD",
    partial: bool = False,
    schema_fingerprint: str = "c" * 64,
) -> MetricResult:
    missing_lineage = ("query_plan_sha256",) if partial else ()
    result = MetricResult(
        metric_id="sales.revenue",
        metric_version=metric_version,
        metric_definition_sha256="a" * 64,
        dataset_fingerprint="b" * 64,
        schema_fingerprint=schema_fingerprint,
        semantic_fingerprint="d" * 64,
        semantic_model_id="sales",
        semantic_model_version="1.0.0",
        quality_result_sha256="e" * 64,
        required_quality_rule_ids=("quality.non_null",),
        evidence_query_sha256="f" * 64,
        evidence_result_sha256="1" * 64,
        query_plan_sha256=None if partial else "2" * 64,
        captured_rows=1,
        output_bytes=128,
        source_id="source.sales",
        source_relation="main.orders",
        evidence_id="evidence.sales",
        entity_lineage=MetricEntityLineage(
            canonical_entity_id="sales.order",
            mapping_id="mapping.orders.identity",
            source_relation="main.orders",
            source_key="order_id",
            canonical_key="order.id",
            transformation_reference_status="not_required",
        ),
        field_lineage=(
            MetricFieldLineage(
                canonical_attribute_id="order.total",
                mapping_id="mapping.orders.total",
                source_relation="main.orders",
                source_field="total",
                source_type="DECIMAL(12,2)",
                transformation_reference_status="not_required",
            ),
        ),
        source_record_refs_permitted=False,
        source_record_ref_count=0,
        lineage_complete=not partial,
        missing_lineage=missing_lineage,
        verification_state="partial" if partial else "complete",
        evaluated_at=evaluated_at,
        grain="one row per order",
        dimensions=(),
        unit=unit,
        currency=currency,
        timezone="UTC",
        calendar=MetricCalendar.RAW,
        rows=(MetricResultRow(dimensions=(), value=value),),
        result_sha256="0" * 64,
    )
    return result.model_copy(update={"result_sha256": metric_result_digest(result)})


def _scenario(
    scenario_id: str,
    role: Literal["baseline", "alternative"],
    metric_value: Decimal | None,
    price: Decimal,
    *,
    metric_result: MetricResult | None = None,
    assumption_state: Literal["declared", "none_declared", "not_assessed"] = "none_declared",
    constraint_state: Literal["assessed", "none_declared", "not_assessed"] = "none_declared",
    constraints: tuple[ScenarioConstraintAssessment, ...] = (),
    uncertainty: ScenarioUncertainty | None = None,
) -> Scenario:
    result = metric_result or _metric_result(metric_value)
    assumptions = (
        (
            DecisionAssumption(
                assumption_id=f"{scenario_id}.price-stable",
                statement="The listed unit price remains stable for the scenario period.",
                re_evaluation_condition="Re-evaluate when the price list changes.",
            ),
        )
        if assumption_state == "declared"
        else ()
    )
    return Scenario(
        scenario_id=scenario_id,
        version="1.0.0",
        label=scenario_id.replace("-", " ").title(),
        role=role,
        inputs=(
            ScenarioParameter(
                parameter_id="price",
                status="provided",
                value=price,
                unit="USD",
                origin="user_input",
            ),
        ),
        assumption_state=assumption_state,
        assumptions=assumptions,
        constraint_state=constraint_state,
        constraints=constraints,
        metrics=(
            ScenarioMetricObservation(
                metric_result=result,
                row_index=0,
                uncertainty=uncertainty
                or ScenarioUncertainty(
                    status="not_quantified",
                    rationale="No uncertainty interval was supplied by the evaluator.",
                ),
            ),
        ),
    )


def _request(
    baseline: Scenario,
    alternative: Scenario,
    *,
    sensitivity_dimensions: tuple[str, ...] = ("price",),
) -> ScenarioComparisonRequest:
    return ScenarioComparisonRequest(
        comparison_id="sales-plan-comparison",
        version="1.0.0",
        scenarios=(baseline, alternative),
        sensitivity_dimensions=sensitivity_dimensions,
    )


def test_comparison_emits_deltas_and_sensitivity_without_recommending_a_scenario() -> None:
    baseline = _scenario("baseline", "baseline", Decimal("100"), Decimal("10"))
    alternative = _scenario("higher-price", "alternative", Decimal("125"), Decimal("12"))

    comparison = compare_scenarios(_request(baseline, alternative))

    assert comparison.baseline_scenario_id == "baseline"
    assert comparison.status == "complete"
    assert len(comparison.metric_deltas) == 1
    delta = comparison.metric_deltas[0]
    assert delta.absolute_delta == Decimal("25")
    assert delta.relative_delta == Decimal("0.25")
    assert delta.relative_delta_status == "available"
    assert delta.status == "comparable"
    assert comparison.sensitivity_summaries[0].parameter_id == "price"
    assert [
        point.parameter.value
        for point in comparison.sensitivity_summaries[0].points
    ] == [Decimal("10"), Decimal("12")]
    assert not hasattr(comparison, "recommended_scenario_id")
    assert not hasattr(comparison, "ranked_scenarios")


def test_comparison_digest_is_stable_across_evaluation_timestamps() -> None:
    baseline = _scenario(
        "baseline",
        "baseline",
        Decimal("100"),
        Decimal("10"),
        metric_result=_metric_result(
            Decimal("100"), evaluated_at=datetime(2026, 1, 1, tzinfo=UTC)
        ),
    )
    alternative = _scenario(
        "higher-price",
        "alternative",
        Decimal("125"),
        Decimal("12"),
        metric_result=_metric_result(
            Decimal("125"), evaluated_at=datetime(2026, 1, 2, tzinfo=UTC)
        ),
    )
    first = compare_scenarios(_request(baseline, alternative))

    baseline_later = _scenario(
        "baseline",
        "baseline",
        Decimal("100"),
        Decimal("10"),
        metric_result=_metric_result(
            Decimal("100"), evaluated_at=datetime(2026, 2, 1, tzinfo=UTC)
        ),
    )
    alternative_later = _scenario(
        "higher-price",
        "alternative",
        Decimal("125"),
        Decimal("12"),
        metric_result=_metric_result(
            Decimal("125"), evaluated_at=datetime(2026, 2, 2, tzinfo=UTC)
        ),
    )
    second = compare_scenarios(_request(baseline_later, alternative_later))

    assert first.metric_deltas[0].baseline_metric_result_sha256 != (
        second.metric_deltas[0].baseline_metric_result_sha256
    )
    assert first.comparison_sha256 == second.comparison_sha256


def test_comparison_is_independent_of_input_collection_order() -> None:
    baseline = _scenario("baseline", "baseline", Decimal("100"), Decimal("10"))
    alternative = _scenario("higher-price", "alternative", Decimal("125"), Decimal("12"))
    first = compare_scenarios(_request(baseline, alternative))
    reversed_request = ScenarioComparisonRequest(
        comparison_id="sales-plan-comparison",
        version="1.0.0",
        scenarios=(alternative, baseline),
        sensitivity_dimensions=("price",),
    )

    second = compare_scenarios(reversed_request)

    assert first.comparison_sha256 == second.comparison_sha256
    assert first.baseline_scenario_id == second.baseline_scenario_id


def test_metric_version_mismatch_is_rejected() -> None:
    baseline = _scenario("baseline", "baseline", Decimal("100"), Decimal("10"))
    alternative = _scenario(
        "higher-price",
        "alternative",
        Decimal("125"),
        Decimal("12"),
        metric_result=_metric_result(Decimal("125"), metric_version="2.0.0"),
    )

    with pytest.raises(ValidationError, match="same metric and dimension keys"):
        _request(baseline, alternative)


def test_unit_mismatch_is_rejected_even_when_metric_ids_match() -> None:
    baseline = _scenario("baseline", "baseline", Decimal("100"), Decimal("10"))
    alternative = _scenario(
        "higher-price",
        "alternative",
        Decimal("125"),
        Decimal("12"),
        metric_result=_metric_result(Decimal("125"), unit="EUR", currency="EUR"),
    )

    with pytest.raises(
        ValidationError,
        match="compatible units, source schemas, and semantic versions",
    ):
        _request(baseline, alternative)



def test_source_schema_fingerprint_mismatch_is_rejected() -> None:
    baseline = _scenario("baseline", "baseline", Decimal("100"), Decimal("10"))
    alternative = _scenario(
        "higher-price",
        "alternative",
        Decimal("125"),
        Decimal("12"),
        metric_result=_metric_result(
            Decimal("125"), schema_fingerprint="9" * 64
        ),
    )

    with pytest.raises(ValidationError, match="source schemas"):
        _request(baseline, alternative)

def test_unsupported_constraint_must_be_explicitly_not_evaluated() -> None:
    with pytest.raises(ValidationError, match="unsupported constraints"):
        ScenarioConstraintAssessment(
            constraint_id="credit-limit",
            description="Credit exposure must remain below the approved limit.",
            support_status="unsupported",
            evaluation_status="satisfied",
            rationale="The evaluator does not implement this constraint.",
        )


def test_unsupported_constraint_is_visible_and_makes_comparison_partial() -> None:
    constraint = ScenarioConstraintAssessment(
        constraint_id="credit-limit",
        description="Credit exposure must remain below the approved limit.",
        support_status="unsupported",
        evaluation_status="not_evaluated",
        rationale="The evaluator does not implement this constraint.",
    )
    baseline = _scenario(
        "baseline",
        "baseline",
        Decimal("100"),
        Decimal("10"),
        constraint_state="assessed",
        constraints=(constraint,),
    )
    alternative = _scenario("higher-price", "alternative", Decimal("125"), Decimal("12"))

    comparison = compare_scenarios(_request(baseline, alternative))

    assert comparison.status == "partial"
    assert comparison.request.scenarios[0].constraints[0].support_status == "unsupported"


def test_unassessed_assumptions_are_explicit_and_make_comparison_partial() -> None:
    baseline = _scenario(
        "baseline",
        "baseline",
        Decimal("100"),
        Decimal("10"),
        assumption_state="not_assessed",
    )
    alternative = _scenario("higher-price", "alternative", Decimal("125"), Decimal("12"))

    comparison = compare_scenarios(_request(baseline, alternative))

    assert comparison.status == "partial"
    assert comparison.request.scenarios[0].assumption_state == "not_assessed"


def test_quantified_uncertainty_requires_a_valid_interval() -> None:
    with pytest.raises(ValidationError, match="lower bound"):
        ScenarioUncertainty(
            status="quantified",
            lower_bound=Decimal("10"),
            upper_bound=Decimal("5"),
            confidence_level=Decimal("0.95"),
            method="bootstrap",
            rationale="Bounded bootstrap interval.",
        )


def test_baseline_zero_has_explicit_relative_delta_status() -> None:
    baseline = _scenario("baseline", "baseline", Decimal("0"), Decimal("10"))
    alternative = _scenario("higher-price", "alternative", Decimal("5"), Decimal("12"))

    delta = compare_scenarios(_request(baseline, alternative)).metric_deltas[0]

    assert delta.absolute_delta == Decimal("5")
    assert delta.relative_delta is None
    assert delta.relative_delta_status == "baseline_zero"


def test_partial_metric_lineage_is_not_silently_reported_as_complete() -> None:
    baseline = _scenario("baseline", "baseline", Decimal("100"), Decimal("10"))
    alternative = _scenario(
        "higher-price",
        "alternative",
        Decimal("125"),
        Decimal("12"),
        metric_result=_metric_result(Decimal("125"), partial=True),
    )

    comparison = compare_scenarios(_request(baseline, alternative))

    assert comparison.status == "partial"
    assert comparison.metric_deltas[0].status == "partial"


def test_missing_sensitivity_parameter_is_rejected() -> None:
    baseline = _scenario("baseline", "baseline", Decimal("100"), Decimal("10"))
    alternative = _scenario("higher-price", "alternative", Decimal("125"), Decimal("12"))
    with pytest.raises(ValidationError, match="sensitivity dimension"):
        ScenarioComparisonRequest(
            comparison_id="sales-plan-comparison",
            version="1.0.0",
            scenarios=(baseline, alternative),
            sensitivity_dimensions=("discount_rate",),
        )



def test_metric_result_digest_mismatch_is_rejected() -> None:
    result = _metric_result(Decimal("100")).model_copy(
        update={"result_sha256": "0" * 64}
    )

    with pytest.raises(ValidationError, match="metric result digest"):
        ScenarioMetricObservation(
            metric_result=result,
            row_index=0,
            uncertainty=ScenarioUncertainty(
                status="not_quantified",
                rationale="No uncertainty interval was supplied.",
            ),
        )


def test_scenario_count_is_bounded() -> None:
    baseline = _scenario("baseline", "baseline", Decimal("100"), Decimal("10"))
    alternatives = tuple(
        _scenario(
            f"alternative-{index}",
            "alternative",
            Decimal(100 + index),
            Decimal(10 + index),
        )
        for index in range(12)
    )

    with pytest.raises(ValidationError, match="at most 12"):
        ScenarioComparisonRequest(
            comparison_id="bounded-comparison",
            version="1.0.0",
            scenarios=(baseline, *alternatives),
            sensitivity_dimensions=("price",),
        )


def test_comparison_digest_detects_output_tampering() -> None:
    baseline = _scenario("baseline", "baseline", Decimal("100"), Decimal("10"))
    alternative = _scenario("higher-price", "alternative", Decimal("125"), Decimal("12"))
    comparison = compare_scenarios(_request(baseline, alternative))
    tampered = comparison.model_dump(mode="python")
    tampered["comparison_sha256"] = "0" * 64

    with pytest.raises(ValidationError, match="digest does not match"):
        type(comparison).model_validate(tampered)



def test_comparison_rejects_tampered_metric_result_references() -> None:
    baseline = _scenario("baseline", "baseline", Decimal("100"), Decimal("10"))
    alternative = _scenario("higher-price", "alternative", Decimal("125"), Decimal("12"))
    comparison = compare_scenarios(_request(baseline, alternative))
    tampered = comparison.model_dump(mode="python")
    tampered["metric_deltas"][0]["baseline_metric_result_sha256"] = "0" * 64

    with pytest.raises(ValidationError, match="metric delta lineage references"):
        type(comparison).model_validate(tampered)


def test_comparison_rejects_tampered_sensitivity_result_references() -> None:
    baseline = _scenario("baseline", "baseline", Decimal("100"), Decimal("10"))
    alternative = _scenario("higher-price", "alternative", Decimal("125"), Decimal("12"))
    comparison = compare_scenarios(_request(baseline, alternative))
    tampered = comparison.model_dump(mode="python")
    tampered["sensitivity_summaries"][0]["points"][0]["metrics"][0][
        "metric_result_sha256"
    ] = "0" * 64

    with pytest.raises(ValidationError, match="sensitivity metric lineage references"):
        type(comparison).model_validate(tampered)

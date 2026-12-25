from datetime import UTC, datetime
from decimal import Decimal

import pytest

from d2d.core.contribution_analysis import (
    ContributionAnalysisError,
    analyze_metric_contributions,
)
from d2d.core.metric_evaluation import (
    MetricDimensionValue,
    MetricEntityLineage,
    MetricResult,
    MetricResultRow,
)
from d2d.core.semantic_model import MetricCalendar


def _result(
    *,
    dataset: str,
    rows: tuple[MetricResultRow, ...],
    dimensions: tuple[str, ...] = (),
    lineage_complete: bool = True,
    schema_fingerprint: str = "a" * 64,
) -> MetricResult:
    return MetricResult(
        metric_id="sales.net-revenue",
        metric_version="1.0.0",
        metric_definition_sha256="b" * 64,
        dataset_fingerprint=dataset,
        schema_fingerprint=schema_fingerprint,
        semantic_fingerprint="c" * 64,
        semantic_model_id="sales.semantic",
        semantic_model_version="1.0.0",
        quality_result_sha256="d" * 64,
        required_quality_rule_ids=("orders.required",),
        evidence_query_sha256="e" * 64,
        evidence_result_sha256="f" * 64,
        query_plan_sha256="1" * 64,
        captured_rows=10,
        output_bytes=128,
        source_id="erp",
        source_relation="main.orders",
        evidence_id=f"evidence-{dataset}",
        entity_lineage=MetricEntityLineage(
            canonical_entity_id="sales.order",
            mapping_id="mapping.orders.identity",
            source_relation="main.orders",
            source_key="order_id",
            canonical_key="order.id",
            transformation_reference_status="not_required",
        ),
        field_lineage=(),
        source_record_refs_permitted=False,
        source_record_ref_count=0,
        lineage_complete=lineage_complete,
        missing_lineage=() if lineage_complete else ("field_lineage",),
        verification_state="complete" if lineage_complete else "partial",
        evaluated_at=datetime(2026, 1, 3, tzinfo=UTC),
        grain="one row per order",
        dimensions=dimensions,
        unit="currency",
        currency="USD",
        timezone="UTC",
        calendar=MetricCalendar.DAY,
        rows=rows,
        result_sha256="2" * 64,
    )


def _total(dataset: str, value: str, *, lineage_complete: bool = True) -> MetricResult:
    return _result(
        dataset=dataset,
        rows=(MetricResultRow(dimensions=(), value=Decimal(value)),),
        lineage_complete=lineage_complete,
    )


def _segments(dataset: str, values: dict[str, str]) -> MetricResult:
    return _result(
        dataset=dataset,
        dimensions=("region",),
        rows=tuple(
            MetricResultRow(
                dimensions=(MetricDimensionValue(attribute_id="region", value=region),),
                value=Decimal(value),
            )
            for region, value in values.items()
        ),
    )


def _analyze(
    baseline_total: MetricResult,
    comparison_total: MetricResult,
    baseline_segments: MetricResult,
    comparison_segments: MetricResult,
    *,
    population_policy: str = "require_match",
):
    return analyze_metric_contributions(
        baseline_total=baseline_total,
        comparison_total=comparison_total,
        baseline_segments=baseline_segments,
        comparison_segments=comparison_segments,
        segment_dimensions=("region",),
        additivity_assumption="sum",
        partition_assumption="disjoint_exhaustive",
        baseline_window="2026-Q1",
        comparison_window="2026-Q2",
        population_policy=population_policy,  # type: ignore[arg-type]
    )


def test_decomposes_metric_delta_and_preserves_evidence_references():
    result = _analyze(
        _total("a" * 64, "100"),
        _total("b" * 64, "130"),
        _segments("a" * 64, {"north": "60", "south": "40"}),
        _segments("b" * 64, {"north": "75", "south": "45"}),
    )

    assert result.status == "complete"
    assert result.total_change == Decimal("30")
    assert result.relative_change == Decimal("0.3")
    assert {item.dimensions[0].value: item.contribution for item in result.drivers} == {
        "north": Decimal("15"),
        "south": Decimal("5"),
    }
    assert result.unexplained_residual == Decimal("10")
    assert len(result.evidence) == 4
    assert result.result_sha256


def test_changed_population_requires_explicit_zero_fill_and_is_partial():
    baseline_total = _total("a" * 64, "100")
    comparison_total = _total("b" * 64, "110")
    baseline_segments = _segments("a" * 64, {"north": "60", "south": "40"})
    comparison_segments = _segments("b" * 64, {"north": "70", "east": "40"})

    abstained = _analyze(baseline_total, comparison_total, baseline_segments, comparison_segments)
    assert abstained.status == "abstained"
    assert abstained.drivers == ()
    assert abstained.unexplained_residual is None

    result = _analyze(
        baseline_total,
        comparison_total,
        baseline_segments,
        comparison_segments,
        population_policy="zero_fill",
    )
    assert result.status == "partial"
    changes = {item.dimensions[0].value: item.population_change for item in result.drivers}
    assert changes == {"east": "entered", "north": "retained", "south": "exited"}


def test_zero_and_negative_baselines_do_not_emit_percentage_interpretation():
    result = _analyze(
        _total("a" * 64, "0"),
        _total("b" * 64, "10"),
        _segments("a" * 64, {"north": "0"}),
        _segments("b" * 64, {"north": "10"}),
    )
    assert result.drivers[0].share_of_total_change == Decimal("1")
    assert result.relative_change is None

    negative = _analyze(
        _total("a" * 64, "-10"),
        _total("b" * 64, "5"),
        _segments("a" * 64, {"north": "-10"}),
        _segments("b" * 64, {"north": "5"}),
    )
    assert negative.drivers[0].share_of_total_change == Decimal("1")
    assert negative.relative_change is None
    assert any("zero or negative" in item for item in negative.limitations)


def test_partial_lineage_and_incompatible_schema_are_rejected():
    with pytest.raises(ContributionAnalysisError, match="partial metric lineage"):
        _analyze(
            _total("a" * 64, "10", lineage_complete=False),
            _total("b" * 64, "20"),
            _segments("a" * 64, {"north": "10"}),
            _segments("b" * 64, {"north": "20"}),
        )

    incompatible = _result(
        dataset="b" * 64,
        rows=(MetricResultRow(dimensions=(), value=Decimal("20")),),
        schema_fingerprint="9" * 64,
    )
    with pytest.raises(ContributionAnalysisError, match="metadata differs"):
        _analyze(
            _total("a" * 64, "10"),
            incompatible,
            _segments("a" * 64, {"north": "10"}),
            _segments("b" * 64, {"north": "20"}),
        )


def test_missing_values_and_duplicate_segment_keys_fail_closed():
    missing = _result(
        dataset="b" * 64,
        dimensions=("region",),
        rows=(MetricResultRow(
            dimensions=(MetricDimensionValue(attribute_id="region", value="north"),),
            value=None,
        ),),
    )
    result = _analyze(
        _total("a" * 64, "10"),
        _total("b" * 64, "20"),
        _segments("a" * 64, {"north": "10"}),
        missing,
    )
    assert result.status == "abstained"
    assert result.drivers == ()
    assert result.unexplained_residual is None


def test_output_bound_is_enforced():
    with pytest.raises(ContributionAnalysisError, match="output exceeds"):
        analyze_metric_contributions(
            baseline_total=_total("a" * 64, "10"),
            comparison_total=_total("b" * 64, "20"),
            baseline_segments=_segments("a" * 64, {"north": "10"}),
            comparison_segments=_segments("b" * 64, {"north": "20"}),
            segment_dimensions=("region",),
            additivity_assumption="sum",
            partition_assumption="disjoint_exhaustive",
            baseline_window="2026-Q1",
            comparison_window="2026-Q2",
            max_output_bytes=1,
        )

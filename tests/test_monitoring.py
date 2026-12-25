import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from decimal import Decimal
from typing import Literal

import pytest

from d2d.core.metric_evaluation import (
    MetricDimensionValue,
    MetricEntityLineage,
    MetricResult,
    MetricResultRow,
)
from d2d.core.semantic_model import MetricCalendar
from d2d.monitoring import (
    MetricAlertManager,
    MetricBaseline,
    MetricObservation,
    SeasonalBaselineBucket,
    SQLiteMetricAlertStore,
    evaluate_metric_anomaly,
)


def _dt(hour: int = 10, minute: int = 30) -> datetime:
    return datetime(2026, 6, 1, hour, minute, tzinfo=UTC)


def _metric_result(
    value: str | None,
    *,
    dataset: str = "b" * 64,
    result_sha: str = "f" * 64,
    evaluated_at: datetime | None = None,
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
        captured_rows=1,
        output_bytes=64,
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
        lineage_complete=True,
        missing_lineage=(),
        verification_state="complete",
        evaluated_at=evaluated_at or _dt(),
        grain="one row per order",
        dimensions=("region",),
        unit="currency",
        currency="USD",
        timezone="UTC",
        calendar=MetricCalendar.DAY,
        rows=(
            MetricResultRow(
                dimensions=(MetricDimensionValue(attribute_id="region", value="north"),),
                value=None if value is None else Decimal(value),
            ),
        ),
        result_sha256=result_sha,
    )


def _baseline(
    *,
    version: str = "1.0.0",
    method: Literal["robust_mad", "seasonal_robust_mad"] = "robust_mad",
    sample_count: int = 36,
    evidence_id: str = "baseline-evidence",
) -> MetricBaseline:
    common: dict[str, Any] = dict(
        baseline_id="sales-baseline",
        version=version,
        metric_id="sales.net-revenue",
        metric_version="1.0.0",
        metric_definition_sha256="b" * 64,
        schema_fingerprint="a" * 64,
        semantic_fingerprint="c" * 64,
        source_id="erp",
        source_relation="main.orders",
        grain="one row per order",
        unit="currency",
        currency="USD",
        timezone="UTC",
        calendar=MetricCalendar.DAY,
        method=method,
        sample_count=sample_count,
        minimum_sample_count=12,
        warning_score=Decimal("3.5"),
        critical_score=Decimal("6.0"),
        baseline_window_start=datetime(2026, 1, 1, tzinfo=UTC),
        baseline_window_end=datetime(2026, 5, 1, tzinfo=UTC),
        valid_from=datetime(2026, 1, 1, tzinfo=UTC),
        valid_until=datetime(2027, 1, 1, tzinfo=UTC),
        dataset_fingerprint="9" * 64,
        evidence_id=evidence_id,
        evidence_query_sha256="7" * 64,
        evidence_result_sha256="8" * 64,
    )
    if method == "seasonal_robust_mad":
        return MetricBaseline(
            **common,
            seasonal_buckets=(
                SeasonalBaselineBucket(
                    bucket="monday",
                    center=Decimal("100"),
                    median_absolute_deviation=Decimal("2"),
                    sample_count=24,
                ),
            ),
        )
    return MetricBaseline(
        **common,
        center=Decimal("100"),
        median_absolute_deviation=Decimal("2"),
    )


def _observation(
    value: str | None,
    *,
    result_sha: str = "f" * 64,
    dataset: str = "b" * 64,
    observed_at: datetime | None = None,
    data_quality_status: Literal["passed", "warning", "failed", "unknown"] = "passed",
    seasonal_bucket: str | None = None,
    schema_fingerprint: str = "a" * 64,
) -> MetricObservation:
    when = observed_at or _dt()
    return MetricObservation(
        metric_result=_metric_result(
            value,
            dataset=dataset,
            result_sha=result_sha,
            evaluated_at=when,
            schema_fingerprint=schema_fingerprint,
        ),
        observed_at=when,
        expected_at=datetime(2026, 6, 1, 10, 0, tzinfo=UTC),
        deadline_at=datetime(2026, 6, 1, 12, 0, tzinfo=UTC),
        seasonal_bucket=seasonal_bucket,
        data_quality_status=data_quality_status,
    )


def test_robust_baseline_produces_evidence_bound_anomaly_and_normal_result():
    baseline = _baseline()
    anomaly = evaluate_metric_anomaly(baseline, _observation("130"))
    assert anomaly.decision == "anomaly"
    assert anomaly.severity == "critical"
    assert anomaly.direction == "above"
    assert anomaly.alert_id is not None
    assert anomaly.evidence_id.startswith("evidence-")
    assert anomaly.baseline_evidence_id == "baseline-evidence"

    normal = evaluate_metric_anomaly(baseline, _observation("101", result_sha="a" * 64))
    assert normal.decision == "normal"
    assert normal.severity is None
    assert normal.alert_id is None


def test_seasonal_baseline_uses_the_matching_bucket_only():
    baseline = _baseline(method="seasonal_robust_mad")
    matching = evaluate_metric_anomaly(
        baseline, _observation("130", seasonal_bucket="monday")
    )
    missing = evaluate_metric_anomaly(baseline, _observation("130"))
    unknown = evaluate_metric_anomaly(
        baseline, _observation("130", seasonal_bucket="tuesday")
    )
    assert matching.decision == "anomaly"
    assert missing.reason == "seasonal_bucket_missing"
    assert unknown.reason == "seasonal_baseline_missing"


def test_unknown_or_unsafe_baselines_and_observations_abstain():
    baseline = _baseline()
    insufficient = evaluate_metric_anomaly(
        _baseline(sample_count=5), _observation("130")
    )
    late = evaluate_metric_anomaly(
        baseline,
        _observation("130", observed_at=datetime(2026, 6, 1, 12, 1, tzinfo=UTC)),
    )
    missing = evaluate_metric_anomaly(baseline, _observation(None))
    quality = evaluate_metric_anomaly(
        baseline, _observation("130", data_quality_status="failed")
    )
    incompatible = evaluate_metric_anomaly(
        baseline, _observation("130", schema_fingerprint="7" * 64)
    )
    assert insufficient.reason == "insufficient_baseline"
    assert late.reason == "late_data"
    assert missing.reason == "missing_value"
    assert quality.reason == "data_quality_not_passed"
    assert incompatible.reason == "baseline_incompatible"


def test_zero_mad_and_absolute_thresholds_are_explicit():
    baseline = _baseline().model_copy(
        update={
            "median_absolute_deviation": Decimal("0"),
            "zero_mad_tolerance": Decimal("2"),
            "upper_bound": Decimal("110"),
        }
    )
    inside = evaluate_metric_anomaly(baseline, _observation("101"))
    outside = evaluate_metric_anomaly(baseline, _observation("120"))
    assert inside.decision == "normal"
    assert outside.decision == "anomaly"
    assert outside.severity == "critical"
    assert outside.robust_score is None


def test_alert_lifecycle_deduplicates_acknowledges_suppresses_and_recovers(tmp_path: Path):
    store = SQLiteMetricAlertStore(tmp_path / "alerts.sqlite")
    manager = MetricAlertManager(store)
    baseline = _baseline()

    first_observation = _observation("130", result_sha="1" * 64, dataset="1" * 64)
    first = manager.evaluate(baseline, first_observation)
    assert first.decision == "anomaly"
    assert first.alert_id is not None
    alert_id = first.alert_id
    alert = store.get_alert(alert_id)
    assert alert is not None
    assert alert.status == "open"
    assert alert.occurrence_count == 1
    assert alert.evidence_query_sha256 == "e" * 64
    assert alert.baseline_evidence_query_sha256 == "7" * 64
    assert [event.event_type for event in store.history(alert_id)] == ["opened"]

    no_decision = manager.evaluate(
        baseline, _observation(None, result_sha="9" * 64, dataset="9" * 64)
    )
    assert no_decision.decision == "no_decision"
    still_open = store.get_alert(alert_id)
    assert still_open is not None and still_open.status == "open"
    assert len(store.history(alert_id)) == 1

    manager.evaluate(baseline, first_observation)
    deduplicated = store.get_alert(alert_id)
    assert deduplicated is not None and deduplicated.occurrence_count == 1
    assert len(store.history(alert_id)) == 1

    repeated = manager.evaluate(
        baseline, _observation("132", result_sha="2" * 64, dataset="2" * 64)
    )
    assert repeated.alert_id is not None
    repeated_alert_id = repeated.alert_id
    alert = store.get_alert(repeated_alert_id)
    assert alert is not None
    assert alert.status == "open"
    assert alert.occurrence_count == 2

    store.acknowledge(
        alert_id,
        actor_id="host-operator-7",
        occurred_at=datetime(2026, 6, 1, 10, 40, tzinfo=UTC),
    )
    acknowledged = store.get_alert(alert_id)
    assert acknowledged is not None and acknowledged.status == "acknowledged"

    store.suppress(
        alert_id,
        actor_id="host-operator-7",
        until=datetime(2026, 6, 1, 11, 0, tzinfo=UTC),
        occurred_at=datetime(2026, 6, 1, 10, 45, tzinfo=UTC),
        reason="approved maintenance window",
    )
    suppressed = store.get_alert(alert_id)
    assert suppressed is not None and suppressed.status == "suppressed"

    manager.evaluate(
        baseline,
        _observation(
            "132",
            result_sha="3" * 64,
            dataset="3" * 64,
            observed_at=datetime(2026, 6, 1, 11, 1, tzinfo=UTC),
        ),
    )
    reopened = store.get_alert(alert_id)
    assert reopened is not None and reopened.status == "open"
    assert "suppression_expired" in [
        event.event_type for event in store.history(alert_id)
    ]

    manager.evaluate(
        baseline,
        _observation(
            "101",
            result_sha="4" * 64,
            dataset="4" * 64,
            observed_at=datetime(2026, 6, 1, 11, 10, tzinfo=UTC),
        ),
    )
    recovered = store.get_alert(alert_id)
    assert recovered is not None and recovered.status == "recovered"
    assert store.history(alert_id)[-1].event_type == "recovered"
    assert store.verify().valid
    backup = store.backup(tmp_path / "alerts-backup.sqlite")
    assert backup.records == len(store.history(alert_id))
    assert SQLiteMetricAlertStore(backup.path).verify().valid


def test_baseline_version_change_supersedes_old_alert(tmp_path: Path):
    store = SQLiteMetricAlertStore(tmp_path / "alerts.sqlite")
    manager = MetricAlertManager(store)
    first = manager.evaluate(
        _baseline(version="1.0.0"),
        _observation("130", result_sha="1" * 64, dataset="1" * 64),
    )
    second = manager.evaluate(
        _baseline(version="2.0.0", evidence_id="baseline-evidence-v2"),
        _observation("130", result_sha="2" * 64, dataset="2" * 64),
    )
    assert first.alert_id is not None and second.alert_id is not None
    assert first.alert_id != second.alert_id
    first_alert_id = first.alert_id
    superseded = store.get_alert(first_alert_id)
    assert superseded is not None and superseded.status == "recovered"
    assert store.history(first_alert_id)[-1].event_type == "baseline_superseded"
    current = store.get_alert(second.alert_id)
    assert current is not None and current.status == "open"


def test_alert_history_is_append_only_and_detects_tampering(tmp_path: Path):
    path = tmp_path / "alerts.sqlite"
    store = SQLiteMetricAlertStore(path)
    manager = MetricAlertManager(store)
    evaluation = manager.evaluate(
        _baseline(),
        _observation("130", result_sha="1" * 64, dataset="1" * 64),
    )
    assert evaluation.alert_id is not None
    assert store.verify().valid
    with sqlite3.connect(path) as connection:
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            connection.execute(
                "UPDATE metric_alert_history SET payload='{}' WHERE sequence=1"
            )
        connection.execute("DROP TRIGGER metric_alert_history_no_update")
        connection.execute(
            "UPDATE metric_alert_history SET record_sha256='0000000000000000000000000000000000000000000000000000000000000000' WHERE sequence=1"
        )
    report = store.verify()
    assert not report.valid
    assert report.error is not None
    assert "digest mismatch" in report.error


def test_normal_observation_under_new_baseline_supersedes_old_alert(tmp_path: Path):
    store = SQLiteMetricAlertStore(tmp_path / "alerts.sqlite")
    manager = MetricAlertManager(store)
    first = manager.evaluate(
        _baseline(version="1.0.0"),
        _observation("130", result_sha="1" * 64, dataset="1" * 64),
    )
    second = manager.evaluate(
        _baseline(version="2.0.0", evidence_id="baseline-evidence-v2"),
        _observation("101", result_sha="2" * 64, dataset="2" * 64),
    )
    assert first.alert_id is not None
    old_alert = store.get_alert(first.alert_id)
    assert old_alert is not None and old_alert.status == "recovered"
    assert old_alert.recovery_reason == "baseline_superseded"
    assert store.history(first.alert_id)[-1].event_type == "baseline_superseded"
    assert second.decision == "normal"

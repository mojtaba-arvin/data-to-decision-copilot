"""Deterministic, evidence-bound descriptive contribution analysis.

The calculation compares two explicitly supplied metric totals and their
segment-level results. It does not infer causality or validate a segment
partition; those assumptions are surfaced in the result.
"""
from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from d2d.core.metric_evaluation import MetricDimensionValue, MetricResult


class ContributionAnalysisError(ValueError):
    """Raised when metric results cannot be compared safely."""


class ContributionEvidenceReference(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    role: Literal["baseline_total", "comparison_total", "baseline_segments", "comparison_segments"]
    evidence_id: str
    query_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    result_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    dataset_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")


class ContributionDriver(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    dimensions: tuple[MetricDimensionValue, ...]
    baseline_value: Decimal
    comparison_value: Decimal
    contribution: Decimal
    population_change: Literal["retained", "entered", "exited"]
    share_of_total_change: Decimal | None


class ContributionAnalysisResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    metric_id: str
    metric_version: str
    metric_definition_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    semantic_model_id: str
    semantic_model_version: str
    semantic_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    schema_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    source_id: str
    source_relation: str
    baseline_dataset_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    comparison_dataset_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    baseline_window: str
    comparison_window: str
    segment_dimensions: tuple[str, ...]
    additivity_assumption: Literal["sum"]
    partition_assumption: Literal["disjoint_exhaustive"]
    unit: str | None
    currency: str | None
    baseline_total: Decimal
    comparison_total: Decimal
    total_change: Decimal
    relative_change: Decimal | None
    drivers: tuple[ContributionDriver, ...]
    unexplained_residual: Decimal | None
    status: Literal["complete", "partial", "abstained"]
    assumptions: tuple[str, ...]
    limitations: tuple[str, ...]
    evidence: tuple[ContributionEvidenceReference, ...]
    result_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


def _canonical(value: Any) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
        allow_nan=False,
    ).encode("utf-8")


def _result_key(result: MetricResult) -> tuple[str, ...]:
    return (
        result.metric_id,
        result.metric_version,
        result.metric_definition_sha256,
        result.semantic_model_id,
        result.semantic_model_version,
        result.semantic_fingerprint,
        result.schema_fingerprint,
        result.source_id,
        result.source_relation,
        result.grain,
        result.unit or "",
        result.currency or "",
        result.timezone or "",
        result.calendar.value,
    )


def _validate_comparable(
    baseline_total: MetricResult,
    comparison_total: MetricResult,
    baseline_segments: MetricResult,
    comparison_segments: MetricResult,
) -> None:
    results = (baseline_total, comparison_total, baseline_segments, comparison_segments)
    if any(not item.lineage_complete or item.verification_state != "complete" for item in results):
        raise ContributionAnalysisError("partial metric lineage cannot support contribution analysis")
    if len({_result_key(item) for item in results}) != 1:
        raise ContributionAnalysisError("metric, semantic, schema, source, grain, or unit metadata differs")
    if baseline_total.dataset_fingerprint != baseline_segments.dataset_fingerprint:
        raise ContributionAnalysisError("baseline totals and segments must use the same dataset snapshot")
    if comparison_total.dataset_fingerprint != comparison_segments.dataset_fingerprint:
        raise ContributionAnalysisError("comparison totals and segments must use the same dataset snapshot")
    if baseline_total.dimensions or comparison_total.dimensions:
        raise ContributionAnalysisError("total metric results must be ungrouped")
    if len(baseline_total.rows) != 1 or len(comparison_total.rows) != 1:
        raise ContributionAnalysisError("each total metric result must contain exactly one row")
    if baseline_total.rows[0].value is None or comparison_total.rows[0].value is None:
        raise ContributionAnalysisError("total metric values must be present")
    if baseline_segments.dimensions != comparison_segments.dimensions:
        raise ContributionAnalysisError("baseline and comparison segment dimensions differ")


def _segment_map(
    result: MetricResult,
    dimensions: tuple[str, ...],
    max_segments: int,
) -> dict[tuple[str, ...], tuple[tuple[MetricDimensionValue, ...], Decimal | None]]:
    if len(result.rows) > max_segments:
        raise ContributionAnalysisError("segment count exceeds the configured bound")
    available = set(result.dimensions)
    if not dimensions or len(dimensions) != len(set(dimensions)):
        raise ContributionAnalysisError("segment dimensions must be non-empty and unique")
    if not set(dimensions).issubset(available):
        raise ContributionAnalysisError("every segment dimension must be declared by the metric result")
    values: dict[tuple[str, ...], tuple[tuple[MetricDimensionValue, ...], Decimal | None]] = {}
    for row in result.rows:
        by_id = {item.attribute_id: item for item in row.dimensions}
        if len(by_id) != len(row.dimensions) or set(by_id) != available:
            raise ContributionAnalysisError("segment row dimensions do not match the declared metric dimensions")
        selected = tuple(by_id[item] for item in dimensions)
        key = tuple(_canonical(item.value).decode("utf-8") for item in selected)
        if key in values:
            raise ContributionAnalysisError("duplicate segment key makes the population ambiguous")
        values[key] = (selected, row.value)
    return values


def analyze_metric_contributions(
    *,
    baseline_total: MetricResult,
    comparison_total: MetricResult,
    baseline_segments: MetricResult,
    comparison_segments: MetricResult,
    segment_dimensions: tuple[str, ...],
    additivity_assumption: Literal["sum"],
    partition_assumption: Literal["disjoint_exhaustive"],
    baseline_window: str,
    comparison_window: str,
    population_policy: Literal["require_match", "zero_fill"] = "require_match",
    max_segments: int = 10_000,
    max_output_bytes: int = 8_000_000,
) -> ContributionAnalysisResult:
    """Decompose a metric delta into descriptive segment contributions.

    The caller must supply a SUM-like additive metric and declare segment
    dimensions that form a disjoint, exhaustive partition for both windows.
    The declaration is retained as an assumption, not represented as an
    independently verified fact. Missing segment keys are rejected by default;
    zero_fill treats them as entry/exit at zero and marks the result partial.
    """
    if additivity_assumption != "sum" or partition_assumption != "disjoint_exhaustive":
        raise ContributionAnalysisError("only an explicitly declared SUM metric over disjoint exhaustive segments is supported")
    if not baseline_window.strip() or not comparison_window.strip():
        raise ContributionAnalysisError("both comparison windows must be explicitly named")
    if baseline_window == comparison_window:
        raise ContributionAnalysisError("baseline and comparison windows must differ")
    if not 1 <= max_segments <= 100_000:
        raise ContributionAnalysisError("max_segments is outside the supported bound")
    if not 1 <= max_output_bytes <= 64_000_000:
        raise ContributionAnalysisError("max_output_bytes is outside the supported bound")
    _validate_comparable(
        baseline_total, comparison_total, baseline_segments, comparison_segments
    )
    baseline = _segment_map(baseline_segments, segment_dimensions, max_segments)
    comparison = _segment_map(comparison_segments, segment_dimensions, max_segments)
    if not baseline or not comparison:
        raise ContributionAnalysisError("both periods require at least one segment")
    if population_policy not in ("require_match", "zero_fill"):
        raise ContributionAnalysisError("unsupported population policy")
    baseline_keys = set(baseline)
    comparison_keys = set(comparison)
    changed_population = baseline_keys != comparison_keys
    abstained = changed_population and population_policy == "require_match"
    missing_segment_values = any(
        item[1] is None for item in (*baseline.values(), *comparison.values())
    )
    abstained = abstained or missing_segment_values

    baseline_value = baseline_total.rows[0].value
    comparison_value = comparison_total.rows[0].value
    assert baseline_value is not None and comparison_value is not None
    total_change = comparison_value - baseline_value
    drivers: list[ContributionDriver] = []
    if not abstained:
        for key in sorted(baseline_keys | comparison_keys):
            old = baseline.get(key)
            new = comparison.get(key)
            old_value = old[1] if old is not None else Decimal(0)
            new_value = new[1] if new is not None else Decimal(0)
            assert old_value is not None and new_value is not None
            contribution = new_value - old_value
            if new is not None:
                dimensions = new[0]
            elif old is not None:
                dimensions = old[0]
            else:
                raise ContributionAnalysisError("segment union unexpectedly contained an empty key")
            drivers.append(
                ContributionDriver(
                    dimensions=dimensions,
                    baseline_value=old_value,
                    comparison_value=new_value,
                    contribution=contribution,
                    population_change=(
                        "entered" if old is None else "exited" if new is None else "retained"
                    ),
                    share_of_total_change=(
                        contribution / total_change if total_change != 0 else None
                    ),
                )
            )
    explained_change = sum((item.contribution for item in drivers), Decimal(0))
    residual = None if abstained else total_change - explained_change
    assumptions = (
        "Caller declared a SUM aggregation across the selected segment dimensions.",
        "Caller declared the selected segment dimensions to be mutually exclusive and collectively exhaustive for each comparison window.",
        "Segment membership and zero-fill semantics are defined consistently across both windows.",
    )
    limitations = (
        "Contributions describe arithmetic change and do not establish causal effects.",
        "Partition and additivity assumptions are caller-declared and are not independently verified.",
        "No statistical uncertainty interval is estimated by this deterministic decomposition.",
    )
    if changed_population and population_policy == "zero_fill":
        limitations += ("Missing segment keys were treated as zero under the explicit zero_fill policy.",)
    if changed_population and population_policy == "require_match":
        limitations += ("Segment populations differ; decomposition was abstained rather than treating missing segments as zero.",)
    if missing_segment_values:
        limitations += ("At least one segment value is missing; decomposition was abstained.",)
    if baseline_value <= 0:
        limitations += ("Relative percentage change is not reported because the baseline is zero or negative.",)
    evidence_payload = [
        {
            "role": role,
            "evidence_id": item.evidence_id,
            "query_sha256": item.evidence_query_sha256,
            "result_sha256": item.evidence_result_sha256,
            "dataset_fingerprint": item.dataset_fingerprint,
        }
        for role, item in (
            ("baseline_total", baseline_total),
            ("comparison_total", comparison_total),
            ("baseline_segments", baseline_segments),
            ("comparison_segments", comparison_segments),
        )
    ]
    payload = {
        "metric_id": baseline_total.metric_id,
        "metric_version": baseline_total.metric_version,
        "metric_definition_sha256": baseline_total.metric_definition_sha256,
        "semantic_model_id": baseline_total.semantic_model_id,
        "semantic_model_version": baseline_total.semantic_model_version,
        "semantic_fingerprint": baseline_total.semantic_fingerprint,
        "schema_fingerprint": baseline_total.schema_fingerprint,
        "source_id": baseline_total.source_id,
        "source_relation": baseline_total.source_relation,
        "baseline_dataset_fingerprint": baseline_total.dataset_fingerprint,
        "comparison_dataset_fingerprint": comparison_total.dataset_fingerprint,
        "baseline_window": baseline_window,
        "comparison_window": comparison_window,
        "segment_dimensions": segment_dimensions,
        "additivity_assumption": additivity_assumption,
        "partition_assumption": partition_assumption,
        "unit": baseline_total.unit,
        "currency": baseline_total.currency,
        "baseline_total": baseline_value,
        "comparison_total": comparison_value,
        "total_change": total_change,
        "relative_change": total_change / baseline_value if baseline_value > 0 else None,
        "drivers": [item.model_dump(mode="json") for item in drivers],
        "unexplained_residual": residual,
        "status": "abstained" if abstained else "partial" if changed_population else "complete",
        "assumptions": assumptions,
        "limitations": limitations,
        "evidence": evidence_payload,
    }
    encoded_payload = _canonical(payload)
    if len(encoded_payload) > max_output_bytes:
        raise ContributionAnalysisError("contribution output exceeds the configured byte bound")
    digest = hashlib.sha256(encoded_payload).hexdigest()
    evidence_refs = tuple(
        ContributionEvidenceReference.model_validate(item) for item in evidence_payload
    )
    status: Literal["complete", "partial", "abstained"] = (
        "abstained" if abstained else "partial" if changed_population else "complete"
    )
    return ContributionAnalysisResult(
        metric_id=baseline_total.metric_id,
        metric_version=baseline_total.metric_version,
        metric_definition_sha256=baseline_total.metric_definition_sha256,
        semantic_model_id=baseline_total.semantic_model_id,
        semantic_model_version=baseline_total.semantic_model_version,
        semantic_fingerprint=baseline_total.semantic_fingerprint,
        schema_fingerprint=baseline_total.schema_fingerprint,
        source_id=baseline_total.source_id,
        source_relation=baseline_total.source_relation,
        baseline_dataset_fingerprint=baseline_total.dataset_fingerprint,
        comparison_dataset_fingerprint=comparison_total.dataset_fingerprint,
        baseline_window=baseline_window,
        comparison_window=comparison_window,
        segment_dimensions=segment_dimensions,
        additivity_assumption=additivity_assumption,
        partition_assumption=partition_assumption,
        unit=baseline_total.unit,
        currency=baseline_total.currency,
        baseline_total=baseline_value,
        comparison_total=comparison_value,
        total_change=total_change,
        relative_change=total_change / baseline_value if baseline_value > 0 else None,
        drivers=tuple(drivers),
        unexplained_residual=residual,
        status=status,
        assumptions=assumptions,
        limitations=limitations,
        evidence=evidence_refs,
        result_sha256=digest,
    )

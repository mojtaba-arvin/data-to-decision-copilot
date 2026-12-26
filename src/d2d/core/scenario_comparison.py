"""Versioned, deterministic scenario-comparison contracts.

This module compares already-evaluated metric results. It does not execute queries,
evaluate constraints, optimize, rank, or recommend scenarios.
"""

from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from d2d.core.contracts import DecisionAssumption
from d2d.core.metric_evaluation import (
    MetricDimensionValue,
    MetricResult,
    metric_result_digest,
    metric_result_fingerprint,
)

MAX_SCENARIOS = 12
MAX_INPUTS_PER_SCENARIO = 64
MAX_ASSUMPTIONS_PER_SCENARIO = 20
MAX_CONSTRAINTS_PER_SCENARIO = 32
MAX_METRICS_PER_SCENARIO = 32
MAX_SENSITIVITY_DIMENSIONS = 16
MAX_METRIC_ROWS_PER_RESULT = 2_000
MAX_TOTAL_METRIC_ROWS = 12_000
MAX_TOTAL_METRIC_OUTPUT_BYTES = 8_000_000
MAX_COMPARISON_BYTES = 4_000_000
MAX_EVIDENCE_IDS = 32

ScenarioScalar = Decimal | str | bool | None


def _canonical_json(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
        default=str,
    )


def _sha256(value: Any) -> str:
    return hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def _metric_key(observation: ScenarioMetricObservation) -> str:
    result = observation.metric_result
    row = result.rows[observation.row_index]
    return _canonical_json(
        {
            "metric_id": result.metric_id,
            "metric_version": result.metric_version,
            "metric_definition_sha256": result.metric_definition_sha256,
            "dimensions": [item.model_dump(mode="json") for item in row.dimensions],
        }
    )


class ScenarioParameter(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    parameter_id: str = Field(pattern=r"^[a-z][a-z0-9_.-]{1,127}$")
    status: Literal["provided", "unknown", "not_applicable"]
    value: ScenarioScalar
    unit: str | None = Field(default=None, max_length=64)
    origin: Literal["user_input", "source_evidence", "derived"]
    evidence_ids: tuple[str, ...] = Field(default=(), max_length=MAX_EVIDENCE_IDS)

    @model_validator(mode="after")
    def validate_parameter_state(self) -> ScenarioParameter:
        if self.status == "provided" and self.value is None:
            raise ValueError("provided scenario parameters require a value")
        if self.status != "provided" and self.value is not None:
            raise ValueError("unknown or inapplicable parameters cannot carry a value")
        if isinstance(self.value, Decimal) and not self.value.is_finite():
            raise ValueError("scenario parameter values must be finite")
        if isinstance(self.value, str) and len(self.value) > 1_000:
            raise ValueError("scenario parameter text exceeds its size limit")
        if self.origin in {"source_evidence", "derived"} and not self.evidence_ids:
            raise ValueError("evidence-derived parameters require evidence references")
        if len(self.evidence_ids) != len(set(self.evidence_ids)):
            raise ValueError("scenario parameter evidence references must be unique")
        return self


class ScenarioConstraintAssessment(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    constraint_id: str = Field(min_length=1, max_length=80)
    description: str = Field(min_length=1, max_length=1_000)
    support_status: Literal["supported", "unsupported"]
    evaluation_status: Literal["satisfied", "violated", "not_evaluated"]
    rationale: str = Field(min_length=1, max_length=1_000)
    evidence_ids: tuple[str, ...] = Field(default=(), max_length=MAX_EVIDENCE_IDS)

    @model_validator(mode="after")
    def validate_constraint_support(self) -> ScenarioConstraintAssessment:
        if self.support_status == "unsupported" and self.evaluation_status != "not_evaluated":
            raise ValueError("unsupported constraints must be explicitly not evaluated")
        if len(self.evidence_ids) != len(set(self.evidence_ids)):
            raise ValueError("constraint evidence references must be unique")
        return self


class ScenarioUncertainty(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    status: Literal["quantified", "not_quantified", "unknown"]
    lower_bound: Decimal | None = None
    upper_bound: Decimal | None = None
    confidence_level: Decimal | None = None
    method: str | None = Field(default=None, max_length=200)
    rationale: str = Field(min_length=1, max_length=1_000)
    evidence_ids: tuple[str, ...] = Field(default=(), max_length=MAX_EVIDENCE_IDS)

    @model_validator(mode="after")
    def validate_uncertainty(self) -> ScenarioUncertainty:
        if self.status == "quantified":
            if self.lower_bound is None or self.upper_bound is None:
                raise ValueError("quantified uncertainty requires lower and upper bounds")
            if self.lower_bound > self.upper_bound:
                raise ValueError("uncertainty lower bound cannot exceed its upper bound")
            if self.confidence_level is None or not (
                Decimal(0) < self.confidence_level <= Decimal(1)
            ):
                raise ValueError("quantified uncertainty requires a confidence level in (0, 1]")
            if not self.method:
                raise ValueError("quantified uncertainty requires a method")
            if not self.lower_bound.is_finite() or not self.upper_bound.is_finite():
                raise ValueError("uncertainty bounds must be finite")
        elif any(
            item is not None
            for item in (
                self.lower_bound,
                self.upper_bound,
                self.confidence_level,
                self.method,
            )
        ):
            raise ValueError("unquantified uncertainty cannot carry numeric bounds or a method")
        if len(self.evidence_ids) != len(set(self.evidence_ids)):
            raise ValueError("uncertainty evidence references must be unique")
        return self


class ScenarioMetricObservation(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    metric_result: MetricResult
    row_index: int = Field(ge=0, le=MAX_METRIC_ROWS_PER_RESULT - 1)
    uncertainty: ScenarioUncertainty

    @model_validator(mode="after")
    def validate_metric_observation(self) -> ScenarioMetricObservation:
        if self.row_index >= len(self.metric_result.rows):
            raise ValueError("scenario metric row index is outside the metric result")
        if len(self.metric_result.rows) > MAX_METRIC_ROWS_PER_RESULT:
            raise ValueError("scenario metric result exceeds its row limit")
        if self.metric_result.evaluated_at.tzinfo is None:
            raise ValueError("metric result timestamp must be timezone-aware")
        if metric_result_digest(self.metric_result) != self.metric_result.result_sha256:
            raise ValueError("metric result digest does not match its payload")
        row_dimension_ids = tuple(
            item.attribute_id for item in self.metric_result.rows[self.row_index].dimensions
        )
        if row_dimension_ids != self.metric_result.dimensions:
            raise ValueError("metric result row dimensions do not match its declared dimensions")
        return self


class Scenario(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    scenario_id: str = Field(pattern=r"^[a-z][a-z0-9_.-]{1,127}$")
    version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    label: str = Field(min_length=1, max_length=200)
    role: Literal["baseline", "alternative"]
    inputs: tuple[ScenarioParameter, ...] = Field(min_length=1, max_length=MAX_INPUTS_PER_SCENARIO)
    assumption_state: Literal["declared", "none_declared", "not_assessed"]
    assumptions: tuple[DecisionAssumption, ...] = Field(
        default=(), max_length=MAX_ASSUMPTIONS_PER_SCENARIO
    )
    constraint_state: Literal["assessed", "none_declared", "not_assessed"]
    constraints: tuple[ScenarioConstraintAssessment, ...] = Field(
        default=(), max_length=MAX_CONSTRAINTS_PER_SCENARIO
    )
    metrics: tuple[ScenarioMetricObservation, ...] = Field(
        min_length=1, max_length=MAX_METRICS_PER_SCENARIO
    )

    @model_validator(mode="after")
    def validate_scenario_contract(self) -> Scenario:
        parameter_ids = [item.parameter_id for item in self.inputs]
        if len(parameter_ids) != len(set(parameter_ids)):
            raise ValueError("scenario input parameter IDs must be unique")
        assumption_ids = [item.assumption_id for item in self.assumptions]
        if len(assumption_ids) != len(set(assumption_ids)):
            raise ValueError("scenario assumption IDs must be unique")
        constraint_ids = [item.constraint_id for item in self.constraints]
        if len(constraint_ids) != len(set(constraint_ids)):
            raise ValueError("scenario constraint IDs must be unique")
        if self.assumption_state == "declared" and not self.assumptions:
            raise ValueError("declared assumption state requires at least one assumption")
        if self.assumption_state != "declared" and self.assumptions:
            raise ValueError("assumptions require the declared assumption state")
        if self.constraint_state == "assessed" and not self.constraints:
            raise ValueError("assessed constraint state requires at least one constraint")
        if self.constraint_state != "assessed" and self.constraints:
            raise ValueError("constraints require the assessed constraint state")
        metric_keys = [_metric_key(item) for item in self.metrics]
        if len(metric_keys) != len(set(metric_keys)):
            raise ValueError("scenario metric observations must have unique metric/dimension keys")
        return self


class ScenarioComparisonRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: Literal[1] = 1
    comparison_id: str = Field(pattern=r"^[a-z][a-z0-9_.-]{1,127}$")
    version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    scenarios: tuple[Scenario, ...] = Field(min_length=2, max_length=MAX_SCENARIOS)
    sensitivity_dimensions: tuple[str, ...] = Field(max_length=MAX_SENSITIVITY_DIMENSIONS)

    @model_validator(mode="after")
    def validate_comparison_request(self) -> ScenarioComparisonRequest:
        scenario_ids = [item.scenario_id for item in self.scenarios]
        if len(scenario_ids) != len(set(scenario_ids)):
            raise ValueError("scenario IDs must be unique")
        if sum(item.role == "baseline" for item in self.scenarios) != 1:
            raise ValueError("scenario comparison requires exactly one baseline")
        sensitivity_ids = list(self.sensitivity_dimensions)
        if len(sensitivity_ids) != len(set(sensitivity_ids)):
            raise ValueError("sensitivity dimensions must be unique")

        baseline = next(item for item in self.scenarios if item.role == "baseline")
        baseline_metrics = {_metric_key(item): item for item in baseline.metrics}
        for scenario in self.scenarios:
            scenario_metrics = {_metric_key(item): item for item in scenario.metrics}
            if set(scenario_metrics) != set(baseline_metrics):
                raise ValueError("all scenarios must provide the same metric and dimension keys")
            parameter_ids = {item.parameter_id for item in scenario.inputs}
            if not set(sensitivity_ids).issubset(parameter_ids):
                raise ValueError("every sensitivity dimension must exist in every scenario")
            for key, baseline_observation in baseline_metrics.items():
                observation = scenario_metrics[key]
                baseline_result = baseline_observation.metric_result
                result = observation.metric_result
                if (
                    result.unit != baseline_result.unit
                    or result.currency != baseline_result.currency
                    or result.grain != baseline_result.grain
                    or result.timezone != baseline_result.timezone
                    or result.calendar != baseline_result.calendar
                    or result.dimensions != baseline_result.dimensions
                    or result.schema_fingerprint != baseline_result.schema_fingerprint
                    or result.semantic_model_id != baseline_result.semantic_model_id
                    or result.semantic_model_version != baseline_result.semantic_model_version
                    or result.semantic_fingerprint != baseline_result.semantic_fingerprint
                ):
                    raise ValueError(
                        "scenario metrics must use compatible units, source schemas, "
                        "and semantic versions"
                    )

        total_rows = sum(
            len(item.metric_result.rows)
            for scenario in self.scenarios
            for item in scenario.metrics
        )
        total_output_bytes = sum(
            item.metric_result.output_bytes
            for scenario in self.scenarios
            for item in scenario.metrics
        )
        if total_rows > MAX_TOTAL_METRIC_ROWS:
            raise ValueError("scenario comparison exceeds its total metric-row limit")
        if total_output_bytes > MAX_TOTAL_METRIC_OUTPUT_BYTES:
            raise ValueError("scenario comparison exceeds its metric-output byte limit")
        request_size = len(_canonical_json(self.model_dump(mode="json")).encode("utf-8"))
        if request_size > MAX_COMPARISON_BYTES:
            raise ValueError("scenario comparison request exceeds its serialized size limit")
        return self


class ScenarioMetricDelta(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    alternative_scenario_id: str
    metric_id: str
    metric_version: str
    metric_definition_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    dimensions: tuple[MetricDimensionValue, ...]
    unit: str | None
    currency: str | None
    baseline_value: Decimal | None
    alternative_value: Decimal | None
    absolute_delta: Decimal | None
    relative_delta: Decimal | None
    relative_delta_status: Literal["available", "baseline_zero", "not_comparable"]
    status: Literal["comparable", "partial", "not_comparable"]
    baseline_metric_result_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    alternative_metric_result_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    baseline_metric_result_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    alternative_metric_result_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    baseline_dataset_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    alternative_dataset_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    baseline_evidence_result_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    alternative_evidence_result_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    baseline_uncertainty: ScenarioUncertainty
    alternative_uncertainty: ScenarioUncertainty


class ScenarioSensitivityMetricValue(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    metric_id: str
    metric_version: str
    metric_definition_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    dimensions: tuple[MetricDimensionValue, ...]
    value: Decimal | None
    unit: str | None
    currency: str | None
    metric_result_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    metric_result_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    uncertainty: ScenarioUncertainty


class ScenarioSensitivityPoint(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    scenario_id: str
    parameter: ScenarioParameter
    metrics: tuple[ScenarioSensitivityMetricValue, ...] = Field(
        max_length=MAX_METRICS_PER_SCENARIO
    )


class ScenarioSensitivitySummary(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    parameter_id: str
    points: tuple[ScenarioSensitivityPoint, ...] = Field(
        min_length=2, max_length=MAX_SCENARIOS
    )


def _normalized_request_payload(request: ScenarioComparisonRequest) -> dict[str, Any]:
    scenarios: list[dict[str, Any]] = []
    for scenario in sorted(request.scenarios, key=lambda item: item.scenario_id):
        metrics = [
            {
                "metric_result_fingerprint": metric_result_fingerprint(
                    observation.metric_result
                ),
                "row_index": observation.row_index,
                "uncertainty": observation.uncertainty.model_dump(mode="json"),
            }
            for observation in sorted(scenario.metrics, key=_metric_key)
        ]
        scenarios.append(
            {
                "scenario_id": scenario.scenario_id,
                "version": scenario.version,
                "label": scenario.label,
                "role": scenario.role,
                "inputs": [
                    item.model_dump(mode="json")
                    for item in sorted(scenario.inputs, key=lambda item: item.parameter_id)
                ],
                "assumption_state": scenario.assumption_state,
                "assumptions": [
                    item.model_dump(mode="json")
                    for item in sorted(
                        scenario.assumptions, key=lambda item: item.assumption_id
                    )
                ],
                "constraint_state": scenario.constraint_state,
                "constraints": [
                    item.model_dump(mode="json")
                    for item in sorted(
                        scenario.constraints, key=lambda item: item.constraint_id
                    )
                ],
                "metrics": metrics,
            }
        )
    return {
        "schema_version": request.schema_version,
        "comparison_id": request.comparison_id,
        "version": request.version,
        "sensitivity_dimensions": sorted(request.sensitivity_dimensions),
        "scenarios": scenarios,
    }


def _comparison_digest(comparison: ScenarioComparison) -> str:
    metric_deltas: list[dict[str, Any]] = [
        item.model_dump(
            mode="json",
            exclude={
                "baseline_metric_result_sha256",
                "alternative_metric_result_sha256",
            },
        )
        for item in sorted(
            comparison.metric_deltas,
            key=lambda item: (
                item.alternative_scenario_id,
                item.metric_id,
                item.metric_version,
                _canonical_json(
                    [dimension.model_dump(mode="json") for dimension in item.dimensions]
                ),
            ),
        )
    ]
    sensitivity_summaries: list[dict[str, Any]] = []
    for summary in sorted(
        comparison.sensitivity_summaries, key=lambda item: item.parameter_id
    ):
        points: list[dict[str, Any]] = []
        for point in sorted(summary.points, key=lambda item: item.scenario_id):
            metrics: list[dict[str, Any]] = [
                item.model_dump(mode="json", exclude={"metric_result_sha256"})
                for item in sorted(
                    point.metrics,
                    key=lambda item: (
                        item.metric_id,
                        item.metric_version,
                        _canonical_json(
                            [dimension.model_dump(mode="json") for dimension in item.dimensions]
                        ),
                    ),
                )
            ]
            points.append(
                {
                    "scenario_id": point.scenario_id,
                    "parameter": point.parameter.model_dump(mode="json"),
                    "metrics": metrics,
                }
            )
        sensitivity_summaries.append(
            {"parameter_id": summary.parameter_id, "points": points}
        )
    return _sha256(
        {
            "request": _normalized_request_payload(comparison.request),
            "baseline_scenario_id": comparison.baseline_scenario_id,
            "status": comparison.status,
            "metric_deltas": metric_deltas,
            "sensitivity_summaries": sensitivity_summaries,
        }
    )


def _comparison_status(
    request: ScenarioComparisonRequest,
    metric_deltas: tuple[ScenarioMetricDelta, ...] | list[ScenarioMetricDelta],
) -> Literal["complete", "partial"]:
    partial = any(
        scenario.assumption_state == "not_assessed"
        or scenario.constraint_state == "not_assessed"
        or any(
            constraint.support_status == "unsupported"
            or constraint.evaluation_status == "not_evaluated"
            for constraint in scenario.constraints
        )
        or any(
            observation.metric_result.verification_state == "partial"
            or observation.metric_result.rows[observation.row_index].value is None
            for observation in scenario.metrics
        )
        for scenario in request.scenarios
    ) or any(item.status != "comparable" for item in metric_deltas)
    return "partial" if partial else "complete"


def _delta_key(delta: ScenarioMetricDelta) -> str:
    return _canonical_json(
        {
            "metric_id": delta.metric_id,
            "metric_version": delta.metric_version,
            "metric_definition_sha256": delta.metric_definition_sha256,
            "dimensions": [item.model_dump(mode="json") for item in delta.dimensions],
        }
    )


def _sensitivity_metric_key(metric: ScenarioSensitivityMetricValue) -> str:
    return _canonical_json(
        {
            "metric_id": metric.metric_id,
            "metric_version": metric.metric_version,
            "metric_definition_sha256": metric.metric_definition_sha256,
            "dimensions": [
                item.model_dump(mode="json") for item in metric.dimensions
            ],
        }
    )


class ScenarioComparison(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: Literal[1] = 1
    request: ScenarioComparisonRequest
    baseline_scenario_id: str
    status: Literal["complete", "partial"]
    metric_deltas: tuple[ScenarioMetricDelta, ...] = Field(
        max_length=(MAX_SCENARIOS - 1) * MAX_METRICS_PER_SCENARIO
    )
    sensitivity_summaries: tuple[ScenarioSensitivitySummary, ...] = Field(
        max_length=MAX_SENSITIVITY_DIMENSIONS
    )
    comparison_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def validate_comparison_digest(self) -> ScenarioComparison:
        expected_baseline = next(
            item.scenario_id for item in self.request.scenarios if item.role == "baseline"
        )
        if self.baseline_scenario_id != expected_baseline:
            raise ValueError("comparison baseline must match the request baseline")
        expected_delta_count = (len(self.request.scenarios) - 1) * len(
            next(item for item in self.request.scenarios if item.role == "baseline").metrics
        )
        if len(self.metric_deltas) != expected_delta_count:
            raise ValueError("comparison must include every alternative/metric delta")
        expected_delta_keys = {
            (scenario.scenario_id, _metric_key(observation))
            for scenario in self.request.scenarios
            if scenario.role == "alternative"
            for observation in next(
                item for item in self.request.scenarios if item.role == "baseline"
            ).metrics
        }
        actual_delta_keys = {
            (item.alternative_scenario_id, _delta_key(item))
            for item in self.metric_deltas
        }
        if actual_delta_keys != expected_delta_keys:
            raise ValueError("comparison metric deltas do not match the request scenarios")
        if self.status != _comparison_status(self.request, self.metric_deltas):
            raise ValueError(
                "comparison status must expose incomplete assumptions, constraints, or metrics"
            )
        expected_sensitivity_ids = set(self.request.sensitivity_dimensions)
        actual_sensitivity_ids = {item.parameter_id for item in self.sensitivity_summaries}
        if (
            len(actual_sensitivity_ids) != len(self.sensitivity_summaries)
            or actual_sensitivity_ids != expected_sensitivity_ids
        ):
            raise ValueError("comparison sensitivity summaries must match requested dimensions")
        scenario_by_id = {item.scenario_id: item for item in self.request.scenarios}
        for summary in self.sensitivity_summaries:
            point_ids = {item.scenario_id for item in summary.points}
            if len(point_ids) != len(summary.points) or point_ids != set(scenario_by_id):
                raise ValueError("sensitivity summaries must include every scenario")
            for point in summary.points:
                scenario = scenario_by_id[point.scenario_id]
                expected_parameter = next(
                    item for item in scenario.inputs if item.parameter_id == summary.parameter_id
                )
                if point.parameter != expected_parameter:
                    raise ValueError("sensitivity point parameter must match its scenario input")
                expected_metric_keys = {_metric_key(item) for item in scenario.metrics}
                actual_metric_keys = {_sensitivity_metric_key(item) for item in point.metrics}
                if (
                    len(actual_metric_keys) != len(point.metrics)
                    or actual_metric_keys != expected_metric_keys
                ):
                    raise ValueError("sensitivity metric values must match scenario metric outputs")
        baseline = next(
            item for item in self.request.scenarios if item.role == "baseline"
        )
        baseline_metric_map = {
            _metric_key(item): item for item in baseline.metrics
        }
        for delta in self.metric_deltas:
            key = _delta_key(delta)
            baseline_observation = baseline_metric_map[key]
            alternative_scenario = scenario_by_id[delta.alternative_scenario_id]
            alternative_metric_map = {
                _metric_key(item): item for item in alternative_scenario.metrics
            }
            alternative_observation = alternative_metric_map[key]
            baseline_result = baseline_observation.metric_result
            alternative_result = alternative_observation.metric_result
            baseline_row = baseline_result.rows[baseline_observation.row_index]
            alternative_row = alternative_result.rows[alternative_observation.row_index]
            baseline_value = baseline_row.value
            alternative_value = alternative_row.value
            if baseline_value is None or alternative_value is None:
                expected_absolute_delta = None
                expected_relative_delta = None
                expected_relative_status = "not_comparable"
                expected_delta_status = "not_comparable"
            else:
                expected_absolute_delta = alternative_value - baseline_value
                if baseline_value == 0:
                    expected_relative_delta = None
                    expected_relative_status = "baseline_zero"
                else:
                    expected_relative_delta = (
                        expected_absolute_delta / abs(baseline_value)
                    )
                    expected_relative_status = "available"
                expected_delta_status = (
                    "partial"
                    if (
                        baseline_result.verification_state == "partial"
                        or alternative_result.verification_state == "partial"
                    )
                    else "comparable"
                )
            if (
                delta.baseline_metric_result_sha256 != baseline_result.result_sha256
                or delta.alternative_metric_result_sha256 != alternative_result.result_sha256
                or delta.baseline_metric_result_fingerprint
                != metric_result_fingerprint(baseline_result)
                or delta.alternative_metric_result_fingerprint
                != metric_result_fingerprint(alternative_result)
                or delta.baseline_dataset_fingerprint != baseline_result.dataset_fingerprint
                or delta.alternative_dataset_fingerprint
                != alternative_result.dataset_fingerprint
                or delta.baseline_evidence_result_sha256
                != baseline_result.evidence_result_sha256
                or delta.alternative_evidence_result_sha256
                != alternative_result.evidence_result_sha256
                or delta.baseline_uncertainty != baseline_observation.uncertainty
                or delta.alternative_uncertainty != alternative_observation.uncertainty
                or delta.baseline_value != baseline_value
                or delta.alternative_value != alternative_value
                or delta.absolute_delta != expected_absolute_delta
                or delta.relative_delta != expected_relative_delta
                or delta.relative_delta_status != expected_relative_status
                or delta.status != expected_delta_status
                or delta.unit != baseline_result.unit
                or delta.currency != baseline_result.currency
                or delta.dimensions != baseline_row.dimensions
            ):
                raise ValueError(
                    "metric delta lineage references or values do not match request metric results"
                )
        for summary in self.sensitivity_summaries:
            for point in summary.points:
                scenario = scenario_by_id[point.scenario_id]
                scenario_metric_map = {
                    _metric_key(item): item for item in scenario.metrics
                }
                for metric in point.metrics:
                    observation = scenario_metric_map[_sensitivity_metric_key(metric)]
                    result = observation.metric_result
                    row = result.rows[observation.row_index]
                    if (
                        metric.metric_result_sha256 != result.result_sha256
                        or metric.metric_result_fingerprint
                        != metric_result_fingerprint(result)
                        or metric.value != row.value
                        or metric.unit != result.unit
                        or metric.currency != result.currency
                        or metric.uncertainty != observation.uncertainty
                    ):
                        raise ValueError(
                            "sensitivity metric lineage references do not match "
                            "scenario metric results"
                        )
        if _comparison_digest(self) != self.comparison_sha256:
            raise ValueError("scenario comparison digest does not match its payload")
        return self


def _parameter_sort_key(parameter: ScenarioParameter, scenario_id: str) -> tuple[Any, ...]:
    if parameter.status != "provided":
        return (1, parameter.status, scenario_id)
    value = parameter.value
    if isinstance(value, Decimal):
        return (0, 0, value, scenario_id)
    if isinstance(value, bool):
        return (0, 1, int(value), scenario_id)
    return (0, 2, str(value).casefold(), scenario_id)


def compare_scenarios(request: ScenarioComparisonRequest) -> ScenarioComparison:
    """Compare explicit scenario outputs without selecting or optimizing an alternative."""
    normalized_scenarios = tuple(
        scenario.model_copy(
            update={
                "inputs": tuple(sorted(scenario.inputs, key=lambda item: item.parameter_id)),
                "assumptions": tuple(
                    sorted(scenario.assumptions, key=lambda item: item.assumption_id)
                ),
                "constraints": tuple(
                    sorted(scenario.constraints, key=lambda item: item.constraint_id)
                ),
                "metrics": tuple(sorted(scenario.metrics, key=_metric_key)),
            }
        )
        for scenario in sorted(request.scenarios, key=lambda item: item.scenario_id)
    )
    normalized_request = request.model_copy(
        update={
            "scenarios": normalized_scenarios,
            "sensitivity_dimensions": tuple(sorted(request.sensitivity_dimensions)),
        }
    )
    baseline = next(
        item for item in normalized_request.scenarios if item.role == "baseline"
    )
    alternatives = tuple(
        item for item in normalized_request.scenarios if item.role == "alternative"
    )
    baseline_metrics = {_metric_key(item): item for item in baseline.metrics}
    metric_deltas: list[ScenarioMetricDelta] = []

    for alternative in alternatives:
        alternative_metrics = {_metric_key(item): item for item in alternative.metrics}
        for key in sorted(baseline_metrics):
            baseline_observation = baseline_metrics[key]
            alternative_observation = alternative_metrics[key]
            baseline_result = baseline_observation.metric_result
            alternative_result = alternative_observation.metric_result
            baseline_row = baseline_result.rows[baseline_observation.row_index]
            alternative_row = alternative_result.rows[alternative_observation.row_index]
            baseline_value = baseline_row.value
            alternative_value = alternative_row.value
            if baseline_value is None or alternative_value is None:
                absolute_delta = None
                relative_delta = None
                relative_status: Literal["available", "baseline_zero", "not_comparable"] = (
                    "not_comparable"
                )
                delta_status: Literal["comparable", "partial", "not_comparable"] = (
                    "not_comparable"
                )
            else:
                absolute_delta = alternative_value - baseline_value
                if baseline_value == 0:
                    relative_delta = None
                    relative_status = "baseline_zero"
                else:
                    relative_delta = absolute_delta / abs(baseline_value)
                    relative_status = "available"
                delta_status = (
                    "partial"
                    if (
                        baseline_result.verification_state == "partial"
                        or alternative_result.verification_state == "partial"
                    )
                    else "comparable"
                )
            metric_deltas.append(
                ScenarioMetricDelta(
                    alternative_scenario_id=alternative.scenario_id,
                    metric_id=baseline_result.metric_id,
                    metric_version=baseline_result.metric_version,
                    metric_definition_sha256=baseline_result.metric_definition_sha256,
                    dimensions=baseline_row.dimensions,
                    unit=baseline_result.unit,
                    currency=baseline_result.currency,
                    baseline_value=baseline_value,
                    alternative_value=alternative_value,
                    absolute_delta=absolute_delta,
                    relative_delta=relative_delta,
                    relative_delta_status=relative_status,
                    status=delta_status,
                    baseline_metric_result_sha256=baseline_result.result_sha256,
                    alternative_metric_result_sha256=alternative_result.result_sha256,
                    baseline_metric_result_fingerprint=metric_result_fingerprint(
                        baseline_result
                    ),
                    alternative_metric_result_fingerprint=metric_result_fingerprint(
                        alternative_result
                    ),
                    baseline_dataset_fingerprint=baseline_result.dataset_fingerprint,
                    alternative_dataset_fingerprint=alternative_result.dataset_fingerprint,
                    baseline_evidence_result_sha256=baseline_result.evidence_result_sha256,
                    alternative_evidence_result_sha256=alternative_result.evidence_result_sha256,
                    baseline_uncertainty=baseline_observation.uncertainty,
                    alternative_uncertainty=alternative_observation.uncertainty,
                )
            )

    sensitivity_summaries: list[ScenarioSensitivitySummary] = []
    for parameter_id in normalized_request.sensitivity_dimensions:
        points: list[ScenarioSensitivityPoint] = []
        scenario_parameters = [
            (
                scenario,
                next(item for item in scenario.inputs if item.parameter_id == parameter_id),
            )
            for scenario in normalized_request.scenarios
        ]
        for scenario, parameter in sorted(
            scenario_parameters,
            key=lambda item: _parameter_sort_key(item[1], item[0].scenario_id),
        ):
            metric_values = tuple(
                ScenarioSensitivityMetricValue(
                    metric_id=observation.metric_result.metric_id,
                    metric_version=observation.metric_result.metric_version,
                    metric_definition_sha256=observation.metric_result.metric_definition_sha256,
                    dimensions=observation.metric_result.rows[
                        observation.row_index
                    ].dimensions,
                    value=observation.metric_result.rows[observation.row_index].value,
                    unit=observation.metric_result.unit,
                    currency=observation.metric_result.currency,
                    metric_result_sha256=observation.metric_result.result_sha256,
                    metric_result_fingerprint=metric_result_fingerprint(
                        observation.metric_result
                    ),
                    uncertainty=observation.uncertainty,
                )
                for observation in scenario.metrics
            )
            points.append(
                ScenarioSensitivityPoint(
                    scenario_id=scenario.scenario_id,
                    parameter=parameter,
                    metrics=metric_values,
                )
            )
        sensitivity_summaries.append(
            ScenarioSensitivitySummary(
                parameter_id=parameter_id,
                points=tuple(points),
            )
        )

    status = _comparison_status(normalized_request, metric_deltas)

    provisional = ScenarioComparison.model_construct(
        request=normalized_request,
        baseline_scenario_id=baseline.scenario_id,
        status=status,
        metric_deltas=tuple(metric_deltas),
        sensitivity_summaries=tuple(sensitivity_summaries),
        comparison_sha256="0" * 64,
    )
    digest = _comparison_digest(provisional)
    return ScenarioComparison(
        request=normalized_request,
        baseline_scenario_id=baseline.scenario_id,
        status=status,
        metric_deltas=tuple(metric_deltas),
        sensitivity_summaries=tuple(sensitivity_summaries),
        comparison_sha256=digest,
    )

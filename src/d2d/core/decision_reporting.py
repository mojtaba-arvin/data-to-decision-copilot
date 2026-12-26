from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import re
from collections.abc import Iterator
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal, TextIO

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from d2d.core.contracts import (
    Confidence,
    DecisionAssumption,
    DecisionTrace,
    EvidenceBinding,
)
from d2d.core.decision_trace import decision_trace_digest
from d2d.core.metric_evaluation import (
    MetricDimensionValue,
    MetricResult,
    metric_result_digest,
    metric_result_fingerprint,
)
from d2d.core.scenario_comparison import (
    Scenario,
    ScenarioComparison,
    ScenarioConstraintAssessment,
    ScenarioMetricDelta,
    ScenarioMetricObservation,
)


ReportClassification = Literal["public", "internal", "restricted"]
ReportScalar = Decimal | str | bool | None
ReportAssumptionState = Literal["declared", "none_declared", "not_assessed"]
ReportLimitationState = Literal["declared", "none_known", "not_assessed"]

MAX_REPORT_MODEL_BYTES = 8_000_000
MAX_REPORT_METRICS = 1_000
MAX_REPORT_EVIDENCE = 5_000
MAX_REPORT_SCENARIO_COMPARISONS = 16
MAX_REPORT_ASSUMPTIONS = 20
MAX_REPORT_LIMITATIONS = 64
MAX_REPORT_DIMENSIONS = 16
MAX_REPORT_CLAIMS = 128
MAX_REPORT_TEXT_LENGTH = 2_000
MAX_REPORT_CSV_ROWS = 20_000
MAX_REPORT_EXPORT_BYTES = 8_000_000

_CLASSIFICATION_ORDER = {"public": 0, "internal": 1, "restricted": 2}
_SECRET_ASSIGNMENT = re.compile(
    r"(?i)\b(password|passwd|secret|token|api[_-]?key|authorization)\b\s*[:=]\s*[^\s,;]+"
)
_BEARER_TOKEN = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+")
_EMAIL_ADDRESS = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.IGNORECASE)
_WINDOWS_PATH = re.compile(r"(?i)\b[A-Z]:\\(?:[^\s,;]+)")
_POSIX_PATH = re.compile(
    r"(?<![\w.])/(?:home|Users|root|tmp|var|mnt|opt|srv|etc|private|Volumes)/[^\s,;]+"
)
_PHONE_NUMBER = re.compile(r"(?<!\w)(?:\+?\d[\d .()-]{7,}\d)(?!\w)")

CSV_HEADER = (
    "section",
    "record_type",
    "record_id",
    "parent_id",
    "label",
    "value",
    "unit",
    "status",
    "classification",
    "reference",
    "sha256",
    "redacted",
)


class ReportExportLimitError(ValueError):
    """Raised when a report export exceeds its configured row or byte limit."""


def sanitize_report_text(value: str, *, max_length: int = MAX_REPORT_TEXT_LENGTH) -> str:
    """Redact obvious secrets, contact details, and local paths from report text."""
    if not isinstance(value, str):
        raise TypeError("report text must be a string")
    sanitized = value.replace("\r\n", "\n").replace("\r", "\n").strip()
    sanitized = _BEARER_TOKEN.sub("Bearer [REDACTED_SECRET]", sanitized)
    sanitized = _SECRET_ASSIGNMENT.sub(r"\1=[REDACTED_SECRET]", sanitized)
    sanitized = _WINDOWS_PATH.sub("[REDACTED_PATH]", sanitized)
    sanitized = _POSIX_PATH.sub("[REDACTED_PATH]", sanitized)
    sanitized = _EMAIL_ADDRESS.sub("[REDACTED_CONTACT]", sanitized)
    sanitized = _PHONE_NUMBER.sub("[REDACTED_CONTACT]", sanitized)
    if len(sanitized) > max_length:
        raise ValueError(f"report text exceeds the {max_length}-character limit")
    return sanitized


def _canonical_json(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
        allow_nan=False,
    )


def _sha256(value: Any) -> str:
    return hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def _safe_dimension_value(value: Any) -> ReportScalar:
    if value is None or isinstance(value, (str, bool, Decimal)):
        return sanitize_report_text(value, max_length=256) if isinstance(value, str) else value
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("non-finite dimension values cannot be exported")
        return Decimal(str(value))
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    raise ValueError("unsupported dimension value type for a safe decision report")


def _visible(classification: ReportClassification, ceiling: Literal["public", "internal"]) -> bool:
    return _CLASSIFICATION_ORDER[classification] <= _CLASSIFICATION_ORDER[ceiling]


def _scalar_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, Decimal):
        return str(value)
    return str(value)


class ReportMetricDimension(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    attribute_id: str = Field(min_length=1, max_length=200)
    value: ReportScalar
    classification: ReportClassification = "internal"
    redacted: bool = False

    @field_validator("value", mode="before")
    @classmethod
    def sanitize_value(cls, value: Any) -> ReportScalar:
        return _safe_dimension_value(value)

    @model_validator(mode="after")
    def validate_redaction(self) -> ReportMetricDimension:
        if self.classification == "restricted" and (self.value is not None or not self.redacted):
            raise ValueError("restricted dimension values must be omitted and marked redacted")
        if self.redacted and self.value is not None:
            raise ValueError("redacted dimension values cannot retain their source value")
        return self

    @classmethod
    def from_dimension(
        cls,
        dimension: MetricDimensionValue,
        *,
        classification: ReportClassification,
    ) -> ReportMetricDimension:
        if classification == "restricted":
            return cls(
                attribute_id=dimension.attribute_id,
                value=None,
                classification=classification,
                redacted=True,
            )
        return cls(
            attribute_id=dimension.attribute_id,
            value=_safe_dimension_value(dimension.value),
            classification=classification,
        )


class ReportMetric(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    metric_id: str = Field(min_length=1, max_length=200)
    metric_version: str = Field(min_length=1, max_length=64)
    metric_definition_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    label: str = Field(min_length=1, max_length=200)
    value: Decimal | None
    unit: str | None
    currency: str | None
    dimensions: tuple[ReportMetricDimension, ...] = Field(max_length=MAX_REPORT_DIMENSIONS)
    classification: ReportClassification = "internal"
    redacted: bool = False
    metric_result_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    metric_result_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    dataset_fingerprint: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    schema_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    semantic_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    source_id: str | None = Field(default=None, min_length=1, max_length=200)
    evidence_id: str = Field(min_length=1, max_length=200)
    evidence_query_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    evidence_result_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @field_validator("label")
    @classmethod
    def sanitize_label(cls, value: str) -> str:
        return sanitize_report_text(value, max_length=200)

    @field_validator("source_id")
    @classmethod
    def sanitize_source_id(cls, value: str | None) -> str | None:
        return sanitize_report_text(value, max_length=200) if value is not None else None

    @model_validator(mode="after")
    def validate_redaction(self) -> ReportMetric:
        if self.classification == "restricted" and (
            self.value is not None
            or self.source_id is not None
            or self.dataset_fingerprint is not None
            or not self.redacted
        ):
            raise ValueError("restricted metric values and source identifiers must be omitted")
        if self.redacted and self.value is not None:
            raise ValueError("redacted metric values cannot retain their source value")
        dimension_ids = [item.attribute_id for item in self.dimensions]
        if len(set(dimension_ids)) != len(dimension_ids):
            raise ValueError("report metric dimension IDs must be unique")
        if tuple(sorted(self.dimensions, key=lambda item: item.attribute_id)) != self.dimensions:
            raise ValueError("report metric dimensions must use canonical ID order")
        return self

    @classmethod
    def from_metric_result(
        cls,
        result: MetricResult,
        *,
        row_index: int,
        label: str,
        classification: ReportClassification = "internal",
        dimension_classification: ReportClassification | None = None,
    ) -> ReportMetric:
        if metric_result_digest(result) != result.result_sha256:
            raise ValueError("metric result digest does not match the report source")
        if row_index < 0 or row_index >= len(result.rows):
            raise ValueError("metric result row index is out of range")
        row = result.rows[row_index]
        dimension_level = dimension_classification or classification
        return cls(
            metric_id=result.metric_id,
            metric_version=result.metric_version,
            metric_definition_sha256=result.metric_definition_sha256,
            label=label,
            value=row.value if classification != "restricted" else None,
            unit=result.unit,
            currency=result.currency,
            dimensions=tuple(
                sorted(
                    (
                        ReportMetricDimension.from_dimension(
                            item,
                            classification=dimension_level,
                        )
                        for item in row.dimensions
                    ),
                    key=lambda item: item.attribute_id,
                )
            ),
            classification=classification,
            redacted=classification == "restricted",
            metric_result_sha256=result.result_sha256,
            metric_result_fingerprint=metric_result_fingerprint(result),
            dataset_fingerprint=(
                result.dataset_fingerprint if classification != "restricted" else None
            ),
            schema_fingerprint=result.schema_fingerprint,
            semantic_fingerprint=result.semantic_fingerprint,
            source_id=result.source_id if classification != "restricted" else None,
            evidence_id=result.evidence_id,
            evidence_query_sha256=result.evidence_query_sha256,
            evidence_result_sha256=result.evidence_result_sha256,
        )


class ReportEvidenceReference(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    evidence_id: str = Field(min_length=1, max_length=200)
    query_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    result_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    source_id: str | None = Field(default=None, min_length=1, max_length=200)
    schema_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    dataset_fingerprint: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    data_version: str | None = Field(default=None, min_length=1, max_length=128)
    classification: ReportClassification = "internal"
    redacted: bool = False

    @field_validator("source_id", "data_version")
    @classmethod
    def sanitize_identifiers(cls, value: str | None) -> str | None:
        return sanitize_report_text(value, max_length=200) if value is not None else None

    @model_validator(mode="after")
    def validate_redaction(self) -> ReportEvidenceReference:
        if self.classification == "restricted" and (
            self.source_id is not None
            or self.dataset_fingerprint is not None
            or self.data_version is not None
            or not self.redacted
        ):
            raise ValueError("restricted evidence metadata must be omitted and marked redacted")
        if self.redacted and any(
            item is not None
            for item in (self.source_id, self.dataset_fingerprint, self.data_version)
        ):
            raise ValueError("redacted evidence metadata cannot retain restricted values")
        return self

    @classmethod
    def from_metric_result(
        cls,
        result: MetricResult,
        *,
        classification: ReportClassification = "internal",
    ) -> ReportEvidenceReference:
        if metric_result_digest(result) != result.result_sha256:
            raise ValueError("metric result digest does not match the evidence source")
        restricted = classification == "restricted"
        return cls(
            evidence_id=result.evidence_id,
            query_sha256=result.evidence_query_sha256,
            result_sha256=result.evidence_result_sha256,
            source_id=result.source_id if not restricted else None,
            schema_fingerprint=result.schema_fingerprint,
            dataset_fingerprint=result.dataset_fingerprint if not restricted else None,
            classification=classification,
            redacted=restricted,
        )

    @classmethod
    def from_binding(
        cls,
        binding: EvidenceBinding,
        *,
        classification: ReportClassification = "internal",
    ) -> ReportEvidenceReference:
        restricted = classification == "restricted"
        return cls(
            evidence_id=binding.evidence_id,
            query_sha256=binding.query_sha256,
            result_sha256=binding.result_sha256,
            source_id=binding.source_id if not restricted else None,
            schema_fingerprint=binding.schema_fingerprint,
            data_version=binding.data_version if not restricted else None,
            classification=classification,
            redacted=restricted,
        )


def merge_report_evidence(
    references: tuple[ReportEvidenceReference, ...] | list[ReportEvidenceReference],
) -> tuple[ReportEvidenceReference, ...]:
    """Merge matching evidence bindings without losing or weakening redaction."""
    merged: dict[str, ReportEvidenceReference] = {}
    for reference in references:
        existing = merged.get(reference.evidence_id)
        if existing is None:
            merged[reference.evidence_id] = reference
            continue
        for field_name in ("query_sha256", "result_sha256", "schema_fingerprint"):
            if getattr(existing, field_name) != getattr(reference, field_name):
                raise ValueError("conflicting evidence references share an evidence ID")
        for field_name in ("source_id", "dataset_fingerprint", "data_version"):
            left = getattr(existing, field_name)
            right = getattr(reference, field_name)
            if left is not None and right is not None and left != right:
                raise ValueError("conflicting evidence metadata share an evidence ID")
        classification: ReportClassification = max(
            (existing.classification, reference.classification),
            key=lambda item: _CLASSIFICATION_ORDER[item],
        )
        restricted = classification == "restricted"
        merged[reference.evidence_id] = ReportEvidenceReference(
            evidence_id=reference.evidence_id,
            query_sha256=existing.query_sha256,
            result_sha256=existing.result_sha256,
            source_id=(
                None if restricted else existing.source_id or reference.source_id
            ),
            schema_fingerprint=existing.schema_fingerprint,
            dataset_fingerprint=(
                None
                if restricted
                else existing.dataset_fingerprint or reference.dataset_fingerprint
            ),
            data_version=(
                None if restricted else existing.data_version or reference.data_version
            ),
            classification=classification,
            redacted=restricted,
        )
    return tuple(merged[key] for key in sorted(merged))


class ReportClaimReference(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    claim_id: str = Field(min_length=1, max_length=200)
    kind: str = Field(min_length=1, max_length=64)
    evidence_ids: tuple[str, ...] = Field(max_length=8)

    @model_validator(mode="after")
    def validate_evidence_ids(self) -> ReportClaimReference:
        if len(set(self.evidence_ids)) != len(self.evidence_ids):
            raise ValueError("claim evidence IDs must be unique")
        return self


class ReportDecisionTraceReference(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    trace_id: str = Field(min_length=1, max_length=200)
    trace_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    created_at: datetime
    planner_version: str = Field(min_length=1, max_length=64)
    policy_version: str = Field(min_length=1, max_length=64)
    decision_summary: str | None = Field(default=None, max_length=1_000)
    confidence: Confidence
    claim_references: tuple[ReportClaimReference, ...] = Field(max_length=MAX_REPORT_CLAIMS)
    evidence_ids: tuple[str, ...] = Field(min_length=1, max_length=MAX_REPORT_EVIDENCE)
    classification: ReportClassification = "internal"
    redacted: bool = False

    @field_validator("decision_summary")
    @classmethod
    def sanitize_summary(cls, value: str | None) -> str | None:
        return sanitize_report_text(value, max_length=1_000) if value is not None else None

    @model_validator(mode="after")
    def validate_trace_reference(self) -> ReportDecisionTraceReference:
        if self.created_at.tzinfo is None:
            raise ValueError("decision trace timestamps must be timezone-aware")
        if len(set(self.evidence_ids)) != len(self.evidence_ids):
            raise ValueError("decision trace evidence IDs must be unique")
        if self.classification == "restricted" and (
            self.decision_summary is not None or not self.redacted
        ):
            raise ValueError("restricted decision summaries must be omitted and marked redacted")
        if self.redacted and self.decision_summary is not None:
            raise ValueError("redacted decision summaries cannot retain source text")
        evidence_ids = set(self.evidence_ids)
        if any(
            not set(claim.evidence_ids).issubset(evidence_ids)
            for claim in self.claim_references
        ):
            raise ValueError("claim evidence references must be present in the decision trace")
        if (
            tuple(sorted(self.claim_references, key=lambda item: item.claim_id))
            != self.claim_references
        ):
            raise ValueError("claim references must use canonical ID order")
        if tuple(sorted(self.evidence_ids)) != self.evidence_ids:
            raise ValueError("decision trace evidence IDs must use canonical order")
        return self

    @classmethod
    def from_trace(
        cls,
        trace: DecisionTrace,
        *,
        classification: ReportClassification = "internal",
    ) -> ReportDecisionTraceReference:
        if decision_trace_digest(trace) != trace.trace_sha256:
            raise ValueError("decision trace digest does not match the report source")
        restricted = classification == "restricted"
        claims = tuple(
            sorted(
                (
                    ReportClaimReference(
                        claim_id=claim.claim_id,
                        kind=claim.kind.value,
                        evidence_ids=tuple(sorted(claim.evidence_ids)),
                    )
                    for claim in trace.claims
                ),
                key=lambda item: item.claim_id,
            )
        )
        return cls(
            trace_id=trace.trace_id,
            trace_sha256=trace.trace_sha256,
            created_at=trace.created_at,
            planner_version=trace.planner_version,
            policy_version=trace.policy_version,
            decision_summary=trace.decision.action if not restricted else None,
            confidence=trace.decision.confidence,
            claim_references=claims,
            evidence_ids=tuple(sorted(item.evidence_id for item in trace.evidence)),
            classification=classification,
            redacted=restricted,
        )


class ReportAssumption(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    assumption_id: str = Field(min_length=1, max_length=200)
    statement: str | None = Field(default=None, max_length=1_000)
    confidence: Confidence
    re_evaluation_condition: str | None = Field(default=None, max_length=1_000)
    classification: ReportClassification = "internal"
    redacted: bool = False

    @field_validator("statement", "re_evaluation_condition")
    @classmethod
    def sanitize_text(cls, value: str | None) -> str | None:
        return sanitize_report_text(value, max_length=1_000) if value is not None else None

    @model_validator(mode="after")
    def validate_redaction(self) -> ReportAssumption:
        if self.classification == "restricted" and (
            self.statement is not None
            or self.re_evaluation_condition is not None
            or not self.redacted
        ):
            raise ValueError("restricted assumption text must be omitted and marked redacted")
        if self.redacted and (
            self.statement is not None or self.re_evaluation_condition is not None
        ):
            raise ValueError("redacted assumptions cannot retain source text")
        if self.classification != "restricted" and self.statement is None:
            raise ValueError("non-restricted assumptions require a statement")
        return self

    @classmethod
    def from_decision_assumption(
        cls,
        assumption: DecisionAssumption,
        *,
        classification: ReportClassification = "internal",
    ) -> ReportAssumption:
        restricted = classification == "restricted"
        return cls(
            assumption_id=assumption.assumption_id,
            statement=assumption.statement if not restricted else None,
            confidence=assumption.confidence,
            re_evaluation_condition=(
                assumption.re_evaluation_condition if not restricted else None
            ),
            classification=classification,
            redacted=restricted,
        )


class ReportLimitation(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    limitation_id: str = Field(min_length=1, max_length=200)
    statement: str | None = Field(default=None, max_length=1_000)
    severity: Literal["info", "warning", "critical"] = "warning"
    classification: ReportClassification = "public"
    redacted: bool = False

    @field_validator("statement")
    @classmethod
    def sanitize_statement(cls, value: str | None) -> str | None:
        return sanitize_report_text(value, max_length=1_000) if value is not None else None

    @model_validator(mode="after")
    def validate_redaction(self) -> ReportLimitation:
        if self.classification == "restricted" and (
            self.statement is not None or not self.redacted
        ):
            raise ValueError("restricted limitation text must be omitted and marked redacted")
        if self.redacted and self.statement is not None:
            raise ValueError("redacted limitations cannot retain source text")
        if self.classification != "restricted" and self.statement is None:
            raise ValueError("non-restricted limitations require a statement")
        return self


class ReportConstraint(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    constraint_id: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=1_000)
    support_status: Literal["supported", "unsupported"]
    evaluation_status: Literal["satisfied", "violated", "not_evaluated"]
    rationale: str | None = Field(default=None, max_length=1_000)
    evidence_ids: tuple[str, ...] = Field(max_length=32)
    classification: ReportClassification = "internal"
    redacted: bool = False

    @field_validator("description", "rationale")
    @classmethod
    def sanitize_text(cls, value: str | None) -> str | None:
        return sanitize_report_text(value, max_length=1_000) if value is not None else None

    @model_validator(mode="after")
    def validate_redaction(self) -> ReportConstraint:
        if self.support_status == "unsupported" and self.evaluation_status != "not_evaluated":
            raise ValueError("unsupported constraints must remain explicitly not evaluated")
        if self.classification == "restricted" and (
            self.description is not None or self.rationale is not None or not self.redacted
        ):
            raise ValueError("restricted constraint text must be omitted and marked redacted")
        if self.redacted and (self.description is not None or self.rationale is not None):
            raise ValueError("redacted constraints cannot retain source text")
        if len(set(self.evidence_ids)) != len(self.evidence_ids):
            raise ValueError("constraint evidence IDs must be unique")
        return self

    @classmethod
    def from_constraint(
        cls,
        constraint: ScenarioConstraintAssessment,
        *,
        classification: ReportClassification = "internal",
    ) -> ReportConstraint:
        restricted = classification == "restricted"
        return cls(
            constraint_id=constraint.constraint_id,
            description=constraint.description if not restricted else None,
            support_status=constraint.support_status,
            evaluation_status=constraint.evaluation_status,
            rationale=constraint.rationale if not restricted else None,
            evidence_ids=tuple(sorted(constraint.evidence_ids)),
            classification=classification,
            redacted=restricted,
        )


class ReportScenarioContext(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    scenario_id: str = Field(min_length=1, max_length=128)
    version: str = Field(min_length=1, max_length=64)
    role: Literal["baseline", "alternative"]
    assumption_state: ReportAssumptionState
    assumptions: tuple[ReportAssumption, ...] = Field(max_length=MAX_REPORT_ASSUMPTIONS)
    constraint_state: Literal["assessed", "none_declared", "not_assessed"]
    constraints: tuple[ReportConstraint, ...] = Field(max_length=32)

    @model_validator(mode="after")
    def validate_context(self) -> ReportScenarioContext:
        if (self.assumption_state == "declared") != bool(self.assumptions):
            raise ValueError("scenario assumption state must match its declared assumptions")
        if self.assumption_state != "declared" and self.assumptions:
            raise ValueError("undeclared or unassessed scenario assumptions must remain empty")
        if (self.constraint_state == "assessed") != bool(self.constraints):
            raise ValueError("scenario constraint state must match its assessed constraints")
        if self.constraint_state != "assessed" and self.constraints:
            raise ValueError("unassessed or undeclared scenario constraints must remain empty")
        if len({item.assumption_id for item in self.assumptions}) != len(self.assumptions):
            raise ValueError("scenario assumption IDs must be unique")
        if len({item.constraint_id for item in self.constraints}) != len(self.constraints):
            raise ValueError("scenario constraint IDs must be unique")
        if tuple(sorted(self.assumptions, key=lambda item: item.assumption_id)) != self.assumptions:
            raise ValueError("scenario assumptions must use canonical ID order")
        if tuple(sorted(self.constraints, key=lambda item: item.constraint_id)) != self.constraints:
            raise ValueError("scenario constraints must use canonical ID order")
        return self

    @classmethod
    def from_scenario(
        cls,
        scenario: Scenario,
        *,
        classification: ReportClassification = "internal",
    ) -> ReportScenarioContext:
        return cls(
            scenario_id=scenario.scenario_id,
            version=scenario.version,
            role=scenario.role,
            assumption_state=scenario.assumption_state,
            assumptions=tuple(
                sorted(
                    (
                        ReportAssumption.from_decision_assumption(
                            item,
                            classification=classification,
                        )
                        for item in scenario.assumptions
                    ),
                    key=lambda item: item.assumption_id,
                )
            ),
            constraint_state=scenario.constraint_state,
            constraints=tuple(
                sorted(
                    (
                        ReportConstraint.from_constraint(
                            item,
                            classification=classification,
                        )
                        for item in scenario.constraints
                    ),
                    key=lambda item: item.constraint_id,
                )
            ),
        )


class ReportScenarioDelta(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    alternative_scenario_id: str = Field(min_length=1, max_length=128)
    metric_id: str = Field(min_length=1, max_length=200)
    metric_version: str = Field(min_length=1, max_length=64)
    metric_definition_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    dimensions: tuple[ReportMetricDimension, ...] = Field(max_length=MAX_REPORT_DIMENSIONS)
    baseline_value: Decimal | None
    alternative_value: Decimal | None
    absolute_delta: Decimal | None
    relative_delta: Decimal | None
    relative_delta_status: Literal["available", "baseline_zero", "not_comparable"]
    status: Literal["comparable", "partial", "not_comparable"]
    unit: str | None
    currency: str | None
    baseline_metric_result_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    alternative_metric_result_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    baseline_evidence_id: str = Field(min_length=1, max_length=200)
    alternative_evidence_id: str = Field(min_length=1, max_length=200)
    baseline_evidence_result_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    alternative_evidence_result_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    classification: ReportClassification = "internal"
    redacted: bool = False

    @model_validator(mode="after")
    def validate_redaction(self) -> ReportScenarioDelta:
        values = (
            self.baseline_value,
            self.alternative_value,
            self.absolute_delta,
            self.relative_delta,
        )
        if self.classification == "restricted" and (
            any(item is not None for item in values) or not self.redacted
        ):
            raise ValueError("restricted scenario values must be omitted and marked redacted")
        if self.redacted and any(item is not None for item in values):
            raise ValueError("redacted scenario values cannot retain source values")
        dimension_ids = [item.attribute_id for item in self.dimensions]
        if len(set(dimension_ids)) != len(dimension_ids):
            raise ValueError("scenario report dimension IDs must be unique")
        if tuple(sorted(self.dimensions, key=lambda item: item.attribute_id)) != self.dimensions:
            raise ValueError("scenario report dimensions must use canonical ID order")
        if not self.redacted:
            if self.baseline_value is None or self.alternative_value is None:
                if (
                    self.status != "not_comparable"
                    or self.absolute_delta is not None
                    or self.relative_delta is not None
                    or self.relative_delta_status != "not_comparable"
                ):
                    raise ValueError("missing scenario values must be explicitly not comparable")
            else:
                expected_absolute = self.alternative_value - self.baseline_value
                if self.absolute_delta != expected_absolute:
                    raise ValueError("scenario absolute delta does not match its values")
                if self.baseline_value == 0:
                    if (
                        self.relative_delta is not None
                        or self.relative_delta_status != "baseline_zero"
                    ):
                        raise ValueError("zero baseline requires an explicit relative-delta state")
                elif (
                    self.relative_delta != expected_absolute / abs(self.baseline_value)
                    or self.relative_delta_status != "available"
                ):
                    raise ValueError("scenario relative delta does not match its values")
                if self.status == "not_comparable":
                    raise ValueError("present scenario values cannot be marked not comparable")
        return self


class ReportScenarioComparisonReference(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    comparison_id: str = Field(min_length=1, max_length=128)
    version: str = Field(min_length=1, max_length=64)
    baseline_scenario_id: str = Field(min_length=1, max_length=128)
    status: Literal["complete", "partial"]
    comparison_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    scenarios: tuple[ReportScenarioContext, ...] = Field(min_length=2, max_length=12)
    deltas: tuple[ReportScenarioDelta, ...] = Field(min_length=1, max_length=352)
    sensitivity_dimensions: tuple[str, ...] = Field(max_length=16)
    evidence_ids: tuple[str, ...] = Field(max_length=MAX_REPORT_EVIDENCE)

    @model_validator(mode="after")
    def validate_comparison_reference(self) -> ReportScenarioComparisonReference:
        scenario_ids = [item.scenario_id for item in self.scenarios]
        if len(set(scenario_ids)) != len(scenario_ids):
            raise ValueError("report scenario IDs must be unique")
        baselines = [item for item in self.scenarios if item.role == "baseline"]
        if len(baselines) != 1 or baselines[0].scenario_id != self.baseline_scenario_id:
            raise ValueError("report comparison must reference exactly one matching baseline")
        alternative_ids = {
            item.scenario_id for item in self.scenarios if item.role == "alternative"
        }
        if any(item.alternative_scenario_id not in alternative_ids for item in self.deltas):
            raise ValueError("report deltas must reference declared alternative scenarios")
        if len(set(self.evidence_ids)) != len(self.evidence_ids):
            raise ValueError("report comparison evidence IDs must be unique")
        referenced_evidence_ids = {
            evidence_id
            for scenario in self.scenarios
            for constraint in scenario.constraints
            for evidence_id in constraint.evidence_ids
        }
        referenced_evidence_ids.update(
            evidence_id
            for delta in self.deltas
            for evidence_id in (
                delta.baseline_evidence_id,
                delta.alternative_evidence_id,
            )
        )
        if not referenced_evidence_ids.issubset(set(self.evidence_ids)):
            raise ValueError(
                "scenario context and delta evidence must be included in the comparison"
            )
        delta_keys = [
            (
                item.alternative_scenario_id,
                item.metric_id,
                item.metric_version,
                item.metric_definition_sha256,
                _canonical_json(
                    [dimension.model_dump(mode="json") for dimension in item.dimensions]
                ),
            )
            for item in self.deltas
        ]
        if len(set(delta_keys)) != len(delta_keys):
            raise ValueError("report scenario delta keys must be unique")
        if tuple(sorted(self.scenarios, key=lambda item: item.scenario_id)) != self.scenarios:
            raise ValueError("report scenarios must use canonical ID order")
        delta_order = tuple(
            sorted(
                self.deltas,
                key=lambda item: (
                    item.alternative_scenario_id,
                    item.metric_id,
                    item.metric_version,
                    _canonical_json(
                        [dimension.model_dump(mode="json") for dimension in item.dimensions]
                    ),
                ),
            )
        )
        if delta_order != self.deltas:
            raise ValueError("report scenario deltas must use canonical order")
        if tuple(sorted(set(self.sensitivity_dimensions))) != self.sensitivity_dimensions:
            raise ValueError("sensitivity dimensions must be unique and canonical")
        if tuple(sorted(self.evidence_ids)) != self.evidence_ids:
            raise ValueError("comparison evidence IDs must use canonical order")
        return self

    @classmethod
    def from_comparison(
        cls,
        comparison: ScenarioComparison,
        *,
        classification: ReportClassification = "internal",
    ) -> ReportScenarioComparisonReference:
        validated = ScenarioComparison.model_validate(comparison.model_dump(mode="python"))
        baseline = next(
            item for item in validated.request.scenarios if item.role == "baseline"
        )
        scenario_map = {
            item.scenario_id: item for item in validated.request.scenarios
        }
        contexts = tuple(
            sorted(
                (
                    ReportScenarioContext.from_scenario(
                        item,
                        classification=classification,
                    )
                    for item in validated.request.scenarios
                ),
                key=lambda item: item.scenario_id,
            )
        )
        deltas: list[ReportScenarioDelta] = []
        evidence_ids: set[str] = set()
        for scenario in validated.request.scenarios:
            evidence_ids.update(
                observation.metric_result.evidence_id for observation in scenario.metrics
            )
        for delta in validated.metric_deltas:
            alternative = scenario_map[delta.alternative_scenario_id]
            baseline_observation = _find_scenario_observation(baseline, delta)
            alternative_observation = _find_scenario_observation(alternative, delta)
            baseline_result = baseline_observation.metric_result
            alternative_result = alternative_observation.metric_result
            restricted = classification == "restricted"
            dimensions = tuple(
                sorted(
                    (
                        ReportMetricDimension.from_dimension(
                            item,
                            classification=classification,
                        )
                        for item in delta.dimensions
                    ),
                    key=lambda item: item.attribute_id,
                )
            )
            deltas.append(
                ReportScenarioDelta(
                    alternative_scenario_id=delta.alternative_scenario_id,
                    metric_id=delta.metric_id,
                    metric_version=delta.metric_version,
                    metric_definition_sha256=delta.metric_definition_sha256,
                    dimensions=dimensions,
                    baseline_value=delta.baseline_value if not restricted else None,
                    alternative_value=delta.alternative_value if not restricted else None,
                    absolute_delta=delta.absolute_delta if not restricted else None,
                    relative_delta=delta.relative_delta if not restricted else None,
                    relative_delta_status=delta.relative_delta_status,
                    status=delta.status,
                    unit=delta.unit,
                    currency=delta.currency,
                    baseline_metric_result_fingerprint=delta.baseline_metric_result_fingerprint,
                    alternative_metric_result_fingerprint=(
                        delta.alternative_metric_result_fingerprint
                    ),
                    baseline_evidence_id=baseline_result.evidence_id,
                    alternative_evidence_id=alternative_result.evidence_id,
                    baseline_evidence_result_sha256=baseline_result.evidence_result_sha256,
                    alternative_evidence_result_sha256=alternative_result.evidence_result_sha256,
                    classification=classification,
                    redacted=restricted,
                )
            )
        sorted_deltas = tuple(
            sorted(
                deltas,
                key=lambda item: (
                    item.alternative_scenario_id,
                    item.metric_id,
                    item.metric_version,
                    _canonical_json(
                    [dimension.model_dump(mode="json") for dimension in item.dimensions]
                ),
                ),
            )
        )
        return cls(
            comparison_id=validated.request.comparison_id,
            version=validated.request.version,
            baseline_scenario_id=validated.baseline_scenario_id,
            status=validated.status,
            comparison_sha256=validated.comparison_sha256,
            scenarios=contexts,
            deltas=sorted_deltas,
            sensitivity_dimensions=tuple(sorted(validated.request.sensitivity_dimensions)),
            evidence_ids=tuple(sorted(evidence_ids)),
        )


def _find_scenario_observation(
    scenario: Scenario,
    delta: ScenarioMetricDelta,
) -> ScenarioMetricObservation:
    for observation in scenario.metrics:
        result = observation.metric_result
        row = result.rows[observation.row_index]
        if (
            result.metric_id == delta.metric_id
            and result.metric_version == delta.metric_version
            and result.metric_definition_sha256 == delta.metric_definition_sha256
            and row.dimensions == delta.dimensions
        ):
            return observation
    raise ValueError("scenario metric observation for a comparison delta was not found")


class ReportSummary(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    overview: str | None = Field(default=None, max_length=MAX_REPORT_TEXT_LENGTH)
    overview_classification: ReportClassification = "public"
    overview_redacted: bool = False
    assumption_state: ReportAssumptionState
    assumptions: tuple[ReportAssumption, ...] = Field(max_length=MAX_REPORT_ASSUMPTIONS)
    limitation_state: ReportLimitationState
    limitations: tuple[ReportLimitation, ...] = Field(max_length=MAX_REPORT_LIMITATIONS)

    @field_validator("overview")
    @classmethod
    def sanitize_overview(cls, value: str | None) -> str | None:
        return sanitize_report_text(value) if value is not None else None

    @model_validator(mode="after")
    def validate_summary(self) -> ReportSummary:
        if (self.assumption_state == "declared") != bool(self.assumptions):
            raise ValueError("report assumption state must match its declared assumptions")
        if self.assumption_state != "declared" and self.assumptions:
            raise ValueError("undeclared or unassessed report assumptions must remain empty")
        if (self.limitation_state == "declared") != bool(self.limitations):
            raise ValueError("report limitation state must match its declared limitations")
        if self.limitation_state != "declared" and self.limitations:
            raise ValueError("unknown or unassessed report limitations must remain empty")
        if self.overview_classification == "restricted" and (
            self.overview is not None or not self.overview_redacted
        ):
            raise ValueError("restricted report overview must be omitted and marked redacted")
        if self.overview_redacted and self.overview is not None:
            raise ValueError("redacted report overview cannot retain source text")
        if self.overview_classification != "restricted" and self.overview is None:
            raise ValueError("non-restricted report overview is required")
        if len({item.assumption_id for item in self.assumptions}) != len(self.assumptions):
            raise ValueError("report assumption IDs must be unique")
        if len({item.limitation_id for item in self.limitations}) != len(self.limitations):
            raise ValueError("report limitation IDs must be unique")
        if tuple(sorted(self.assumptions, key=lambda item: item.assumption_id)) != self.assumptions:
            raise ValueError("report assumptions must use canonical ID order")
        if tuple(sorted(self.limitations, key=lambda item: item.limitation_id)) != self.limitations:
            raise ValueError("report limitations must use canonical ID order")
        return self


class DecisionReport(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: Literal[1] = 1
    report_id: str = Field(pattern=r"^[a-z][a-z0-9_.-]{1,127}$")
    version: str = Field(pattern=r"^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?$")
    title: str = Field(min_length=1, max_length=200)
    generated_at: datetime
    summary: ReportSummary
    metrics: tuple[ReportMetric, ...] = Field(min_length=1, max_length=MAX_REPORT_METRICS)
    evidence: tuple[ReportEvidenceReference, ...] = Field(
        min_length=1,
        max_length=MAX_REPORT_EVIDENCE,
    )
    decision_trace_state: Literal["present", "not_applicable", "not_available"]
    decision_trace: ReportDecisionTraceReference | None = None
    scenario_comparisons: tuple[ReportScenarioComparisonReference, ...] = Field(
        max_length=MAX_REPORT_SCENARIO_COMPARISONS
    )
    report_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @field_validator("title")
    @classmethod
    def sanitize_title(cls, value: str) -> str:
        return sanitize_report_text(value, max_length=200)

    @model_validator(mode="after")
    def validate_report(self) -> DecisionReport:
        if self.generated_at.tzinfo is None:
            raise ValueError("report generation timestamps must be timezone-aware")
        if (self.decision_trace_state == "present") != (self.decision_trace is not None):
            raise ValueError("decision trace state must match the supplied trace reference")
        if (
            self.decision_trace_state == "not_available"
            and self.summary.limitation_state != "declared"
        ):
            raise ValueError("an unavailable decision trace must be documented as a limitation")
        if len({item.evidence_id for item in self.evidence}) != len(self.evidence):
            raise ValueError("report evidence IDs must be unique")
        metric_keys = {
            (
                item.metric_id,
                item.metric_version,
                item.metric_definition_sha256,
                _canonical_json(
                    [dimension.model_dump(mode="json") for dimension in item.dimensions]
                ),
            )
            for item in self.metrics
        }
        if len(metric_keys) != len(self.metrics):
            raise ValueError("report metric keys must be unique")
        evidence_by_id = {item.evidence_id: item for item in self.evidence}
        for metric in self.metrics:
            evidence = evidence_by_id.get(metric.evidence_id)
            if evidence is None:
                raise ValueError("every report metric must reference included evidence")
            if (
                evidence.query_sha256 != metric.evidence_query_sha256
                or evidence.result_sha256 != metric.evidence_result_sha256
                or evidence.schema_fingerprint != metric.schema_fingerprint
                or (
                    evidence.source_id is not None
                    and metric.source_id is not None
                    and evidence.source_id != metric.source_id
                )
                or (
                    evidence.dataset_fingerprint is not None
                    and metric.dataset_fingerprint is not None
                    and evidence.dataset_fingerprint != metric.dataset_fingerprint
                )
            ):
                raise ValueError(
                    "report metric evidence metadata does not match its evidence reference"
                )
        evidence_ids = set(evidence_by_id)
        if self.decision_trace is not None:
            if not set(self.decision_trace.evidence_ids).issubset(evidence_ids):
                raise ValueError("decision trace evidence must be included in the report")
        for comparison in self.scenario_comparisons:
            if not set(comparison.evidence_ids).issubset(evidence_ids):
                raise ValueError("scenario comparison evidence must be included in the report")
            for delta in comparison.deltas:
                baseline_evidence = evidence_by_id.get(delta.baseline_evidence_id)
                alternative_evidence = evidence_by_id.get(delta.alternative_evidence_id)
                if (
                    baseline_evidence is None
                    or alternative_evidence is None
                    or baseline_evidence.result_sha256 != delta.baseline_evidence_result_sha256
                    or (
                        alternative_evidence.result_sha256
                        != delta.alternative_evidence_result_sha256
                    )
                ):
                    raise ValueError(
                        "scenario delta evidence references do not match report evidence"
                    )
        if tuple(sorted(self.metrics, key=_report_metric_key)) != self.metrics:
            raise ValueError("report metrics must use canonical order")
        if tuple(sorted(self.evidence, key=lambda item: item.evidence_id)) != self.evidence:
            raise ValueError("report evidence must use canonical ID order")
        comparison_ids = [item.comparison_id for item in self.scenario_comparisons]
        if len(set(comparison_ids)) != len(comparison_ids):
            raise ValueError("report scenario comparison IDs must be unique")
        for comparison in self.scenario_comparisons:
            for scenario in comparison.scenarios:
                for constraint in scenario.constraints:
                    if not set(constraint.evidence_ids).issubset(evidence_ids):
                        raise ValueError(
                            "scenario constraint evidence must be included in the report"
                        )
        if tuple(
            sorted(self.scenario_comparisons, key=lambda item: item.comparison_id)
        ) != self.scenario_comparisons:
            raise ValueError("scenario comparisons must use canonical ID order")
        serialized = _canonical_json(self.model_dump(mode="json", exclude={"report_sha256"}))
        if len(serialized.encode("utf-8")) > MAX_REPORT_MODEL_BYTES:
            raise ValueError("decision report exceeds the serialized model size limit")
        if decision_report_digest(self) != self.report_sha256:
            raise ValueError("decision report digest does not match its payload")
        return self


def _report_metric_key(metric: ReportMetric) -> tuple[str, str, str, str]:
    return (
        metric.metric_id,
        metric.metric_version,
        metric.metric_definition_sha256,
        _canonical_json([item.model_dump(mode="json") for item in metric.dimensions]),
    )


def decision_report_digest(report: DecisionReport) -> str:
    payload = report.model_dump(mode="json", exclude={"report_sha256"})
    return _sha256(payload)


def build_decision_report(
    *,
    report_id: str,
    version: str,
    title: str,
    generated_at: datetime,
    summary: ReportSummary,
    metrics: tuple[ReportMetric, ...] | list[ReportMetric],
    evidence: tuple[ReportEvidenceReference, ...] | list[ReportEvidenceReference],
    decision_trace_state: Literal["present", "not_applicable", "not_available"],
    decision_trace: ReportDecisionTraceReference | None = None,
    scenario_comparisons: tuple[ReportScenarioComparisonReference, ...]
    | list[ReportScenarioComparisonReference] = (),
) -> DecisionReport:
    normalized_summary = summary.model_copy(
        update={
            "assumptions": tuple(
                sorted(summary.assumptions, key=lambda item: item.assumption_id)
            ),
            "limitations": tuple(
                sorted(summary.limitations, key=lambda item: item.limitation_id)
            ),
        }
    )
    normalized_metrics = tuple(sorted(metrics, key=_report_metric_key))
    normalized_evidence = merge_report_evidence(list(evidence))
    normalized_comparisons = tuple(
        sorted(scenario_comparisons, key=lambda item: item.comparison_id)
    )
    provisional = DecisionReport.model_construct(
        schema_version=1,
        report_id=report_id,
        version=version,
        title=sanitize_report_text(title, max_length=200),
        generated_at=generated_at,
        summary=normalized_summary,
        metrics=normalized_metrics,
        evidence=normalized_evidence,
        decision_trace_state=decision_trace_state,
        decision_trace=decision_trace,
        scenario_comparisons=normalized_comparisons,
        report_sha256="0" * 64,
    )
    return DecisionReport(
        schema_version=1,
        report_id=report_id,
        version=version,
        title=provisional.title,
        generated_at=generated_at,
        summary=normalized_summary,
        metrics=normalized_metrics,
        evidence=normalized_evidence,
        decision_trace_state=decision_trace_state,
        decision_trace=decision_trace,
        scenario_comparisons=normalized_comparisons,
        report_sha256=decision_report_digest(provisional),
    )


class ReportExportPolicy(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    policy_id: str = Field(default="safe-default", pattern=r"^[a-z][a-z0-9_.-]{1,63}$")
    version: str = Field(default="1.0.0", pattern=r"^\d+\.\d+\.\d+$")
    classification_ceiling: Literal["public", "internal"] = "public"
    max_bytes: int = Field(default=4_000_000, ge=1, le=MAX_REPORT_EXPORT_BYTES)
    max_rows: int = Field(default=MAX_REPORT_CSV_ROWS, ge=3, le=MAX_REPORT_CSV_ROWS)


def _redact_text(
    value: str | None,
    *,
    classification: ReportClassification,
    policy: ReportExportPolicy,
    counter: dict[str, int],
) -> str | None:
    if value is None:
        return None
    if not _visible(classification, policy.classification_ceiling):
        counter["redacted_fields"] += 1
        return None
    return value


def _project_assumption(
    item: ReportAssumption,
    policy: ReportExportPolicy,
    counter: dict[str, int],
) -> dict[str, Any]:
    statement = _redact_text(
        item.statement,
        classification=item.classification,
        policy=policy,
        counter=counter,
    )
    condition = _redact_text(
        item.re_evaluation_condition,
        classification=item.classification,
        policy=policy,
        counter=counter,
    )
    redacted = item.redacted or (
        item.statement is not None and statement is None
    ) or (item.re_evaluation_condition is not None and condition is None)
    return {
        "assumption_id": item.assumption_id,
        "statement": statement,
        "confidence": item.confidence.value,
        "re_evaluation_condition": condition,
        "classification": item.classification,
        "redacted": redacted,
    }


def _project_limitation(
    item: ReportLimitation,
    policy: ReportExportPolicy,
    counter: dict[str, int],
) -> dict[str, Any]:
    statement = _redact_text(
        item.statement,
        classification=item.classification,
        policy=policy,
        counter=counter,
    )
    return {
        "limitation_id": item.limitation_id,
        "statement": statement,
        "severity": item.severity,
        "classification": item.classification,
        "redacted": item.redacted or (item.statement is not None and statement is None),
    }


def _project_constraint(
    item: ReportConstraint,
    policy: ReportExportPolicy,
    counter: dict[str, int],
) -> dict[str, Any]:
    description = _redact_text(
        item.description,
        classification=item.classification,
        policy=policy,
        counter=counter,
    )
    rationale = _redact_text(
        item.rationale,
        classification=item.classification,
        policy=policy,
        counter=counter,
    )
    return {
        "constraint_id": item.constraint_id,
        "description": description,
        "support_status": item.support_status,
        "evaluation_status": item.evaluation_status,
        "rationale": rationale,
        "evidence_ids": list(item.evidence_ids),
        "classification": item.classification,
        "redacted": item.redacted
        or (item.description is not None and description is None)
        or (item.rationale is not None and rationale is None),
    }


def _project_report(
    report: DecisionReport,
    policy: ReportExportPolicy,
) -> tuple[dict[str, Any], int]:
    counter = {"redacted_fields": 0}
    overview = _redact_text(
        report.summary.overview,
        classification=report.summary.overview_classification,
        policy=policy,
        counter=counter,
    )
    summary = {
        "overview": overview,
        "overview_classification": report.summary.overview_classification,
        "overview_redacted": report.summary.overview_redacted
        or (report.summary.overview is not None and overview is None),
        "assumption_state": report.summary.assumption_state,
        "assumptions": [
            _project_assumption(item, policy, counter)
            for item in report.summary.assumptions
        ],
        "limitation_state": report.summary.limitation_state,
        "limitations": [
            _project_limitation(item, policy, counter)
            for item in report.summary.limitations
        ],
    }
    metrics: list[dict[str, Any]] = []
    for item in report.metrics:
        visible = _visible(item.classification, policy.classification_ceiling)
        if not visible:
            counter["redacted_fields"] += sum(
                value is not None
                for value in (item.value, item.source_id, item.dataset_fingerprint)
            )
        dimensions: list[dict[str, Any]] = []
        for dimension in item.dimensions:
            dimension_visible = _visible(
                dimension.classification,
                policy.classification_ceiling,
            )
            if not dimension_visible and dimension.value is not None:
                counter["redacted_fields"] += 1
            dimensions.append(
                {
                    "attribute_id": dimension.attribute_id,
                    "value": dimension.value if dimension_visible else None,
                    "classification": dimension.classification,
                    "redacted": dimension.redacted
                    or (dimension.value is not None and not dimension_visible),
                }
            )
        metrics.append(
            {
                "metric_id": item.metric_id,
                "metric_version": item.metric_version,
                "metric_definition_sha256": item.metric_definition_sha256,
                "label": item.label,
                "value": item.value if visible else None,
                "unit": item.unit,
                "currency": item.currency,
                "dimensions": dimensions,
                "classification": item.classification,
                "redacted": item.redacted or (item.value is not None and not visible),
                "metric_result_sha256": item.metric_result_sha256,
                "metric_result_fingerprint": item.metric_result_fingerprint,
                "dataset_fingerprint": item.dataset_fingerprint if visible else None,
                "schema_fingerprint": item.schema_fingerprint,
                "semantic_fingerprint": item.semantic_fingerprint,
                "source_id": item.source_id if visible else None,
                "evidence_id": item.evidence_id,
                "evidence_query_sha256": item.evidence_query_sha256,
                "evidence_result_sha256": item.evidence_result_sha256,
            }
        )
    evidence: list[dict[str, Any]] = []
    for item in report.evidence:
        visible = _visible(item.classification, policy.classification_ceiling)
        if not visible:
            counter["redacted_fields"] += sum(
                value is not None
                for value in (item.source_id, item.dataset_fingerprint, item.data_version)
            )
        evidence.append(
            {
                "evidence_id": item.evidence_id,
                "query_sha256": item.query_sha256,
                "result_sha256": item.result_sha256,
                "source_id": item.source_id if visible else None,
                "schema_fingerprint": item.schema_fingerprint,
                "dataset_fingerprint": item.dataset_fingerprint if visible else None,
                "data_version": item.data_version if visible else None,
                "classification": item.classification,
                "redacted": item.redacted
                or (
                    not visible
                    and any(
                        value is not None
                        for value in (item.source_id, item.dataset_fingerprint, item.data_version)
                    )
                ),
            }
        )
    decision_trace: dict[str, Any] | None = None
    if report.decision_trace is not None:
        trace = report.decision_trace
        decision_summary = _redact_text(
            trace.decision_summary,
            classification=trace.classification,
            policy=policy,
            counter=counter,
        )
        decision_trace = {
            "trace_id": trace.trace_id,
            "trace_sha256": trace.trace_sha256,
            "created_at": trace.created_at.isoformat(),
            "planner_version": trace.planner_version,
            "policy_version": trace.policy_version,
            "decision_summary": decision_summary,
            "confidence": trace.confidence.value,
            "claim_references": [
                {
                    "claim_id": item.claim_id,
                    "kind": item.kind,
                    "evidence_ids": list(item.evidence_ids),
                }
                for item in trace.claim_references
            ],
            "evidence_ids": list(trace.evidence_ids),
            "classification": trace.classification,
            "redacted": trace.redacted
            or (trace.decision_summary is not None and decision_summary is None),
        }
    scenario_comparisons: list[dict[str, Any]] = []
    for comparison in report.scenario_comparisons:
        scenario_contexts: list[dict[str, Any]] = []
        for scenario in comparison.scenarios:
            scenario_contexts.append(
                {
                    "scenario_id": scenario.scenario_id,
                    "version": scenario.version,
                    "role": scenario.role,
                    "assumption_state": scenario.assumption_state,
                    "assumptions": [
                        _project_assumption(item, policy, counter)
                        for item in scenario.assumptions
                    ],
                    "constraint_state": scenario.constraint_state,
                    "constraints": [
                        _project_constraint(item, policy, counter)
                        for item in scenario.constraints
                    ],
                }
            )
        deltas: list[dict[str, Any]] = []
        for delta in comparison.deltas:
            visible = _visible(delta.classification, policy.classification_ceiling)
            if not visible:
                counter["redacted_fields"] += sum(
                    value is not None
                    for value in (
                        delta.baseline_value,
                        delta.alternative_value,
                        delta.absolute_delta,
                        delta.relative_delta,
                    )
                )
            delta_dimensions: list[dict[str, Any]] = []
            for dimension in delta.dimensions:
                dimension_visible = _visible(
                    dimension.classification,
                    policy.classification_ceiling,
                )
                if not dimension_visible and dimension.value is not None:
                    counter["redacted_fields"] += 1
                delta_dimensions.append(
                    {
                        "attribute_id": dimension.attribute_id,
                        "value": dimension.value if dimension_visible else None,
                        "classification": dimension.classification,
                        "redacted": dimension.redacted
                        or (dimension.value is not None and not dimension_visible),
                    }
                )
            deltas.append(
                {
                    "alternative_scenario_id": delta.alternative_scenario_id,
                    "metric_id": delta.metric_id,
                    "metric_version": delta.metric_version,
                    "metric_definition_sha256": delta.metric_definition_sha256,
                    "dimensions": delta_dimensions,
                    "baseline_value": delta.baseline_value if visible else None,
                    "alternative_value": delta.alternative_value if visible else None,
                    "absolute_delta": delta.absolute_delta if visible else None,
                    "relative_delta": delta.relative_delta if visible else None,
                    "relative_delta_status": delta.relative_delta_status,
                    "status": delta.status,
                    "unit": delta.unit,
                    "currency": delta.currency,
                    "baseline_metric_result_fingerprint": delta.baseline_metric_result_fingerprint,
                    "alternative_metric_result_fingerprint": (
                        delta.alternative_metric_result_fingerprint
                    ),
                    "baseline_evidence_id": delta.baseline_evidence_id,
                    "alternative_evidence_id": delta.alternative_evidence_id,
                    "baseline_evidence_result_sha256": delta.baseline_evidence_result_sha256,
                    "alternative_evidence_result_sha256": delta.alternative_evidence_result_sha256,
                    "classification": delta.classification,
                    "redacted": delta.redacted
                    or (
                        not visible
                        and any(
                            value is not None
                            for value in (
                                delta.baseline_value,
                                delta.alternative_value,
                                delta.absolute_delta,
                                delta.relative_delta,
                            )
                        )
                    ),
                }
            )
        scenario_comparisons.append(
            {
                "comparison_id": comparison.comparison_id,
                "version": comparison.version,
                "baseline_scenario_id": comparison.baseline_scenario_id,
                "status": comparison.status,
                "comparison_sha256": comparison.comparison_sha256,
                "scenarios": scenario_contexts,
                "deltas": deltas,
                "sensitivity_dimensions": list(comparison.sensitivity_dimensions),
                "evidence_ids": list(comparison.evidence_ids),
            }
        )
    payload = {
        "format": {"name": "d2d-decision-report-json", "version": 1},
        "report": {
            "schema_version": report.schema_version,
            "report_id": report.report_id,
            "version": report.version,
            "title": report.title,
            "generated_at": report.generated_at.isoformat(),
            "report_sha256": report.report_sha256,
        },
        "summary": summary,
        "metrics": metrics,
        "evidence": evidence,
        "decision_trace_state": report.decision_trace_state,
        "decision_trace": decision_trace,
        "scenario_comparisons": scenario_comparisons,
        "export_policy": policy.model_dump(mode="json"),
        "redaction": {"redacted_field_count": counter["redacted_fields"]},
    }
    return payload, counter["redacted_fields"]


def export_report_json(
    report: DecisionReport,
    *,
    policy: ReportExportPolicy | None = None,
) -> bytes:
    export_policy = policy or ReportExportPolicy()
    payload, _ = _project_report(report, export_policy)
    payload["export_sha256"] = _sha256(payload)
    output = _canonical_json(payload).encode("utf-8")
    if len(output) > export_policy.max_bytes:
        raise ReportExportLimitError("JSON report exceeds the configured byte limit")
    return output


def _csv_row(
    section: str,
    record_type: str,
    record_id: str,
    parent_id: str = "",
    label: str = "",
    value: Any = "",
    unit: str = "",
    status: str = "",
    classification: str = "",
    reference: str = "",
    sha256: str = "",
    redacted: bool = False,
) -> tuple[str, ...]:
    return (
        section,
        record_type,
        record_id,
        parent_id,
        label,
        _scalar_text(value),
        unit or "",
        status,
        classification,
        reference,
        sha256,
        "true" if redacted else "false",
    )


def iter_report_csv_rows(
    report: DecisionReport,
    *,
    policy: ReportExportPolicy | None = None,
) -> Iterator[tuple[str, ...]]:
    export_policy = policy or ReportExportPolicy()
    overview_visible = _visible(
        report.summary.overview_classification,
        export_policy.classification_ceiling,
    )
    yield _csv_row(
        "summary",
        "summary",
        report.report_id,
        label=(
            report.summary.overview
            if overview_visible and report.summary.overview
            else "[REDACTED]"
        ),
        status=(
            f"assumptions:{report.summary.assumption_state};"
            f"limitations:{report.summary.limitation_state}"
        ),
        classification=report.summary.overview_classification,
        sha256=report.report_sha256,
        redacted=report.summary.overview_redacted
        or not overview_visible,
    )
    yield _csv_row(
        "summary",
        "assumption-state",
        report.report_id,
        value=report.summary.assumption_state,
    )
    yield _csv_row(
        "summary",
        "limitation-state",
        report.report_id,
        value=report.summary.limitation_state,
    )
    for assumption in report.summary.assumptions:
        visible = _visible(assumption.classification, export_policy.classification_ceiling)
        yield _csv_row(
            "summary",
            "assumption",
            assumption.assumption_id,
            label=assumption.statement if visible and assumption.statement else "[REDACTED]",
            value=assumption.confidence.value,
            status=assumption.re_evaluation_condition if visible else "[REDACTED]",
            classification=assumption.classification,
            redacted=assumption.redacted or not visible,
        )
    for limitation in report.summary.limitations:
        visible = _visible(limitation.classification, export_policy.classification_ceiling)
        yield _csv_row(
            "summary",
            "limitation",
            limitation.limitation_id,
            label=limitation.statement if visible and limitation.statement else "[REDACTED]",
            status=limitation.severity,
            classification=limitation.classification,
            redacted=limitation.redacted or not visible,
        )
    for metric in report.metrics:
        visible = _visible(metric.classification, export_policy.classification_ceiling)
        yield _csv_row(
            "metrics",
            "metric",
            f"{metric.metric_id}@{metric.metric_version}",
            label=metric.label,
            value=metric.value if visible else "[REDACTED]",
            unit=metric.unit or "",
            status="value_present" if metric.value is not None else "value_missing",
            classification=metric.classification,
            reference=metric.evidence_id,
            sha256=metric.metric_result_sha256,
            redacted=metric.redacted or (metric.value is not None and not visible),
        )
        for dimension in metric.dimensions:
            dimension_visible = _visible(
                dimension.classification,
                export_policy.classification_ceiling,
            )
            yield _csv_row(
                "metrics",
                "dimension",
                dimension.attribute_id,
                parent_id=f"{metric.metric_id}@{metric.metric_version}",
                value=dimension.value if dimension_visible else "[REDACTED]",
                classification=dimension.classification,
                redacted=dimension.redacted
                or (dimension.value is not None and not dimension_visible),
            )
    for evidence in report.evidence:
        visible = _visible(evidence.classification, export_policy.classification_ceiling)
        yield _csv_row(
            "evidence",
            "evidence-reference",
            evidence.evidence_id,
            label=evidence.source_id if visible and evidence.source_id else "[REDACTED]",
            value=evidence.data_version if visible else "[REDACTED]",
            status="referenced",
            classification=evidence.classification,
            reference=evidence.query_sha256,
            sha256=evidence.result_sha256,
            redacted=evidence.redacted or not visible,
        )
    if report.decision_trace is not None:
        trace = report.decision_trace
        visible = _visible(trace.classification, export_policy.classification_ceiling)
        yield _csv_row(
            "decision",
            "decision-trace",
            trace.trace_id,
            label=trace.decision_summary if visible and trace.decision_summary else "[REDACTED]",
            value=trace.confidence.value,
            status="present",
            classification=trace.classification,
            reference=f"{trace.planner_version}/{trace.policy_version}",
            sha256=trace.trace_sha256,
            redacted=trace.redacted or not visible,
        )
        for claim in trace.claim_references:
            yield _csv_row(
                "decision",
                "claim-reference",
                claim.claim_id,
                parent_id=trace.trace_id,
                label=claim.kind,
                value=";".join(claim.evidence_ids),
                status="referenced",
                reference=trace.trace_sha256,
            )
    else:
        yield _csv_row(
            "decision",
            "decision-trace-state",
            report.report_id,
            value=report.decision_trace_state,
        )
    for comparison in report.scenario_comparisons:
        yield _csv_row(
            "scenarios",
            "comparison",
            comparison.comparison_id,
            label=comparison.baseline_scenario_id,
            value=comparison.version,
            status=comparison.status,
            sha256=comparison.comparison_sha256,
            reference=";".join(comparison.evidence_ids),
        )
        for scenario in comparison.scenarios:
            yield _csv_row(
                "scenarios",
                "scenario",
                scenario.scenario_id,
                parent_id=comparison.comparison_id,
                label=scenario.role,
                value=scenario.version,
                status=(
                    f"assumptions:{scenario.assumption_state};"
                    f"constraints:{scenario.constraint_state}"
                ),
            )
            for assumption in scenario.assumptions:
                visible = _visible(assumption.classification, export_policy.classification_ceiling)
                yield _csv_row(
                    "scenarios",
                    "assumption",
                    assumption.assumption_id,
                    parent_id=scenario.scenario_id,
                    label=(
                        assumption.statement
                        if visible and assumption.statement
                        else "[REDACTED]"
                    ),
                    value=assumption.confidence.value,
                    status=assumption.re_evaluation_condition if visible else "[REDACTED]",
                    classification=assumption.classification,
                    redacted=assumption.redacted or not visible,
                )
            for constraint in scenario.constraints:
                visible = _visible(constraint.classification, export_policy.classification_ceiling)
                yield _csv_row(
                    "scenarios",
                    "constraint",
                    constraint.constraint_id,
                    parent_id=scenario.scenario_id,
                    label=(
                        constraint.description
                        if visible and constraint.description
                        else "[REDACTED]"
                    ),
                    value=constraint.support_status,
                    status=constraint.evaluation_status,
                    classification=constraint.classification,
                    reference=";".join(constraint.evidence_ids),
                    redacted=constraint.redacted or not visible,
                )
        for delta in comparison.deltas:
            visible = _visible(delta.classification, export_policy.classification_ceiling)
            delta_id = f"{delta.metric_id}@{delta.metric_version}"
            evidence_reference = (
                f"{delta.baseline_evidence_id};{delta.alternative_evidence_id}"
            )
            for record_type, value in (
                ("baseline-value", delta.baseline_value),
                ("alternative-value", delta.alternative_value),
                ("absolute-delta", delta.absolute_delta),
                ("relative-delta", delta.relative_delta),
            ):
                yield _csv_row(
                    "scenarios",
                    record_type,
                    delta_id,
                    parent_id=delta.alternative_scenario_id,
                    label=delta.metric_id,
                    value=value if visible else "[REDACTED]",
                    unit=delta.unit or "",
                    status=(
                        delta.relative_delta_status
                        if record_type == "relative-delta"
                        else delta.status
                    ),
                    classification=delta.classification,
                    reference=evidence_reference,
                    sha256=delta.alternative_metric_result_fingerprint,
                    redacted=delta.redacted or (value is not None and not visible),
                )
            for dimension in delta.dimensions:
                dimension_visible = _visible(
                    dimension.classification,
                    export_policy.classification_ceiling,
                )
                yield _csv_row(
                    "scenarios",
                    "metric-dimension",
                    dimension.attribute_id,
                    parent_id=f"{delta.alternative_scenario_id}/{delta_id}",
                    value=(
                        dimension.value if dimension_visible else "[REDACTED]"
                    ),
                    classification=dimension.classification,
                    redacted=dimension.redacted
                    or (dimension.value is not None and not dimension_visible),
                )
        for dimension in comparison.sensitivity_dimensions:
            yield _csv_row(
                "scenarios",
                "sensitivity-dimension",
                dimension,
                parent_id=comparison.comparison_id,
                status="projected",
            )


class _BoundedTextWriter:
    def __init__(self, destination: TextIO, max_bytes: int) -> None:
        self.destination = destination
        self.max_bytes = max_bytes
        self.bytes_written = 0

    def write(self, value: str) -> int:
        encoded_length = len(value.encode("utf-8"))
        if self.bytes_written + encoded_length > self.max_bytes:
            raise ReportExportLimitError("CSV report exceeds the configured byte limit")
        self.bytes_written += encoded_length
        return self.destination.write(value)


def write_report_csv(
    report: DecisionReport,
    destination: TextIO,
    *,
    policy: ReportExportPolicy | None = None,
) -> str:
    """Stream CSV rows to a text writer and return the canonical data-row digest."""
    export_policy = policy or ReportExportPolicy()
    row_digest = hashlib.sha256()
    row_digest.update(
        _canonical_json(export_policy.model_dump(mode="json")).encode("utf-8")
    )
    row_digest.update(b"\n")
    row_count = 0
    for row in iter_report_csv_rows(report, policy=export_policy):
        row_count += 1
        if row_count + 3 > export_policy.max_rows:
            raise ReportExportLimitError("CSV report exceeds the configured row limit")
        row_digest.update(_canonical_json(row).encode("utf-8"))
        row_digest.update(b"\n")
    export_sha256 = row_digest.hexdigest()
    bounded = _BoundedTextWriter(destination, export_policy.max_bytes)
    writer = csv.writer(bounded, lineterminator="\n")
    writer.writerow(CSV_HEADER)
    writer.writerow(
        _csv_row(
            "report",
            "metadata",
            report.report_id,
            label=report.title,
            value=report.generated_at.isoformat(),
            status=f"schema:{report.schema_version};version:{report.version}",
            reference=f"{export_policy.policy_id}@{export_policy.version}",
            sha256=report.report_sha256,
        )
    )
    writer.writerow(
        _csv_row(
            "report",
            "export",
            report.report_id,
            label="d2d-decision-report-csv",
            value="1",
            status=f"classification_ceiling:{export_policy.classification_ceiling}",
            sha256=export_sha256,
        )
    )
    for row in iter_report_csv_rows(report, policy=export_policy):
        writer.writerow(row)
    return export_sha256


def export_report_csv(
    report: DecisionReport,
    *,
    policy: ReportExportPolicy | None = None,
) -> bytes:
    output = io.StringIO(newline="")
    write_report_csv(report, output, policy=policy)
    return output.getvalue().encode("utf-8")

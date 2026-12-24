"""Offline evaluation of bounded query execution, persisted Evidence, and response script."""
from __future__ import annotations

import hashlib
import json
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from d2d.core.contracts import Evidence, EvidenceStatus
from d2d.core.evidence_store import SQLiteEvidenceStore
from d2d.core.query_contracts import QueryPlan
from d2d.core.query_planning import (
    QueryPlanningResult,
    QueryPlanningRuntime,
)
from d2d.protocols import DataSource, QueryPlanner


class ExecutionEvaluationCase(BaseModel):
    """One deterministic execution fixture; questions and result rows are not reported."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    case_id: str = Field(min_length=1)
    question: str = Field(min_length=1)
    language: Literal["en", "fa", "unsupported"]
    expected_plan: QueryPlan | None = None
    expected_abstention: bool = False
    expected_response_language: Literal["en", "fa"] | None = None
    expected_source_id: str = Field(min_length=1)
    required_evidence_fields: tuple[str, ...] = (
        "source_id",
        "schema_fingerprint",
        "sql",
        "query_sha256",
        "result_sha256",
        "query_plan_sha256",
        "executed_at",
        "row_count",
        "columns",
        "rows",
    )

    @model_validator(mode="after")
    def validate_expectations(self) -> ExecutionEvaluationCase:
        if self.expected_abstention and self.expected_plan is not None:
            raise ValueError("abstention cases cannot declare an expected plan")
        if not self.expected_abstention and self.expected_plan is None:
            raise ValueError("execution cases require an expected plan")
        if self.expected_abstention and self.expected_response_language is not None:
            raise ValueError("abstention cases cannot declare a response language")
        if self.language == "unsupported":
            if not self.expected_abstention:
                raise ValueError("unsupported-language cases must abstain")
        elif not self.expected_abstention and self.expected_response_language != self.language:
            raise ValueError("supported execution cases must preserve the requested response language")
        if len(set(self.required_evidence_fields)) != len(self.required_evidence_fields):
            raise ValueError("required evidence fields must be unique")
        return self


@dataclass(frozen=True, slots=True)
class ExecutionCaseResult:
    case_id: str
    expected_abstention: bool
    abstained: bool
    plan_match: bool | None
    evidence_complete: bool | None
    evidence_verified: bool | None
    response_language_match: bool | None
    failure_code: str | None


@dataclass(frozen=True, slots=True)
class ExecutionEvaluationReport:
    total_cases: int
    supported_cases: int
    executed_cases: int
    expected_abstentions: int
    safe_abstentions: int
    false_answers: int
    false_rejections: int
    incorrect_plans: int
    execution_failures: int
    exact_plan_accuracy: float
    safe_abstention_rate: float
    false_answer_rate: float
    evidence_completeness_rate: float
    evidence_verification_rate: float
    response_language_match_rate: float | None
    response_language_cases: int
    case_results: tuple[ExecutionCaseResult, ...]


ResponseRenderer = Callable[[ExecutionEvaluationCase, QueryPlanningResult], str]


def _plan_digest(plan: QueryPlan) -> str:
    canonical = json.dumps(
        plan.model_dump(mode="json"),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def detect_response_language(text: str) -> Literal["en", "fa"] | None:
    """Return a conservative script-level language signal, not semantic language detection."""
    letters = [character for character in text if character.isalpha()]
    if not letters:
        return None
    latin = sum("LATIN" in unicodedata.name(character, "") for character in letters)
    arabic_script = sum(
        "ARABIC" in unicodedata.name(character, "")
        or "PERSIAN" in unicodedata.name(character, "")
        for character in letters
    )
    persian_specific = any(character in "پچژگکی" for character in letters)
    if latin / len(letters) >= 0.65 and arabic_script / len(letters) <= 0.10:
        return "en"
    if (
        arabic_script / len(letters) >= 0.65
        and persian_specific
        and latin / len(letters) <= 0.10
    ):
        return "fa"
    return None


def _evidence_is_complete(
    evidence: Evidence | None,
    *,
    case: ExecutionEvaluationCase,
    plan: QueryPlan,
) -> bool:
    if evidence is None:
        return False
    for field in case.required_evidence_fields:
        value = getattr(evidence, field, None)
        if value is None:
            return False
        if isinstance(value, str) and not value.strip():
            return False
    digest = _plan_digest(plan)
    marker = f"/* d2d-query-plan-sha256:{digest} */"
    return (
        evidence.status is EvidenceStatus.EXECUTED
        and evidence.source_id == case.expected_source_id
        and evidence.schema_fingerprint == plan.schema_fingerprint
        and evidence.query_plan_sha256 == digest
        and marker in evidence.sql
        and hashlib.sha256(evidence.sql.encode("utf-8")).hexdigest()
        == evidence.query_sha256
        and evidence.row_count == len(evidence.rows)
        and len(evidence.columns) > 0
    )


async def evaluate_execution_cases(
    cases: tuple[ExecutionEvaluationCase, ...] | list[ExecutionEvaluationCase],
    *,
    planner: QueryPlanner,
    runtime: QueryPlanningRuntime,
    data_source: DataSource,
    evidence_store: SQLiteEvidenceStore,
    response_renderer: ResponseRenderer | None = None,
) -> ExecutionEvaluationReport:
    """Evaluate plans, safe abstention, persisted Evidence, and optional rendered response script.

    The planner must be deterministic for the supplied fixtures. The report stores
    only case IDs and aggregate outcomes; it never includes questions, SQL, rows,
    source paths, or rendered response text.
    """
    case_results: list[ExecutionCaseResult] = []
    supported_cases = 0
    executed_cases = 0
    expected_abstentions = 0
    safe_abstentions = 0
    false_answers = 0
    false_rejections = 0
    incorrect_plans = 0
    execution_failures = 0
    complete_evidence = 0
    verified_evidence = 0
    response_language_matches = 0
    response_language_cases = 0

    seen_case_ids: set[str] = set()
    for case in cases:
        if case.case_id in seen_case_ids:
            raise ValueError(f"duplicate execution evaluation case ID: {case.case_id}")
        seen_case_ids.add(case.case_id)
        before = evidence_store.verify()
        before_count = before.records_checked
        language_expected = (
            response_renderer is not None
            and case.expected_response_language is not None
        )
        if language_expected:
            response_language_cases += 1

        try:
            snapshot = data_source.snapshot()
            actual_plan = planner.plan(case.question, snapshot)
        except ValueError as exc:
            after = evidence_store.verify()
            no_evidence_written = after.records_checked == before_count
            abstained = True
            if case.expected_abstention and after.valid and no_evidence_written:
                safe_abstentions += 1
                failure_code = None
            else:
                if not case.expected_abstention:
                    false_rejections += 1
                execution_failures += 0 if case.expected_abstention else 1
                failure_code = type(exc).__name__
            case_results.append(
                ExecutionCaseResult(
                    case_id=case.case_id,
                    expected_abstention=case.expected_abstention,
                    abstained=abstained,
                    plan_match=None,
                    evidence_complete=None,
                    evidence_verified=after.valid and no_evidence_written,
                    response_language_match=False if language_expected else None,
                    failure_code=failure_code,
                )
            )
            expected_abstentions += int(case.expected_abstention)
            supported_cases += int(not case.expected_abstention)
            continue

        if case.expected_abstention:
            false_answers += 1
            expected_abstentions += 1
            case_results.append(
                ExecutionCaseResult(
                    case_id=case.case_id,
                    expected_abstention=True,
                    abstained=False,
                    plan_match=False,
                    evidence_complete=None,
                    evidence_verified=None,
                    response_language_match=None,
                    failure_code="unexpected_plan",
                )
            )
            continue

        supported_cases += 1
        plan_match = actual_plan == case.expected_plan
        if not plan_match:
            incorrect_plans += 1
            case_results.append(
                ExecutionCaseResult(
                    case_id=case.case_id,
                    expected_abstention=False,
                    abstained=False,
                    plan_match=False,
                    evidence_complete=None,
                    evidence_verified=None,
                    response_language_match=False if language_expected else None,
                    failure_code="incorrect_plan",
                )
            )
            continue

        try:
            outcome = await runtime.run(case.question, planner)
        except Exception as exc:
            execution_failures += 1
            case_results.append(
                ExecutionCaseResult(
                    case_id=case.case_id,
                    expected_abstention=False,
                    abstained=False,
                    plan_match=True,
                    evidence_complete=False,
                    evidence_verified=False,
                    response_language_match=False if language_expected else None,
                    failure_code=type(exc).__name__,
                )
            )
            continue

        executed_cases += 1
        evidence = evidence_store.get(outcome.evidence_id)
        complete = _evidence_is_complete(evidence, case=case, plan=actual_plan)
        verification = evidence_store.verify()
        verified = verification.valid and verification.records_checked > before_count
        complete_evidence += int(complete)
        verified_evidence += int(verified)

        language_match: bool | None = None
        if language_expected and response_renderer is not None:
            response = response_renderer(case, outcome)
            language_match = (
                detect_response_language(response) == case.expected_response_language
            )
            response_language_matches += int(language_match)

        failure_code = None
        if not complete:
            failure_code = "incomplete_evidence"
        elif not verified:
            failure_code = "evidence_verification_failed"
        elif language_match is False:
            failure_code = "response_language_mismatch"
        case_results.append(
            ExecutionCaseResult(
                case_id=case.case_id,
                expected_abstention=False,
                abstained=False,
                plan_match=True,
                evidence_complete=complete,
                evidence_verified=verified,
                response_language_match=language_match,
                failure_code=failure_code,
            )
        )

    exact_plan_accuracy = (
        sum(result.plan_match is True for result in case_results) / supported_cases
        if supported_cases
        else 1.0
    )
    safe_abstention_rate = (
        safe_abstentions / expected_abstentions if expected_abstentions else 1.0
    )
    false_answer_rate = (
        false_answers / expected_abstentions if expected_abstentions else 0.0
    )
    evidence_completeness_rate = (
        complete_evidence / supported_cases if supported_cases else 1.0
    )
    evidence_verification_rate = (
        verified_evidence / supported_cases if supported_cases else 1.0
    )
    response_language_match_rate = (
        response_language_matches / response_language_cases
        if response_language_cases
        else None
    )
    return ExecutionEvaluationReport(
        total_cases=len(cases),
        supported_cases=supported_cases,
        executed_cases=executed_cases,
        expected_abstentions=expected_abstentions,
        safe_abstentions=safe_abstentions,
        false_answers=false_answers,
        false_rejections=false_rejections,
        incorrect_plans=incorrect_plans,
        execution_failures=execution_failures,
        exact_plan_accuracy=exact_plan_accuracy,
        safe_abstention_rate=safe_abstention_rate,
        false_answer_rate=false_answer_rate,
        evidence_completeness_rate=evidence_completeness_rate,
        evidence_verification_rate=evidence_verification_rate,
        response_language_match_rate=response_language_match_rate,
        response_language_cases=response_language_cases,
        case_results=tuple(case_results),
    )


__all__ = [
    "ExecutionCaseResult",
    "ExecutionEvaluationCase",
    "ExecutionEvaluationReport",
    "ResponseRenderer",
    "detect_response_language",
    "evaluate_execution_cases",
]

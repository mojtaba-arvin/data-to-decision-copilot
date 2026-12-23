"""Constrained bilingual semantic planning and query-to-decision orchestration."""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field

from d2d.connectors.base import SchemaSnapshot, TableSchema
from d2d.core.decision_trace_store import SQLiteDecisionTraceStore
from d2d.core.evidence_store import SQLiteEvidenceStore
from d2d.core.query_planning import (
    AggregateFunction,
    AggregateSpec,
    QueryPlan,
    QueryPlanner,
    QueryPlannerIdentity,
    QueryPlanningResult,
    QueryPlanningRuntime,
)
from d2d.core.runtime import (
    DecisionPolicy,
    DecisionRuntime,
    RuntimeResult,
)
from d2d.core.runtime import Planner as DecisionPlanner
from d2d.core.semantic_layer import SemanticLayer
from d2d.core.semantic_model import SemanticModel


class SemanticPlanningError(ValueError):
    """Raised when the supported question grammar cannot be resolved safely."""


def _normalize_question(question: str) -> str:
    """Translate a small explicit Persian phrase grammar; identifiers stay schema-grounded."""
    text = question.strip().replace("ي", "ی").replace("ك", "ک").replace("\u200c", "")
    text = " ".join(text.split()).rstrip("؟?!.")

    patterns = (
        (r"^تعداد\s+(?:ردیف(?:ها)?|رکورد(?:ها)?)\s+(?:در|از)\s+", "count rows in "),
        (r"^شمارش\s+(?:ردیف(?:ها)?|رکورد(?:ها)?)\s+(?:در|از)\s+", "count rows in "),
        (r"^(?:مجموع|جمع)\s+(.+?)\s+به\s+تفکیک\s+(.+?)\s+(?:در|از)\s+", r"sum \1 by \2 in "),
        (r"^(?:میانگین|متوسط)\s+(.+?)\s+(?:در|از)\s+", r"average \1 in "),
        (r"^(?:کمینه|حداقل)\s+(.+?)\s+(?:در|از)\s+", r"min \1 in "),
        (r"^(?:بیشینه|حداکثر)\s+(.+?)\s+(?:در|از)\s+", r"max \1 in "),
        (r"^(?:نمایش|نشان\s+بده|فهرست)\s+(.+?)\s+(?:از|در)\s+", r"show \1 from "),
    )
    for pattern, replacement in patterns:
        translated, count = re.subn(pattern, replacement, text, count=1, flags=re.IGNORECASE)
        if count:
            text = translated
            break
    return " ".join(text.split())


@dataclass(frozen=True, slots=True)
class RuleBasedSemanticPlanner:
    """Offline deterministic parser for explicit Persian/English aggregate/projection templates.

    Persian examples: «تعداد ردیف‌ها در orders», «مجموع amount به تفکیک region در orders»,
    «میانگین amount در orders», «نمایش id, region از orders».
    Table and column names must exist in the discovered schema. No fuzzy matching,
    inferred joins, filters, or free-form SQL are accepted.
    """
    planner_id: str = "offline-bilingual-rule-semantic-planner"
    version: str = "3"
    semantic_layer: SemanticLayer | None = None
    semantic_model: SemanticModel | None = None
    source_system_id: str | None = None
    dataset_fingerprint: str | None = None

    @property
    def identity(self) -> QueryPlannerIdentity:
        semantic_definition = (
            self.semantic_layer.model_dump_json() if self.semantic_layer is not None else "no-semantic-layer"
        )
        if self.semantic_model is not None:
            semantic_definition += (
                ":canonical-model:" + self.semantic_model.fingerprint
                + ":source:" + (self.source_system_id or "")
                + ":dataset:" + (self.dataset_fingerprint or "")
            )
        artifact = hashlib.sha256(
            (
                "offline-bilingual-rule-semantic-planner:v3:fa-en:count,sum,avg,min,max,projection:"
                + semantic_definition
            ).encode("utf-8")
        ).hexdigest()
        prompt = hashlib.sha256(
            b"grammar:fa-en:count|aggregate-column-by-group|show-columns"
        ).hexdigest()
        return QueryPlannerIdentity(
            planner_id=self.planner_id, version=self.version,
            artifact_sha256=artifact, prompt_sha256=prompt,
        )

    def plan(self, question: str, snapshot: SchemaSnapshot) -> QueryPlan:
        text = _normalize_question(question)
        if not text:
            raise SemanticPlanningError("question must not be empty")
        self._validate_canonical_model(snapshot)
        count = re.fullmatch(
            r"count\s+(?:of\s+)?(?:rows|records)\s+(?:in|from)\s+([\w]+)",
            text, re.IGNORECASE,
        )
        aggregate = re.fullmatch(
            r"(sum|total|average|avg|min|max)\s+(?:of\s+)?([\w]+)"
            r"(?:\s+by\s+([\w]+))?\s+(?:in|from)\s+([\w]+)",
            text, re.IGNORECASE,
        )
        projection = re.fullmatch(
            r"(?:show|list|select)\s+([\w, ]+)\s+(?:in|from)\s+([\w]+)",
            text, re.IGNORECASE,
        )
        if count:
            table = self._table(snapshot, count.group(1))
            return QueryPlan(
                schema_name=table.table.schema, table_name=table.table.name,
                schema_fingerprint=snapshot.fingerprint,
                aggregates=(AggregateSpec(function=AggregateFunction.COUNT, alias="row_count"),),
                limit=1,
            )
        if aggregate:
            operation, column_name, group_name, table_name = aggregate.groups()
            table = self._table(snapshot, table_name)
            column = self._column(table, column_name)
            self._require_canonical_metric(snapshot, table, column_name, column)
            function = {
                "sum": AggregateFunction.SUM, "total": AggregateFunction.SUM,
                "average": AggregateFunction.AVG, "avg": AggregateFunction.AVG,
                "min": AggregateFunction.MIN, "max": AggregateFunction.MAX,
            }[operation.casefold()]
            groups = ()
            if group_name:
                group_column = self._column(table, group_name)
                self._require_canonical_field(
                    table, group_column, requested_term=group_name, purpose="dimension",
                )
                groups = (group_column,)
            return QueryPlan(
                schema_name=table.table.schema, table_name=table.table.name,
                schema_fingerprint=snapshot.fingerprint, columns=groups,
                aggregates=(AggregateSpec(function=function, column=column, alias=f"{function.value}_{column}"),),
                group_by=groups, limit=100,
            )
        if projection:
            names, table_name = projection.groups()
            table = self._table(snapshot, table_name)
            requested_columns = tuple(item.strip() for item in names.split(","))
            columns = tuple(self._column(table, item) for item in requested_columns)
            if not columns or len(columns) != len(set(columns)):
                raise SemanticPlanningError("projection columns must be non-empty and unique")
            for requested, column in zip(requested_columns, columns, strict=True):
                self._require_canonical_field(
                    table, column, requested_term=requested, purpose="projection",
                )
            return QueryPlan(
                schema_name=table.table.schema, table_name=table.table.name,
                schema_fingerprint=snapshot.fingerprint, columns=columns, limit=100,
            )
        raise SemanticPlanningError(
            "unsupported or ambiguous question; use a supported count, aggregate, or projection form"
        )

    def _table(self, snapshot: SchemaSnapshot, requested: str) -> TableSchema:
        physical_name = (
            self.semantic_layer.resolve_table(requested)
            if self.semantic_layer is not None else None
        )
        resolved_name = physical_name or requested
        matches = [
            item for item in snapshot.tables
            if item.table.name.casefold() == resolved_name.casefold()
        ]
        if len(matches) != 1:
            raise SemanticPlanningError(
                f"table is unknown or ambiguous in discovered schema: {requested}"
            )
        return matches[0]

    def _validate_canonical_model(self, snapshot: SchemaSnapshot) -> None:
        """Bind planner execution to one approved source system and exact dataset/schema."""
        if self.semantic_model is None:
            return
        if not self.source_system_id or not self.dataset_fingerprint:
            raise SemanticPlanningError(
                "canonical semantic planning requires source_system_id and dataset_fingerprint"
            )
        if self.semantic_model.source_system_id != self.source_system_id:
            raise SemanticPlanningError("canonical semantic model source_system_id does not match planner")
        if self.semantic_model.dataset_fingerprint != self.dataset_fingerprint:
            raise SemanticPlanningError("canonical semantic model dataset fingerprint does not match planner")
        try:
            self.semantic_model.validate_against(
                snapshot, dataset_fingerprint=self.dataset_fingerprint,
            )
        except ValueError as exc:
            raise SemanticPlanningError(f"canonical semantic model is stale or invalid: {exc}") from exc

    def _require_canonical_field(
        self,
        table: TableSchema,
        physical_column: str,
        *,
        requested_term: str,
        purpose: str,
    ) -> None:
        if self.semantic_model is None:
            return
        canonical = self.semantic_model.resolve_canonical_attribute(requested_term)
        if canonical is None:
            raise SemanticPlanningError(
                f"{purpose} term has no unique approved canonical attribute: {requested_term}"
            )
        entity, attribute = canonical
        relation = f"{table.table.schema}.{table.table.name}"
        mapping = self.semantic_model.resolve_attribute(relation, physical_column)
        if mapping is None:
            raise SemanticPlanningError(
                f"{purpose} uses an unresolved, ambiguous, or unapproved canonical field mapping: "
                f"{relation}.{physical_column}"
            )
        if (
            mapping.canonical_entity_id != entity.entity_id
            or mapping.canonical_attribute_id != attribute.attribute_id
        ):
            raise SemanticPlanningError(
                f"{purpose} source mapping for {relation}.{physical_column} targets "
                f"{mapping.canonical_entity_id}.{mapping.canonical_attribute_id}, not requested "
                f"{entity.entity_id}.{attribute.attribute_id}"
            )
        if self.semantic_model.resolve_entity_mapping(relation, entity.entity_id) is None:
            raise SemanticPlanningError(
                f"{purpose} source relation has no unique approved entity mapping: "
                f"{relation} -> {entity.entity_id}"
            )

    def _require_canonical_metric(
        self, snapshot: SchemaSnapshot, table: TableSchema, metric_term: str, physical_column: str,
    ) -> None:
        if self.semantic_model is None:
            return
        metric = self.semantic_model.resolve_metric(
            metric_term,
            snapshot=snapshot,
            dataset_fingerprint=self.dataset_fingerprint,
        )
        if metric is None:
            raise SemanticPlanningError(
                f"metric is unapproved or depends on unresolved canonical source mappings: {metric_term}"
            )
        relation = f"{table.table.schema}.{table.table.name}"
        mapping = self.semantic_model.resolve_attribute(relation, physical_column)
        if mapping is None:
            raise SemanticPlanningError(
                f"metric source field has no unique approved canonical mapping: {relation}.{physical_column}"
            )
        if not metric.required_mapping_ids:
            raise SemanticPlanningError(
                f"metric must declare required_mapping_ids before execution: {metric.metric_id}"
            )
        if mapping.mapping_id not in metric.required_mapping_ids:
            raise SemanticPlanningError(
                f"selected source field is not a declared dependency of metric: {metric.metric_id}"
            )
        canonical_entity_id = mapping.canonical_entity_id
        if canonical_entity_id is None:
            raise SemanticPlanningError(
                f"selected source field has no canonical entity mapping: {mapping.source_field}"
            )
        entity_mapping = self.semantic_model.resolve_entity_mapping(
            relation, canonical_entity_id,
        )
        if entity_mapping is None:
            raise SemanticPlanningError(
                f"metric source relation has no unique approved entity mapping: "
                f"{relation} -> {mapping.canonical_entity_id}"
            )
        if entity_mapping.mapping_id not in metric.required_mapping_ids:
            raise SemanticPlanningError(
                f"metric must declare its source entity mapping dependency: {metric.metric_id}"
            )

    def _column(self, table: TableSchema, requested: str) -> str:
        semantic_field = (
            self.semantic_layer.resolve_field(table.table.name, requested)
            if self.semantic_layer is not None else None
        )
        resolved_name = semantic_field.physical_column if semantic_field is not None else requested
        matches = [
            item.name for item in table.columns
            if item.name.casefold() == resolved_name.casefold()
        ]
        if len(matches) != 1:
            raise SemanticPlanningError(f"column is unknown in discovered table: {requested}")
        return matches[0]


class EvaluationCase(BaseModel):
    """One fixed semantic-planner regression case; no expected plan means abstention is required."""
    model_config = ConfigDict(extra="forbid", frozen=True)
    question: str = Field(min_length=1)
    expected: QueryPlan | None = None


class EvaluationReport(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    total: int = Field(ge=0)
    passed: int = Field(ge=0)
    rejected: int = Field(ge=0)
    expected_plans: int = Field(ge=0)
    expected_abstentions: int = Field(ge=0)
    safe_rejections: int = Field(ge=0)
    false_rejections: int = Field(ge=0)
    incorrect_plans: int = Field(ge=0)
    false_answers: int = Field(ge=0)

    @property
    def accuracy(self) -> float:
        """Backward-compatible exact matches divided by all cases."""
        return self.passed / self.total if self.total else 0.0

    @property
    def exact_plan_accuracy(self) -> float:
        return self.passed / self.expected_plans if self.expected_plans else 0.0

    @property
    def safe_rejection_rate(self) -> float:
        return self.safe_rejections / self.expected_abstentions if self.expected_abstentions else 0.0

    @property
    def false_answer_rate(self) -> float:
        return (self.incorrect_plans + self.false_answers) / self.total if self.total else 0.0


def evaluate_semantic_planner(
    planner: QueryPlanner, *, snapshot: SchemaSnapshot, cases: tuple[EvaluationCase, ...],
) -> EvaluationReport:
    """Score exact typed plans and distinguish safe abstentions from false answers."""
    passed = rejected = safe_rejections = false_rejections = 0
    incorrect_plans = false_answers = 0
    expected_plans = sum(case.expected is not None for case in cases)
    expected_abstentions = len(cases) - expected_plans
    for case in cases:
        try:
            actual = planner.plan(case.question, snapshot)
        except (ValueError, TypeError):
            rejected += 1
            if case.expected is None:
                safe_rejections += 1
            else:
                false_rejections += 1
            continue
        if case.expected is None:
            false_answers += 1
        elif actual == case.expected:
            passed += 1
        else:
            incorrect_plans += 1
    return EvaluationReport(
        total=len(cases),
        passed=passed,
        rejected=rejected,
        expected_plans=expected_plans,
        expected_abstentions=expected_abstentions,
        safe_rejections=safe_rejections,
        false_rejections=false_rejections,
        incorrect_plans=incorrect_plans,
        false_answers=false_answers,
    )


@dataclass(frozen=True, slots=True)
class QueryDecisionResult:
    query: QueryPlanningResult
    decision: RuntimeResult | None


class QueryDecisionRuntime:
    """Run bounded query first; optionally pass persisted Evidence through policy."""
    def __init__(
        self, *, query_runtime: QueryPlanningRuntime, evidence_store: SQLiteEvidenceStore,
        trace_store: SQLiteDecisionTraceStore, policy: DecisionPolicy,
    ) -> None:
        self._query_runtime = query_runtime
        self._decision_runtime = DecisionRuntime(
            evidence_store=evidence_store, trace_store=trace_store, policy=policy,
        )

    async def run(
        self, *, question: str, query_planner: QueryPlanner,
        decision_planner: DecisionPlanner | None = None,
        expected_schema_fingerprints: dict[str, str] | None = None,
    ) -> QueryDecisionResult:
        query = await self._query_runtime.run(question, query_planner)
        if decision_planner is None:
            return QueryDecisionResult(query=query, decision=None)
        decision = self._decision_runtime.run(
            question=question, evidence_ids=(query.evidence_id,), planner=decision_planner,
            expected_schema_fingerprints=expected_schema_fingerprints,
        )
        return QueryDecisionResult(query=query, decision=decision)

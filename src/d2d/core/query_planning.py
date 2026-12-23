"""Schema-grounded analytical query planning and bounded execution."""
from __future__ import annotations

import asyncio
import hashlib
import json
import math
import time
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field

from d2d.connectors.base import SchemaSnapshot, TableSchema
from d2d.core.evidence import create_execution_evidence
from d2d.core.query_contracts import (
    AggregateFunction,
    AggregateSpec,
    ColumnRef,
    FilterOperator,
    QueryFilter,
    QueryPlan,
    QueryScalar,
    QuerySort,
    SortDirection,
)
from d2d.core.semantic_model import RelationshipCardinality, SemanticModel
from d2d.core.sql_guard import validate_read_only_sql
from d2d.protocols import (
    Clock,
    DataSource,
    EventSink,
    EvidenceStore,
    QueryExecutionResult,
    QueryExecutor,
    QueryPlanner,
)
from d2d.runtime_services import LoggingEventSink, SystemClock


class QueryPlanningError(ValueError):
    """Raised when a proposed plan cannot be grounded in the current schema."""


class QueryInputError(ValueError):
    """Raised when the caller supplied an invalid query question."""


class QueryBudgetExceededError(QueryPlanningError):
    """Raised before evidence persistence when a result exceeds its host budget."""


def _quote_identifier(value: str) -> str:
    """Quote a schema-derived SQL identifier without treating it as SQL syntax."""
    if not value or "\x00" in value or any(ord(character) < 32 or ord(character) == 127 for character in value):
        raise QueryPlanningError(f"unsupported identifier: {value!r}")
    return '"' + value.replace('"', '""') + '"'


def _table_for_plan(plan: QueryPlan, snapshot: SchemaSnapshot) -> TableSchema:
    if plan.schema_fingerprint != snapshot.fingerprint:
        raise QueryPlanningError("query plan schema fingerprint is stale")
    matches = [
        item for item in snapshot.tables
        if item.table.schema == plan.schema_name and item.table.name == plan.table_name
    ]
    if len(matches) != 1:
        raise QueryPlanningError("query plan table is not present in the current schema")
    return matches[0]


@dataclass(frozen=True, slots=True)
class CompiledQuery:
    sql: str
    parameters: tuple[object, ...]
    dialect: str
    source_id: str
    schema_fingerprint: str
    semantic_fingerprint: str | None = None


def compile_query_plan(
    plan: QueryPlan, *, snapshot: SchemaSnapshot, source_id: str,
    semantic_model: SemanticModel | None = None,
) -> CompiledQuery:
    """Compile a schema-grounded plan; joins require approved semantic edges."""
    if not source_id.strip():
        raise QueryPlanningError("source_id must not be empty")
    root = _table_for_plan(plan, snapshot)
    if plan.joins:
        if semantic_model is None:
            raise QueryPlanningError("joined queries require a configured semantic model")
        try:
            semantic_model.validate_against(snapshot)
        except ValueError as exc:
            raise QueryPlanningError(str(exc)) from exc
        if plan.semantic_fingerprint != semantic_model.fingerprint:
            raise QueryPlanningError("query plan semantic fingerprint is missing or stale")
        tables: dict[tuple[str, str], TableSchema] = {}
        for item in snapshot.tables:
            ref = (item.table.schema, item.table.name)
            if ref in tables:
                raise QueryPlanningError("schema contains ambiguous relation references")
            tables[ref] = item
        root_ref = (plan.schema_name, plan.table_name)
        aliases: dict[tuple[str, str], str] = {root_ref: "t0"}
        join_sql: list[str] = []
        used_relationships: set[str] = set()
        relationship_by_id = {item.relationship_id: item for item in semantic_model.relationships}
        for index, join in enumerate(plan.joins, start=1):
            relationship = relationship_by_id.get(join.relationship_id)
            if relationship is None or not relationship.approved:
                raise QueryPlanningError("join references an unknown or unapproved relationship")
            if relationship.relationship_id in used_relationships:
                raise QueryPlanningError("duplicate semantic relationship edge")
            used_relationships.add(relationship.relationship_id)
            left_parts = relationship.left_relation.split(".", 1)
            right_parts = relationship.right_relation.split(".", 1)
            if len(left_parts) != 2 or len(right_parts) != 2:
                raise QueryPlanningError("semantic relationship relation names must be schema-qualified")
            left_ref = (left_parts[0], left_parts[1])
            right_ref = (right_parts[0], right_parts[1])
            target_ref = (join.target.schema_name, join.target.table_name)
            if target_ref not in {left_ref, right_ref}:
                raise QueryPlanningError("join target is not an endpoint of its semantic relationship")
            if target_ref in aliases:
                raise QueryPlanningError("join target is already present; duplicate or cyclic edge")
            source_ref = right_ref if target_ref == left_ref else left_ref
            if source_ref not in aliases:
                raise QueryPlanningError("join graph is disconnected from the root relation")
            if target_ref not in tables:
                raise QueryPlanningError("join target is absent from the current schema")
            if relationship.cardinality is RelationshipCardinality.MANY_TO_MANY:
                raise QueryPlanningError("many-to-many joins are unsupported")
            fans_out = (
                relationship.cardinality is RelationshipCardinality.ONE_TO_MANY
                and source_ref == left_ref
            ) or (
                relationship.cardinality is RelationshipCardinality.MANY_TO_ONE
                and source_ref == right_ref
            )
            if fans_out and not plan.allow_fanout:
                raise QueryPlanningError("join fan-out requires explicit allow_fanout policy")
            source_alias, target_alias = aliases[source_ref], f"t{index}"
            aliases[target_ref] = target_alias
            source_key = relationship.right_key if source_ref == right_ref else relationship.left_key
            target_key = relationship.left_key if target_ref == left_ref else relationship.right_key
            target_table = tables[target_ref]
            join_sql.append(
                f"{join.join_type.value.upper()} JOIN "
                f"{_quote_identifier(target_table.table.catalog)}."
                f"{_quote_identifier(target_table.table.schema)}."
                f"{_quote_identifier(target_table.table.name)} AS {_quote_identifier(target_alias)} ON "
                f"{_quote_identifier(source_alias)}.{_quote_identifier(source_key)} = "
                f"{_quote_identifier(target_alias)}.{_quote_identifier(target_key)}"
            )

        def resolve_column(value: str | ColumnRef) -> tuple[str, str]:
            if not isinstance(value, ColumnRef):
                raise QueryPlanningError("joined queries require fully qualified ColumnRef values")
            relation = (value.relation.schema_name, value.relation.table_name)
            if relation not in aliases:
                raise QueryPlanningError("column references a relation outside the join graph")
            table = tables[relation]
            if value.column_name not in {column.name for column in table.columns}:
                raise QueryPlanningError("unknown column in joined query plan")
            sql_ref = f"{_quote_identifier(aliases[relation])}.{_quote_identifier(value.column_name)}"
            return sql_ref, value.alias or value.column_name

        projections: list[str] = []
        output_names: list[str] = []
        for column in plan.columns:
            sql_ref, output_name = resolve_column(column)
            if isinstance(column, ColumnRef) and column.alias:
                sql_ref += f" AS {_quote_identifier(column.alias)}"
            projections.append(sql_ref)
            output_names.append(output_name)
        for aggregate in plan.aggregates:
            target = "*"
            if aggregate.column is not None:
                target, _ = resolve_column(aggregate.column)
            projections.append(
                f"{aggregate.function.value.upper()}({target}) AS {_quote_identifier(aggregate.alias)}"
            )
            output_names.append(aggregate.alias)
        if len(output_names) != len(set(output_names)):
            raise QueryPlanningError("joined query output names must be unique")
        if set(item.output_name for item in plan.order_by) - set(output_names):
            raise QueryPlanningError("sort keys must reference selected output names")
        root_table = tables[root_ref]
        sql = (
            f"SELECT {', '.join(projections)} FROM "
            f"{_quote_identifier(root_table.table.catalog)}."
            f"{_quote_identifier(root_table.table.schema)}."
            f"{_quote_identifier(root_table.table.name)} AS {_quote_identifier('t0')} "
            + " ".join(join_sql)
        )
        parameters: list[object] = []
        if plan.filters:
            clauses: list[str] = []
            operators = {
                FilterOperator.EQ: "=", FilterOperator.NE: "<>", FilterOperator.GT: ">",
                FilterOperator.GTE: ">=", FilterOperator.LT: "<", FilterOperator.LTE: "<=",
            }
            for item in plan.filters:
                column, _ = resolve_column(item.column)
                if item.operator in operators:
                    clauses.append(f"{column} {operators[item.operator]} ?")
                    parameters.append(item.value)
                elif item.operator in {FilterOperator.IN, FilterOperator.NOT_IN}:
                    if not isinstance(item.value, (tuple, list)) or not item.value:
                        raise QueryPlanningError("IN filters require a non-empty list of values")
                    values: tuple[QueryScalar, ...] = tuple(item.value)
                    placeholders = ", ".join("?" for _ in values)
                    keyword = "NOT IN" if item.operator is FilterOperator.NOT_IN else "IN"
                    clauses.append(f"{column} {keyword} ({placeholders})")
                    parameters.extend(values)
                elif item.operator is FilterOperator.IS_NULL:
                    clauses.append(f"{column} IS NULL")
                else:
                    clauses.append(f"{column} IS NOT NULL")
            sql += " WHERE " + " AND ".join(f"({item})" for item in clauses)
        if plan.group_by:
            sql += " GROUP BY " + ", ".join(resolve_column(item)[0] for item in plan.group_by)
        if plan.order_by:
            sql += " ORDER BY " + ", ".join(
                f"{_quote_identifier(item.output_name)} {item.direction.value.upper()}"
                for item in plan.order_by
            )
        sql += " LIMIT ?"
        parameters.append(plan.limit)
        validated = validate_read_only_sql(sql, dialect="duckdb")
        return CompiledQuery(
            sql=validated.sql, parameters=tuple(parameters), dialect=validated.dialect,
            source_id=source_id, schema_fingerprint=snapshot.fingerprint,
            semantic_fingerprint=plan.semantic_fingerprint,
        )

    known = {item.name for item in root.columns}
    columns: list[str] = []
    groups: list[str] = []
    referenced: set[str] = set()
    for item in plan.columns:
        if not isinstance(item, str):
            raise QueryPlanningError("qualified ColumnRef values are reserved for joined queries")
        columns.append(item)
        referenced.add(item)
    for item in plan.group_by:
        if not isinstance(item, str):
            raise QueryPlanningError("qualified ColumnRef values are reserved for joined queries")
        groups.append(item)
        referenced.add(item)
    for aggregate in plan.aggregates:
        if aggregate.column is not None:
            if not isinstance(aggregate.column, str):
                raise QueryPlanningError("qualified ColumnRef values are reserved for joined queries")
            referenced.add(aggregate.column)
    for item in plan.filters:
        if not isinstance(item.column, str):
            raise QueryPlanningError("qualified ColumnRef values are reserved for joined queries")
        referenced.add(item.column)
    unknown = referenced - known
    if unknown:
        raise QueryPlanningError(f"unknown columns in query plan: {sorted(unknown)}")
    output_names = columns + [item.alias for item in plan.aggregates]
    if len(output_names) != len(set(output_names)):
        raise QueryPlanningError("selected columns and aggregate aliases must be unique")
    if set(item.output_name for item in plan.order_by) - set(output_names):
        raise QueryPlanningError("sort keys must reference selected output names")
    projections = [_quote_identifier(item) for item in columns]
    for aggregate in plan.aggregates:
        target = "*"
        if aggregate.column is not None:
            if not isinstance(aggregate.column, str):
                raise QueryPlanningError("qualified ColumnRef values are reserved for joined queries")
            target = _quote_identifier(aggregate.column)
        projections.append(
            f"{aggregate.function.value.upper()}({target}) AS {_quote_identifier(aggregate.alias)}"
        )
    table_ref = (
        f"{_quote_identifier(root.table.catalog)}."
        f"{_quote_identifier(plan.schema_name)}.{_quote_identifier(plan.table_name)}"
    )
    sql = f"SELECT {', '.join(projections)} FROM {table_ref}"
    parameters: list[object] = []
    if plan.filters:
        clauses: list[str] = []
        operators = {
            FilterOperator.EQ: "=", FilterOperator.NE: "<>", FilterOperator.GT: ">",
            FilterOperator.GTE: ">=", FilterOperator.LT: "<", FilterOperator.LTE: "<=",
        }
        for item in plan.filters:
            if not isinstance(item.column, str):
                raise QueryPlanningError("qualified ColumnRef values are reserved for joined queries")
            column = _quote_identifier(item.column)
            if item.operator in operators:
                clauses.append(f"{column} {operators[item.operator]} ?")
                parameters.append(item.value)
            elif item.operator in {FilterOperator.IN, FilterOperator.NOT_IN}:
                if not isinstance(item.value, (tuple, list)) or not item.value:
                    raise QueryPlanningError("IN filters require a non-empty list of values")
                values: tuple[QueryScalar, ...] = tuple(item.value)
                placeholders = ", ".join("?" for _ in values)
                keyword = "NOT IN" if item.operator is FilterOperator.NOT_IN else "IN"
                clauses.append(f"{column} {keyword} ({placeholders})")
                parameters.extend(values)
            elif item.operator is FilterOperator.IS_NULL:
                clauses.append(f"{column} IS NULL")
            else:
                clauses.append(f"{column} IS NOT NULL")
        sql += " WHERE " + " AND ".join(f"({item})" for item in clauses)
    if plan.group_by:
        sql += " GROUP BY " + ", ".join(_quote_identifier(item) for item in groups)
    if plan.order_by:
        sql += " ORDER BY " + ", ".join(
            f"{_quote_identifier(item.output_name)} {item.direction.value.upper()}"
            for item in plan.order_by
        )
    sql += " LIMIT ?"
    parameters.append(plan.limit)
    validated = validate_read_only_sql(sql, dialect="duckdb")
    return CompiledQuery(
        sql=validated.sql, parameters=tuple(parameters), dialect=validated.dialect,
        source_id=source_id, schema_fingerprint=snapshot.fingerprint,
        semantic_fingerprint=plan.semantic_fingerprint,
    )

class QueryPlannerIdentity(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    planner_id: str = Field(min_length=1)
    version: str = Field(min_length=1)
    artifact_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    prompt_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @property
    def reference(self) -> str:
        return f"{self.planner_id}@{self.version}#sha256:{self.artifact_sha256}"



@dataclass(frozen=True, slots=True)
class DeterministicQueryPlanner:
    """Offline reference adapter for a pre-authored plan, not an NL model."""

    template: QueryPlan
    planner_id: str = "deterministic-query-plan"
    planner_version: str = "1"

    @property
    def identity(self) -> QueryPlannerIdentity:
        canonical = json.dumps(
            {
                "planner_id": self.planner_id,
                "version": self.planner_version,
                "template": self.template.model_dump(mode="json"),
            },
            sort_keys=True, separators=(",", ":"),
        ).encode("utf-8")
        prompt = hashlib.sha256(b"pre-authored-query-plan:v1").hexdigest()
        return QueryPlannerIdentity(
            planner_id=self.planner_id,
            version=self.planner_version,
            artifact_sha256=hashlib.sha256(canonical).hexdigest(),
            prompt_sha256=prompt,
        )

    def plan(self, question: str, snapshot: SchemaSnapshot) -> QueryPlan:
        if not question.strip():
            raise QueryInputError("question must not be empty")
        if self.template.schema_fingerprint != snapshot.fingerprint:
            raise QueryPlanningError("query plan schema fingerprint is stale")
        return self.template


@dataclass(frozen=True, slots=True)
class QueryPlanningResult:
    query: CompiledQuery
    result: QueryExecutionResult
    evidence_id: str
    evidence_sequence: int
    planner_reference: str
    prompt_sha256: str



class QueryPlanningRuntime:
    """Discover schema, plan, compile, execute, and persist execution evidence."""

    def __init__(
        self,
        *,
        source_id: str,
        data_source: DataSource,
        executor: QueryExecutor,
        evidence_store: EvidenceStore,
        clock: Clock | None = None,
        event_sink: EventSink | None = None,
        semantic_model: SemanticModel | None = None,
    ) -> None:
        if not source_id.strip():
            raise ValueError("source_id must not be empty")
        self._source_id = source_id
        self._data_source = data_source
        self._executor = executor
        self._evidence_store = evidence_store
        self._clock = clock or SystemClock()
        self._event_sink = event_sink or LoggingEventSink(self._clock)
        self._semantic_model = semantic_model

    async def run(
        self,
        question: str,
        planner: QueryPlanner,
        *,
        max_rows: int | None = None,
        max_output_bytes: int | None = None,
        max_execution_seconds: float | None = None,
    ) -> QueryPlanningResult:
        if not question.strip():
            raise QueryInputError("question must not be empty")
        snapshot = self._data_source.snapshot()
        identity = planner.identity
        plan = planner.plan(question, snapshot)
        if self._semantic_model is not None:
            try:
                self._semantic_model.validate_against(snapshot)
            except ValueError as exc:
                raise QueryPlanningError(str(exc)) from exc
            if plan.semantic_fingerprint != self._semantic_model.fingerprint:
                raise QueryPlanningError("query plan semantic fingerprint is missing or stale")
        elif plan.semantic_fingerprint is not None:
            raise QueryPlanningError("query plan references a semantic model that is not configured")
        if max_rows is not None:
            if isinstance(max_rows, bool) or max_rows < 1:
                raise ValueError("max_rows must be a positive integer")
            plan = plan.model_copy(update={"limit": min(plan.limit or max_rows, max_rows)})
        if max_output_bytes is not None and (
            isinstance(max_output_bytes, bool)
            or max_output_bytes < 1
        ):
            raise ValueError("max_output_bytes must be a positive integer")
        if max_execution_seconds is not None and (
            isinstance(max_execution_seconds, bool)
            or not math.isfinite(max_execution_seconds)
            or max_execution_seconds <= 0
        ):
            raise ValueError("max_execution_seconds must be finite and positive")
        query_plan_sha256 = hashlib.sha256(
            json.dumps(
                plan.model_dump(mode="json"),
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            ).encode("utf-8")
        ).hexdigest()
        query = compile_query_plan(
            plan, snapshot=snapshot, source_id=self._source_id,
            semantic_model=self._semantic_model,
        )
        # Detect DDL/schema changes that occur while a planner is running. The
        # executor still receives only the compiled, fingerprint-bound query.
        current_snapshot = self._data_source.snapshot()
        if current_snapshot.fingerprint != snapshot.fingerprint:
            raise QueryPlanningError(
                "schema changed during planning; discard this plan and retry against a fresh snapshot"
            )
        started = time.perf_counter()
        try:
            execution = self._executor.execute(
                query.sql, query.parameters, dialect=query.dialect
            )
            result = (
                await asyncio.wait_for(execution, timeout=max_execution_seconds)
                if max_execution_seconds is not None
                else await execution
            )
        except TimeoutError as exc:
            error = QueryBudgetExceededError("query exceeded the configured execution time budget")
            self._event_sink.emit(
                "execution_budget_exceeded", component="query_runtime", error=error
            )
            raise error from exc
        execution_ms = (time.perf_counter() - started) * 1_000
        exceeded = (
            (max_rows is not None and (len(result.rows) > max_rows or result.captured_rows > max_rows))
            or (max_output_bytes is not None and result.output_bytes > max_output_bytes)
        )
        if exceeded:
            error = QueryBudgetExceededError("query result exceeded the configured host budget")
            self._event_sink.emit(
                "execution_budget_exceeded", component="query_runtime", error=error
            )
            raise error
        evidence = create_execution_evidence(
            sql=query.sql,
            dialect=query.dialect,
            result=result,
            source_id=query.source_id,
            schema_fingerprint=query.schema_fingerprint,
            semantic_fingerprint=query.semantic_fingerprint,
            query_plan_sha256=query_plan_sha256,
            execution_ms=execution_ms,
            clock=self._clock,
        )
        try:
            sequence = self._evidence_store.append(evidence)
        except Exception as exc:
            self._event_sink.emit(
                "evidence_persistence_failed", component="evidence_store", error=exc
            )
            raise
        return QueryPlanningResult(
            query=query,
            result=result,
            evidence_id=evidence.evidence_id,
            evidence_sequence=sequence,
            planner_reference=identity.reference,
            prompt_sha256=identity.prompt_sha256,
        )


__all__ = [
    "AggregateFunction",
    "AggregateSpec",
    "CompiledQuery",
    "DataSource",
    "DeterministicQueryPlanner",
    "EvidenceStore",
    "FilterOperator",
    "QueryExecutionResult",
    "QueryExecutor",
    "QueryFilter",
    "QueryInputError",
    "QueryBudgetExceededError",
    "QueryPlan",
    "QueryPlanner",
    "QueryPlannerIdentity",
    "QueryPlanningError",
    "QueryPlanningResult",
    "QueryPlanningRuntime",
    "QueryScalar",
    "QuerySort",
    "SortDirection",
    "compile_query_plan",
]

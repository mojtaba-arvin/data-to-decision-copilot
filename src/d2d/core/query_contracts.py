"""Backend-neutral typed contracts for analytical query planning."""
from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, model_validator

_MAX_LIMIT = 1_000
_MAX_FILTER_VALUES = 100
QueryScalar = str | int | float | bool


class FilterOperator(StrEnum):
    EQ = "eq"
    NE = "ne"
    GT = "gt"
    GTE = "gte"
    LT = "lt"
    LTE = "lte"
    IN = "in"
    NOT_IN = "not_in"
    IS_NULL = "is_null"
    IS_NOT_NULL = "is_not_null"


class SortDirection(StrEnum):
    ASC = "asc"
    DESC = "desc"


class AggregateFunction(StrEnum):
    COUNT = "count"
    SUM = "sum"
    AVG = "avg"
    MIN = "min"
    MAX = "max"


class QueryFilter(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    column: str = Field(min_length=1)
    operator: FilterOperator
    value: QueryScalar | tuple[QueryScalar, ...] | list[QueryScalar] | None = None

    @model_validator(mode="after")
    def validate_value(self) -> QueryFilter:
        if self.operator in {FilterOperator.IS_NULL, FilterOperator.IS_NOT_NULL}:
            if self.value is not None:
                raise ValueError("null operators must not include a value")
        elif self.operator in {FilterOperator.IN, FilterOperator.NOT_IN}:
            if not isinstance(self.value, (tuple, list)) or not self.value:
                raise ValueError("IN operators require a non-empty list of values")
            if len(self.value) > _MAX_FILTER_VALUES:
                raise ValueError(f"IN filters are limited to {_MAX_FILTER_VALUES} values")
            if any(not _is_scalar(item) for item in self.value):
                raise ValueError("filter values must be scalar")
        elif not _is_scalar(self.value):
            raise ValueError("filter values must be scalar; use IS NULL for null checks")
        return self


class AggregateSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    function: AggregateFunction
    column: str | None = None
    alias: str = Field(min_length=1)

    @model_validator(mode="after")
    def validate_target(self) -> AggregateSpec:
        if self.function is AggregateFunction.COUNT and self.column is None:
            return self
        if self.column is None:
            raise ValueError(f"{self.function.value} requires a column")
        return self


class QuerySort(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    output_name: str = Field(min_length=1)
    direction: SortDirection = SortDirection.ASC


class QueryPlan(BaseModel):
    """Provider output is data, never executable SQL."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_name: str = Field(min_length=1)
    table_name: str = Field(min_length=1)
    schema_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    semantic_fingerprint: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    columns: tuple[str, ...] = ()
    aggregates: tuple[AggregateSpec, ...] = ()
    filters: tuple[QueryFilter, ...] = ()
    group_by: tuple[str, ...] = ()
    order_by: tuple[QuerySort, ...] = ()
    limit: int = Field(default=100, ge=1, le=_MAX_LIMIT)

    @model_validator(mode="after")
    def validate_shape(self) -> QueryPlan:
        if not self.columns and not self.aggregates:
            raise ValueError("query plan must select at least one column or aggregate")
        if len(self.columns) != len(set(self.columns)):
            raise ValueError("selected columns must be unique")
        if len(self.group_by) != len(set(self.group_by)):
            raise ValueError("group_by columns must be unique")
        if len({item.alias for item in self.aggregates}) != len(self.aggregates):
            raise ValueError("aggregate aliases must be unique")
        if set(self.group_by) - set(self.columns):
            raise ValueError("group_by columns must also be selected")
        if self.aggregates and set(self.columns) != set(self.group_by):
            raise ValueError("every non-aggregate selected column must be included in GROUP BY")
        return self


def _is_scalar(value: object) -> bool:
    return isinstance(value, (str, int, float, bool))


__all__ = [
    "AggregateFunction",
    "AggregateSpec",
    "FilterOperator",
    "QueryFilter",
    "QueryPlan",
    "QueryScalar",
    "QuerySort",
    "SortDirection",
]

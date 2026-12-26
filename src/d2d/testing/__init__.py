"""Optional conformance tools for third-party adapter authors."""

from d2d.testing.conformance import (
    ConformanceError,
    ConformanceReport,
    assert_data_source_conforms,
    assert_evidence_store_conforms,
    assert_incremental_source_conforms,
    assert_planner_provider_conforms,
    assert_policy_engine_conforms,
    assert_query_executor_conforms,
    assert_query_history_store_conforms,
    assert_query_planner_conforms,
    assert_structured_plan_provider_conforms,
    assert_trace_store_conforms,
)

__all__ = [
    "ConformanceError",
    "ConformanceReport",
    "assert_data_source_conforms",
    "assert_evidence_store_conforms",
    "assert_incremental_source_conforms",
    "assert_query_executor_conforms",
    "assert_query_history_store_conforms",
    "assert_query_planner_conforms",
    "assert_planner_provider_conforms",
    "assert_policy_engine_conforms",
    "assert_structured_plan_provider_conforms",
    "assert_trace_store_conforms",
]

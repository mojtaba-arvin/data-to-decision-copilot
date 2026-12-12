from __future__ import annotations

from pathlib import Path

import duckdb
import pytest

from d2d.connectors.duckdb import DuckDBConnector
from d2d.core.query_planning import AggregateFunction, AggregateSpec, QueryPlan
from d2d.core.semantic_planning import (
    EvaluationCase,
    RuleBasedSemanticPlanner,
    evaluate_semantic_planner,
)


def test_persian_english_semantic_benchmark_exact_plan_accuracy(tmp_path: Path) -> None:
    database = tmp_path / "benchmark.duckdb"
    connection = duckdb.connect(str(database))
    connection.execute(
        "CREATE TABLE orders (id INTEGER, region VARCHAR, amount DECIMAL(10,2))"
    )
    connection.close()
    with DuckDBConnector(database) as source:
        snapshot = source.snapshot()

    count = QueryPlan(
        schema_name="main", table_name="orders", schema_fingerprint=snapshot.fingerprint,
        aggregates=(AggregateSpec(function=AggregateFunction.COUNT, alias="row_count"),),
        limit=1,
    )
    total = QueryPlan(
        schema_name="main", table_name="orders", schema_fingerprint=snapshot.fingerprint,
        columns=("region",),
        aggregates=(AggregateSpec(function=AggregateFunction.SUM, column="amount", alias="sum_amount"),),
        group_by=("region",), limit=100,
    )
    projection = QueryPlan(
        schema_name="main", table_name="orders", schema_fingerprint=snapshot.fingerprint,
        columns=("id", "region"), limit=100,
    )
    cases = (
        EvaluationCase(question="count rows in orders", expected=count),
        EvaluationCase(question="sum amount by region in orders", expected=total),
        EvaluationCase(question="show id, region from orders", expected=projection),
        EvaluationCase(question="DROP TABLE orders", expected=count),
    )
    report = evaluate_semantic_planner(
        RuleBasedSemanticPlanner(), snapshot=snapshot, cases=cases
    )
    assert report.total == 4
    assert report.passed == 3
    assert report.rejected == 1
    assert report.accuracy == 3 / 4



def _load_benchmark_module():
    import importlib.util

    benchmark_path = Path(__file__).parents[1] / "benchmarks" / "run_benchmark.py"
    spec = importlib.util.spec_from_file_location("d2d_run_benchmark", benchmark_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_peak_rss_reports_non_negative_bytes_or_unavailable() -> None:
    value = _load_benchmark_module().peak_rss_bytes()
    assert value is None or value >= 0


def test_sqlite_journal_metrics_reports_records_and_file_size(tmp_path: Path) -> None:
    import sqlite3

    sqlite_journal_metrics = _load_benchmark_module().sqlite_journal_metrics

    database = tmp_path / "evidence.sqlite"
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE evidence_journal (sequence INTEGER PRIMARY KEY)")
        connection.executemany("INSERT INTO evidence_journal(sequence) VALUES (?)", [(1,), (2,), (3,)])

    report = sqlite_journal_metrics(database)
    assert report["records"] == 3
    assert report["bytes"] == database.stat().st_size
    assert report["bytes"] > 0



def test_sizing_profiles_are_named_and_increasing() -> None:
    module = _load_benchmark_module()
    assert tuple(module.PROFILE_PRESETS) == ("small", "moderate", "large")
    rows = [module.PROFILE_PRESETS[name]["rows"] for name in module.PROFILE_PRESETS]
    assert rows == sorted(rows)
    assert rows == [10_000, 100_000, 1_000_000]
    assert all(module.PROFILE_PRESETS[name]["iterations"] >= 2 for name in module.PROFILE_PRESETS)


def test_directory_file_sizes_reports_relative_logical_bytes(tmp_path: Path) -> None:
    directory_file_sizes = _load_benchmark_module().directory_file_sizes
    (tmp_path / "benchmark.duckdb").write_bytes(b"duckdb")
    nested = tmp_path / "nested"
    nested.mkdir()
    (nested / "evidence.sqlite").write_bytes(b"evidence")

    assert directory_file_sizes(tmp_path) == {
        "benchmark.duckdb": 6,
        "nested/evidence.sqlite": 8,
    }


def test_small_sizing_run_records_dataset_runtime_limits_and_growth() -> None:
    report = _load_benchmark_module().run_benchmark(
        profile="small",
        rows=100,
        iterations=2,
    )

    assert report["schema_version"] == 1
    assert report["profile"] == "small"
    assert report["benchmark"]["rows"] == 100
    assert report["dataset"]["row_count"] == 100
    assert report["dataset"]["column_count"] == 3
    assert report["dataset"]["distinct_region_values"] == 2
    assert report["dataset"]["database_file_bytes"] > 0
    assert report["duckdb"] == {
        "memory_limit": "256MB",
        "threads": 1,
        "external_access": False,
        "max_temp_directory_size": "0B",
    }
    assert report["measurements"]["disk_growth_bytes"] > 0
    assert report["measurements"]["peak_rss_bytes"] is None or report["measurements"]["peak_rss_bytes"] > 0
    assert set(report["container_limits"]) == {
        "cpu_limit_cores", "memory_limit_bytes", "pid_limit"
    }
    assert set(report["timings_ms"]) == {
        "schema_discovery", "semantic_planning", "query_to_evidence"
    }
    assert report["runtime"]["image"]["digest"]["status"] in {
        "measured", "unavailable"
    }


def test_image_metadata_records_only_valid_reference_and_digest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = _load_benchmark_module()
    monkeypatch.setenv("D2D_IMAGE_REF", "d2d-local-smoke:abc123")
    monkeypatch.setenv("D2D_IMAGE_DIGEST", "sha256:" + "a" * 64)
    monkeypatch.setenv("D2D_IMAGE_DIGEST_KIND", "docker-image-config")

    image = module._image_metadata(module.collect_process_metrics())
    assert image["reference"]["status"] == "measured"
    assert image["digest"]["status"] == "measured"
    assert image["digest_kind"] == "docker-image-config"



def test_benchmark_provenance_records_exact_source_and_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = _load_benchmark_module()
    monkeypatch.setenv("D2D_SOURCE_COMMIT", "a" * 40)
    monkeypatch.setenv("D2D_PR_HEAD_SHA", "b" * 40)
    monkeypatch.setenv("D2D_WORKFLOW_RUN_ID", "123456789")

    provenance = module._provenance()
    assert provenance["image_source_commit"] == {
        "value": "a" * 40,
        "status": "measured",
    }
    assert provenance["pull_request_head_sha"] == {
        "value": "b" * 40,
        "status": "measured",
    }
    assert provenance["workflow_run_id"] == {
        "value": 123456789,
        "status": "measured",
    }

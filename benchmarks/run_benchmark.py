"""Reproducible, resource-bounded sizing benchmark for query-to-evidence workloads."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import statistics
import tempfile
import time
from pathlib import Path
from typing import Any

import duckdb

from d2d.connectors.duckdb import DuckDBConnector
from d2d.core.evidence_store import SQLiteEvidenceStore
from d2d.core.query_planning import QueryPlanningRuntime
from d2d.core.semantic_planning import RuleBasedSemanticPlanner
from d2d.core.sql_executor import DuckDBQueryExecutor, ExecutionLimits
from d2d.runtime_metrics import collect_process_metrics

DUCKDB_MEMORY_LIMIT = "256MB"
DUCKDB_THREADS = 1
PROFILE_PRESETS: dict[str, dict[str, int]] = {
    "small": {"rows": 10_000, "iterations": 10},
    "moderate": {"rows": 100_000, "iterations": 20},
    "large": {"rows": 1_000_000, "iterations": 10},
}


def percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round((len(ordered) - 1) * fraction)))
    return ordered[index]


def peak_rss_bytes() -> int | None:
    """Return process high-water RSS in bytes where the OS exposes it."""
    measurement = collect_process_metrics()["rss_peak_bytes"]
    value = measurement["value"]
    return int(value) if measurement["status"] == "measured" and value is not None else None


def directory_file_sizes(root: Path) -> dict[str, int]:
    """Return relative regular-file sizes without exposing the temporary root path."""
    return {
        path.relative_to(root).as_posix(): path.stat().st_size
        for path in sorted(root.rglob("*"))
        if path.is_file() and not path.is_symlink()
    }


def sqlite_journal_metrics(path: Path) -> dict[str, int]:
    """Report the on-disk evidence journal footprint and committed record count."""
    import sqlite3

    with sqlite3.connect(path) as connection:
        records = int(connection.execute("SELECT COUNT(*) FROM evidence_journal").fetchone()[0])
    return {"records": records, "bytes": path.stat().st_size}


def _image_metadata(process_metrics: dict[str, Any]) -> dict[str, Any]:
    image_ref = os.environ.get("D2D_IMAGE_REF", "")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,255}", image_ref):
        image_ref = ""
    digest = process_metrics["runtime"]["image_digest"]
    digest_kind = os.environ.get("D2D_IMAGE_DIGEST_KIND", "")
    if digest["status"] != "measured" or digest_kind not in {
        "docker-image-config",
        "oci-manifest",
    }:
        digest_kind = ""
    return {
        "reference": (
            {"value": image_ref, "status": "measured", "source": "D2D_IMAGE_REF"}
            if image_ref
            else {"value": None, "status": "unavailable", "reason": "D2D_IMAGE_REF is not configured"}
        ),
        "digest": digest,
        "digest_kind": digest_kind or None,
    }


def _provenance() -> dict[str, Any]:
    source_commit = os.environ.get("D2D_SOURCE_COMMIT", "")
    head_sha = os.environ.get("D2D_PR_HEAD_SHA", "")
    run_id = os.environ.get("D2D_WORKFLOW_RUN_ID", "")
    return {
        "image_source_commit": (
            {"value": source_commit, "status": "measured"}
            if re.fullmatch(r"[0-9a-f]{40}", source_commit)
            else {"value": None, "status": "unavailable"}
        ),
        "pull_request_head_sha": (
            {"value": head_sha, "status": "measured"}
            if re.fullmatch(r"[0-9a-f]{40}", head_sha)
            else {"value": None, "status": "unavailable"}
        ),
        "workflow_run_id": (
            {"value": int(run_id), "status": "measured"}
            if re.fullmatch(r"[0-9]{1,20}", run_id)
            else {"value": None, "status": "unavailable"}
        ),
    }


def run_benchmark(*, profile: str, rows: int, iterations: int) -> dict[str, Any]:
    cpu_started = time.process_time()
    with tempfile.TemporaryDirectory(prefix="d2d-benchmark-") as directory:
        root = Path(directory)
        before_sizes = directory_file_sizes(root)
        database = root / "benchmark.duckdb"
        connection = duckdb.connect(
            str(database),
            config={
                "enable_external_access": "false",
                "allow_unsigned_extensions": "false",
                "autoinstall_known_extensions": "false",
                "autoload_known_extensions": "false",
                "threads": str(DUCKDB_THREADS),
                "memory_limit": DUCKDB_MEMORY_LIMIT,
                "max_temp_directory_size": "0B",
            },
        )
        connection.execute(
            "CREATE TABLE sales AS SELECT i::BIGINT AS id, "
            "CASE WHEN i % 3 = 0 THEN 'north' ELSE 'south' END AS region, "
            "(i % 10000)::DOUBLE / 100 AS amount "
            "FROM range(?) AS rows(i)",
            [rows],
        )
        dataset_dimensions = connection.execute(
            "SELECT COUNT(*), COUNT(DISTINCT region) FROM sales"
        ).fetchone()
        if dataset_dimensions is None:
            raise RuntimeError("benchmark dataset dimensions could not be measured")
        dataset_row_count, distinct_regions = dataset_dimensions
        columns = [
            {"name": str(item[1]), "type": str(item[2])}
            for item in connection.execute("PRAGMA table_info('sales')").fetchall()
        ]
        connection.close()

        source = DuckDBConnector(database, memory_limit=DUCKDB_MEMORY_LIMIT)
        source.open()
        planner = RuleBasedSemanticPlanner()
        evidence_store = SQLiteEvidenceStore(root / "evidence.sqlite")
        runtime = QueryPlanningRuntime(
            source_id="benchmark-sales",
            data_source=source,
            executor=DuckDBQueryExecutor(
                database,
                limits=ExecutionLimits(memory_limit=DUCKDB_MEMORY_LIMIT),
            ),
            evidence_store=evidence_store,
        )
        try:
            schema_samples: list[float] = []
            plan_samples: list[float] = []
            for _ in range(iterations):
                started = time.perf_counter()
                snapshot = source.snapshot()
                schema_samples.append((time.perf_counter() - started) * 1_000)
                started = time.perf_counter()
                planner.plan("count rows in sales", snapshot)
                plan_samples.append((time.perf_counter() - started) * 1_000)

            async def measure() -> list[float]:
                # One warm-up is excluded from the reported sample.
                await runtime.run("count rows in sales", planner)
                samples: list[float] = []
                for _ in range(iterations):
                    started = time.perf_counter()
                    result = await runtime.run("count rows in sales", planner)
                    if result.result.rows != ((rows,),):
                        raise RuntimeError("benchmark result did not match generated row count")
                    samples.append((time.perf_counter() - started) * 1_000)
                return samples

            end_to_end = asyncio.run(measure())
        finally:
            source.close()

        journal = sqlite_journal_metrics(root / "evidence.sqlite")
        after_sizes = directory_file_sizes(root)
        disk_before = sum(before_sizes.values())
        disk_after = sum(after_sizes.values())
        process_metrics = collect_process_metrics()
        cpu_seconds = round(time.process_time() - cpu_started, 3)
        peak_rss = process_metrics["rss_peak_bytes"]["value"]
        report = {
            "schema_version": 1,
            "profile": profile,
            "provenance": _provenance(),
            "benchmark": {
                "rows": rows,
                "iterations": iterations,
                "warmup_iterations": 1,
                "units": "milliseconds",
            },
            "dataset": {
                "table": "sales",
                "row_count": int(dataset_row_count),
                "column_count": len(columns),
                "columns": columns,
                "distinct_region_values": int(distinct_regions),
                "generator": "DuckDB range; deterministic synthetic rows",
                "database_file_bytes": database.stat().st_size,
            },
            "runtime": {
                "package_version": process_metrics["runtime"]["package_version"],
                "python_version": process_metrics["runtime"]["python_version"],
                "platform": process_metrics["runtime"]["platform"],
                "image": _image_metadata(process_metrics),
            },
            "container_limits": process_metrics["container_limits"],
            "process": process_metrics,
            "measurements": {
                "process_cpu_seconds": cpu_seconds,
                "peak_rss_bytes": peak_rss,
                "disk_growth_bytes": disk_after - disk_before,
                "disk_usage": {
                    "before_bytes": disk_before,
                    "after_bytes": disk_after,
                    "files": after_sizes,
                    "measurement": "sum of regular-file logical lengths",
                },
                "evidence_journal": journal,
            },
            "duckdb": {
                "memory_limit": DUCKDB_MEMORY_LIMIT,
                "threads": DUCKDB_THREADS,
                "external_access": False,
                "max_temp_directory_size": "0B",
            },
            "timings_ms": {
                "schema_discovery": {
                    "median": round(statistics.median(schema_samples), 3),
                    "p95": round(percentile(schema_samples, 0.95), 3),
                },
                "semantic_planning": {
                    "median": round(statistics.median(plan_samples), 3),
                    "p95": round(percentile(plan_samples, 0.95), 3),
                },
                "query_to_evidence": {
                    "median": round(statistics.median(end_to_end), 3),
                    "p95": round(percentile(end_to_end, 0.95), 3),
                },
            },
            "limitations": [
                "Peak RSS includes setup and warm-up for this process.",
                "Disk growth sums logical file lengths in the isolated benchmark directory; filesystem allocation overhead is excluded.",
                "Process metrics and cgroup limits are not per-tenant OS accounting.",
                "Results are local regression evidence, not cross-machine capacity guarantees.",
            ],
        }
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=tuple(PROFILE_PRESETS), default="moderate")
    parser.add_argument("--rows", type=int, help="Override the selected profile's row count")
    parser.add_argument("--iterations", type=int, help="Override the selected profile's sample count")
    parser.add_argument("--output", type=Path, help="Optional path for the JSON report")
    args = parser.parse_args()
    defaults = PROFILE_PRESETS[args.profile]
    rows = defaults["rows"] if args.rows is None else args.rows
    iterations = defaults["iterations"] if args.iterations is None else args.iterations
    if rows < 1 or iterations < 2:
        parser.error("--rows must be positive and --iterations must be at least 2")

    report = run_benchmark(profile=args.profile, rows=rows, iterations=iterations)
    encoded = json.dumps(report, indent=2, sort_keys=True)
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(encoded + "\n", encoding="utf-8")
    print(encoded)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Import the public Chinook SQLite sample into DuckDB and smoke-test D2D."""

from __future__ import annotations

import argparse
import asyncio
import json
import sqlite3
from pathlib import Path
from typing import Any

import duckdb

from d2d.connectors.duckdb import DuckDBConnector
from d2d.core.evidence_store import SQLiteEvidenceStore
from d2d.core.query_planning import QueryPlanningRuntime
from d2d.core.semantic_planning import RuleBasedSemanticPlanner
from d2d.core.sql_executor import DuckDBQueryExecutor


def _quote(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def _duckdb_type(declared: str) -> str:
    value = declared.upper()
    if "INT" in value or "BOOL" in value:
        return "BIGINT"
    if any(token in value for token in ("CHAR", "CLOB", "TEXT")):
        return "VARCHAR"
    if any(token in value for token in ("REAL", "FLOA", "DOUB")):
        return "DOUBLE"
    if any(token in value for token in ("NUM", "DEC")):
        return "DECIMAL(18,4)"
    if "BLOB" in value:
        return "BLOB"
    if "DATE" in value or "TIME" in value:
        return "TIMESTAMP"
    return "VARCHAR"


def import_sqlite_to_duckdb(source: Path, target: Path) -> dict[str, int]:
    """Copy tables using SQLite's standard library; no external extension required."""
    if not source.is_file():
        raise FileNotFoundError(source)
    target.parent.mkdir(parents=True, exist_ok=True)
    sqlite = sqlite3.connect(f"file:{source.resolve()}?mode=ro", uri=True)
    duck = duckdb.connect(str(target))
    counts: dict[str, int] = {}
    try:
        table_names = [
            row[0]
            for row in sqlite.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )
        ]
        for table in table_names:
            columns = sqlite.execute(f"PRAGMA table_info({_quote(table)})").fetchall()
            if not columns:
                continue
            definitions = ", ".join(
                f"{_quote(str(column[1]))} {_duckdb_type(str(column[2]))}"
                for column in columns
            )
            duck.execute(f"CREATE TABLE {_quote(table)} ({definitions})")
            column_names = [str(column[1]) for column in columns]
            projection = ", ".join(_quote(name) for name in column_names)
            rows = sqlite.execute(
                f"SELECT {projection} FROM {_quote(table)}"
            ).fetchall()
            placeholders = ", ".join("?" for _ in column_names)
            duck.executemany(
                f"INSERT INTO {_quote(table)} VALUES ({placeholders})",
                rows,
            )
            counts[table] = len(rows)
    finally:
        duck.close()
        sqlite.close()
    return counts


async def evaluate(database: Path, evidence_path: Path) -> dict[str, Any]:
    source = DuckDBConnector(database)
    source.open()
    runtime = QueryPlanningRuntime(
        source_id="chinook-public-sample",
        data_source=source,
        executor=DuckDBQueryExecutor(database),
        evidence_store=SQLiteEvidenceStore(evidence_path),
    )
    try:
        planner = RuleBasedSemanticPlanner()
        results = {}
        for question, expected in (
            ("count rows in Customer", 59),
            ("count rows in Invoice", 412),
        ):
            result = await runtime.run(question, planner)
            rows = result.result.rows
            if rows != ((expected,),):
                raise AssertionError(
                    f"{question!r}: expected {expected}, received {rows!r}"
                )
            results[question] = {"rows": [list(row) for row in rows], "expected": expected}
        return results
    finally:
        source.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Canonical Chinook SQLite database")
    parser.add_argument("--output", type=Path, default=Path("artifacts/chinook.duckdb"))
    parser.add_argument(
        "--evidence",
        type=Path,
        default=Path("artifacts/chinook-evidence.sqlite"),
    )
    args = parser.parse_args()
    counts = import_sqlite_to_duckdb(args.source, args.output)
    results = asyncio.run(evaluate(args.output, args.evidence))
    print(json.dumps({
        "source": "Chinook SQLite sample",
        "source_url": (
            "https://github.com/lerocha/chinook-database/blob/master/"
            "ChinookDatabase/DataSources/Chinook_Sqlite.sqlite"
        ),
        "license_url": "https://github.com/lerocha/chinook-database/blob/master/LICENSE.md",
        "source_sha256": __import__("hashlib").sha256(args.source.read_bytes()).hexdigest(),
        "table_rows": counts,
        "d2d_query_smoke": results,
        "interpretation": (
            "A compact relational connector/query smoke benchmark only; "
            "not a representative enterprise KPI or text-to-SQL accuracy benchmark."
        ),
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

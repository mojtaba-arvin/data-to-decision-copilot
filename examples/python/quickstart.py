#!/usr/bin/env python3
"""Runnable Python-first Engine quickstart using only public d2d imports."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import duckdb

from d2d import Engine, EngineCapability, EngineConfig, ExecutionContext, QueryRequest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, required=True)
    args = parser.parse_args()
    catalog = args.catalog.expanduser().resolve()
    catalog.parent.mkdir(parents=True, exist_ok=True)

    with duckdb.connect(str(catalog)) as connection:
        connection.execute("CREATE TABLE sales (amount DOUBLE)")
        connection.execute("INSERT INTO sales VALUES (10.0), (20.0)")

    context = ExecutionContext(
        subject_id="quickstart-user",
        purpose="quickstart",
        capabilities=frozenset(EngineCapability),
    )
    with Engine.open(
        EngineConfig(
            catalog_path=str(catalog),
            evidence_path=str(catalog.with_suffix(".evidence.sqlite")),
            history_path=str(catalog.with_suffix(".history.sqlite")),
            trace_path=str(catalog.with_suffix(".traces.sqlite")),
        )
    ) as engine:
        result = engine.query(QueryRequest("count rows in sales"), context=context)
        evidence = engine.get_evidence(result.evidence_id, context=context)
        evidence_report = engine.verify_evidence(context=context)
        trace_report = engine.verify_traces(context=context)

    print(
        json.dumps(
            {
                "question": result.question,
                "columns": list(result.columns),
                "rows": [list(row) for row in result.rows],
                "evidence_id": result.evidence_id,
                "evidence_found": evidence is not None,
                "evidence_valid": evidence_report.valid,
                "trace_journal_valid": trace_report.valid,
                "trace_records_checked": trace_report.records_checked,
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()

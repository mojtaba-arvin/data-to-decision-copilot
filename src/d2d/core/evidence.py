"""Server-side construction of immutable execution-derived evidence."""
from __future__ import annotations

import hashlib
import json
import uuid
from typing import Any

from d2d.core.contracts import Evidence, EvidenceStatus
from d2d.core.sql_guard import validate_read_only_sql
from d2d.protocols import Clock, QueryExecutionResult
from d2d.runtime_services import SystemClock


def _canonical_json(value: Any) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
        allow_nan=False,
    ).encode("utf-8")


def create_execution_evidence(
    *,
    sql: str,
    dialect: str,
    result: QueryExecutionResult,
    source_id: str,
    schema_fingerprint: str,
    execution_ms: float,
    semantic_fingerprint: str | None = None,
    query_plan_sha256: str | None = None,
    data_version: str | None = None,
    clock: Clock | None = None,
) -> Evidence:
    """Build evidence from executor output; never accept model-authored evidence.

    Parameter values are intentionally not retained or hashed: low-entropy
    secrets and identifiers can be recovered from unsalted hashes.
    """
    if not source_id.strip():
        raise ValueError("source_id must not be empty")
    if not schema_fingerprint.strip():
        raise ValueError("schema_fingerprint must not be empty")
    if execution_ms < 0:
        raise ValueError("execution_ms must not be negative")

    validated = validate_read_only_sql(sql, dialect=dialect)
    columns = result.columns
    rows = result.rows
    if result.captured_rows != len(rows):
        raise ValueError("executor captured_rows does not match its returned rows")
    if any(len(row) != len(columns) for row in rows):
        raise ValueError("executor row width does not match returned columns")

    stored_sql = validated.sql
    if query_plan_sha256 is not None:
        if (
            len(query_plan_sha256) != 64
            or any(character not in "0123456789abcdef" for character in query_plan_sha256)
        ):
            raise ValueError("query_plan_sha256 must be a lowercase SHA-256 digest")
        marker = f"/* d2d-query-plan-sha256:{query_plan_sha256} */"
        stored_sql = f"{stored_sql.rstrip()}\n{marker}"
    # Preserve the historical one-pass digest for ordinary Evidence. When a
    # plan marker is present, hash the SQL-guard canonical form of the stored SQL.
    if query_plan_sha256 is None:
        query_bytes = validated.sql.encode("utf-8")
    else:
        stored_query = validate_read_only_sql(stored_sql, dialect=dialect)
        query_bytes = stored_query.sql.encode("utf-8")
    result_payload: dict[str, object] = {
        "columns": columns,
        "rows": rows,
        "captured_rows": result.captured_rows,
        "output_bytes": result.output_bytes,
        "truncated": result.truncated,
    }
    return Evidence(
        evidence_id=str(uuid.uuid4()),
        sql=stored_sql,
        dialect=validated.dialect,
        status=EvidenceStatus.EXECUTED,
        columns=columns,
        rows=rows,
        row_count=result.captured_rows,
        execution_ms=execution_ms,
        data_version=data_version,
        source_id=source_id,
        schema_fingerprint=schema_fingerprint,
        semantic_fingerprint=semantic_fingerprint,
        query_sha256=hashlib.sha256(query_bytes).hexdigest(),
        result_sha256=hashlib.sha256(_canonical_json(result_payload)).hexdigest(),
        executed_at=(clock or SystemClock()).now(),
        output_bytes=result.output_bytes,
        truncated=result.truncated,
    )

"""Supervised process-level DuckDB query execution.

The worker is resource-limited and killed as a process group on timeout. This is
not a complete sandbox: deployments handling hostile inputs must additionally
deny network egress and confine filesystem access with OS/container controls.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import signal
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from d2d.core.sql_executor import (
    ExecutionLimits,
    QueryExecutionError,
    QueryResult,
    QueryTimeoutError,
    QueryWorkerError,
)

_LOGGER = logging.getLogger("d2d.worker")


def _emit_worker_event(event: str, *, level: int = logging.INFO, **fields: object) -> None:
    """Emit bounded worker lifecycle metadata without query or path details."""
    _LOGGER.log(level, json.dumps({"event": event, **fields}, separators=(",", ":")))


@dataclass(frozen=True, slots=True)
class WorkerLimits:
    """Parent/worker limits; memory_bytes is a POSIX address-space ceiling."""

    process_memory_bytes: int = 2_147_483_648
    max_request_bytes: int = 1_048_576
    startup_grace_seconds: float = 2.0

    def __post_init__(self) -> None:
        if self.process_memory_bytes < 256 * 1024 * 1024:
            raise ValueError("process_memory_bytes must be at least 256 MiB")
        if not 256 <= self.max_request_bytes <= 1_048_576:
            raise ValueError("max_request_bytes must be between 256 bytes and 1 MiB")
        if self.startup_grace_seconds < 0:
            raise ValueError("startup_grace_seconds must not be negative")


class IsolatedDuckDBQueryExecutor:
    """Run each query in a fresh supervised process with bounded IPC.

    The catalog is opened read-only by DuckDB. This class does not claim network
    or filesystem sandboxing; use a container/OS policy for untrusted catalogs.
    """

    def __init__(
        self,
        database: str | Path,
        *,
        limits: ExecutionLimits | None = None,
        worker_limits: WorkerLimits | None = None,
    ) -> None:
        if os.name != "posix":
            raise RuntimeError("isolated DuckDB worker currently requires POSIX")
        self._database = str(database)
        self._limits = limits or ExecutionLimits()
        self._worker_limits = worker_limits or WorkerLimits()

    async def execute(
        self,
        sql: str,
        parameters: list[object] | tuple[object, ...] | None = None,
        *,
        dialect: str = "duckdb",
    ) -> QueryResult:
        request: dict[str, Any] = {
            "database": self._database,
            "sql": sql,
            "parameters": list(parameters or ()),
            "dialect": dialect,
            "timeout_seconds": self._limits.timeout_seconds,
            "max_rows": self._limits.max_rows,
            "max_bytes": self._limits.max_bytes,
            "duckdb_memory_limit": self._limits.memory_limit,
            "process_memory_bytes": self._worker_limits.process_memory_bytes,
        }
        payload = json.dumps(
            request, ensure_ascii=False, separators=(",", ":"), default=str
        ).encode("utf-8")
        if len(payload) > self._worker_limits.max_request_bytes:
            raise QueryExecutionError("isolated worker request exceeds configured IPC limit")

        supervised_child = os.environ.get("D2D_SUPERVISED_CHILD") == "1"
        timeout = (
            self._limits.timeout_seconds
            + self._worker_limits.startup_grace_seconds
        )
        started_at = time.monotonic()
        try:
            process = await asyncio.create_subprocess_exec(
                sys.executable,
                "-m",
                "d2d.core.isolated_worker",
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=not supervised_child,
            )
        except OSError as exc:
            _emit_worker_event(
                "query_worker_start_failed",
                level=logging.ERROR,
                error_type=type(exc).__name__,
            )
            raise QueryWorkerError("isolated DuckDB worker could not start") from exc
        _emit_worker_event(
            "query_worker_started",
            worker_pid=process.pid,
            timeout_seconds=timeout,
        )
        try:
            stdout, stderr = await asyncio.wait_for(
                process.communicate(payload), timeout=timeout
            )
        except TimeoutError as exc:
            await self._terminate(process)
            _emit_worker_event(
                "query_worker_timeout",
                level=logging.WARNING,
                duration_seconds=round(time.monotonic() - started_at, 6),
                timeout_seconds=timeout,
            )
            raise QueryTimeoutError(
                f"isolated DuckDB worker exceeded {timeout:g}s wall-clock limit"
            ) from exc
        except asyncio.CancelledError:
            await self._terminate(process)
            _emit_worker_event(
                "query_worker_cancelled",
                duration_seconds=round(time.monotonic() - started_at, 6),
            )
            raise

        if len(stdout) > self._limits.max_bytes + 65_536:
            _emit_worker_event(
                "query_worker_failed",
                level=logging.ERROR,
                failure="response_limit_exceeded",
                response_bytes=len(stdout),
            )
            raise QueryWorkerError("isolated worker response exceeded IPC limit")
        if process.returncode != 0:
            _emit_worker_event(
                "query_worker_failed",
                level=logging.ERROR,
                exit_code=process.returncode,
                stderr_bytes=len(stderr),
            )
            raise QueryWorkerError(
                f"isolated DuckDB worker exited with status {process.returncode}"
            )
        try:
            parsed: Any = json.loads(stdout)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            _emit_worker_event(
                "query_worker_failed",
                level=logging.ERROR,
                failure="malformed_response",
                error_type=type(exc).__name__,
                stderr_bytes=len(stderr),
            )
            raise QueryWorkerError("isolated DuckDB worker returned malformed IPC") from exc
        if not isinstance(parsed, dict):
            _emit_worker_event(
                "query_worker_failed", level=logging.ERROR, failure="invalid_response_type"
            )
            raise QueryWorkerError("WorkerProtocolError: response must be an object")
        response = cast(dict[str, Any], parsed)
        if not response.get("ok"):
            reported_type = response.get("error_type")
            safe_error_type = (
                reported_type
                if isinstance(reported_type, str)
                and reported_type
                in {
                    "SQLValidationError",
                    "QueryExecutionError",
                    "QueryTimeoutError",
                    "QueryWorkerError",
                    "ValueError",
                    "RuntimeError",
                    "WorkerProtocolError",
                }
                else "WorkerError"
            )
            _emit_worker_event(
                "query_worker_failed",
                level=logging.ERROR,
                failure="worker_reported_error",
                error_type=safe_error_type,
            )
            raise QueryWorkerError(
                f"isolated DuckDB worker reported {safe_error_type}"
            )

        try:
            columns_raw = response["columns"]
            rows_raw = response["rows"]
            if not isinstance(columns_raw, list) or not isinstance(rows_raw, list):
                raise TypeError("columns and rows must be arrays")
            columns = tuple(str(value) for value in cast(list[Any], columns_raw))
            rows = tuple(tuple(row) for row in cast(list[list[Any]], rows_raw))
            captured_rows = int(response["captured_rows"])
            output_bytes = int(response["output_bytes"])
            truncated = bool(response["truncated"])
        except (KeyError, TypeError, ValueError) as exc:
            _emit_worker_event(
                "query_worker_failed",
                level=logging.ERROR,
                failure="invalid_response_schema",
                error_type=type(exc).__name__,
            )
            raise QueryWorkerError("isolated worker response schema is invalid") from exc
        if (
            captured_rows != len(rows)
            or captured_rows > self._limits.max_rows
            or output_bytes > self._limits.max_bytes
            or output_bytes < 0
        ):
            _emit_worker_event(
                "query_worker_failed", level=logging.ERROR, failure="output_limit_violation"
            )
            raise QueryWorkerError("isolated worker violated output limits")
        _emit_worker_event(
            "query_worker_finished",
            outcome="success",
            duration_seconds=round(time.monotonic() - started_at, 6),
            captured_rows=captured_rows,
            output_bytes=output_bytes,
        )
        return QueryResult(
            columns=columns,
            rows=rows,
            captured_rows=captured_rows,
            output_bytes=output_bytes,
            truncated=truncated,
        )

    @staticmethod
    async def _terminate(process: asyncio.subprocess.Process) -> None:
        if process.returncode is not None:
            return
        with contextlib.suppress(ProcessLookupError):
            if os.environ.get("D2D_SUPERVISED_CHILD") == "1":
                process.kill()
            else:
                os.killpg(process.pid, signal.SIGKILL)
        await process.communicate()

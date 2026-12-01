"""Supervised process-level or Linux Docker-sandboxed DuckDB query execution.

Without a container image this provides process separation and resource limits
only. With an immutable container image it additionally applies Docker network,
filesystem, identity, capability, and cgroup controls; the Docker daemon remains
part of the trusted computing base.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import signal
import sys
import tempfile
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
    """Run each query in a fresh worker with bounded IPC.

    With no container_image, this is process isolation only. With a pinned
    container image, Linux Docker applies the OS-level isolation policy.
    """

    def __init__(
        self,
        database: str | Path,
        *,
        limits: ExecutionLimits | None = None,
        worker_limits: WorkerLimits | None = None,
        container_image: str | None = None,
        docker_binary: str = "docker",
    ) -> None:
        if os.name != "posix":
            raise RuntimeError("isolated DuckDB worker currently requires POSIX")
        self._container_image = container_image
        self._docker_binary = docker_binary
        self._host_database: Path | None = None
        if container_image is not None:
            if sys.platform != "linux":
                raise RuntimeError("OS-enforced Docker sandbox currently requires a Linux host")
            if re.fullmatch(r"sha256:[0-9a-f]{64}", container_image) is None:
                raise ValueError("sandbox image must be an immutable local sha256 image ID")
            if not docker_binary or not docker_binary.strip():
                raise ValueError("Docker executable path is required")
            supplied = Path(database).expanduser()
            if supplied.is_symlink() or not supplied.is_file():
                raise ValueError("sandbox catalog must be an existing regular, non-symlink file")
            resolved = supplied.resolve(strict=True)
            if "," in str(resolved):
                raise ValueError("sandbox catalog path must not contain a comma")
            self._host_database = resolved
            self._database = "/catalog/catalog.duckdb"
        else:
            self._database = str(database)
        self._limits = limits or ExecutionLimits()
        self._worker_limits = worker_limits or WorkerLimits()

    def _worker_command(self, cidfile: Path | None) -> list[str]:
        if self._container_image is None:
            return [sys.executable, "-m", "d2d.core.isolated_worker"]
        if cidfile is None or self._host_database is None:
            raise RuntimeError("Docker sandbox command is missing its container metadata")
        memory = str(self._worker_limits.process_memory_bytes)
        return [
            self._docker_binary,
            "run",
            "--rm",
            "--interactive",
            "--cidfile",
            str(cidfile),
            "--pull=never",
            "--network=none",
            "--read-only",
            "--memory",
            memory,
            "--memory-swap",
            memory,
            "--cpus=1",
            "--pids-limit=32",
            "--ulimit",
            "nofile=64:64",
            "--user",
            "65534:65534",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges:true",
            "--tmpfs",
            "/tmp:rw,noexec,nosuid,nodev,size=64m",
            "--mount",
            f"type=bind,src={self._host_database},dst=/catalog/catalog.duckdb,readonly",
            self._container_image,
        ]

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
        cidfile: Path | None = None
        if self._container_image is not None:
            descriptor, filename = tempfile.mkstemp(prefix="d2d-sandbox-", suffix=".cid")
            os.close(descriptor)
            os.unlink(filename)
            cidfile = Path(filename)
        command = self._worker_command(cidfile)
        timeout = (
            self._limits.timeout_seconds
            + self._worker_limits.startup_grace_seconds
        )
        started_at = time.monotonic()
        try:
            process = await asyncio.create_subprocess_exec(
                *command,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=not supervised_child,
            )
        except OSError as exc:
            if cidfile is not None:
                cidfile.unlink(missing_ok=True)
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
            await self._terminate(
                process,
                docker_binary=self._docker_binary if self._container_image is not None else None,
                cidfile=cidfile,
            )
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
            await self._terminate(
                process,
                docker_binary=self._docker_binary if self._container_image is not None else None,
                cidfile=cidfile,
            )
            _emit_worker_event(
                "query_worker_cancelled",
                duration_seconds=round(time.monotonic() - started_at, 6),
            )
            raise
        finally:
            if cidfile is not None:
                cidfile.unlink(missing_ok=True)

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
    async def _terminate(
        process: asyncio.subprocess.Process,
        *,
        docker_binary: str | None = None,
        cidfile: Path | None = None,
    ) -> None:
        if docker_binary is not None and cidfile is not None and cidfile.is_file():
            with contextlib.suppress(OSError, UnicodeError):
                container_id = cidfile.read_text(encoding="ascii").strip()
                if container_id:
                    killer: asyncio.subprocess.Process | None = None
                    try:
                        killer = await asyncio.create_subprocess_exec(
                            docker_binary,
                            "kill",
                            container_id,
                            stdin=asyncio.subprocess.DEVNULL,
                            stdout=asyncio.subprocess.DEVNULL,
                            stderr=asyncio.subprocess.DEVNULL,
                        )
                        await asyncio.wait_for(killer.communicate(), timeout=5.0)
                    except (OSError, TimeoutError):
                        if killer is not None and killer.returncode is None:
                            with contextlib.suppress(ProcessLookupError):
                                killer.kill()
                            with contextlib.suppress(OSError):
                                await killer.communicate()
        if process.returncode is not None:
            return
        with contextlib.suppress(ProcessLookupError):
            if os.environ.get("D2D_SUPERVISED_CHILD") == "1":
                process.kill()
            else:
                os.killpg(process.pid, signal.SIGKILL)
        await process.communicate()

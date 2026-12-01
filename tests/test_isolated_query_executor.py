import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import duckdb
import pytest

from d2d.core.isolated_query_executor import (
    IsolatedDuckDBQueryExecutor,
    WorkerLimits,
)
from d2d.core.sql_executor import ExecutionLimits, QueryExecutionError


def test_isolated_worker_executes_read_only_query(tmp_path: Path) -> None:
    database = tmp_path / "isolated.duckdb"
    connection = duckdb.connect(str(database))
    connection.execute("CREATE TABLE facts (value INTEGER)")
    connection.execute("INSERT INTO facts VALUES (7), (8)")
    connection.close()

    async def scenario() -> None:
        executor = IsolatedDuckDBQueryExecutor(
            database,
            limits=ExecutionLimits(timeout_seconds=5, max_rows=10, max_bytes=1024),
        )
        result = await executor.execute(
            "SELECT value FROM facts WHERE value > ? ORDER BY value", [6]
        )
        assert result.columns == ("value",)
        assert result.rows == ((7,), (8,))
        assert result.captured_rows == 2

    asyncio.run(scenario())


def test_isolated_worker_rejects_invalid_sql(tmp_path: Path) -> None:
    database = tmp_path / "isolated.duckdb"

    async def scenario() -> None:
        executor = IsolatedDuckDBQueryExecutor(database)
        with pytest.raises(QueryExecutionError, match="SQLValidationError"):
            await executor.execute("DELETE FROM facts")

    asyncio.run(scenario())


def test_isolated_worker_enforces_parent_wall_clock_deadline(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("WARNING", logger="d2d.worker")

    async def scenario() -> None:
        executor = IsolatedDuckDBQueryExecutor(
            tmp_path / "isolated.duckdb",
            limits=ExecutionLimits(timeout_seconds=0.05, max_rows=1, max_bytes=128),
            worker_limits=WorkerLimits(startup_grace_seconds=0.0),
        )
        with pytest.raises(QueryExecutionError, match="wall-clock limit"):
            await executor.execute("SELECT sum(i) FROM range(100000000000) AS t(i)")

    asyncio.run(scenario())
    assert "query_worker_timeout" in caplog.text


def test_worker_limits_reject_unsafe_values() -> None:
    with pytest.raises(ValueError):
        WorkerLimits(process_memory_bytes=1)
    with pytest.raises(ValueError):
        WorkerLimits(max_request_bytes=1)
    with pytest.raises(ValueError):
        WorkerLimits(startup_grace_seconds=-1)


def test_isolated_worker_rejects_oversized_request(tmp_path: Path) -> None:
    async def scenario() -> None:
        executor = IsolatedDuckDBQueryExecutor(
            tmp_path / "isolated.duckdb",
            worker_limits=WorkerLimits(max_request_bytes=256),
        )
        with pytest.raises(QueryExecutionError, match="request exceeds"):
            await executor.execute("SELECT '" + ("x" * 1024) + "'")

    asyncio.run(scenario())


@pytest.mark.parametrize(("supervised", "expected_new_session"), [(True, False), (False, True)])
def test_worker_process_group_depends_on_supervisor_environment(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    supervised: bool,
    expected_new_session: bool,
) -> None:
    captured: dict[str, object] = {}

    class FakeProcess:
        pid = 12345
        returncode = 0

        async def communicate(self, _payload: bytes) -> tuple[bytes, bytes]:
            return (
                json.dumps({
                    "ok": True,
                    "columns": ["value"],
                    "rows": [[1]],
                    "captured_rows": 1,
                    "output_bytes": 1,
                    "truncated": False,
                }).encode(),
                b"",
            )

    async def fake_create_subprocess_exec(*_args: object, **kwargs: Any) -> FakeProcess:
        captured["start_new_session"] = kwargs["start_new_session"]
        return FakeProcess()

    if supervised:
        monkeypatch.setenv("D2D_SUPERVISED_CHILD", "1")
    else:
        monkeypatch.delenv("D2D_SUPERVISED_CHILD", raising=False)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_create_subprocess_exec)

    async def scenario() -> None:
        executor = IsolatedDuckDBQueryExecutor(tmp_path / "catalog.duckdb")
        result = await executor.execute("SELECT 1")
        assert result.rows == ((1,),)

    asyncio.run(scenario())
    assert captured["start_new_session"] is expected_new_session


def test_supervised_worker_timeout_kills_only_worker_process(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeProcess:
        returncode: int | None = None
        killed = False

        def kill(self) -> None:
            self.killed = True

        async def communicate(self) -> tuple[bytes, bytes]:
            self.returncode = -9
            return b"", b""

    process = FakeProcess()
    monkeypatch.setenv("D2D_SUPERVISED_CHILD", "1")

    def unexpected_killpg(*_args: object) -> None:
        raise AssertionError("supervised worker must not kill the server process group")

    monkeypatch.setattr("os.killpg", unexpected_killpg)

    async def scenario() -> None:
        await IsolatedDuckDBQueryExecutor._terminate(process)  # type: ignore[arg-type]

    asyncio.run(scenario())
    assert process.killed



def test_isolated_worker_emits_redacted_lifecycle_events(
    caplog: pytest.LogCaptureFixture,
    tmp_path: Path,
) -> None:
    database = tmp_path / "private-catalog.duckdb"
    connection = duckdb.connect(str(database))
    connection.close()
    caplog.set_level("INFO", logger="d2d.worker")

    async def scenario() -> None:
        executor = IsolatedDuckDBQueryExecutor(database)
        result = await executor.execute("SELECT 'private-question'")
        assert result.rows == (("private-question",),)

    asyncio.run(scenario())

    assert "query_worker_started" in caplog.text
    assert "query_worker_finished" in caplog.text
    assert "private-question" not in caplog.text
    assert str(database) not in caplog.text


def test_isolated_worker_failure_event_redacts_stderr(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    tmp_path: Path,
) -> None:
    class FailedProcess:
        pid = 54321
        returncode = 17

        async def communicate(self, _payload: bytes) -> tuple[bytes, bytes]:
            return b"", b"private-token /private/operator/catalog"

    async def fake_create_subprocess_exec(*_args: object, **_kwargs: object) -> FailedProcess:
        return FailedProcess()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_create_subprocess_exec)
    caplog.set_level("ERROR", logger="d2d.worker")

    async def scenario() -> None:
        executor = IsolatedDuckDBQueryExecutor(tmp_path / "private-catalog.duckdb")
        with pytest.raises(QueryExecutionError, match="exited with status 17"):
            await executor.execute("SELECT 1")

    asyncio.run(scenario())

    assert "query_worker_failed" in caplog.text
    assert "private-token" not in caplog.text
    assert "/private/operator/catalog" not in caplog.text



@pytest.mark.skipif(sys.platform != "linux", reason="Docker sandbox is Linux-host only")
def test_docker_sandbox_command_enforces_isolation_and_mounts_only_catalog(
    tmp_path: Path,
) -> None:
    database = tmp_path / "catalog.duckdb"
    database.write_bytes(b"catalog")
    image = "sha256:" + ("a" * 64)
    executor = IsolatedDuckDBQueryExecutor(database, container_image=image)
    command = executor._worker_command(  # pyright: ignore[reportPrivateUsage]
        tmp_path / "worker.cid"
    )

    assert command[0:2] == ["docker", "run"]
    assert "--network=none" in command
    assert "--read-only" in command
    assert "--pull=never" in command
    assert "--memory-swap" in command
    assert "--cpus=1" in command
    assert "--pids-limit=32" in command
    assert "--cap-drop=ALL" in command
    assert "--security-opt=no-new-privileges:true" in command
    assert "--user" in command
    assert "65534:65534" in command
    assert "--tmpfs" in command
    assert f"type=bind,src={database.resolve()},dst=/catalog/catalog.duckdb,readonly" in command
    assert command[-1] == image


@pytest.mark.skipif(sys.platform != "linux", reason="Docker sandbox is Linux-host only")
def test_docker_sandbox_rejects_mutable_image_tags(tmp_path: Path) -> None:
    database = tmp_path / "catalog.duckdb"
    database.write_bytes(b"catalog")
    with pytest.raises(ValueError, match="immutable local sha256"):
        IsolatedDuckDBQueryExecutor(database, container_image="d2d-sandbox:latest")

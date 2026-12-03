from __future__ import annotations

import json
import os
import select
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import IO

import pytest

from d2d.runtime_supervisor import supervise_process


def test_supervisor_rejects_non_linux_platform(monkeypatch: pytest.MonkeyPatch) -> None:
    import d2d.runtime_supervisor as runtime_supervisor

    monkeypatch.setattr(runtime_supervisor.sys, "platform", "darwin")
    with pytest.raises(RuntimeError, match="currently requires Linux"):
        supervise_process(["true"], shutdown_timeout_seconds=1.0)


def read_line_with_timeout(
    stream: IO[str], *, description: str, timeout: float = 3.0
) -> str:
    ready, _, _ = select.select([stream], [], [], timeout)
    if not ready:
        pytest.fail(f"timed out waiting for {description}")
    line = stream.readline()
    if not line:
        pytest.fail(f"supervisor closed stdout before {description}")
    return line.strip()


def collect_supervisor_output(
    supervisor: subprocess.Popen[str], *, timeout: float = 3.0
) -> tuple[str, str]:
    stdout, stderr = supervisor.communicate(timeout=timeout)
    return stdout or "", stderr or ""


def start_supervisor(child_code: str, *, timeout: float = 1.0) -> subprocess.Popen[str]:
    supervisor_code = (
        "import sys; "
        "from d2d.runtime_supervisor import supervise_process; "
        f"raise SystemExit(supervise_process([sys.executable, '-c', {child_code!r}], "
        f"shutdown_timeout_seconds={timeout!r}))"
    )
    return subprocess.Popen(
        [sys.executable, "-c", supervisor_code],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


@pytest.mark.skipif(sys.platform != "linux", reason="Linux process groups are the verified hard-bound guarantee")
@pytest.mark.parametrize("parent_signal", [signal.SIGINT, signal.SIGTERM])
def test_supervisor_forwards_shutdown_and_exits_gracefully(parent_signal: int) -> None:
    child_code = (
        "import signal,time\n"
        "def stop(_signum, _frame): raise SystemExit(0)\n"
        "signal.signal(signal.SIGTERM, stop)\n"
        "print('ready', flush=True)\n"
        "time.sleep(60)\n"
    )
    supervisor = start_supervisor(child_code, timeout=1.0)
    assert supervisor.stdout is not None
    assert read_line_with_timeout(supervisor.stdout, description="child readiness") == "ready"

    os.kill(supervisor.pid, parent_signal)
    _, logs = collect_supervisor_output(supervisor)
    assert supervisor.returncode == 0
    assert '"event":"shutdown_signal_received"' in logs
    assert '"event":"shutdown_graceful"' in logs


@pytest.mark.skipif(
    sys.platform != "linux" or not Path("/proc").exists(),
    reason="Linux /proc is required to verify descendant cleanup",
)
def test_supervisor_deadline_kills_stuck_child_and_worker_descendants() -> None:
    descendant_code = (
        "import signal,time; "
        "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        "time.sleep(60)"
    )
    child_code = (
        "import signal,subprocess,sys,time\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        f"worker = subprocess.Popen([sys.executable, '-c', {descendant_code!r}])\n"
        "print(worker.pid, flush=True)\n"
        "time.sleep(60)\n"
    )
    supervisor = start_supervisor(child_code, timeout=0.25)
    assert supervisor.stdout is not None
    worker_pid = int(read_line_with_timeout(supervisor.stdout, description="worker PID"))

    started = time.monotonic()
    os.kill(supervisor.pid, signal.SIGTERM)
    time.sleep(0.05)
    os.kill(supervisor.pid, signal.SIGTERM)
    _, logs = collect_supervisor_output(supervisor)
    assert supervisor.returncode == 124
    assert time.monotonic() - started < 3.0
    assert logs.count('"event":"shutdown_signal_received"') == 1
    assert '"event":"shutdown_forced_termination"' in logs

    deadline = time.monotonic() + 1.0
    while time.monotonic() < deadline:
        stat_path = Path(f"/proc/{worker_pid}/stat")
        if not stat_path.exists():
            break
        stat = stat_path.read_text(encoding="utf-8").rsplit(")", 1)[-1].split()
        if stat and stat[0] == "Z":
            break
        time.sleep(0.025)
    else:
        pytest.fail("worker descendant survived supervisor process-group termination")


@pytest.mark.skipif(os.name != "posix", reason="POSIX process groups are the supported guarantee")
def test_supervisor_preserves_unexpected_child_exit_code() -> None:
    supervisor = start_supervisor("raise SystemExit(7)")
    _, logs = collect_supervisor_output(supervisor)
    assert supervisor.returncode == 7
    assert '"event":"supervised_child_exited","child_exit_code":7' in logs


@pytest.mark.skipif(os.name != "posix", reason="POSIX process groups are the supported guarantee")
def test_supervisor_rejects_invalid_deadline_and_command() -> None:
    with pytest.raises(ValueError, match="finite value greater than zero"):
        supervise_process(["true"], shutdown_timeout_seconds=float("nan"))
    with pytest.raises(ValueError, match="must not be empty"):
        supervise_process([], shutdown_timeout_seconds=1.0)


@pytest.mark.skipif(os.name != "posix", reason="POSIX process groups are the supported guarantee")
def test_supervisor_reports_child_start_failure(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    import d2d.runtime_supervisor

    def fail_start(*_args: object, **_kwargs: object) -> subprocess.Popen[bytes]:
        raise OSError("private executable path")

    monkeypatch.setattr(d2d.runtime_supervisor.subprocess, "Popen", fail_start)
    assert supervise_process(["missing"], shutdown_timeout_seconds=1.0) == 1
    output = capsys.readouterr().err
    record = json.loads(output)
    assert record["event"] == "supervisor_start_failed"
    assert record["error_type"] == "OSError"
    assert record["schema_version"] == 1
    assert record["severity"] == "critical"
    assert record["timestamp"].endswith("+00:00")
    assert "private executable path" not in output


@pytest.mark.skipif(os.name != "posix", reason="POSIX process groups are the supported guarantee")
def test_supervisor_deadline_bounds_a_stuck_rest_request_handler() -> None:
    import socket

    child_code = """
import asyncio
import signal
from threading import Thread
from d2d.api import create_server

class BlockingService:
    async def query(self, question, *, max_rows=1000, max_output_bytes=1000000, max_execution_seconds=30.0):
        print("query-started", flush=True)
        await asyncio.sleep(60)
    def readiness(self):
        return {"status": "ready"}
    def schema(self):
        return {}
    def history(self):
        return []
    def traces(self):
        return []
    def trace(self, trace_id):
        return None

server = create_server(BlockingService(), host="127.0.0.1", port=0)
thread = Thread(target=server.serve_forever, daemon=True)
thread.start()
print(server.server_port, flush=True)
signal.signal(signal.SIGTERM, signal.default_int_handler)
try:
    thread.join()
except KeyboardInterrupt:
    pass
finally:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    server.shutdown()
    thread.join()
    server.server_close()
"""
    supervisor = start_supervisor(child_code, timeout=0.25)
    assert supervisor.stdout is not None
    port = int(read_line_with_timeout(supervisor.stdout, description="REST server port"))
    request = socket.create_connection(("127.0.0.1", port), timeout=2.0)
    body = b'{"question":"wait forever"}'
    request.sendall(
        b"POST /v1/query HTTP/1.1\r\n"
        + f"Host: 127.0.0.1:{port}\r\n".encode()
        + b"Content-Type: application/json\r\n"
        + f"Content-Length: {len(body)}\r\n".encode()
        + b"Connection: close\r\n\r\n"
        + body
    )
    assert read_line_with_timeout(supervisor.stdout, description="active REST handler") == "query-started"

    started = time.monotonic()
    os.kill(supervisor.pid, signal.SIGTERM)
    _, logs = collect_supervisor_output(supervisor)
    assert supervisor.returncode == 124
    assert time.monotonic() - started < 3.0
    request.close()
    assert '"event":"shutdown_forced_termination"' in logs



@pytest.mark.skipif(os.name != "posix", reason="POSIX process groups are the supported guarantee")
def test_supervisor_writes_redacted_lifecycle_events_to_optional_sink(tmp_path: Path) -> None:
    event_path = tmp_path / "supervisor-events.jsonl"
    env = os.environ.copy()
    env["D2D_SUPERVISOR_EVENT_LOG"] = str(event_path)
    result = supervise_process(
        [sys.executable, "-c", "raise SystemExit(7)"],
        shutdown_timeout_seconds=1.0,
        env=env,
    )
    assert result == 7
    records = [json.loads(line) for line in event_path.read_text(encoding="utf-8").splitlines()]
    assert [record["event"] for record in records] == [
        "supervisor_started",
        "supervised_child_exited",
    ]
    assert all(record["component"] == "runtime_supervisor" for record in records)
    assert all(record["schema_version"] == 1 for record in records)
    assert records[-1]["child_exit_code"] == 7
    assert str(event_path) not in json.dumps(records)


@pytest.mark.skipif(os.name != "posix", reason="POSIX process groups are the supported guarantee")
def test_supervisor_sink_failure_does_not_prevent_child_shutdown(tmp_path: Path) -> None:
    env = os.environ.copy()
    env["D2D_SUPERVISOR_EVENT_LOG"] = str(tmp_path)
    result = supervise_process(
        [sys.executable, "-c", "raise SystemExit(0)"],
        shutdown_timeout_seconds=1.0,
        env=env,
    )
    assert result == 0

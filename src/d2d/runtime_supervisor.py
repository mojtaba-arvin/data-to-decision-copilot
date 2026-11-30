"""Linux process-group supervisor for the REST serving runtime.

The supervisor owns the shutdown deadline. The child owns the HTTP server and
all shared database handles. A graceful signal is sent to the server process
alone so active query workers can finish; the entire child process group is
forcibly terminated only after the configured deadline.
"""
from __future__ import annotations

import contextlib
import json
import math
import os
import signal
import subprocess
import sys
import time
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime

from d2d.operational_events import (
    close_worker_event_log,
    configure_worker_event_log,
    emit_supervisor_event,
)


def _emit(event: str, **fields: object) -> None:
    severity = {
        "supervisor_start_failed": "critical",
        "supervisor_started": "info",
        "shutdown_signal_received": "info",
        "supervisor_force_termination_incomplete": "critical",
        "shutdown_forced_termination": "critical",
        "shutdown_graceful": "info",
        "supervised_child_exited": (
            "info" if fields.get("child_exit_code") == 0 else "warning"
        ),
        "supervisor_cleanup_incomplete": "critical",
    }.get(event, "warning")
    record = {
        "event": event,
        **fields,
        "schema_version": 1,
        "timestamp": datetime.now(UTC).isoformat(),
        "severity": severity,
    }
    print(
        json.dumps(record, separators=(",", ":")),
        file=sys.stderr,
        flush=True,
    )
    try:
        error_type = fields.get("error_type")
        signal_name = fields.get("signal")
        child_exit_code = fields.get("child_exit_code")
        supervisor_exit_code = fields.get("supervisor_exit_code")
        shutdown_timeout = fields.get("shutdown_timeout_seconds")
        emit_supervisor_event(
            event,
            error_type=error_type if isinstance(error_type, str) else None,
            signal_name=signal_name if isinstance(signal_name, str) else None,
            child_exit_code=child_exit_code if isinstance(child_exit_code, int) else None,
            supervisor_exit_code=(
                supervisor_exit_code if isinstance(supervisor_exit_code, int) else None
            ),
            shutdown_timeout_seconds=(
                shutdown_timeout
                if isinstance(shutdown_timeout, (int, float))
                else None
            ),
        )
    except Exception:
        # Optional telemetry must never alter process supervision.
        pass


def _signal_group(process_group_id: int, signum: int) -> None:
    with contextlib.suppress(ProcessLookupError):
        os.killpg(process_group_id, signum)


def _wait_for_group_exit(process_group_id: int, timeout_seconds: float) -> bool:
    deadline = time.monotonic() + timeout_seconds
    while True:
        try:
            os.killpg(process_group_id, 0)
        except ProcessLookupError:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.025)


def supervise_process(
    command: Sequence[str],
    *,
    shutdown_timeout_seconds: float,
    env: Mapping[str, str] | None = None,
) -> int:
    """Run command in a fresh session and enforce a Linux process-group shutdown deadline.

    SIGINT/SIGTERM received by this parent are converted to a graceful SIGTERM
    for the child process only. If the child and its active handlers do not
    drain before the deadline, SIGKILL is sent to the entire process group.
    Descendants left behind after an ordinary child exit are also reaped.
    """
    if sys.platform != "linux":
        raise RuntimeError("hard-bounded process supervision currently requires Linux")
    if not command:
        raise ValueError("supervised command must not be empty")
    if not math.isfinite(shutdown_timeout_seconds) or shutdown_timeout_seconds <= 0:
        raise ValueError("shutdown timeout must be a finite value greater than zero")

    event_environment = env if env is not None else os.environ
    event_log_path = event_environment.get("D2D_SUPERVISOR_EVENT_LOG")
    event_log_configured = False
    if event_log_path:
        try:
            configure_worker_event_log(event_log_path)
            event_log_configured = True
        except (OSError, ValueError):
            print(
                json.dumps({
                    "event": "supervisor_event_sink_unavailable",
                    "error_type": "EventSinkConfigurationError",
                }, separators=(",", ":")),
                file=sys.stderr,
                flush=True,
            )

    requested_signal: int | None = None

    def request_shutdown(signum: int, _frame: object) -> None:
        nonlocal requested_signal
        if requested_signal is None:
            requested_signal = signum

    previous_sigint = signal.signal(signal.SIGINT, request_shutdown)
    previous_sigterm = signal.signal(signal.SIGTERM, request_shutdown)
    child: subprocess.Popen[bytes] | None = None
    try:
        try:
            child = subprocess.Popen(
                list(command),
                env=dict(env) if env is not None else None,
                start_new_session=True,
            )
        except OSError as exc:
            _emit("supervisor_start_failed", error_type=type(exc).__name__)
            return 1

        process_group_id = child.pid
        forced = False
        _emit(
            "supervisor_started",
            child_pid=child.pid,
            shutdown_timeout_seconds=shutdown_timeout_seconds,
        )
        while child.poll() is None and requested_signal is None:
            time.sleep(0.05)

        if requested_signal is not None and child.poll() is None:
            signal_name = signal.Signals(requested_signal).name
            _emit("shutdown_signal_received", signal=signal_name)
            # Let the server stop accepting requests and drain active handlers.
            # Query workers remain alive during this grace interval.
            with contextlib.suppress(ProcessLookupError):
                os.kill(child.pid, signal.SIGTERM)
            try:
                child.wait(timeout=shutdown_timeout_seconds)
            except subprocess.TimeoutExpired:
                forced = True
                _signal_group(process_group_id, signal.SIGKILL)
                try:
                    child.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    _emit(
                        "supervisor_force_termination_incomplete",
                        shutdown_timeout_seconds=shutdown_timeout_seconds,
                    )
                    return 124
        else:
            child.wait()

        # The child may have exited while leaving a worker descendant behind.
        # Allow a short cleanup grace, then kill the remaining group.
        _signal_group(process_group_id, signal.SIGTERM)
        if not _wait_for_group_exit(process_group_id, 0.5):
            forced = True
            _signal_group(process_group_id, signal.SIGKILL)
            _wait_for_group_exit(process_group_id, 1.0)

        exit_code = child.returncode if child.returncode is not None else 1
        if forced:
            _emit(
                "shutdown_forced_termination",
                child_exit_code=exit_code,
                supervisor_exit_code=124,
            )
            return 124
        if requested_signal is not None:
            _emit(
                "shutdown_graceful",
                signal=signal.Signals(requested_signal).name,
                child_exit_code=exit_code,
            )
        else:
            _emit("supervised_child_exited", child_exit_code=exit_code)
        return exit_code
    except BaseException:
        # A supervisor exception must not orphan the service or its workers.
        if child is not None:
            _signal_group(child.pid, signal.SIGKILL)
            try:
                child.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                _emit("supervisor_cleanup_incomplete")
        raise
    finally:
        signal.signal(signal.SIGINT, previous_sigint)
        signal.signal(signal.SIGTERM, previous_sigterm)
        if event_log_configured:
            close_worker_event_log()

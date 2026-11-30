from __future__ import annotations

import sys
import os
import sys
from typing import Any

import pytest

import d2d.cli


@pytest.mark.skipif(sys.platform == "win32", reason="Windows uses its service manager for process supervision")
def test_serve_uses_parent_supervisor_before_opening_database_handles(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("D2D_SUPERVISED_CHILD", raising=False)
    captured: dict[str, Any] = {}

    def fake_supervise(
        command: list[str],
        *,
        shutdown_timeout_seconds: float,
        env: dict[str, str],
    ) -> int:
        captured["command"] = command
        captured["timeout"] = shutdown_timeout_seconds
        captured["env"] = env
        return 37

    def unexpected_build_service(**_kwargs: object) -> object:
        raise AssertionError("supervisor parent must not open database handles")

    def fake_validate_server_config(**_kwargs: Any) -> None:
        return None

    monkeypatch.setattr(d2d.cli, "supervise_process", fake_supervise)
    monkeypatch.setattr(d2d.cli, "validate_server_config", fake_validate_server_config)
    monkeypatch.setattr(d2d.cli, "build_service", unexpected_build_service)

    result = d2d.cli.main([
        "serve",
        "--catalog",
        "catalog.duckdb",
        "--shutdown-timeout-seconds",
        "4.5",
    ])

    assert result == 37
    command = captured["command"]
    assert command[:3] == [sys.executable, "-m", "d2d.cli"]
    assert "--_supervised-child" in command
    assert captured["timeout"] == 4.5
    assert captured["env"]["D2D_SUPERVISED_CHILD"] == "1"
    assert os.environ.get("D2D_SUPERVISED_CHILD") is None


@pytest.mark.parametrize("timeout", ["nan", "inf", "0", "301"])
def test_serve_rejects_invalid_supervisor_deadline(timeout: str) -> None:
    with pytest.raises(ValueError, match="finite value between 0.1 and 300 seconds"):
        d2d.cli.main([
            "serve",
            "--catalog",
            "catalog.duckdb",
            "--shutdown-timeout-seconds",
            timeout,
        ])



def test_serve_is_graceful_only_off_linux(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    class FakeService:
        def close(self) -> None:
            return

    class FakeServer:
        active_handlers = 0

        def serve_forever(self) -> None:
            return

        def wait_for_idle(self, _timeout: float) -> bool:
            return True

        def server_close(self) -> None:
            return

    def fake_validate_server_config(**_kwargs: Any) -> None:
        return None

    def fake_build_service(**_kwargs: Any) -> FakeService:
        return FakeService()

    def fake_create_server(*_args: Any, **_kwargs: Any) -> FakeServer:
        return FakeServer()

    def fail_supervisor(*_args: Any, **_kwargs: Any) -> int:
        raise AssertionError("non-Linux runtime must not claim bounded supervision")

    monkeypatch.setattr(d2d.cli.sys, "platform", "darwin")
    monkeypatch.setattr(d2d.cli, "validate_server_config", fake_validate_server_config)
    monkeypatch.setattr(d2d.cli, "build_service", fake_build_service)
    monkeypatch.setattr(d2d.cli, "create_server", fake_create_server)
    monkeypatch.setattr(d2d.cli, "supervise_process", fail_supervisor)
    caplog.set_level("WARNING", logger="d2d.shutdown")

    result = d2d.cli.main(["serve", "--catalog", "catalog.duckdb"])

    assert result == 0
    assert '"event":"bounded_shutdown_unsupported"' in caplog.text
    assert '"platform":"darwin"' in caplog.text
    assert '"guarantee":"graceful_only"' in caplog.text


def test_doctor_watch_maps_sigterm_to_normal_cleanup(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import signal

    handlers: dict[int, Any] = {}
    registered_sigterm_handlers: list[Any] = []

    def fake_signal(signum: int, handler: Any) -> Any:
        previous = handlers.get(signum, signal.SIG_DFL)
        if signum == signal.SIGTERM and handler is signal.default_int_handler:
            registered_sigterm_handlers.append(handler)
        handlers[signum] = handler
        return previous

    class FakeMonitor:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        def observe(self, _report: Any) -> list[dict[str, object]]:
            return []

    monkeypatch.setattr(d2d.cli.signal, "signal", fake_signal)
    monkeypatch.setattr(d2d.cli, "StoragePressureMonitor", FakeMonitor)
    monkeypatch.setattr(d2d.cli, "JournalIntegrityMonitor", FakeMonitor)

    def fake_inspect_storage(
        *_args: object, **_kwargs: object
    ) -> dict[str, object]:
        return {"status": "ok", "filesystems": []}

    def fake_inspect_journal_integrity(
        *_args: object, **_kwargs: object
    ) -> dict[str, object]:
        return {"status": "ok", "journals": []}

    monkeypatch.setattr(d2d.cli, "inspect_storage", fake_inspect_storage)
    monkeypatch.setattr(
        d2d.cli, "inspect_journal_integrity", fake_inspect_journal_integrity
    )

    def deliver_sigterm(_seconds: float) -> None:
        handlers[signal.SIGTERM](signal.SIGTERM, None)

    monkeypatch.setattr(d2d.cli.time, "sleep", deliver_sigterm)
    result = d2d.cli.main(["doctor", "--watch", "--interval-seconds", "1"])

    assert result == 0
    assert registered_sigterm_handlers == [signal.default_int_handler]
    assert handlers[signal.SIGTERM] is signal.SIG_DFL
    assert '"event":"storage_monitor_stopped"' in capsys.readouterr().out

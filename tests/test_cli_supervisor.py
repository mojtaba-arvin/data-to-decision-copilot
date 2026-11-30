from __future__ import annotations

import os
import sys
from typing import Any

import pytest

import d2d.cli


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

    monkeypatch.setattr(d2d.cli.sys, "platform", "darwin")
    monkeypatch.setattr(d2d.cli, "validate_server_config", lambda **_kwargs: None)
    monkeypatch.setattr(d2d.cli, "build_service", lambda **_kwargs: FakeService())
    monkeypatch.setattr(d2d.cli, "create_server", lambda *_args, **_kwargs: FakeServer())
    monkeypatch.setattr(
        d2d.cli,
        "supervise_process",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("non-Linux runtime must not claim bounded supervision")
        ),
    )
    caplog.set_level("WARNING", logger="d2d.shutdown")

    result = d2d.cli.main(["serve", "--catalog", "catalog.duckdb"])

    assert result == 0
    assert '"event":"bounded_shutdown_unsupported"' in caplog.text
    assert '"platform":"darwin"' in caplog.text
    assert '"guarantee":"graceful_only"' in caplog.text

"""Safety gates for destructive external PostgreSQL HA qualification scripts."""
from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    ("script", "environment"),
    [
        (
            "scripts/postgres_cross_host_partition.py",
            {
                "D2D_TEST_POSTGRES_DSN": "postgresql://disposable.invalid/test",
                "D2D_HA_RUN_ID": "test-run",
                "D2D_HA_ROLE": "owner",
            },
        ),
        (
            "scripts/postgres_standby_promotion_qualification.py",
            {
                "D2D_TEST_POSTGRES_PRIMARY_DSN": "postgresql://primary.invalid/test",
                "D2D_TEST_POSTGRES_STANDBY_DSN": "postgresql://standby.invalid/test",
            },
        ),
    ],
)
@pytest.mark.parametrize("acknowledgement", [None, "false", "TRUE", "1"])
def test_destructive_qualification_refuses_to_connect_without_exact_acknowledgement(
    monkeypatch: pytest.MonkeyPatch,
    script: str,
    environment: dict[str, str],
    acknowledgement: str | None,
) -> None:
    calls: list[tuple[tuple[object, ...], dict[str, object]]] = []
    psycopg_stub = types.ModuleType("psycopg")

    def stub_connect(*args: object, **kwargs: object) -> None:
        calls.append((args, kwargs))

    psycopg_stub.__dict__["connect"] = stub_connect
    monkeypatch.setitem(sys.modules, "psycopg", psycopg_stub)
    monkeypatch.delenv("D2D_CONFIRM_DISPOSABLE_POSTGRES_HA", raising=False)
    for key, value in environment.items():
        monkeypatch.setenv(key, value)
    if acknowledgement is not None:
        monkeypatch.setenv("D2D_CONFIRM_DISPOSABLE_POSTGRES_HA", acknowledgement)

    module_name = "_ha_safety_test_" + Path(script).stem
    spec = importlib.util.spec_from_file_location(module_name, ROOT / script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, module_name, module)
    spec.loader.exec_module(module)

    with pytest.raises(SystemExit, match="D2D_CONFIRM_DISPOSABLE_POSTGRES_HA=true"):
        module.main()

    assert calls == []

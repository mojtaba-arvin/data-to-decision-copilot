"""Run current fixture-capture tooling against the installed published package."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path


def _load_capture_module():
    module_path = (
        Path(__file__).resolve().parents[1]
        / "src"
        / "d2d"
        / "release_fixtures.py"
    )
    spec = importlib.util.spec_from_file_location(
        "_d2d_release_fixtures_capture",
        module_path,
    )
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load fixture capture module from {module_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


if __name__ == "__main__":
    raise SystemExit(_load_capture_module().main())

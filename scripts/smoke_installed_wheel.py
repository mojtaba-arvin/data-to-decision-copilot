#!/usr/bin/env python3
"""Verify the installed wheel imports and runs its real CLI outside the checkout."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
from importlib import metadata
from pathlib import Path


def run(command: list[str], *, expected_code: int = 0) -> str:
    result = subprocess.run(
        command,
        check=False,
        capture_output=True,
        text=True,
        timeout=45,
        env=os.environ.copy(),
    )
    if result.returncode != expected_code:
        raise SystemExit(
            f"Command failed ({result.returncode}): {' '.join(command)}\n"
            f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
        )
    return result.stdout


def main() -> None:
    repository_root = Path(__file__).resolve().parents[1]
    project = tomllib.loads((repository_root / "pyproject.toml").read_text(encoding="utf-8"))
    expected_version = project["project"]["version"]
    installed_version = metadata.version("data-to-decision-copilot")
    if installed_version != expected_version:
        raise SystemExit(
            f"Installed version {installed_version!r} != expected {expected_version!r}"
        )

    import d2d
    package_path = Path(d2d.__file__).resolve()
    if repository_root in package_path.parents:
        raise SystemExit("Smoke test imported d2d from the repository checkout")
    if d2d.__version__ != expected_version:
        raise SystemExit(f"d2d.__version__ is {d2d.__version__!r}")

    executable = shutil.which("d2d")
    if executable is None:
        raise SystemExit("The installed wheel did not provide the d2d console script")
    run([executable, "--help"])

    with tempfile.TemporaryDirectory(prefix="d2d-wheel-smoke-") as directory:
        public_catalog = Path(directory) / "public-api.duckdb"
        public_output = run([
            sys.executable,
            str(repository_root / "examples" / "python" / "quickstart.py"),
            "--catalog",
            str(public_catalog),
        ])
        try:
            public_result = json.loads(public_output)
        except json.JSONDecodeError as error:
            raise SystemExit("public Python quickstart did not emit valid JSON") from error
        if (
            public_result.get("rows") != [[2]]
            or public_result.get("evidence_found") is not True
            or public_result.get("evidence_valid") is not True
            or public_result.get("trace_journal_valid") is not True
        ):
            raise SystemExit(f"public Python quickstart failed: {public_result!r}")

        catalog = Path(directory) / "smoke.duckdb"
        run([executable, "demo", "--output", str(catalog)])
        if not catalog.is_file():
            raise SystemExit("d2d demo did not create its DuckDB catalog")
        output = run([
            executable,
            "query",
            "--catalog",
            str(catalog),
            "--question",
            "count rows in sales",
        ])
        try:
            response = json.loads(output)
        except json.JSONDecodeError as error:
            raise SystemExit("d2d query did not emit valid JSON") from error
        if not isinstance(response, dict) or "error" in response:
            raise SystemExit(f"Unexpected installed CLI response: {response!r}")

    print(
        f"PASS installed wheel {installed_version}: package={package_path}; "
        "public Engine query/evidence/trace verification and CLI demo/query succeeded."
    )


if __name__ == "__main__":
    main()

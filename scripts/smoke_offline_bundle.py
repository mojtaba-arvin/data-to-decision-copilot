#!/usr/bin/env python3
"""Verify and install a self-contained offline wheelhouse without source checkout."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import tempfile
import venv
from pathlib import Path


def run(
    command: list[str],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
) -> str:
    result = subprocess.run(
        command,
        cwd=cwd,
        env=env,
        check=False,
        capture_output=True,
        text=True,
        timeout=300,
    )
    if result.returncode:
        raise SystemExit(
            f"Command failed ({result.returncode}): {' '.join(command)}\n"
            f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
        )
    return result.stdout


def validate_workflow_identity(
    metadata: dict[str, object],
    *,
    expected_run_id: str | None,
    expected_source_commit: str | None,
) -> None:
    """Bind CI-only artifact consumption to this run and exact source commit.

    The workflow attempt is intentionally not compared: a failed downstream
    job must be able to consume the immutable artifact from an earlier attempt
    of the same workflow run.
    """
    if expected_run_id is not None and metadata.get("workflow_run_id") != expected_run_id:
        raise SystemExit(
            "offline bundle belongs to a different workflow run: "
            f"{metadata.get('workflow_run_id')!r} != {expected_run_id!r}"
        )
    if (
        expected_source_commit is not None
        and metadata.get("source_commit") != expected_source_commit
    ):
        raise SystemExit(
            "offline bundle belongs to a different source commit: "
            f"{metadata.get('source_commit')!r} != {expected_source_commit!r}"
        )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bundle", type=Path, default=Path(__file__).resolve().parent)
    args = parser.parse_args()
    bundle = args.bundle.resolve()

    required = ("requirements-runtime.txt", "build-metadata.json", "SHA256SUMS")
    missing = [name for name in required if not (bundle / name).is_file()]
    if missing:
        raise SystemExit(f"offline bundle is missing required files: {missing}")
    if not (bundle / "wheelhouse").is_dir() or not list((bundle / "wheelhouse").glob("*.whl")):
        raise SystemExit("offline bundle has no runtime dependency wheels")

    metadata = json.loads((bundle / "build-metadata.json").read_text(encoding="utf-8"))
    validate_workflow_identity(
        metadata,
        expected_run_id=os.environ.get("D2D_EXPECTED_WORKFLOW_RUN_ID"),
        expected_source_commit=os.environ.get("D2D_EXPECTED_SOURCE_COMMIT"),
    )
    if metadata.get("os") != "Linux" or metadata.get("architecture") not in {"x86_64", "amd64"}:
        raise SystemExit(f"unexpected offline bundle platform: {metadata!r}")
    if str(metadata.get("python_version", "")).split(".")[:2] != ["3", "13"]:
        raise SystemExit(f"offline bundle was not prepared for CPython 3.13: {metadata!r}")
    source_commit = str(metadata.get("source_commit", ""))
    if len(source_commit) != 40 or any(char not in "0123456789abcdef" for char in source_commit):
        raise SystemExit(f"offline bundle source commit is not a full lowercase SHA: {source_commit!r}")
    requirements_digest = hashlib.sha256(
        (bundle / "requirements-runtime.txt").read_bytes()
    ).hexdigest()
    if metadata.get("runtime_requirements_sha256") != requirements_digest:
        raise SystemExit("offline bundle runtime requirements digest does not match build metadata")

    wheels = sorted(bundle.glob("*.whl"))
    sdists = sorted(bundle.glob("*.tar.gz"))
    if len(wheels) != 1 or len(sdists) != 1:
        raise SystemExit("offline bundle must contain exactly one application wheel and sdist")

    run(["sha256sum", "--check", "SHA256SUMS"], cwd=bundle)

    with tempfile.TemporaryDirectory(prefix="d2d-offline-smoke-") as directory:
        root = Path(directory)
        environment = root / "venv"
        venv.EnvBuilder(with_pip=True).create(environment)
        python = environment / "bin" / "python"
        executable = environment / "bin" / "d2d"
        env = os.environ.copy()
        env["PIP_NO_INDEX"] = "1"
        env["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
        env["PATH"] = str(environment / "bin") + os.pathsep + env.get("PATH", "")

        run(
            [
                str(python),
                "-m",
                "pip",
                "install",
                "--disable-pip-version-check",
                "--no-index",
                "--find-links",
                str(bundle / "wheelhouse"),
                "--find-links",
                str(bundle),
                str(wheels[0]),
            ],
            env=env,
        )

        installed = run(
            [
                str(python),
                "-c",
                "import d2d; from importlib.metadata import version; "
                "print(version('data-to-decision-copilot')); print(d2d.__version__)",
            ],
            env=env,
        ).splitlines()
        if len(installed) != 2 or installed[0] != installed[1]:
            raise SystemExit(f"installed distribution/runtime version mismatch: {installed!r}")
        if installed[0] != str(metadata.get("package_version", "")):
            raise SystemExit(
                f"offline bundle package version mismatch: {installed[0]!r} "
                f"!= {metadata.get('package_version')!r}"
            )

        quickstart = bundle / "public-engine-quickstart.py"
        if not quickstart.is_file():
            raise SystemExit("offline bundle is missing the public Engine quickstart")
        public_catalog = root / "public-engine.duckdb"
        public_result = json.loads(
            run(
                [str(python), str(quickstart), "--catalog", str(public_catalog)],
                env=env,
            )
        )
        if (
            public_result.get("rows") != [[2]]
            or public_result.get("evidence_found") is not True
            or public_result.get("evidence_valid") is not True
            or public_result.get("trace_journal_valid") is not True
        ):
            raise SystemExit(f"offline public Engine evidence/trace smoke failed: {public_result!r}")

        run([str(executable), "--help"], env=env)
        catalog = root / "offline-demo.duckdb"
        run([str(executable), "demo", "--output", str(catalog)], env=env)
        if not catalog.is_file():
            raise SystemExit("offline d2d demo did not create its DuckDB catalog")
        run([str(executable), "schema", "--catalog", str(catalog)], env=env)
        query = run(
            [
                str(executable),
                "query",
                "--catalog",
                str(catalog),
                "--question",
                "count rows in sales",
            ],
            env=env,
        )
        response = json.loads(query)
        if not isinstance(response, dict) or "error" in response:
            raise SystemExit(f"offline installed CLI query failed: {response!r}")

    print(
        f"PASS offline wheelhouse {installed[0]} on "
        f"{metadata['os']}/{metadata['architecture']} Python {metadata['python_version']}; "
        "checksums, no-index install, public Engine evidence/trace, CLI demo, schema, and query succeeded."
    )


if __name__ == "__main__":
    main()

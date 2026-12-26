"""Regression tests for offline bundle artifact identity and workflow retries."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = ROOT / "scripts" / "smoke_offline_bundle.py"
SPEC = importlib.util.spec_from_file_location("smoke_offline_bundle", SCRIPT_PATH)
assert SPEC is not None and SPEC.loader is not None
SMOKE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(SMOKE)


def test_offline_bundle_accepts_prior_attempt_of_same_run_and_commit() -> None:
    metadata = {
        "workflow_run_id": "51905859808",
        "workflow_attempt": "1",
        "source_commit": "a" * 40,
    }

    # The consumer may be on attempt 2 or later; only run and source identity
    # matter, not the attempt that originally produced the artifact.
    SMOKE.validate_workflow_identity(
        metadata,
        expected_run_id="51905859808",
        expected_source_commit="a" * 40,
    )


def test_offline_bundle_rejects_artifact_from_another_workflow_run() -> None:
    with pytest.raises(SystemExit, match="different workflow run"):
        SMOKE.validate_workflow_identity(
            {"workflow_run_id": "old-run", "source_commit": "a" * 40},
            expected_run_id="current-run",
            expected_source_commit="a" * 40,
        )


def test_offline_bundle_rejects_artifact_from_another_source_commit() -> None:
    with pytest.raises(SystemExit, match="different source commit"):
        SMOKE.validate_workflow_identity(
            {"workflow_run_id": "current-run", "source_commit": "b" * 40},
            expected_run_id="current-run",
            expected_source_commit="a" * 40,
        )


def test_ci_offline_bundle_artifact_is_stable_across_failed_job_reruns() -> None:
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(
        encoding="utf-8"
    )
    upload = workflow.split("Upload immutable offline bundle", 1)[1].split(
        "offline-install:", 1
    )[0]
    download = workflow.split("Download offline bundle (no source checkout)", 1)[
        1
    ].split("Verify checksums and install/run", 1)[0]

    assert "name: d2d-offline-bundle-${{ github.run_id }}" in upload
    assert "overwrite: true" in upload
    assert "github.run_attempt" not in upload
    assert "name: d2d-offline-bundle-${{ github.run_id }}" in download
    assert "github.run_attempt" not in download
    assert "D2D_EXPECTED_WORKFLOW_RUN_ID: ${{ github.run_id }}" in workflow
    assert "D2D_EXPECTED_SOURCE_COMMIT: ${{ github.sha }}" in workflow

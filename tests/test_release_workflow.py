from __future__ import annotations

from pathlib import Path


WORKFLOW = Path(__file__).parents[1] / ".github" / "workflows" / "publish.yml"


def test_release_artifact_actions_use_runner_temp_expressions() -> None:
    workflow = WORKFLOW.read_text(encoding="utf-8")

    assert 'path: "$RUNNER_TEMP/' not in workflow
    assert "path: ${{ runner.temp }}/offline-release/" in workflow
    assert "path: ${{ runner.temp }}/release-sbom.cdx.json" in workflow
    assert "path: ${{ runner.temp }}/release-sbom" in workflow
    assert "path: ${{ runner.temp }}/offline-release" in workflow


def test_manual_publication_requires_gateway_and_exact_tag_confirmation() -> None:
    workflow = WORKFLOW.read_text(encoding="utf-8")

    gateway_input = (
        "gateway_request_id:\n"
        "        description: Gateway-injected request correlation ID\n"
        "        required: true\n"
        "        type: string"
    )
    assert gateway_input in workflow
    assert "inputs.publish == true" in workflow
    assert "inputs.confirm_tag == inputs.tag" in workflow
    assert "needs.publish.result == 'success'" in workflow

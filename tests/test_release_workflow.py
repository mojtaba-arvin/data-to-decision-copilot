def _workflow_text() -> str:
    with open(".github/workflows/publish.yml", encoding="utf-8") as workflow_file:
        return workflow_file.read()


def test_release_artifact_actions_use_runner_temp_expressions() -> None:
    workflow = _workflow_text()

    assert 'path: "$RUNNER_TEMP/' not in workflow
    assert "path: ${{ runner.temp }}/offline-release/" in workflow
    assert "path: ${{ runner.temp }}/release-sbom.cdx.json" in workflow
    assert "path: ${{ runner.temp }}/release-sbom" in workflow
    assert "path: ${{ runner.temp }}/offline-release" in workflow


def _docker_workflow_text() -> str:
    with open(".github/workflows/docker-publish.yml", encoding="utf-8") as workflow_file:
        return workflow_file.read()


def test_manual_publication_requires_gateway_and_exact_tag_confirmation() -> None:
    workflow = _workflow_text()

    gateway_input = (
        "gateway_request_id:\n"
        "        description: Gateway-injected request correlation ID\n"
        "        required: true\n"
        "        type: string"
    )
    assert gateway_input in workflow
    assert "inputs.publish == true" in workflow
    assert "inputs.confirm_tag == inputs.tag" in workflow
    assert "uses: actions/attest@ce27ba3b4a9a139d9a20a4a07d69fabb52f1e5bc" in workflow
    assert "predicate-type: https://cyclonedx.org/bom" in workflow
    assert "predicate-path: sbom/release-sbom.cdx.json" in workflow
    assert "uses: actions/attest-sbom@" not in workflow
    assert "needs.publish.result == 'success'" in workflow
    run_name = next(line for line in workflow.splitlines() if line.startswith("run-name:"))
    assert "inputs.gateway_request_id" in run_name


def test_release_workflow_context_matches_exact_annotated_tag() -> None:
    workflow = _workflow_text()

    assert 'if [[ "$GITHUB_REF" != "refs/tags/$RELEASE_TAG" ]]' in workflow
    assert 'if [[ "$GITHUB_SHA" != "$tagged_commit" ]]' in workflow
    assert "Workflow must run against the exact release tag ref" in workflow
    assert "Workflow context SHA must equal the annotated release tag commit" in workflow


def test_release_attestations_are_independently_verified_and_fail_closed() -> None:
    workflow = _workflow_text()

    assert "gh attestation verify" in workflow
    assert "--signer-workflow" in workflow
    assert "--source-ref" in workflow
    assert "--source-digest" in workflow
    assert "--predicate-type https://cyclonedx.org/bom" in workflow
    assert "substituted.whl" in workflow
    assert "refs/tags/v0.0.2" in workflow
    assert "not-publish.yml" in workflow
    assert "octocat/invalid" in workflow
    assert "no-evidence.txt" in workflow
    assert "0000000000000000000000000000000000000000" in workflow
    assert "expect_rejection" in workflow


def test_container_image_attestations_are_verified_before_workflow_success() -> None:
    workflow = _docker_workflow_text()

    assert "Require successful image provenance and SBOM attestations" in workflow
    assert "provenance_attest_retry" in workflow
    assert "sbom_attest_retry" in workflow
    assert "gh attestation verify" in workflow
    assert "oci://ghcr.io/mojtaba-arvin/data-to-decision-copilot@" in workflow
    assert "--signer-workflow" in workflow
    assert "--source-ref" in workflow
    assert "--source-digest" in workflow
    assert "--predicate-type https://cyclonedx.org/bom" in workflow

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
    assert "uses: actions/attest@1e69f48acb82d1966a394da916b4c1698aa569d6" in workflow
    assert "predicate-type: https://cyclonedx.org/bom" in workflow
    assert "predicate-path: sbom/release-sbom.cdx.json" in workflow
    assert "uses: actions/attest-sbom@" not in workflow
    assert "needs.publish.result == 'success'" in workflow
    run_name = next(line for line in workflow.splitlines() if line.startswith("run-name:"))
    assert "inputs.gateway_request_id" in run_name


def test_manual_release_dispatch_accepts_default_branch_or_exact_tag_context() -> None:
    workflow = _workflow_text()

    assert 'DEFAULT_BRANCH: ${{ github.event.repository.default_branch }}' in workflow
    assert 'if [[ "$GITHUB_EVENT_NAME" == "workflow_dispatch" ]]' in workflow
    assert 'if [[ "$GITHUB_REF" == "refs/heads/$DEFAULT_BRANCH" ]]' in workflow
    assert 'elif [[ "$GITHUB_REF" == "refs/tags/$RELEASE_TAG" ]]' in workflow
    assert 'test "$GITHUB_SHA" = "$default_branch_sha"' in workflow
    assert 'test "$GITHUB_SHA" = "$tagged_commit"' in workflow
    assert 'Manual recovery must target either the protected default branch or the exact requested release tag.' in workflow
    assert 'test "$GITHUB_REF" = "refs/tags/$RELEASE_TAG"' in workflow
    assert 'tagged_commit: ${{ steps.validate.outputs.tagged_commit }}' in workflow
    assert 'EXPECTED_TAG_COMMIT: ${{ needs.verify-release-ref.outputs.tagged_commit }}' in workflow
    assert 'SOURCE_REF: ${{ github.ref }}' in workflow
    assert 'SOURCE_DIGEST: ${{ github.sha }}' in workflow
    assert 'test "$SOURCE_COMMIT" = "$EXPECTED_TAG_COMMIT"' in workflow


def test_release_metadata_binds_exact_tag_commit_to_sbom_and_offline_bundle() -> None:
    workflow = _workflow_text()

    assert '"release_tag": os.environ["RELEASE_TAG"]' in workflow
    assert '"source_repository": os.environ["GITHUB_REPOSITORY"]' in workflow
    assert "Verify SBOM and offline metadata bind the exact release tag source" in workflow
    assert 'properties.get("d2d:source-commit"' in workflow
    assert 'metadata.get("source_commit") != expected_tag_commit' in workflow
    assert 'metadata.get("release_tag") != release_tag' in workflow
    assert 'metadata.get("workflow_run_id")' in workflow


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

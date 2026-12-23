from __future__ import annotations

import re

from pathlib import Path


WORKFLOWS = Path(".github/workflows")
FULL_COMMIT_SHA = re.compile(r"^[0-9a-f]{40}$")
USES_LINE = re.compile(r"^\s*(?:-\s*)?uses:\s*([^\s#]+)")


def test_all_third_party_workflow_actions_are_pinned_to_full_commit_sha() -> None:
    workflow_files = sorted(
        [*WORKFLOWS.glob("*.yml"), *WORKFLOWS.glob("*.yaml")]
    )
    assert workflow_files, "expected GitHub Actions workflow files"

    for workflow_path in workflow_files:
        for line_number, line in enumerate(
            workflow_path.read_text(encoding="utf-8").splitlines(), start=1
        ):
            match = USES_LINE.match(line)
            if match is None:
                continue
            action_ref = match.group(1)
            if action_ref.startswith("./"):
                continue

            assert "@" in action_ref, (
                f"{workflow_path}:{line_number}: third-party action must be "
                "pinned to an immutable commit SHA"
            )
            sha = action_ref.rsplit("@", 1)[1]
            assert FULL_COMMIT_SHA.fullmatch(sha), (
                f"{workflow_path}:{line_number}: action ref {action_ref!r} "
                "is not a full 40-character commit SHA"
            )


def test_deprecated_attest_sbom_action_is_not_used() -> None:
    workflow_text = "\n".join(
        path.read_text(encoding="utf-8")
        for path in sorted(
            [*WORKFLOWS.glob("*.yml"), *WORKFLOWS.glob("*.yaml")]
        )
    )
    assert "actions/attest-sbom@" not in workflow_text


def test_docker_publish_uses_generic_sbom_attestation_action() -> None:
    workflow = (WORKFLOWS / "docker-publish.yml").read_text(encoding="utf-8")

    assert (
        "uses: actions/attest-build-provenance@"
        "4d101475d8b20a2381f78447822ac1eab6504dd8"
    ) in workflow
    assert (
        "uses: actions/attest@1e69f48acb82d1966a394da916b4c1698aa569d6"
    ) in workflow
    assert "sbom-path: image-sbom.cdx.json" in workflow

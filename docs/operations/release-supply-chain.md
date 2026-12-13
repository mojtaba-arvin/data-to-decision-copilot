# Supported-release SBOM and provenance

The supported-release workflow produces a CycloneDX 1.6 SBOM from the exact
built wheel and source distribution. It compares package name, version, and
direct \`Requires-Dist\` declarations across both artifacts, records each
artifact's SHA-256 digest and size, and binds the document to the release tag,
source commit, and repository.

The Python package SBOM intentionally describes **direct declared runtime
dependencies only**. It is not a resolved transitive environment inventory.
The Docker Buildx workflow separately emits image SBOM and provenance
attestations for the immutable image build. Do not treat either attestation as
proof of bit-for-bit reproducible builds.

## Exact release source identity

The SLSA provenance attestation derives its source identity from the workflow
run context (`github.ref` and `github.sha`), not merely from a later checkout
step. For Gateway manual recovery, the workflow is intentionally dispatched on
the current protected default branch and checks out the existing annotated
release tag for the build. The SLSA provenance therefore identifies the trusted
workflow revision; it is not, by itself, the tag-source assertion.

The exact release source is separately bound by the CycloneDX SBOM properties
(`d2d:release-tag`, `d2d:source-commit`, and `d2d:source-repository`) and the
offline bundle's `build-metadata.json` (`release_tag`, `source_commit`,
`source_repository`, `package_version`, and `workflow_run_id`). Before any
attestation is created, the workflow verifies that the checked-out commit is
the peeled annotated tag commit and that the SBOM/offline metadata agree on the
same tag, commit, repository, version, and workflow run. The signed SBOM
attestation binds the SBOM to the wheel/sdist; the offline bundle attestation
binds the archive containing the source metadata. Independent verification
must check both the workflow identity and these exact-tag metadata fields.

For manual recovery, dispatch against the protected default branch with
`tag=v0.1.0` and `publish=false`. Do not dispatch the immutable tag ref through
Gateway: its older workflow definition predates the required Gateway run
correlation input. A successful build or attestation verification without the
exact-tag metadata checks must not be promoted into a release-success claim.

## Verify Python artifact provenance

Download the wheel, source distribution, SBOM, and checksum sidecar from the
supported GitHub release. Verify the SBOM checksum and the GitHub artifact
attestations:

\`\`\`bash
shasum -a 256 -c release-sbom.cdx.json.sha256
gh attestation verify data_to_decision_copilot-<VERSION>-py3-none-any.whl --repo mojtaba-arvin/data-to-decision-copilot --signer-workflow mojtaba-arvin/data-to-decision-copilot/.github/workflows/publish.yml
gh attestation verify data_to_decision_copilot-<VERSION>-py3-none-any.whl --repo mojtaba-arvin/data-to-decision-copilot --signer-workflow mojtaba-arvin/data-to-decision-copilot/.github/workflows/publish.yml --predicate-type https://cyclonedx.org/bom
gh attestation verify data_to_decision_copilot-<VERSION>.tar.gz --repo mojtaba-arvin/data-to-decision-copilot --signer-workflow mojtaba-arvin/data-to-decision-copilot/.github/workflows/publish.yml
gh attestation verify data_to_decision_copilot-<VERSION>.tar.gz --repo mojtaba-arvin/data-to-decision-copilot --signer-workflow mojtaba-arvin/data-to-decision-copilot/.github/workflows/publish.yml --predicate-type https://cyclonedx.org/bom
\`\`\`

The SBOM attestation is bound to the same wheel and sdist subjects. GitHub's
attestation verification checks the subject digest and workflow identity. The
release workflow runs these checks before publication and includes negative
checks for artifact substitution, wrong tag/commit, wrong repository/workflow,
and missing evidence;
the published SBOM is the document that describes the package's direct
runtime dependency declarations.

## Verify the offline installation bundle

The supported release also attaches the Linux x86_64 / CPython 3.13 offline
bundle and a relocatable SHA-256 sidecar. Verify both the archive digest and
its GitHub build provenance before extracting it:

```bash
shasum -a 256 -c data_to_decision_copilot-<VERSION>-offline-linux-x86_64-cp313.tar.gz.sha256
gh attestation verify data_to_decision_copilot-<VERSION>-offline-linux-x86_64-cp313.tar.gz --repo mojtaba-arvin/data-to-decision-copilot --signer-workflow mojtaba-arvin/data-to-decision-copilot/.github/workflows/publish.yml
mkdir offline-bundle
tar -xzf data_to_decision_copilot-<VERSION>-offline-linux-x86_64-cp313.tar.gz -C offline-bundle
(cd offline-bundle && sha256sum --check SHA256SUMS)
python3.13 offline-bundle/smoke_offline_bundle.py --bundle offline-bundle
```

The archive contains the exact application wheel/sdist, Linux runtime wheelhouse,
dependency manifest, build metadata (source commit, workflow run/attempt,
runner, architecture, and Python patch version), verifier, public Engine
quickstart acceptance example, operator guide, and an inner checksum manifest. The offline consumer job exercises the same
no-index install and CLI journey without checking out source. The offline
bundle's provenance attestation binds the outer archive digest to the
workflow run; embedded build metadata binds the contents to the exact tag
source, and inner hashes bind the files.

## Verify container image attestations

Use the immutable digest recorded by the GHCR release workflow, not a mutable
tag, when verifying the image's BuildKit SBOM and provenance. Authenticate to
GHCR before using an OCI URI. The published image is built with Buildx `sbom=true`
and `provenance=mode=max`; those attestations are attached to the pushed image
manifest/index.

```bash
IMAGE=ghcr.io/mojtaba-arvin/data-to-decision-copilot@sha256:<DIGEST>
gh attestation verify "oci://$IMAGE" --repo mojtaba-arvin/data-to-decision-copilot --signer-workflow mojtaba-arvin/data-to-decision-copilot/.github/workflows/docker-publish.yml
gh attestation verify "oci://$IMAGE" --repo mojtaba-arvin/data-to-decision-copilot --signer-workflow mojtaba-arvin/data-to-decision-copilot/.github/workflows/docker-publish.yml --predicate-type https://cyclonedx.org/bom
```

The current 0.0.2 alpha is not retroactively claimed to have these supply-chain
attestations. This workflow applies to future supported releases.

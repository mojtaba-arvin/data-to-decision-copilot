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

## Verify Python artifact provenance

Download the wheel, source distribution, SBOM, and checksum sidecar from the
supported GitHub release. Verify the SBOM checksum and the GitHub artifact
attestations:

\`\`\`bash
shasum -a 256 -c release-sbom.cdx.json.sha256
gh attestation verify data_to_decision_copilot-<VERSION>-py3-none-any.whl --repo mojtaba-arvin/data-to-decision-copilot
gh attestation verify data_to_decision_copilot-<VERSION>.tar.gz --repo mojtaba-arvin/data-to-decision-copilot
\`\`\`

The SBOM attestation is bound to the same wheel and sdist subjects. GitHub's
attestation verification checks the subject digest and workflow identity;
the published SBOM is the document that describes the package's direct
runtime dependency declarations.

## Verify container image attestations

Use the immutable digest recorded by the GHCR release workflow, not a mutable
tag, when verifying the image's BuildKit SBOM and provenance. The published
image is built with Buildx \`sbom=true\` and \`provenance=mode=max\`; those
attestations are attached to the pushed image manifest/index.

The current 0.0.2 alpha is not retroactively claimed to have these supply-chain
attestations. This workflow applies to future supported releases.

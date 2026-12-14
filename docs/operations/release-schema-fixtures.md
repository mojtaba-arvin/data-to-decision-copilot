# First-release schema fixture capture

Issue #136 requires historical database fixtures from an actual supported
release, not a reconstruction from current development code. The release
workflow in .github/workflows/release-schema-fixtures.yml runs only after a
GitHub release is published, checks out that exact tag, builds and installs
its wheel, and captures three representative SQLite databases from the
installed package.

## Fixture contents

- Evidence journal: one executed synthetic evidence record.
- DecisionTrace journal: one trace linked to that evidence record.
- Query history: one query metadata record referencing the evidence.
- manifest.json: release tag, package version, exact peeled tag source commit, published wheel digest,
  schema versions, record counts, file sizes, SHA-256 digests, and reopen
  verification results.

The fixture rows are synthetic and contain no customer data. The capture
script refuses to overwrite a non-empty output directory and refuses a
release-tag/package-version mismatch. It verifies the source stores, creates
verified SQLite backups, reopens each backup, verifies its integrity, and
records the final hashes.

## Release operation

The workflow uploads a tar.gz archive and a SHA-256 sidecar to the matching
published GitHub release. It does not use a clobber option: an existing asset
causes the run to fail rather than silently replace a historical fixture.
Preserve the release asset and checksum as the immutable baseline for future
migration tests.

A published release is required before this workflow can produce the
historical baseline. The workflow verifies the downloaded wheel against the
PyPI JSON digest and records the peeled source commit from the exact fetched
tag, not the manual-dispatch workflow SHA. Do not manually fabricate or label
fixtures as prior release data before the release tag exists. The first
release's schema versions become the starting point for the upgrade matrix;
subsequent releases must add their own fixture generation and upgrade tests.

## Remaining #136 acceptance

This capture workflow does not publish a release or itself exercise a candidate
against historical schemas. The v0.1.0 fixture archive and checksum are now
retained on the published release. The candidate-release compatibility gate is
implemented in `publish.yml`; Issue #136 remains open until a subsequent stable
release executes that gate successfully against every prior supported fixture.
Corrupt and unsupported-future-schema rejection remain covered by the store
contract tests and must continue to pass in the exact-candidate CI run.


## Subsequent-release compatibility gate

The exact-candidate PyPI publish workflow now checks every earlier published,
non-prerelease semantic-version release before attestation and publication.
For each earlier stable release it requires both immutable fixture assets
(the tar.gz archive and SHA-256 sidecar), verifies the sidecar and manifest,
checks every database digest and record count, and opens the copied databases
with the candidate wheel installed in an isolated environment.

The candidate must verify the Evidence journal and its linked DecisionTrace
journal, verify query history, create a verified paired-journal backup, restore
that backup into a new directory, and verify the restored journals again.
Query history is independently backed up, restored to a new path, reopened,
and verified. A missing prior-release fixture, malformed archive, checksum
mismatch, unsupported schema, lost record, or failed restore blocks the
candidate release workflow. The first stable release has no earlier stable
fixture and therefore skips only this historical compatibility loop; its own
fixture capture remains a post-publication step.

This gate tests the candidate package against every prior stable release
fixture before PyPI publication. It does not claim compatibility with
unpublished development databases or operator-owned DuckDB source catalogs.

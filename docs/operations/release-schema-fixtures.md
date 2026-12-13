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
PyPI JSON digest and records the peeled source commit from the exact checked-out
tag, not the manual-dispatch workflow SHA. Do not manually fabricate or label
fixtures as prior release data before the release tag exists. The first
release's schema versions become the starting point for the upgrade matrix;
subsequent releases must add their own fixture generation and upgrade tests.

## Remaining #136 acceptance

This tooling does not publish a release or prove upgrades from each supported
prior schema. Issue #136 remains open until the first supported release's
fixture archive and hashes are retained and fixture-based open/upgrade/backup/
restore plus corrupt/future-version rejection tests pass on the exact
published artifact.

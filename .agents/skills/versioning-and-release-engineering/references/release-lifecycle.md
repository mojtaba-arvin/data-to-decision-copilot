# Release lifecycle

This document defines the GitHub-native release process for GitHub Repository Bootstrap. It separates source readiness, release metadata, publication, and consumer acceptance.

## Component and artifact model

`VERSION` is the component's single version marker. Bootstrap and Gateway are independently versioned; supported combinations and immutable component pins are owned by [the versioning and compatibility policy](versioning-policy.md) and `component-compatibility.json`. The manifest records desired and applied component state separately.

A Bootstrap release is distributed as source through an immutable Git commit, tag, and GitHub Release. Bootstrap is a repository template and maintenance tool, not a PyPI package; no Python package publication is implied. This document owns the release transaction and publication evidence, not the SemVer or compatibility rules.

## GitHub Release title identity

The normative Release title identity rule is defined in [the versioning policy](versioning-policy.md). For each GH-008 publication, validate the exact Release payload with `make release-metadata-validate RELEASE_JSON=/path/to/release.json`, then read back the Release and verify the policy contract together with its tag, immutable flag, prerelease flag, notes, and target SHA.

Existing published Releases are immutable. Preserve their historical records; do not delete/recreate Releases or move tags to cosmetically repair them.

## Source snapshot, reviewed PR head, and release commit

The release transaction binds three distinct commit identities: the source snapshot, reviewed release PR head, and final release commit. The source snapshot must be an ancestor of the reviewed PR head; with squash merging, the final release commit's tree SHA must equal the reviewed PR head's tree SHA. The full operational procedure and verified historical examples are maintained here because they are release evidence, not general versioning semantics.

## Release stages

1. **Plan.** Create or reuse an issue with scope, affected contracts, acceptance criteria, release channel, and consumer impact. Determine whether the change is PATCH, MINOR, MAJOR, or pre-release work.
2. **Implement.** Make code, tests, and documentation changes on an issue-linked branch. Keep VERSION at the intended candidate version. Run the full test suite and all local validators.
3. **Freeze the source snapshot.** Identify the exact source commit that contains the complete candidate implementation. Verify it is an ancestor of the reviewed release PR head and that the exact source/PR checks pass. If the source was merged before a separate release-metadata PR, also verify it is reachable from main. For a single release PR, do not require the source snapshot to be on main before merge. Do not change functional files after this snapshot.
4. **Bind release metadata.** In a commit after the frozen source snapshot on the release PR branch (or in a separate release-metadata PR based on that snapshot), update the component source SHA in component-compatibility.json and bootstrap-manifest.json. Update the current component versions, exact supported combinations, policy version, and CHANGELOG.md. Keep historical supported combinations only when their contract tuple remains valid. Release metadata commits must not add functional changes.
5. **Review and merge.** Open or update the release PR. Require the exact PR-head policy tests, compatibility validator, package-integrity validator, workflow parsing, branch-name and commit-message checks, and trusted-actor policy. Merge only through the configured ruleset; no bypass, direct push to main, or weakened check. When squash is used, read back the final merge commit and require its tree SHA to equal the reviewed PR head's tree SHA.
6. **Publish tag, build, and Release in one Gateway request.** After the release PR is merged and the final commit SHA/tree are verified, submit exactly one `rest.releases.publish_from_workflow` request to the configured Gateway. Supply the exact `vVERSION` tag, final commit SHA, annotated tag message, release notes containing the dated CHANGELOG.md heading, workflow path `.github/workflows/release-distribution.yml`, and artifact name `bootstrap-VERSION-distribution`. Gateway derives the idempotency key; do not calculate it or create separate requests. The operation creates the annotated tag only when absent, refuses a tag pointing elsewhere, waits for the exact tag/SHA-bound distribution workflow, derives and checksums the artifact inventory, creates or resumes the matching draft Release, uploads all assets, verifies remote digests, and publishes only after exact read-back. The existing v* tag ruleset remains authoritative: never weaken it, add bypass actors, move a tag, or reuse a tag with a different target.
7. **Verify publication.** Read back the tag object and dereference it to the exact release commit. Verify the Release URL, `name == tag_name`, tag name, immutable flag, prerelease flag, notes, exact asset inventory, remote SHA-256 digests, and target SHA. A successful Gateway request or workflow run alone is not final evidence. No separate GH-007 tag Issue, build-dispatch Issue, draft-creation Issue, or per-asset Issues are needed for the normal Bootstrap path.
8. **Recover safely.** If the single request fails before publication, reconcile the exact tag, workflow run, artifact, and draft state, then retry the same Gateway Issue/request identity. Do not create a new tag, request ID, idempotency key, or per-asset requests. The operation is designed to reuse an exact tag, successful workflow run, and metadata-identical draft; it must fail closed on conflicts.
9. **Prove consumer acceptance after Gateway readiness.** Bootstrap source publication remains independent of Gateway availability, as decided in [Issue #960](https://github.com/mojtaba-arvin/github-repository-bootstrap/issues/960). A valid stable source release may therefore be published with compatibility recorded as `PENDING_GATEWAY`; this does not make the source consumer-previewable. After the exact compatible Gateway release/runtime is verified as READY, use GH-021 Template Update Preview. Preview must be read-only and bind the exact source commit, destination base SHA, changed path set, ownership map, per-path content SHA-256 and modes, and composite plan digest. Apply remains a separate, explicitly authorized per-consumer action and must reuse the exact Preview digest and idempotency key. For an existing PR, bind the exact PR number, tracking Issue, branch, and head SHA in both operations. Verify the resulting PR head and read back every changed path before relying on destination CI and merge governance. A release event must never Apply automatically.

## Compatibility rules

Supported component pairs, contract tuples, deprecation windows, and manifest compatibility semantics are defined by [the versioning policy](versioning-policy.md) and `component-compatibility.json`. The release process must run the canonical compatibility validator and fail closed on unknown or unsupported combinations; it must not maintain a second allowlist or duplicate pair semantics here.

## Stable source-publication and consumer-rollout gates

A development release is a pre-release, regardless of how complete its implementation or tests are. Bootstrap has two distinct stable lifecycle gates; do not make source publication depend on Gateway availability or treat publication as consumer acceptance.

### Stable source-publication gate

A stable Bootstrap source release may be published when all of the following hold:

- A stable Bootstrap version and immutable release tag are explicit.
- The source snapshot, reviewed PR head, final commit tree, version markers, release metadata, and exact-head regression/compatibility checks are verified.
- The Gateway dependency pin is immutable and stable; its compatibility state is recorded truthfully and is not inferred from version numbers.
- If Gateway has not yet accepted the exact functional source commit, the release descriptor explicitly records `PENDING_GATEWAY`. This runtime-source compatibility state is separate from the component compatibility matrix: the matrix remains authoritative for exact Bootstrap/Gateway component and contract pairs, and must not be used as evidence that the live Gateway runtime accepts the new Template Update source.
- An active tag ruleset prevents release-tag mutation and deletion.
- Dated release notes and exact publication/artifact evidence are verified.

A `PENDING_GATEWAY` release is a valid immutable Bootstrap source publication, not a consumer-ready release. Gateway compatibility is reconciled independently through the reviewed Gateway PR/release process defined by the release-driven handshake architecture.

### Stable consumer-rollout gate

A consumer may enter stable rollout only when all of the following hold:

- The exact Bootstrap source commit is accepted by a published compatible Gateway release and the live Gateway runtime is verified READY.
- `component-compatibility.json` explicitly allows the exact stable component/contract pair.
- A fresh read-only consumer Preview returns READY and binds the exact source commit, destination base SHA, path set, ownership map, content digests, and plan digest.
- Any Apply is separately authorized for that exact consumer and reuses the Preview's exact base SHA, plan digest, and idempotency key.
- The resulting target state is read back and validated under the target repository's normal CI and merge governance.

A release tag, a Gateway compatibility PR, a queued workflow, or a published Gateway release alone does not prove consumer acceptance. Preview and Apply remain separate, and no release event may Apply to a consumer automatically.

Evaluate both gates against the current `VERSION` markers, `component-compatibility.json`, the exact Gateway release/runtime evidence, and the target's authorization record; do not copy current version pairs into this procedure.

## Security and rollback

- Never include tokens, App credentials, private keys, or installation secrets in manifests, changelogs, release notes, or test evidence.
- Never force-update, move, or delete a published release tag. Correct a release by publishing a new version.
- Prefer reverting to a previously published immutable commit for rollback; do not rewrite history.
- A failed Preview creates no target writes. A failed Apply must be reconciled by reading the exact branch and PR state before any retry.
- A Gateway dispatch, a merged source PR, or a release tag alone does not prove consumer acceptance.

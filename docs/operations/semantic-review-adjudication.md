# Semantic-verification review and adjudication workflow

This workflow prepares independent reviewer packets and validates submitted
labels. It is an engineering aid, not proof that a reviewer is fluent,
independent, qualified, or human. The tool never enables release eligibility.

## Critical blinding requirement

The source corpus must be private and unavailable to reviewers. Case IDs must
be opaque and must not encode labels, split names, or model predictions. The
current public `tests/fixtures/semantic_verification/v1.json` is a synthetic
development fixture whose IDs include label-like tokens (for example
`sup`, `con`, and `unk`), and its contents are publicly accessible. It is
therefore **not suitable for blind release-quality review**, even though the
exporter removes source IDs, labels, and splits from the reviewer packets.
Do not claim that reviewing this public fixture creates a blinded holdout.

## 1. Prepare independent packets

Use a private candidate corpus containing `dataset_id`, `version`, and
`cases`. Each case needs a unique opaque `id`, `language` (`en` or
`fa`), `category`, `premise`, and `hypothesis`. Source labels and
train/dev/test assignments may exist in the custodian's private source file,
but they are not exported.

```bash
python -m d2d.core.semantic_review export \
  --corpus /secure/review-source/candidate.json \
  --output-dir /secure/review-packets/run-001 \
  --seed 20261130
```

The exporter creates:

- `reviewer-a.json` and `reviewer-b.json`: independently shuffled packets
  with random opaque case IDs, no source IDs, no gold labels, no split names,
  and empty review fields.
- `private-map.json`: mode-restricted custodian mapping from opaque review
  IDs to source IDs. **Never send this file to reviewers.**
- `manifest.json`: corpus and packet digests, with release eligibility false.

Share only the appropriate reviewer packet with each reviewer. Do not share
the other reviewer's packet, the private map, the source corpus, model
predictions, or the manifest. The custodian retains the private map separately
and access-controls it. The seed does not need to be secret; the private map
is the identity boundary.

## 2. Independent review

Each reviewer must independently fill:

- `reviewer_id`: a custodian-assigned pseudonymous identifier;
- `reviewer_role`: a bounded description of the reviewer's relevant role;
- `fluent_languages`: explicit `en` and/or `fa` fluency attestations covering every language in that packet;
- `review.label`: `supported`, `contradicted`, or `unknown`;
- `review.confidence`: `low`, `medium`, or `high`;
- `review.rationale`: concise reasoning tied to the premise and hypothesis;
- `review.evidence_quotes`: exact text supporting the decision, when present.

Reviewers must not see model predictions or each other's labels. Preserve the
original packet and record any reviewer corrections as a new version; do not
silently overwrite submitted evidence.

## 3. Adjudicate disagreements

If both reviewers agree, the shared label is carried forward. Every
disagreement requires a separate adjudication JSON file:

```json
{
  "adjudicator_id": "review-lead",
  "cases": {
    "case-opaque-id": {
      "label": "unknown",
      "rationale": "The premise does not establish the hypothesis.",
      "evidence_quotes": []
    }
  }
}
```

The adjudicator must be distinct from both reviewers. The file must resolve
exactly the disagreement set: missing or extra case IDs are rejected.

```bash
python -m d2d.core.semantic_review adjudicate \
  --reviewer-a /secure/review-packets/run-001/reviewer-a-completed.json \
  --reviewer-b /secure/review-packets/run-001/reviewer-b-completed.json \
  --private-map /secure/review-packets/run-001/private-map.json \
  --adjudications /secure/review-packets/run-001/adjudications.json \
  --output /secure/review-packets/run-001/review-submissions.json
```

The output records both reviewer IDs, declared roles and language competencies,
original submissions, disagreement count, adjudicator decisions, and source
corpus digest. Packet validation rejects missing roles and any packet language
not covered by the reviewer's fluency declaration. These are attestations only;
the custodian must still independently verify identity and competence. Its status is
`two_reviewer_adjudication_recorded`, not a claim that the custodian has
verified reviewer identity or competence. `release_eligible` is always
`false`.

## 4. Custodian release gates

Before describing any corpus as human-reviewed or release-eligible, the
custodian must independently:

1. Verify reviewer identity, Persian/English language competence, independence,
   and conflict-of-interest declarations.
2. Confirm source provenance and that reviewers did not have access to source
   labels, split assignments, model outputs, or each other's submissions.
3. Audit rationale/evidence quotes and adjudication records; reject copied,
   incomplete, or unsupported reviews.
4. Assign train/dev/test partitions only after adjudication. Freeze the holdout
   and prevent tuning against it.
5. Evaluate on the frozen holdout and report precision/recall, contradiction
   recall, unknown/abstention behavior, confusion matrices, and calibration by
   language and category.
6. Set numerical release thresholds before enabling any verifier by default.

The existing evaluator measures supplied predictions; it does not perform
semantic inference or establish calibration by itself. A reviewed corpus and
good evaluation metrics are necessary but not sufficient to authorize
autonomous decision generation. Issue #31 remains open until its full corpus,
verification, calibration, and release gates are independently satisfied.

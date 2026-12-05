# Semantic review tooling status

The bilingual human-review packet generator is retained only as an optional
research/evaluation utility. Human reviewers, reviewer attestations, private
human-labeled corpora, and adjudication are **not product runtime dependencies
or release acceptance requirements**.

The product does not claim general semantic entailment, calibrated semantic
confidence, or autonomous model-generated recommendations. The model-backed
decision planner is hard-disabled by default and abstains before calling a
provider unless an explicitly release-eligible verifier gate is opened in code.
There is currently no production verifier implementation that can establish
general Persian/English entailment without human-reviewed evaluation. The
project therefore does not open that gate.

## Uncertainty and confidence contract

- `Confidence` values (`low`, `medium`, `high`) are ordinal display
  categories only. They are not percentages, probabilities, or calibrated
  confidence scores.
- The evaluation utility's expected-calibration-error output is descriptive
  only; it is not evidence that a verifier is calibrated.
- Unsupported, contradicted, ambiguous, or missing evidence must not be
  upgraded to a supported conclusion by the deterministic decision policy.
- Model-generated decision plans remain disabled; the default planner returns
  `autonomous_generation_disabled` without invoking a provider.
- The hard-closed semantic release gate returns
  `semantic_gate_not_release_eligible` without invoking a provider or
  persisting a decision trace.

## Optional research utility

The `d2d.core.semantic_review` commands can still export blinded packets and
record external research submissions for anyone who independently chooses to
run such an evaluation. Their output is not trusted by the product, cannot
open the release gate, and must not be described as a product acceptance
result. No reviewer identity, language competence, independence, or approval
is inferred by repository automation.

## Automated regression coverage

`tests/test_decision_generation.py` verifies that:

1. model-backed generation is disabled by default and does not call the
   provider;
2. the semantic release gate is hard-closed by default and does not call the
   provider even when test fixtures supply a verifier;
3. non-release verifier results, unknown/contradicted claims, timeouts,
   malformed outputs, and provenance mismatches fail closed;
4. confidence labels remain categorical and are never represented as numeric
   probabilities.

This is the supported product boundary. A future request to ship autonomous
semantic decision generation is a new feature requiring a separately approved
verification design; it is not a blocker for the current deterministic,
evidence-grounded product.

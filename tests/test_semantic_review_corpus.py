from __future__ import annotations

from copy import deepcopy
from typing import Any

from scripts.validate_semantic_review_corpus import validate_review_corpus


def _document() -> dict[str, Any]:
    return {
        "dataset_id": "d2d-bilingual-evidence-entailment",
        "version": "2.0.0-review-candidate",
        "schema_version": "1",
        "review_status": "review_in_progress",
        "release_eligible": False,
        "cases": [
            {
                "id": "en-001",
                "language": "en",
                "category": "negation",
                "split": "train",
                "premise": "The shipment was not delivered.",
                "hypothesis": "The shipment was delivered.",
                "source_reference": "synthetic-case-source:001",
                "independent_reviews": [
                    {
                        "reviewer_id": "reviewer-a",
                        "reviewer_role": "fluent English reviewer",
                        "fluent_languages": ["en"],
                        "label": "contradicted",
                        "rationale": "The hypothesis negates the source statement.",
                        "reviewed_at_utc": "2026-12-03T10:00:00Z",
                    },
                    {
                        "reviewer_id": "reviewer-b",
                        "reviewer_role": "bilingual domain reviewer",
                        "fluent_languages": ["en", "fa"],
                        "label": "contradicted",
                        "rationale": "The source explicitly says it was not delivered.",
                        "reviewed_at_utc": "2026-12-03T10:05:00Z",
                    },
                ],
                "adjudication": {
                    "adjudicator_id": "adjudicator-c",
                    "final_label": "contradicted",
                    "rationale": "Both independent reviewers agree.",
                    "disagreement_resolved": False,
                    "adjudicated_at_utc": "2026-12-03T10:10:00Z",
                },
            }
        ],
    }


def test_valid_blinded_two_reviewer_case_passes_structure_validation() -> None:
    assert validate_review_corpus(_document()) == []


def test_same_reviewer_cannot_supply_both_independent_labels() -> None:
    document = _document()
    document["cases"][0]["independent_reviews"][1]["reviewer_id"] = "reviewer-a"
    assert any("two distinct reviewer IDs" in error for error in validate_review_corpus(document))


def test_reviewer_must_be_fluent_in_case_language() -> None:
    document = _document()
    document["cases"][0]["independent_reviews"][0]["fluent_languages"] = ["fa"]
    assert any("declare fluency in en" in error for error in validate_review_corpus(document))


def test_model_predictions_must_not_be_exposed_during_blind_review() -> None:
    document = _document()
    document["cases"][0]["independent_reviews"][0]["predicted_label"] = "supported"
    assert any("must not expose model predictions" in error for error in validate_review_corpus(document))


def test_adjudicator_must_be_independent_and_record_disagreement() -> None:
    document = _document()
    document["cases"][0]["independent_reviews"][1]["label"] = "supported"
    document["cases"][0]["adjudication"]["adjudicator_id"] = "reviewer-a"
    assert any("distinct adjudicator" in error for error in validate_review_corpus(document))
    assert any("disagreement_resolved must reflect" in error for error in validate_review_corpus(document))


def test_identical_case_cannot_leak_across_data_splits() -> None:
    document = _document()
    duplicate = deepcopy(document["cases"][0])
    duplicate["id"] = "en-002"
    duplicate["split"] = "test"
    document["cases"].append(duplicate)
    assert any("duplicates premise/hypothesis across train and test" in error for error in validate_review_corpus(document))


def test_release_ready_mode_requires_human_approval_and_full_coverage() -> None:
    errors = validate_review_corpus(_document(), require_release_ready=True)
    assert any("review_status=human_reviewed" in error for error in errors)
    assert any("release_eligible=true" in error for error in errors)
    assert any("missing categories" in error for error in errors)

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

LABELS = {"supported", "contradicted", "unknown"}
LANGUAGES = {"en", "fa"}
SPLITS = {"train", "dev", "test"}
REQUIRED_CATEGORIES = {
    "negation",
    "quantifiers",
    "units",
    "percentage",
    "comparisons",
    "temporal_scope",
    "aggregation",
    "missing_context",
    "contradictory_source_rows",
}


def _nonempty(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _case_key(case: dict[str, Any]) -> tuple[str, str, str]:
    normalize = lambda value: re.sub(r"\\s+", " ", str(value)).strip().casefold()
    return (
        str(case["language"]),
        normalize(case["premise"]),
        normalize(case["hypothesis"]),
    )


def validate_review_corpus(document: object, *, require_release_ready: bool = False) -> list[str]:
    errors: list[str] = []
    if not isinstance(document, dict):
        return ["document must be a JSON object"]
    corpus = document
    for field in ("dataset_id", "version"):
        if not _nonempty(corpus.get(field)):
            errors.append(f"{field} must be a non-empty string")
    if corpus.get("schema_version") != "1":
        errors.append("schema_version must be '1'")
    cases_value = corpus.get("cases")
    if not isinstance(cases_value, list) or not cases_value:
        return errors + ["cases must be a non-empty array"]

    seen_ids: set[str] = set()
    seen_split_keys: dict[tuple[str, str, str], str] = {}
    category_coverage: dict[str, set[str]] = {language: set() for language in LANGUAGES}
    label_coverage: dict[str, set[str]] = {language: set() for language in LANGUAGES}
    split_coverage: dict[str, set[str]] = {language: set() for language in LANGUAGES}
    all_reviewed = True

    for index, value in enumerate(cases_value):
        prefix = f"cases[{index}]"
        if not isinstance(value, dict):
            errors.append(f"{prefix} must be an object")
            continue
        case = value
        case_id = case.get("id")
        if not _nonempty(case_id):
            errors.append(f"{prefix}.id must be a non-empty string")
        elif case_id in seen_ids:
            errors.append(f"{prefix}.id duplicates {case_id}")
        else:
            seen_ids.add(case_id)
        for field in ("premise", "hypothesis", "category", "source_reference"):
            if not _nonempty(case.get(field)):
                errors.append(f"{prefix}.{field} must be a non-empty string")
        language = case.get("language")
        split = case.get("split")
        if language not in LANGUAGES:
            errors.append(f"{prefix}.language must be en or fa")
        if split not in SPLITS:
            errors.append(f"{prefix}.split must be train, dev, or test")
        if language in LANGUAGES:
            category_coverage[language].add(str(case.get("category", "")))
            split_coverage[language].add(str(split))
            key = _case_key(case) if _nonempty(case.get("premise")) and _nonempty(case.get("hypothesis")) else None
            if key is not None:
                previous = seen_split_keys.get(key)
                if previous is not None and previous != split:
                    errors.append(f"{prefix} duplicates premise/hypothesis across {previous} and {split} splits")
                seen_split_keys[key] = str(split)

        annotations = case.get("independent_reviews")
        if not isinstance(annotations, list) or len(annotations) != 2:
            errors.append(f"{prefix}.independent_reviews must contain exactly two independent annotations")
            all_reviewed = False
            annotations = []
        reviewer_ids: list[str] = []
        for review_index, annotation in enumerate(annotations):
            review_prefix = f"{prefix}.independent_reviews[{review_index}]"
            if not isinstance(annotation, dict):
                errors.append(f"{review_prefix} must be an object")
                continue
            reviewer_id = annotation.get("reviewer_id")
            if not _nonempty(reviewer_id):
                errors.append(f"{review_prefix}.reviewer_id must be non-empty")
            else:
                reviewer_ids.append(str(reviewer_id))
            if not _nonempty(annotation.get("reviewer_role")):
                errors.append(f"{review_prefix}.reviewer_role must be non-empty")
            fluent_languages = annotation.get("fluent_languages")
            if (
                not isinstance(fluent_languages, list)
                or not all(isinstance(item, str) for item in fluent_languages)
                or (language in LANGUAGES and language not in fluent_languages)
            ):
                errors.append(f"{review_prefix} reviewer must declare fluency in {language}")
            if annotation.get("label") not in LABELS:
                errors.append(f"{review_prefix}.label must be supported, contradicted, or unknown")
            if not _nonempty(annotation.get("rationale")):
                errors.append(f"{review_prefix}.rationale must be non-empty")
            if not _nonempty(annotation.get("reviewed_at_utc")):
                errors.append(f"{review_prefix}.reviewed_at_utc must be non-empty")
            if "model_prediction" in annotation or "predicted_label" in annotation:
                errors.append(f"{review_prefix} must not expose model predictions to reviewers")
        if len(reviewer_ids) != 2 or len(set(reviewer_ids)) != 2:
            errors.append(f"{prefix} must have two distinct reviewer IDs")

        adjudication = case.get("adjudication")
        if not isinstance(adjudication, dict):
            errors.append(f"{prefix}.adjudication must be an object")
            all_reviewed = False
            continue
        adjudicator_id = adjudication.get("adjudicator_id")
        if not _nonempty(adjudicator_id) or adjudicator_id in reviewer_ids:
            errors.append(f"{prefix}.adjudication must identify a distinct adjudicator")
        if adjudication.get("final_label") not in LABELS:
            errors.append(f"{prefix}.adjudication.final_label must be a valid label")
        if not _nonempty(adjudication.get("rationale")):
            errors.append(f"{prefix}.adjudication.rationale must be non-empty")
        if not _nonempty(adjudication.get("adjudicated_at_utc")):
            errors.append(f"{prefix}.adjudication.adjudicated_at_utc must be non-empty")
        if adjudication.get("disagreement_resolved") is not (len({
            item.get("label") for item in annotations if isinstance(item, dict)
        }) > 1):
            errors.append(f"{prefix}.adjudication.disagreement_resolved must reflect reviewer disagreement")
        if language in LANGUAGES and adjudication.get("final_label") in LABELS:
            label_coverage[language].add(str(adjudication["final_label"]))

    if require_release_ready:
        if corpus.get("review_status") != "human_reviewed":
            errors.append("release review requires review_status=human_reviewed")
        if corpus.get("release_eligible") is not True:
            errors.append("release review requires release_eligible=true after human approval")
        for language in sorted(LANGUAGES):
            missing_categories = REQUIRED_CATEGORIES - category_coverage[language]
            if missing_categories:
                errors.append(f"{language} missing categories: {', '.join(sorted(missing_categories))}")
            missing_labels = LABELS - label_coverage[language]
            if missing_labels:
                errors.append(f"{language} missing adjudicated labels: {', '.join(sorted(missing_labels))}")
            missing_splits = SPLITS - split_coverage[language]
            if missing_splits:
                errors.append(f"{language} missing splits: {', '.join(sorted(missing_splits))}")
        if not all_reviewed:
            errors.append("all cases must have two independent reviews and adjudication")

    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate the human-review and adjudication structure of a semantic corpus.")
    parser.add_argument("corpus", type=Path)
    parser.add_argument("--require-release-ready", action="store_true")
    args = parser.parse_args()
    try:
        document = json.loads(args.corpus.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        print(f"cannot read corpus: {error}", file=sys.stderr)
        return 2
    errors = validate_review_corpus(document, require_release_ready=args.require_release_ready)
    if errors:
        print("\n".join(f"ERROR: {item}" for item in errors), file=sys.stderr)
        return 1
    print("PASS: review corpus structure is valid; this does not establish reviewer competence or release quality.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

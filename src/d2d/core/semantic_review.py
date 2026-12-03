#!/usr/bin/env python3
"""Prepare blind bilingual semantic-review packets and validate adjudication submissions.

The tool records reviewer submissions; it cannot verify reviewer identity,
fluency, independence, or the truth of an attestation. Its output is never
release-eligible by itself.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import secrets
from pathlib import Path
from typing import Any, cast

LABELS = {"supported", "contradicted", "unknown"}
CONFIDENCE = {"low", "medium", "high"}
_PROTOCOL_VERSION = "1.0"
_PACKET_FIELDS = {
    "schema_version",
    "dataset_id",
    "dataset_version",
    "corpus_sha256",
    "reviewer_slot",
    "reviewer_id",
    "reviewer_role",
    "fluent_languages",
    "instructions",
    "cases",
}


def _read_json(path: Path) -> tuple[dict[str, Any], bytes]:
    raw = path.read_bytes()
    decoded: Any = json.loads(raw)
    if not isinstance(decoded, dict):
        raise ValueError(f"{path} must contain a JSON object")
    return cast(dict[str, Any], decoded), raw


def _write_json_exclusive(path: Path, value: dict[str, Any]) -> bytes:
    encoded = (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(encoded)
        stream.flush()
        os.fsync(stream.fileno())
    return encoded


def export_review_packets(
    corpus_path: Path,
    output_dir: Path,
    *,
    seed: int,
) -> dict[str, object]:
    """Create two independently shuffled packets and a private ID mapping."""
    corpus, raw = _read_json(corpus_path)
    cases_value = corpus.get("cases")
    if not isinstance(cases_value, list) or not cases_value:
        raise ValueError("corpus must contain a non-empty cases array")
    source_cases: list[dict[str, Any]] = []
    original_ids: set[str] = set()
    for item_value in cast(list[Any], cases_value):
        if not isinstance(item_value, dict):
            raise ValueError("every corpus case must be an object")
        item = cast(dict[str, Any], item_value)
        case_id = item.get("id")
        language = item.get("language")
        category = item.get("category")
        premise = item.get("premise")
        hypothesis = item.get("hypothesis")
        if (
            not isinstance(case_id, str)
            or not case_id
            or case_id in original_ids
            or language not in {"en", "fa"}
            or not isinstance(category, str)
            or not category
            or not isinstance(premise, str)
            or not premise
            or not isinstance(hypothesis, str)
            or not hypothesis
        ):
            raise ValueError("corpus cases require unique IDs, en/fa language, category, premise, and hypothesis")
        original_ids.add(case_id)
        source_cases.append({
            "original_id": case_id,
            "language": language,
            "category": category,
            "premise": premise,
            "hypothesis": hypothesis,
        })

    corpus_sha256 = hashlib.sha256(raw).hexdigest()
    review_ids: dict[str, str] = {}
    for case in source_cases:
        review_id = f"case-{secrets.token_hex(12)}"
        while review_id in review_ids.values():
            review_id = f"case-{secrets.token_hex(12)}"
        review_ids[case["original_id"]] = review_id

    output_dir.mkdir(parents=True, exist_ok=False)
    created: list[Path] = []
    try:
        packet_hashes: dict[str, str] = {}
        for slot, offset in (("A", 0), ("B", 1)):
            ordered = list(source_cases)
            random.Random(seed + offset).shuffle(ordered)
            packet: dict[str, Any] = {
                "schema_version": _PROTOCOL_VERSION,
                "dataset_id": str(corpus.get("dataset_id", "unversioned-dataset")),
                "dataset_version": str(corpus.get("version", "unversioned")),
                "corpus_sha256": corpus_sha256,
                "reviewer_slot": slot,
                "reviewer_id": "",
                "reviewer_role": "",
                "fluent_languages": [],
                "instructions": (
                    "Review each premise/hypothesis pair independently. Do not infer labels "
                    "from case order or identifiers. Choose supported, contradicted, or unknown; "
                    "record a concise rationale and exact supporting/contradicting text where available. "
                    "Do not consult model predictions or another reviewer's answers."
                ),
                "cases": [
                    {
                        "review_id": review_ids[item["original_id"]],
                        "language": item["language"],
                        "category": item["category"],
                        "premise": item["premise"],
                        "hypothesis": item["hypothesis"],
                        "review": {
                            "label": None,
                            "confidence": None,
                            "rationale": "",
                            "evidence_quotes": [],
                        },
                    }
                    for item in ordered
                ],
            }
            packet_path = output_dir / f"reviewer-{slot.lower()}.json"
            created.append(packet_path)
            packet_bytes = _write_json_exclusive(packet_path, packet)
            packet_hashes[packet_path.name] = hashlib.sha256(packet_bytes).hexdigest()

        private_map_path = output_dir / "private-map.json"
        created.append(private_map_path)
        map_bytes = _write_json_exclusive(
            private_map_path,
            {
                "schema_version": _PROTOCOL_VERSION,
                "corpus_sha256": corpus_sha256,
                "review_id_to_original_id": {
                    review_ids[item["original_id"]]: item["original_id"]
                    for item in source_cases
                },
            },
        )
        manifest_path = output_dir / "manifest.json"
        created.append(manifest_path)
        manifest_bytes = _write_json_exclusive(
            manifest_path,
            {
                "schema_version": _PROTOCOL_VERSION,
                "dataset_id": str(corpus.get("dataset_id", "unversioned-dataset")),
                "dataset_version": str(corpus.get("version", "unversioned")),
                "corpus_sha256": corpus_sha256,
                "case_count": len(source_cases),
                "reviewer_packet_sha256": packet_hashes,
                "private_map_sha256": hashlib.sha256(map_bytes).hexdigest(),
                "release_eligible": False,
            },
        )
    except BaseException:
        for path in created:
            path.unlink(missing_ok=True)
        output_dir.rmdir()
        raise

    return {
        "output_dir": str(output_dir),
        "reviewer_a": str(output_dir / "reviewer-a.json"),
        "reviewer_b": str(output_dir / "reviewer-b.json"),
        "private_map": str(private_map_path),
        "manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
        "corpus_sha256": corpus_sha256,
        "case_count": len(source_cases),
        "release_eligible": False,
    }


def _validate_packet(
    packet: dict[str, Any], expected_slot: str
) -> tuple[str, str, tuple[str, ...], dict[str, dict[str, Any]]]:
    if set(packet) != _PACKET_FIELDS:
        raise ValueError("review packet fields do not match protocol version 1.0")
    if packet.get("schema_version") != _PROTOCOL_VERSION:
        raise ValueError("unsupported review packet schema")
    if packet.get("reviewer_slot") != expected_slot:
        raise ValueError(f"expected reviewer slot {expected_slot}")
    reviewer_id = packet.get("reviewer_id")
    if not isinstance(reviewer_id, str) or not reviewer_id.strip() or len(reviewer_id) > 64:
        raise ValueError(f"reviewer {expected_slot} must provide a non-empty reviewer_id")
    reviewer_role = packet.get("reviewer_role")
    if not isinstance(reviewer_role, str) or not reviewer_role.strip() or len(reviewer_role) > 160:
        raise ValueError(f"reviewer {expected_slot} must provide a bounded reviewer_role")
    fluent_value = packet.get("fluent_languages")
    if not isinstance(fluent_value, list) or not fluent_value:
        raise ValueError(f"reviewer {expected_slot} must declare fluent_languages as unique en/fa values")
    fluent_items = cast(list[object], fluent_value)
    if any(not isinstance(item, str) or item not in {"en", "fa"} for item in fluent_items):
        raise ValueError(f"reviewer {expected_slot} must declare fluent_languages as unique en/fa values")
    fluent_languages_list = cast(list[str], fluent_items)
    if len(set(fluent_languages_list)) != len(fluent_languages_list):
        raise ValueError(f"reviewer {expected_slot} must declare fluent_languages as unique en/fa values")
    fluent_languages = tuple(fluent_languages_list)
    if (
        not isinstance(packet.get("dataset_id"), str)
        or not packet["dataset_id"]
        or not isinstance(packet.get("dataset_version"), str)
        or not packet["dataset_version"]
    ):
        raise ValueError("review packet requires dataset identity and version")
    digest = packet.get("corpus_sha256")
    if (
        not isinstance(digest, str)
        or len(digest) != 64
        or any(char not in "0123456789abcdef" for char in digest)
    ):
        raise ValueError("review packet has an invalid corpus digest")
    cases_value = packet.get("cases")
    if not isinstance(cases_value, list) or not cases_value:
        raise ValueError("review packet must contain cases")
    cases: dict[str, dict[str, Any]] = {}
    for item_value in cast(list[Any], cases_value):
        if not isinstance(item_value, dict):
            raise ValueError("review case contains unsupported or identifying fields")
        item = cast(dict[str, Any], item_value)
        if set(item) != {
            "review_id", "language", "category", "premise", "hypothesis", "review"
        }:
            raise ValueError("review case contains unsupported or identifying fields")
        review_id = item.get("review_id")
        if (
            not isinstance(review_id, str)
            or not review_id.startswith("case-")
            or review_id in cases
        ):
            raise ValueError("review packet contains an invalid or duplicate opaque case ID")
        language = item.get("language")
        category = item.get("category")
        premise = item.get("premise")
        hypothesis = item.get("hypothesis")
        if (
            not isinstance(language, str)
            or language not in {"en", "fa"}
            or not isinstance(category, str)
            or not category
            or not isinstance(premise, str)
            or not premise
            or not isinstance(hypothesis, str)
            or not hypothesis
        ):
            raise ValueError(f"review case {review_id} has invalid source fields")
        review_value = item.get("review")
        if not isinstance(review_value, dict):
            raise ValueError(f"review {review_id} has an invalid schema")
        review = cast(dict[str, Any], review_value)
        if set(review) != {"label", "confidence", "rationale", "evidence_quotes"}:
            raise ValueError(f"review {review_id} has an invalid schema")
        label = review.get("label")
        confidence = review.get("confidence")
        rationale = review.get("rationale")
        quotes = review.get("evidence_quotes")
        if not isinstance(label, str) or label not in LABELS:
            raise ValueError(f"review {review_id} has an invalid label")
        if not isinstance(confidence, str) or confidence not in CONFIDENCE:
            raise ValueError(f"review {review_id} has an invalid confidence")
        if not isinstance(rationale, str) or not rationale.strip() or len(rationale) > 2000:
            raise ValueError(f"review {review_id} requires a bounded rationale")
        if not isinstance(quotes, list):
            raise ValueError(f"review {review_id} has invalid evidence quotes")
        quote_values = cast(list[Any], quotes)
        if len(quote_values) > 10 or any(
            not isinstance(quote, str) or len(quote) > 500
            for quote in quote_values
        ):
            raise ValueError(f"review {review_id} has invalid evidence quotes")
        cases[review_id] = item
    packet_languages = {str(item["language"]) for item in cases.values()}
    if not packet_languages.issubset(set(fluent_languages)):
        raise ValueError(f"reviewer {expected_slot} must declare fluency for every packet language")
    return reviewer_id.strip(), reviewer_role.strip(), fluent_languages, cases


def adjudicate_reviews(
    reviewer_a_path: Path,
    reviewer_b_path: Path,
    private_map_path: Path,
    *,
    adjudications_path: Path | None = None,
) -> dict[str, Any]:
    """Validate two independent submissions and require explicit conflict resolution."""
    packet_a, _ = _read_json(reviewer_a_path)
    packet_b, _ = _read_json(reviewer_b_path)
    private_map, _ = _read_json(private_map_path)
    reviewer_a, role_a, languages_a, cases_a = _validate_packet(packet_a, "A")
    reviewer_b, role_b, languages_b, cases_b = _validate_packet(packet_b, "B")
    if reviewer_a.casefold() == reviewer_b.casefold():
        raise ValueError("reviewers A and B must have distinct reviewer IDs")
    if packet_a["corpus_sha256"] != packet_b["corpus_sha256"]:
        raise ValueError("review packets refer to different source corpora")
    if packet_a["dataset_id"] != packet_b["dataset_id"] or packet_a["dataset_version"] != packet_b["dataset_version"]:
        raise ValueError("review packets refer to different dataset versions")
    if set(cases_a) != set(cases_b):
        raise ValueError("review packets contain different case IDs")

    mapping_value = private_map.get("review_id_to_original_id")
    if (
        private_map.get("schema_version") != _PROTOCOL_VERSION
        or private_map.get("corpus_sha256") != packet_a["corpus_sha256"]
        or not isinstance(mapping_value, dict)
    ):
        raise ValueError("private ID mapping does not match the reviewed corpus")
    mapping = cast(dict[str, Any], mapping_value)
    mapping_values = list(mapping.values())
    if (
        set(mapping) != set(cases_a)
        or any(not isinstance(value, str) or not value for value in mapping_values)
        or len(set(cast(list[str], mapping_values))) != len(mapping)
    ):
        raise ValueError("private ID mapping does not match the reviewed corpus")

    disagreements = {
        review_id
        for review_id in cases_a
        if cases_a[review_id]["review"]["label"] != cases_b[review_id]["review"]["label"]
    }
    adjudicator_id: str | None = None
    adjudications: dict[str, dict[str, Any]] = {}
    if adjudications_path is not None:
        adjudication_doc, _ = _read_json(adjudications_path)
        adjudicator_id_value = adjudication_doc.get("adjudicator_id")
        adjudication_cases_value = adjudication_doc.get("cases")
        if (
            set(adjudication_doc) != {"adjudicator_id", "cases"}
            or not isinstance(adjudicator_id_value, str)
            or not adjudicator_id_value.strip()
            or adjudicator_id_value.casefold() in {reviewer_a.casefold(), reviewer_b.casefold()}
            or not isinstance(adjudication_cases_value, dict)
        ):
            raise ValueError("adjudication must identify a distinct adjudicator and resolve every disagreement exactly")
        adjudication_cases = cast(dict[str, Any], adjudication_cases_value)
        if set(adjudication_cases) != disagreements:
            raise ValueError("adjudication must identify a distinct adjudicator and resolve every disagreement exactly")
        adjudicator_id = adjudicator_id_value.strip()
        for review_id, item_value in adjudication_cases.items():
            if not isinstance(item_value, dict):
                raise ValueError(f"adjudication {review_id} has an invalid schema")
            item = cast(dict[str, Any], item_value)
            if set(item) != {"label", "rationale", "evidence_quotes"}:
                raise ValueError(f"adjudication {review_id} has an invalid schema")
            if not isinstance(item.get("label"), str) or item.get("label") not in LABELS:
                raise ValueError(f"adjudication {review_id} has an invalid label")
            rationale = item.get("rationale")
            quotes = item.get("evidence_quotes")
            if not isinstance(rationale, str) or not rationale.strip() or len(rationale) > 2000:
                raise ValueError(f"adjudication {review_id} requires a bounded rationale")
            if not isinstance(quotes, list):
                raise ValueError(f"adjudication {review_id} has invalid evidence quotes")
            quote_values = cast(list[Any], quotes)
            if len(quote_values) > 10 or any(
                not isinstance(quote, str) or len(quote) > 500
                for quote in quote_values
            ):
                raise ValueError(f"adjudication {review_id} has invalid evidence quotes")
            adjudications[review_id] = item
    elif disagreements:
        raise ValueError(
            "reviewer disagreement requires an adjudication file for: "
            + ", ".join(sorted(disagreements))
        )

    output_cases: list[dict[str, Any]] = []
    for review_id in sorted(cases_a):
        case_a = cases_a[review_id]
        case_b = cases_b[review_id]
        if any(
            case_a[key] != case_b[key]
            for key in ("language", "category", "premise", "hypothesis")
        ):
            raise ValueError(f"review content mismatch for {review_id}")
        review_a = cast(dict[str, Any], case_a["review"])
        review_b = cast(dict[str, Any], case_b["review"])
        adjudication = adjudications.get(review_id)
        final_label = (
            adjudication["label"]
            if adjudication is not None
            else review_a["label"]
        )
        output_cases.append({
            "id": mapping[review_id],
            "language": case_a["language"],
            "category": case_a["category"],
            "premise": case_a["premise"],
            "hypothesis": case_a["hypothesis"],
            "gold_label": final_label,
            "review_evidence": {
                "reviewer_a": {"reviewer_id": reviewer_a, **review_a},
                "reviewer_b": {"reviewer_id": reviewer_b, **review_b},
                "adjudication": (
                    {"adjudicator_id": adjudicator_id, **adjudication}
                    if adjudication is not None
                    else None
                ),
            },
        })

    return {
        "dataset_id": packet_a["dataset_id"],
        "version": f"{packet_a['dataset_version']}-review-submissions",
        "status": "review_submissions",
        "review_status": "two_reviewer_adjudication_recorded",
        "review_protocol_version": _PROTOCOL_VERSION,
        "source_corpus_sha256": packet_a["corpus_sha256"],
        "reviewers": [
            {"reviewer_id": reviewer_a, "reviewer_role": role_a, "fluent_languages": list(languages_a)},
            {"reviewer_id": reviewer_b, "reviewer_role": role_b, "fluent_languages": list(languages_b)},
        ],
        "adjudicator": adjudicator_id,
        "disagreement_count": len(disagreements),
        "cases": output_cases,
        "release_eligible": False,
        "release_note": (
            "Custodian must independently verify reviewer identity, language competence, "
            "review independence, corpus provenance, and holdout policy. This artifact "
            "does not establish calibration or release eligibility."
        ),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    export = subparsers.add_parser("export", help="Create blind reviewer A/B packets")
    export.add_argument("--corpus", type=Path, required=True)
    export.add_argument("--output-dir", type=Path, required=True)
    export.add_argument("--seed", type=int, default=20261130)
    adjudicate = subparsers.add_parser("adjudicate", help="Validate two reviewer submissions")
    adjudicate.add_argument("--reviewer-a", type=Path, required=True)
    adjudicate.add_argument("--reviewer-b", type=Path, required=True)
    adjudicate.add_argument("--private-map", type=Path, required=True)
    adjudicate.add_argument("--adjudications", type=Path)
    adjudicate.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)

    if args.command == "export":
        report = export_review_packets(args.corpus, args.output_dir, seed=args.seed)
    else:
        report = adjudicate_reviews(
            args.reviewer_a,
            args.reviewer_b,
            args.private_map,
            adjudications_path=args.adjudications,
        )
        _write_json_exclusive(args.output, report)
        report = {
            "output": str(args.output),
            "case_count": len(report["cases"]),
            "disagreement_count": report["disagreement_count"],
            "review_status": report["review_status"],
            "release_eligible": False,
        }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

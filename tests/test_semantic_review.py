from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from d2d.core.semantic_review import adjudicate_reviews, export_review_packets

CORPUS_PATH = (
    Path(__file__).parent
    / "fixtures"
    / "semantic_verification"
    / "v1.json"
)


def _small_corpus(path: Path) -> None:
    path.write_text(
        json.dumps(
            {
                "dataset_id": "private-review-fixture",
                "version": "0.1.0",
                "status": "development_fixture",
                "cases": [
                    {
                        "id": "en-sup-001",
                        "language": "en",
                        "category": "negation",
                        "split": "test",
                        "premise": "The shipment was not delivered.",
                        "hypothesis": "The shipment was not delivered.",
                        "gold_label": "supported",
                    },
                    {
                        "id": "en-con-001",
                        "language": "en",
                        "category": "negation",
                        "split": "test",
                        "premise": "The shipment was not delivered.",
                        "hypothesis": "The shipment was delivered.",
                        "gold_label": "contradicted",
                    },
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


def _complete_packet(path: Path, reviewer_id: str, labels: dict[str, str]) -> None:
    packet = json.loads(path.read_text(encoding="utf-8"))
    packet["reviewer_id"] = reviewer_id
    packet["reviewer_role"] = "fluent bilingual evidence reviewer"
    packet["fluent_languages"] = ["en", "fa"]
    for case in packet["cases"]:
        case["review"]["label"] = labels[case["review_id"]]
        case["review"]["confidence"] = "high"
        case["review"]["rationale"] = "The hypothesis is evaluated against the supplied premise."
        case["review"]["evidence_quotes"] = [case["premise"]]
    path.write_text(json.dumps(packet, ensure_ascii=False, indent=2), encoding="utf-8")


def _export(tmp_path: Path) -> tuple[Path, Path, Path]:
    corpus = tmp_path / "source.json"
    _small_corpus(corpus)
    output = tmp_path / "packets"
    report = export_review_packets(corpus, output, seed=7)
    return Path(str(report["reviewer_a"])), Path(str(report["reviewer_b"])), Path(str(report["private_map"]))


def test_export_packets_hide_source_ids_labels_and_splits(tmp_path: Path) -> None:
    output = tmp_path / "packets"
    report = export_review_packets(CORPUS_PATH, output, seed=42)
    packet_a = json.loads(Path(str(report["reviewer_a"])).read_text(encoding="utf-8"))
    packet_b = json.loads(Path(str(report["reviewer_b"])).read_text(encoding="utf-8"))
    serialized = json.dumps([packet_a, packet_b], ensure_ascii=False)

    assert packet_a["reviewer_slot"] == "A"
    assert packet_b["reviewer_slot"] == "B"
    assert packet_a["reviewer_id"] == packet_b["reviewer_id"] == ""
    assert len(packet_a["cases"]) == 26
    assert {case["review_id"] for case in packet_a["cases"]} == {
        case["review_id"] for case in packet_b["cases"]
    }
    assert all(case["review_id"].startswith("case-") for case in packet_a["cases"])
    assert "gold_label" not in serialized
    assert '"split"' not in serialized
    assert "en-sup-001" not in serialized
    assert "en-con-001" not in serialized
    assert report["release_eligible"] is False

    private_map = json.loads(Path(str(report["private_map"])).read_text(encoding="utf-8"))
    assert set(private_map["review_id_to_original_id"].values()) >= {
        "en-sup-001", "en-con-001"
    }
    if os.name == "posix":
        assert Path(str(report["private_map"])).stat().st_mode & 0o777 == 0o600


def test_export_refuses_to_overwrite_an_existing_directory(tmp_path: Path) -> None:
    output = tmp_path / "packets"
    output.mkdir()
    with pytest.raises(FileExistsError):
        export_review_packets(CORPUS_PATH, output, seed=42)


def test_adjudication_requires_resolution_for_disagreements(tmp_path: Path) -> None:
    reviewer_a, reviewer_b, private_map = _export(tmp_path)
    packet_a = json.loads(reviewer_a.read_text(encoding="utf-8"))
    ids = [case["review_id"] for case in packet_a["cases"]]
    _complete_packet(reviewer_a, "reviewer-a", {ids[0]: "supported", ids[1]: "contradicted"})
    _complete_packet(reviewer_b, "reviewer-b", {ids[0]: "supported", ids[1]: "unknown"})

    with pytest.raises(ValueError, match="requires an adjudication file"):
        adjudicate_reviews(reviewer_a, reviewer_b, private_map)


def test_adjudication_records_conflicts_without_claiming_release_eligibility(
    tmp_path: Path,
) -> None:
    reviewer_a, reviewer_b, private_map = _export(tmp_path)
    private = json.loads(private_map.read_text(encoding="utf-8"))
    reverse_map = {
        original: review_id
        for review_id, original in private["review_id_to_original_id"].items()
    }
    first = reverse_map["en-sup-001"]
    second = reverse_map["en-con-001"]
    _complete_packet(reviewer_a, "reviewer-a", {first: "supported", second: "contradicted"})
    _complete_packet(reviewer_b, "reviewer-b", {first: "supported", second: "unknown"})

    adjudications = tmp_path / "adjudications.json"
    adjudications.write_text(
        json.dumps(
            {
                "adjudicator_id": "review-lead",
                "cases": {
                    second: {
                        "label": "unknown",
                        "rationale": "The supplied premise does not establish delivery.",
                        "evidence_quotes": ["The shipment was not delivered."],
                    }
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    result = adjudicate_reviews(
        reviewer_a,
        reviewer_b,
        private_map,
        adjudications_path=adjudications,
    )

    assert result["review_status"] == "two_reviewer_adjudication_recorded"
    assert [item["reviewer_id"] for item in result["reviewers"]] == ["reviewer-a", "reviewer-b"]
    assert all(item["reviewer_role"] for item in result["reviewers"])
    assert all(set(item["fluent_languages"]) == {"en", "fa"} for item in result["reviewers"])
    assert result["adjudicator"] == "review-lead"
    assert result["disagreement_count"] == 1
    assert result["release_eligible"] is False
    assert {case["id"]: case["gold_label"] for case in result["cases"]} == {
        "en-sup-001": "supported",
        "en-con-001": "unknown",
    }


def test_adjudication_rejects_duplicate_reviewer_identity(tmp_path: Path) -> None:
    reviewer_a, reviewer_b, private_map = _export(tmp_path)
    packet_a = json.loads(reviewer_a.read_text(encoding="utf-8"))
    labels = {case["review_id"]: "supported" for case in packet_a["cases"]}
    _complete_packet(reviewer_a, "same-reviewer", labels)
    _complete_packet(reviewer_b, "SAME-REVIEWER", labels)

    with pytest.raises(ValueError, match="distinct reviewer IDs"):
        adjudicate_reviews(reviewer_a, reviewer_b, private_map)


def test_adjudication_rejects_prediction_fields(
    tmp_path: Path,
) -> None:
    reviewer_a, reviewer_b, private_map = _export(tmp_path)
    packet_a = json.loads(reviewer_a.read_text(encoding="utf-8"))
    labels = {case["review_id"]: "supported" for case in packet_a["cases"]}
    _complete_packet(reviewer_a, "reviewer-a", labels)
    _complete_packet(reviewer_b, "reviewer-b", labels)

    packet_b = json.loads(reviewer_b.read_text(encoding="utf-8"))
    packet_b["cases"][0]["prediction"] = {"label": "supported", "confidence": 0.99}
    reviewer_b.write_text(json.dumps(packet_b), encoding="utf-8")
    with pytest.raises(ValueError, match="unsupported or identifying fields"):
        adjudicate_reviews(reviewer_a, reviewer_b, private_map)


def test_adjudication_rejects_a_mapping_for_another_corpus(tmp_path: Path) -> None:
    reviewer_a, reviewer_b, private_map = _export(tmp_path)
    packet_a = json.loads(reviewer_a.read_text(encoding="utf-8"))
    labels = {case["review_id"]: "supported" for case in packet_a["cases"]}
    _complete_packet(reviewer_a, "reviewer-a", labels)
    _complete_packet(reviewer_b, "reviewer-b", labels)

    mapping = json.loads(private_map.read_text(encoding="utf-8"))
    mapping["corpus_sha256"] = "0" * 64
    private_map.write_text(json.dumps(mapping), encoding="utf-8")
    with pytest.raises(ValueError, match="private ID mapping"):
        adjudicate_reviews(reviewer_a, reviewer_b, private_map)



def test_adjudication_rejects_missing_rationale(tmp_path: Path) -> None:
    reviewer_a, reviewer_b, private_map = _export(tmp_path)
    packet_a = json.loads(reviewer_a.read_text(encoding="utf-8"))
    labels = {case["review_id"]: "supported" for case in packet_a["cases"]}
    _complete_packet(reviewer_a, "reviewer-a", labels)
    _complete_packet(reviewer_b, "reviewer-b", labels)

    packet_b = json.loads(reviewer_b.read_text(encoding="utf-8"))
    packet_b["cases"][0]["review"]["rationale"] = " "
    reviewer_b.write_text(json.dumps(packet_b), encoding="utf-8")
    with pytest.raises(ValueError, match="requires a bounded rationale"):
        adjudicate_reviews(reviewer_a, reviewer_b, private_map)


def test_adjudication_requires_declared_fluency_for_every_packet_language(
    tmp_path: Path,
) -> None:
    reviewer_a, reviewer_b, private_map = _export(tmp_path)
    packet_a = json.loads(reviewer_a.read_text(encoding="utf-8"))
    labels = {case["review_id"]: "supported" for case in packet_a["cases"]}
    _complete_packet(reviewer_a, "reviewer-a", labels)
    _complete_packet(reviewer_b, "reviewer-b", labels)

    packet_b = json.loads(reviewer_b.read_text(encoding="utf-8"))
    packet_b["fluent_languages"] = ["fa"]
    reviewer_b.write_text(json.dumps(packet_b), encoding="utf-8")
    with pytest.raises(ValueError, match="declare fluency for every packet language"):
        adjudicate_reviews(reviewer_a, reviewer_b, private_map)


def test_adjudication_requires_reviewer_role_attestation(tmp_path: Path) -> None:
    reviewer_a, reviewer_b, private_map = _export(tmp_path)
    packet_a = json.loads(reviewer_a.read_text(encoding="utf-8"))
    labels = {case["review_id"]: "supported" for case in packet_a["cases"]}
    _complete_packet(reviewer_a, "reviewer-a", labels)
    _complete_packet(reviewer_b, "reviewer-b", labels)

    packet_b = json.loads(reviewer_b.read_text(encoding="utf-8"))
    packet_b["reviewer_role"] = ""
    reviewer_b.write_text(json.dumps(packet_b), encoding="utf-8")
    with pytest.raises(ValueError, match="reviewer_role"):
        adjudicate_reviews(reviewer_a, reviewer_b, private_map)

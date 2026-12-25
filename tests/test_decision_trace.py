import sqlite3
from pathlib import Path

import pytest
from pydantic import ValidationError

from d2d.core.contracts import (
    ClaimKind,
    Confidence,
    Decision,
    DecisionClaim,
    DecisionTrace,
    Evidence,
)
from d2d.core.decision_trace import (
    create_decision_trace,
    metric_result_claim_id,
    parse_metric_result_claim_id,
    verify_decision_trace,
)
from d2d.core.evidence import create_execution_evidence
from d2d.core.evidence_store import SQLiteEvidenceStore
from d2d.core.sql_executor import QueryResult


def make_evidence(value: int = 7) -> Evidence:
    return create_execution_evidence(
        sql=f"SELECT {value} AS value",
        dialect="duckdb",
        result=QueryResult(
            columns=("value",),
            rows=((value,),),
            captured_rows=1,
            output_bytes=20,
            truncated=False,
        ),
        source_id="warehouse",
        schema_fingerprint="a" * 64,
        execution_ms=1.0,
        data_version="snapshot-42",
    )


def build_trace(store: SQLiteEvidenceStore) -> tuple[Evidence, DecisionTrace]:
    evidence = make_evidence()
    store.append(evidence)
    decision = Decision(
        action="Review replenishment",
        rationale="Observed stock is below the configured threshold.",
        evidence_ids=(evidence.evidence_id,),
        confidence=Confidence.MEDIUM,
    )
    claim = DecisionClaim(
        claim_id="claim-stock",
        statement="Observed stock is below the configured threshold.",
        evidence_ids=(evidence.evidence_id,),
    )
    trace = create_decision_trace(
        question="Which items need replenishment review?",
        decision=decision,
        claims=(claim,),
        planner_version="planner-1.2.0",
        policy_version="inventory-policy-3",
        evidence_store=store,
    )
    return evidence, trace


def test_trace_links_claim_decision_query_and_source(tmp_path: Path):
    store = SQLiteEvidenceStore(tmp_path / "evidence.sqlite")
    evidence, trace = build_trace(store)

    assert trace.evidence[0].evidence_id == evidence.evidence_id
    assert trace.evidence[0].query_sha256 == evidence.query_sha256
    assert trace.evidence[0].source_id == "warehouse"
    report = verify_decision_trace(
        trace,
        evidence_store=store,
        expected_schema_fingerprints={"warehouse": "a" * 64},
    )
    assert report.valid
    assert report.evidence_checked == 1


def test_trace_binds_metric_result_reference_and_typed_query_plan_digest(tmp_path: Path):
    store = SQLiteEvidenceStore(tmp_path / "evidence.sqlite")
    evidence = create_execution_evidence(
        sql="SELECT 7 AS value",
        dialect="duckdb",
        result=QueryResult(
            columns=("value",),
            rows=((7,),),
            captured_rows=1,
            output_bytes=20,
            truncated=False,
        ),
        source_id="warehouse",
        schema_fingerprint="a" * 64,
        query_plan_sha256="b" * 64,
        execution_ms=1.0,
    )
    store.append(evidence)
    decision = Decision(
        action="Review replenishment",
        rationale="The versioned metric result supports the review.",
        evidence_ids=(evidence.evidence_id,),
        confidence=Confidence.MEDIUM,
    )
    claim = DecisionClaim(
        claim_id=metric_result_claim_id("inventory.stock-level", "1.2.0", "c" * 64),
        statement="The approved stock metric is below threshold.",
        evidence_ids=(evidence.evidence_id,),
    )
    trace = create_decision_trace(
        question="Which items need replenishment review?",
        decision=decision,
        claims=(claim,),
        planner_version="planner-1.2.0",
        policy_version="inventory-policy-3",
        evidence_store=store,
    )
    assert evidence.query_plan_sha256 == "b" * 64
    assert trace.evidence[0].query_sha256 == evidence.query_sha256
    metric_reference = parse_metric_result_claim_id(trace.claims[0].claim_id)
    assert metric_reference is not None
    assert metric_reference.metric_id == "inventory.stock-level"
    assert metric_reference.metric_version == "1.2.0"
    assert metric_reference.result_sha256 == "c" * 64
    assert verify_decision_trace(trace, evidence_store=store).valid
    changed_binding = trace.evidence[0].model_copy(update={"query_sha256": "d" * 64})
    changed_claim = trace.claims[0].model_copy(update={
        "claim_id": metric_result_claim_id("inventory.stock-level", "1.2.0", "e" * 64)
    })
    changed = trace.model_copy(update={
        "evidence": (changed_binding,),
        "claims": (changed_claim,),
    })
    assert verify_decision_trace(changed, evidence_store=store).error == "decision trace digest mismatch"


def test_legacy_trace_serialization_omits_absent_metric_and_query_plan_refs(tmp_path: Path):
    store = SQLiteEvidenceStore(tmp_path / "evidence.sqlite")
    _, trace = build_trace(store)
    payload = trace.model_dump(mode="json")
    assert "query_plan_sha256" not in payload["evidence"][0]
    assert "metric_id" not in payload["claims"][0]
    assert "metric_version" not in payload["claims"][0]
    assert "metric_result_sha256" not in payload["claims"][0]
    reloaded = DecisionTrace.model_validate(payload)
    assert verify_decision_trace(reloaded, evidence_store=store).valid


def test_metric_result_claim_id_round_trips_and_rejects_malformed_values():
    claim_id = metric_result_claim_id("inventory.stock-level", "1.2.0", "c" * 64)
    parsed = parse_metric_result_claim_id(claim_id)
    assert parsed is not None
    assert parsed.metric_id == "inventory.stock-level"
    assert parsed.metric_version == "1.2.0"
    assert parsed.result_sha256 == "c" * 64
    assert parse_metric_result_claim_id("ordinary-claim") is None
    with pytest.raises(ValueError, match="malformed"):
        parse_metric_result_claim_id("metric-result:not-base64!")


def test_trace_rejects_claim_without_evidence_binding(tmp_path: Path):
    store = SQLiteEvidenceStore(tmp_path / "evidence.sqlite")
    evidence = make_evidence()
    store.append(evidence)
    decision = Decision(
        action="Review stock",
        rationale="Evidence exists.",
        evidence_ids=(evidence.evidence_id,),
        confidence=Confidence.LOW,
    )
    claim = DecisionClaim(
        claim_id="unsupported",
        statement="A second unsupported claim.",
        evidence_ids=("missing-evidence",),
    )
    with pytest.raises(ValidationError, match="absent from trace"):
        create_decision_trace(
            question="What should we do?",
            decision=decision,
            claims=(claim,),
            planner_version="planner-1",
            policy_version="policy-1",
            evidence_store=store,
        )


def test_trace_rejects_empty_claim_evidence():
    with pytest.raises(ValidationError, match="every non-assumption claim"):
        DecisionClaim(
            claim_id="claim-1",
            statement="An unsupported statement.",
            evidence_ids=(),
        )


def test_assumptions_are_explicit_and_do_not_claim_evidence(tmp_path: Path):
    store = SQLiteEvidenceStore(tmp_path / "evidence.sqlite")
    evidence = make_evidence()
    store.append(evidence)
    decision = Decision(
        action="Review replenishment",
        rationale="The evidence supports review, subject to declared assumptions.",
        evidence_ids=(evidence.evidence_id,),
        confidence=Confidence.MEDIUM,
        constraints=("Do not mutate the source system.",),
    )
    supported = DecisionClaim(
        claim_id="claim-evidence",
        statement="The observed stock level is below threshold.",
        evidence_ids=(evidence.evidence_id,),
    )
    assumption = DecisionClaim(
        claim_id="assumption-lead-time",
        statement="Supplier lead time remains within the declared planning window.",
        evidence_ids=(),
        kind=ClaimKind.ASSUMPTION,
    )
    trace = create_decision_trace(
        question="Which items need replenishment review?",
        decision=decision,
        claims=(supported, assumption),
        planner_version="planner-1.2.0",
        policy_version="inventory-policy-3",
        evidence_store=store,
    )
    assert trace.claims[1].kind is ClaimKind.ASSUMPTION
    assert trace.claims[1].evidence_ids == ()
    assert trace.decision.constraints == ("Do not mutate the source system.",)
    assert verify_decision_trace(trace, evidence_store=store).valid


def test_assumption_claim_cannot_be_misrepresented_as_evidence_backed():
    with pytest.raises(ValidationError, match="assumption claims must not"):
        DecisionClaim(
            claim_id="assumption-1",
            statement="This is an assumption.",
            evidence_ids=("evidence-1",),
            kind=ClaimKind.ASSUMPTION,
        )


def test_verifier_detects_trace_mutation(tmp_path: Path):
    store = SQLiteEvidenceStore(tmp_path / "evidence.sqlite")
    _, trace = build_trace(store)
    altered = trace.model_copy(update={"question": "A different question"})
    report = verify_decision_trace(altered, evidence_store=store)
    assert not report.valid
    assert report.error == "decision trace digest mismatch"


def test_verifier_detects_stale_schema(tmp_path: Path):
    store = SQLiteEvidenceStore(tmp_path / "evidence.sqlite")
    _, trace = build_trace(store)
    report = verify_decision_trace(
        trace,
        evidence_store=store,
        expected_schema_fingerprints={"warehouse": "b" * 64},
    )
    assert not report.valid
    assert report.error == "stale or unknown schema: warehouse"


def test_trace_creation_fails_when_journal_is_invalid(tmp_path: Path):
    store = SQLiteEvidenceStore(tmp_path / "evidence.sqlite")
    _, trace = build_trace(store)
    with sqlite3.connect(store.path) as connection:
        connection.execute("DROP TRIGGER evidence_no_update")
        connection.execute("UPDATE evidence_journal SET record_sha256 = 'bad'")
        connection.commit()
    with pytest.raises(ValueError, match="journal verification failed"):
        create_decision_trace(
            question=trace.question,
            decision=trace.decision,
            claims=trace.claims,
            planner_version="planner-1",
            policy_version="policy-1",
            evidence_store=store,
        )


def test_verifier_detects_changed_planner_and_policy_versions(tmp_path: Path):
    store = SQLiteEvidenceStore(tmp_path / "evidence.sqlite")
    _, trace = build_trace(store)

    planner_report = verify_decision_trace(
        trace, evidence_store=store, expected_planner_version="planner-2.0.0"
    )
    policy_report = verify_decision_trace(
        trace, evidence_store=store, expected_policy_version="inventory-policy-4"
    )
    assert not planner_report.valid
    assert planner_report.error == "planner version mismatch"
    assert not policy_report.valid
    assert policy_report.error == "policy version mismatch"

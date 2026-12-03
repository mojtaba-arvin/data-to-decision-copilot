from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from d2d.core.contracts import (
    Alternative,
    ClaimKind,
    Confidence,
    Decision,
    DecisionClaim,
    Evidence,
)
from d2d.core.decision_contracts import (
    DecisionPlan,
    DecisionPolicy,
    PlannerIdentity,
    PlannerRequest,
    PolicyReport,
)
from d2d.core.decision_trace_store import SQLiteDecisionTraceStore
from d2d.core.evidence import create_execution_evidence
from d2d.core.evidence_store import SQLiteEvidenceStore
from d2d.core.model_contracts import StructuredGenerationRequest
from d2d.core.ollama_provider import OllamaStructuredPlanProvider
from d2d.core.query_contracts import QueryPlan
from d2d.core.runtime import (
    DecisionRuntime,
    DeterministicPlanner,
    DeterministicPolicyEngine,
    PolicyViolation,
)
from d2d.core.sql_executor import QueryResult
from d2d.testing.conformance import (
    assert_planner_provider_conforms,
    assert_policy_engine_conforms,
    assert_structured_plan_provider_conforms,
)


def make_evidence() -> Evidence:
    result = QueryResult(
        columns=("value",),
        rows=((1,),),
        captured_rows=1,
        output_bytes=8,
        truncated=False,
    )
    return create_execution_evidence(
        sql="SELECT 1 AS value",
        dialect="duckdb",
        result=result,
        source_id="planner-policy-conformance",
        schema_fingerprint="a" * 64,
        execution_ms=1.0,
    )


def make_plan(evidence: Evidence) -> DecisionPlan:
    decision = Decision(
        action="Review the observed value",
        rationale="Use the persisted evidence for a manual review.",
        evidence_ids=(evidence.evidence_id,),
        confidence=Confidence.MEDIUM,
        alternatives=(
            Alternative(
                action="Keep the current approach",
                trade_off="Could miss a change in the observed value.",
            ),
        ),
        reversal_conditions=("Reconsider after the next verified observation.",),
    )
    claims = (
        DecisionClaim(
            claim_id="value-claim",
            statement="The query returned a value of 1.",
            evidence_ids=(evidence.evidence_id,),
            kind=ClaimKind.FACT,
        ),
    )
    return DecisionPlan(decision=decision, claims=claims)


@dataclass(frozen=True)
class FixedPlanner:
    identity: PlannerIdentity
    template: DecisionPlan

    def plan(self, request: PlannerRequest) -> DecisionPlan:
        available = {item.evidence_id for item in request.evidence}
        if not set(self.template.decision.evidence_ids).issubset(available):
            raise ValueError("proposal references evidence outside the request")
        return self.template


@dataclass(frozen=True)
class DenyPolicyEngine:
    identity: DecisionPolicy

    def evaluate(
        self, plan: DecisionPlan, *, evidence: tuple[Evidence, ...]
    ) -> PolicyReport:
        return PolicyReport(
            allowed=False,
            policy_reference=self.identity.reference,
            violations=("explicit test policy denial",),
        )


def test_deterministic_planner_and_policy_engine_pass_public_conformance() -> None:
    evidence = make_evidence()
    plan = make_plan(evidence)
    request = PlannerRequest(question="What value was returned?", evidence=(evidence,))
    planner = DeterministicPlanner(plan)
    policy = DeterministicPolicyEngine(DecisionPolicy(policy_id="conformance", version="1"))

    planner_report = assert_planner_provider_conforms(planner, request=request)
    policy_report = assert_policy_engine_conforms(
        policy, plan=plan, evidence=(evidence,), expected_allowed=True
    )

    assert "decision-evidence-boundary" in planner_report.checks
    assert "policy-reference" in policy_report.checks


def test_custom_planner_and_policy_are_injected_without_runtime_rewrite(tmp_path: Path) -> None:
    evidence = make_evidence()
    evidence_store = SQLiteEvidenceStore(tmp_path / "evidence.sqlite")
    evidence_store.append(evidence)
    trace_store = SQLiteDecisionTraceStore(tmp_path / "traces.sqlite")
    plan = make_plan(evidence)
    planner = FixedPlanner(
        identity=PlannerIdentity(
            planner_id="third-party-test-planner",
            version="1",
            artifact_sha256="b" * 64,
        ),
        template=plan,
    )
    policy = DecisionPolicy(policy_id="third-party-test-policy", version="1")
    policy_engine = DeterministicPolicyEngine(policy)
    runtime = DecisionRuntime(
        evidence_store=evidence_store,
        trace_store=trace_store,
        policy_engine=policy_engine,
    )

    result = runtime.run(
        question="What value was returned?",
        evidence_ids=(evidence.evidence_id,),
        planner=planner,
    )

    assert result.policy_report.allowed
    assert result.trace.planner_version == planner.identity.reference
    assert result.trace.policy_version == policy.reference
    assert trace_store.get(result.trace.trace_id) == result.trace


def test_policy_denial_is_fail_closed_and_does_not_persist_trace(tmp_path: Path) -> None:
    evidence = make_evidence()
    evidence_store = SQLiteEvidenceStore(tmp_path / "evidence.sqlite")
    evidence_store.append(evidence)
    trace_store = SQLiteDecisionTraceStore(tmp_path / "traces.sqlite")
    plan = make_plan(evidence)
    planner = FixedPlanner(
        identity=PlannerIdentity(
            planner_id="third-party-test-planner",
            version="1",
            artifact_sha256="c" * 64,
        ),
        template=plan,
    )
    policy_engine = DenyPolicyEngine(DecisionPolicy(policy_id="deny-policy", version="1"))
    runtime = DecisionRuntime(
        evidence_store=evidence_store,
        trace_store=trace_store,
        policy_engine=policy_engine,
    )

    with pytest.raises(PolicyViolation, match="decision rejected by policy"):
        runtime.run(
            question="What value was returned?",
            evidence_ids=(evidence.evidence_id,),
            planner=planner,
        )

    verification = trace_store.verify(evidence_store=evidence_store)
    assert verification.valid
    assert verification.records_checked == 0


def test_ollama_structured_provider_passes_protocol_without_network(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plan = QueryPlan(
        schema_name="main",
        table_name="sales",
        schema_fingerprint="d" * 64,
        columns=("amount",),
        limit=1,
    )
    request = StructuredGenerationRequest(
        system_prompt="Return a QueryPlan JSON object.",
        user_prompt="Show one sales amount.",
        response_schema=QueryPlan.model_json_schema(),
        max_output_bytes=4096,
    )

    class FakeResponse:
        def __enter__(self) -> FakeResponse:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def read(self, limit: int) -> bytes:
            assert limit > 0
            return json.dumps(
                {"response": plan.model_dump_json(), "done": True}
            ).encode("utf-8")

    def fake_urlopen(http_request: Any, *, timeout: float) -> FakeResponse:
        assert http_request.full_url.endswith("/api/generate")
        assert timeout > 0
        return FakeResponse()

    monkeypatch.setattr("d2d.core.ollama_provider.urlopen", fake_urlopen)
    provider = OllamaStructuredPlanProvider(model="qwen3:8b")
    report = assert_structured_plan_provider_conforms(provider, request=request)

    assert "query-plan-schema" in report.checks

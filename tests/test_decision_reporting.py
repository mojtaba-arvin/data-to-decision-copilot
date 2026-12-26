import csv
import io
import json
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from pydantic import ValidationError

from d2d import DecisionReport as PublicDecisionReport
from d2d import export_report_json as public_export_report_json
from d2d.core.contracts import Confidence
from d2d.core.decision_reporting import (
    DecisionReport,
    ReportAssumption,
    ReportClaimReference,
    ReportDecisionTraceReference,
    ReportEvidenceReference,
    ReportExportLimitError,
    ReportExportPolicy,
    ReportLimitation,
    ReportMetric,
    ReportScenarioComparisonReference,
    ReportScenarioContext,
    ReportScenarioDelta,
    ReportSummary,
    build_decision_report,
    decision_report_digest,
    export_report_csv,
    export_report_json,
    sanitize_report_text,
    write_report_csv,
)


def _report():
    evidence = ReportEvidenceReference(
        evidence_id="evidence.sales",
        query_sha256="f" * 64,
        result_sha256="1" * 64,
        source_id="source.sales",
        schema_fingerprint="c" * 64,
        dataset_fingerprint="d" * 64,
    )
    metric = ReportMetric(
        metric_id="sales.revenue",
        metric_version="1.0.0",
        metric_definition_sha256="2" * 64,
        label="Revenue",
        value=Decimal("125.50"),
        unit="USD",
        currency="USD",
        dimensions=(),
        metric_result_sha256="3" * 64,
        metric_result_fingerprint="4" * 64,
        dataset_fingerprint="d" * 64,
        schema_fingerprint="c" * 64,
        semantic_fingerprint="5" * 64,
        source_id="source.sales",
        evidence_id="evidence.sales",
        evidence_query_sha256="f" * 64,
        evidence_result_sha256="1" * 64,
    )
    summary = ReportSummary(
        overview="Revenue increased in the evaluated period.",
        assumption_state="declared",
        assumptions=(
            ReportAssumption(
                assumption_id="sales-period",
                statement="The synthetic period is representative for this contract fixture.",
                confidence=Confidence.MEDIUM,
                re_evaluation_condition="Re-evaluate when the period definition changes.",
                classification="public",
            ),
        ),
        limitation_state="declared",
        limitations=(
            ReportLimitation(
                limitation_id="sample-size",
                statement="Synthetic fixture; not a customer benchmark.",
                severity="warning",
            ),
        ),
    )
    return build_decision_report(
        report_id="sales-report",
        version="1.0.0",
        title="Sales decision report for person@example.com at /Users/alice/private.csv",
        generated_at=datetime(2026, 12, 26, tzinfo=UTC),
        summary=summary,
        metrics=(metric,),
        evidence=(evidence,),
        decision_trace_state="not_applicable",
    )


def test_report_digest_and_json_export_are_deterministic():
    report = _report()

    first = export_report_json(report)
    second = export_report_json(report)

    assert first == second
    assert PublicDecisionReport is DecisionReport
    assert public_export_report_json(report) == first
    payload = json.loads(first)
    assert payload["format"] == {"name": "d2d-decision-report-json", "version": 1}
    assert payload["report"]["report_sha256"] == decision_report_digest(report)
    assert payload["report"]["title"] == (
        "Sales decision report for [REDACTED_CONTACT] at [REDACTED_PATH]"
    )
    assert payload["summary"]["assumptions"][0]["statement"] == (
        "The synthetic period is representative for this contract fixture."
    )
    assert payload["summary"]["limitations"][0]["statement"] == (
        "Synthetic fixture; not a customer benchmark."
    )
    assert payload["metrics"][0]["value"] is None
    assert payload["metrics"][0]["redacted"] is True
    assert payload["redaction"]["redacted_field_count"] > 0


def test_internal_export_preserves_metric_and_evidence_references():
    report = _report()

    payload = json.loads(
        export_report_json(
            report,
            policy=ReportExportPolicy(classification_ceiling="internal"),
        )
    )

    assert payload["metrics"][0]["value"] == "125.50"
    assert payload["metrics"][0]["evidence_id"] == "evidence.sales"
    assert payload["evidence"][0]["query_sha256"] == "f" * 64
    assert payload["evidence"][0]["result_sha256"] == "1" * 64


def test_csv_streaming_and_export_have_stable_digest_and_header():
    report = _report()
    output = io.StringIO(newline="")

    digest = write_report_csv(report, output)
    exported = export_report_csv(report)

    assert output.getvalue().encode("utf-8") == exported
    rows = list(csv.DictReader(io.StringIO(exported.decode("utf-8"))))
    assert rows[0]["record_type"] == "metadata"
    assert rows[1]["record_type"] == "export"
    assert rows[1]["sha256"] == digest
    assert any(row["record_type"] == "assumption" for row in rows)
    assert any(row["record_type"] == "limitation" for row in rows)
    metric_row = next(row for row in rows if row["record_type"] == "metric")
    assert metric_row["value"] == "[REDACTED]"
    assert metric_row["redacted"] == "true"


def test_json_and_csv_exports_enforce_configured_bounds():
    report = _report()

    with pytest.raises(ReportExportLimitError, match="JSON report"):
        export_report_json(report, policy=ReportExportPolicy(max_bytes=32))

    with pytest.raises(ReportExportLimitError, match="CSV report"):
        export_report_csv(report, policy=ReportExportPolicy(max_bytes=32))

    with pytest.raises(ReportExportLimitError, match="row limit"):
        export_report_csv(report, policy=ReportExportPolicy(max_rows=3))


def test_report_rejects_stale_digest_and_sanitizes_sensitive_text():
    report = _report()
    tampered = report.model_dump(mode="python")
    tampered["title"] = "Changed after digest"

    with pytest.raises(ValidationError, match="digest"):
        DecisionReport.model_validate(tampered)

    sanitized = sanitize_report_text(
        "token=abc123 contact person@example.com at /Users/alice/private.csv"
    )
    assert "abc123" not in sanitized
    assert "person@example.com" not in sanitized
    assert "/Users/alice" not in sanitized
    assert "[REDACTED_SECRET]" in sanitized
    assert "[REDACTED_CONTACT]" in sanitized
    assert "[REDACTED_PATH]" in sanitized


def test_report_builder_merges_evidence_without_weakening_restriction():
    report = _report()
    restricted = ReportEvidenceReference(
        evidence_id="evidence.sales",
        query_sha256="f" * 64,
        result_sha256="1" * 64,
        schema_fingerprint="c" * 64,
        classification="restricted",
        redacted=True,
    )
    merged = build_decision_report(
        report_id=report.report_id,
        version=report.version,
        title=report.title,
        generated_at=report.generated_at,
        summary=report.summary,
        metrics=(
            report.metrics[0].model_copy(
                update={
                    "classification": "restricted",
                    "redacted": True,
                    "value": None,
                    "source_id": None,
                    "dataset_fingerprint": None,
                }
            ),
        ),
        evidence=(report.evidence[0], restricted),
        decision_trace_state="not_applicable",
    )

    assert len(merged.evidence) == 1
    assert merged.evidence[0].classification == "restricted"
    assert merged.evidence[0].source_id is None
    assert merged.metrics[0].value is None



def test_summary_rejects_missing_declared_assumptions_and_limitations():
    limitation = ReportLimitation(
        limitation_id="sample-size",
        statement="Synthetic fixture.",
        severity="warning",
    )

    with pytest.raises(ValidationError, match="assumption state"):
        ReportSummary(
            overview="A bounded report.",
            assumption_state="declared",
            assumptions=(),
            limitation_state="declared",
            limitations=(limitation,),
        )

    with pytest.raises(ValidationError, match="limitation state"):
        ReportSummary(
            overview="A bounded report.",
            assumption_state="none_declared",
            assumptions=(),
            limitation_state="declared",
            limitations=(),
        )


def test_decision_trace_and_scenario_references_are_bound_to_report_evidence():
    report = _report()
    trace = ReportDecisionTraceReference(
        trace_id="trace-sales",
        trace_sha256="a" * 64,
        created_at=datetime(2026, 12, 26, tzinfo=UTC),
        planner_version="planner-1.0.0",
        policy_version="sales-policy-1",
        decision_summary="Review the sales variance.",
        confidence=Confidence.MEDIUM,
        claim_references=(
            ReportClaimReference(
                claim_id="claim-sales",
                kind="decision",
                evidence_ids=("evidence.sales",),
            ),
        ),
        evidence_ids=("evidence.sales",),
        classification="public",
    )
    alternative_evidence = ReportEvidenceReference(
        evidence_id="evidence.sales.alt",
        query_sha256="9" * 64,
        result_sha256="7" * 64,
        source_id="source.sales.alt",
        schema_fingerprint="c" * 64,
        dataset_fingerprint="d" * 64,
        classification="public",
    )
    scenarios = (
        ReportScenarioContext(
            scenario_id="alternative",
            version="1.0.0",
            role="alternative",
            assumption_state="none_declared",
            assumptions=(),
            constraint_state="none_declared",
            constraints=(),
        ),
        ReportScenarioContext(
            scenario_id="baseline",
            version="1.0.0",
            role="baseline",
            assumption_state="none_declared",
            assumptions=(),
            constraint_state="none_declared",
            constraints=(),
        ),
    )
    delta = ReportScenarioDelta(
        alternative_scenario_id="alternative",
        metric_id="sales.revenue",
        metric_version="1.0.0",
        metric_definition_sha256="2" * 64,
        dimensions=(),
        baseline_value=Decimal("100"),
        alternative_value=Decimal("125"),
        absolute_delta=Decimal("25"),
        relative_delta=Decimal("0.25"),
        relative_delta_status="available",
        status="comparable",
        unit="USD",
        currency="USD",
        baseline_metric_result_fingerprint="4" * 64,
        alternative_metric_result_fingerprint="6" * 64,
        baseline_evidence_id="evidence.sales",
        alternative_evidence_id="evidence.sales.alt",
        baseline_evidence_result_sha256="1" * 64,
        alternative_evidence_result_sha256="7" * 64,
        classification="public",
    )
    comparison = ReportScenarioComparisonReference(
        comparison_id="sales-scenarios",
        version="1.0.0",
        baseline_scenario_id="baseline",
        status="complete",
        comparison_sha256="8" * 64,
        scenarios=scenarios,
        deltas=(delta,),
        sensitivity_dimensions=(),
        evidence_ids=("evidence.sales", "evidence.sales.alt"),
    )
    completed = build_decision_report(
        report_id=report.report_id,
        version=report.version,
        title=report.title,
        generated_at=report.generated_at,
        summary=report.summary,
        metrics=report.metrics,
        evidence=(*report.evidence, alternative_evidence),
        decision_trace_state="present",
        decision_trace=trace,
        scenario_comparisons=(comparison,),
    )

    payload = json.loads(export_report_json(completed))
    assert payload["decision_trace"]["trace_sha256"] == "a" * 64
    assert payload["decision_trace"]["claim_references"][0]["evidence_ids"] == [
        "evidence.sales"
    ]
    assert payload["scenario_comparisons"][0]["deltas"][0]["absolute_delta"] == "25"
    assert payload["scenario_comparisons"][0]["evidence_ids"] == [
        "evidence.sales",
        "evidence.sales.alt",
    ]

    missing_claim = trace.claim_references[0].model_copy(update={"evidence_ids": ("missing",)})
    missing_trace_evidence = trace.model_copy(
        update={"evidence_ids": ("missing",), "claim_references": (missing_claim,)}
    )
    with pytest.raises(ValidationError, match="decision trace evidence"):
        build_decision_report(
            report_id=report.report_id,
            version=report.version,
            title=report.title,
            generated_at=report.generated_at,
            summary=report.summary,
            metrics=report.metrics,
            evidence=report.evidence,
            decision_trace_state="present",
            decision_trace=missing_trace_evidence,
        )

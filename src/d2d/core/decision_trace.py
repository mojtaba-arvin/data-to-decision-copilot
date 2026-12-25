"""Build and verify immutable evidence-to-decision lineage records."""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from d2d.core.contracts import (
    Decision,
    DecisionAssumption,
    DecisionClaim,
    DecisionTrace,
    EvidenceBinding,
)
from d2d.protocols import Clock
from d2d.protocols import EvidenceReader as EvidenceStore
from d2d.runtime_services import SystemClock


@dataclass(frozen=True, slots=True)
class TraceVerificationReport:
    valid: bool
    evidence_checked: int
    error: str | None = None


def _canonical(value: Any) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
        allow_nan=False,
    ).encode("utf-8")


def _trace_digest(payload: dict[str, Any]) -> str:
    return hashlib.sha256(_canonical(payload)).hexdigest()


def _trace_payload(trace: DecisionTrace) -> dict[str, Any]:
    payload = trace.model_dump(mode="json", exclude={"trace_sha256"})
    # New optional context lives in the extension table so legacy readers can
    # continue to parse the immutable base trace payload.
    payload["decision"].pop("constraints", None)
    payload.pop("assumptions", None)
    return payload

def decision_trace_digest(trace: DecisionTrace) -> str:
    """Return the canonical digest for the legacy-compatible base trace payload."""
    return _trace_digest(_trace_payload(trace))


class MetricResultClaimReference(BaseModel):
    """Opaque metric-result reference carried in the legacy-compatible claim_id."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    metric_id: str = Field(min_length=1, max_length=200)
    metric_version: str = Field(min_length=1, max_length=64)
    result_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


def metric_result_claim_id(metric_id: str, metric_version: str, result_sha256: str) -> str:
    """Encode a metric result reference in the existing DecisionClaim.claim_id field."""
    reference = MetricResultClaimReference(
        metric_id=metric_id,
        metric_version=metric_version,
        result_sha256=result_sha256,
    )
    payload = json.dumps(
        reference.model_dump(mode="json"),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    encoded = base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")
    return f"metric-result:{encoded}"


def parse_metric_result_claim_id(claim_id: str) -> MetricResultClaimReference | None:
    """Decode a metric result claim ID; return None for ordinary claims."""
    prefix = "metric-result:"
    if not claim_id.startswith(prefix):
        return None
    encoded = claim_id[len(prefix):]
    if not encoded:
        raise ValueError("metric result claim ID is empty")
    try:
        payload = base64.urlsafe_b64decode(encoded + ("=" * (-len(encoded) % 4)))
        decoded = json.loads(payload)
        return MetricResultClaimReference.model_validate(decoded)
    except (binascii.Error, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise ValueError("metric result claim ID is malformed") from exc


def create_decision_trace(
    *,
    question: str,
    decision: Decision,
    claims: tuple[DecisionClaim, ...],
    assumptions: tuple[DecisionAssumption, ...] = (),
    planner_version: str,
    policy_version: str,
    evidence_store: EvidenceStore,
    clock: Clock | None = None,
) -> DecisionTrace:
    """Create a trace only from evidence present in a valid evidence journal."""
    journal_report = evidence_store.verify()
    if not journal_report.valid:
        raise ValueError(f"evidence journal verification failed: {journal_report.error}")

    bindings: list[EvidenceBinding] = []
    for evidence_id in decision.evidence_ids:
        item = evidence_store.get(evidence_id)
        if item is None:
            raise ValueError(f"decision references unavailable evidence: {evidence_id}")
        if not item.source_id or not item.schema_fingerprint:
            raise ValueError(f"evidence lacks source/schema provenance: {evidence_id}")
        if not item.query_sha256 or not item.result_sha256:
            raise ValueError(f"evidence lacks execution digests: {evidence_id}")
        bindings.append(
            EvidenceBinding(
                evidence_id=evidence_id,
                query_sha256=item.query_sha256,
                result_sha256=item.result_sha256,
                source_id=item.source_id,
                schema_fingerprint=item.schema_fingerprint,
                data_version=item.data_version,
            )
        )

    trace = DecisionTrace(
        trace_id=str(uuid.uuid4()),
        question=question,
        planner_version=planner_version,
        policy_version=policy_version,
        created_at=(clock or SystemClock()).now(),
        decision=decision,
        claims=claims,
        assumptions=assumptions,
        evidence=tuple(bindings),
        trace_sha256="0" * 64,
    )
    return trace.model_copy(update={"trace_sha256": decision_trace_digest(trace)})


def verify_decision_trace(
    trace: DecisionTrace,
    *,
    evidence_store: EvidenceStore,
    expected_schema_fingerprints: Mapping[str, str] | None = None,
    expected_planner_version: str | None = None,
    expected_policy_version: str | None = None,
) -> TraceVerificationReport:
    """Verify trace integrity, journal integrity, evidence identity, and schema freshness."""
    if decision_trace_digest(trace) != trace.trace_sha256:
        return TraceVerificationReport(False, 0, "decision trace digest mismatch")

    journal_report = evidence_store.verify()
    if not journal_report.valid:
        return TraceVerificationReport(
            False, 0, f"evidence journal verification failed: {journal_report.error}"
        )

    if expected_planner_version is not None and trace.planner_version != expected_planner_version:
        return TraceVerificationReport(False, 0, "planner version mismatch")
    if expected_policy_version is not None and trace.policy_version != expected_policy_version:
        return TraceVerificationReport(False, 0, "policy version mismatch")

    checked = 0
    for binding in trace.evidence:
        item = evidence_store.get(binding.evidence_id)
        if item is None:
            return TraceVerificationReport(
                False, checked, f"referenced evidence is unavailable: {binding.evidence_id}"
            )
        actual = (
            item.query_sha256,
            item.result_sha256,
            item.source_id,
            item.schema_fingerprint,
            item.data_version,
        )
        expected = (
            binding.query_sha256,
            binding.result_sha256,
            binding.source_id,
            binding.schema_fingerprint,
            binding.data_version,
        )
        if actual != expected:
            return TraceVerificationReport(
                False, checked, f"evidence provenance mismatch: {binding.evidence_id}"
            )
        if expected_schema_fingerprints is not None:
            current = expected_schema_fingerprints.get(binding.source_id)
            if current is None or current != binding.schema_fingerprint:
                return TraceVerificationReport(
                    False, checked, f"stale or unknown schema: {binding.source_id}"
                )
        checked += 1

    return TraceVerificationReport(True, checked)

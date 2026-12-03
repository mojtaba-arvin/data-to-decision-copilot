"""Backend-neutral contracts for decision planning and policy evaluation."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field

from d2d.core.contracts import Confidence, Decision, DecisionClaim, Evidence


def _canonical(value: object) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
        allow_nan=False,
    ).encode("utf-8")


def _sha256(value: object) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


class PlannerIdentity(BaseModel):
    """Immutable identity of a planner implementation artifact."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    planner_id: str = Field(min_length=1)
    version: str = Field(min_length=1)
    artifact_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @property
    def reference(self) -> str:
        return f"{self.planner_id}@{self.version}#sha256:{self.artifact_sha256}"


class DecisionPlan(BaseModel):
    """Structured planner output; all claims must identify their evidence."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    decision: Decision
    claims: tuple[DecisionClaim, ...] = Field(min_length=1)


class PlannerRequest(BaseModel):
    """Only verified, persisted execution evidence is exposed to a planner."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    question: str = Field(min_length=1)
    evidence: tuple[Evidence, ...] = Field(min_length=1)


class DecisionPolicy(BaseModel):
    """Immutable, content-addressed deterministic policy definition."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    policy_id: str = Field(min_length=1)
    version: str = Field(min_length=1)
    min_evidence: int = Field(default=1, ge=1)
    allowed_confidence: tuple[Confidence, ...] = (
        Confidence.LOW,
        Confidence.MEDIUM,
        Confidence.HIGH,
    )
    reject_truncated_evidence: bool = True
    require_reversal_conditions: bool = False
    require_alternatives: bool = False

    @property
    def definition_sha256(self) -> str:
        return _sha256(self.model_dump(mode="json"))

    @property
    def reference(self) -> str:
        return f"{self.policy_id}@{self.version}#sha256:{self.definition_sha256}"


@dataclass(frozen=True, slots=True)
class PolicyReport:
    allowed: bool
    policy_reference: str
    violations: tuple[str, ...]


__all__ = [
    "DecisionPlan",
    "DecisionPolicy",
    "PlannerIdentity",
    "PlannerRequest",
    "PolicyReport",
]

"""Fail-closed retention policy validation and candidate eligibility assessment.

This module determines whether a complete paired archive candidate satisfies
the configured policy. Destructive execution is performed by the separate
retention executor after the exact plan is durably journaled and the upstream
archive, anchor, and surviving-copy verifiers have validated their evidence.
This module validates metadata shape; it does not authenticate caller-supplied
verification facts.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, cast

from d2d.core.retention_audit import (
    RetentionAnchorIdentity,
    RetentionDeletionIntent,
    RetentionSegmentRef,
    RetentionSurvivingCopy,
)

RETENTION_POLICY_SCHEMA_VERSION = 1
RETENTION_POLICY_SCHEMA_VERSION_POLICY_AUTHORIZED = 2
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_POLICY_FIELDS_V1 = frozenset(
    {
        "schema_version",
        "policy_id",
        "revision",
        "minimum_age_seconds",
        "minimum_verified_copies",
        "verification_max_age_seconds",
        "require_distinct_failure_domains",
        "automatic_deletion_enabled",
        "legal_hold_pair_ids",
    }
)
_POLICY_FIELDS_V2 = _POLICY_FIELDS_V1 | frozenset(
    {"approval_mode", "trusted_machine_actor_id"}
)


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("retention policy contains a duplicate JSON key")
        result[key] = value
    return result


def _mapping(value: object, field: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{field} must be an object")
    return cast(dict[str, Any], value)


def _identifier(value: object, field: str) -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise ValueError(f"{field} is invalid")
    return value


def _positive_int(value: object, field: str, *, minimum: int = 1) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ValueError(f"{field} must be an integer of at least {minimum}")
    return value


def _utc_datetime(value: object, field: str) -> datetime:
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a UTC timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{field} is invalid") from exc
    if parsed.tzinfo is None or parsed.utcoffset() != timedelta(0):
        raise ValueError(f"{field} must use UTC")
    return parsed.astimezone(UTC)


def _require_utc_now(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() != timedelta(0):
        raise ValueError("now_utc must be timezone-aware UTC")
    return value.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class RetentionPolicy:
    """Versioned, explicit policy for reviewing immutable paired archives."""

    policy_id: str
    revision: int
    minimum_age_seconds: int
    minimum_verified_copies: int
    verification_max_age_seconds: int
    require_distinct_failure_domains: bool
    automatic_deletion_enabled: bool
    legal_hold_pair_ids: frozenset[str]
    schema_version: int = RETENTION_POLICY_SCHEMA_VERSION
    approval_mode: Literal["manual", "policy_authorized"] = "manual"
    trusted_machine_actor_id: str | None = None

    def __post_init__(self) -> None:
        if isinstance(self.schema_version, bool) or self.schema_version not in {
            RETENTION_POLICY_SCHEMA_VERSION,
            RETENTION_POLICY_SCHEMA_VERSION_POLICY_AUTHORIZED,
        }:
            raise ValueError("unsupported retention policy schema_version")
        if not isinstance(self.approval_mode, str) or self.approval_mode not in {
            "manual",
            "policy_authorized",
        }:
            raise ValueError("approval_mode must be manual or policy_authorized")
        if self.schema_version == RETENTION_POLICY_SCHEMA_VERSION and (
            self.approval_mode != "manual" or self.trusted_machine_actor_id is not None
        ):
            raise ValueError("schema v1 policies cannot authorize unattended execution")
        if self.approval_mode == "policy_authorized":
            if self.schema_version != RETENTION_POLICY_SCHEMA_VERSION_POLICY_AUTHORIZED:
                raise ValueError("policy_authorized execution requires schema v2")
            if not self.automatic_deletion_enabled:
                raise ValueError("policy_authorized execution requires automatic deletion enabled")
            _identifier(self.trusted_machine_actor_id, "trusted_machine_actor_id")
        elif self.trusted_machine_actor_id is not None:
            raise ValueError("trusted_machine_actor_id is only valid for policy_authorized mode")
        _identifier(self.policy_id, "policy_id")
        _positive_int(self.revision, "revision")
        _positive_int(self.minimum_age_seconds, "minimum_age_seconds", minimum=0)
        _positive_int(self.minimum_verified_copies, "minimum_verified_copies", minimum=2)
        _positive_int(self.verification_max_age_seconds, "verification_max_age_seconds")
        for pair_id in self.legal_hold_pair_ids:
            _identifier(pair_id, "legal_hold_pair_ids entry")

    @classmethod
    def from_document(cls, document: object) -> RetentionPolicy:
        value = _mapping(document, "retention policy")
        version = value.get("schema_version")
        if isinstance(version, bool) or not isinstance(version, int):
            raise ValueError("retention policy schema_version is invalid")
        expected_fields = (
            _POLICY_FIELDS_V1
            if version == RETENTION_POLICY_SCHEMA_VERSION
            else _POLICY_FIELDS_V2
            if version == RETENTION_POLICY_SCHEMA_VERSION_POLICY_AUTHORIZED
            else frozenset()
        )
        if not expected_fields or frozenset(value) != expected_fields:
            raise ValueError("retention policy fields are incomplete or unexpected")
        approval_mode: Literal["manual", "policy_authorized"] = "manual"
        trusted_machine_actor_id: str | None = None
        if version == RETENTION_POLICY_SCHEMA_VERSION_POLICY_AUTHORIZED:
            mode = value["approval_mode"]
            if not isinstance(mode, str) or mode not in {
                "manual",
                "policy_authorized",
            }:
                raise ValueError("approval_mode must be manual or policy_authorized")
            approval_mode = cast(Literal["manual", "policy_authorized"], mode)
            raw_actor = value["trusted_machine_actor_id"]
            if raw_actor is not None:
                trusted_machine_actor_id = _identifier(
                    raw_actor, "trusted_machine_actor_id"
                )
        distinct = value["require_distinct_failure_domains"]
        deletion = value["automatic_deletion_enabled"]
        if not isinstance(distinct, bool) or not isinstance(deletion, bool):
            raise ValueError("retention policy flags must be boolean")
        raw_holds = value["legal_hold_pair_ids"]
        if not isinstance(raw_holds, list):
            raise ValueError("legal_hold_pair_ids must be an array")
        holds = tuple(
            _identifier(item, "legal_hold_pair_ids entry")
            for item in cast(list[object], raw_holds)
        )
        if len(set(holds)) != len(holds):
            raise ValueError("legal_hold_pair_ids entries must be unique")
        return cls(
            policy_id=_identifier(value["policy_id"], "policy_id"),
            revision=_positive_int(value["revision"], "revision"),
            minimum_age_seconds=_positive_int(
                value["minimum_age_seconds"], "minimum_age_seconds", minimum=0
            ),
            minimum_verified_copies=_positive_int(
                value["minimum_verified_copies"], "minimum_verified_copies", minimum=2
            ),
            verification_max_age_seconds=_positive_int(
                value["verification_max_age_seconds"], "verification_max_age_seconds"
            ),
            require_distinct_failure_domains=distinct,
            automatic_deletion_enabled=deletion,
            legal_hold_pair_ids=frozenset(holds),
            schema_version=version,
            approval_mode=approval_mode,
            trusted_machine_actor_id=trusted_machine_actor_id,
        )

    @classmethod
    def from_json(cls, raw: str) -> RetentionPolicy:
        if len(raw.encode("utf-8")) > 65_536:
            raise ValueError("retention policy exceeds the 64 KiB size limit")
        try:
            document: object = json.loads(raw, object_pairs_hook=_unique_object)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise ValueError("retention policy must be valid JSON") from exc
        return cls.from_document(document)

    def to_document(self) -> dict[str, object]:
        document: dict[str, object] = {
            "schema_version": self.schema_version,
            "policy_id": self.policy_id,
            "revision": self.revision,
            "minimum_age_seconds": self.minimum_age_seconds,
            "minimum_verified_copies": self.minimum_verified_copies,
            "verification_max_age_seconds": self.verification_max_age_seconds,
            "require_distinct_failure_domains": self.require_distinct_failure_domains,
            "automatic_deletion_enabled": self.automatic_deletion_enabled,
            "legal_hold_pair_ids": sorted(self.legal_hold_pair_ids),
        }
        if self.schema_version == RETENTION_POLICY_SCHEMA_VERSION_POLICY_AUTHORIZED:
            document["approval_mode"] = self.approval_mode
            document["trusted_machine_actor_id"] = self.trusted_machine_actor_id
        return document

    @property
    def sha256(self) -> str:
        canonical = json.dumps(
            self.to_document(), sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
        return hashlib.sha256(canonical).hexdigest()


@dataclass(frozen=True, slots=True)
class RetentionCopyEvidence:
    """Reference to one copy proven by the upstream independent-copy verifier.

    This value object validates metadata shape only. Its caller must first
    validate the referenced #194 evidence file and failure-domain attestation.
    """

    copy_id: str
    failure_domain: str
    verification_evidence_sha256: str
    verified_at_utc: str

    def __post_init__(self) -> None:
        _identifier(self.copy_id, "copy_id")
        _identifier(self.failure_domain, "failure_domain")
        if not _SHA256.fullmatch(self.verification_evidence_sha256):
            raise ValueError("verification_evidence_sha256 must be a lowercase SHA-256 digest")
        _utc_datetime(self.verified_at_utc, "verified_at_utc")


@dataclass(frozen=True, slots=True)
class RetentionCandidate:
    """One complete paired archive generation considered for retention review."""

    pair_id: str
    created_at_utc: str
    evidence_segment_ids: tuple[str, ...]
    decision_trace_segment_ids: tuple[str, ...]
    anchor_verified: bool
    dependencies_verified: bool
    legal_hold: bool
    surviving_copies: tuple[RetentionCopyEvidence, ...]

    def __post_init__(self) -> None:
        _identifier(self.pair_id, "pair_id")
        _utc_datetime(self.created_at_utc, "created_at_utc")
        for field in ("anchor_verified", "dependencies_verified", "legal_hold"):
            if not isinstance(getattr(self, field), bool):
                raise ValueError(f"{field} must be boolean")
        for field, values in (
            ("evidence_segment_ids", self.evidence_segment_ids),
            ("decision_trace_segment_ids", self.decision_trace_segment_ids),
        ):
            if not values:
                raise ValueError(f"{field} must contain at least one segment")
            if any(not _ID.fullmatch(item) for item in values):
                raise ValueError(f"{field} contains an invalid segment ID")
            if len(set(values)) != len(values):
                raise ValueError(f"{field} entries must be unique")


@dataclass(frozen=True, slots=True)
class RetentionAssessment:
    """Policy assessment; it never verifies source artifacts or performs deletion.

    deletion_permitted means the policy is enabled and all supplied evidence
    metadata satisfies the policy predicates. The executor still requires a
    matching durable intent and fresh verification callbacks before unlinking.
    """

    pair_id: str
    policy_id: str
    policy_revision: int
    policy_sha256: str
    eligible_for_review: bool
    deletion_permitted: bool
    blockers: tuple[str, ...]
    execution_blockers: tuple[str, ...]


def assess_retention_candidate(
    policy: RetentionPolicy,
    candidate: RetentionCandidate,
    *,
    now_utc: datetime,
) -> RetentionAssessment:
    """Assess one paired candidate without mutating archives or external state."""
    now = _require_utc_now(now_utc)
    created = _utc_datetime(candidate.created_at_utc, "created_at_utc")
    blockers: list[str] = []

    if candidate.anchor_verified is not True:
        blockers.append("trusted_anchor_unverified")
    if candidate.dependencies_verified is not True:
        blockers.append("archive_dependencies_unverified")
    if candidate.legal_hold or candidate.pair_id in policy.legal_hold_pair_ids:
        blockers.append("legal_hold")
    if now - created < timedelta(seconds=policy.minimum_age_seconds):
        blockers.append("minimum_retention_age_not_met")

    copy_ids = [copy.copy_id for copy in candidate.surviving_copies]
    if len(set(copy_ids)) != len(copy_ids):
        blockers.append("duplicate_surviving_copy_id")

    fresh_copies: list[RetentionCopyEvidence] = []
    stale_copy_found = False
    for copy in candidate.surviving_copies:
        verified_at = _utc_datetime(copy.verified_at_utc, "verified_at_utc")
        age = now - verified_at
        if age < timedelta(0):
            stale_copy_found = True
            continue
        if age > timedelta(seconds=policy.verification_max_age_seconds):
            stale_copy_found = True
            continue
        fresh_copies.append(copy)

    if stale_copy_found:
        blockers.append("stale_or_future_copy_verification")
    if len(fresh_copies) < policy.minimum_verified_copies:
        blockers.append("insufficient_verified_copies")
    if policy.require_distinct_failure_domains:
        domains = {copy.failure_domain for copy in fresh_copies}
        if len(domains) < policy.minimum_verified_copies:
            blockers.append("insufficient_failure_domains")

    execution_blockers: list[str] = []
    if not policy.automatic_deletion_enabled:
        execution_blockers.append("automatic_deletion_disabled")
    if blockers:
        execution_blockers.append("candidate_not_eligible")

    return RetentionAssessment(
        pair_id=candidate.pair_id,
        policy_id=policy.policy_id,
        policy_revision=policy.revision,
        policy_sha256=policy.sha256,
        eligible_for_review=not blockers,
        deletion_permitted=not blockers and policy.automatic_deletion_enabled,
        blockers=tuple(blockers),
        execution_blockers=tuple(execution_blockers),
    )


def retention_candidate_plan_sha256(
    policy: RetentionPolicy,
    candidate: RetentionCandidate,
    segments: tuple[RetentionSegmentRef, ...],
    plan_expires_at_utc: str,
    *,
    current_anchor: RetentionAnchorIdentity,
    next_anchor: RetentionAnchorIdentity,
) -> str:
    """Hash the reviewed candidate, policy, segment/copy evidence, anchor identities, and expiry.

    An external approval must record this digest. Recomputing it immediately
    before intent creation prevents an approval for an older policy or changed
    archive/copy plan from being reused.
    """
    current_anchor.validate_successor(next_anchor)
    payload: dict[str, object] = {
        "schema_version": 2,
        "policy_sha256": policy.sha256,
        "anchors": {
            "current": current_anchor.to_document(),
            "next": next_anchor.to_document(),
        },
        "plan_expires_at_utc": plan_expires_at_utc,
        "candidate": {
            "pair_id": candidate.pair_id,
            "created_at_utc": candidate.created_at_utc,
            "evidence_segment_ids": sorted(candidate.evidence_segment_ids),
            "decision_trace_segment_ids": sorted(candidate.decision_trace_segment_ids),
            "anchor_verified": candidate.anchor_verified,
            "dependencies_verified": candidate.dependencies_verified,
            "legal_hold": candidate.legal_hold,
        },
        "segments": [
            {
                "kind": item.kind,
                "segment_id": item.segment_id,
                "sha256": item.sha256,
                "sequence_start": item.sequence_start,
                "sequence_end": item.sequence_end,
            }
            for item in sorted(segments, key=lambda value: (value.kind, value.segment_id))
        ],
        "surviving_copies": [
            {
                "copy_id": item.copy_id,
                "failure_domain": item.failure_domain,
                "verification_evidence_sha256": item.verification_evidence_sha256,
                "verified_at_utc": item.verified_at_utc,
            }
            for item in sorted(candidate.surviving_copies, key=lambda value: value.copy_id)
        ],
    }
    canonical = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()



def prepare_retention_deletion_intent(
    policy: RetentionPolicy,
    candidate: RetentionCandidate,
    *,
    deletion_id: str,
    actor: str,
    approval_reference: str,
    approved_plan_sha256: str,
    plan_expires_at_utc: str,
    requested_at_utc: str,
    segments: tuple[RetentionSegmentRef, ...],
    current_anchor: RetentionAnchorIdentity,
    next_anchor: RetentionAnchorIdentity,
    now_utc: datetime,
) -> RetentionDeletionIntent:
    """Prepare an auditable intent only after all review predicates pass.

    This function does not authorize or execute deletion. Its inputs for
    verified anchors, dependencies, and surviving copies must come from the
    upstream verifiers. The approval reference identifies an externally
    controlled operator approval record; this module cannot authenticate it.
    """
    _identifier(deletion_id, "deletion_id")
    _identifier(actor, "actor")
    _identifier(approval_reference, "approval_reference")
    if not _SHA256.fullmatch(approved_plan_sha256):
        raise ValueError("approved_plan_sha256 must be a lowercase SHA-256 digest")
    expires = _utc_datetime(plan_expires_at_utc, "plan_expires_at_utc")
    current = _require_utc_now(now_utc)
    if expires <= current:
        raise ValueError("retention approval plan has expired")
    assessment = assess_retention_candidate(policy, candidate, now_utc=now_utc)
    if not assessment.eligible_for_review:
        raise ValueError(
            "retention candidate is not eligible: " + ",".join(assessment.blockers)
        )

    expected = {
        "evidence": set(candidate.evidence_segment_ids),
        "decision_trace": set(candidate.decision_trace_segment_ids),
    }
    supplied = {
        "evidence": {item.segment_id for item in segments if item.kind == "evidence"},
        "decision_trace": {
            item.segment_id for item in segments if item.kind == "decision_trace"
        },
    }
    if supplied != expected or len(segments) != sum(map(len, expected.values())):
        raise ValueError("retention segment references do not match the complete candidate pair")

    plan_sha256 = retention_candidate_plan_sha256(
        policy, candidate, segments, plan_expires_at_utc,
        current_anchor=current_anchor, next_anchor=next_anchor,
    )
    if approved_plan_sha256 != plan_sha256:
        raise ValueError("approval does not match the current retention plan digest")

    copies = tuple(
        RetentionSurvivingCopy(
            copy_id=item.copy_id,
            failure_domain=item.failure_domain,
            verification_sha256=item.verification_evidence_sha256,
            verified_at_utc=item.verified_at_utc,
        )
        for item in candidate.surviving_copies
    )
    return RetentionDeletionIntent(
        deletion_id=deletion_id,
        pair_id=candidate.pair_id,
        policy_id=policy.policy_id,
        policy_revision=policy.revision,
        policy_sha256=policy.sha256,
        plan_sha256=plan_sha256,
        current_anchor=current_anchor,
        next_anchor=next_anchor,
        actor=actor,
        approval_reference=approval_reference,
        requested_at_utc=requested_at_utc,
        plan_expires_at_utc=plan_expires_at_utc,
        segments=segments,
        surviving_copies=copies,
    )

"""Policy-authorized local retention execution without per-segment approval.

The runner is intentionally local and single-candidate-per-invocation. It
recovers a durable intent before considering new work, derives its actor from
the operating-system execution identity, and binds its audit reference to the
exact policy and reviewed plan. It does not provide a scheduler or remote API.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import socket
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

from d2d.core.retention_execution import (
    LocalRetentionExecutionCoordinator,
    RetentionExecutionBlocked,
)
from d2d.core.retention_executor import RetentionDeletionResult

_PLAN_TTL = timedelta(minutes=5)


@dataclass(frozen=True, slots=True)
class RetentionPolicyRunResult:
    """One bounded runner invocation and its durable deletion outcomes."""

    status: Literal["recovered", "executed"]
    results: tuple[RetentionDeletionResult, ...]


def local_machine_actor_id() -> str:
    """Derive a stable local actor from the current OS user and host identity.

    This is a local trust boundary, not protection against a privileged host
    administrator. Callers cannot authorize a run by passing an actor string.
    """
    uid = (
        str(os.getuid())
        if hasattr(os, "getuid")
        else os.environ.get("USERNAME", "unknown")
    )
    host = socket.gethostname()
    digest = hashlib.sha256(f"{uid}\0{host}".encode("utf-8")).hexdigest()
    return f"machine-{digest}"


def _now_utc() -> datetime:
    return datetime.fromtimestamp(time.time(), tz=UTC)


class LocalRetentionPolicyRunner:
    """Run one policy-authorized retention candidate in a local process.

    The embedding application may invoke run_once during startup or from its
    own local maintenance loop. Every invocation resumes an existing intent
    first and starts at most one new candidate deletion.
    """

    def __init__(self, coordinator: LocalRetentionExecutionCoordinator) -> None:
        self.coordinator = coordinator

    def run_once(self) -> RetentionPolicyRunResult:
        now = _now_utc()

        # Recovery is always first. Never start a second candidate while an
        # exact durable intent remains pending.
        recovered = self.coordinator.resume_pending(now_utc=now)
        if recovered:
            return RetentionPolicyRunResult("recovered", tuple(recovered))

        policy = self.coordinator.policy
        if (
            policy.schema_version != 2
            or policy.approval_mode != "policy_authorized"
            or not policy.automatic_deletion_enabled
            or policy.trusted_machine_actor_id is None
        ):
            raise RetentionExecutionBlocked(
                "policy_authorized_execution_not_configured",
                "unattended deletion requires an explicit schema-v2 policy-authorized mode and trusted machine actor",
            )

        actor = local_machine_actor_id()
        if not hmac.compare_digest(actor, policy.trusted_machine_actor_id):
            raise RetentionExecutionBlocked(
                "trusted_machine_actor_mismatch",
                "the current operating-system identity is not authorized by the retention policy",
            )

        expires_at = (now + _PLAN_TTL).isoformat().replace("+00:00", "Z")
        plan = self.coordinator.preview(
            plan_expires_at_utc=expires_at,
            now_utc=now,
        )
        binding = hashlib.sha256(
            (
                f"policy-authorized\0{policy.policy_id}\0{policy.revision}\0"
                f"{policy.sha256}\0{plan.plan_sha256}"
            ).encode("utf-8")
        ).hexdigest()
        result = self.coordinator.execute(
            plan,
            deletion_id=f"auto-{binding[:32]}",
            actor=actor,
            approval_reference=f"policy-auto-{binding}",
            approved_plan_sha256=plan.plan_sha256,
            requested_at_utc=now.isoformat().replace("+00:00", "Z"),
            now_utc=now,
        )
        return RetentionPolicyRunResult("executed", (result,))

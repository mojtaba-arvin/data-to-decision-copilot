from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast

import pytest

import d2d.core.retention_execution as execution_module
import d2d.core.retention_runner as runner_module
from d2d.core.retention_execution import (
    LocalRetentionExecutionCoordinator,
    RetentionExecutionBlocked,
)
from d2d.core.retention_policy import RetentionPolicy
from d2d.core.retention_runner import LocalRetentionPolicyRunner


def _policy(
    *,
    schema_version: int = 2,
    approval_mode: str = "policy_authorized",
    automatic_deletion_enabled: bool = True,
    trusted_machine_actor_id: str | None = "machine-test",
) -> RetentionPolicy:
    document: dict[str, Any] = {
        "schema_version": schema_version,
        "policy_id": "local-retention",
        "revision": 7,
        "minimum_age_seconds": 86_400,
        "minimum_verified_copies": 2,
        "verification_max_age_seconds": 86_400,
        "require_distinct_failure_domains": True,
        "automatic_deletion_enabled": automatic_deletion_enabled,
        "legal_hold_pair_ids": [],
    }
    if schema_version == 2:
        document["approval_mode"] = approval_mode
        document["trusted_machine_actor_id"] = trusted_machine_actor_id
    return RetentionPolicy.from_document(document)


class _Coordinator:
    def __init__(
        self,
        policy: RetentionPolicy,
        *,
        recovered: tuple[Any, ...] = (),
    ) -> None:
        self.policy = policy
        self.recovered = recovered
        self.calls: list[tuple[str, Any]] = []
        self.plan = SimpleNamespace(plan_sha256="a" * 64)

    def resume_pending(
        self,
        *,
        now_utc: datetime,
        check_reconciliation: bool = True,
    ) -> tuple[Any, ...]:
        self.calls.append(("resume", (now_utc, check_reconciliation)))
        return self.recovered

    def preview(self, *, plan_expires_at_utc: str, now_utc: datetime) -> Any:
        self.calls.append(("preview", (plan_expires_at_utc, now_utc)))
        return self.plan

    def execute(self, plan: Any, **kwargs: Any) -> str:
        self.calls.append(("execute", (plan, kwargs)))
        return "deleted-exact-candidate"


def test_v1_policy_remains_manual_and_cannot_enable_unattended_execution() -> None:
    policy = _policy(
        schema_version=1,
        automatic_deletion_enabled=True,
        trusted_machine_actor_id=None,
    )

    assert policy.schema_version == 1
    assert policy.approval_mode == "manual"
    assert policy.trusted_machine_actor_id is None
    assert policy.to_document()["schema_version"] == 1


def test_policy_authorized_mode_requires_a_trusted_machine_actor() -> None:
    with pytest.raises(ValueError, match="trusted_machine_actor_id"):
        _policy(trusted_machine_actor_id=None)


def test_runner_recovers_pending_intent_before_policy_or_new_work(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        runner_module,
        "_now_utc",
        lambda: datetime(2026, 12, 16, 10, 0, tzinfo=UTC),
    )
    coordinator = _Coordinator(
        _policy(
            schema_version=1,
            automatic_deletion_enabled=False,
            trusted_machine_actor_id=None,
        ),
        recovered=("recovered-existing-intent",),
    )

    result = LocalRetentionPolicyRunner(coordinator).run_once()  # type: ignore[arg-type]

    assert result.status == "recovered"
    assert result.results == ("recovered-existing-intent",)
    assert [name for name, _ in coordinator.calls] == ["resume"]


def test_runner_executes_one_exact_plan_with_os_derived_actor_and_bound_reference(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime(2026, 12, 16, 10, 0, tzinfo=UTC)
    monkeypatch.setattr(runner_module, "_now_utc", lambda: now)
    monkeypatch.setattr(runner_module, "local_machine_actor_id", lambda: "machine-test")
    coordinator = _Coordinator(_policy())

    result = LocalRetentionPolicyRunner(coordinator).run_once()  # type: ignore[arg-type]

    assert result.status == "executed"
    assert result.results == ("deleted-exact-candidate",)
    assert [name for name, _ in coordinator.calls] == ["resume", "preview", "execute"]
    _name, (_plan, kwargs) = coordinator.calls[-1]
    binding = hashlib.sha256(
        (
            f"policy-authorized\0local-retention\0{coordinator.policy.revision}\0"
            f"{coordinator.policy.sha256}\0{'a' * 64}"
        ).encode()
    ).hexdigest()
    assert kwargs["actor"] == "machine-test"
    assert kwargs["approval_reference"] == f"policy-auto-{binding}"
    assert kwargs["deletion_id"] == f"auto-{binding[:32]}"
    assert kwargs["approved_plan_sha256"] == "a" * 64
    assert kwargs["requested_at_utc"] == "2026-12-16T10:00:00Z"


def test_runner_rejects_a_different_machine_identity_before_preview(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        runner_module,
        "_now_utc",
        lambda: datetime(2026, 12, 16, 10, 0, tzinfo=UTC),
    )
    monkeypatch.setattr(runner_module, "local_machine_actor_id", lambda: "machine-untrusted")
    coordinator = _Coordinator(_policy())

    with pytest.raises(RetentionExecutionBlocked, match="trusted_machine_actor_mismatch"):
        LocalRetentionPolicyRunner(coordinator).run_once()  # type: ignore[arg-type]

    assert [name for name, _ in coordinator.calls] == ["resume"]


@pytest.mark.parametrize(
    "policy",
    [
        _policy(schema_version=1, automatic_deletion_enabled=True, trusted_machine_actor_id=None),
        _policy(approval_mode="manual", automatic_deletion_enabled=True, trusted_machine_actor_id=None),
        _policy(
            approval_mode="manual",
            automatic_deletion_enabled=False,
            trusted_machine_actor_id=None,
        ),
    ],
)
def test_runner_rejects_legacy_manual_or_disabled_policy(
    monkeypatch: pytest.MonkeyPatch,
    policy: RetentionPolicy,
) -> None:
    monkeypatch.setattr(
        runner_module,
        "_now_utc",
        lambda: datetime(2026, 12, 16, 10, 0, tzinfo=UTC),
    )
    monkeypatch.setattr(runner_module, "local_machine_actor_id", lambda: "machine-test")
    coordinator = _Coordinator(policy)

    with pytest.raises(
        RetentionExecutionBlocked,
        match="policy_authorized_execution_not_configured",
    ):
        LocalRetentionPolicyRunner(coordinator).run_once()  # type: ignore[arg-type]

    assert [name for name, _ in coordinator.calls] == ["resume"]



@pytest.mark.parametrize(
    ("actor", "approval_reference", "deletion_id", "expected_code"),
    [
        (
            "caller-chosen-actor",
            "caller-chosen-reference",
            "caller-chosen-id",
            "trusted_machine_actor_mismatch",
        ),
        (
            "machine-test",
            "caller-chosen-reference",
            "caller-chosen-id",
            "policy_authorized_audit_binding_mismatch",
        ),
    ],
)
def test_coordinator_rejects_caller_supplied_identity_or_approval_as_authority(
    monkeypatch: pytest.MonkeyPatch,
    actor: str,
    approval_reference: str,
    deletion_id: str,
    expected_code: str,
) -> None:
    monkeypatch.setattr(
        execution_module,
        "local_machine_actor_id",
        lambda: "machine-test",
    )
    coordinator = object.__new__(LocalRetentionExecutionCoordinator)
    coordinator.policy = _policy()
    coordinator.journal = cast(
        Any,
        SimpleNamespace(
            verify=lambda: SimpleNamespace(valid=True),
            pending_intents=lambda: (),
        ),
    )
    plan = SimpleNamespace(
        review=SimpleNamespace(
            candidate=object(),
            assessment=SimpleNamespace(deletion_permitted=True),
        ),
        plan_sha256="a" * 64,
    )

    with pytest.raises(RetentionExecutionBlocked, match=expected_code):
        coordinator.execute(
            plan,  # type: ignore[arg-type]
            deletion_id=deletion_id,
            actor=actor,
            approval_reference=approval_reference,
            approved_plan_sha256="a" * 64,
            requested_at_utc="2026-12-16T10:00:00Z",
            now_utc=datetime(2026, 12, 16, 10, 0, tzinfo=UTC),
        )

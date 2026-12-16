"""Trusted local execution identity and deterministic retention audit binding."""
from __future__ import annotations

import hashlib
import os
import socket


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


def policy_authorized_audit_identifiers(
    policy_id: str,
    policy_revision: int,
    policy_sha256: str,
    plan_sha256: str,
) -> tuple[str, str]:
    """Return deterministic deletion and approval IDs bound to the exact plan."""
    binding = hashlib.sha256(
        (
            f"policy-authorized\0{policy_id}\0{policy_revision}\0"
            f"{policy_sha256}\0{plan_sha256}"
        ).encode("utf-8")
    ).hexdigest()
    return f"auto-{binding[:32]}", f"policy-auto-{binding}"

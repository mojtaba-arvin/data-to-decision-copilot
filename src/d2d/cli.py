"""Command-line entry point for local query, REST, and MCP workflows."""
from __future__ import annotations

import argparse
import asyncio
import errno
import json
import logging
import math
import os
import re
import signal
import sqlite3
import sys
import time
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path
from threading import Thread
from typing import cast

from d2d.alerts import RedactedAlertDispatcher
from d2d.api import create_server, validate_server_config
from d2d.application import CopilotService, build_service
from d2d.core.archive_copy_verification import verify_archive_copies
from d2d.core.journal_quiescence import validate_journal_quiescence
from d2d.core.journal_restore import (
    backup_paired_journals,
    restore_paired_journals,
    verify_paired_journal_archives,
)
from d2d.core.journal_rotation_coordinator import (
    load_verified_trusted_checkpoints,
    recover_paired_journal_rotations,
    rotate_paired_journals,
)
from d2d.core.model_planning import QueryAbstainedError
from d2d.core.offhost_archive import restore_offhost_archive, upload_runtime_archive
from d2d.core.ollama_provider import OllamaProviderError, OllamaProviderTimeoutError
from d2d.core.query_planning import QueryInputError
from d2d.core.runtime_recovery import backup_runtime, restore_runtime
from d2d.core.sql_executor import QueryExecutionError, QueryTimeoutError, QueryWorkerError
from d2d.demo import create_demo_catalog
from d2d.diagnostics import (
    JournalIntegrityMonitor,
    StoragePressureMonitor,
    inspect_journal_integrity,
    inspect_storage,
)
from d2d.identity import IdentityRegistry
from d2d.mcp import run_stdio
from d2d.operational_events import (
    WorkerEventMonitor,
    close_worker_event_log,
    configure_worker_event_log,
    validate_worker_event_log_path,
)
from d2d.runtime_supervisor import supervise_process
from d2d.storage_quota import StorageAdmissionController, StorageQuotaPolicy, StorageReservation
from d2d.tenant_runtime import (
    TenantProcessLock,
    TenantResourceRegistry,
    TenantServicePool,
    TenantStorePaths,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="d2d", description="Evidence-backed read-only analytics")
    subparsers = parser.add_subparsers(dest="command", required=True)
    ingest = subparsers.add_parser(
        "ingest",
        help="Build a private DuckDB catalog from explicitly selected local files",
        epilog=(
            "Limits: 64 MiB per file, 256 MiB total input, 500 files, "
            "500 columns per table, and 20,480 CSV inference rows. "
            "Tables are named source_0001, source_0002, and so on. "
            "The catalog and provenance sidecar are published without overwriting existing files."
        ),
    )
    ingest.add_argument("--root", type=Path, required=True, help="Trusted root; every --file must be a relative, non-symlink path beneath it")
    ingest.add_argument(
        "--file",
        dest="files",
        type=Path,
        action="append",
        required=True,
        help="One explicit relative CSV or Parquet file beneath --root; no glob expansion; may be repeated",
    )
    ingest.add_argument(
        "--output",
        type=Path,
        required=True,
        help="New DuckDB catalog path; catalog and adjacent provenance sidecar must not exist",
    )
    ingest.add_argument(
        "--i-am-authorized-to-process-inputs",
        action="store_true",
        required=True,
        help="Attest that you are authorized to process the selected source files",
    )
    ingest.add_argument("--tenant-id", help="Tenant ID from the protected resource registry")
    ingest.add_argument("--tenant-resources", type=Path, help="Protected tenant resource registry")
    ingest.add_argument("--quota-policy", type=Path, help="Optional versioned tenant storage quota policy")
    journal = subparsers.add_parser(
        "journal", help="Verify and restore paired Evidence and DecisionTrace archives"
    )
    journal_subparsers = journal.add_subparsers(dest="journal_action", required=True)
    backup = journal_subparsers.add_parser(
        "backup", help="Create verified snapshots of both active journals"
    )
    backup.add_argument("--evidence-db", type=Path, default=Path("d2d-evidence.sqlite"))
    backup.add_argument("--trace-db", type=Path, default=Path("d2d-traces.sqlite"))
    backup.add_argument("--output", type=Path, required=True)

    restore = journal_subparsers.add_parser(
        "restore", help="Restore both journal chains into one fresh directory"
    )
    restore.add_argument("--evidence-archive", type=Path, required=True)
    restore.add_argument("--trace-archive", type=Path, required=True)
    restore.add_argument("--output", type=Path, required=True)
    verify = journal_subparsers.add_parser(
        "verify", help="Verify both complete archive chains and cross-journal evidence links"
    )
    verify.add_argument("--evidence-archive", type=Path, required=True)
    verify.add_argument("--trace-archive", type=Path, required=True)
    copies = journal_subparsers.add_parser(
        "copies", help="Verify independently located redundant archive copies"
    )
    copy_subparsers = copies.add_subparsers(dest="copy_action", required=True)
    verify_copies = copy_subparsers.add_parser(
        "verify", help="Verify every registered archive copy and publish immutable evidence"
    )
    verify_copies.add_argument("--registry", type=Path, required=True)
    verify_copies.add_argument("--evidence-dir", type=Path, required=True)
    preflight = journal_subparsers.add_parser(
        "preflight",
        help="Validate operator quiescence attestation and detect active D2D writers",
    )
    preflight.add_argument("--evidence-db", type=Path, default=Path("d2d-evidence.sqlite"))
    preflight.add_argument("--trace-db", type=Path, default=Path("d2d-traces.sqlite"))
    preflight.add_argument("--acknowledgement", type=Path, required=True)
    preflight.add_argument(
        "--ack-reader-sid",
        action="append",
        default=[],
        help="Windows service-reader SID allowed read-only access to the acknowledgement; may be repeated",
    )

    for action, description in (
        ("rotate", "Rotate both journals into a verified immutable archive"),
        ("recover", "Resume an interrupted paired journal rotation"),
    ):
        rotation = journal_subparsers.add_parser(action, help=description)
        rotation.add_argument("--evidence-db", type=Path)
        rotation.add_argument("--trace-db", type=Path)
        rotation.add_argument("--archive-dir", type=Path)
        rotation.add_argument("--tenant-id", help="Select one tenant from the protected resource registry")
        rotation.add_argument("--tenant-resources", type=Path, help="Derive journal and archive paths from the protected tenant registry")
        rotation.add_argument("--quota-policy", type=Path, help="Optional versioned tenant storage quota policy for rotation or pending recovery")
        rotation.add_argument("--acknowledgement", type=Path, required=True)
        rotation.add_argument(
            "--ack-reader-sid",
            action="append",
            default=[],
            help="Windows service-reader SID allowed read-only access to the acknowledgement; may be repeated",
        )

    recovery = subparsers.add_parser(
        "recovery", help="Create or restore a verified full runtime recovery bundle"
    )
    recovery_subparsers = recovery.add_subparsers(dest="recovery_action", required=True)
    recovery_backup = recovery_subparsers.add_parser(
        "backup", help="Back up the stopped runtime's catalog and three SQLite databases"
    )
    recovery_backup.add_argument("--catalog", type=Path)
    recovery_backup.add_argument("--evidence-db", type=Path)
    recovery_backup.add_argument("--trace-db", type=Path)
    recovery_backup.add_argument("--history-db", type=Path)
    recovery_backup.add_argument("--output", type=Path, required=True)
    recovery_backup.add_argument("--provider", choices=("rules", "ollama"), default="rules")
    recovery_backup.add_argument("--model", default="qwen3:8b")
    recovery_backup.add_argument("--history-max-records", type=int)
    recovery_backup.add_argument("--tenant-id", help="Bind this recovery bundle to one explicit tenant ID")
    recovery_backup.add_argument("--tenant-resources", type=Path, help="Use the protected tenant registry to derive source paths and constrain the recovery destination")
    recovery_backup.add_argument("--quota-policy", type=Path, help="Optional versioned tenant storage quota policy; requires --tenant-resources and --tenant-id")
    recovery_restore = recovery_subparsers.add_parser(
        "restore", help="Verify and restore a full runtime bundle to a new directory"
    )
    recovery_restore.add_argument("--bundle", type=Path, required=True)
    recovery_restore.add_argument("--output", type=Path, required=True)
    recovery_restore.add_argument("--tenant-id", help="Required to restore a tenant-bound bundle into the matching tenant")
    recovery_restore.add_argument("--tenant-resources", type=Path, help="Use the protected tenant registry to constrain bundle and restore paths")

    offhost = subparsers.add_parser(
        "offhost", help="Encrypt, transfer, and restore full runtime recovery bundles"
    )
    offhost_subparsers = offhost.add_subparsers(dest="offhost_action", required=True)
    offhost_upload = offhost_subparsers.add_parser(
        "upload", help="Back up a stopped runtime, encrypt it, and upload to a versioned S3 bucket"
    )
    for option in ("catalog", "evidence-db", "trace-db", "history-db"):
        offhost_upload.add_argument(f"--{option}", type=Path)
    offhost_upload.add_argument("--bucket", required=True)
    offhost_upload.add_argument("--object-key", required=True)
    offhost_upload.add_argument("--recipient", required=True, help="Public age recipient; private keys are never accepted")
    offhost_upload.add_argument("--provider", choices=("rules", "ollama"), default="rules")
    offhost_upload.add_argument("--model", default="qwen3:8b")
    offhost_upload.add_argument("--history-max-records", type=int)
    offhost_upload.add_argument("--tenant-id", help="Bind this encrypted archive to one explicit tenant ID")
    offhost_upload.add_argument("--tenant-resources", type=Path, help="Derive source paths and enforce a tenant-prefixed object key")
    offhost_upload.add_argument("--endpoint-url", help="Optional S3-compatible endpoint URL")
    offhost_upload.add_argument("--timeout-seconds", type=float, default=300.0)

    offhost_restore = offhost_subparsers.add_parser(
        "restore", help="Download an exact object version, verify, decrypt, and restore a fresh runtime"
    )
    offhost_restore.add_argument("--bucket", required=True)
    offhost_restore.add_argument("--object-key", required=True)
    offhost_restore.add_argument("--version-id", required=True)
    offhost_restore.add_argument("--identity-file", type=Path, required=True, help="Path to owner-protected age identity file")
    offhost_restore.add_argument("--output", type=Path, required=True)
    offhost_restore.add_argument("--tenant-id", help="Required to restore a tenant-bound archive into the matching tenant")
    offhost_restore.add_argument("--tenant-resources", type=Path, help="Enforce tenant-prefixed object key and recovery-root destination")
    offhost_restore.add_argument("--endpoint-url", help="Optional S3-compatible endpoint URL")
    offhost_restore.add_argument("--timeout-seconds", type=float, default=300.0)

    doctor = subparsers.add_parser(
        "doctor", help="Inspect free space on filesystems holding application data"
    )
    doctor.add_argument("--catalog", type=Path, default=Path("analytics.duckdb"))
    doctor.add_argument("--evidence-db", type=Path, default=Path("d2d-evidence.sqlite"))
    doctor.add_argument("--history-db", type=Path, default=Path("d2d-history.sqlite"))
    doctor.add_argument("--trace-db", type=Path, default=Path("d2d-traces.sqlite"))
    doctor.add_argument(
        "--journal-archive-dir",
        type=Path,
        help="Verified paired archive root required for non-genesis journal checkpoints",
    )
    doctor.add_argument("--warning-free-percent", type=float, default=15.0)
    doctor.add_argument("--critical-free-percent", type=float, default=5.0)
    doctor.add_argument("--watch", action="store_true", help="Continuously monitor storage and emit JSONL transitions")
    doctor.add_argument("--interval-seconds", type=float, default=30.0, help="Storage polling interval for --watch")
    doctor.add_argument(
        "--integrity-interval-seconds",
        type=float,
        default=300.0,
        help="Read-only SQLite integrity-check cadence for --watch",
    )
    doctor.add_argument("--alert-webhook-url", help="Explicit HTTPS alert endpoint (disabled by default)")
    doctor.add_argument("--alert-allowed-host", action="append", default=[], help="Exact allowed alert hostname; may be repeated")
    doctor.add_argument("--alert-token-env", default="D2D_ALERT_BEARER_TOKEN", help="Environment variable containing the optional alert bearer token")
    doctor.add_argument("--alert-timeout-seconds", type=float, default=3.0)
    doctor.add_argument("--alert-retries", type=int, default=2)
    doctor.add_argument("--alert-queue-size", type=int, default=100)
    doctor.add_argument("--alert-drain-timeout-seconds", type=float, default=2.0)
    doctor.add_argument(
        "--worker-event-log",
        type=Path,
        help="Optional read-only JSONL source for isolated-worker failure events",
    )
    doctor.add_argument("--worker-event-interval-seconds", type=float, default=1.0)

    usage = subparsers.add_parser(
        "usage", help="Measure logical storage usage for one tenant root"
    )
    usage.add_argument("--root", type=Path, required=True, help="Absolute tenant data root")
    usage.add_argument("--catalog", default="analytics.duckdb")
    usage.add_argument("--evidence-db", default="evidence.sqlite")
    usage.add_argument("--history-db", default="history.sqlite")
    usage.add_argument("--trace-db", default="traces.sqlite")
    usage.add_argument("--archive-dir", default="archives")
    usage.add_argument("--recovery-dir", default="recovery")

    quota = subparsers.add_parser(
        "quota", help="Report one registered tenant's quota, usage, reservations, and remaining capacity"
    )
    quota.add_argument("--tenant-resources", type=Path, required=True)
    quota.add_argument("--tenant-id", required=True)
    quota.add_argument("--quota-policy", type=Path, required=True)

    for name in ("query", "serve", "mcp", "schema", "demo"):
        command = subparsers.add_parser(name)
        if name == "demo":
            command.add_argument(
                "--output", type=Path, default=Path("analytics.duckdb"),
                help="New catalog path (must not already exist)",
            )
            continue
        command.add_argument("--catalog", help="DuckDB catalog path")
        command.add_argument("--evidence-db", default="d2d-evidence.sqlite")
        command.add_argument("--history-db", default="d2d-history.sqlite")
        command.add_argument("--trace-db", default="d2d-traces.sqlite")
        command.add_argument(
            "--storage-backend",
            choices=("sqlite", "postgres"),
            default="sqlite",
            help="Explicit durable storage profile; SQLite remains the default",
        )
        command.add_argument(
            "--postgres-dsn-env",
            default="D2D_POSTGRES_DSN",
            help="Environment variable containing the PostgreSQL DSN; its value is never logged",
        )
        command.add_argument(
            "--postgres-tenant-id",
            help="Trusted operator tenant ID for single-tenant PostgreSQL mode; tenant-resource mode derives IDs from its protected registry",
        )
        command.add_argument(
            "--postgres-lease-seconds",
            type=int,
            default=30,
            help="PostgreSQL tenant lease duration (1-3600 seconds)",
        )
        command.add_argument(
            "--journal-archive-dir",
            type=Path,
            help="Verified paired archive root required for non-genesis journal checkpoints",
        )
        command.add_argument(
            "--history-max-records",
            type=int,
            help="Opt-in automatic query-history pruning limit; omitted means retain all records",
        )
        command.add_argument("--provider", choices=("rules", "ollama"), default="rules")
        command.add_argument("--model", default="qwen3:8b")
        command.add_argument(
            "--ollama-timeout-seconds", type=float, default=30.0,
            help="Bounded Ollama structured-generation request timeout",
        )
        command.add_argument(
            "--isolated-worker", action="store_true",
            help="Execute each DuckDB query in a resource-limited child process (POSIX only)",
        )
        command.add_argument(
            "--sandbox-image",
            help="Optional immutable sha256 Docker image ID for Linux OS-enforced isolation; requires --isolated-worker",
        )
        if name in {"query", "serve", "mcp"}:
            command.add_argument(
                "--worker-event-log",
                type=Path,
                help="Optional bounded, owner-only JSONL sink for isolated-worker events",
            )
        if name == "query":
            command.add_argument("--question", required=True)
        if name == "serve":
            command.add_argument("--host", default="127.0.0.1")
            command.add_argument("--port", type=int, default=8765)
            command.add_argument(
                "--shutdown-timeout-seconds", type=float, default=20.0,
                help="Absolute Linux supervisor deadline for bounded REST shutdown",
            )
            command.add_argument(
                "--_supervised-child", action="store_true", help=argparse.SUPPRESS,
            )
            command.add_argument(
                "--shutdown-drain-warning-seconds", type=float, default=10.0,
                help="Time before warning that active REST requests are still draining",
            )
            command.add_argument(
                "--bearer-token-env", default="D2D_REST_BEARER_TOKEN",
                help="Environment variable containing a 32+ character legacy shared bearer token",
            )
            command.add_argument(
                "--identity-file", type=Path,
                help="Owner-only JSON registry of SHA-256 token digests, principals, tenants, and route roles",
            )
            command.add_argument(
                "--tenant-resources", type=Path,
                help="Owner-only tenant-to-catalog/journal/recovery mapping; requires --identity-file",
            )
            command.add_argument(
                "--allow-insecure-container-bind",
                action="store_true",
                help="Allow unauthenticated HTTP on 0.0.0.0; operator must enforce loopback-only host port publishing",
            )
            command.add_argument("--tls-certfile", help="PEM server certificate (required for remote binds)")
            command.add_argument("--tls-keyfile", help="PEM private key (required for remote binds)")
            command.add_argument(
                "--trusted-client-cidr", action="append", default=[],
                help="Trusted source CIDR for remote REST access; may be repeated (remote binds require at least one)",
            )
    host = subparsers.add_parser(
        "host",
        help="Bootstrap and run the authenticated loopback browser reference host",
    )
    host_subparsers = host.add_subparsers(dest="host_action", required=True)
    host_bootstrap = host_subparsers.add_parser(
        "bootstrap", help="Create the first local administrator interactively"
    )
    host_bootstrap.add_argument("--tenant-root", type=Path, required=True)
    host_bootstrap.add_argument("--auth-db", type=Path, required=True)
    host_bootstrap.add_argument("--tenant-id", required=True)
    host_bootstrap.add_argument("--username", required=True)
    host_bootstrap.add_argument(
        "--password-stdin",
        action="store_true",
        help="Read password and confirmation from two stdin lines without echo; intended for controlled automation",
    )

    host_serve = host_subparsers.add_parser(
        "serve", help="Serve the authenticated browser application on loopback"
    )
    host_serve.add_argument("--tenant-root", type=Path, required=True)
    host_serve.add_argument("--auth-db", type=Path, required=True)
    host_serve.add_argument("--tenant-id", required=True)
    host_serve.add_argument("--catalog", type=Path, required=True)
    host_serve.add_argument("--evidence-db", type=Path)
    host_serve.add_argument("--history-db", type=Path)
    host_serve.add_argument("--trace-db", type=Path)
    host_serve.add_argument("--journal-archive-dir", type=Path)
    host_serve.add_argument("--history-max-records", type=int)
    host_serve.add_argument("--provider", choices=("rules", "ollama"), default="rules")
    host_serve.add_argument("--model", default="qwen3:8b")
    host_serve.add_argument("--ollama-timeout-seconds", type=float, default=30.0)
    host_serve.add_argument("--isolated-worker", action="store_true")
    host_serve.add_argument("--sandbox-image")
    host_serve.add_argument(
        "--host",
        default="127.0.0.1",
        help="Bind address; only 127.0.0.1 is currently supported",
    )
    host_serve.add_argument("--port", type=int, default=8765)
    host_serve.add_argument(
        "--public-origin",
        help="Exact browser origin used behind a trusted reverse proxy or loopback-published container port",
    )
    host_serve.add_argument(
        "--allow-container-bind",
        action="store_true",
        help="Allow 0.0.0.0 only inside an isolated container with an explicit loopback public origin",
    )
    host_serve.add_argument("--max-execution-seconds", type=float, default=30.0)
    host_serve.add_argument("--max-rows", type=int, default=1_000)
    host_serve.add_argument("--max-output-bytes", type=int, default=1_000_000)

    host_mcp = host_subparsers.add_parser(
        "mcp",
        help="Provision local MCP clients and serve the authenticated Streamable HTTP transport",
    )
    mcp_subparsers = host_mcp.add_subparsers(dest="mcp_action", required=True)

    def add_mcp_store_options(command: argparse.ArgumentParser) -> None:
        command.add_argument("--tenant-root", type=Path, required=True)
        command.add_argument("--auth-db", type=Path, required=True)
        command.add_argument("--mcp-auth-db", type=Path, required=True)
        command.add_argument("--tenant-id", required=True)

    mcp_serve = mcp_subparsers.add_parser(
        "serve", help="Serve the authenticated MCP endpoint on loopback"
    )
    add_mcp_store_options(mcp_serve)
    mcp_serve.add_argument("--browser-origin", default="http://127.0.0.1:8765")
    mcp_serve.add_argument(
        "--browser-public-origin",
        default="http://127.0.0.1:8765",
        help="Exact loopback origin expected by the authenticated browser host",
    )
    mcp_serve.add_argument(
        "--public-url",
        help="Exact public MCP origin; required for explicit container binds and HTTPS proxy deployments",
    )
    mcp_serve.add_argument(
        "--host",
        default="127.0.0.1",
        help="Bind address; use 0.0.0.0 only with --allow-container-bind in an isolated container",
    )
    mcp_serve.add_argument("--port", type=int, default=8766)
    mcp_serve.add_argument(
        "--allow-container-bind",
        action="store_true",
        help="Allow 0.0.0.0 only inside an isolated container with an explicit loopback HTTP URL or HTTPS proxy origin",
    )

    mcp_client_create = mcp_subparsers.add_parser(
        "client-create", help="Create one local OAuth client credential pair"
    )
    add_mcp_store_options(mcp_client_create)
    mcp_client_create.add_argument("--owner", required=True, help="Active local username that owns this client")
    mcp_client_create.add_argument(
        "--scope",
        action="append",
        required=True,
        help="Allowed MCP scope; may be repeated and must be within the owner's current role capabilities",
    )
    mcp_client_create.add_argument("--expires-in-days", type=int, default=90)

    mcp_client_list = mcp_subparsers.add_parser(
        "client-list", help="List local MCP clients without exposing credentials"
    )
    add_mcp_store_options(mcp_client_list)
    mcp_client_list.add_argument("--owner", help="Optional active local username filter")

    mcp_client_revoke = mcp_subparsers.add_parser(
        "client-revoke", help="Revoke one client and all of its access tokens"
    )
    add_mcp_store_options(mcp_client_revoke)
    mcp_client_revoke.add_argument("--client-id", required=True)

    mcp_client_rotate = mcp_subparsers.add_parser(
        "client-rotate", help="Rotate one client secret and revoke its existing access tokens"
    )
    add_mcp_store_options(mcp_client_rotate)
    mcp_client_rotate.add_argument("--client-id", required=True)

    return parser


def resolve_tenant_resource_paths(args: argparse.Namespace) -> TenantStorePaths | None:
    """Resolve tenant-owned resources only from the protected registry."""
    registry_path = getattr(args, "tenant_resources", None)
    tenant_id = getattr(args, "tenant_id", None)
    if registry_path is None:
        if tenant_id is not None:
            raise ValueError("--tenant-id requires --tenant-resources for tenant-scoped recovery")
        return None
    if tenant_id is None:
        raise ValueError("--tenant-resources requires --tenant-id")
    registry = TenantResourceRegistry.from_file(registry_path)
    return registry.resolve(tenant_id)


def tenant_scoped_path(
    root: Path,
    supplied: Path,
    label: str,
    *,
    must_exist: bool = False,
    directory: bool = False,
) -> Path:
    """Resolve an operator path without allowing it to leave a tenant recovery root."""
    if ".." in supplied.parts:
        raise ValueError(f"{label} must not contain parent-directory components")
    candidate = supplied if supplied.is_absolute() else Path.cwd() / supplied
    for component in reversed((*candidate.parents, candidate)):
        if component.is_symlink():
            raise ValueError(f"{label} must not contain symlink components")
    resolved_root = root.resolve(strict=True)
    resolved = candidate.resolve(strict=must_exist)
    if resolved == resolved_root or not resolved.is_relative_to(resolved_root):
        raise ValueError(f"{label} must remain beneath the selected tenant recovery root")
    if must_exist and (not resolved.exists() or (directory and not resolved.is_dir())):
        raise ValueError(f"{label} must be an existing directory")
    return resolved


def tenant_object_key(object_key: str, tenant_id: str) -> str:
    """Require a safe, tenant-prefixed S3 key for tenant-bound off-host archives."""
    parts = object_key.split("/")
    if (
        "\\" in object_key
        or len(parts) < 2
        or parts[0] != tenant_id
        or any(part in {"", ".", ".."} for part in parts)
        or any(ord(char) < 32 for char in object_key)
    ):
        raise ValueError("tenant-bound off-host object key must be a safe tenant-id-prefixed path")
    return object_key



def reserve_recovery_storage(
    quota_policy_path: Path | None,
    registry_path: Path | None,
    paths: TenantStorePaths | None,
) -> tuple[StorageReservation, TenantProcessLock] | None:
    """Reserve tenant storage before a recovery bundle is staged or published."""
    if quota_policy_path is None:
        return None
    if registry_path is None or paths is None:
        raise ValueError(
            "--quota-policy requires tenant-registry recovery via "
            "--tenant-resources and --tenant-id"
        )
    if quota_policy_path.is_symlink() or not quota_policy_path.is_file():
        raise ValueError("quota policy must be an existing non-symlink regular file")
    registry = TenantResourceRegistry.from_file(registry_path)
    root = registry.storage_root
    lock = TenantProcessLock(root)
    try:
        if registry.resolve(paths.tenant_id) != paths:
            raise ValueError("tenant resource mapping changed during quota admission")
        artifacts: dict[str, str | Path] = {
            "catalog": paths.catalog.relative_to(root),
            "evidence_journal": paths.evidence.relative_to(root),
            "decision_trace_journal": paths.decision_trace.relative_to(root),
            "query_history": paths.query_history.relative_to(root),
            "recovery_bundles": paths.recovery_root.relative_to(root),
            "journal_archives": paths.journal_archive_root.relative_to(root),
        }
        source_paths = (
            paths.catalog,
            paths.evidence,
            paths.decision_trace,
            paths.query_history,
        )
        if any(path.is_symlink() or not path.is_file() for path in source_paths):
            raise ValueError(
                "all tenant runtime source artifacts must be regular files "
                "before quota admission"
            )
        # SQLite online backups cannot exceed their source database page image;
        # catalog is copied byte-for-byte. One MiB covers the bounded metadata
        # manifest and format overhead. The staged bundle is checked against this
        # reservation again before its atomic publication.
        requested_bytes = sum(path.stat().st_size for path in source_paths) + (1 << 20)
        policy = StorageQuotaPolicy.from_file(quota_policy_path)
        controller = StorageAdmissionController(policy)
        reservation = controller.reserve(paths.tenant_id, root, artifacts, requested_bytes)
        return reservation, lock
    except Exception:
        lock.close()
        raise



def reserve_journal_storage(
    quota_policy_path: Path,
    registry_path: Path | None,
    paths: TenantStorePaths | None,
) -> tuple[StorageReservation, TenantProcessLock]:
    """Acquire the tenant process lock and a zero-byte reservation for a possible rotation."""
    if registry_path is None or paths is None:
        raise ValueError("--quota-policy requires --tenant-resources and --tenant-id")
    if quota_policy_path.is_symlink() or not quota_policy_path.is_file():
        raise ValueError("quota policy must be an existing non-symlink regular file")
    registry = TenantResourceRegistry.from_file(registry_path)
    root = registry.storage_root
    lock = TenantProcessLock(root)
    try:
        if registry.resolve(paths.tenant_id) != paths:
            raise ValueError("tenant resource mapping changed during quota admission")
        artifacts: dict[str, str | Path] = {
            "catalog": paths.catalog.relative_to(root),
            "evidence_journal": paths.evidence.relative_to(root),
            "decision_trace_journal": paths.decision_trace.relative_to(root),
            "query_history": paths.query_history.relative_to(root),
            "recovery_bundles": paths.recovery_root.relative_to(root),
            "journal_archives": paths.journal_archive_root.relative_to(root),
        }
        policy = StorageQuotaPolicy.from_file(quota_policy_path)
        controller = StorageAdmissionController(policy)
        reservation = controller.reserve(paths.tenant_id, root, artifacts, 0)
        return reservation, lock
    except Exception:
        lock.close()
        raise


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "host":
        from d2d.host.cli import run_host_command

        return run_host_command(args)
    if args.command == "quota":
        from d2d.resource_usage import inspect_tenant_usage

        registry = TenantResourceRegistry.from_file(args.tenant_resources)
        paths = registry.resolve(args.tenant_id)
        lock = TenantProcessLock(registry.storage_root)
        try:
            if registry.resolve(args.tenant_id) != paths:
                raise ValueError("tenant resource mapping changed during quota reporting")
            root = registry.storage_root
            artifacts: dict[str, str | Path] = {
                "catalog": paths.catalog.relative_to(root),
                "catalog_provenance": paths.catalog.with_name(
                    paths.catalog.name + ".provenance.json"
                ).relative_to(root),
                "evidence_journal": paths.evidence.relative_to(root),
                "decision_trace_journal": paths.decision_trace.relative_to(root),
                "query_history": paths.query_history.relative_to(root),
                "recovery_bundles": paths.recovery_root.relative_to(root),
                "journal_archives": paths.journal_archive_root.relative_to(root),
            }
            policy = StorageQuotaPolicy.from_file(args.quota_policy)
            controller = StorageAdmissionController(policy)
            usage = inspect_tenant_usage(root, artifacts)
            limit_bytes = policy.limit_for(args.tenant_id)
            used_bytes = usage["total_logical_bytes"]
            reserved_bytes = controller.reserved_bytes(args.tenant_id)
            remaining_bytes = max(0, limit_bytes - used_bytes - reserved_bytes)
            report = {
                "schema_version": 1,
                "tenant_id": args.tenant_id,
                "measurement": "logical_file_bytes",
                "limit_bytes": limit_bytes,
                "used_bytes": used_bytes,
                "reserved_bytes": reserved_bytes,
                "remaining_bytes": remaining_bytes,
                "over_quota": used_bytes + reserved_bytes > limit_bytes,
                "reservation_scope": (
                    "zero while the tenant process-owner lock is held; "
                    "all cooperating D2D writers are excluded"
                ),
            }
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0
        finally:
            lock.close()
    if args.command == "usage":
        from d2d.resource_usage import inspect_tenant_usage

        report = inspect_tenant_usage(args.root, {
            "catalog": args.catalog,
            "evidence_journal": args.evidence_db,
            "query_history": args.history_db,
            "decision_trace_journal": args.trace_db,
            "journal_archives": args.archive_dir,
            "recovery_bundles": args.recovery_dir,
        })
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    if args.command == "ingest":
        from d2d.ingest import import_local_catalog

        if args.quota_policy is None:
            if args.tenant_id is not None or args.tenant_resources is not None:
                raise ValueError("--tenant-id and --tenant-resources require --quota-policy")
            report = import_local_catalog(
                root=args.root,
                files=args.files,
                output=args.output,
                authorized=args.i_am_authorized_to_process_inputs,
            )
        else:
            if args.tenant_id is None or args.tenant_resources is None:
                raise ValueError("--quota-policy requires --tenant-resources and --tenant-id")
            if args.quota_policy.is_symlink() or not args.quota_policy.is_file():
                raise ValueError("quota policy must be an existing non-symlink regular file")
            registry = TenantResourceRegistry.from_file(args.tenant_resources)
            paths = registry.resolve(args.tenant_id, allow_missing_catalog=True)
            output_path = args.output.expanduser().resolve(strict=False)
            if output_path != paths.catalog:
                raise ValueError(
                    "--output must exactly match the selected tenant catalog path"
                )
            lock = TenantProcessLock(registry.storage_root)
            try:
                if registry.resolve(args.tenant_id, allow_missing_catalog=True) != paths:
                    raise ValueError("tenant resource mapping changed during ingestion admission")
                root = registry.storage_root
                artifacts: dict[str, str | Path] = {
                    "catalog": paths.catalog.relative_to(root),
                    "catalog_provenance": paths.catalog.with_name(
                        paths.catalog.name + ".provenance.json"
                    ).relative_to(root),
                    "evidence_journal": paths.evidence.relative_to(root),
                    "decision_trace_journal": paths.decision_trace.relative_to(root),
                    "query_history": paths.query_history.relative_to(root),
                    "recovery_bundles": paths.recovery_root.relative_to(root),
                    "journal_archives": paths.journal_archive_root.relative_to(root),
                }
                controller = StorageAdmissionController(
                    StorageQuotaPolicy.from_file(args.quota_policy)
                )

                def reserve_staged_storage(requested_bytes: int) -> StorageReservation:
                    return controller.reserve(
                        paths.tenant_id, root, artifacts, requested_bytes
                    )

                report = import_local_catalog(
                    root=args.root,
                    files=args.files,
                    output=paths.catalog,
                    authorized=args.i_am_authorized_to_process_inputs,
                    storage_admission=reserve_staged_storage,
                )
            finally:
                lock.close()
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    if args.command == "recovery":
        paths = resolve_tenant_resource_paths(args)
        if args.recovery_action == "backup":
            if paths is not None:
                if any(
                    value is not None
                    for value in (args.catalog, args.evidence_db, args.trace_db, args.history_db)
                ):
                    raise ValueError(
                        "tenant-registry recovery cannot be combined with explicit source paths"
                    )
                catalog = paths.catalog
                evidence_db = paths.evidence
                trace_db = paths.decision_trace
                history_db = paths.query_history
                output = tenant_scoped_path(
                    paths.recovery_root, args.output, "recovery output"
                )
                tenant_id = paths.tenant_id
            else:
                if (
                    args.catalog is None
                    or args.evidence_db is None
                    or args.trace_db is None
                    or args.history_db is None
                ):
                    raise ValueError(
                        "single-tenant recovery requires catalog, Evidence, trace, and history paths"
                    )
                catalog = args.catalog
                evidence_db = args.evidence_db
                trace_db = args.trace_db
                history_db = args.history_db
                output = args.output
                tenant_id = None
            admission = reserve_recovery_storage(
                args.quota_policy,
                args.tenant_resources,
                paths,
            )
            if admission is None:
                report = backup_runtime(
                    catalog=catalog,
                    evidence_db=evidence_db,
                    trace_db=trace_db,
                    history_db=history_db,
                    output=output,
                    provider=args.provider,
                    model=args.model,
                    history_max_records=args.history_max_records,
                    tenant_id=tenant_id,
                )
            else:
                reservation, tenant_lock = admission
                try:
                    with reservation:
                        report = backup_runtime(
                            catalog=catalog,
                            evidence_db=evidence_db,
                            trace_db=trace_db,
                            history_db=history_db,
                            output=output,
                            provider=args.provider,
                            model=args.model,
                            history_max_records=args.history_max_records,
                            tenant_id=tenant_id,
                            storage_reservation=reservation,
                        )
                finally:
                    tenant_lock.close()
        else:
            if paths is not None:
                bundle = tenant_scoped_path(
                    paths.recovery_root, args.bundle, "recovery bundle",
                    must_exist=True, directory=True,
                )
                output = tenant_scoped_path(
                    paths.recovery_root, args.output, "recovery output"
                )
                tenant_id = paths.tenant_id
            else:
                bundle = args.bundle
                output = args.output
                tenant_id = None
            report = restore_runtime(bundle, output, tenant_id=tenant_id)
        print(json.dumps(asdict(report), ensure_ascii=False, indent=2))
        return 0
    if args.command == "offhost":
        paths = resolve_tenant_resource_paths(args)
        if args.offhost_action == "upload":
            if paths is not None:
                if any(
                    value is not None
                    for value in (args.catalog, args.evidence_db, args.trace_db, args.history_db)
                ):
                    raise ValueError(
                        "tenant-registry off-host upload cannot be combined with explicit source paths"
                    )
                catalog = paths.catalog
                evidence_db = paths.evidence
                trace_db = paths.decision_trace
                history_db = paths.query_history
                tenant_id = paths.tenant_id
                object_key = tenant_object_key(args.object_key, tenant_id)
            else:
                if (
                    args.catalog is None
                    or args.evidence_db is None
                    or args.trace_db is None
                    or args.history_db is None
                ):
                    raise ValueError(
                        "single-tenant off-host upload requires catalog, Evidence, trace, and history paths"
                    )
                catalog = args.catalog
                evidence_db = args.evidence_db
                trace_db = args.trace_db
                history_db = args.history_db
                tenant_id = None
                object_key = args.object_key
            report = upload_runtime_archive(
                catalog=catalog,
                evidence_db=evidence_db,
                trace_db=trace_db,
                history_db=history_db,
                bucket=args.bucket,
                object_key=object_key,
                recipient=args.recipient,
                provider=args.provider,
                model=args.model,
                history_max_records=args.history_max_records,
                endpoint_url=args.endpoint_url,
                timeout_seconds=args.timeout_seconds,
                tenant_id=tenant_id,
            )
        else:
            if paths is not None:
                tenant_id = paths.tenant_id
                object_key = tenant_object_key(args.object_key, tenant_id)
                output = tenant_scoped_path(
                    paths.recovery_root, args.output, "off-host restore output"
                )
            else:
                tenant_id = None
                object_key = args.object_key
                output = args.output
            report = restore_offhost_archive(
                bucket=args.bucket,
                object_key=object_key,
                version_id=args.version_id,
                identity_file=args.identity_file,
                output=output,
                endpoint_url=args.endpoint_url,
                timeout_seconds=args.timeout_seconds,
                tenant_id=tenant_id,
            )
        print(json.dumps(asdict(report), ensure_ascii=False, indent=2))
        return 0
    if args.command == "doctor":
        if args.watch:
            evidence_exists = args.evidence_db.is_file()
            trace_exists = args.trace_db.is_file()
            if evidence_exists != trace_exists:
                raise RuntimeError(
                    "storage monitor requires both Evidence and DecisionTrace journals "
                    "to establish paired startup trust"
                )
            if evidence_exists and trace_exists:
                load_verified_trusted_checkpoints(
                    args.evidence_db,
                    args.trace_db,
                    args.journal_archive_dir,
                )
        paths = {
            "catalog": args.catalog,
            "evidence_journal": args.evidence_db,
            "query_history": args.history_db,
            "decision_trace_journal": args.trace_db,
        }
        if not args.watch:
            if args.worker_event_log is not None:
                raise ValueError("--worker-event-log requires --watch")
            report = inspect_storage(
                paths,
                warning_free_percent=args.warning_free_percent,
                critical_free_percent=args.critical_free_percent,
            )
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 1 if report["status"] in {"critical", "unavailable"} else 0
        if not math.isfinite(args.interval_seconds) or args.interval_seconds <= 0:
            raise ValueError("storage watch interval must be a finite value greater than zero")
        if (
            not math.isfinite(args.integrity_interval_seconds)
            or args.integrity_interval_seconds <= 0
        ):
            raise ValueError(
                "journal integrity interval must be a finite value greater than zero"
            )
        if args.worker_event_log is not None and (
            not math.isfinite(args.worker_event_interval_seconds)
            or args.worker_event_interval_seconds <= 0
        ):
            raise ValueError("worker event interval must be a finite value greater than zero")
        monitor = StoragePressureMonitor(
            warning_free_percent=args.warning_free_percent,
            critical_free_percent=args.critical_free_percent,
        )
        journal_monitor = JournalIntegrityMonitor()
        journal_paths = {
            "evidence_journal": args.evidence_db,
            "decision_trace_journal": args.trace_db,
            "query_history": args.history_db,
        }
        next_storage_check = 0.0
        next_integrity_check = 0.0
        next_worker_event_check = 0.0
        if args.alert_allowed_host and not args.alert_webhook_url:
            raise ValueError("--alert-allowed-host requires --alert-webhook-url")
        if (
            not math.isfinite(args.alert_drain_timeout_seconds)
            or not 0 <= args.alert_drain_timeout_seconds <= 10
        ):
            raise ValueError("alert drain timeout must be between 0 and 10 seconds")
        dispatcher = None
        if args.alert_webhook_url:
            dispatcher = RedactedAlertDispatcher(
                args.alert_webhook_url,
                allowed_hosts=tuple(args.alert_allowed_host),
                bearer_token=os.environ.get(args.alert_token_env),
                timeout_seconds=args.alert_timeout_seconds,
                retries=args.alert_retries,
                queue_size=args.alert_queue_size,
            )
        worker_monitor = None
        protected_paths = [
            path
            for path in (args.catalog, args.evidence_db, args.history_db, args.trace_db)
            if path is not None
        ]
        try:
            if args.worker_event_log is not None:
                validate_worker_event_log_path(
                    args.worker_event_log,
                    protected_paths=protected_paths,
                )
                worker_monitor = WorkerEventMonitor(args.worker_event_log)
        except Exception:
            if dispatcher is not None:
                dispatcher.close(drain_timeout_seconds=0)
            raise
        print(json.dumps({
            "event": "storage_monitor_started",
            "interval_seconds": args.interval_seconds,
            "integrity_interval_seconds": args.integrity_interval_seconds,
            "mode": "foreground_polling",
            "external_alerts": "enabled" if dispatcher else "disabled",
            "worker_event_monitor": "enabled" if worker_monitor else "disabled",
        }, separators=(",", ":")), flush=True)
        previous_sigterm = signal.signal(signal.SIGTERM, signal.default_int_handler)
        try:
            while True:
                now = time.monotonic()
                if now >= next_storage_check:
                    report = inspect_storage(
                        paths,
                        warning_free_percent=args.warning_free_percent,
                        critical_free_percent=args.critical_free_percent,
                    )
                    for event in monitor.observe(report):
                        print(json.dumps(event, separators=(",", ":")), flush=True)
                        if dispatcher is not None:
                            dispatcher.submit(event)
                    next_storage_check = now + args.interval_seconds
                if now >= next_integrity_check:
                    integrity = inspect_journal_integrity(journal_paths)
                    for event in journal_monitor.observe(integrity):
                        print(json.dumps(event, separators=(",", ":")), flush=True)
                        if dispatcher is not None:
                            dispatcher.submit(event)
                    next_integrity_check = now + args.integrity_interval_seconds
                if worker_monitor is not None and now >= next_worker_event_check:
                    for event in worker_monitor.poll():
                        print(json.dumps(event, separators=(",", ":")), flush=True)
                        if dispatcher is not None:
                            dispatcher.submit(event)
                    next_worker_event_check = now + args.worker_event_interval_seconds
                deadlines = [next_storage_check, next_integrity_check]
                if worker_monitor is not None:
                    deadlines.append(next_worker_event_check)
                time.sleep(max(0.01, min(deadlines) - time.monotonic()))
        except KeyboardInterrupt:
            print(json.dumps({"event": "storage_monitor_stopped"}, separators=(",", ":")), flush=True)
            return 0
        finally:
            signal.signal(signal.SIGTERM, previous_sigterm)
            if worker_monitor is not None:
                worker_monitor.close()
            if dispatcher is not None:
                dispatcher.close(drain_timeout_seconds=args.alert_drain_timeout_seconds)
    if args.command == "demo":
        destination = create_demo_catalog(args.output)
        print(f"Created synthetic demo catalog: {destination}")
        return 0
    if args.command == "journal":
        if args.journal_action in {"rotate", "recover"}:
            paths = resolve_tenant_resource_paths(args)
            if paths is not None:
                if args.evidence_db is not None or args.trace_db is not None:
                    raise ValueError(
                        "tenant-registry journal operations cannot be combined "
                        "with explicit source paths"
                    )
                evidence_db = paths.evidence
                trace_db = paths.decision_trace
                archive_dir = paths.journal_archive_root
                if (
                    args.archive_dir is not None
                    and args.archive_dir.resolve(strict=False)
                    != archive_dir.resolve(strict=False)
                ):
                    raise ValueError(
                        "--archive-dir must match the selected tenant archive root"
                    )
            else:
                evidence_db = args.evidence_db or Path("d2d-evidence.sqlite")
                trace_db = args.trace_db or Path("d2d-traces.sqlite")
                if args.archive_dir is None:
                    raise ValueError("--archive-dir is required without --tenant-resources")
                archive_dir = args.archive_dir

            if args.journal_action == "rotate":
                if args.quota_policy is not None:
                    reservation, tenant_lock = reserve_journal_storage(
                        args.quota_policy,
                        args.tenant_resources,
                        paths,
                    )
                    try:
                        with reservation:
                            report = rotate_paired_journals(
                                evidence_db,
                                trace_db,
                                archive_dir,
                                args.acknowledgement,
                                acknowledgement_reader_sids=args.ack_reader_sid,
                                storage_reservation=reservation,
                            )
                    finally:
                        tenant_lock.close()
                elif paths is not None:
                    registry = TenantResourceRegistry.from_file(args.tenant_resources)
                    with TenantProcessLock(registry.storage_root):
                        report = rotate_paired_journals(
                            evidence_db,
                            trace_db,
                            archive_dir,
                            args.acknowledgement,
                            acknowledgement_reader_sids=args.ack_reader_sid,
                        )
                else:
                    report = rotate_paired_journals(
                        evidence_db,
                        trace_db,
                        archive_dir,
                        args.acknowledgement,
                        acknowledgement_reader_sids=args.ack_reader_sid,
                    )
            else:
                if args.quota_policy is not None:
                    reservation, tenant_lock = reserve_journal_storage(
                        args.quota_policy,
                        args.tenant_resources,
                        paths,
                    )
                    try:
                        with reservation:
                            reports = recover_paired_journal_rotations(
                                evidence_db,
                                trace_db,
                                archive_dir,
                                args.acknowledgement,
                                acknowledgement_reader_sids=args.ack_reader_sid,
                                storage_reservation=reservation,
                            )
                    finally:
                        tenant_lock.close()
                elif paths is not None:
                    registry = TenantResourceRegistry.from_file(args.tenant_resources)
                    with TenantProcessLock(registry.storage_root):
                        reports = recover_paired_journal_rotations(
                            evidence_db,
                            trace_db,
                            archive_dir,
                            args.acknowledgement,
                            acknowledgement_reader_sids=args.ack_reader_sid,
                        )
                else:
                    reports = recover_paired_journal_rotations(
                        evidence_db,
                        trace_db,
                        archive_dir,
                        args.acknowledgement,
                        acknowledgement_reader_sids=args.ack_reader_sid,
                    )
                print(json.dumps([asdict(item) for item in reports], ensure_ascii=False, indent=2))
                return 0
        elif args.journal_action == "preflight":
            report = validate_journal_quiescence(
                args.acknowledgement,
                args.evidence_db,
                args.trace_db,
                acknowledgement_reader_sids=args.ack_reader_sid,
            )
        elif args.journal_action == "backup":
            report = backup_paired_journals(
                args.evidence_db,
                args.trace_db,
                args.output,
            )
        elif args.journal_action == "restore":
            report = restore_paired_journals(
                args.evidence_archive,
                args.trace_archive,
                args.output,
            )
        elif args.journal_action == "copies":
            if args.copy_action != "verify":
                raise ValueError("unsupported archive copies action")
            report = verify_archive_copies(args.registry, args.evidence_dir)
            print(json.dumps(asdict(report), ensure_ascii=False, indent=2))
            return 0
        else:
            report = verify_paired_journal_archives(
                args.evidence_archive,
                args.trace_archive,
            )
        print(json.dumps(asdict(report), ensure_ascii=False, indent=2))
        return 0

    identity_registry: IdentityRegistry | None = None
    tenant_resource_registry: TenantResourceRegistry | None = None
    if (
        args.command in {"query", "serve", "mcp", "schema"}
        and not args.catalog
        and not (args.command == "serve" and args.tenant_resources is not None)
    ):
        raise ValueError("--catalog is required unless --serve uses --tenant-resources")
    if args.command == "serve":
        if not 0.0 <= args.shutdown_drain_warning_seconds <= 300.0:
            raise ValueError("shutdown drain warning must be between 0 and 300 seconds")
        if not math.isfinite(args.shutdown_timeout_seconds) or not 0.1 <= args.shutdown_timeout_seconds <= 300.0:
            raise ValueError("shutdown timeout must be a finite value between 0.1 and 300 seconds")
        identity_registry = (
            IdentityRegistry.from_file(args.identity_file)
            if args.identity_file is not None
            else None
        )
        if identity_registry is not None and os.environ.get(args.bearer_token_env) is not None:
            raise ValueError("identity registry and shared bearer token are mutually exclusive")
        if args.tenant_resources is not None:
            if identity_registry is None:
                raise ValueError("--tenant-resources requires --identity-file")
            if args.catalog is not None:
                raise ValueError("--catalog cannot be combined with --tenant-resources")
            tenant_resource_registry = TenantResourceRegistry.from_file(args.tenant_resources)
            if set(identity_registry.tenant_ids) != set(tenant_resource_registry.tenant_ids):
                raise ValueError("identity registry tenant IDs must exactly match tenant resource mappings")
        elif identity_registry is not None and len(identity_registry.tenant_ids) > 1:
            raise ValueError("multiple identity tenants require --tenant-resources")
        if args.tenant_resources is not None and args.worker_event_log is not None:
            raise ValueError("tenant runtime mode does not support a shared worker-event log; configure per-tenant monitoring")
        validate_server_config(
            host=args.host,
            port=args.port,
            bearer_token=os.environ.get(args.bearer_token_env),
            tls_certfile=args.tls_certfile,
            tls_keyfile=args.tls_keyfile,
            identity_registry_configured=identity_registry is not None,
            allow_insecure_container_bind=args.allow_insecure_container_bind,
            trusted_client_cidrs=tuple(args.trusted_client_cidr),
        )

    postgres_dsn: str | None = None
    postgres_tenant_id: str | None = None
    if args.command in {"query", "serve", "mcp", "schema"}:
        if args.storage_backend == "postgres":
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", args.postgres_dsn_env):
                raise ValueError("--postgres-dsn-env must be a valid environment variable name")
            if not 1 <= args.postgres_lease_seconds <= 3600:
                raise ValueError("--postgres-lease-seconds must be between 1 and 3600")
            postgres_dsn = os.environ.get(args.postgres_dsn_env)
            if not postgres_dsn or not postgres_dsn.strip():
                raise ValueError(
                    f"PostgreSQL storage requires the {args.postgres_dsn_env} environment variable"
                )
            if args.command == "mcp":
                raise ValueError(
                    "PostgreSQL storage is not supported by the standalone MCP host; use the authenticated REST tenant pool"
                )
            if args.command == "serve" and tenant_resource_registry is None:
                raise ValueError(
                    "PostgreSQL REST serving requires --tenant-resources and --identity-file so the local tenant process lock is enforced"
                )
            if tenant_resource_registry is not None:
                if args.postgres_tenant_id is not None:
                    raise ValueError(
                        "--postgres-tenant-id is derived from --tenant-resources and must not be supplied"
                    )
            else:
                postgres_tenant_id = args.postgres_tenant_id
                if postgres_tenant_id is None and identity_registry is not None:
                    configured_tenants = identity_registry.tenant_ids
                    if len(configured_tenants) == 1:
                        postgres_tenant_id = configured_tenants[0]
                if not postgres_tenant_id or not re.fullmatch(
                    r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", postgres_tenant_id
                ):
                    raise ValueError(
                        "PostgreSQL single-tenant mode requires a valid --postgres-tenant-id or exactly one trusted identity-registry tenant"
                    )
                if (
                    identity_registry is not None
                    and postgres_tenant_id not in identity_registry.tenant_ids
                ):
                    raise ValueError(
                        "--postgres-tenant-id must match the trusted identity registry"
                    )
        elif args.postgres_tenant_id is not None:
            raise ValueError("--postgres-tenant-id requires --storage-backend postgres")

    protected_paths: list[str | Path] = []
    if args.command in {"query", "serve", "mcp"}:
        protected_paths = [
            path
            for path in (args.catalog, args.evidence_db, args.history_db, args.trace_db)
            if path is not None
        ]

    if (
        sys.platform == "linux"
        and args.command == "serve"
        and not getattr(args, "_supervised_child", False)
    ):
        child_args = list(sys.argv[1:] if argv is None else argv)
        if "--_supervised-child" not in child_args:
            child_args.append("--_supervised-child")
        child_env = os.environ.copy()
        child_env["D2D_SUPERVISED_CHILD"] = "1"
        if args.worker_event_log is not None:
            if not args.isolated_worker:
                raise ValueError("--worker-event-log requires --isolated-worker")
            validate_worker_event_log_path(
                args.worker_event_log,
                protected_paths=protected_paths,
            )
            child_env["D2D_SUPERVISOR_EVENT_LOG"] = str(args.worker_event_log)
        return supervise_process(
            [sys.executable, "-m", "d2d.cli", *child_args],
            shutdown_timeout_seconds=args.shutdown_timeout_seconds,
            env=child_env,
        )
    if getattr(args, "_supervised_child", False):
        os.environ["D2D_SUPERVISED_CHILD"] = "1"
    elif args.command == "serve" and sys.platform != "linux":
        logging.getLogger("d2d.shutdown").warning(json.dumps({
            "event": "bounded_shutdown_unsupported",
            "platform": sys.platform,
            "guarantee": "graceful_only",
        }, separators=(",", ":")))

    service = None
    worker_event_log_configured = False
    try:
        if args.command in {"query", "serve", "mcp"} and args.worker_event_log is not None:
            if not args.isolated_worker:
                raise ValueError("--worker-event-log requires --isolated-worker")
            validate_worker_event_log_path(
                args.worker_event_log,
                protected_paths=protected_paths,
            )
            configure_worker_event_log(args.worker_event_log)
            worker_event_log_configured = True
        if args.command == "serve" and tenant_resource_registry is not None:
            service = TenantServicePool(
                tenant_resource_registry,
                provider=args.provider,
                model=args.model,
                history_max_records=args.history_max_records,
                ollama_timeout_seconds=args.ollama_timeout_seconds,
                isolated_worker=args.isolated_worker,
                sandbox_image=args.sandbox_image,
                storage_backend=args.storage_backend,
                postgres_dsn=postgres_dsn,
                postgres_lease_seconds=args.postgres_lease_seconds,
            )
            service.validate_all()
        else:
            service = build_service(
                catalog_path=str(args.catalog),
                evidence_path=args.evidence_db,
                history_path=args.history_db,
                history_max_records=args.history_max_records,
                trace_path=args.trace_db,
                journal_archive_dir=args.journal_archive_dir,
                provider=args.provider,
                model=args.model,
                ollama_timeout_seconds=args.ollama_timeout_seconds,
                isolated_worker=args.isolated_worker,
                sandbox_image=args.sandbox_image,
                storage_backend=args.storage_backend,
                postgres_dsn=postgres_dsn,
                postgres_tenant_id=postgres_tenant_id,
                postgres_lease_seconds=args.postgres_lease_seconds,
            )
        if args.command == "query":
            assert service is not None
            query_service = cast(CopilotService, service)
            try:
                result = asyncio.run(query_service.query(args.question))
            except QueryAbstainedError:
                print(json.dumps({"error": "query_abstained"}, ensure_ascii=False))
                return 2
            except QueryInputError:
                print(json.dumps({"error": "invalid_input"}, ensure_ascii=False))
                return 2
            except ValueError:
                print(json.dumps(
                    {"error": "request_rejected_by_validation_or_policy"},
                    ensure_ascii=False,
                ))
                return 2
            except Exception as exc:
                if isinstance(exc, OllamaProviderTimeoutError):
                    code = "query_timeout"
                elif isinstance(exc, OllamaProviderError):
                    code = "model_unavailable"
                elif isinstance(exc, QueryTimeoutError):
                    code = "query_timeout"
                elif isinstance(exc, QueryWorkerError):
                    code = "query_worker_unavailable"
                elif isinstance(exc, QueryExecutionError):
                    code = "query_execution_failed"
                elif type(exc).__name__ == "StaleOwnerError":
                    code = "storage_busy"
                elif type(exc).__module__.startswith("psycopg"):
                    code = "storage_unavailable"
                elif isinstance(exc, sqlite3.OperationalError):
                    message = str(exc).lower()
                    code = (
                        "storage_busy"
                        if "locked" in message or "busy" in message
                        else "storage_unavailable"
                    )
                elif isinstance(exc, sqlite3.DatabaseError) or (
                    isinstance(exc, OSError)
                    and exc.errno in (errno.ENOSPC, errno.EACCES, errno.EROFS)
                ):
                    code = "storage_unavailable"
                else:
                    code = "request_failed"
                print(json.dumps({"error": code}, ensure_ascii=False))
                return 1
            print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
            return 0
        if args.command == "schema":
            assert service is not None
            schema_service = cast(CopilotService, service)
            print(json.dumps(schema_service.schema(), ensure_ascii=False, indent=2))
            return 0
        if args.command == "mcp":
            assert service is not None
            mcp_service = cast(CopilotService, service)
            run_stdio(mcp_service)
            return 0
        if args.command == "serve":
            server = create_server(
                service, host=args.host, port=args.port,
                bearer_token=os.environ.get(args.bearer_token_env),
                tls_certfile=args.tls_certfile, tls_keyfile=args.tls_keyfile,
                identity_registry=identity_registry,
                allow_insecure_container_bind=args.allow_insecure_container_bind,
                trusted_client_cidrs=tuple(args.trusted_client_cidr),
            )
            logging.basicConfig(level=logging.INFO, format="%(message)s")
            serve_thread = Thread(
                target=server.serve_forever, name="d2d-rest-acceptor", daemon=True
            )
            previous_sigint = signal.signal(signal.SIGINT, signal.default_int_handler)
            previous_sigterm = signal.signal(signal.SIGTERM, signal.default_int_handler)
            try:
                serve_thread.start()
                scheme = "https" if args.tls_certfile else "http"
                print(f"REST API listening on {scheme}://{args.host}:{args.port}")
                while serve_thread.is_alive():
                    serve_thread.join(timeout=0.5)
            except KeyboardInterrupt:
                pass
            finally:
                signal.signal(signal.SIGINT, signal.SIG_IGN)
                signal.signal(signal.SIGTERM, signal.SIG_IGN)
                try:
                    if serve_thread.is_alive():
                        server.shutdown()
                        serve_thread.join(timeout=5.0)
                    drained = (
                        not serve_thread.is_alive()
                        and server.wait_for_idle(args.shutdown_drain_warning_seconds)
                    )
                    if not drained:
                        logging.getLogger("d2d.shutdown").warning(
                            json.dumps({
                                "event": "shutdown_drain_exceeded_warning_threshold",
                                "active_requests": server.active_handlers,
                                "warning_after_seconds": args.shutdown_drain_warning_seconds,
                                "policy": "wait_for_requests_before_closing_service",
                            }, separators=(",", ":"))
                        )
                    # ThreadingHTTPServer.server_close joins non-daemon request
                    # threads. Keep this after the warning so slow requests are
                    # observable, but never close shared stores under live handlers.
                    server.server_close()
                finally:
                    signal.signal(signal.SIGINT, previous_sigint)
                    signal.signal(signal.SIGTERM, previous_sigterm)
            return 0 if drained else 1
    except Exception as exc:
        if args.storage_backend == "postgres" and args.command in {"query", "schema", "serve"}:
            if type(exc).__name__ == "StaleOwnerError":
                print(json.dumps({"error": "storage_busy"}, ensure_ascii=False))
                return 1
            if type(exc).__module__.startswith("psycopg") or (
                isinstance(exc, RuntimeError)
                and "PostgreSQL storage requires psycopg" in str(exc)
            ):
                print(json.dumps({"error": "storage_unavailable"}, ensure_ascii=False))
                return 1
        raise
    finally:
        try:
            if service is not None:
                service.close()
        finally:
            if worker_event_log_configured:
                close_worker_event_log()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())

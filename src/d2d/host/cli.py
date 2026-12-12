"""CLI commands for bootstrapping and serving the local reference host."""

from __future__ import annotations

import getpass
import json
import os
import stat
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from d2d.engine import Engine, EngineConfig, ExecutionBudget
from d2d.host.auth import HostAuthConfigurationError, LocalAuthStore
from d2d.host.http import create_reference_server
from d2d.tenant_runtime import TenantProcessLock


def run_host_command(args: Any) -> int:
    if args.host_action == "bootstrap":
        return _bootstrap(args)
    if args.host_action == "serve":
        return _serve(args)
    raise ValueError("unsupported host action")


def _bootstrap(args: Any) -> int:
    root = _validate_tenant_root(args.tenant_root, (Path(args.auth_db),))
    auth_db = _resolve_tenant_path(root, Path(args.auth_db))
    store = LocalAuthStore(auth_db, tenant_id=args.tenant_id)
    if getattr(args, "password_stdin", False):
        password = sys.stdin.readline().rstrip("\\r\\n")
        confirmation = sys.stdin.readline().rstrip("\\r\\n")
        if not password or not confirmation:
            raise ValueError("password and confirmation must each be supplied on stdin")
    else:
        password = getpass.getpass("Initial administrator password: ")
        confirmation = getpass.getpass("Confirm administrator password: ")
    if password != confirmation:
        raise ValueError("password confirmation does not match")
    user = store.create_first_admin(args.username, password)
    print(
        json.dumps(
            {
                "tenant_id": user.tenant_id,
                "username": user.username,
                "user_id": user.user_id,
                "active": user.active,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def _serve(args: Any) -> int:
    if sys.platform != "linux":
        raise RuntimeError("d2d host serve requires Linux tenant-process fencing")
    if args.host != "127.0.0.1" and not (
        args.host == "0.0.0.0" and args.allow_container_bind
    ):
        raise ValueError("non-loopback host binds require --allow-container-bind")
    if isinstance(args.port, bool) or not 1 <= args.port <= 65535:
        raise ValueError("port must be between 1 and 65535")

    root = _validate_tenant_root(
        args.tenant_root,
        (
            Path(args.auth_db),
            Path(args.catalog),
            args.evidence_db,
            args.history_db,
            args.trace_db,
            args.journal_archive_dir,
        ),
    )
    auth_db = _resolve_tenant_path(root, Path(args.auth_db))
    catalog = _resolve_tenant_path(root, args.catalog)
    evidence_db = (
        _resolve_tenant_path(root, args.evidence_db)
        if args.evidence_db is not None
        else None
    )
    history_db = (
        _resolve_tenant_path(root, args.history_db)
        if args.history_db is not None
        else None
    )
    trace_db = (
        _resolve_tenant_path(root, args.trace_db)
        if args.trace_db is not None
        else None
    )
    journal_archive_dir = (
        _resolve_tenant_path(root, args.journal_archive_dir)
        if args.journal_archive_dir is not None
        else None
    )
    process_lock = TenantProcessLock(root)
    engine: Engine | None = None
    server = None
    try:
        auth_store = LocalAuthStore(auth_db, tenant_id=args.tenant_id)
        if not auth_store.is_bootstrapped():
            raise HostAuthConfigurationError(
                "run d2d host bootstrap before starting the reference host"
            )

        budget = ExecutionBudget(
            max_execution_seconds=args.max_execution_seconds,
            max_rows=args.max_rows,
            max_output_bytes=args.max_output_bytes,
        )
        config = EngineConfig(
            catalog_path=str(catalog),
            evidence_path=str(evidence_db) if evidence_db is not None else None,
            history_path=str(history_db) if history_db is not None else None,
            trace_path=str(trace_db) if trace_db is not None else None,
            journal_archive_dir=(
                str(journal_archive_dir) if journal_archive_dir is not None else None
            ),
            history_max_records=args.history_max_records,
            provider=args.provider,
            model=args.model,
            ollama_timeout_seconds=args.ollama_timeout_seconds,
            isolated_worker=args.isolated_worker,
            sandbox_image=args.sandbox_image,
            tenant_id=args.tenant_id,
            max_budget=budget,
        )
        engine = Engine.open(config)
        server = create_reference_server(
            engine,
            auth_store,
            host=args.host,
            port=args.port,
            budget=budget,
            public_origin=args.public_origin,
            allow_container_bind=args.allow_container_bind,
        )
        print(f"Authenticated browser host listening on {server.allowed_origin}")
        server.serve_forever()
    except KeyboardInterrupt:
        return 0
    finally:
        try:
            if server is not None:
                server.server_close()
        finally:
            try:
                if engine is not None:
                    engine.close()
            finally:
                process_lock.close()
    return 0


def _resolve_tenant_path(root: Path, configured: Path) -> Path:
    """Resolve a configured host data path beneath its validated tenant root."""
    candidate = configured.expanduser()
    if not candidate.is_absolute():
        candidate = root / candidate
    return Path(os.path.abspath(candidate))


def _validate_tenant_root(
    root_value: Path,
    managed_paths: Sequence[Path | None],
) -> Path:
    raw_root = Path(os.path.abspath(root_value.expanduser()))
    cursor = Path(raw_root.anchor)
    for part in raw_root.parts[1:]:
        cursor = cursor / part
        if cursor.is_symlink():
            raise PermissionError("tenant root must not contain symlink components")
    root = raw_root.resolve(strict=True)
    metadata = root.stat()
    if (
        not stat.S_ISDIR(metadata.st_mode)
        or metadata.st_uid != os.getuid()
        or (stat.S_IMODE(metadata.st_mode) & 0o022) != 0
    ):
        raise PermissionError(
            "tenant root must be a service-owned directory not writable by group or others"
        )

    for configured in managed_paths:
        if configured is None:
            continue
        candidate = configured.expanduser()
        if not candidate.is_absolute():
            candidate = root / candidate
        lexical = Path(os.path.abspath(candidate))
        try:
            relative = lexical.relative_to(root)
        except ValueError as exc:
            raise ValueError("all host data paths must be beneath --tenant-root") from exc
        current = root
        for part in relative.parts:
            current = current / part
            if current.is_symlink():
                raise ValueError("host data paths must not traverse symlinks")
        resolved = lexical.resolve(strict=False)
        if not resolved.is_relative_to(root):
            raise ValueError("all resolved host data paths must remain beneath --tenant-root")
    return root

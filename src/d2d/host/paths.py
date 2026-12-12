"""Protected tenant-root path validation shared by host transports."""

from __future__ import annotations

import os
import stat
from collections.abc import Sequence
from pathlib import Path


def resolve_tenant_path(root: Path, configured: Path) -> Path:
    """Resolve a configured data path beneath an already validated tenant root."""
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
    return resolved


def validate_tenant_root(
    root_value: Path,
    managed_paths: Sequence[Path | None],
) -> Path:
    """Validate ownership, write permissions, symlink-free path, and managed descendants."""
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
        if configured is not None:
            resolve_tenant_path(root, configured)
    return root

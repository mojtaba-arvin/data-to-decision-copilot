"""Read-only, tenant-root-bounded logical storage usage accounting."""
from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Any


def _safe_relative(root: Path, raw: str | Path, label: str) -> Path:
    relative = Path(raw)
    if relative.is_absolute() or not relative.parts or any(
        part in {"", ".", ".."} for part in relative.parts
    ):
        raise ValueError(f"{label} must be a safe relative path beneath the tenant root")
    candidate = root / relative
    current = root
    for part in relative.parts:
        current = current / part
        try:
            mode = current.lstat().st_mode
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(mode):
            raise ValueError(f"{label} contains a symlink; usage measurement refused")
    resolved = candidate.resolve(strict=False)
    if not resolved.is_relative_to(root):
        raise ValueError(f"{label} escapes the tenant root")
    return candidate


def _measure(path: Path, label: str) -> tuple[int, int, bool]:
    """Return logical bytes, regular-file count, and existence without following links."""
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        return 0, 0, False
    if stat.S_ISLNK(metadata.st_mode):
        raise ValueError(f"{label} is a symlink; usage measurement refused")
    if stat.S_ISREG(metadata.st_mode):
        return metadata.st_size, 1, True
    if not stat.S_ISDIR(metadata.st_mode):
        raise ValueError(f"{label} is not a regular file or directory")

    total_bytes = 0
    file_count = 0
    pending = [path]
    while pending:
        directory = pending.pop()
        try:
            with os.scandir(directory) as scan:
                entries = sorted(scan, key=lambda entry: entry.name)
            for entry in entries:
                entry_path = Path(entry.path)
                item = entry.stat(follow_symlinks=False)
                if stat.S_ISLNK(item.st_mode):
                    raise ValueError(f"{label} contains a symlink; usage measurement refused")
                if stat.S_ISDIR(item.st_mode):
                    pending.append(entry_path)
                elif stat.S_ISREG(item.st_mode):
                    total_bytes += item.st_size
                    file_count += 1
                else:
                    raise ValueError(f"{label} contains a non-regular filesystem entry")
        except OSError as exc:
            raise ValueError(f"{label} could not be measured completely") from exc
    return total_bytes, file_count, True


def inspect_tenant_usage(
    root: str | Path,
    artifacts: dict[str, str | Path],
) -> dict[str, Any]:
    """Measure logical bytes for explicit artifact paths confined to one tenant root.

    Missing artifacts are reported as zero and exists=false. Symlinks,
    special files, traversal, and incomplete directory walks fail closed.
    The report measures logical file lengths, not allocated blocks, deduplicated
    storage, filesystem overhead, or a reservation guarantee.
    """
    supplied_root = Path(root).expanduser()
    if not supplied_root.is_absolute():
        raise ValueError("tenant root must be an absolute directory")
    if any(component.is_symlink() for component in reversed((*supplied_root.parents, supplied_root))):
        raise ValueError("tenant root must not contain symlink components")
    if not supplied_root.exists() or not supplied_root.is_dir():
        raise ValueError("tenant root must be an existing non-symlink directory")
    tenant_root = supplied_root.resolve(strict=True)

    items: list[dict[str, object]] = []
    total_bytes = 0
    total_files = 0
    for name, raw_path in artifacts.items():
        if not name or not isinstance(name, str):
            raise ValueError("artifact names must be non-empty strings")
        path = _safe_relative(tenant_root, raw_path, name)
        size, count, exists = _measure(path, name)
        items.append({
            "artifact": name,
            "path": str(Path(raw_path)),
            "exists": exists,
            "logical_bytes": size,
            "regular_file_count": count,
        })
        total_bytes += size
        total_files += count

    return {
        "schema_version": 1,
        "measurement": "logical_file_bytes",
        "tenant_root": str(tenant_root),
        "total_logical_bytes": total_bytes,
        "total_regular_files": total_files,
        "artifacts": items,
        "limitations": [
            "Logical file lengths; allocated blocks and filesystem metadata are excluded.",
            "Hard-linked files are counted once per configured path and may be double-counted.",
            "A point-in-time measurement is not a storage reservation or quota enforcement.",
        ],
    }

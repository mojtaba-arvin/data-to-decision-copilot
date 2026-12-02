#!/usr/bin/env python3
"""Reject repository-only files from the wheel and source distribution."""

from __future__ import annotations

import sys
import tarfile
import zipfile
from pathlib import Path, PurePosixPath

FORBIDDEN_PARTS = {
    ".git",
    ".github",
    ".venv",
    "__pycache__",
    "benchmarks",
    "docs",
    "examples",
    "tests",
    "website",
    "node_modules",
}
PACKAGE_PREFIX = "d2d/"
WEB_ASSET = "d2d/web/index.html"


def parts(name: str) -> tuple[str, ...]:
    return tuple(part for part in PurePosixPath(name).parts if part not in ("", "."))


def reject_repository_files(names: list[str], artifact: Path) -> None:
    leaked = [
        name for name in names
        if FORBIDDEN_PARTS.intersection(parts(name))
    ]
    if leaked:
        sample = "\\n".join(f"  - {name}" for name in leaked[:30])
        raise SystemExit(f"{artifact.name} leaks repository-only files:\\n{sample}")


def check_wheel(path: Path) -> None:
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
    reject_repository_files(names, path)
    if "d2d/__init__.py" not in names:
        raise SystemExit(f"{path.name} does not contain d2d/__init__.py")
    if WEB_ASSET not in names:
        raise SystemExit(f"{path.name} is missing the browser asset {WEB_ASSET}")
    unexpected = [
        name for name in names
        if name and not name.startswith(PACKAGE_PREFIX) and ".dist-info/" not in name
    ]
    if unexpected:
        raise SystemExit(f"{path.name} has unexpected top-level entries: {unexpected[:20]}")
    print(f"PASS {path.name}: {len(names)} entries; package and dist-info only")


def check_sdist(path: Path) -> None:
    with tarfile.open(path, "r:gz") as archive:
        names = [item.name for item in archive.getmembers() if item.isfile()]
    reject_repository_files(names, path)
    required = ("README.md", "LICENSE", "SECURITY.md", "pyproject.toml", "CHANGELOG.md")
    missing = [
        filename for filename in required
        if not any(name.endswith("/" + filename) for name in names)
    ]
    if missing:
        raise SystemExit(f"{path.name} is missing source metadata: {missing}")
    if not any(name.endswith("/src/d2d/__init__.py") for name in names):
        raise SystemExit(f"{path.name} does not contain the d2d package source")
    if not any(name.endswith("/src/d2d/web/index.html") for name in names):
        raise SystemExit(f"{path.name} is missing the browser asset")
    print(f"PASS {path.name}: {len(names)} files; source package and metadata present")


def main() -> int:
    directory = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("dist")
    if not directory.is_dir():
        raise SystemExit(f"Distribution directory does not exist: {directory}")
    wheels = sorted(directory.glob("*.whl"))
    sdists = sorted(directory.glob("*.tar.gz"))
    if len(wheels) != 1 or len(sdists) != 1:
        raise SystemExit(
            f"Expected exactly one wheel and one .tar.gz sdist; "
            f"found {len(wheels)} wheel(s), {len(sdists)} sdist(s)"
        )
    check_wheel(wheels[0])
    check_sdist(sdists[0])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

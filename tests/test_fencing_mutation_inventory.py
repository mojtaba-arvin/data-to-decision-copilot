from __future__ import annotations

import ast
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
STORAGE_DIRECTORY = REPOSITORY_ROOT / "src" / "d2d" / "storage"
INVENTORY_PATH = (
    REPOSITORY_ROOT / "docs" / "operations" / "fencing-mutation-path-inventory.md"
)
MUTATION_NAMES = ("append", "publish", "stage")
MUTATION_PREFIXES = (
    "append_",
    "acquire_",
    "backup_",
    "cleanup_",
    "create_",
    "delete_",
    "fail_",
    "import_",
    "initialize_",
    "migrate_",
    "publish_",
    "reconcile_",
    "record_",
    "remove_",
    "renew_",
    "restore_",
    "rotate_",
    "stage_",
    "update_",
    "write_",
)


def _storage_modules() -> list[Path]:
    return sorted(
        path
        for path in STORAGE_DIRECTORY.glob("*.py")
        if path.name != "__init__.py"
    )


def _mutation_entry_points(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    entries: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            for member in node.body:
                if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)) and (
                    (
                    member.name in MUTATION_NAMES
                    or member.name.startswith(MUTATION_PREFIXES)
                )
                ):
                    entries.add(f"{node.name}.{member.name}")
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and (
            (
                node.name in MUTATION_NAMES
                or node.name.startswith(MUTATION_PREFIXES)
            )
        ):
            entries.add(node.name)
    return entries


def test_every_storage_module_is_classified_in_the_fencing_inventory() -> None:
    inventory = INVENTORY_PATH.read_text(encoding="utf-8")
    modules = _storage_modules()

    assert modules, "the storage package must contain at least one Python module"
    missing = [
        path.relative_to(REPOSITORY_ROOT).as_posix()
        for path in modules
        if f"`{path.relative_to(REPOSITORY_ROOT).as_posix()}`" not in inventory
    ]

    assert not missing, (
        "Classify every storage module in "
        "docs/operations/fencing-mutation-path-inventory.md; missing: "
        + ", ".join(missing)
    )


def test_storage_mutation_entry_points_are_classified_in_the_inventory() -> None:
    inventory = INVENTORY_PATH.read_text(encoding="utf-8")
    entries = {
        entry
        for path in _storage_modules()
        for entry in _mutation_entry_points(path)
    }
    missing = sorted(
        entry for entry in entries if f"`{entry}()`" not in inventory
    )

    assert not missing, (
        "Classify every mutation-named storage entry point and its fencing "
        "boundary in docs/operations/fencing-mutation-path-inventory.md; "
        "missing: "
        + ", ".join(missing)
    )

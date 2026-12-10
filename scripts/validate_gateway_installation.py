#!/usr/bin/env python3
"""Validate the destination-side GitHub Agent Gateway installation.

This is deliberately read-only. Bootstrap/Gateway own installation and migration;
this command only verifies the three canonical files after an authorized Apply.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

GATEWAY_REPOSITORY = "mojtaba-arvin/github-agent-gateway"
GATEWAY_REPOSITORY_ID = 1485549376
GATEWAY_APP_ID = 6081322
GATEWAY_VISIBILITY = "public"
GATEWAY_CONFIG = Path(".github/agent-gateway.json")
SKILL_LOCK = Path(".github/agent-gateway-skill.json")
CAPABILITY_CATALOG = Path(".github/agent-capabilities.md")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
SENSITIVE_KEYS = {
    "token", "access_token", "private_key", "private_key_pem", "jwt",
    "installation_id", "installation_token", "pat",
}


class GatewayInstallationError(ValueError):
    """The target Gateway installation is incomplete or inconsistent."""


def _reject_secrets(value: Any, path: str = "$") -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            if str(key).casefold() in SENSITIVE_KEYS:
                raise GatewayInstallationError(f"credential-bearing field is forbidden: {path}.{key}")
            _reject_secrets(child, f"{path}.{key}")
    elif isinstance(value, list):
        for index, child in enumerate(value):
            _reject_secrets(child, f"{path}[{index}]")


def _read_json(root: Path, relative: Path) -> dict[str, Any]:
    try:
        value = json.loads((root / relative).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise GatewayInstallationError(f"{relative.as_posix()} is missing or invalid JSON") from exc
    if not isinstance(value, dict):
        raise GatewayInstallationError(f"{relative.as_posix()} must contain a JSON object")
    _reject_secrets(value, relative.as_posix())
    return value


def validate_gateway_installation(root: Path, *, require_installed: bool = False) -> str:
    """Return ABSENT or READY; raise on partial, stale, or contradictory state."""
    paths = (GATEWAY_CONFIG, SKILL_LOCK, CAPABILITY_CATALOG)
    present = tuple((root / path).is_file() for path in paths)
    if not any(present):
        if require_installed:
            raise GatewayInstallationError("Gateway installation is absent; post-Apply acceptance requires all three files")
        return "ABSENT"
    if not all(present):
        missing = [path.as_posix() for path, exists in zip(paths, present, strict=True) if not exists]
        raise GatewayInstallationError("partial Gateway installation; missing: " + ", ".join(missing))

    config = _read_json(root, GATEWAY_CONFIG)
    required_config = {
        "schema_version": 1,
        "gateway_repository": GATEWAY_REPOSITORY,
        "gateway_repository_id": GATEWAY_REPOSITORY_ID,
        "gateway_app_id": GATEWAY_APP_ID,
        "gateway_visibility": GATEWAY_VISIBILITY,
    }
    for key, expected in required_config.items():
        if config.get(key) != expected or type(config.get(key)) is not type(expected):
            raise GatewayInstallationError(f"Gateway configuration has an unexpected {key}")
    gateway_ref = config.get("gateway_ref")
    skill_version = config.get("gateway_skill_version")
    if not isinstance(gateway_ref, str) or not SHA_RE.fullmatch(gateway_ref):
        raise GatewayInstallationError("gateway_ref must be a full immutable lowercase commit SHA")
    if not isinstance(skill_version, str) or not skill_version.strip():
        raise GatewayInstallationError("gateway_skill_version must be non-empty")

    lock = _read_json(root, SKILL_LOCK)
    expected_lock = {
        "schema_version": 1,
        "document_type": "gateway_agent_skill_lock",
        "skill": "github-agent-gateway",
        "version": skill_version,
    }
    for key, expected in expected_lock.items():
        if lock.get(key) != expected or type(lock.get(key)) is not type(expected):
            raise GatewayInstallationError(f"Gateway Skill lock has an unexpected {key}")
    source = lock.get("source")
    if not isinstance(source, dict):
        raise GatewayInstallationError("Gateway Skill lock source must be an object")
    expected_source = {
        "repository_config": GATEWAY_CONFIG.as_posix(),
        "repository_field": "gateway_repository",
        "ref_field": "gateway_ref",
        "ref": gateway_ref,
        "path": "skills/github-agent-gateway/SKILL.md",
        "version_file": "VERSION",
    }
    for key, expected in expected_source.items():
        if source.get(key) != expected:
            raise GatewayInstallationError(f"Gateway Skill lock source.{key} disagrees with Gateway configuration")

    catalog = (root / CAPABILITY_CATALOG).read_text(encoding="utf-8")
    if not catalog.strip() or not catalog.startswith("# "):
        raise GatewayInstallationError("Capability Catalog must be a non-empty Markdown document with a top-level title")
    required_contract_markers = (
        "## Central Gateway control plane",
        "### GH-022",
        GATEWAY_CONFIG.as_posix(),
        SKILL_LOCK.as_posix(),
    )
    missing_markers = [marker for marker in required_contract_markers if marker not in catalog]
    if missing_markers:
        raise GatewayInstallationError(
            "Capability Catalog is missing Gateway contract sections: " + ", ".join(missing_markers)
        )
    # Local sections and operator customizations are intentionally allowed. This
    # validator checks required contract presence, not byte equality with a template.
    return "READY"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="repository checkout root")
    parser.add_argument(
        "--require-installed",
        action="store_true",
        help="fail when the three Gateway files have not yet been applied",
    )
    args = parser.parse_args()
    try:
        status = validate_gateway_installation(args.root, require_installed=args.require_installed)
    except GatewayInstallationError as exc:
        print(f"GATEWAY_INSTALLATION=BLOCKED: {exc}", file=sys.stderr)
        return 1
    print(f"GATEWAY_INSTALLATION={status}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

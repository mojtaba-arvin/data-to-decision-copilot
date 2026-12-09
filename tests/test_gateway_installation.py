from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.validate_gateway_installation import (
    CAPABILITY_CATALOG,
    GATEWAY_APP_ID,
    GATEWAY_CONFIG,
    GATEWAY_REPOSITORY,
    GATEWAY_REPOSITORY_ID,
    GATEWAY_VISIBILITY,
    SKILL_LOCK,
    GatewayInstallationError,
    validate_gateway_installation,
)


PIN = "a" * 40
VERSION = "0.1.0-dev.9"


def _write_installation(root: Path, *, custom_section: str = "## Local operator policy\n\nKeep this local policy.\n") -> None:
    config = {
        "schema_version": 1,
        "gateway_repository": GATEWAY_REPOSITORY,
        "gateway_repository_id": GATEWAY_REPOSITORY_ID,
        "gateway_app_id": GATEWAY_APP_ID,
        "gateway_visibility": GATEWAY_VISIBILITY,
        "gateway_ref": PIN,
        "gateway_skill_version": VERSION,
    }
    lock = {
        "schema_version": 1,
        "document_type": "gateway_agent_skill_lock",
        "skill": "github-agent-gateway",
        "source": {
            "repository_config": GATEWAY_CONFIG.as_posix(),
            "repository_field": "gateway_repository",
            "ref_field": "gateway_ref",
            "ref": PIN,
            "path": "skills/github-agent-gateway/SKILL.md",
            "version_file": "VERSION",
        },
        "version": VERSION,
    }
    (root / GATEWAY_CONFIG).parent.mkdir(parents=True, exist_ok=True)
    (root / GATEWAY_CONFIG).write_text(json.dumps(config), encoding="utf-8")
    (root / SKILL_LOCK).write_text(json.dumps(lock), encoding="utf-8")
    (root / CAPABILITY_CATALOG).write_text(
        "# Target Repository GitHub Agent Capabilities\n\n"
        "## Central Gateway control plane\n\n"
        "### GH-022\n\n"
        f"Gateway locator: {GATEWAY_CONFIG.as_posix()}\n"
        f"Skill lock: {SKILL_LOCK.as_posix()}\n\n"
        + custom_section,
        encoding="utf-8",
    )


def test_all_three_files_absent_is_not_misreported_as_ready(tmp_path: Path) -> None:
    assert validate_gateway_installation(tmp_path) == "ABSENT"
    with pytest.raises(GatewayInstallationError, match="absent"):
        validate_gateway_installation(tmp_path, require_installed=True)


def test_partial_installation_is_blocked(tmp_path: Path) -> None:
    (tmp_path / GATEWAY_CONFIG).parent.mkdir(parents=True)
    (tmp_path / GATEWAY_CONFIG).write_text("{}", encoding="utf-8")
    with pytest.raises(GatewayInstallationError, match="partial"):
        validate_gateway_installation(tmp_path)


def test_valid_installation_preserves_and_accepts_local_catalog_sections(tmp_path: Path) -> None:
    _write_installation(tmp_path, custom_section="## Locally managed capabilities\n\nCustom routing stays here.\n")
    assert validate_gateway_installation(tmp_path, require_installed=True) == "READY"
    catalog = (tmp_path / CAPABILITY_CATALOG).read_text(encoding="utf-8")
    assert "Custom routing stays here." in catalog


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("gateway_repository", "attacker/gateway", "gateway_repository"),
        ("gateway_repository_id", 1, "gateway_repository_id"),
        ("gateway_app_id", 1, "gateway_app_id"),
        ("gateway_visibility", "private", "gateway_visibility"),
        ("gateway_ref", "main", "gateway_ref"),
        ("gateway_skill_version", "", "gateway_skill_version"),
    ],
)
def test_invalid_gateway_locator_is_rejected(
    tmp_path: Path, field: str, value: object, message: str
) -> None:
    _write_installation(tmp_path)
    config_path = tmp_path / GATEWAY_CONFIG
    config = json.loads(config_path.read_text(encoding="utf-8"))
    config[field] = value
    config_path.write_text(json.dumps(config), encoding="utf-8")
    with pytest.raises(GatewayInstallationError, match=message):
        validate_gateway_installation(tmp_path)


def test_skill_lock_must_match_configured_immutable_ref(tmp_path: Path) -> None:
    _write_installation(tmp_path)
    lock_path = tmp_path / SKILL_LOCK
    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    lock["source"]["ref"] = "b" * 40
    lock_path.write_text(json.dumps(lock), encoding="utf-8")
    with pytest.raises(GatewayInstallationError, match="source.ref"):
        validate_gateway_installation(tmp_path)


def test_credential_material_is_never_allowed_in_target_configuration(tmp_path: Path) -> None:
    _write_installation(tmp_path)
    config_path = tmp_path / GATEWAY_CONFIG
    config = json.loads(config_path.read_text(encoding="utf-8"))
    config["installation_token"] = "must-not-be-committed"
    config_path.write_text(json.dumps(config), encoding="utf-8")
    with pytest.raises(GatewayInstallationError, match="credential-bearing"):
        validate_gateway_installation(tmp_path)


def test_capability_catalog_must_include_contract_but_may_contain_custom_content(tmp_path: Path) -> None:
    _write_installation(tmp_path)
    path = tmp_path / CAPABILITY_CATALOG
    path.write_text("# Local catalog\n\nOnly local content.\n", encoding="utf-8")
    with pytest.raises(GatewayInstallationError, match="missing Gateway contract"):
        validate_gateway_installation(tmp_path)

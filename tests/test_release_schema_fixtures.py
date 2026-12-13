from __future__ import annotations

import hashlib
import json
from importlib.metadata import version
from pathlib import Path
from typing import cast

import pytest

from d2d.release_fixtures import capture_fixtures


def test_captures_versioned_fixtures_from_installed_release(tmp_path: Path) -> None:
    output = tmp_path / "fixtures"
    manifest = capture_fixtures(
        output,
        release_tag=f"v{version('data-to-decision-copilot')}",
        source_commit="a" * 40,
    )
    assert manifest["package_version"] == version("data-to-decision-copilot")
    fixtures = cast(dict[str, dict[str, object]], manifest["fixtures"])
    assert set(fixtures) == {
        "evidence.sqlite", "decision-trace.sqlite", "query-history.sqlite",
    }
    for name, metadata in fixtures.items():
        assert (output / name).is_file()
        assert len(str(metadata["sha256"])) == 64
        assert metadata["records"] == 1
        assert metadata["schema_version"] == 1
    stored = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    assert stored == manifest


def test_refuses_to_overwrite_existing_fixture_directory(tmp_path: Path) -> None:
    output = tmp_path / "fixtures"
    output.mkdir()
    (output / "keep.txt").write_text("preserve", encoding="utf-8")
    with pytest.raises(FileExistsError, match="already exists"):
        capture_fixtures(
            output,
            release_tag=f"v{version('data-to-decision-copilot')}",
            source_commit="a" * 40,
        )
    assert (output / "keep.txt").read_text(encoding="utf-8") == "preserve"


def test_rejects_tag_that_does_not_match_installed_package(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="does not match"):
        capture_fixtures(
            tmp_path / "fixtures",
            release_tag=f"v{version('data-to-decision-copilot')}-mismatch",
            source_commit="a" * 40,
        )


def test_rejects_non_full_source_commit(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="full lowercase 40-character"):
        capture_fixtures(
            tmp_path / "fixtures",
            release_tag=f"v{version('data-to-decision-copilot')}",
            source_commit="not-a-full-commit",
        )



def test_manifest_binds_fixture_capture_to_release_wheel_and_source_commit(
    tmp_path: Path,
) -> None:
    wheel = tmp_path / "data_to_decision_copilot-0.1.0-py3-none-any.whl"
    wheel_bytes = b"immutable-release-wheel-fixture"
    wheel.write_bytes(wheel_bytes)
    source_commit = "a" * 40

    manifest = capture_fixtures(
        tmp_path / "fixtures",
        release_tag=f"v{version('data-to-decision-copilot')}",
        source_commit=source_commit,
        wheel_path=wheel,
    )

    assert manifest["source_commit"] == source_commit
    assert manifest["wheel_sha256"] == hashlib.sha256(wheel_bytes).hexdigest()
    assert manifest["fixture_kind"] == "synthetic release-owned schema and migration baseline"

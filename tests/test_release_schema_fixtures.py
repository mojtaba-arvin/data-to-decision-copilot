from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.capture_release_schema_fixtures import capture_fixtures


def test_captures_versioned_fixtures_from_installed_release(tmp_path: Path) -> None:
    output = tmp_path / "fixtures"
    manifest = capture_fixtures(output, release_tag="v0.1.0")
    assert manifest["package_version"] == "0.1.0"
    fixtures = manifest["fixtures"]
    assert isinstance(fixtures, dict)
    assert set(fixtures) == {
        "evidence.sqlite", "decision-trace.sqlite", "query-history.sqlite",
    }
    for name, metadata in fixtures.items():
        assert (output / name).is_file()
        assert isinstance(metadata, dict)
        assert len(metadata["sha256"]) == 64
        assert metadata["records"] == 1
        assert metadata["schema_version"] == 1
    stored = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    assert stored == manifest


def test_refuses_to_overwrite_existing_fixture_directory(tmp_path: Path) -> None:
    output = tmp_path / "fixtures"
    output.mkdir()
    (output / "keep.txt").write_text("preserve", encoding="utf-8")
    with pytest.raises(FileExistsError, match="not empty"):
        capture_fixtures(output, release_tag="v0.1.0")
    assert (output / "keep.txt").read_text(encoding="utf-8") == "preserve"


def test_rejects_tag_that_does_not_match_installed_package(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="does not match"):
        capture_fixtures(tmp_path / "fixtures", release_tag="v9.9.9")

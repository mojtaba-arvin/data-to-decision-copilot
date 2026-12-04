from __future__ import annotations

import io
import json
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path


def _metadata(name: str, version: str) -> bytes:
    return (
        "Metadata-Version: 2.3\n"
        f"Name: {name}\n"
        f"Version: {version}\n"
        "Requires-Dist: pydantic>=2.10,<3\n"
        "Requires-Dist: duckdb>=1.2,<2\n"
        "\n"
    ).encode()


def _dist(directory: Path, *, sdist_version: str = "1.2.3") -> None:
    directory.mkdir()
    with zipfile.ZipFile(directory / "data_to_decision_copilot-1.2.3-py3-none-any.whl", "w") as archive:
        archive.writestr(
            "data_to_decision_copilot-1.2.3.dist-info/METADATA",
            _metadata("data-to-decision-copilot", "1.2.3"),
        )
    source = directory / "data_to_decision_copilot-1.2.3.tar.gz"
    with tarfile.open(source, "w:gz") as archive:
        payload = _metadata("data-to-decision-copilot", sdist_version)
        info = tarfile.TarInfo("data_to_decision_copilot-1.2.3/PKG-INFO")
        info.size = len(payload)
        archive.addfile(info, io.BytesIO(payload))


def _run_sbom(dist: Path, output: Path, *, release_tag: str = "v1.2.3") -> subprocess.CompletedProcess[str]:
    script = Path(__file__).parents[1] / "scripts" / "generate_release_sbom.py"
    return subprocess.run(
        [
            sys.executable,
            str(script),
            "--dist", str(dist),
            "--output", str(output),
            "--release-tag", release_tag,
            "--source-commit", "a" * 40,
            "--repository", "mojtaba-arvin/data-to-decision-copilot",
        ],
        capture_output=True,
        text=True,
        check=False,
    )


def test_sbom_binds_exact_wheel_sdist_and_direct_dependencies(tmp_path: Path) -> None:
    dist = tmp_path / "dist"
    _dist(dist)
    output = tmp_path / "sbom.json"
    result = _run_sbom(dist, output)
    assert result.returncode == 0, result.stderr
    document = json.loads(output.read_text(encoding="utf-8"))
    rendered = json.dumps(document)
    assert document["bomFormat"] == "CycloneDX"
    assert document["specVersion"] == "1.6"
    assert "pkg:pypi/pydantic" in rendered
    assert "pkg:pypi/duckdb" in rendered
    assert '"d2d:artifact-role", "value": "wheel"' in rendered
    assert '"d2d:artifact-role", "value": "sdist"' in rendered
    assert "a" * 40 in rendered
    assert "not a resolved transitive environment" in rendered


def test_sbom_rejects_wheel_sdist_version_mismatch(tmp_path: Path) -> None:
    dist = tmp_path / "dist"
    _dist(dist, sdist_version="1.2.2")
    result = _run_sbom(dist, tmp_path / "sbom.json")
    assert result.returncode != 0
    assert "wheel and sdist package versions do not match" in result.stderr


def test_sbom_rejects_tag_package_version_mismatch(tmp_path: Path) -> None:
    dist = tmp_path / "dist"
    _dist(dist)
    result = _run_sbom(dist, tmp_path / "sbom.json", release_tag="v1.2.4")
    assert result.returncode != 0
    assert "release tag does not match built package version" in result.stderr


def test_sbom_requires_exactly_one_wheel_and_sdist(tmp_path: Path) -> None:
    dist = tmp_path / "dist"
    dist.mkdir()
    result = _run_sbom(dist, tmp_path / "sbom.json")
    assert result.returncode != 0
    assert "exactly one wheel and one .tar.gz sdist" in result.stderr

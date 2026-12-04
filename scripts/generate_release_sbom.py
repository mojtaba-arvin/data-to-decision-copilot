"""Generate a CycloneDX SBOM from the exact built wheel and sdist metadata."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import tarfile
import zipfile
from email.parser import BytesParser
from pathlib import Path

_TAG = re.compile(r"^v([0-9]+\.[0-9]+\.[0-9]+)$")
_COMMIT = re.compile(r"^[0-9a-f]{40,64}$")
_REQUIREMENT = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _wheel_metadata(path: Path):
    with zipfile.ZipFile(path) as archive:
        matches = [name for name in archive.namelist() if name.endswith(".dist-info/METADATA")]
        if len(matches) != 1:
            raise ValueError(f"{path.name} must contain exactly one wheel METADATA file")
        return BytesParser().parsebytes(archive.read(matches[0]))


def _sdist_metadata(path: Path):
    with tarfile.open(path, "r:gz") as archive:
        matches = [
            member for member in archive.getmembers()
            if member.isfile() and member.name.endswith("/PKG-INFO")
        ]
        if len(matches) != 1:
            raise ValueError(f"{path.name} must contain exactly one PKG-INFO file")
        stream = archive.extractfile(matches[0])
        if stream is None:
            raise ValueError(f"{path.name} PKG-INFO could not be read")
        return BytesParser().parsebytes(stream.read())


def _normalized_name(value: str) -> str:
    return re.sub(r"[-_.]+", "-", value).lower()


def _dependency_name(requirement: str) -> str:
    match = _REQUIREMENT.match(requirement)
    if match is None:
        raise ValueError(f"unsupported Requires-Dist entry: {requirement!r}")
    return _normalized_name(match.group(1))


def build_sbom(
    dist_dir: Path,
    *,
    release_tag: str,
    source_commit: str,
    repository: str,
) -> dict[str, object]:
    tag_match = _TAG.fullmatch(release_tag)
    if tag_match is None:
        raise ValueError("release tag must use vX.Y.Z")
    if not _COMMIT.fullmatch(source_commit):
        raise ValueError("source commit must be a full hexadecimal Git SHA")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
        raise ValueError("repository must use owner/name form")

    wheels = sorted(dist_dir.glob("*.whl"))
    sdists = sorted(dist_dir.glob("*.tar.gz"))
    if len(wheels) != 1 or len(sdists) != 1:
        raise ValueError("dist directory must contain exactly one wheel and one .tar.gz sdist")

    wheel_metadata = _wheel_metadata(wheels[0])
    sdist_metadata = _sdist_metadata(sdists[0])
    name = str(wheel_metadata.get("Name", "")).strip()
    version = str(wheel_metadata.get("Version", "")).strip()
    if not name or not version:
        raise ValueError("release package metadata is missing Name or Version")
    if version != tag_match.group(1):
        raise ValueError("release tag does not match built package version")
    if _normalized_name(str(sdist_metadata.get("Name", ""))) != _normalized_name(name):
        raise ValueError("wheel and sdist package names do not match")
    if str(sdist_metadata.get("Version", "")) != version:
        raise ValueError("wheel and sdist package versions do not match")

    wheel_requirements = sorted(set(wheel_metadata.get_all("Requires-Dist", [])))
    sdist_requirements = sorted(set(sdist_metadata.get_all("Requires-Dist", [])))
    if wheel_requirements != sdist_requirements:
        raise ValueError("wheel and sdist runtime dependency declarations do not match")

    package_ref = f"pkg:pypi/{_normalized_name(name)}@{version}"
    dependencies: dict[str, str] = {}
    for requirement in wheel_requirements:
        dep_name = _dependency_name(requirement)
        existing = dependencies.get(dep_name)
        if existing is not None and existing != requirement:
            raise ValueError(f"conflicting declarations for dependency {dep_name}")
        dependencies[dep_name] = requirement

    components: list[dict[str, object]] = []
    dependency_refs: list[str] = []
    for dep_name, requirement in sorted(dependencies.items()):
        ref = f"pkg:pypi/{dep_name}"
        dependency_refs.append(ref)
        components.append({
            "type": "library",
            "bom-ref": ref,
            "name": dep_name,
            "purl": ref,
            "properties": [{"name": "d2d:declared-requirement", "value": requirement}],
        })

    artifact_properties: list[dict[str, str]] = []
    for role, artifact in (("wheel", wheels[0]), ("sdist", sdists[0])):
        digest = _sha256(artifact)
        artifact_ref = f"file:{artifact.name}"
        components.append({
            "type": "file",
            "bom-ref": artifact_ref,
            "name": artifact.name,
            "hashes": [{"alg": "SHA-256", "content": digest}],
            "properties": [{"name": "d2d:artifact-role", "value": role}],
        })
        artifact_properties.extend([
            {"name": f"d2d:artifact:{artifact.name}:sha256", "value": digest},
            {
                "name": f"d2d:artifact:{artifact.name}:size-bytes",
                "value": str(artifact.stat().st_size),
            },
        ])

    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.6",
        "version": 1,
        "metadata": {
            "component": {
                "type": "library",
                "bom-ref": package_ref,
                "name": name,
                "version": version,
                "purl": package_ref,
            },
            "properties": [
                {"name": "d2d:release-tag", "value": release_tag},
                {"name": "d2d:source-commit", "value": source_commit},
                {"name": "d2d:source-repository", "value": repository},
                *artifact_properties,
                {
                    "name": "d2d:dependency-scope",
                    "value": (
                        "Direct Requires-Dist declarations from the exact wheel and sdist; "
                        "not a resolved transitive environment."
                    ),
                },
            ],
        },
        "components": components,
        "dependencies": [{"ref": package_ref, "dependsOn": dependency_refs}],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dist", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--release-tag", required=True)
    parser.add_argument("--source-commit", required=True)
    parser.add_argument("--repository", required=True)
    args = parser.parse_args()
    document = build_sbom(
        args.dist,
        release_tag=args.release_tag,
        source_commit=args.source_commit,
        repository=args.repository,
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(document, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"Wrote CycloneDX SBOM: {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

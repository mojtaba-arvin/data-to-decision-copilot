"""Deterministic privacy assertions for local-catalog provenance sidecars."""

import json
from pathlib import Path
from typing import Any
from collections.abc import Mapping

_STABLE_METADATA_FIELDS = (
    "authorization",
    "resources",
    "schema_fingerprint",
    "tables",
    "catalog",
)


def assert_provenance_privacy(
    manifest: Mapping[str, Any],
    source_path: Path,
    source_values: tuple[str, ...],
) -> None:
    """Reject source identifiers everywhere and source values in stable metadata.

    Volatile fields such as created_at and tool_version are excluded from the
    value scan so timestamps cannot accidentally contain a test value.
    """
    raw = json.dumps(manifest, sort_keys=True)
    assert source_path.name not in raw, "source filename leaked into provenance"
    assert str(source_path.parent.resolve()) not in raw, "source path leaked into provenance"

    stable_metadata = {
        key: manifest[key]
        for key in _STABLE_METADATA_FIELDS
    }
    encoded_metadata = json.dumps(stable_metadata, sort_keys=True)
    for value in source_values:
        assert value not in encoded_metadata, f"source value {value!r} leaked into provenance metadata"

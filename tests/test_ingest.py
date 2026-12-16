import errno
import hashlib
import json
import os
import stat
from pathlib import Path
from typing import Any

import duckdb
import pytest

import d2d.ingest
from d2d.cli import build_parser
from d2d.connectors.files import FileSourceError
from d2d.ingest import import_local_catalog
from d2d.resource_usage import inspect_tenant_usage
from d2d.storage_quota import StorageAdmissionController, StorageQuotaPolicy
from tests.provenance_privacy import assert_provenance_privacy


def make_sources(root: Path) -> None:
    root.mkdir()
    (root / "orders.csv").write_text(
        "order_id,amount\n1,10.5\n2,20.0\n",
        encoding="utf-8",
    )
    connection = duckdb.connect(":memory:")
    connection.execute("CREATE TABLE products (sku VARCHAR, quantity INTEGER)")
    connection.execute("INSERT INTO products VALUES ('A-1', 4), ('B-2', 8)")
    output = (root / "products.parquet").as_posix().replace("'", "''")
    connection.execute(f"COPY products TO '{output}' (FORMAT PARQUET)")
    connection.close()


def test_import_publishes_private_catalog_and_safe_provenance(tmp_path: Path) -> None:
    root = tmp_path / "input"
    make_sources(root)
    output = tmp_path / "output" / "analytics.duckdb"

    report = import_local_catalog(
        root=root,
        files=["orders.csv", "products.parquet"],
        output=output,
        authorized=True,
    )

    manifest_path = output.with_name(output.name + ".provenance.json")
    manifest_text = manifest_path.read_text(encoding="utf-8")
    manifest = json.loads(manifest_text)
    assert report["status"] == "imported"
    assert report["resource_count"] == 2
    assert [item["table_name"] for item in report["tables"]] == [
        "source_0001",
        "source_0002",
    ]
    assert [item["row_count"] for item in report["tables"]] == [2, 2]
    assert manifest["authorization"]["operator_attested"] is True
    assert manifest["schema_fingerprint"] == report["schema_fingerprint"]
    assert manifest["catalog"]["sha256"] == report["catalog_sha256"]
    assert [item["resource_id"] for item in manifest["resources"]] == [
        "resource-0001",
        "resource-0002",
    ]
    assert manifest["resources"][0]["sha256"] == hashlib.sha256(
        (root / "orders.csv").read_bytes()
    ).hexdigest()
    assert "orders.csv" not in manifest_text
    assert str(root.resolve()) not in manifest_text
    assert stat.S_IMODE(output.stat().st_mode) == 0o600
    assert stat.S_IMODE(manifest_path.stat().st_mode) == 0o600

    connection = duckdb.connect(str(output), read_only=True)
    try:
        assert connection.execute("SELECT COUNT(*) FROM source_0001").fetchone() == (2,)
        assert connection.execute("SELECT COUNT(*) FROM source_0002").fetchone() == (2,)
    finally:
        connection.close()



def test_provenance_privacy_ignores_timestamp_substrings_but_rejects_metadata_values(
    tmp_path: Path,
) -> None:
    source = tmp_path / "input" / "orders.csv"
    manifest: dict[str, Any] = {
        "created_at": "2026-12-16T03:04:12.584Z",
        "tool_version": "0.1.0",
        "authorization": {"operator_attested": True},
        "resources": [
            {
                "resource_id": "resource-0001",
                "media_type": "text/csv",
                "size_bytes": 29,
                "sha256": "a" * 64,
                "table_name": "source_0001",
            }
        ],
        "schema_fingerprint": "b" * 64,
        "tables": [
            {
                "resource_id": "resource-0001",
                "table_name": "source_0001",
                "row_count": 2,
                "columns": [{"name": "amount", "data_type": "DOUBLE"}],
            }
        ],
        "catalog": {"resource_id": "catalog-0001", "size_bytes": 4096, "sha256": "c" * 64},
    }
    assert "12.5" in json.dumps(manifest)
    assert_provenance_privacy(manifest, source, ("12.5", "20.0"))

    manifest["tables"][0]["sample_value"] = "12.5"
    with pytest.raises(AssertionError, match="source value"):
        assert_provenance_privacy(manifest, source, ("12.5", "20.0"))


def test_import_refuses_existing_catalog_without_mutating_it(tmp_path: Path) -> None:
    root = tmp_path / "input"
    make_sources(root)
    output = tmp_path / "analytics.duckdb"
    output.write_bytes(b"existing-catalog")

    with pytest.raises(FileExistsError, match="catalog destination already exists"):
        import_local_catalog(
            root=root,
            files=["orders.csv"],
            output=output,
            authorized=True,
        )

    assert output.read_bytes() == b"existing-catalog"
    assert not output.with_name(output.name + ".provenance.json").exists()


def test_import_refuses_existing_provenance_sidecar(tmp_path: Path) -> None:
    root = tmp_path / "input"
    make_sources(root)
    output = tmp_path / "analytics.duckdb"
    manifest = output.with_name(output.name + ".provenance.json")
    manifest.write_text("keep", encoding="utf-8")

    with pytest.raises(FileExistsError, match="provenance destination already exists"):
        import_local_catalog(
            root=root,
            files=["orders.csv"],
            output=output,
            authorized=True,
        )

    assert manifest.read_text(encoding="utf-8") == "keep"
    assert not output.exists()


def test_import_requires_explicit_authorization_before_creating_output(
    tmp_path: Path,
) -> None:
    root = tmp_path / "input"
    make_sources(root)
    output = tmp_path / "output" / "analytics.duckdb"

    with pytest.raises(ValueError, match="authorization attestation"):
        import_local_catalog(
            root=root,
            files=["orders.csv"],
            output=output,
            authorized=False,
        )

    assert not output.parent.exists()


def test_import_rejects_traversal_and_leaves_no_partial_catalog(
    tmp_path: Path,
) -> None:
    root = tmp_path / "input"
    make_sources(root)
    output = tmp_path / "analytics.duckdb"

    with pytest.raises(FileSourceError, match="relative paths"):
        import_local_catalog(
            root=root,
            files=["../outside.csv"],
            output=output,
            authorized=True,
        )

    assert not output.exists()
    assert not output.with_name(output.name + ".provenance.json").exists()


def test_ingest_cli_requires_explicit_file_and_authorization() -> None:
    parser = build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(
            [
                "ingest",
                "--root",
                "./input",
                "--file",
                "orders.csv",
                "--output",
                "./output/analytics.duckdb",
            ]
        )

    args = parser.parse_args(
        [
            "ingest",
            "--root",
            "./input",
            "--file",
            "orders.csv",
            "--output",
            "./output/analytics.duckdb",
            "--i-am-authorized-to-process-inputs",
        ]
    )
    assert args.command == "ingest"
    assert args.files == [Path("orders.csv")]
    assert args.i_am_authorized_to_process_inputs is True


def test_import_rejects_duplicate_source_selections(tmp_path: Path) -> None:
    root = tmp_path / "input"
    make_sources(root)
    with pytest.raises(ValueError, match="duplicate source file paths"):
        import_local_catalog(
            root=root,
            files=["orders.csv", Path("orders.csv")],
            output=tmp_path / "analytics.duckdb",
            authorized=True,
        )


def test_import_refuses_symlink_catalog_destination(
    tmp_path: Path,
) -> None:
    root = tmp_path / "input"
    make_sources(root)
    existing = tmp_path / "existing.duckdb"
    existing.write_bytes(b"keep")
    output = tmp_path / "analytics.duckdb"
    output.symlink_to(existing)

    with pytest.raises(FileExistsError, match="catalog destination already exists"):
        import_local_catalog(
            root=root,
            files=["orders.csv"],
            output=output,
            authorized=True,
        )

    assert existing.read_bytes() == b"keep"
    assert output.is_symlink()
    assert not output.with_name(output.name + ".provenance.json").exists()


def test_import_cleans_up_manifest_when_catalog_publish_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "input"
    make_sources(root)
    output = tmp_path / "analytics.duckdb"
    original_link = os.link
    calls = 0

    def fail_catalog_link(source: str | os.PathLike[str], destination: str | os.PathLike[str]) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("injected catalog publication failure")
        original_link(source, destination)

    monkeypatch.setattr(os, "link", fail_catalog_link)
    with pytest.raises(OSError, match="injected catalog publication failure"):
        import_local_catalog(
            root=root,
            files=["orders.csv"],
            output=output,
            authorized=True,
        )

    assert calls == 2
    assert not output.exists()
    assert not output.with_name(output.name + ".provenance.json").exists()


def test_ingest_help_documents_limits_and_no_overwrite(capsys: pytest.CaptureFixture[str]) -> None:
    parser = build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["ingest", "--help"])
    help_text = " ".join(capsys.readouterr().out.split())
    assert "Trusted root" in help_text and "beneath it" in help_text
    assert "no glob expansion" in help_text
    assert "64 MiB per file" in help_text
    assert "provenance sidecar" in help_text
    assert "without overwriting existing files" in help_text


def test_import_does_not_expand_glob_patterns(tmp_path: Path) -> None:
    root = tmp_path / "input"
    make_sources(root)
    with pytest.raises(FileSourceError, match="file path is missing"):
        import_local_catalog(
            root=root,
            files=["*.csv"],
            output=tmp_path / "analytics.duckdb",
            authorized=True,
        )



def _tenant_quota_context(
    tmp_path: Path, limit: int
) -> tuple[StorageAdmissionController, Path, dict[str, str | Path]]:
    storage_root = tmp_path / "tenant-storage"
    storage_root.mkdir(mode=0o700)
    (storage_root / "recovery").mkdir(mode=0o700)
    (storage_root / "archives").mkdir(mode=0o700)
    policy = StorageQuotaPolicy.from_document({
        "schema_version": 1,
        "default_limit_bytes": limit,
        "tenant_limits": {},
    })
    artifacts: dict[str, str | Path] = {
        "catalog": "catalog.duckdb",
        "catalog_provenance": "catalog.duckdb.provenance.json",
        "evidence_journal": "evidence.sqlite",
        "decision_trace_journal": "decision-trace.sqlite",
        "query_history": "query-history.sqlite",
        "recovery_bundles": "recovery",
        "journal_archives": "archives",
    }
    return StorageAdmissionController(policy), storage_root, artifacts


def test_import_reserves_exact_staged_bytes_before_catalog_publication(
    tmp_path: Path,
) -> None:
    source_root = tmp_path / "input"
    make_sources(source_root)
    controller, storage_root, artifacts = _tenant_quota_context(
        tmp_path, 64 * 1024 * 1024
    )
    output = storage_root / "catalog.duckdb"

    report = import_local_catalog(
        root=source_root,
        files=["orders.csv", "products.parquet"],
        output=output,
        authorized=True,
        storage_admission=lambda requested: controller.reserve(
            "tenant-a", storage_root, artifacts, requested
        ),
    )

    usage = inspect_tenant_usage(storage_root, artifacts)
    assert report["status"] == "imported"
    assert output.is_file()
    assert output.with_name(output.name + ".provenance.json").is_file()
    assert usage["total_logical_bytes"] >= (
        output.stat().st_size
        + output.with_name(output.name + ".provenance.json").stat().st_size
    )
    assert controller.reserved_bytes("tenant-a") == 0


def test_import_quota_denial_leaves_no_catalog_or_provenance(
    tmp_path: Path,
) -> None:
    source_root = tmp_path / "input"
    make_sources(source_root)
    controller, storage_root, artifacts = _tenant_quota_context(tmp_path, 1)
    output = storage_root / "catalog.duckdb"

    with pytest.raises(ValueError, match="tenant storage quota exceeded"):
        import_local_catalog(
            root=source_root,
            files=["orders.csv", "products.parquet"],
            output=output,
            authorized=True,
            storage_admission=lambda requested: controller.reserve(
                "tenant-a", storage_root, artifacts, requested
            ),
        )

    assert not output.exists()
    assert not output.with_name(output.name + ".provenance.json").exists()
    assert controller.reserved_bytes("tenant-a") == 0


def test_import_rejects_under_reserved_staged_bytes_and_rolls_back(
    tmp_path: Path,
) -> None:
    source_root = tmp_path / "input"
    make_sources(source_root)
    controller, storage_root, artifacts = _tenant_quota_context(
        tmp_path, 64 * 1024 * 1024
    )
    output = storage_root / "catalog.duckdb"

    with pytest.raises(ValueError, match="catalog ingestion exceeded its reserved"):
        import_local_catalog(
            root=source_root,
            files=["orders.csv"],
            output=output,
            authorized=True,
            storage_admission=lambda requested: controller.reserve(
                "tenant-a", storage_root, artifacts, 1
            ),
        )

    assert not output.exists()
    assert not output.with_name(output.name + ".provenance.json").exists()
    assert controller.reserved_bytes("tenant-a") == 0



def test_import_disk_full_after_manifest_link_rolls_back_and_releases_quota(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_root = tmp_path / "input"
    make_sources(source_root)
    controller, storage_root, artifacts = _tenant_quota_context(
        tmp_path, 64 * 1024 * 1024
    )
    output = storage_root / "catalog.duckdb"
    manifest = output.with_name(output.name + ".provenance.json")
    original_link = os.link

    def fail_catalog_link(source: str | Path, destination: str | Path) -> None:
        if Path(destination) == output:
            raise OSError(errno.ENOSPC, "simulated disk full during catalog commit")
        original_link(source, destination)

    monkeypatch.setattr(d2d.ingest.os, "link", fail_catalog_link)
    with pytest.raises(OSError, match="simulated disk full"), controller.reserve(
        "tenant-a", storage_root, artifacts, 1 << 20
    ) as reservation:
        reservation.ensure_covers(1, "catalog ingestion")
        import_local_catalog(
            root=source_root,
            files=["orders.csv"],
            output=output,
            authorized=True,
            storage_admission=lambda requested: controller.reserve(
                "tenant-a", storage_root, artifacts, requested
            ),
        )

    assert not output.exists()
    assert not manifest.exists()
    assert controller.reserved_bytes("tenant-a") == 0

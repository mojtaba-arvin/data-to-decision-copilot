from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path

import boto3
from botocore.config import Config

from d2d.core.decision_trace_store import SQLiteDecisionTraceStore
from d2d.core.evidence_store import SQLiteEvidenceStore
from d2d.core.offhost_archive import restore_offhost_archive, upload_runtime_archive
from d2d.demo import create_demo_catalog
from d2d.query_history import SQLiteQueryHistoryStore


def _run(arguments: list[str]) -> str:
    result = subprocess.run(
        arguments,
        check=True,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=15,
    )
    return result.stdout.strip()


def main() -> None:
    endpoint = os.environ.get("D2D_S3_ENDPOINT", "http://127.0.0.1:4566")
    client = boto3.client(
        "s3",
        endpoint_url=endpoint,
        region_name="us-east-1",
        aws_access_key_id=os.environ.get("AWS_ACCESS_KEY_ID", "test"),
        aws_secret_access_key=os.environ.get("AWS_SECRET_ACCESS_KEY", "test"),
        config=Config(connect_timeout=2, read_timeout=5, retries={"total_max_attempts": 1}),
    )
    bucket = "d2d-offhost-runtime-integration"
    client.create_bucket(Bucket=bucket)
    client.put_bucket_versioning(
        Bucket=bucket,
        VersioningConfiguration={"Status": "Enabled"},
    )

    with tempfile.TemporaryDirectory(prefix="d2d-offhost-runtime-smoke-") as directory:
        root = Path(directory)
        identity = root / "identity.txt"
        _run(["age-keygen", "-o", str(identity)])
        identity.chmod(0o600)
        recipient = _run(["age-keygen", "-y", str(identity)])

        catalog = root / "catalog.duckdb"
        evidence = root / "evidence.sqlite"
        trace = root / "traces.sqlite"
        history = root / "history.sqlite"
        create_demo_catalog(catalog)
        SQLiteEvidenceStore(evidence)
        SQLiteDecisionTraceStore(trace)
        history_store = SQLiteQueryHistoryStore(history)
        history_store.close()

        uploaded = upload_runtime_archive(
            catalog=catalog,
            evidence_db=evidence,
            trace_db=trace,
            history_db=history,
            bucket=bucket,
            object_key="runtime/full-runtime.age",
            recipient=recipient,
            endpoint_url=endpoint,
            timeout_seconds=30,
        )
        assert uploaded.version_id and uploaded.version_id != "null"
        assert uploaded.artifacts_verified == 4

        destination = root / "restored-runtime"
        restored = restore_offhost_archive(
            bucket=bucket,
            object_key=uploaded.object_key,
            version_id=uploaded.version_id,
            identity_file=identity,
            output=destination,
            endpoint_url=endpoint,
            timeout_seconds=30,
        )
        assert restored.runtime.artifacts_verified == 4
        assert restored.runtime.catalog_schema_fingerprint
        assert destination.is_dir()
        assert {item.name for item in destination.iterdir()} == {
            "catalog.duckdb",
            "evidence.sqlite",
            "decision-traces.sqlite",
            "query-history.sqlite",
        }

    print("PASS: full runtime backup, age encryption, exact-version S3 transfer, verified fresh restore")


if __name__ == "__main__":
    main()

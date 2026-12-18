from __future__ import annotations

import importlib
import os
import subprocess
import time
from uuid import uuid4

from d2d.core.evidence import create_execution_evidence
from d2d.core.sql_executor import QueryResult
from d2d.storage.postgres import PostgresFencedStore, StaleOwnerError


def _restart_postgres_service() -> None:
    result = subprocess.run(
        ["docker", "ps", "--filter", "ancestor=postgres:17-alpine", "--format", "{{.ID}}"],
        check=True, capture_output=True, text=True, timeout=15,
    )
    container_id = result.stdout.splitlines()[0] if result.stdout.splitlines() else ""
    if not container_id:
        raise RuntimeError("could not locate the PostgreSQL 17 service container")
    subprocess.run(["docker", "restart", container_id], check=True, capture_output=True, text=True, timeout=60)
    for _ in range(60):
        ready = subprocess.run(["pg_isready"], capture_output=True, text=True, timeout=5)
        if ready.returncode == 0:
            return
        time.sleep(1)
    raise RuntimeError("PostgreSQL did not become ready after the service restart")


def _evidence(value: int):
    return create_execution_evidence(
        sql=f"SELECT {value} AS value",
        dialect="duckdb",
        result=QueryResult(
            columns=("value",), rows=((value,),), captured_rows=1,
            output_bytes=20, truncated=False,
        ),
        source_id="postgres-restart-probe",
        schema_fingerprint="e" * 64,
        execution_ms=1.0,
    )


def main() -> int:
    dsn = os.getenv("D2D_TEST_POSTGRES_DSN")
    if not dsn:
        raise RuntimeError("D2D_TEST_POSTGRES_DSN is required")
    store = PostgresFencedStore(dsn)
    store.apply_schema()
    tenant_id = f"restart-{uuid4()}"
    token = store.initialize_tenant(
        tenant_id=tenant_id, authority_epoch=uuid4(), owner_id=uuid4(), lease_seconds=3
    )
    before = _evidence(1)
    store.append_evidence(token, before.evidence_id, before.model_dump(mode="json"))
    time.sleep(1)
    _restart_postgres_service()
    time.sleep(2.2)
    new_token = store.acquire_fence(
        tenant_id=tenant_id, owner_id=uuid4(), lease_seconds=60
    )
    if new_token.generation != token.generation + 1:
        raise AssertionError("PostgreSQL restart did not require a new fencing generation")
    try:
        store.append_evidence(token, before.evidence_id, before.model_dump(mode="json"))
    except StaleOwnerError:
        pass
    else:
        raise AssertionError("pre-restart fencing token committed after PostgreSQL restart")
    after = _evidence(2)
    store.append_evidence(new_token, after.evidence_id, after.model_dump(mode="json"))
    driver = importlib.import_module("psycopg")
    with driver.connect(dsn) as connection:
        counts = connection.execute(
            "SELECT COUNT(*) FROM d2d_evidence_records WHERE tenant_id = %s AND evidence_id = ANY(%s)",
            (tenant_id, [before.evidence_id, after.evidence_id]),
        ).fetchone()
    if counts != (2,):
        raise AssertionError(f"restart probe did not retain exactly two logical records: {counts}")
    print(
        "PostgreSQL restart proof passed: persisted state survived, generation advanced, "
        "old token rejected, and new owner committed exactly one new record."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
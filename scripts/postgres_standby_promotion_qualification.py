"""Qualify externally fenced PostgreSQL 17 standby promotion and stale-owner rejection.

The script requires an isolated primary/standby pair with streaming replication.
It promotes the standby itself, but deliberately does not pretend that pg_promote
fences the old primary. The old primary must already be stopped, demoted, or
made read-only by the deployment's failover controller/STONITH mechanism.
"""
from __future__ import annotations

import os
import time
from urllib.parse import urlsplit
from uuid import uuid4

import psycopg

from d2d.core.contracts import Evidence
from d2d.core.evidence import create_execution_evidence
from d2d.core.sql_executor import QueryResult
from d2d.storage.postgres import PostgresFencedStore, StaleOwnerError

PRIMARY_DSN = os.environ.get("D2D_TEST_POSTGRES_PRIMARY_DSN")
STANDBY_DSN = os.environ.get("D2D_TEST_POSTGRES_STANDBY_DSN")


def _connect(dsn: str) -> psycopg.Connection:
    return psycopg.connect(dsn, connect_timeout=8)


def _is_in_recovery(dsn: str) -> bool:
    with _connect(dsn) as connection:
        return bool(connection.execute("SELECT pg_is_in_recovery()").fetchone()[0])


def _evidence(value: int) -> Evidence:
    return create_execution_evidence(
        sql=f"SELECT {value} AS value",
        dialect="duckdb",
        result=QueryResult(
            columns=("value",),
            rows=((value,),),
            captured_rows=1,
            output_bytes=24,
            truncated=False,
        ),
        source_id="postgres-standby-promotion-qualification",
        schema_fingerprint="b" * 64,
        execution_ms=1.0,
    )


def _fence_old_primary() -> None:
    assert PRIMARY_DSN is not None
    # This is an explicit test failover-controller action on a disposable
    # cluster: make new transactions read-only, reload configuration, and
    # terminate existing client sessions before promoting the standby.
    with psycopg.connect(PRIMARY_DSN, connect_timeout=8, autocommit=True) as connection:
        if bool(connection.execute("SELECT pg_is_in_recovery()").fetchone()[0]):
            raise AssertionError("old-primary endpoint is not the writable primary")
        connection.execute(
            "ALTER SYSTEM SET default_transaction_read_only = 'on'"
        )
        reloaded = connection.execute("SELECT pg_reload_conf()").fetchone()
        if reloaded != (True,):
            raise AssertionError("old-primary read-only fencing configuration did not reload")
        connection.execute(
            """
            SELECT pg_terminate_backend(pid)
            FROM pg_stat_activity
            WHERE pid <> pg_backend_pid()
              AND backend_type = 'client backend'
            """
        )

    with _connect(PRIMARY_DSN) as connection:
        in_recovery = bool(
            connection.execute("SELECT pg_is_in_recovery()").fetchone()[0]
        )
        read_only = bool(
            connection.execute("SHOW transaction_read_only").fetchone()[0]
            in ("on", "true", True)
        )
        if not (in_recovery or read_only):
            raise AssertionError(
                "old primary is still writable after fencing; "
                "split-brain protection is not qualified"
            )


def _assert_old_primary_fenced() -> None:
    assert PRIMARY_DSN is not None
    try:
        with _connect(PRIMARY_DSN) as connection:
            in_recovery = bool(
                connection.execute("SELECT pg_is_in_recovery()").fetchone()[0]
            )
            read_only = bool(
                connection.execute("SHOW transaction_read_only").fetchone()[0]
                in ("on", "true", True)
            )
            if not (in_recovery or read_only):
                raise AssertionError(
                    "old primary became writable after standby promotion"
                )
    except psycopg.OperationalError as exc:
        if exc.sqlstate is not None:
            raise
        # A stopped or network-fenced old primary is also an acceptable result.
        return


def _require_disposable_ha_confirmation() -> None:
    if os.environ.get("D2D_CONFIRM_DISPOSABLE_POSTGRES_HA") != "true":
        raise SystemExit(
            "Refusing destructive PostgreSQL HA qualification: set "
            "D2D_CONFIRM_DISPOSABLE_POSTGRES_HA=true only for disposable "
            "qualification infrastructure."
        )


def main() -> None:
    _require_disposable_ha_confirmation()
    if not PRIMARY_DSN or not STANDBY_DSN:
        raise SystemExit(
            "Set D2D_TEST_POSTGRES_PRIMARY_DSN and D2D_TEST_POSTGRES_STANDBY_DSN"
        )
    primary_host = urlsplit(PRIMARY_DSN).hostname
    standby_host = urlsplit(STANDBY_DSN).hostname
    if not primary_host or not standby_host or primary_host == standby_host:
        raise SystemExit("Primary and standby must use distinct TCP hostnames")
    if _is_in_recovery(PRIMARY_DSN):
        raise SystemExit("configured primary endpoint is already in recovery")
    if not _is_in_recovery(STANDBY_DSN):
        raise SystemExit("configured standby endpoint is not a streaming standby")

    store = PostgresFencedStore(PRIMARY_DSN)
    store.apply_schema()
    tenant_id = f"standby-promotion-{uuid4()}"
    token = store.initialize_tenant(
        tenant_id=tenant_id,
        authority_epoch=uuid4(),
        owner_id=uuid4(),
        lease_seconds=20,
    )
    first = _evidence(45101)
    store.append_evidence(token, first.evidence_id, first.model_dump(mode="json"))

    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        with _connect(STANDBY_DSN) as connection:
            row = connection.execute(
                """
                SELECT f.generation, e.evidence_id
                FROM d2d_tenant_fence AS f
                JOIN d2d_evidence_records AS e USING (tenant_id)
                WHERE f.tenant_id = %s AND e.evidence_id = %s
                """,
                (tenant_id, first.evidence_id),
            ).fetchone()
        if row == (token.generation, first.evidence_id):
            break
        time.sleep(1)
    else:
        raise TimeoutError("standby did not receive the fenced write before promotion")

    # Fence the old primary before promotion. pg_promote() does not do this.
    _fence_old_primary()

    with _connect(STANDBY_DSN) as connection:
        promoted = connection.execute("SELECT pg_promote(true, 30)").fetchone()
    if promoted != (True,):
        raise AssertionError("PostgreSQL standby promotion did not complete")

    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if not _is_in_recovery(STANDBY_DSN):
            break
        time.sleep(1)
    else:
        raise TimeoutError("promoted standby remained in recovery")

    # A PostgreSQL promotion is not a fencing mechanism for the former primary.
    _assert_old_primary_fenced()

    with _connect(STANDBY_DSN) as connection:
        lease_expiry = connection.execute(
            "SELECT lease_expires_at FROM d2d_tenant_fence WHERE tenant_id = %s",
            (tenant_id,),
        ).fetchone()[0]
    wait_seconds = max(0.0, (lease_expiry.timestamp() - time.time()) + 1.0)
    if wait_seconds > 0:
        time.sleep(wait_seconds)

    promoted_store = PostgresFencedStore(STANDBY_DSN)
    new_token = promoted_store.acquire_fence(
        tenant_id=tenant_id, owner_id=uuid4(), lease_seconds=60
    )
    if new_token.generation != token.generation + 1:
        raise AssertionError("fencing generation did not advance after promotion")

    stale = _evidence(45102)
    try:
        promoted_store.append_evidence(
            token, stale.evidence_id, stale.model_dump(mode="json")
        )
    except StaleOwnerError:
        pass
    else:
        raise AssertionError("pre-promotion owner token committed after takeover")

    fresh = _evidence(45103)
    promoted_store.append_evidence(
        new_token, fresh.evidence_id, fresh.model_dump(mode="json")
    )
    print(
        "PASS: replicated tenant state survived promotion; former primary is fenced; "
        "generation advanced; stale token rejected; new owner committed."
    )


if __name__ == "__main__":
    main()

"""PostgreSQL fencing proof with owner/takeover clients in isolated network namespaces.

The owner client pauses while holding the tenant fence row and drops its outbound
PostgreSQL traffic. The takeover client terminates the orphaned backend, advances
the lease generation, and verifies that the reconnected stale owner cannot
commit. Clients may run on separate hosts or in separate containers; the
self-contained CI topology uses two Docker network namespaces on one runner and
does not claim physical cross-host or managed-service qualification.
"""
from __future__ import annotations

import multiprocessing
import os
import socket
import subprocess
import time
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

import psycopg

from d2d.core.contracts import Evidence
from d2d.core.evidence import create_execution_evidence
from d2d.core.sql_executor import QueryResult
from d2d.storage.postgres import FencingToken, PostgresFencedStore, StaleOwnerError

DSN = os.environ.get("D2D_TEST_POSTGRES_DSN")
RUN_ID = os.environ.get("D2D_HA_RUN_ID")
ROLE = os.environ.get("D2D_HA_ROLE")
TABLE = "d2d_ha_qualification_runs"


def _connect() -> Any:
    if not DSN:
        raise RuntimeError("D2D_TEST_POSTGRES_DSN is required")
    return psycopg.connect(DSN, connect_timeout=10)


def _ensure_coordination_table() -> None:
    with _connect() as connection:
        connection.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {TABLE} (
                run_id TEXT PRIMARY KEY,
                tenant_id TEXT NOT NULL,
                backend_pid INTEGER NOT NULL,
                status TEXT NOT NULL,
                generation BIGINT,
                evidence_id TEXT,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
            )
            """
        )


def _read_run() -> tuple[str, str, int, str, int | None, str | None] | None:
    with _connect() as connection:
        return connection.execute(
            f"""
            SELECT run_id, tenant_id, backend_pid, status, generation, evidence_id
            FROM {TABLE} WHERE run_id = %s
            """,
            (RUN_ID,),
        ).fetchone()


def _set_status(
    status: str, *, generation: int | None = None, evidence_id: str | None = None
) -> None:
    with _connect() as connection:
        connection.execute(
            f"""
            UPDATE {TABLE}
            SET status = %s,
                generation = COALESCE(%s, generation),
                evidence_id = COALESCE(%s, evidence_id),
                updated_at = clock_timestamp()
            WHERE run_id = %s
            """,
            (status, generation, evidence_id, RUN_ID),
        )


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
        source_id="cross-host-partition-qualification",
        schema_fingerprint="c" * 64,
        execution_ms=1.0,
    )


def _paused_owner(
    dsn: str, token: FencingToken, ready: Any, resume: Any, outcomes: Any, value: int
) -> None:
    store = PostgresFencedStore(dsn)
    try:
        with store.fenced_transaction(token) as cursor:
            cursor.execute("SELECT pg_backend_pid()")
            ready.put(int(cursor.fetchone()[0]))
            if not resume.wait(timeout=180):
                raise TimeoutError("takeover did not release the paused owner")
    except Exception:
        # The takeover host intentionally terminates this backend while the
        # owner host's firewall drops all traffic to PostgreSQL.
        pass

    evidence = _evidence(value)
    try:
        store.append_evidence(
            token, evidence.evidence_id, evidence.model_dump(mode="json")
        )
    except StaleOwnerError:
        outcomes.put(("stale_rejected", evidence.evidence_id))
    except Exception as exc:
        outcomes.put(("unexpected_error", evidence.evidence_id, f"{type(exc).__name__}: {exc}"))
        raise
    else:
        outcomes.put(("stale_committed", evidence.evidence_id))


def _firewall_addresses() -> tuple[list[str], int]:
    if not DSN:
        raise RuntimeError("D2D_TEST_POSTGRES_DSN is required")
    parsed = urlsplit(DSN)
    if not parsed.hostname:
        raise RuntimeError("PostgreSQL DSN must contain a TCP hostname")
    port = parsed.port or 5432
    addresses = sorted(
        {
            item[4][0]
            for item in socket.getaddrinfo(parsed.hostname, port, type=socket.SOCK_STREAM)
            if item[0] == socket.AF_INET
        }
    )
    if not addresses:
        raise RuntimeError("PostgreSQL hostname did not resolve to an IPv4 address")
    return addresses, port


def _firewall_rule(action: str, address: str, port: int) -> None:
    command = [
        "iptables", action, "OUTPUT",
        "-p", "tcp", "-d", address, "--dport", str(port), "-j", "DROP",
    ]
    if os.geteuid() != 0:
        command.insert(0, "sudo")
    subprocess.run(
        command,
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
    )


def _owner_host() -> None:
    assert DSN and RUN_ID
    store = PostgresFencedStore(DSN)
    store.apply_schema()
    tenant_id = f"ha-qualification-{RUN_ID}"
    token = store.initialize_tenant(
        tenant_id=tenant_id,
        authority_epoch=uuid4(),
        owner_id=uuid4(),
        lease_seconds=180,
    )
    context = multiprocessing.get_context("spawn")
    ready = context.Queue()
    resume = context.Event()
    outcomes = context.Queue()
    worker = context.Process(
        target=_paused_owner,
        args=(
            DSN,
            token,
            ready,
            resume,
            outcomes,
            int(RUN_ID[-6:], 16)
            if all(c in "0123456789abcdefABCDEF" for c in RUN_ID[-6:])
            else 451,
        ),
    )
    worker.start()
    installed: list[str] = []
    try:
        addresses, port = _firewall_addresses()
        backend_pid = ready.get(timeout=30)
        with _connect() as connection:
            connection.execute(
                f"""
                INSERT INTO {TABLE} (run_id, tenant_id, backend_pid, status)
                VALUES (%s, %s, %s, 'owner_ready')
                ON CONFLICT (run_id) DO UPDATE SET
                    tenant_id = EXCLUDED.tenant_id,
                    backend_pid = EXCLUDED.backend_pid,
                    status = 'owner_ready',
                    generation = NULL,
                    evidence_id = NULL,
                    updated_at = clock_timestamp()
                """,
                (RUN_ID, tenant_id, backend_pid),
            )
        for address in addresses:
            _firewall_rule("-I", address, port)
            installed.append(address)

        # The second runner observes owner_ready, waits for the firewall drop,
        # terminates this backend, and activates the next generation.
        time.sleep(20)
        for address in reversed(installed):
            _firewall_rule("-D", address, port)
        installed.clear()

        deadline = time.monotonic() + 150
        while time.monotonic() < deadline:
            row = _read_run()
            if row and row[3] == "takeover_complete":
                break
            time.sleep(1)
        else:
            raise TimeoutError("takeover host did not advance the fencing generation")

        resume.set()
        outcome = outcomes.get(timeout=30)
        if outcome[0] != "stale_rejected":
            raise AssertionError(f"stale owner was not rejected after reconnect: {outcome}")
        evidence_id = outcome[1]
        _set_status("stale_rejected", evidence_id=evidence_id)
        worker.join(timeout=30)
        if worker.is_alive() or worker.exitcode != 0:
            raise AssertionError("paused owner worker did not exit cleanly")

        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            row = _read_run()
            if row and row[3] == "verified":
                break
            time.sleep(1)
        else:
            raise TimeoutError("takeover host did not verify stale-write absence")
        with _connect() as connection:
            connection.execute(f"DELETE FROM {TABLE} WHERE run_id = %s", (RUN_ID,))
        print(
            "PASS: isolated owner/takeover network namespaces; firewall partition; "
            "backend termination; monotonic takeover; stale reconnect rejected."
        )
    finally:
        for address in reversed(installed):
            _firewall_rule("-D", address, port)
        resume.set()
        if worker.is_alive():
            worker.terminate()
            worker.join(timeout=10)
        ready.close()
        outcomes.close()


def _takeover_host() -> None:
    assert DSN and RUN_ID
    _ensure_coordination_table()
    deadline = time.monotonic() + 180
    row = None
    while time.monotonic() < deadline:
        row = _read_run()
        if row and row[3] == "owner_ready":
            break
        time.sleep(1)
    if not row or row[3] != "owner_ready":
        raise TimeoutError("owner host did not publish its paused backend")
    _, tenant_id, backend_pid, _, _, _ = row
    # Give the owner host time to install its OUTPUT firewall DROP rules.
    time.sleep(5)
    with _connect() as connection:
        terminated = connection.execute(
            "SELECT pg_terminate_backend(%s)", (backend_pid,)
        ).fetchone()
    if terminated != (True,):
        raise AssertionError("could not terminate the partitioned owner's PostgreSQL backend")

    store = PostgresFencedStore(DSN)
    with _connect() as connection:
        connection.execute(
            """
            UPDATE d2d_tenant_fence
            SET lease_expires_at = clock_timestamp() - INTERVAL '1 second'
            WHERE tenant_id = %s
            """,
            (tenant_id,),
        )
    new_token = store.acquire_fence(
        tenant_id=tenant_id, owner_id=uuid4(), lease_seconds=120
    )
    if new_token.generation < 2:
        raise AssertionError("takeover did not advance the tenant generation")
    _set_status("takeover_complete", generation=new_token.generation)

    deadline = time.monotonic() + 180
    row = None
    while time.monotonic() < deadline:
        row = _read_run()
        if row and row[3] == "stale_rejected":
            break
        time.sleep(1)
    if not row or row[3] != "stale_rejected" or not row[5]:
        raise TimeoutError("owner host did not report stale-token rejection")
    with _connect() as connection:
        count = connection.execute(
            """
            SELECT COUNT(*) FROM d2d_evidence_records
            WHERE tenant_id = %s AND evidence_id = %s
            """,
            (tenant_id, row[5]),
        ).fetchone()[0]
    if count != 0:
        raise AssertionError("stale owner committed a mutation after takeover")
    _set_status("verified")
    print("PASS: takeover host advanced generation and verified no stale mutation committed.")


def _require_disposable_ha_confirmation() -> None:
    if os.environ.get("D2D_CONFIRM_DISPOSABLE_POSTGRES_HA") != "true":
        raise SystemExit(
            "Refusing destructive PostgreSQL HA qualification: set "
            "D2D_CONFIRM_DISPOSABLE_POSTGRES_HA=true only for disposable "
            "qualification infrastructure."
        )


def main() -> None:
    _require_disposable_ha_confirmation()
    if not DSN or not RUN_ID or ROLE not in {"owner", "takeover"}:
        raise SystemExit(
            "Set D2D_TEST_POSTGRES_DSN, D2D_HA_RUN_ID, and "
            "D2D_HA_ROLE=owner|takeover"
        )
    if ROLE == "owner":
        _ensure_coordination_table()
        _owner_host()
    else:
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            with _connect() as connection:
                exists = connection.execute(
                    "SELECT to_regclass(%s)",
                    (f"public.{TABLE}",),
                ).fetchone()[0]
            if exists is not None:
                break
            time.sleep(1)
        else:
            raise TimeoutError("owner host did not create the qualification coordination table")
        _takeover_host()


if __name__ == "__main__":
    main()

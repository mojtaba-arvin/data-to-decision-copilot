from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

TENANT_ID = "tenant-a"
EPOCH_1 = "00000000-0000-0000-0000-000000000001"
EPOCH_2 = "00000000-0000-0000-0000-000000000002"
OWNER_1 = "10000000-0000-0000-0000-000000000001"
OWNER_2 = "20000000-0000-0000-0000-000000000002"


def _psql(
    sql: str, *, app_name: str = "d2d-fencing-prototype", check: bool = True
) -> subprocess.CompletedProcess[str]:
    executable = shutil.which("psql")
    if executable is None:
        raise RuntimeError("psql is required; install the PostgreSQL client")
    environment = os.environ.copy()
    environment["PGAPPNAME"] = app_name
    result = subprocess.run(
        [executable, "-X", "-v", "ON_ERROR_STOP=1", "-Atq"],
        input=sql,
        text=True,
        capture_output=True,
        env=environment,
        timeout=30,
        check=False,
    )
    if check and result.returncode != 0:
        raise RuntimeError(f"psql failed ({result.returncode}): {result.stderr.strip()}")
    return result


def _wait_until(
    predicate: Callable[[], bool], *, timeout: float = 10.0, message: str
) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.025)
    raise AssertionError(message)


def _initialize() -> None:
    _psql(
        """
        DROP FUNCTION IF EXISTS apply_fenced_mutation(TEXT, UUID, BIGINT, UUID, TEXT);
        DROP FUNCTION IF EXISTS acquire_tenant_fence(TEXT, UUID, INTEGER);
        DROP FUNCTION IF EXISTS renew_tenant_fence(TEXT, UUID, BIGINT, UUID, INTEGER);
        DROP FUNCTION IF EXISTS stage_artifact_intent(TEXT, UUID, BIGINT, UUID, TEXT, TEXT, TEXT);
        DROP FUNCTION IF EXISTS publish_artifact_head(TEXT, UUID, BIGINT, UUID, TEXT);
        DROP TABLE IF EXISTS artifact_outbox;
        DROP TABLE IF EXISTS archive_head;
        DROP TABLE IF EXISTS durable_mutation;
        DROP TABLE IF EXISTS tenant_fence;
        CREATE TABLE tenant_fence (
            tenant_id TEXT PRIMARY KEY,
            authority_epoch UUID NOT NULL,
            generation BIGINT NOT NULL CHECK (generation > 0),
            owner_id UUID NOT NULL,
            lease_expires_at TIMESTAMPTZ NOT NULL
        );
        CREATE TABLE durable_mutation (
            sequence BIGSERIAL PRIMARY KEY,
            tenant_id TEXT NOT NULL,
            authority_epoch UUID NOT NULL,
            generation BIGINT NOT NULL,
            owner_id UUID NOT NULL,
            value TEXT NOT NULL
        );
        CREATE TABLE archive_head (
            tenant_id TEXT PRIMARY KEY,
            head_sha256 TEXT NOT NULL CHECK (head_sha256 ~ '^[0-9a-f]{64}        CREATE OR REPLACE FUNCTION stage_artifact_intent(
            p_tenant_id TEXT,
            p_authority_epoch UUID,
            p_generation BIGINT,
            p_owner_id UUID,
            p_event_id TEXT,
            p_expected_prior_head TEXT,
            p_artifact_sha256 TEXT
        ) RETURNS VOID
        LANGUAGE plpgsql
        AS $function$
        DECLARE
            current_fence tenant_fence%ROWTYPE;
            current_head TEXT;
        BEGIN
            SELECT fence.* INTO current_fence
            FROM tenant_fence AS fence
            WHERE fence.tenant_id = p_tenant_id
            FOR UPDATE;
            IF NOT FOUND
               OR current_fence.authority_epoch <> p_authority_epoch
               OR current_fence.generation <> p_generation
               OR current_fence.owner_id <> p_owner_id
               OR current_fence.lease_expires_at <= clock_timestamp()
            THEN
                RAISE EXCEPTION 'stale owner rejected';
            END IF;
            SELECT head.head_sha256 INTO current_head
            FROM archive_head AS head
            WHERE head.tenant_id = p_tenant_id
            FOR UPDATE;
            IF NOT FOUND OR current_head <> p_expected_prior_head THEN
                RAISE EXCEPTION 'archive head conflict';
            END IF;
            INSERT INTO artifact_outbox (
                event_id, tenant_id, authority_epoch, generation, owner_id,
                expected_prior_head, artifact_sha256, status
            ) VALUES (
                p_event_id, p_tenant_id, p_authority_epoch, p_generation, p_owner_id,
                p_expected_prior_head, p_artifact_sha256, 'pending'
            );
            INSERT INTO durable_mutation (
                tenant_id, authority_epoch, generation, owner_id, value
            ) VALUES (
                p_tenant_id, p_authority_epoch, p_generation, p_owner_id,
                'artifact-intent:' || p_event_id
            );
        END;
        $function$;

        CREATE OR REPLACE FUNCTION publish_artifact_head(
            p_tenant_id TEXT,
            p_authority_epoch UUID,
            p_generation BIGINT,
            p_owner_id UUID,
            p_event_id TEXT
        ) RETURNS VOID
        LANGUAGE plpgsql
        AS $function$
        DECLARE
            current_fence tenant_fence%ROWTYPE;
            intent artifact_outbox%ROWTYPE;
            current_head TEXT;
        BEGIN
            SELECT fence.* INTO current_fence
            FROM tenant_fence AS fence
            WHERE fence.tenant_id = p_tenant_id
            FOR UPDATE;
            IF NOT FOUND
               OR current_fence.authority_epoch <> p_authority_epoch
               OR current_fence.generation <> p_generation
               OR current_fence.owner_id <> p_owner_id
               OR current_fence.lease_expires_at <= clock_timestamp()
            THEN
                RAISE EXCEPTION 'stale owner rejected';
            END IF;
            SELECT outbox.* INTO intent
            FROM artifact_outbox AS outbox
            WHERE outbox.event_id = p_event_id
              AND outbox.tenant_id = p_tenant_id
            FOR UPDATE;
            IF NOT FOUND
               OR intent.authority_epoch <> p_authority_epoch
               OR intent.generation <> p_generation
               OR intent.owner_id <> p_owner_id
            THEN
                RAISE EXCEPTION 'outbox intent does not belong to current owner';
            END IF;
            SELECT head.head_sha256 INTO current_head
            FROM archive_head AS head
            WHERE head.tenant_id = p_tenant_id
            FOR UPDATE;
            IF intent.status = 'published' THEN
                IF current_head = intent.artifact_sha256 THEN
                    RETURN;
                END IF;
                RAISE EXCEPTION 'published artifact is no longer the authoritative head';
            END IF;
            IF current_head <> intent.expected_prior_head THEN
                RAISE EXCEPTION 'archive head conflict';
            END IF;
            UPDATE archive_head AS head
            SET head_sha256 = intent.artifact_sha256
            WHERE head.tenant_id = p_tenant_id;
            UPDATE artifact_outbox AS outbox
            SET status = 'published'
            WHERE outbox.event_id = p_event_id;
        END;
        $function$;

        CREATE OR REPLACE FUNCTION acquire_tenant_fence(
            p_tenant_id TEXT,
            p_owner_id UUID,
            p_lease_seconds INTEGER
        ) RETURNS TABLE(
            authority_epoch UUID,
            generation BIGINT,
            owner_id UUID,
            lease_expires_at TIMESTAMPTZ
        )
        LANGUAGE plpgsql
        AS $function$
        DECLARE
            current_fence tenant_fence%ROWTYPE;
        BEGIN
            IF p_lease_seconds < 1 OR p_lease_seconds > 3600 THEN
                RAISE EXCEPTION 'lease duration out of range';
            END IF;
            SELECT fence.* INTO current_fence
            FROM tenant_fence AS fence
            WHERE fence.tenant_id = p_tenant_id
            FOR UPDATE;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'tenant fence is not initialized';
            END IF;
            IF current_fence.lease_expires_at > clock_timestamp() THEN
                RAISE EXCEPTION 'lease still active';
            END IF;
            UPDATE tenant_fence AS fence
            SET generation = current_fence.generation + 1,
                owner_id = p_owner_id,
                lease_expires_at = clock_timestamp() + make_interval(secs => p_lease_seconds)
            WHERE fence.tenant_id = p_tenant_id;
            RETURN QUERY
            SELECT fence.authority_epoch, fence.generation, fence.owner_id, fence.lease_expires_at
            FROM tenant_fence AS fence
            WHERE fence.tenant_id = p_tenant_id;
        END;
        $function$;

        CREATE OR REPLACE FUNCTION renew_tenant_fence(
            p_tenant_id TEXT,
            p_authority_epoch UUID,
            p_generation BIGINT,
            p_owner_id UUID,
            p_lease_seconds INTEGER
        ) RETURNS BOOLEAN
        LANGUAGE plpgsql
        AS $function$
        DECLARE
            current_fence tenant_fence%ROWTYPE;
        BEGIN
            IF p_lease_seconds < 1 OR p_lease_seconds > 3600 THEN
                RAISE EXCEPTION 'lease duration out of range';
            END IF;
            SELECT fence.* INTO current_fence
            FROM tenant_fence AS fence
            WHERE fence.tenant_id = p_tenant_id
            FOR UPDATE;
            IF NOT FOUND
               OR current_fence.authority_epoch <> p_authority_epoch
               OR current_fence.generation <> p_generation
               OR current_fence.owner_id <> p_owner_id
               OR current_fence.lease_expires_at <= clock_timestamp()
            THEN
                RAISE EXCEPTION 'stale owner rejected';
            END IF;
            UPDATE tenant_fence AS fence
            SET lease_expires_at = clock_timestamp() + make_interval(secs => p_lease_seconds)
            WHERE fence.tenant_id = p_tenant_id;
            RETURN TRUE;
        END;
        $function$;

        CREATE OR REPLACE FUNCTION apply_fenced_mutation(
            p_tenant_id TEXT,
            p_authority_epoch UUID,
            p_generation BIGINT,
            p_owner_id UUID,
            p_value TEXT
        ) RETURNS VOID
        LANGUAGE plpgsql
        AS $function$
        DECLARE
            current_fence tenant_fence%ROWTYPE;
        BEGIN
            SELECT * INTO current_fence
            FROM tenant_fence
            WHERE tenant_id = p_tenant_id
            FOR UPDATE;

            IF NOT FOUND
               OR current_fence.authority_epoch <> p_authority_epoch
               OR current_fence.generation <> p_generation
               OR current_fence.owner_id <> p_owner_id
               OR current_fence.lease_expires_at <= clock_timestamp()
            THEN
                RAISE EXCEPTION 'stale owner rejected';
            END IF;

            INSERT INTO durable_mutation (
                tenant_id, authority_epoch, generation, owner_id, value
            ) VALUES (
                p_tenant_id, p_authority_epoch, p_generation, p_owner_id, p_value
            );
        END;
        $function$;
        """
    )
    _reset_fence()


def _reset_fence() -> None:
    _psql(
        f"""
        TRUNCATE durable_mutation RESTART IDENTITY;
        TRUNCATE artifact_outbox;
        UPDATE archive_head SET head_sha256 = repeat('0', 64) WHERE tenant_id = '{TENANT_ID}';
        INSERT INTO tenant_fence (
            tenant_id, authority_epoch, generation, owner_id, lease_expires_at
        ) VALUES (
            '{TENANT_ID}', '{EPOCH_1}', 1, '{OWNER_1}',
            clock_timestamp() + INTERVAL '5 minutes'
        )
        ON CONFLICT (tenant_id) DO UPDATE SET
            authority_epoch = EXCLUDED.authority_epoch,
            generation = EXCLUDED.generation,
            owner_id = EXCLUDED.owner_id,
            lease_expires_at = EXCLUDED.lease_expires_at;
        """
    )


def _stale_writer(ready_path: Path, resume_path: Path) -> int:
    ready_path.touch()
    _wait_until(
        lambda: resume_path.exists(),
        timeout=15,
        message="timed out waiting for stale owner to resume",
    )
    result = _psql(
        f"""
        BEGIN;
        SELECT apply_fenced_mutation(
            '{TENANT_ID}', '{EPOCH_1}', 1, '{OWNER_1}', 'stale-after-handoff'
        );
        COMMIT;
        """,
        app_name="stale-owner-resumed",
        check=False,
    )
    if result.returncode == 0 or "stale owner rejected" not in result.stderr:
        print(result.stdout)
        print(result.stderr, file=sys.stderr)
        return 1
    print("stale-owner-rejected")
    return 0


def _test_stale_owner_after_handoff() -> None:
    _reset_fence()
    with tempfile.TemporaryDirectory(prefix="d2d-pg-fence-") as directory:
        ready = Path(directory) / "ready"
        resume = Path(directory) / "resume"
        stale = subprocess.Popen(
            [sys.executable, __file__, "--stale-writer", str(ready), str(resume)],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            env=os.environ.copy(),
        )
        try:
            _wait_until(
                lambda: ready.exists(),
                timeout=5,
                message="stale owner did not reach its pre-transaction pause",
            )
            _psql(
                f"""
                BEGIN;
                SELECT generation FROM tenant_fence
                WHERE tenant_id = '{TENANT_ID}' FOR UPDATE;
                UPDATE tenant_fence
                SET generation = 2,
                    owner_id = '{OWNER_2}',
                    lease_expires_at = clock_timestamp() + INTERVAL '5 minutes'
                WHERE tenant_id = '{TENANT_ID}' AND generation = 1;
                SELECT apply_fenced_mutation(
                    '{TENANT_ID}', '{EPOCH_1}', 2, '{OWNER_2}', 'new-owner-after-handoff'
                );
                COMMIT;
                """,
                app_name="new-owner-handoff",
            )
            resume.touch()
            output, _ = stale.communicate(timeout=10)
            output = output or ""
            if stale.returncode != 0 or "stale-owner-rejected" not in output:
                raise AssertionError(f"stale process did not reject its old token: {output}")
        finally:
            if stale.poll() is None:
                stale.kill()
                stale.wait(timeout=5)

    rows = _psql(
        "SELECT owner_id::text || ':' || generation::text || ':' || value "
        "FROM durable_mutation ORDER BY sequence"
    ).stdout.splitlines()
    if rows != [f"{OWNER_2}:2:new-owner-after-handoff"]:
        raise AssertionError(f"unexpected durable rows after handoff: {rows}")


def _activity_count(
    application_name: str, *, wait_for_lock: bool = False, wait_for_sleep: bool = False
) -> bool:
    if wait_for_lock:
        condition = "wait_event_type = 'Lock'"
    elif wait_for_sleep:
        condition = "wait_event = 'PgSleep'"
    else:
        condition = "state = 'active'"
    result = _psql(
        "SELECT count(*) FROM pg_stat_activity "
        f"WHERE application_name = '{application_name}' AND state = 'active' AND {condition}",
        app_name="d2d-fencing-observer",
    )
    return result.stdout.strip() == "1"


def _activity_pid(application_name: str, *, wait_for_sleep: bool = False) -> int | None:
    condition = "wait_event = 'PgSleep'" if wait_for_sleep else "state = 'active'"
    result = _psql(
        "SELECT pid FROM pg_stat_activity "
        f"WHERE application_name = '{application_name}' AND state = 'active' AND {condition}",
        app_name="d2d-fencing-observer",
    )
    values = result.stdout.splitlines()
    if not values:
        return None
    if len(values) != 1:
        raise AssertionError(f"expected one PostgreSQL backend for {application_name}, got {values}")
    return int(values[0])


def _test_lock_serializes_generation_handoff() -> None:
    _reset_fence()
    executable = shutil.which("psql")
    if executable is None:
        raise RuntimeError("psql is required; install the PostgreSQL client")
    stale_sql = f"""
    BEGIN;
    SELECT generation FROM tenant_fence WHERE tenant_id = '{TENANT_ID}' FOR UPDATE;
    SELECT pg_sleep(2.0);
    SELECT apply_fenced_mutation(
        '{TENANT_ID}', '{EPOCH_1}', 1, '{OWNER_1}', 'old-owner-held-lock'
    );
    COMMIT;
    """
    stale_environment = os.environ.copy()
    stale_environment["PGAPPNAME"] = "stale-owner-holds-lock"
    stale = subprocess.Popen(
        [executable, "-X", "-v", "ON_ERROR_STOP=1", "-Atq", "-c", stale_sql],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=stale_environment,
    )
    new_owner: subprocess.Popen[str] | None = None
    try:
        _wait_until(
            lambda: _activity_count("stale-owner-holds-lock", wait_for_sleep=True),
            timeout=5,
            message="stale owner did not acquire the PostgreSQL row lock",
        )

        new_sql = f"""
        BEGIN;
        SELECT generation FROM tenant_fence WHERE tenant_id = '{TENANT_ID}' FOR UPDATE;
        UPDATE tenant_fence
        SET generation = 2,
            owner_id = '{OWNER_2}',
            lease_expires_at = clock_timestamp() + INTERVAL '5 minutes'
        WHERE tenant_id = '{TENANT_ID}' AND generation = 1;
        SELECT apply_fenced_mutation(
            '{TENANT_ID}', '{EPOCH_1}', 2, '{OWNER_2}', 'new-owner-after-lock'
        );
        COMMIT;
        """
        new_environment = os.environ.copy()
        new_environment["PGAPPNAME"] = "new-owner-waits"
        new_owner = subprocess.Popen(
            [executable, "-X", "-v", "ON_ERROR_STOP=1", "-Atq", "-c", new_sql],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=new_environment,
        )
        _wait_until(
            lambda: _activity_count("new-owner-waits", wait_for_lock=True),
            timeout=5,
            message="new owner did not wait on the stale owner's row lock",
        )

        stale_output, stale_error = stale.communicate(timeout=10)
        if stale.returncode != 0:
            raise AssertionError(f"stale transaction failed: {stale_output} {stale_error}")
        new_output, new_error = new_owner.communicate(timeout=10)
        if new_owner.returncode != 0:
            raise AssertionError(f"new owner transaction failed: {new_output} {new_error}")
    finally:
        if stale.poll() is None:
            stale.kill()
            stale.wait(timeout=5)
        if new_owner is not None and new_owner.poll() is None:
            new_owner.kill()
            new_owner.wait(timeout=5)

    rows = _psql(
        "SELECT owner_id::text || ':' || generation::text || ':' || value "
        "FROM durable_mutation ORDER BY sequence"
    ).stdout.splitlines()
    expected = [
        f"{OWNER_1}:1:old-owner-held-lock",
        f"{OWNER_2}:2:new-owner-after-lock",
    ]
    if rows != expected:
        raise AssertionError(f"row-lock serialization order mismatch: {rows}")


def _test_authority_epoch_and_database_time() -> None:
    _reset_fence()
    _psql(
        f"""
        UPDATE tenant_fence
        SET authority_epoch = '{EPOCH_2}'
        WHERE tenant_id = '{TENANT_ID}';
        """
    )
    epoch_result = _psql(
        f"""
        SELECT apply_fenced_mutation(
            '{TENANT_ID}', '{EPOCH_1}', 1, '{OWNER_1}', 'old-epoch'
        );
        """,
        check=False,
    )
    if epoch_result.returncode == 0 or "stale owner rejected" not in epoch_result.stderr:
        raise AssertionError("a token from the prior authority epoch was accepted")

    _reset_fence()
    _psql(
        f"""
        UPDATE tenant_fence
        SET lease_expires_at = clock_timestamp() - INTERVAL '1 second'
        WHERE tenant_id = '{TENANT_ID}';
        """
    )
    expired_result = _psql(
        f"""
        SELECT apply_fenced_mutation(
            '{TENANT_ID}', '{EPOCH_1}', 1, '{OWNER_1}', 'expired-lease'
        );
        """,
        check=False,
    )
    if expired_result.returncode == 0 or "stale owner rejected" not in expired_result.stderr:
        raise AssertionError("an expired lease was accepted")
    rows = _psql("SELECT count(*) FROM durable_mutation").stdout.strip()
    if rows != "0":
        raise AssertionError(f"rejected epoch/lease attempts wrote {rows} durable rows")


def _test_generation_monotonicity_and_lease_renewal() -> None:
    _reset_fence()
    renewed = _psql(
        f"SELECT renew_tenant_fence('{TENANT_ID}', '{EPOCH_1}', 1, '{OWNER_1}', 300)"
    ).stdout.strip()
    if renewed != "t":
        raise AssertionError(f"active owner lease renewal failed: {renewed}")

    active_acquisition = _psql(
        f"""
        SELECT authority_epoch::text || ':' || generation::text || ':' || owner_id::text
        FROM acquire_tenant_fence('{TENANT_ID}', '{OWNER_2}', 300);
        """,
        check=False,
    )
    if active_acquisition.returncode == 0 or "lease still active" not in active_acquisition.stderr:
        raise AssertionError("a second owner acquired a lease while the current lease was active")

    _psql(
        f"""
        UPDATE tenant_fence
        SET lease_expires_at = clock_timestamp() - INTERVAL '1 second'
        WHERE tenant_id = '{TENANT_ID}';
        """
    )
    first_acquisition = _psql(
        f"""
        SELECT authority_epoch::text || ':' || generation::text || ':' || owner_id::text
        FROM acquire_tenant_fence('{TENANT_ID}', '{OWNER_2}', 300);
        """,
        app_name="replacement-owner-acquires",
    ).stdout.strip()
    if first_acquisition != f"{EPOCH_1}:2:{OWNER_2}":
        raise AssertionError(f"first acquired generation was not monotonic: {first_acquisition}")

    persisted = _psql(
        f"SELECT generation::text || ':' || owner_id::text FROM tenant_fence WHERE tenant_id = '{TENANT_ID}'",
        app_name="new-connection-reads-generation",
    ).stdout.strip()
    if persisted != f"2:{OWNER_2}":
        raise AssertionError(f"generation did not persist across independent connections: {persisted}")

    second_active = _psql(
        f"SELECT * FROM acquire_tenant_fence('{TENANT_ID}', '{OWNER_1}', 300)",
        check=False,
    )
    if second_active.returncode == 0 or "lease still active" not in second_active.stderr:
        raise AssertionError("generation 2 lease was unexpectedly replaced while active")

    _psql(
        f"""
        UPDATE tenant_fence
        SET lease_expires_at = clock_timestamp() - INTERVAL '1 second'
        WHERE tenant_id = '{TENANT_ID}';
        """
    )
    second_acquisition = _psql(
        f"""
        SELECT authority_epoch::text || ':' || generation::text || ':' || owner_id::text
        FROM acquire_tenant_fence('{TENANT_ID}', '{OWNER_1}', 300);
        """,
        app_name="third-owner-acquires",
    ).stdout.strip()
    if second_acquisition != f"{EPOCH_1}:3:{OWNER_1}":
        raise AssertionError(f"generation was reused or skipped unexpectedly: {second_acquisition}")

    stale_renewal = _psql(
        f"SELECT renew_tenant_fence('{TENANT_ID}', '{EPOCH_1}', 1, '{OWNER_1}', 300)",
        check=False,
    )
    if stale_renewal.returncode == 0 or "stale owner rejected" not in stale_renewal.stderr:
        raise AssertionError("a stale owner renewed its lease after generation handoff")

    final = _psql(
        f"SELECT generation::text || ':' || owner_id::text FROM tenant_fence WHERE tenant_id = '{TENANT_ID}'"
    ).stdout.strip()
    if final != f"3:{OWNER_1}":
        raise AssertionError(f"unexpected final authority state: {final}")


def _test_process_termination_releases_lock_and_fences_old_owner() -> None:
    _reset_fence()
    executable = shutil.which("psql")
    if executable is None:
        raise RuntimeError("psql is required; install the PostgreSQL client")
    stale_sql = f"""
    BEGIN;
    SELECT generation FROM tenant_fence WHERE tenant_id = '{TENANT_ID}' FOR UPDATE;
    SELECT pg_sleep(30);
    SELECT apply_fenced_mutation(
        '{TENANT_ID}', '{EPOCH_1}', 1, '{OWNER_1}', 'killed-before-commit'
    );
    COMMIT;
    """
    stale_environment = os.environ.copy()
    stale_environment["PGAPPNAME"] = "stale-owner-killed-with-lock"
    stale = subprocess.Popen(
        [executable, "-X", "-v", "ON_ERROR_STOP=1", "-Atq", "-c", stale_sql],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=stale_environment,
    )
    try:
        _wait_until(
            lambda: _activity_count("stale-owner-killed-with-lock", wait_for_sleep=True),
            timeout=5,
            message="stale process did not acquire the fence row lock before termination",
        )
        backend_pid = _activity_pid(
            "stale-owner-killed-with-lock", wait_for_sleep=True
        )
        if backend_pid is None:
            raise AssertionError("could not identify the stale owner's PostgreSQL backend")
        stale.kill()
        stale.wait(timeout=5)
        terminated = _psql(
            f"SELECT pg_terminate_backend({backend_pid})",
            app_name="d2d-fencing-terminate-backend",
        ).stdout.strip()
        if terminated != "t":
            raise AssertionError(
                f"PostgreSQL did not confirm termination of backend {backend_pid}: {terminated}"
            )
        _wait_until(
            lambda: _activity_pid("stale-owner-killed-with-lock", wait_for_sleep=True) is None,
            timeout=5,
            message="terminated PostgreSQL backend retained its transaction lock",
        )
    finally:
        if stale.poll() is None:
            stale.kill()
            stale.wait(timeout=5)

    _psql(
        f"""
        UPDATE tenant_fence
        SET lease_expires_at = clock_timestamp() - INTERVAL '1 second'
        WHERE tenant_id = '{TENANT_ID}';
        """
    )
    acquired = _psql(
        f"""
        SELECT authority_epoch::text || ':' || generation::text || ':' || owner_id::text
        FROM acquire_tenant_fence('{TENANT_ID}', '{OWNER_2}', 300);
        """,
        app_name="owner-after-process-death",
    ).stdout.strip()
    if acquired != f"{EPOCH_1}:2:{OWNER_2}":
        raise AssertionError(f"replacement process did not acquire generation 2: {acquired}")

    _psql(
        f"""
        SELECT apply_fenced_mutation(
            '{TENANT_ID}', '{EPOCH_1}', 2, '{OWNER_2}', 'replacement-after-process-death'
        );
        """
    )
    stale_result = _psql(
        f"""
        SELECT apply_fenced_mutation(
            '{TENANT_ID}', '{EPOCH_1}', 1, '{OWNER_1}', 'stale-after-process-death'
        );
        """,
        check=False,
    )
    if stale_result.returncode == 0 or "stale owner rejected" not in stale_result.stderr:
        raise AssertionError("the terminated process's old token was accepted after restart")

    rows = _psql(
        "SELECT owner_id::text || ':' || generation::text || ':' || value "
        "FROM durable_mutation ORDER BY sequence"
    ).stdout.splitlines()
    expected = [f"{OWNER_2}:2:replacement-after-process-death"]
    if rows != expected:
        raise AssertionError(f"unexpected durable rows after process termination: {rows}")


def _test_outbox_publication_crash_and_stale_owner() -> None:
    _reset_fence()
    genesis = "0" * 64
    with tempfile.TemporaryDirectory(prefix="d2d-pg-outbox-") as directory:
        root = Path(directory)

        committed_artifact = root / "committed-before-publish.bin"
        committed_artifact.write_bytes(b"immutable-artifact-after-outbox-commit")
        committed_digest = hashlib.sha256(committed_artifact.read_bytes()).hexdigest()
        _psql(
            f"""
            SELECT stage_artifact_intent(
                '{TENANT_ID}', '{EPOCH_1}', 1, '{OWNER_1}',
                'event-after-commit-before-publish', '{genesis}', '{committed_digest}'
            );
            """,
            app_name="outbox-stage-before-crash",
        )
        pending = _psql(
            "SELECT status FROM artifact_outbox "
            "WHERE event_id = 'event-after-commit-before-publish'"
        ).stdout.strip()
        head_before_recovery = _psql(
            f"SELECT head_sha256 FROM archive_head WHERE tenant_id = '{TENANT_ID}'"
        ).stdout.strip()
        if pending != "pending" or head_before_recovery != genesis:
            raise AssertionError("committed outbox event was not left pending after simulated publisher crash")

        _psql(
            f"""
            SELECT publish_artifact_head(
                '{TENANT_ID}', '{EPOCH_1}', 1, '{OWNER_1}',
                'event-after-commit-before-publish'
            );
            """,
            app_name="outbox-recovery-worker",
        )
        _psql(
            f"""
            SELECT publish_artifact_head(
                '{TENANT_ID}', '{EPOCH_1}', 1, '{OWNER_1}',
                'event-after-commit-before-publish'
            );
            """,
            app_name="outbox-duplicate-delivery",
        )
        recovered_head = _psql(
            f"SELECT head_sha256 FROM archive_head WHERE tenant_id = '{TENANT_ID}'"
        ).stdout.strip()
        recovered_status = _psql(
            "SELECT status FROM artifact_outbox "
            "WHERE event_id = 'event-after-commit-before-publish'"
        ).stdout.strip()
        if recovered_head != committed_digest or recovered_status != "published":
            raise AssertionError("outbox recovery did not publish the exact immutable artifact idempotently")

        orphaned_artifact = root / "artifact-before-transaction-rollback.bin"
        orphaned_artifact.write_bytes(b"artifact-staged-before-outbox-rollback")
        orphaned_digest = hashlib.sha256(orphaned_artifact.read_bytes()).hexdigest()
        _psql(
            f"""
            BEGIN;
            SELECT stage_artifact_intent(
                '{TENANT_ID}', '{EPOCH_1}', 1, '{OWNER_1}',
                'event-rolled-back-before-outbox-commit', '{committed_digest}', '{orphaned_digest}'
            );
            ROLLBACK;
            """,
            app_name="outbox-stage-then-rollback",
        )
        orphan_count = _psql(
            "SELECT count(*) FROM artifact_outbox "
            "WHERE event_id = 'event-rolled-back-before-outbox-commit'"
        ).stdout.strip()
        orphan_mutation_count = _psql(
            "SELECT count(*) FROM durable_mutation "
            "WHERE value = 'artifact-intent:event-rolled-back-before-outbox-commit'"
        ).stdout.strip()
        head_after_rollback = _psql(
            f"SELECT head_sha256 FROM archive_head WHERE tenant_id = '{TENANT_ID}'"
        ).stdout.strip()
        if (
            not orphaned_artifact.is_file()
            or orphan_count != "0"
            or orphan_mutation_count != "0"
            or head_after_rollback != committed_digest
        ):
            raise AssertionError("rolled-back outbox transaction exposed an uncommitted authoritative head")

        stale_artifact = root / "stale-owner-artifact.bin"
        stale_artifact.write_bytes(b"artifact-staged-by-former-owner")
        stale_digest = hashlib.sha256(stale_artifact.read_bytes()).hexdigest()
        _psql(
            f"""
            SELECT stage_artifact_intent(
                '{TENANT_ID}', '{EPOCH_1}', 1, '{OWNER_1}',
                'event-from-stale-owner', '{committed_digest}', '{stale_digest}'
            );
            UPDATE tenant_fence
            SET generation = 2,
                owner_id = '{OWNER_2}',
                lease_expires_at = clock_timestamp() + INTERVAL '5 minutes'
            WHERE tenant_id = '{TENANT_ID}';
            """,
            app_name="outbox-owner-handoff",
        )
        stale_publish = _psql(
            f"""
            SELECT publish_artifact_head(
                '{TENANT_ID}', '{EPOCH_1}', 1, '{OWNER_1}', 'event-from-stale-owner'
            );
            """,
            check=False,
            app_name="stale-outbox-publisher",
        )
        if stale_publish.returncode == 0 or "stale owner rejected" not in stale_publish.stderr:
            raise AssertionError("stale publisher advanced the authoritative archive head")

        stale_state = _psql(
            "SELECT status FROM artifact_outbox WHERE event_id = 'event-from-stale-owner'"
        ).stdout.strip()
        head_after_stale_publish = _psql(
            f"SELECT head_sha256 FROM archive_head WHERE tenant_id = '{TENANT_ID}'"
        ).stdout.strip()
        if stale_state != "pending" or head_after_stale_publish != committed_digest:
            raise AssertionError("stale publisher changed the archive head or outbox status")

        replacement_artifact = root / "replacement-owner-artifact.bin"
        replacement_artifact.write_bytes(b"artifact-published-by-current-owner")
        replacement_digest = hashlib.sha256(replacement_artifact.read_bytes()).hexdigest()
        _psql(
            f"""
            SELECT stage_artifact_intent(
                '{TENANT_ID}', '{EPOCH_1}', 2, '{OWNER_2}',
                'event-from-current-owner', '{committed_digest}', '{replacement_digest}'
            );
            SELECT publish_artifact_head(
                '{TENANT_ID}', '{EPOCH_1}', 2, '{OWNER_2}', 'event-from-current-owner'
            );
            """,
            app_name="current-owner-outbox-publisher",
        )
        final_head = _psql(
            f"SELECT head_sha256 FROM archive_head WHERE tenant_id = '{TENANT_ID}'"
        ).stdout.strip()
        final_status = _psql(
            "SELECT status FROM artifact_outbox WHERE event_id = 'event-from-current-owner'"
        ).stdout.strip()
        if final_head != replacement_digest or final_status != "published":
            raise AssertionError("current owner did not publish the next authoritative archive head")


def main() -> int:
    if len(sys.argv) == 4 and sys.argv[1] == "--stale-writer":
        return _stale_writer(Path(sys.argv[2]), Path(sys.argv[3]))
    _initialize()
    _test_stale_owner_after_handoff()
    _test_lock_serializes_generation_handoff()
    _test_authority_epoch_and_database_time()
    _test_generation_monotonicity_and_lease_renewal()
    _test_process_termination_releases_lock_and_fences_old_owner()
    _test_outbox_publication_crash_and_stale_owner()
    print("PostgreSQL fencing prototype: PASS")
    print(
        "Verified: stale-owner rejection, row-lock serialization, authority-epoch rejection, "
        "database-time lease expiry, monotonic acquisition, lease renewal, process-death handoff, "
        "and outbox crash recovery/idempotent publication/stale-publisher rejection."
    )
    print(
        "Boundary: test-only transaction prototype; "
        "no production adapter or multi-replica support is enabled."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
)
        );
        INSERT INTO archive_head (tenant_id, head_sha256)
        VALUES ('tenant-a', repeat('0', 64));
        CREATE TABLE artifact_outbox (
            event_id TEXT PRIMARY KEY,
            tenant_id TEXT NOT NULL,
            authority_epoch UUID NOT NULL,
            generation BIGINT NOT NULL,
            owner_id UUID NOT NULL,
            expected_prior_head TEXT NOT NULL CHECK (expected_prior_head ~ '^[0-9a-f]{64}        CREATE OR REPLACE FUNCTION acquire_tenant_fence(
            p_tenant_id TEXT,
            p_owner_id UUID,
            p_lease_seconds INTEGER
        ) RETURNS TABLE(
            authority_epoch UUID,
            generation BIGINT,
            owner_id UUID,
            lease_expires_at TIMESTAMPTZ
        )
        LANGUAGE plpgsql
        AS $function$
        DECLARE
            current_fence tenant_fence%ROWTYPE;
        BEGIN
            IF p_lease_seconds < 1 OR p_lease_seconds > 3600 THEN
                RAISE EXCEPTION 'lease duration out of range';
            END IF;
            SELECT fence.* INTO current_fence
            FROM tenant_fence AS fence
            WHERE fence.tenant_id = p_tenant_id
            FOR UPDATE;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'tenant fence is not initialized';
            END IF;
            IF current_fence.lease_expires_at > clock_timestamp() THEN
                RAISE EXCEPTION 'lease still active';
            END IF;
            UPDATE tenant_fence AS fence
            SET generation = current_fence.generation + 1,
                owner_id = p_owner_id,
                lease_expires_at = clock_timestamp() + make_interval(secs => p_lease_seconds)
            WHERE fence.tenant_id = p_tenant_id;
            RETURN QUERY
            SELECT fence.authority_epoch, fence.generation, fence.owner_id, fence.lease_expires_at
            FROM tenant_fence AS fence
            WHERE fence.tenant_id = p_tenant_id;
        END;
        $function$;

        CREATE OR REPLACE FUNCTION renew_tenant_fence(
            p_tenant_id TEXT,
            p_authority_epoch UUID,
            p_generation BIGINT,
            p_owner_id UUID,
            p_lease_seconds INTEGER
        ) RETURNS BOOLEAN
        LANGUAGE plpgsql
        AS $function$
        DECLARE
            current_fence tenant_fence%ROWTYPE;
        BEGIN
            IF p_lease_seconds < 1 OR p_lease_seconds > 3600 THEN
                RAISE EXCEPTION 'lease duration out of range';
            END IF;
            SELECT fence.* INTO current_fence
            FROM tenant_fence AS fence
            WHERE fence.tenant_id = p_tenant_id
            FOR UPDATE;
            IF NOT FOUND
               OR current_fence.authority_epoch <> p_authority_epoch
               OR current_fence.generation <> p_generation
               OR current_fence.owner_id <> p_owner_id
               OR current_fence.lease_expires_at <= clock_timestamp()
            THEN
                RAISE EXCEPTION 'stale owner rejected';
            END IF;
            UPDATE tenant_fence AS fence
            SET lease_expires_at = clock_timestamp() + make_interval(secs => p_lease_seconds)
            WHERE fence.tenant_id = p_tenant_id;
            RETURN TRUE;
        END;
        $function$;

        CREATE OR REPLACE FUNCTION apply_fenced_mutation(
            p_tenant_id TEXT,
            p_authority_epoch UUID,
            p_generation BIGINT,
            p_owner_id UUID,
            p_value TEXT
        ) RETURNS VOID
        LANGUAGE plpgsql
        AS $function$
        DECLARE
            current_fence tenant_fence%ROWTYPE;
        BEGIN
            SELECT * INTO current_fence
            FROM tenant_fence
            WHERE tenant_id = p_tenant_id
            FOR UPDATE;

            IF NOT FOUND
               OR current_fence.authority_epoch <> p_authority_epoch
               OR current_fence.generation <> p_generation
               OR current_fence.owner_id <> p_owner_id
               OR current_fence.lease_expires_at <= clock_timestamp()
            THEN
                RAISE EXCEPTION 'stale owner rejected';
            END IF;

            INSERT INTO durable_mutation (
                tenant_id, authority_epoch, generation, owner_id, value
            ) VALUES (
                p_tenant_id, p_authority_epoch, p_generation, p_owner_id, p_value
            );
        END;
        $function$;
        """
    )
    _reset_fence()


def _reset_fence() -> None:
    _psql(
        f"""
        TRUNCATE durable_mutation RESTART IDENTITY;
        INSERT INTO tenant_fence (
            tenant_id, authority_epoch, generation, owner_id, lease_expires_at
        ) VALUES (
            '{TENANT_ID}', '{EPOCH_1}', 1, '{OWNER_1}',
            clock_timestamp() + INTERVAL '5 minutes'
        )
        ON CONFLICT (tenant_id) DO UPDATE SET
            authority_epoch = EXCLUDED.authority_epoch,
            generation = EXCLUDED.generation,
            owner_id = EXCLUDED.owner_id,
            lease_expires_at = EXCLUDED.lease_expires_at;
        """
    )


def _stale_writer(ready_path: Path, resume_path: Path) -> int:
    ready_path.touch()
    _wait_until(
        lambda: resume_path.exists(),
        timeout=15,
        message="timed out waiting for stale owner to resume",
    )
    result = _psql(
        f"""
        BEGIN;
        SELECT apply_fenced_mutation(
            '{TENANT_ID}', '{EPOCH_1}', 1, '{OWNER_1}', 'stale-after-handoff'
        );
        COMMIT;
        """,
        app_name="stale-owner-resumed",
        check=False,
    )
    if result.returncode == 0 or "stale owner rejected" not in result.stderr:
        print(result.stdout)
        print(result.stderr, file=sys.stderr)
        return 1
    print("stale-owner-rejected")
    return 0


def _test_stale_owner_after_handoff() -> None:
    _reset_fence()
    with tempfile.TemporaryDirectory(prefix="d2d-pg-fence-") as directory:
        ready = Path(directory) / "ready"
        resume = Path(directory) / "resume"
        stale = subprocess.Popen(
            [sys.executable, __file__, "--stale-writer", str(ready), str(resume)],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            env=os.environ.copy(),
        )
        try:
            _wait_until(
                lambda: ready.exists(),
                timeout=5,
                message="stale owner did not reach its pre-transaction pause",
            )
            _psql(
                f"""
                BEGIN;
                SELECT generation FROM tenant_fence
                WHERE tenant_id = '{TENANT_ID}' FOR UPDATE;
                UPDATE tenant_fence
                SET generation = 2,
                    owner_id = '{OWNER_2}',
                    lease_expires_at = clock_timestamp() + INTERVAL '5 minutes'
                WHERE tenant_id = '{TENANT_ID}' AND generation = 1;
                SELECT apply_fenced_mutation(
                    '{TENANT_ID}', '{EPOCH_1}', 2, '{OWNER_2}', 'new-owner-after-handoff'
                );
                COMMIT;
                """,
                app_name="new-owner-handoff",
            )
            resume.touch()
            output, _ = stale.communicate(timeout=10)
            output = output or ""
            if stale.returncode != 0 or "stale-owner-rejected" not in output:
                raise AssertionError(f"stale process did not reject its old token: {output}")
        finally:
            if stale.poll() is None:
                stale.kill()
                stale.wait(timeout=5)

    rows = _psql(
        "SELECT owner_id::text || ':' || generation::text || ':' || value "
        "FROM durable_mutation ORDER BY sequence"
    ).stdout.splitlines()
    if rows != [f"{OWNER_2}:2:new-owner-after-handoff"]:
        raise AssertionError(f"unexpected durable rows after handoff: {rows}")


def _activity_count(
    application_name: str, *, wait_for_lock: bool = False, wait_for_sleep: bool = False
) -> bool:
    if wait_for_lock:
        condition = "wait_event_type = 'Lock'"
    elif wait_for_sleep:
        condition = "wait_event = 'PgSleep'"
    else:
        condition = "state = 'active'"
    result = _psql(
        "SELECT count(*) FROM pg_stat_activity "
        f"WHERE application_name = '{application_name}' AND state = 'active' AND {condition}",
        app_name="d2d-fencing-observer",
    )
    return result.stdout.strip() == "1"


def _activity_pid(application_name: str, *, wait_for_sleep: bool = False) -> int | None:
    condition = "wait_event = 'PgSleep'" if wait_for_sleep else "state = 'active'"
    result = _psql(
        "SELECT pid FROM pg_stat_activity "
        f"WHERE application_name = '{application_name}' AND state = 'active' AND {condition}",
        app_name="d2d-fencing-observer",
    )
    values = result.stdout.splitlines()
    if not values:
        return None
    if len(values) != 1:
        raise AssertionError(f"expected one PostgreSQL backend for {application_name}, got {values}")
    return int(values[0])


def _test_lock_serializes_generation_handoff() -> None:
    _reset_fence()
    executable = shutil.which("psql")
    if executable is None:
        raise RuntimeError("psql is required; install the PostgreSQL client")
    stale_sql = f"""
    BEGIN;
    SELECT generation FROM tenant_fence WHERE tenant_id = '{TENANT_ID}' FOR UPDATE;
    SELECT pg_sleep(2.0);
    SELECT apply_fenced_mutation(
        '{TENANT_ID}', '{EPOCH_1}', 1, '{OWNER_1}', 'old-owner-held-lock'
    );
    COMMIT;
    """
    stale_environment = os.environ.copy()
    stale_environment["PGAPPNAME"] = "stale-owner-holds-lock"
    stale = subprocess.Popen(
        [executable, "-X", "-v", "ON_ERROR_STOP=1", "-Atq", "-c", stale_sql],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=stale_environment,
    )
    new_owner: subprocess.Popen[str] | None = None
    try:
        _wait_until(
            lambda: _activity_count("stale-owner-holds-lock", wait_for_sleep=True),
            timeout=5,
            message="stale owner did not acquire the PostgreSQL row lock",
        )

        new_sql = f"""
        BEGIN;
        SELECT generation FROM tenant_fence WHERE tenant_id = '{TENANT_ID}' FOR UPDATE;
        UPDATE tenant_fence
        SET generation = 2,
            owner_id = '{OWNER_2}',
            lease_expires_at = clock_timestamp() + INTERVAL '5 minutes'
        WHERE tenant_id = '{TENANT_ID}' AND generation = 1;
        SELECT apply_fenced_mutation(
            '{TENANT_ID}', '{EPOCH_1}', 2, '{OWNER_2}', 'new-owner-after-lock'
        );
        COMMIT;
        """
        new_environment = os.environ.copy()
        new_environment["PGAPPNAME"] = "new-owner-waits"
        new_owner = subprocess.Popen(
            [executable, "-X", "-v", "ON_ERROR_STOP=1", "-Atq", "-c", new_sql],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=new_environment,
        )
        _wait_until(
            lambda: _activity_count("new-owner-waits", wait_for_lock=True),
            timeout=5,
            message="new owner did not wait on the stale owner's row lock",
        )

        stale_output, stale_error = stale.communicate(timeout=10)
        if stale.returncode != 0:
            raise AssertionError(f"stale transaction failed: {stale_output} {stale_error}")
        new_output, new_error = new_owner.communicate(timeout=10)
        if new_owner.returncode != 0:
            raise AssertionError(f"new owner transaction failed: {new_output} {new_error}")
    finally:
        if stale.poll() is None:
            stale.kill()
            stale.wait(timeout=5)
        if new_owner is not None and new_owner.poll() is None:
            new_owner.kill()
            new_owner.wait(timeout=5)

    rows = _psql(
        "SELECT owner_id::text || ':' || generation::text || ':' || value "
        "FROM durable_mutation ORDER BY sequence"
    ).stdout.splitlines()
    expected = [
        f"{OWNER_1}:1:old-owner-held-lock",
        f"{OWNER_2}:2:new-owner-after-lock",
    ]
    if rows != expected:
        raise AssertionError(f"row-lock serialization order mismatch: {rows}")


def _test_authority_epoch_and_database_time() -> None:
    _reset_fence()
    _psql(
        f"""
        UPDATE tenant_fence
        SET authority_epoch = '{EPOCH_2}'
        WHERE tenant_id = '{TENANT_ID}';
        """
    )
    epoch_result = _psql(
        f"""
        SELECT apply_fenced_mutation(
            '{TENANT_ID}', '{EPOCH_1}', 1, '{OWNER_1}', 'old-epoch'
        );
        """,
        check=False,
    )
    if epoch_result.returncode == 0 or "stale owner rejected" not in epoch_result.stderr:
        raise AssertionError("a token from the prior authority epoch was accepted")

    _reset_fence()
    _psql(
        f"""
        UPDATE tenant_fence
        SET lease_expires_at = clock_timestamp() - INTERVAL '1 second'
        WHERE tenant_id = '{TENANT_ID}';
        """
    )
    expired_result = _psql(
        f"""
        SELECT apply_fenced_mutation(
            '{TENANT_ID}', '{EPOCH_1}', 1, '{OWNER_1}', 'expired-lease'
        );
        """,
        check=False,
    )
    if expired_result.returncode == 0 or "stale owner rejected" not in expired_result.stderr:
        raise AssertionError("an expired lease was accepted")
    rows = _psql("SELECT count(*) FROM durable_mutation").stdout.strip()
    if rows != "0":
        raise AssertionError(f"rejected epoch/lease attempts wrote {rows} durable rows")


def _test_generation_monotonicity_and_lease_renewal() -> None:
    _reset_fence()
    renewed = _psql(
        f"SELECT renew_tenant_fence('{TENANT_ID}', '{EPOCH_1}', 1, '{OWNER_1}', 300)"
    ).stdout.strip()
    if renewed != "t":
        raise AssertionError(f"active owner lease renewal failed: {renewed}")

    active_acquisition = _psql(
        f"""
        SELECT authority_epoch::text || ':' || generation::text || ':' || owner_id::text
        FROM acquire_tenant_fence('{TENANT_ID}', '{OWNER_2}', 300);
        """,
        check=False,
    )
    if active_acquisition.returncode == 0 or "lease still active" not in active_acquisition.stderr:
        raise AssertionError("a second owner acquired a lease while the current lease was active")

    _psql(
        f"""
        UPDATE tenant_fence
        SET lease_expires_at = clock_timestamp() - INTERVAL '1 second'
        WHERE tenant_id = '{TENANT_ID}';
        """
    )
    first_acquisition = _psql(
        f"""
        SELECT authority_epoch::text || ':' || generation::text || ':' || owner_id::text
        FROM acquire_tenant_fence('{TENANT_ID}', '{OWNER_2}', 300);
        """,
        app_name="replacement-owner-acquires",
    ).stdout.strip()
    if first_acquisition != f"{EPOCH_1}:2:{OWNER_2}":
        raise AssertionError(f"first acquired generation was not monotonic: {first_acquisition}")

    persisted = _psql(
        f"SELECT generation::text || ':' || owner_id::text FROM tenant_fence WHERE tenant_id = '{TENANT_ID}'",
        app_name="new-connection-reads-generation",
    ).stdout.strip()
    if persisted != f"2:{OWNER_2}":
        raise AssertionError(f"generation did not persist across independent connections: {persisted}")

    second_active = _psql(
        f"SELECT * FROM acquire_tenant_fence('{TENANT_ID}', '{OWNER_1}', 300)",
        check=False,
    )
    if second_active.returncode == 0 or "lease still active" not in second_active.stderr:
        raise AssertionError("generation 2 lease was unexpectedly replaced while active")

    _psql(
        f"""
        UPDATE tenant_fence
        SET lease_expires_at = clock_timestamp() - INTERVAL '1 second'
        WHERE tenant_id = '{TENANT_ID}';
        """
    )
    second_acquisition = _psql(
        f"""
        SELECT authority_epoch::text || ':' || generation::text || ':' || owner_id::text
        FROM acquire_tenant_fence('{TENANT_ID}', '{OWNER_1}', 300);
        """,
        app_name="third-owner-acquires",
    ).stdout.strip()
    if second_acquisition != f"{EPOCH_1}:3:{OWNER_1}":
        raise AssertionError(f"generation was reused or skipped unexpectedly: {second_acquisition}")

    stale_renewal = _psql(
        f"SELECT renew_tenant_fence('{TENANT_ID}', '{EPOCH_1}', 1, '{OWNER_1}', 300)",
        check=False,
    )
    if stale_renewal.returncode == 0 or "stale owner rejected" not in stale_renewal.stderr:
        raise AssertionError("a stale owner renewed its lease after generation handoff")

    final = _psql(
        f"SELECT generation::text || ':' || owner_id::text FROM tenant_fence WHERE tenant_id = '{TENANT_ID}'"
    ).stdout.strip()
    if final != f"3:{OWNER_1}":
        raise AssertionError(f"unexpected final authority state: {final}")


def _test_process_termination_releases_lock_and_fences_old_owner() -> None:
    _reset_fence()
    executable = shutil.which("psql")
    if executable is None:
        raise RuntimeError("psql is required; install the PostgreSQL client")
    stale_sql = f"""
    BEGIN;
    SELECT generation FROM tenant_fence WHERE tenant_id = '{TENANT_ID}' FOR UPDATE;
    SELECT pg_sleep(30);
    SELECT apply_fenced_mutation(
        '{TENANT_ID}', '{EPOCH_1}', 1, '{OWNER_1}', 'killed-before-commit'
    );
    COMMIT;
    """
    stale_environment = os.environ.copy()
    stale_environment["PGAPPNAME"] = "stale-owner-killed-with-lock"
    stale = subprocess.Popen(
        [executable, "-X", "-v", "ON_ERROR_STOP=1", "-Atq", "-c", stale_sql],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=stale_environment,
    )
    try:
        _wait_until(
            lambda: _activity_count("stale-owner-killed-with-lock", wait_for_sleep=True),
            timeout=5,
            message="stale process did not acquire the fence row lock before termination",
        )
        backend_pid = _activity_pid(
            "stale-owner-killed-with-lock", wait_for_sleep=True
        )
        if backend_pid is None:
            raise AssertionError("could not identify the stale owner's PostgreSQL backend")
        stale.kill()
        stale.wait(timeout=5)
        terminated = _psql(
            f"SELECT pg_terminate_backend({backend_pid})",
            app_name="d2d-fencing-terminate-backend",
        ).stdout.strip()
        if terminated != "t":
            raise AssertionError(
                f"PostgreSQL did not confirm termination of backend {backend_pid}: {terminated}"
            )
        _wait_until(
            lambda: _activity_pid("stale-owner-killed-with-lock", wait_for_sleep=True) is None,
            timeout=5,
            message="terminated PostgreSQL backend retained its transaction lock",
        )
    finally:
        if stale.poll() is None:
            stale.kill()
            stale.wait(timeout=5)

    _psql(
        f"""
        UPDATE tenant_fence
        SET lease_expires_at = clock_timestamp() - INTERVAL '1 second'
        WHERE tenant_id = '{TENANT_ID}';
        """
    )
    acquired = _psql(
        f"""
        SELECT authority_epoch::text || ':' || generation::text || ':' || owner_id::text
        FROM acquire_tenant_fence('{TENANT_ID}', '{OWNER_2}', 300);
        """,
        app_name="owner-after-process-death",
    ).stdout.strip()
    if acquired != f"{EPOCH_1}:2:{OWNER_2}":
        raise AssertionError(f"replacement process did not acquire generation 2: {acquired}")

    _psql(
        f"""
        SELECT apply_fenced_mutation(
            '{TENANT_ID}', '{EPOCH_1}', 2, '{OWNER_2}', 'replacement-after-process-death'
        );
        """
    )
    stale_result = _psql(
        f"""
        SELECT apply_fenced_mutation(
            '{TENANT_ID}', '{EPOCH_1}', 1, '{OWNER_1}', 'stale-after-process-death'
        );
        """,
        check=False,
    )
    if stale_result.returncode == 0 or "stale owner rejected" not in stale_result.stderr:
        raise AssertionError("the terminated process's old token was accepted after restart")

    rows = _psql(
        "SELECT owner_id::text || ':' || generation::text || ':' || value "
        "FROM durable_mutation ORDER BY sequence"
    ).stdout.splitlines()
    expected = [f"{OWNER_2}:2:replacement-after-process-death"]
    if rows != expected:
        raise AssertionError(f"unexpected durable rows after process termination: {rows}")


def main() -> int:
    if len(sys.argv) == 4 and sys.argv[1] == "--stale-writer":
        return _stale_writer(Path(sys.argv[2]), Path(sys.argv[3]))
    _initialize()
    _test_stale_owner_after_handoff()
    _test_lock_serializes_generation_handoff()
    _test_authority_epoch_and_database_time()
    _test_generation_monotonicity_and_lease_renewal()
    _test_process_termination_releases_lock_and_fences_old_owner()
    print("PostgreSQL fencing prototype: PASS")
    print(
        "Verified: stale-owner rejection, row-lock serialization, authority-epoch rejection, "
        "database-time lease expiry, monotonic acquisition, lease renewal, and process-death handoff."
    )
    print(
        "Boundary: test-only transaction prototype; "
        "no production adapter or multi-replica support is enabled."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
),
            artifact_sha256 TEXT NOT NULL CHECK (artifact_sha256 ~ '^[0-9a-f]{64}        CREATE OR REPLACE FUNCTION acquire_tenant_fence(
            p_tenant_id TEXT,
            p_owner_id UUID,
            p_lease_seconds INTEGER
        ) RETURNS TABLE(
            authority_epoch UUID,
            generation BIGINT,
            owner_id UUID,
            lease_expires_at TIMESTAMPTZ
        )
        LANGUAGE plpgsql
        AS $function$
        DECLARE
            current_fence tenant_fence%ROWTYPE;
        BEGIN
            IF p_lease_seconds < 1 OR p_lease_seconds > 3600 THEN
                RAISE EXCEPTION 'lease duration out of range';
            END IF;
            SELECT fence.* INTO current_fence
            FROM tenant_fence AS fence
            WHERE fence.tenant_id = p_tenant_id
            FOR UPDATE;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'tenant fence is not initialized';
            END IF;
            IF current_fence.lease_expires_at > clock_timestamp() THEN
                RAISE EXCEPTION 'lease still active';
            END IF;
            UPDATE tenant_fence AS fence
            SET generation = current_fence.generation + 1,
                owner_id = p_owner_id,
                lease_expires_at = clock_timestamp() + make_interval(secs => p_lease_seconds)
            WHERE fence.tenant_id = p_tenant_id;
            RETURN QUERY
            SELECT fence.authority_epoch, fence.generation, fence.owner_id, fence.lease_expires_at
            FROM tenant_fence AS fence
            WHERE fence.tenant_id = p_tenant_id;
        END;
        $function$;

        CREATE OR REPLACE FUNCTION renew_tenant_fence(
            p_tenant_id TEXT,
            p_authority_epoch UUID,
            p_generation BIGINT,
            p_owner_id UUID,
            p_lease_seconds INTEGER
        ) RETURNS BOOLEAN
        LANGUAGE plpgsql
        AS $function$
        DECLARE
            current_fence tenant_fence%ROWTYPE;
        BEGIN
            IF p_lease_seconds < 1 OR p_lease_seconds > 3600 THEN
                RAISE EXCEPTION 'lease duration out of range';
            END IF;
            SELECT fence.* INTO current_fence
            FROM tenant_fence AS fence
            WHERE fence.tenant_id = p_tenant_id
            FOR UPDATE;
            IF NOT FOUND
               OR current_fence.authority_epoch <> p_authority_epoch
               OR current_fence.generation <> p_generation
               OR current_fence.owner_id <> p_owner_id
               OR current_fence.lease_expires_at <= clock_timestamp()
            THEN
                RAISE EXCEPTION 'stale owner rejected';
            END IF;
            UPDATE tenant_fence AS fence
            SET lease_expires_at = clock_timestamp() + make_interval(secs => p_lease_seconds)
            WHERE fence.tenant_id = p_tenant_id;
            RETURN TRUE;
        END;
        $function$;

        CREATE OR REPLACE FUNCTION apply_fenced_mutation(
            p_tenant_id TEXT,
            p_authority_epoch UUID,
            p_generation BIGINT,
            p_owner_id UUID,
            p_value TEXT
        ) RETURNS VOID
        LANGUAGE plpgsql
        AS $function$
        DECLARE
            current_fence tenant_fence%ROWTYPE;
        BEGIN
            SELECT * INTO current_fence
            FROM tenant_fence
            WHERE tenant_id = p_tenant_id
            FOR UPDATE;

            IF NOT FOUND
               OR current_fence.authority_epoch <> p_authority_epoch
               OR current_fence.generation <> p_generation
               OR current_fence.owner_id <> p_owner_id
               OR current_fence.lease_expires_at <= clock_timestamp()
            THEN
                RAISE EXCEPTION 'stale owner rejected';
            END IF;

            INSERT INTO durable_mutation (
                tenant_id, authority_epoch, generation, owner_id, value
            ) VALUES (
                p_tenant_id, p_authority_epoch, p_generation, p_owner_id, p_value
            );
        END;
        $function$;
        """
    )
    _reset_fence()


def _reset_fence() -> None:
    _psql(
        f"""
        TRUNCATE durable_mutation RESTART IDENTITY;
        INSERT INTO tenant_fence (
            tenant_id, authority_epoch, generation, owner_id, lease_expires_at
        ) VALUES (
            '{TENANT_ID}', '{EPOCH_1}', 1, '{OWNER_1}',
            clock_timestamp() + INTERVAL '5 minutes'
        )
        ON CONFLICT (tenant_id) DO UPDATE SET
            authority_epoch = EXCLUDED.authority_epoch,
            generation = EXCLUDED.generation,
            owner_id = EXCLUDED.owner_id,
            lease_expires_at = EXCLUDED.lease_expires_at;
        """
    )


def _stale_writer(ready_path: Path, resume_path: Path) -> int:
    ready_path.touch()
    _wait_until(
        lambda: resume_path.exists(),
        timeout=15,
        message="timed out waiting for stale owner to resume",
    )
    result = _psql(
        f"""
        BEGIN;
        SELECT apply_fenced_mutation(
            '{TENANT_ID}', '{EPOCH_1}', 1, '{OWNER_1}', 'stale-after-handoff'
        );
        COMMIT;
        """,
        app_name="stale-owner-resumed",
        check=False,
    )
    if result.returncode == 0 or "stale owner rejected" not in result.stderr:
        print(result.stdout)
        print(result.stderr, file=sys.stderr)
        return 1
    print("stale-owner-rejected")
    return 0


def _test_stale_owner_after_handoff() -> None:
    _reset_fence()
    with tempfile.TemporaryDirectory(prefix="d2d-pg-fence-") as directory:
        ready = Path(directory) / "ready"
        resume = Path(directory) / "resume"
        stale = subprocess.Popen(
            [sys.executable, __file__, "--stale-writer", str(ready), str(resume)],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            env=os.environ.copy(),
        )
        try:
            _wait_until(
                lambda: ready.exists(),
                timeout=5,
                message="stale owner did not reach its pre-transaction pause",
            )
            _psql(
                f"""
                BEGIN;
                SELECT generation FROM tenant_fence
                WHERE tenant_id = '{TENANT_ID}' FOR UPDATE;
                UPDATE tenant_fence
                SET generation = 2,
                    owner_id = '{OWNER_2}',
                    lease_expires_at = clock_timestamp() + INTERVAL '5 minutes'
                WHERE tenant_id = '{TENANT_ID}' AND generation = 1;
                SELECT apply_fenced_mutation(
                    '{TENANT_ID}', '{EPOCH_1}', 2, '{OWNER_2}', 'new-owner-after-handoff'
                );
                COMMIT;
                """,
                app_name="new-owner-handoff",
            )
            resume.touch()
            output, _ = stale.communicate(timeout=10)
            output = output or ""
            if stale.returncode != 0 or "stale-owner-rejected" not in output:
                raise AssertionError(f"stale process did not reject its old token: {output}")
        finally:
            if stale.poll() is None:
                stale.kill()
                stale.wait(timeout=5)

    rows = _psql(
        "SELECT owner_id::text || ':' || generation::text || ':' || value "
        "FROM durable_mutation ORDER BY sequence"
    ).stdout.splitlines()
    if rows != [f"{OWNER_2}:2:new-owner-after-handoff"]:
        raise AssertionError(f"unexpected durable rows after handoff: {rows}")


def _activity_count(
    application_name: str, *, wait_for_lock: bool = False, wait_for_sleep: bool = False
) -> bool:
    if wait_for_lock:
        condition = "wait_event_type = 'Lock'"
    elif wait_for_sleep:
        condition = "wait_event = 'PgSleep'"
    else:
        condition = "state = 'active'"
    result = _psql(
        "SELECT count(*) FROM pg_stat_activity "
        f"WHERE application_name = '{application_name}' AND state = 'active' AND {condition}",
        app_name="d2d-fencing-observer",
    )
    return result.stdout.strip() == "1"


def _activity_pid(application_name: str, *, wait_for_sleep: bool = False) -> int | None:
    condition = "wait_event = 'PgSleep'" if wait_for_sleep else "state = 'active'"
    result = _psql(
        "SELECT pid FROM pg_stat_activity "
        f"WHERE application_name = '{application_name}' AND state = 'active' AND {condition}",
        app_name="d2d-fencing-observer",
    )
    values = result.stdout.splitlines()
    if not values:
        return None
    if len(values) != 1:
        raise AssertionError(f"expected one PostgreSQL backend for {application_name}, got {values}")
    return int(values[0])


def _test_lock_serializes_generation_handoff() -> None:
    _reset_fence()
    executable = shutil.which("psql")
    if executable is None:
        raise RuntimeError("psql is required; install the PostgreSQL client")
    stale_sql = f"""
    BEGIN;
    SELECT generation FROM tenant_fence WHERE tenant_id = '{TENANT_ID}' FOR UPDATE;
    SELECT pg_sleep(2.0);
    SELECT apply_fenced_mutation(
        '{TENANT_ID}', '{EPOCH_1}', 1, '{OWNER_1}', 'old-owner-held-lock'
    );
    COMMIT;
    """
    stale_environment = os.environ.copy()
    stale_environment["PGAPPNAME"] = "stale-owner-holds-lock"
    stale = subprocess.Popen(
        [executable, "-X", "-v", "ON_ERROR_STOP=1", "-Atq", "-c", stale_sql],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=stale_environment,
    )
    new_owner: subprocess.Popen[str] | None = None
    try:
        _wait_until(
            lambda: _activity_count("stale-owner-holds-lock", wait_for_sleep=True),
            timeout=5,
            message="stale owner did not acquire the PostgreSQL row lock",
        )

        new_sql = f"""
        BEGIN;
        SELECT generation FROM tenant_fence WHERE tenant_id = '{TENANT_ID}' FOR UPDATE;
        UPDATE tenant_fence
        SET generation = 2,
            owner_id = '{OWNER_2}',
            lease_expires_at = clock_timestamp() + INTERVAL '5 minutes'
        WHERE tenant_id = '{TENANT_ID}' AND generation = 1;
        SELECT apply_fenced_mutation(
            '{TENANT_ID}', '{EPOCH_1}', 2, '{OWNER_2}', 'new-owner-after-lock'
        );
        COMMIT;
        """
        new_environment = os.environ.copy()
        new_environment["PGAPPNAME"] = "new-owner-waits"
        new_owner = subprocess.Popen(
            [executable, "-X", "-v", "ON_ERROR_STOP=1", "-Atq", "-c", new_sql],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=new_environment,
        )
        _wait_until(
            lambda: _activity_count("new-owner-waits", wait_for_lock=True),
            timeout=5,
            message="new owner did not wait on the stale owner's row lock",
        )

        stale_output, stale_error = stale.communicate(timeout=10)
        if stale.returncode != 0:
            raise AssertionError(f"stale transaction failed: {stale_output} {stale_error}")
        new_output, new_error = new_owner.communicate(timeout=10)
        if new_owner.returncode != 0:
            raise AssertionError(f"new owner transaction failed: {new_output} {new_error}")
    finally:
        if stale.poll() is None:
            stale.kill()
            stale.wait(timeout=5)
        if new_owner is not None and new_owner.poll() is None:
            new_owner.kill()
            new_owner.wait(timeout=5)

    rows = _psql(
        "SELECT owner_id::text || ':' || generation::text || ':' || value "
        "FROM durable_mutation ORDER BY sequence"
    ).stdout.splitlines()
    expected = [
        f"{OWNER_1}:1:old-owner-held-lock",
        f"{OWNER_2}:2:new-owner-after-lock",
    ]
    if rows != expected:
        raise AssertionError(f"row-lock serialization order mismatch: {rows}")


def _test_authority_epoch_and_database_time() -> None:
    _reset_fence()
    _psql(
        f"""
        UPDATE tenant_fence
        SET authority_epoch = '{EPOCH_2}'
        WHERE tenant_id = '{TENANT_ID}';
        """
    )
    epoch_result = _psql(
        f"""
        SELECT apply_fenced_mutation(
            '{TENANT_ID}', '{EPOCH_1}', 1, '{OWNER_1}', 'old-epoch'
        );
        """,
        check=False,
    )
    if epoch_result.returncode == 0 or "stale owner rejected" not in epoch_result.stderr:
        raise AssertionError("a token from the prior authority epoch was accepted")

    _reset_fence()
    _psql(
        f"""
        UPDATE tenant_fence
        SET lease_expires_at = clock_timestamp() - INTERVAL '1 second'
        WHERE tenant_id = '{TENANT_ID}';
        """
    )
    expired_result = _psql(
        f"""
        SELECT apply_fenced_mutation(
            '{TENANT_ID}', '{EPOCH_1}', 1, '{OWNER_1}', 'expired-lease'
        );
        """,
        check=False,
    )
    if expired_result.returncode == 0 or "stale owner rejected" not in expired_result.stderr:
        raise AssertionError("an expired lease was accepted")
    rows = _psql("SELECT count(*) FROM durable_mutation").stdout.strip()
    if rows != "0":
        raise AssertionError(f"rejected epoch/lease attempts wrote {rows} durable rows")


def _test_generation_monotonicity_and_lease_renewal() -> None:
    _reset_fence()
    renewed = _psql(
        f"SELECT renew_tenant_fence('{TENANT_ID}', '{EPOCH_1}', 1, '{OWNER_1}', 300)"
    ).stdout.strip()
    if renewed != "t":
        raise AssertionError(f"active owner lease renewal failed: {renewed}")

    active_acquisition = _psql(
        f"""
        SELECT authority_epoch::text || ':' || generation::text || ':' || owner_id::text
        FROM acquire_tenant_fence('{TENANT_ID}', '{OWNER_2}', 300);
        """,
        check=False,
    )
    if active_acquisition.returncode == 0 or "lease still active" not in active_acquisition.stderr:
        raise AssertionError("a second owner acquired a lease while the current lease was active")

    _psql(
        f"""
        UPDATE tenant_fence
        SET lease_expires_at = clock_timestamp() - INTERVAL '1 second'
        WHERE tenant_id = '{TENANT_ID}';
        """
    )
    first_acquisition = _psql(
        f"""
        SELECT authority_epoch::text || ':' || generation::text || ':' || owner_id::text
        FROM acquire_tenant_fence('{TENANT_ID}', '{OWNER_2}', 300);
        """,
        app_name="replacement-owner-acquires",
    ).stdout.strip()
    if first_acquisition != f"{EPOCH_1}:2:{OWNER_2}":
        raise AssertionError(f"first acquired generation was not monotonic: {first_acquisition}")

    persisted = _psql(
        f"SELECT generation::text || ':' || owner_id::text FROM tenant_fence WHERE tenant_id = '{TENANT_ID}'",
        app_name="new-connection-reads-generation",
    ).stdout.strip()
    if persisted != f"2:{OWNER_2}":
        raise AssertionError(f"generation did not persist across independent connections: {persisted}")

    second_active = _psql(
        f"SELECT * FROM acquire_tenant_fence('{TENANT_ID}', '{OWNER_1}', 300)",
        check=False,
    )
    if second_active.returncode == 0 or "lease still active" not in second_active.stderr:
        raise AssertionError("generation 2 lease was unexpectedly replaced while active")

    _psql(
        f"""
        UPDATE tenant_fence
        SET lease_expires_at = clock_timestamp() - INTERVAL '1 second'
        WHERE tenant_id = '{TENANT_ID}';
        """
    )
    second_acquisition = _psql(
        f"""
        SELECT authority_epoch::text || ':' || generation::text || ':' || owner_id::text
        FROM acquire_tenant_fence('{TENANT_ID}', '{OWNER_1}', 300);
        """,
        app_name="third-owner-acquires",
    ).stdout.strip()
    if second_acquisition != f"{EPOCH_1}:3:{OWNER_1}":
        raise AssertionError(f"generation was reused or skipped unexpectedly: {second_acquisition}")

    stale_renewal = _psql(
        f"SELECT renew_tenant_fence('{TENANT_ID}', '{EPOCH_1}', 1, '{OWNER_1}', 300)",
        check=False,
    )
    if stale_renewal.returncode == 0 or "stale owner rejected" not in stale_renewal.stderr:
        raise AssertionError("a stale owner renewed its lease after generation handoff")

    final = _psql(
        f"SELECT generation::text || ':' || owner_id::text FROM tenant_fence WHERE tenant_id = '{TENANT_ID}'"
    ).stdout.strip()
    if final != f"3:{OWNER_1}":
        raise AssertionError(f"unexpected final authority state: {final}")


def _test_process_termination_releases_lock_and_fences_old_owner() -> None:
    _reset_fence()
    executable = shutil.which("psql")
    if executable is None:
        raise RuntimeError("psql is required; install the PostgreSQL client")
    stale_sql = f"""
    BEGIN;
    SELECT generation FROM tenant_fence WHERE tenant_id = '{TENANT_ID}' FOR UPDATE;
    SELECT pg_sleep(30);
    SELECT apply_fenced_mutation(
        '{TENANT_ID}', '{EPOCH_1}', 1, '{OWNER_1}', 'killed-before-commit'
    );
    COMMIT;
    """
    stale_environment = os.environ.copy()
    stale_environment["PGAPPNAME"] = "stale-owner-killed-with-lock"
    stale = subprocess.Popen(
        [executable, "-X", "-v", "ON_ERROR_STOP=1", "-Atq", "-c", stale_sql],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=stale_environment,
    )
    try:
        _wait_until(
            lambda: _activity_count("stale-owner-killed-with-lock", wait_for_sleep=True),
            timeout=5,
            message="stale process did not acquire the fence row lock before termination",
        )
        backend_pid = _activity_pid(
            "stale-owner-killed-with-lock", wait_for_sleep=True
        )
        if backend_pid is None:
            raise AssertionError("could not identify the stale owner's PostgreSQL backend")
        stale.kill()
        stale.wait(timeout=5)
        terminated = _psql(
            f"SELECT pg_terminate_backend({backend_pid})",
            app_name="d2d-fencing-terminate-backend",
        ).stdout.strip()
        if terminated != "t":
            raise AssertionError(
                f"PostgreSQL did not confirm termination of backend {backend_pid}: {terminated}"
            )
        _wait_until(
            lambda: _activity_pid("stale-owner-killed-with-lock", wait_for_sleep=True) is None,
            timeout=5,
            message="terminated PostgreSQL backend retained its transaction lock",
        )
    finally:
        if stale.poll() is None:
            stale.kill()
            stale.wait(timeout=5)

    _psql(
        f"""
        UPDATE tenant_fence
        SET lease_expires_at = clock_timestamp() - INTERVAL '1 second'
        WHERE tenant_id = '{TENANT_ID}';
        """
    )
    acquired = _psql(
        f"""
        SELECT authority_epoch::text || ':' || generation::text || ':' || owner_id::text
        FROM acquire_tenant_fence('{TENANT_ID}', '{OWNER_2}', 300);
        """,
        app_name="owner-after-process-death",
    ).stdout.strip()
    if acquired != f"{EPOCH_1}:2:{OWNER_2}":
        raise AssertionError(f"replacement process did not acquire generation 2: {acquired}")

    _psql(
        f"""
        SELECT apply_fenced_mutation(
            '{TENANT_ID}', '{EPOCH_1}', 2, '{OWNER_2}', 'replacement-after-process-death'
        );
        """
    )
    stale_result = _psql(
        f"""
        SELECT apply_fenced_mutation(
            '{TENANT_ID}', '{EPOCH_1}', 1, '{OWNER_1}', 'stale-after-process-death'
        );
        """,
        check=False,
    )
    if stale_result.returncode == 0 or "stale owner rejected" not in stale_result.stderr:
        raise AssertionError("the terminated process's old token was accepted after restart")

    rows = _psql(
        "SELECT owner_id::text || ':' || generation::text || ':' || value "
        "FROM durable_mutation ORDER BY sequence"
    ).stdout.splitlines()
    expected = [f"{OWNER_2}:2:replacement-after-process-death"]
    if rows != expected:
        raise AssertionError(f"unexpected durable rows after process termination: {rows}")


def main() -> int:
    if len(sys.argv) == 4 and sys.argv[1] == "--stale-writer":
        return _stale_writer(Path(sys.argv[2]), Path(sys.argv[3]))
    _initialize()
    _test_stale_owner_after_handoff()
    _test_lock_serializes_generation_handoff()
    _test_authority_epoch_and_database_time()
    _test_generation_monotonicity_and_lease_renewal()
    _test_process_termination_releases_lock_and_fences_old_owner()
    print("PostgreSQL fencing prototype: PASS")
    print(
        "Verified: stale-owner rejection, row-lock serialization, authority-epoch rejection, "
        "database-time lease expiry, monotonic acquisition, lease renewal, and process-death handoff."
    )
    print(
        "Boundary: test-only transaction prototype; "
        "no production adapter or multi-replica support is enabled."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
),
            status TEXT NOT NULL CHECK (status IN ('pending', 'published'))
        );
        CREATE OR REPLACE FUNCTION acquire_tenant_fence(
            p_tenant_id TEXT,
            p_owner_id UUID,
            p_lease_seconds INTEGER
        ) RETURNS TABLE(
            authority_epoch UUID,
            generation BIGINT,
            owner_id UUID,
            lease_expires_at TIMESTAMPTZ
        )
        LANGUAGE plpgsql
        AS $function$
        DECLARE
            current_fence tenant_fence%ROWTYPE;
        BEGIN
            IF p_lease_seconds < 1 OR p_lease_seconds > 3600 THEN
                RAISE EXCEPTION 'lease duration out of range';
            END IF;
            SELECT fence.* INTO current_fence
            FROM tenant_fence AS fence
            WHERE fence.tenant_id = p_tenant_id
            FOR UPDATE;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'tenant fence is not initialized';
            END IF;
            IF current_fence.lease_expires_at > clock_timestamp() THEN
                RAISE EXCEPTION 'lease still active';
            END IF;
            UPDATE tenant_fence AS fence
            SET generation = current_fence.generation + 1,
                owner_id = p_owner_id,
                lease_expires_at = clock_timestamp() + make_interval(secs => p_lease_seconds)
            WHERE fence.tenant_id = p_tenant_id;
            RETURN QUERY
            SELECT fence.authority_epoch, fence.generation, fence.owner_id, fence.lease_expires_at
            FROM tenant_fence AS fence
            WHERE fence.tenant_id = p_tenant_id;
        END;
        $function$;

        CREATE OR REPLACE FUNCTION renew_tenant_fence(
            p_tenant_id TEXT,
            p_authority_epoch UUID,
            p_generation BIGINT,
            p_owner_id UUID,
            p_lease_seconds INTEGER
        ) RETURNS BOOLEAN
        LANGUAGE plpgsql
        AS $function$
        DECLARE
            current_fence tenant_fence%ROWTYPE;
        BEGIN
            IF p_lease_seconds < 1 OR p_lease_seconds > 3600 THEN
                RAISE EXCEPTION 'lease duration out of range';
            END IF;
            SELECT fence.* INTO current_fence
            FROM tenant_fence AS fence
            WHERE fence.tenant_id = p_tenant_id
            FOR UPDATE;
            IF NOT FOUND
               OR current_fence.authority_epoch <> p_authority_epoch
               OR current_fence.generation <> p_generation
               OR current_fence.owner_id <> p_owner_id
               OR current_fence.lease_expires_at <= clock_timestamp()
            THEN
                RAISE EXCEPTION 'stale owner rejected';
            END IF;
            UPDATE tenant_fence AS fence
            SET lease_expires_at = clock_timestamp() + make_interval(secs => p_lease_seconds)
            WHERE fence.tenant_id = p_tenant_id;
            RETURN TRUE;
        END;
        $function$;

        CREATE OR REPLACE FUNCTION apply_fenced_mutation(
            p_tenant_id TEXT,
            p_authority_epoch UUID,
            p_generation BIGINT,
            p_owner_id UUID,
            p_value TEXT
        ) RETURNS VOID
        LANGUAGE plpgsql
        AS $function$
        DECLARE
            current_fence tenant_fence%ROWTYPE;
        BEGIN
            SELECT * INTO current_fence
            FROM tenant_fence
            WHERE tenant_id = p_tenant_id
            FOR UPDATE;

            IF NOT FOUND
               OR current_fence.authority_epoch <> p_authority_epoch
               OR current_fence.generation <> p_generation
               OR current_fence.owner_id <> p_owner_id
               OR current_fence.lease_expires_at <= clock_timestamp()
            THEN
                RAISE EXCEPTION 'stale owner rejected';
            END IF;

            INSERT INTO durable_mutation (
                tenant_id, authority_epoch, generation, owner_id, value
            ) VALUES (
                p_tenant_id, p_authority_epoch, p_generation, p_owner_id, p_value
            );
        END;
        $function$;
        """
    )
    _reset_fence()


def _reset_fence() -> None:
    _psql(
        f"""
        TRUNCATE durable_mutation RESTART IDENTITY;
        INSERT INTO tenant_fence (
            tenant_id, authority_epoch, generation, owner_id, lease_expires_at
        ) VALUES (
            '{TENANT_ID}', '{EPOCH_1}', 1, '{OWNER_1}',
            clock_timestamp() + INTERVAL '5 minutes'
        )
        ON CONFLICT (tenant_id) DO UPDATE SET
            authority_epoch = EXCLUDED.authority_epoch,
            generation = EXCLUDED.generation,
            owner_id = EXCLUDED.owner_id,
            lease_expires_at = EXCLUDED.lease_expires_at;
        """
    )


def _stale_writer(ready_path: Path, resume_path: Path) -> int:
    ready_path.touch()
    _wait_until(
        lambda: resume_path.exists(),
        timeout=15,
        message="timed out waiting for stale owner to resume",
    )
    result = _psql(
        f"""
        BEGIN;
        SELECT apply_fenced_mutation(
            '{TENANT_ID}', '{EPOCH_1}', 1, '{OWNER_1}', 'stale-after-handoff'
        );
        COMMIT;
        """,
        app_name="stale-owner-resumed",
        check=False,
    )
    if result.returncode == 0 or "stale owner rejected" not in result.stderr:
        print(result.stdout)
        print(result.stderr, file=sys.stderr)
        return 1
    print("stale-owner-rejected")
    return 0


def _test_stale_owner_after_handoff() -> None:
    _reset_fence()
    with tempfile.TemporaryDirectory(prefix="d2d-pg-fence-") as directory:
        ready = Path(directory) / "ready"
        resume = Path(directory) / "resume"
        stale = subprocess.Popen(
            [sys.executable, __file__, "--stale-writer", str(ready), str(resume)],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            env=os.environ.copy(),
        )
        try:
            _wait_until(
                lambda: ready.exists(),
                timeout=5,
                message="stale owner did not reach its pre-transaction pause",
            )
            _psql(
                f"""
                BEGIN;
                SELECT generation FROM tenant_fence
                WHERE tenant_id = '{TENANT_ID}' FOR UPDATE;
                UPDATE tenant_fence
                SET generation = 2,
                    owner_id = '{OWNER_2}',
                    lease_expires_at = clock_timestamp() + INTERVAL '5 minutes'
                WHERE tenant_id = '{TENANT_ID}' AND generation = 1;
                SELECT apply_fenced_mutation(
                    '{TENANT_ID}', '{EPOCH_1}', 2, '{OWNER_2}', 'new-owner-after-handoff'
                );
                COMMIT;
                """,
                app_name="new-owner-handoff",
            )
            resume.touch()
            output, _ = stale.communicate(timeout=10)
            output = output or ""
            if stale.returncode != 0 or "stale-owner-rejected" not in output:
                raise AssertionError(f"stale process did not reject its old token: {output}")
        finally:
            if stale.poll() is None:
                stale.kill()
                stale.wait(timeout=5)

    rows = _psql(
        "SELECT owner_id::text || ':' || generation::text || ':' || value "
        "FROM durable_mutation ORDER BY sequence"
    ).stdout.splitlines()
    if rows != [f"{OWNER_2}:2:new-owner-after-handoff"]:
        raise AssertionError(f"unexpected durable rows after handoff: {rows}")


def _activity_count(
    application_name: str, *, wait_for_lock: bool = False, wait_for_sleep: bool = False
) -> bool:
    if wait_for_lock:
        condition = "wait_event_type = 'Lock'"
    elif wait_for_sleep:
        condition = "wait_event = 'PgSleep'"
    else:
        condition = "state = 'active'"
    result = _psql(
        "SELECT count(*) FROM pg_stat_activity "
        f"WHERE application_name = '{application_name}' AND state = 'active' AND {condition}",
        app_name="d2d-fencing-observer",
    )
    return result.stdout.strip() == "1"


def _activity_pid(application_name: str, *, wait_for_sleep: bool = False) -> int | None:
    condition = "wait_event = 'PgSleep'" if wait_for_sleep else "state = 'active'"
    result = _psql(
        "SELECT pid FROM pg_stat_activity "
        f"WHERE application_name = '{application_name}' AND state = 'active' AND {condition}",
        app_name="d2d-fencing-observer",
    )
    values = result.stdout.splitlines()
    if not values:
        return None
    if len(values) != 1:
        raise AssertionError(f"expected one PostgreSQL backend for {application_name}, got {values}")
    return int(values[0])


def _test_lock_serializes_generation_handoff() -> None:
    _reset_fence()
    executable = shutil.which("psql")
    if executable is None:
        raise RuntimeError("psql is required; install the PostgreSQL client")
    stale_sql = f"""
    BEGIN;
    SELECT generation FROM tenant_fence WHERE tenant_id = '{TENANT_ID}' FOR UPDATE;
    SELECT pg_sleep(2.0);
    SELECT apply_fenced_mutation(
        '{TENANT_ID}', '{EPOCH_1}', 1, '{OWNER_1}', 'old-owner-held-lock'
    );
    COMMIT;
    """
    stale_environment = os.environ.copy()
    stale_environment["PGAPPNAME"] = "stale-owner-holds-lock"
    stale = subprocess.Popen(
        [executable, "-X", "-v", "ON_ERROR_STOP=1", "-Atq", "-c", stale_sql],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=stale_environment,
    )
    new_owner: subprocess.Popen[str] | None = None
    try:
        _wait_until(
            lambda: _activity_count("stale-owner-holds-lock", wait_for_sleep=True),
            timeout=5,
            message="stale owner did not acquire the PostgreSQL row lock",
        )

        new_sql = f"""
        BEGIN;
        SELECT generation FROM tenant_fence WHERE tenant_id = '{TENANT_ID}' FOR UPDATE;
        UPDATE tenant_fence
        SET generation = 2,
            owner_id = '{OWNER_2}',
            lease_expires_at = clock_timestamp() + INTERVAL '5 minutes'
        WHERE tenant_id = '{TENANT_ID}' AND generation = 1;
        SELECT apply_fenced_mutation(
            '{TENANT_ID}', '{EPOCH_1}', 2, '{OWNER_2}', 'new-owner-after-lock'
        );
        COMMIT;
        """
        new_environment = os.environ.copy()
        new_environment["PGAPPNAME"] = "new-owner-waits"
        new_owner = subprocess.Popen(
            [executable, "-X", "-v", "ON_ERROR_STOP=1", "-Atq", "-c", new_sql],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=new_environment,
        )
        _wait_until(
            lambda: _activity_count("new-owner-waits", wait_for_lock=True),
            timeout=5,
            message="new owner did not wait on the stale owner's row lock",
        )

        stale_output, stale_error = stale.communicate(timeout=10)
        if stale.returncode != 0:
            raise AssertionError(f"stale transaction failed: {stale_output} {stale_error}")
        new_output, new_error = new_owner.communicate(timeout=10)
        if new_owner.returncode != 0:
            raise AssertionError(f"new owner transaction failed: {new_output} {new_error}")
    finally:
        if stale.poll() is None:
            stale.kill()
            stale.wait(timeout=5)
        if new_owner is not None and new_owner.poll() is None:
            new_owner.kill()
            new_owner.wait(timeout=5)

    rows = _psql(
        "SELECT owner_id::text || ':' || generation::text || ':' || value "
        "FROM durable_mutation ORDER BY sequence"
    ).stdout.splitlines()
    expected = [
        f"{OWNER_1}:1:old-owner-held-lock",
        f"{OWNER_2}:2:new-owner-after-lock",
    ]
    if rows != expected:
        raise AssertionError(f"row-lock serialization order mismatch: {rows}")


def _test_authority_epoch_and_database_time() -> None:
    _reset_fence()
    _psql(
        f"""
        UPDATE tenant_fence
        SET authority_epoch = '{EPOCH_2}'
        WHERE tenant_id = '{TENANT_ID}';
        """
    )
    epoch_result = _psql(
        f"""
        SELECT apply_fenced_mutation(
            '{TENANT_ID}', '{EPOCH_1}', 1, '{OWNER_1}', 'old-epoch'
        );
        """,
        check=False,
    )
    if epoch_result.returncode == 0 or "stale owner rejected" not in epoch_result.stderr:
        raise AssertionError("a token from the prior authority epoch was accepted")

    _reset_fence()
    _psql(
        f"""
        UPDATE tenant_fence
        SET lease_expires_at = clock_timestamp() - INTERVAL '1 second'
        WHERE tenant_id = '{TENANT_ID}';
        """
    )
    expired_result = _psql(
        f"""
        SELECT apply_fenced_mutation(
            '{TENANT_ID}', '{EPOCH_1}', 1, '{OWNER_1}', 'expired-lease'
        );
        """,
        check=False,
    )
    if expired_result.returncode == 0 or "stale owner rejected" not in expired_result.stderr:
        raise AssertionError("an expired lease was accepted")
    rows = _psql("SELECT count(*) FROM durable_mutation").stdout.strip()
    if rows != "0":
        raise AssertionError(f"rejected epoch/lease attempts wrote {rows} durable rows")


def _test_generation_monotonicity_and_lease_renewal() -> None:
    _reset_fence()
    renewed = _psql(
        f"SELECT renew_tenant_fence('{TENANT_ID}', '{EPOCH_1}', 1, '{OWNER_1}', 300)"
    ).stdout.strip()
    if renewed != "t":
        raise AssertionError(f"active owner lease renewal failed: {renewed}")

    active_acquisition = _psql(
        f"""
        SELECT authority_epoch::text || ':' || generation::text || ':' || owner_id::text
        FROM acquire_tenant_fence('{TENANT_ID}', '{OWNER_2}', 300);
        """,
        check=False,
    )
    if active_acquisition.returncode == 0 or "lease still active" not in active_acquisition.stderr:
        raise AssertionError("a second owner acquired a lease while the current lease was active")

    _psql(
        f"""
        UPDATE tenant_fence
        SET lease_expires_at = clock_timestamp() - INTERVAL '1 second'
        WHERE tenant_id = '{TENANT_ID}';
        """
    )
    first_acquisition = _psql(
        f"""
        SELECT authority_epoch::text || ':' || generation::text || ':' || owner_id::text
        FROM acquire_tenant_fence('{TENANT_ID}', '{OWNER_2}', 300);
        """,
        app_name="replacement-owner-acquires",
    ).stdout.strip()
    if first_acquisition != f"{EPOCH_1}:2:{OWNER_2}":
        raise AssertionError(f"first acquired generation was not monotonic: {first_acquisition}")

    persisted = _psql(
        f"SELECT generation::text || ':' || owner_id::text FROM tenant_fence WHERE tenant_id = '{TENANT_ID}'",
        app_name="new-connection-reads-generation",
    ).stdout.strip()
    if persisted != f"2:{OWNER_2}":
        raise AssertionError(f"generation did not persist across independent connections: {persisted}")

    second_active = _psql(
        f"SELECT * FROM acquire_tenant_fence('{TENANT_ID}', '{OWNER_1}', 300)",
        check=False,
    )
    if second_active.returncode == 0 or "lease still active" not in second_active.stderr:
        raise AssertionError("generation 2 lease was unexpectedly replaced while active")

    _psql(
        f"""
        UPDATE tenant_fence
        SET lease_expires_at = clock_timestamp() - INTERVAL '1 second'
        WHERE tenant_id = '{TENANT_ID}';
        """
    )
    second_acquisition = _psql(
        f"""
        SELECT authority_epoch::text || ':' || generation::text || ':' || owner_id::text
        FROM acquire_tenant_fence('{TENANT_ID}', '{OWNER_1}', 300);
        """,
        app_name="third-owner-acquires",
    ).stdout.strip()
    if second_acquisition != f"{EPOCH_1}:3:{OWNER_1}":
        raise AssertionError(f"generation was reused or skipped unexpectedly: {second_acquisition}")

    stale_renewal = _psql(
        f"SELECT renew_tenant_fence('{TENANT_ID}', '{EPOCH_1}', 1, '{OWNER_1}', 300)",
        check=False,
    )
    if stale_renewal.returncode == 0 or "stale owner rejected" not in stale_renewal.stderr:
        raise AssertionError("a stale owner renewed its lease after generation handoff")

    final = _psql(
        f"SELECT generation::text || ':' || owner_id::text FROM tenant_fence WHERE tenant_id = '{TENANT_ID}'"
    ).stdout.strip()
    if final != f"3:{OWNER_1}":
        raise AssertionError(f"unexpected final authority state: {final}")


def _test_process_termination_releases_lock_and_fences_old_owner() -> None:
    _reset_fence()
    executable = shutil.which("psql")
    if executable is None:
        raise RuntimeError("psql is required; install the PostgreSQL client")
    stale_sql = f"""
    BEGIN;
    SELECT generation FROM tenant_fence WHERE tenant_id = '{TENANT_ID}' FOR UPDATE;
    SELECT pg_sleep(30);
    SELECT apply_fenced_mutation(
        '{TENANT_ID}', '{EPOCH_1}', 1, '{OWNER_1}', 'killed-before-commit'
    );
    COMMIT;
    """
    stale_environment = os.environ.copy()
    stale_environment["PGAPPNAME"] = "stale-owner-killed-with-lock"
    stale = subprocess.Popen(
        [executable, "-X", "-v", "ON_ERROR_STOP=1", "-Atq", "-c", stale_sql],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=stale_environment,
    )
    try:
        _wait_until(
            lambda: _activity_count("stale-owner-killed-with-lock", wait_for_sleep=True),
            timeout=5,
            message="stale process did not acquire the fence row lock before termination",
        )
        backend_pid = _activity_pid(
            "stale-owner-killed-with-lock", wait_for_sleep=True
        )
        if backend_pid is None:
            raise AssertionError("could not identify the stale owner's PostgreSQL backend")
        stale.kill()
        stale.wait(timeout=5)
        terminated = _psql(
            f"SELECT pg_terminate_backend({backend_pid})",
            app_name="d2d-fencing-terminate-backend",
        ).stdout.strip()
        if terminated != "t":
            raise AssertionError(
                f"PostgreSQL did not confirm termination of backend {backend_pid}: {terminated}"
            )
        _wait_until(
            lambda: _activity_pid("stale-owner-killed-with-lock", wait_for_sleep=True) is None,
            timeout=5,
            message="terminated PostgreSQL backend retained its transaction lock",
        )
    finally:
        if stale.poll() is None:
            stale.kill()
            stale.wait(timeout=5)

    _psql(
        f"""
        UPDATE tenant_fence
        SET lease_expires_at = clock_timestamp() - INTERVAL '1 second'
        WHERE tenant_id = '{TENANT_ID}';
        """
    )
    acquired = _psql(
        f"""
        SELECT authority_epoch::text || ':' || generation::text || ':' || owner_id::text
        FROM acquire_tenant_fence('{TENANT_ID}', '{OWNER_2}', 300);
        """,
        app_name="owner-after-process-death",
    ).stdout.strip()
    if acquired != f"{EPOCH_1}:2:{OWNER_2}":
        raise AssertionError(f"replacement process did not acquire generation 2: {acquired}")

    _psql(
        f"""
        SELECT apply_fenced_mutation(
            '{TENANT_ID}', '{EPOCH_1}', 2, '{OWNER_2}', 'replacement-after-process-death'
        );
        """
    )
    stale_result = _psql(
        f"""
        SELECT apply_fenced_mutation(
            '{TENANT_ID}', '{EPOCH_1}', 1, '{OWNER_1}', 'stale-after-process-death'
        );
        """,
        check=False,
    )
    if stale_result.returncode == 0 or "stale owner rejected" not in stale_result.stderr:
        raise AssertionError("the terminated process's old token was accepted after restart")

    rows = _psql(
        "SELECT owner_id::text || ':' || generation::text || ':' || value "
        "FROM durable_mutation ORDER BY sequence"
    ).stdout.splitlines()
    expected = [f"{OWNER_2}:2:replacement-after-process-death"]
    if rows != expected:
        raise AssertionError(f"unexpected durable rows after process termination: {rows}")


def main() -> int:
    if len(sys.argv) == 4 and sys.argv[1] == "--stale-writer":
        return _stale_writer(Path(sys.argv[2]), Path(sys.argv[3]))
    _initialize()
    _test_stale_owner_after_handoff()
    _test_lock_serializes_generation_handoff()
    _test_authority_epoch_and_database_time()
    _test_generation_monotonicity_and_lease_renewal()
    _test_process_termination_releases_lock_and_fences_old_owner()
    print("PostgreSQL fencing prototype: PASS")
    print(
        "Verified: stale-owner rejection, row-lock serialization, authority-epoch rejection, "
        "database-time lease expiry, monotonic acquisition, lease renewal, and process-death handoff."
    )
    print(
        "Boundary: test-only transaction prototype; "
        "no production adapter or multi-replica support is enabled."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

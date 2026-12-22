"""Optional PostgreSQL-authoritative tenant persistence with commit-time fencing.

This adapter is an opt-in foundation. It does not replace the embedded SQLite
stores or enable multi-replica serving until the remaining recovery and outbox
gates are qualified.
"""
from __future__ import annotations

import hashlib
import importlib
import json
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from importlib.resources import files
from typing import Any, cast
from uuid import UUID, uuid4

ConnectionFactory = Callable[[], Any]
_STREAM_TABLES = {
    "evidence": ("d2d_evidence_records", "evidence_id"),
    "decision_trace": ("d2d_decision_trace_records", "trace_id"),
    "query_history": ("d2d_query_history_records", "evidence_id"),
}
_JOURNAL_STREAMS = {
    "evidence": ("d2d_evidence_records", "evidence_id"),
    "decision_trace": ("d2d_decision_trace_records", "trace_id"),
}
GENESIS = "0" * 64


def canonical_payload(payload: Mapping[str, Any]) -> tuple[str, str]:
    """Return deterministic JSON and its SHA-256 digest for persisted payloads."""
    return _canonical_payload(payload)


def _entry_digest(
    stream: str,
    sequence: int,
    record_id: str,
    record_sha256: str,
    previous_sha256: str,
) -> str:
    payload = {
        "schema_version": 1,
        "sequence": sequence,
        "evidence_id" if stream == "evidence" else "trace_id": record_id,
        "record_sha256": record_sha256,
        "previous_sha256": previous_sha256,
    }
    return _canonical_payload(payload)[1]


def journal_entry_digest(
    stream: str,
    sequence: int,
    record_id: str,
    record_sha256: str,
    previous_sha256: str,
) -> str:
    """Return the public SHA-256 chain digest for one persisted journal entry."""
    return _entry_digest(
        stream, sequence, record_id, record_sha256, previous_sha256
    )


@dataclass(frozen=True, slots=True)
class FencingToken:
    """Server-issued authority token; callers must never construct one from client input."""

    tenant_id: str
    authority_epoch: UUID
    generation: int
    owner_id: UUID
    token_version: int = 1

    def __post_init__(self) -> None:
        if not self.tenant_id.strip():
            raise ValueError("tenant_id must not be empty")
        if self.generation < 1:
            raise ValueError("generation must be positive")
        if self.token_version != 1:
            raise ValueError("unsupported fencing token version")


class StaleOwnerError(RuntimeError):
    """Raised when a token no longer owns the tenant at the database commit boundary."""


class ArtifactHeadConflictError(RuntimeError):
    """Raised when an artifact intent cannot reserve the expected authoritative head."""


@dataclass(frozen=True, slots=True)
class PostgresArtifactOutboxIntent:
    event_id: str
    tenant_id: str
    authority_epoch: UUID
    generation: int
    owner_id: UUID
    expected_prior_head: str
    artifact_sha256: str
    artifact_key: str
    status: str
    attempt_count: int
    last_error_code: str | None


@dataclass(frozen=True, slots=True)
class PostgresArchiveHead:
    tenant_id: str
    head_sha256: str
    head_event_id: str | None
    pending_event_id: str | None
    pending_artifact_sha256: str | None


@dataclass(frozen=True, slots=True)
class PostgresPairedRotationHead:
    tenant_id: str
    paired_head_sha256: str
    evidence_checkpoint: tuple[int, str]
    trace_checkpoint: tuple[int, str]
    last_rotation_id: str | None
    pending_rotation_id: str | None


@dataclass(frozen=True, slots=True)
class PostgresPairedRotationIntent:
    rotation_id: str
    tenant_id: str
    authority_epoch: UUID
    generation: int
    owner_id: UUID
    expected_prior_head_sha256: str
    evidence_prior_checkpoint: tuple[int, str]
    trace_prior_checkpoint: tuple[int, str]
    evidence_target_checkpoint: tuple[int, str]
    trace_target_checkpoint: tuple[int, str]
    evidence_artifact_sha256: str
    evidence_artifact_key: str
    trace_artifact_sha256: str
    trace_artifact_key: str
    pair_manifest_sha256: str
    status: str


_ARTIFACT_FAILURE_CODES = frozenset(
    {
        "artifact_missing",
        "artifact_key_missing",
        "artifact_digest_mismatch",
        "artifact_path_conflict",
        "artifact_io_error",
        "head_conflict",
    }
)


def _validate_artifact_identity(
    event_id: str, expected_prior_head: str, artifact_sha256: str, artifact_key: str
) -> None:
    if not event_id or len(event_id) > 128 or any(
        character not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-"
        for character in event_id
    ):
        raise ValueError("artifact event_id is invalid")
    if len(expected_prior_head) != 64 or any(
        character not in "0123456789abcdef" for character in expected_prior_head
    ):
        raise ValueError("expected_prior_head must be a lowercase SHA-256 digest")
    if len(artifact_sha256) != 64 or any(
        character not in "0123456789abcdef" for character in artifact_sha256
    ):
        raise ValueError("artifact_sha256 must be a lowercase SHA-256 digest")
    if (
        not artifact_key
        or len(artifact_key) > 512
        or artifact_key.startswith("/")
        or "\\" in artifact_key
        or "\x00" in artifact_key
        or any(part in {"", ".", ".."} for part in artifact_key.split("/"))
    ):
        raise ValueError("artifact_key must be a safe relative POSIX path")


def _canonical_payload(payload: Mapping[str, Any]) -> tuple[str, str]:
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
        default=str,
    )
    return encoded, hashlib.sha256(encoded.encode("utf-8")).hexdigest()


class PostgresFencedStore:
    """Transactional tenant storage guarded by a PostgreSQL row lock.

    The fence row is selected FOR UPDATE in the same transaction as each
    mutation and remains locked until commit. A lease check performed before
    this transaction is deliberately insufficient and is never used here.
    """

    def __init__(
        self,
        dsn: str,
        *,
        connection_factory: ConnectionFactory | None = None,
    ) -> None:
        if not dsn.strip() and connection_factory is None:
            raise ValueError("a PostgreSQL DSN is required")
        self._dsn = dsn
        self._connection_factory = connection_factory

    def _connect(self) -> Any:
        if self._connection_factory is not None:
            return self._connection_factory()
        try:
            driver = importlib.import_module("psycopg")
        except ImportError as exc:
            raise RuntimeError(
                "PostgreSQL storage requires psycopg; install 'psycopg[binary]>=3.2,<4'"
            ) from exc
        connect = cast(Callable[..., Any], driver.connect)
        return connect(self._dsn, connect_timeout=5)

    def apply_schema(self) -> None:
        """Apply the versioned schema in one PostgreSQL transaction."""
        schema = files("d2d.storage").joinpath("postgres_schema.sql").read_text(
            encoding="utf-8"
        )
        connection = self._connect()
        try:
            with connection.transaction(), connection.cursor() as cursor:
                cursor.execute(schema)
                cursor.execute("DROP TRIGGER IF EXISTS d2d_evidence_no_update_delete ON d2d_evidence_records")
                cursor.execute("DROP TRIGGER IF EXISTS d2d_trace_no_update_delete ON d2d_decision_trace_records")
                self._backfill_journal_integrity(cursor)
                cursor.execute(
                    "ALTER TABLE d2d_evidence_records ALTER COLUMN previous_sha256 SET NOT NULL"
                )
                cursor.execute(
                    "ALTER TABLE d2d_evidence_records ALTER COLUMN entry_sha256 SET NOT NULL"
                )
                cursor.execute(
                    "ALTER TABLE d2d_decision_trace_records ALTER COLUMN previous_sha256 SET NOT NULL"
                )
                cursor.execute(
                    "ALTER TABLE d2d_decision_trace_records ALTER COLUMN entry_sha256 SET NOT NULL"
                )
                cursor.execute(
                    """
                    CREATE TRIGGER d2d_evidence_no_update_delete
                    BEFORE UPDATE OR DELETE ON d2d_evidence_records
                    FOR EACH ROW EXECUTE FUNCTION d2d_reject_immutable_record_mutation()
                    """
                )
                cursor.execute(
                    """
                    CREATE TRIGGER d2d_trace_no_update_delete
                    BEFORE UPDATE OR DELETE ON d2d_decision_trace_records
                    FOR EACH ROW EXECUTE FUNCTION d2d_reject_immutable_record_mutation()
                    """
                )
                cursor.execute(
                    "SELECT version FROM d2d_schema_migrations ORDER BY version"
                )
                versions = [int(row[0]) for row in cursor.fetchall()]
                if versions != [1, 2, 3, 4, 5, 6]:
                    raise RuntimeError(
                        f"unsupported PostgreSQL storage schema versions: {versions}"
                    )
        finally:
            connection.close()

    def _backfill_journal_integrity(self, cursor: Any) -> None:
        """Upgrade v1 records to checkpoint-linked v2 hash chains without rewriting payloads."""
        cursor.execute("SELECT tenant_id FROM d2d_tenant_fence ORDER BY tenant_id")
        from d2d.core.contracts import DecisionTrace, Evidence
        from d2d.core.evidence_store import validate_evidence

        tenants = [str(row[0]) for row in cursor.fetchall()]
        for tenant_id in tenants:
            evidence_sequences: dict[str, int] = {}
            for stream, (table, id_column) in _JOURNAL_STREAMS.items():
                cursor.execute(
                    """
                    SELECT checkpoint_sequence, checkpoint_sha256
                    FROM d2d_journal_checkpoints
                    WHERE tenant_id = %s AND stream_name = %s
                    """,
                    (tenant_id, stream),
                )
                checkpoint = cursor.fetchone()
                if checkpoint is None:
                    checkpoint_sequence, checkpoint_hash = 0, GENESIS
                    cursor.execute(
                        """
                        INSERT INTO d2d_journal_checkpoints (
                            tenant_id, stream_name, checkpoint_sequence, checkpoint_sha256
                        ) VALUES (%s, %s, 0, %s)
                        """,
                        (tenant_id, stream, GENESIS),
                    )
                else:
                    checkpoint_sequence, checkpoint_hash = int(checkpoint[0]), str(checkpoint[1])
                cursor.execute(
                    f"""
                    SELECT sequence, {id_column}, payload, record_sha256,
                           previous_sha256, entry_sha256
                    FROM {table}
                    WHERE tenant_id = %s ORDER BY sequence
                    """,
                    (tenant_id,),
                )
                rows = cursor.fetchall()
                if rows and checkpoint_sequence > int(rows[-1][0]):
                    raise RuntimeError(
                        f"{stream} checkpoint is ahead of stored records for tenant {tenant_id}"
                    )
                verify_retained_prefix = bool(
                    rows and int(rows[0][0]) == 1 and checkpoint_sequence > 0
                )
                expected_sequence = 1 if verify_retained_prefix else checkpoint_sequence + 1
                previous_hash = GENESIS if verify_retained_prefix else checkpoint_hash
                for row in rows:
                    sequence = int(row[0])
                    record_id = str(row[1])
                    payload_value = row[2]
                    if isinstance(payload_value, dict):
                        payload = cast(dict[str, Any], payload_value)
                    else:
                        decoded = json.loads(cast(str, payload_value))
                        if not isinstance(decoded, dict):
                            raise RuntimeError("stored PostgreSQL record payload is not an object")
                        payload = cast(dict[str, Any], decoded)
                    record_hash = str(row[3])
                    if sequence != expected_sequence:
                        raise RuntimeError(
                            f"{stream} journal has a sequence gap for tenant {tenant_id}"
                        )
                    if _canonical_payload(payload)[1] != record_hash:
                        raise RuntimeError(
                            f"{stream} journal record digest mismatch for tenant {tenant_id}"
                        )
                    if stream == "evidence":
                        evidence = Evidence.model_validate(payload)
                        validate_evidence(evidence)
                        if evidence.evidence_id != record_id:
                            raise RuntimeError("Evidence ID mismatch during schema migration")
                        evidence_sequences[record_id] = sequence
                    else:
                        trace = DecisionTrace.model_validate(payload)
                        trace_digest = _canonical_payload(
                            trace.model_dump(mode="json", exclude={"trace_sha256"})
                        )[1]
                        if trace.trace_id != record_id or trace.trace_sha256 != trace_digest:
                            raise RuntimeError("DecisionTrace integrity mismatch during schema migration")
                    expected_entry = _entry_digest(
                        stream, sequence, record_id, record_hash, previous_hash
                    )
                    stored_previous, stored_entry = row[4], row[5]
                    if stored_previous is None and stored_entry is None:
                        cursor.execute(
                            f"""
                            UPDATE {table}
                            SET previous_sha256 = %s, entry_sha256 = %s
                            WHERE tenant_id = %s AND sequence = %s
                            """,
                            (previous_hash, expected_entry, tenant_id, sequence),
                        )
                    elif (
                        stored_previous != previous_hash
                        or stored_entry != expected_entry
                    ):
                        raise RuntimeError(
                            f"{stream} journal hash chain mismatch for tenant {tenant_id}"
                        )
                    previous_hash = expected_entry
                    if (
                        verify_retained_prefix
                        and sequence == checkpoint_sequence
                        and expected_entry != checkpoint_hash
                    ):
                        raise RuntimeError(
                            f"{stream} checkpoint does not match retained prefix for tenant {tenant_id}"
                        )
                    expected_sequence += 1
                last_sequence = expected_sequence - 1
                cursor.execute(
                    """
                    INSERT INTO d2d_tenant_storage_counters (
                        tenant_id, stream_name, next_sequence
                    ) VALUES (%s, %s, %s)
                    ON CONFLICT (tenant_id, stream_name)
                    DO UPDATE SET next_sequence = EXCLUDED.next_sequence
                    """,
                    (tenant_id, stream, last_sequence),
                )
            cursor.execute(
                """
                INSERT INTO d2d_tenant_storage_counters (
                    tenant_id, stream_name, next_sequence
                ) VALUES (%s, 'query_history', 0)
                ON CONFLICT (tenant_id, stream_name) DO NOTHING
                """,
                (tenant_id,),
            )
            cursor.execute(
                """
                SELECT sequence, evidence_id, payload, record_sha256
                FROM d2d_query_history_records
                WHERE tenant_id = %s ORDER BY sequence
                """,
                (tenant_id,),
            )
            history_rows = cursor.fetchall()
            history_max = 0
            for history_row in history_rows:
                history_sequence = int(history_row[0])
                evidence_id = str(history_row[1])
                history_payload_value = history_row[2]
                if isinstance(history_payload_value, dict):
                    history_payload = cast(dict[str, Any], history_payload_value)
                else:
                    history_decoded = json.loads(cast(str, history_payload_value))
                    if not isinstance(history_decoded, dict):
                        raise RuntimeError("stored Query History payload is not an object")
                    history_payload = cast(dict[str, Any], history_decoded)
                _validate_query_history_payload(evidence_id, history_payload)
                if _canonical_payload(history_payload)[1] != str(history_row[3]):
                    raise RuntimeError("Query History record digest mismatch during schema migration")
                if evidence_sequences.get(evidence_id) != history_payload["evidence_sequence"]:
                    raise RuntimeError("Query History references missing Evidence during schema migration")
                history_max = max(history_max, history_sequence)
            cursor.execute(
                """
                UPDATE d2d_tenant_storage_counters
                SET next_sequence = GREATEST(next_sequence, %s)
                WHERE tenant_id = %s AND stream_name = 'query_history'
                """,
                (history_max, tenant_id),
            )

    def _initialize_tenant_stream_metadata(
        self, cursor: Any, tenant_id: str
    ) -> None:
        for stream in _STREAM_TABLES:
            cursor.execute(
                """
                INSERT INTO d2d_tenant_storage_counters (
                    tenant_id, stream_name, next_sequence
                ) VALUES (%s, %s, 0)
                ON CONFLICT (tenant_id, stream_name) DO NOTHING
                """,
                (tenant_id, stream),
            )
        for stream in _JOURNAL_STREAMS:
            cursor.execute(
                """
                INSERT INTO d2d_journal_checkpoints (
                    tenant_id, stream_name, checkpoint_sequence, checkpoint_sha256
                ) VALUES (%s, %s, 0, %s)
                ON CONFLICT (tenant_id, stream_name) DO NOTHING
                """,
                (tenant_id, stream, GENESIS),
            )
        cursor.execute(
            """
            INSERT INTO d2d_paired_rotation_heads (tenant_id)
            VALUES (%s)
            ON CONFLICT (tenant_id) DO NOTHING
            """,
            (tenant_id,),
        )

    def initialize_tenant(
        self,
        *,
        tenant_id: str,
        authority_epoch: UUID,
        owner_id: UUID,
        lease_seconds: int = 30,
    ) -> FencingToken:
        """Create a tenant's initial authority exactly once; never reset an existing fence."""
        _validate_lease(lease_seconds)
        if not tenant_id.strip():
            raise ValueError("tenant_id must not be empty")
        connection = self._connect()
        try:
            with connection.transaction(), connection.cursor() as cursor:
                cursor.execute(
                    """
                    INSERT INTO d2d_tenant_fence (
                        tenant_id, token_version, authority_epoch, generation,
                        owner_id, lease_expires_at
                    )
                    VALUES (%s, 1, %s, 1, %s,
                            clock_timestamp() + (%s * INTERVAL '1 second'))
                    RETURNING tenant_id, authority_epoch, generation, owner_id
                    """,
                    (tenant_id, authority_epoch, owner_id, lease_seconds),
                )
                row = cursor.fetchone()
                if row is None:
                    raise RuntimeError("tenant authority initialization returned no row")
                self._initialize_tenant_stream_metadata(cursor, tenant_id)
                cursor.execute(
                    "INSERT INTO d2d_archive_heads (tenant_id) VALUES (%s) ON CONFLICT (tenant_id) DO NOTHING",
                    (tenant_id,),
                )
            return FencingToken(str(row[0]), row[1], int(row[2]), row[3])
        finally:
            connection.close()

    def initialize_or_acquire_fence(
        self,
        *,
        tenant_id: str,
        owner_id: UUID,
        authority_epoch: UUID,
        lease_seconds: int = 30,
    ) -> FencingToken:
        """Create first authority or acquire an expired lease without resetting its epoch."""
        _validate_lease(lease_seconds)
        if not tenant_id.strip():
            raise ValueError("tenant_id must not be empty")
        connection = self._connect()
        try:
            with connection.transaction(), connection.cursor() as cursor:
                cursor.execute(
                    """
                    INSERT INTO d2d_tenant_fence (
                        tenant_id, token_version, authority_epoch, generation,
                        owner_id, lease_expires_at
                    )
                    VALUES (%s, 1, %s, 1, %s,
                            clock_timestamp() + (%s * INTERVAL '1 second'))
                    ON CONFLICT (tenant_id) DO NOTHING
                    RETURNING tenant_id, authority_epoch, generation, owner_id
                    """,
                    (tenant_id, authority_epoch, owner_id, lease_seconds),
                )
                row = cursor.fetchone()
                if row is not None:
                    self._initialize_tenant_stream_metadata(cursor, tenant_id)
                cursor.execute(
                    "INSERT INTO d2d_archive_heads (tenant_id) VALUES (%s) ON CONFLICT (tenant_id) DO NOTHING",
                    (tenant_id,),
                )
            if row is not None:
                return FencingToken(str(row[0]), row[1], int(row[2]), row[3])
        finally:
            connection.close()
        return self.acquire_fence(
            tenant_id=tenant_id,
            owner_id=owner_id,
            lease_seconds=lease_seconds,
        )

    def acquire_fence(
        self,
        *,
        tenant_id: str,
        owner_id: UUID,
        lease_seconds: int = 30,
    ) -> FencingToken:
        """Acquire an expired tenant lease and monotonically advance its generation."""
        _validate_lease(lease_seconds)
        connection = self._connect()
        try:
            with connection.transaction(), connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT authority_epoch, generation
                    FROM d2d_tenant_fence
                    WHERE tenant_id = %s
                    FOR UPDATE
                    """,
                    (tenant_id,),
                )
                row = cursor.fetchone()
                if row is None:
                    raise KeyError(f"tenant authority is not initialized: {tenant_id}")
                cursor.execute(
                    """
                    SELECT lease_expires_at <= clock_timestamp()
                    FROM d2d_tenant_fence WHERE tenant_id = %s
                    """,
                    (tenant_id,),
                )
                expired = cursor.fetchone()
                if expired is None or not bool(expired[0]):
                    raise StaleOwnerError("tenant lease is still active")
                cursor.execute(
                    """
                    UPDATE d2d_tenant_fence
                    SET generation = generation + 1,
                        owner_id = %s,
                        lease_expires_at = clock_timestamp() + (%s * INTERVAL '1 second'),
                        updated_at = clock_timestamp()
                    WHERE tenant_id = %s
                    RETURNING tenant_id, authority_epoch, generation, owner_id
                    """,
                    (owner_id, lease_seconds, tenant_id),
                )
                updated = cursor.fetchone()
                if updated is None:
                    raise RuntimeError("fence acquisition did not update the tenant")
            return FencingToken(str(updated[0]), updated[1], int(updated[2]), updated[3])
        finally:
            connection.close()

    def renew_fence(self, token: FencingToken, *, lease_seconds: int = 30) -> FencingToken:
        """Renew only the exact current owner while its lease is still live."""
        _validate_lease(lease_seconds)
        with self.fenced_transaction(token) as cursor:
            cursor.execute(
                """
                UPDATE d2d_tenant_fence
                SET lease_expires_at = clock_timestamp() + (%s * INTERVAL '1 second'),
                    updated_at = clock_timestamp()
                WHERE tenant_id = %s
                RETURNING tenant_id, authority_epoch, generation, owner_id
                """,
                (lease_seconds, token.tenant_id),
            )
            row = cursor.fetchone()
            if row is None:
                raise StaleOwnerError("tenant fence disappeared during renewal")
        return FencingToken(str(row[0]), row[1], int(row[2]), row[3])

    def build_recovery_manifest(
        self, token: FencingToken, *, snapshot_sha256: str
    ) -> dict[str, Any]:
        """Build the canonical restore manifest for a fenced PostgreSQL snapshot."""
        archive_head = self.get_archive_head(token)
        pending_intents = self.list_artifact_outbox(token, pending_only=True)
        if (
            pending_intents
            or archive_head.pending_event_id is not None
            or archive_head.pending_artifact_sha256 is not None
        ):
            raise RuntimeError(
                "cannot build a recovery manifest while artifact publication is pending"
            )
        checkpoints: dict[str, dict[str, Any]] = {}
        for stream in _JOURNAL_STREAMS:
            sequence, checkpoint_sha256 = self.read_journal_checkpoint(
                token, stream
            )
            checkpoints[stream] = {
                "sequence": sequence,
                "sha256": checkpoint_sha256,
            }
        manifest: dict[str, Any] = {
            "schema_version": 4,
            "tenant_id": token.tenant_id,
            "authority_epoch": str(token.authority_epoch),
            "generation": token.generation,
            "snapshot_sha256": snapshot_sha256,
            "journal_checkpoints": checkpoints,
            "archive_head": {
                "sha256": archive_head.head_sha256,
                "event_id": archive_head.head_event_id,
            },
        }
        _validate_recovery_manifest(manifest, token, snapshot_sha256)
        return manifest

    def rotate_authority_epoch(
        self,
        token: FencingToken,
        *,
        recovery_id: UUID,
        manifest: Mapping[str, Any],
        verified_snapshot_sha256: str,
        lease_seconds: int = 30,
    ) -> FencingToken:
        """Atomically record a verified restore and rotate the tenant authority epoch.

        The caller must stop tenant writers, restore the PostgreSQL snapshot and
        immutable artifacts, and independently hash the exact backup before
        calling this method. The method verifies that the restored database
        state matches the manifest, then records the recovery and rotates the
        fence in the same transaction. It never restores or decrements the
        live fence as part of the backup payload.
        """
        _validate_lease(lease_seconds)
        manifest_sha256 = _validate_recovery_manifest(
            manifest, token, verified_snapshot_sha256
        )

        def existing_recovery() -> FencingToken | None:
            connection = self._connect()
            expired = False
            try:
                with connection.transaction(), connection.cursor() as cursor:
                    cursor.execute(
                        """
                        SELECT tenant_id, manifest_sha256, snapshot_sha256,
                               target_epoch, target_generation, target_owner_id
                        FROM d2d_recovery_operations
                        WHERE recovery_id = %s
                        """,
                        (recovery_id,),
                    )
                    record = cursor.fetchone()
                    if record is None:
                        return None
                    if (
                        str(record[0]) != token.tenant_id
                        or str(record[1]) != manifest_sha256
                        or str(record[2]) != verified_snapshot_sha256
                    ):
                        raise ValueError("recovery_id was already used for a different snapshot")
                    cursor.execute(
                        """
                        SELECT authority_epoch, generation, owner_id,
                               lease_expires_at > clock_timestamp()
                        FROM d2d_tenant_fence
                        WHERE tenant_id = %s
                        FOR UPDATE
                        """,
                        (token.tenant_id,),
                    )
                    current = cursor.fetchone()
                    if current is None or current[0] != record[3]:
                        raise StaleOwnerError("recovery authority has since advanced")
                    if int(current[1]) >= int(record[4]) and bool(current[3]):
                        return FencingToken(
                            token.tenant_id, current[0], int(current[1]), current[2]
                        )
                    expired = not bool(current[3])
            finally:
                connection.close()
            if expired:
                return self.acquire_fence(
                    tenant_id=token.tenant_id,
                    owner_id=uuid4(),
                    lease_seconds=lease_seconds,
                )
            raise StaleOwnerError("recovery completed but another owner holds the live lease")

        already_completed = existing_recovery()
        if already_completed is not None:
            return already_completed

        target_epoch = uuid4()
        target_owner = uuid4()
        try:
            with self.fenced_transaction(token) as cursor:
                cursor.execute(
                    "SELECT version FROM d2d_schema_migrations ORDER BY version"
                )
                versions = [int(row[0]) for row in cursor.fetchall()]
                if versions != [1, 2, 3, 4, 5, 6]:
                    raise RuntimeError("recovery requires the current PostgreSQL schema")

                cursor.execute(
                    """
                    SELECT stream_name, checkpoint_sequence, checkpoint_sha256
                    FROM d2d_journal_checkpoints
                    WHERE tenant_id = %s
                    ORDER BY stream_name
                    """,
                    (token.tenant_id,),
                )
                checkpoints = {
                    str(row[0]): {"sequence": int(row[1]), "sha256": str(row[2])}
                    for row in cursor.fetchall()
                }
                if checkpoints != manifest["journal_checkpoints"]:
                    raise ValueError("restored journal checkpoints do not match the recovery manifest")

                cursor.execute(
                    """
                    SELECT head_sha256, head_event_id
                    FROM d2d_archive_heads
                    WHERE tenant_id = %s
                    """,
                    (token.tenant_id,),
                )
                archive_head = cursor.fetchone()
                if archive_head is None:
                    raise ValueError("restored archive head is missing")
                actual_head = {
                    "sha256": str(archive_head[0]),
                    "event_id": None if archive_head[1] is None else str(archive_head[1]),
                }
                if actual_head != manifest["archive_head"]:
                    raise ValueError("restored archive head does not match the recovery manifest")
                if actual_head["event_id"] is not None:
                    cursor.execute(
                        """
                        SELECT artifact_sha256, status
                        FROM d2d_artifact_outbox
                        WHERE tenant_id = %s AND event_id = %s
                        """,
                        (token.tenant_id, actual_head["event_id"]),
                    )
                    published = cursor.fetchone()
                    if (
                        published is None
                        or str(published[0]) != actual_head["sha256"]
                        or str(published[1]) != "published"
                    ):
                        raise ValueError("restored archive head has no matching published artifact intent")

                cursor.execute(
                    """
                    INSERT INTO d2d_recovery_operations (
                        recovery_id, tenant_id, manifest_sha256, snapshot_sha256,
                        manifest, prior_epoch, target_epoch, prior_generation,
                        target_generation, target_owner_id
                    ) VALUES (%s, %s, %s, %s, %s::jsonb, %s, %s, %s, %s, %s)
                    """,
                    (
                        recovery_id,
                        token.tenant_id,
                        manifest_sha256,
                        verified_snapshot_sha256,
                        json.dumps(dict(manifest), ensure_ascii=False, sort_keys=True),
                        token.authority_epoch,
                        target_epoch,
                        token.generation,
                        token.generation + 1,
                        target_owner,
                    ),
                )
                cursor.execute(
                    """
                    UPDATE d2d_artifact_outbox
                    SET status = 'superseded',
                        last_error_code = 'authority_epoch_changed',
                        updated_at = clock_timestamp()
                    WHERE tenant_id = %s AND status = 'pending'
                    """,
                    (token.tenant_id,),
                )
                cursor.execute(
                    """
                    UPDATE d2d_archive_heads
                    SET pending_event_id = NULL,
                        pending_artifact_sha256 = NULL,
                        updated_at = clock_timestamp()
                    WHERE tenant_id = %s
                    """,
                    (token.tenant_id,),
                )
                cursor.execute(
                    """
                    UPDATE d2d_tenant_fence
                    SET authority_epoch = %s,
                        generation = generation + 1,
                        owner_id = %s,
                        lease_expires_at = clock_timestamp() + (%s * INTERVAL '1 second'),
                        updated_at = clock_timestamp()
                    WHERE tenant_id = %s
                    RETURNING authority_epoch, generation, owner_id
                    """,
                    (target_epoch, target_owner, lease_seconds, token.tenant_id),
                )
                updated = cursor.fetchone()
                if updated is None:
                    raise RuntimeError("recovery authority transition did not update the tenant")
            return FencingToken(token.tenant_id, updated[0], int(updated[1]), updated[2])
        except StaleOwnerError:
            repeated = existing_recovery()
            if repeated is not None:
                return repeated
            raise

    @contextmanager
    def fenced_transaction(self, token: FencingToken) -> Generator[Any]:
        """Yield a cursor while the exact tenant fence row remains locked through commit."""
        connection = self._connect()
        try:
            with connection.transaction(), connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT token_version, authority_epoch, generation, owner_id
                    FROM d2d_tenant_fence
                    WHERE tenant_id = %s
                    FOR UPDATE
                    """,
                    (token.tenant_id,),
                )
                row = cursor.fetchone()
                expected = (
                    token.token_version,
                    token.authority_epoch,
                    token.generation,
                    token.owner_id,
                )
                cursor.execute(
                    """
                    SELECT lease_expires_at > clock_timestamp()
                    FROM d2d_tenant_fence WHERE tenant_id = %s
                    """,
                    (token.tenant_id,),
                )
                lease_row = cursor.fetchone()
                if (
                    row is None
                    or tuple(row) != expected
                    or lease_row is None
                    or not bool(lease_row[0])
                ):
                    raise StaleOwnerError(
                        "tenant owner token is stale, expired, or belongs to another authority epoch"
                    )
                yield cursor
        finally:
            connection.close()

    def append_evidence(
        self, token: FencingToken, evidence_id: str, payload: Mapping[str, Any]
    ) -> int:
        return self._append(token, "evidence", evidence_id, payload)

    def append_decision_trace(
        self, token: FencingToken, trace_id: str, payload: Mapping[str, Any]
    ) -> int:
        return self._append(token, "decision_trace", trace_id, payload)

    def append_query_history(
        self,
        token: FencingToken,
        evidence_id: str,
        payload: Mapping[str, Any],
        *,
        max_records: int | None = None,
    ) -> int:
        if max_records is not None and max_records < 1:
            raise ValueError("max_records must be positive when configured")
        _validate_query_history_payload(evidence_id, payload)
        return self._append(
            token, "query_history", evidence_id, payload, max_records=max_records
        )

    def get_migration_manifest(
        self, token: FencingToken
    ) -> dict[str, Any] | None:
        """Return the sole verified SQLite import manifest for this fenced tenant."""
        with self.fenced_transaction(token) as cursor:
            cursor.execute(
                """
                SELECT source_sha256, manifest
                FROM d2d_migration_manifests
                WHERE tenant_id = %s
                ORDER BY source_sha256
                """,
                (token.tenant_id,),
            )
            rows = cursor.fetchall()
        if not rows:
            return None
        if len(rows) != 1:
            raise RuntimeError("PostgreSQL tenant has multiple SQLite migration manifests")
        source_sha256, raw_manifest = rows[0]
        if isinstance(raw_manifest, dict):
            manifest = cast(dict[str, Any], raw_manifest)
        else:
            decoded_manifest = json.loads(cast(str, raw_manifest))
            if not isinstance(decoded_manifest, dict):
                raise RuntimeError("PostgreSQL SQLite migration manifest is not an object")
            manifest = cast(dict[str, Any], decoded_manifest)
        if manifest.get("source_sha256") != source_sha256:
            raise RuntimeError("PostgreSQL SQLite migration manifest identity is invalid")
        return manifest

    def get_archive_head(self, token: FencingToken) -> PostgresArchiveHead:
        """Read the published and pending artifact heads under the current tenant fence."""
        with self.fenced_transaction(token) as cursor:
            cursor.execute(
                """
                SELECT tenant_id, head_sha256, head_event_id,
                       pending_event_id, pending_artifact_sha256
                FROM d2d_archive_heads
                WHERE tenant_id = %s
                """,
                (token.tenant_id,),
            )
            row = cursor.fetchone()
        if row is None:
            raise RuntimeError("PostgreSQL tenant archive head is not initialized")
        return PostgresArchiveHead(
            tenant_id=str(row[0]),
            head_sha256=str(row[1]),
            head_event_id=None if row[2] is None else str(row[2]),
            pending_event_id=None if row[3] is None else str(row[3]),
            pending_artifact_sha256=None if row[4] is None else str(row[4]),
        )

    def stage_artifact_intent(
        self,
        token: FencingToken,
        *,
        event_id: str,
        expected_prior_head: str,
        artifact_sha256: str,
        artifact_key: str,
    ) -> bool:
        """Atomically persist an outbox intent and reserve the next archive-head transition."""
        _validate_artifact_identity(
            event_id, expected_prior_head, artifact_sha256, artifact_key
        )
        with self.fenced_transaction(token) as cursor:
            cursor.execute(
                """
                SELECT tenant_id, authority_epoch, generation, owner_id,
                       expected_prior_head, artifact_sha256, artifact_key, status
                FROM d2d_artifact_outbox
                WHERE event_id = %s
                FOR UPDATE
                """,
                (event_id,),
            )
            existing = cursor.fetchone()
            if existing is not None:
                same_identity = (
                    str(existing[0]) == token.tenant_id
                    and existing[1] == token.authority_epoch
                    and str(existing[4]) == expected_prior_head
                    and str(existing[5]) == artifact_sha256
                    and str(existing[6]) == artifact_key
                )
                if same_identity and str(existing[7]) in {"pending", "published"}:
                    return False
                raise ValueError("artifact event_id is already bound to different or terminal content")

            cursor.execute(
                """
                SELECT event_id, artifact_sha256
                FROM d2d_artifact_outbox
                WHERE tenant_id = %s AND artifact_key = %s
                  AND status IN ('pending', 'published')
                LIMIT 1
                """,
                (token.tenant_id, artifact_key),
            )
            path_owner = cursor.fetchone()
            if path_owner is not None:
                raise ValueError("artifact_key is already bound to another outbox event")

            cursor.execute(
                """
                SELECT head_sha256, pending_event_id
                FROM d2d_archive_heads
                WHERE tenant_id = %s
                FOR UPDATE
                """,
                (token.tenant_id,),
            )
            head = cursor.fetchone()
            if head is None:
                raise RuntimeError("PostgreSQL tenant archive head is not initialized")
            if head[1] is not None:
                raise ArtifactHeadConflictError("another artifact head transition is pending")
            if str(head[0]) != expected_prior_head:
                raise ArtifactHeadConflictError("expected prior artifact head does not match")

            cursor.execute(
                """
                INSERT INTO d2d_artifact_outbox (
                    event_id, tenant_id, authority_epoch, generation, owner_id,
                    expected_prior_head, artifact_sha256, artifact_key, status
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'pending')
                """,
                (
                    event_id,
                    token.tenant_id,
                    token.authority_epoch,
                    token.generation,
                    token.owner_id,
                    expected_prior_head,
                    artifact_sha256,
                    artifact_key,
                ),
            )
            cursor.execute(
                """
                UPDATE d2d_archive_heads
                SET pending_event_id = %s,
                    pending_artifact_sha256 = %s,
                    updated_at = clock_timestamp()
                WHERE tenant_id = %s AND head_sha256 = %s
                  AND pending_event_id IS NULL
                """,
                (event_id, artifact_sha256, token.tenant_id, expected_prior_head),
            )
            if cursor.rowcount != 1:
                raise ArtifactHeadConflictError("artifact head reservation lost its compare-and-swap")
        return True

    def list_artifact_outbox(
        self, token: FencingToken, *, pending_only: bool = False
    ) -> tuple[PostgresArtifactOutboxIntent, ...]:
        """List this tenant's durable outbox records under the current fence."""
        with self.fenced_transaction(token) as cursor:
            query = """
                SELECT event_id, tenant_id, authority_epoch, generation, owner_id,
                       expected_prior_head, artifact_sha256, artifact_key, status,
                       attempt_count, last_error_code
                FROM d2d_artifact_outbox
                WHERE tenant_id = %s
            """
            if pending_only:
                query += " AND status = 'pending'"
            query += " ORDER BY created_at, event_id"
            cursor.execute(query, (token.tenant_id,))
            rows = cursor.fetchall()
        return tuple(
            PostgresArtifactOutboxIntent(
                event_id=str(row[0]),
                tenant_id=str(row[1]),
                authority_epoch=row[2],
                generation=int(row[3]),
                owner_id=row[4],
                expected_prior_head=str(row[5]),
                artifact_sha256=str(row[6]),
                artifact_key=str(row[7]),
                status=str(row[8]),
                attempt_count=int(row[9]),
                last_error_code=None if row[10] is None else str(row[10]),
            )
            for row in rows
        )

    def record_artifact_attempt(
        self, token: FencingToken, *, event_id: str, error_code: str
    ) -> bool:
        """Record a retryable publication error without discarding its durable intent."""
        if error_code not in _ARTIFACT_FAILURE_CODES:
            raise ValueError("unsupported artifact outbox error code")
        with self.fenced_transaction(token) as cursor:
            cursor.execute(
                """
                UPDATE d2d_artifact_outbox
                SET attempt_count = attempt_count + 1,
                    last_error_code = %s,
                    updated_at = clock_timestamp()
                WHERE tenant_id = %s AND event_id = %s AND status = 'pending'
                """,
                (error_code, token.tenant_id, event_id),
            )
            return cursor.rowcount == 1

    def fail_artifact_intent(
        self, token: FencingToken, *, event_id: str, error_code: str
    ) -> bool:
        """Fail a permanently unavailable artifact while preserving the previous published head."""
        if error_code not in _ARTIFACT_FAILURE_CODES:
            raise ValueError("unsupported artifact outbox error code")
        with self.fenced_transaction(token) as cursor:
            cursor.execute(
                """
                SELECT artifact_sha256, status
                FROM d2d_artifact_outbox
                WHERE tenant_id = %s AND event_id = %s
                FOR UPDATE
                """,
                (token.tenant_id, event_id),
            )
            event = cursor.fetchone()
            if event is None:
                raise KeyError("artifact outbox event does not exist")
            if str(event[1]) != "pending":
                return False
            cursor.execute(
                """
                SELECT pending_event_id
                FROM d2d_archive_heads
                WHERE tenant_id = %s
                FOR UPDATE
                """,
                (token.tenant_id,),
            )
            head = cursor.fetchone()
            if head is None:
                raise RuntimeError("PostgreSQL tenant archive head is not initialized")
            status = "failed" if head[0] == event_id else "superseded"
            recorded_error = error_code if status == "failed" else "head_conflict"
            cursor.execute(
                """
                UPDATE d2d_artifact_outbox
                SET status = %s, attempt_count = attempt_count + 1,
                    last_error_code = %s, updated_at = clock_timestamp()
                WHERE tenant_id = %s AND event_id = %s AND status = 'pending'
                """,
                (status, recorded_error, token.tenant_id, event_id),
            )
            if status == "failed":
                cursor.execute(
                    """
                    UPDATE d2d_archive_heads
                    SET pending_event_id = NULL,
                        pending_artifact_sha256 = NULL,
                        updated_at = clock_timestamp()
                    WHERE tenant_id = %s AND pending_event_id = %s
                    """,
                    (token.tenant_id, event_id),
                )
            return True

    def publish_artifact_head(self, token: FencingToken, *, event_id: str) -> bool:
        """Atomically advance the published archive head and acknowledge its outbox event."""
        with self.fenced_transaction(token) as cursor:
            cursor.execute(
                """
                SELECT authority_epoch, expected_prior_head, artifact_sha256, status
                FROM d2d_artifact_outbox
                WHERE tenant_id = %s AND event_id = %s
                FOR UPDATE
                """,
                (token.tenant_id, event_id),
            )
            event = cursor.fetchone()
            if event is None:
                raise KeyError("artifact outbox event does not exist")
            event_epoch = event[0]
            expected_prior_head, artifact_sha256, status = (
                str(event[1]),
                str(event[2]),
                str(event[3]),
            )
            cursor.execute(
                """
                SELECT head_sha256, head_event_id, pending_event_id,
                       pending_artifact_sha256
                FROM d2d_archive_heads
                WHERE tenant_id = %s
                FOR UPDATE
                """,
                (token.tenant_id,),
            )
            head = cursor.fetchone()
            if head is None:
                raise RuntimeError("PostgreSQL tenant archive head is not initialized")
            if status == "published":
                if str(head[0]) == artifact_sha256 and head[1] == event_id:
                    return False
                raise RuntimeError("published artifact outbox event disagrees with archive head")
            if status != "pending":
                return False
            if event_epoch != token.authority_epoch:
                cursor.execute(
                    """
                    UPDATE d2d_artifact_outbox
                    SET status = 'superseded', attempt_count = attempt_count + 1,
                        last_error_code = 'head_conflict',
                        updated_at = clock_timestamp()
                    WHERE tenant_id = %s AND event_id = %s AND status = 'pending'
                    """,
                    (token.tenant_id, event_id),
                )
                if head[2] == event_id:
                    cursor.execute(
                        """
                        UPDATE d2d_archive_heads
                        SET pending_event_id = NULL,
                            pending_artifact_sha256 = NULL,
                            updated_at = clock_timestamp()
                        WHERE tenant_id = %s AND pending_event_id = %s
                        """,
                        (token.tenant_id, event_id),
                    )
                return False
            if (
                str(head[0]) != expected_prior_head
                or head[2] != event_id
                or str(head[3]) != artifact_sha256
            ):
                cursor.execute(
                    """
                    UPDATE d2d_artifact_outbox
                    SET status = 'superseded', attempt_count = attempt_count + 1,
                        last_error_code = 'head_conflict',
                        updated_at = clock_timestamp()
                    WHERE tenant_id = %s AND event_id = %s AND status = 'pending'
                    """,
                    (token.tenant_id, event_id),
                )
                if head[2] == event_id:
                    cursor.execute(
                        """
                        UPDATE d2d_archive_heads
                        SET pending_event_id = NULL,
                            pending_artifact_sha256 = NULL,
                            updated_at = clock_timestamp()
                        WHERE tenant_id = %s AND pending_event_id = %s
                        """,
                        (token.tenant_id, event_id),
                    )
                return False

            cursor.execute(
                """
                UPDATE d2d_archive_heads
                SET head_sha256 = %s, head_event_id = %s,
                    pending_event_id = NULL, pending_artifact_sha256 = NULL,
                    updated_at = clock_timestamp()
                WHERE tenant_id = %s AND pending_event_id = %s
                """,
                (artifact_sha256, event_id, token.tenant_id, event_id),
            )
            if cursor.rowcount != 1:
                raise ArtifactHeadConflictError("artifact head changed before publication acknowledgement")
            cursor.execute(
                """
                UPDATE d2d_artifact_outbox
                SET status = 'published', published_at = clock_timestamp(),
                    attempt_count = attempt_count + 1, last_error_code = NULL,
                    updated_at = clock_timestamp()
                WHERE tenant_id = %s AND event_id = %s AND status = 'pending'
                """,
                (token.tenant_id, event_id),
            )
            if cursor.rowcount != 1:
                raise RuntimeError("artifact outbox acknowledgement lost its pending event")
        return True

    def import_journal_bundle(
        self,
        token: FencingToken,
        *,
        source_sha256: str,
        manifest: Mapping[str, Any],
        evidence_checkpoint: tuple[int, str],
        evidence_records: Sequence[
            tuple[int, str, Mapping[str, Any], str, str, str]
        ],
        trace_checkpoint: tuple[int, str],
        trace_records: Sequence[
            tuple[int, str, Mapping[str, Any], str, str, str]
        ],
        query_history_records: Sequence[
            tuple[int, str, Mapping[str, Any], str]
        ],
        query_history_next_sequence: int,
    ) -> bool:
        """Atomically import one verified paired-journal snapshot into an empty tenant."""
        if len(source_sha256) != 64 or any(ch not in "0123456789abcdef" for ch in source_sha256):
            raise ValueError("source_sha256 must be 64 lowercase hexadecimal characters")
        expected_tenant_digest = hashlib.sha256(token.tenant_id.encode("utf-8")).hexdigest()
        if (
            manifest.get("format_version") != 1
            or manifest.get("source_sha256") != source_sha256
            or manifest.get("tenant_id_sha256") != expected_tenant_digest
        ):
            raise ValueError("migration manifest identity does not match the fenced target")
        manifest_json, _ = _canonical_payload(manifest)
        with self.fenced_transaction(token) as cursor:
            cursor.execute(
                """
                SELECT manifest FROM d2d_migration_manifests
                WHERE tenant_id = %s AND source_sha256 = %s
                """,
                (token.tenant_id, source_sha256),
            )
            existing = cursor.fetchone()
            if existing is not None:
                existing_manifest = (
                    existing[0]
                    if isinstance(existing[0], dict)
                    else json.loads(cast(str, existing[0]))
                )
                if existing_manifest != dict(manifest):
                    raise ValueError("source digest already exists with a different migration manifest")
                return False

            for stream, (table, _) in _STREAM_TABLES.items():
                cursor.execute(
                    f"SELECT COUNT(*) FROM {table} WHERE tenant_id = %s",
                    (token.tenant_id,),
                )
                if int(cursor.fetchone()[0]) != 0:
                    raise ValueError("SQLite import requires an empty PostgreSQL tenant")
                cursor.execute(
                    """
                    SELECT next_sequence FROM d2d_tenant_storage_counters
                    WHERE tenant_id = %s AND stream_name = %s
                    """,
                    (token.tenant_id, stream),
                )
                counter = cursor.fetchone()
                if counter is None or int(counter[0]) != 0:
                    raise ValueError("SQLite import requires zeroed tenant sequence counters")

            checkpoints = {
                "evidence": evidence_checkpoint,
                "decision_trace": trace_checkpoint,
            }
            for stream, (checkpoint_sequence, checkpoint_hash) in checkpoints.items():
                if (
                    checkpoint_sequence < 0
                    or len(checkpoint_hash) != 64
                    or any(ch not in "0123456789abcdef" for ch in checkpoint_hash)
                ):
                    raise ValueError(f"invalid {stream} trusted checkpoint")
                cursor.execute(
                    """
                    UPDATE d2d_journal_checkpoints
                    SET checkpoint_sequence = %s, checkpoint_sha256 = %s,
                        updated_at = clock_timestamp()
                    WHERE tenant_id = %s AND stream_name = %s
                      AND checkpoint_sequence = 0 AND checkpoint_sha256 = %s
                    """,
                    (checkpoint_sequence, checkpoint_hash, token.tenant_id, stream, GENESIS),
                )
                if cursor.rowcount != 1:
                    raise ValueError(f"{stream} destination checkpoint is not at genesis")
                cursor.execute(
                    """
                    UPDATE d2d_tenant_storage_counters
                    SET next_sequence = %s
                    WHERE tenant_id = %s AND stream_name = %s
                    """,
                    (checkpoint_sequence, token.tenant_id, stream),
                )

            for stream, records, checkpoint in (
                ("evidence", evidence_records, evidence_checkpoint),
                ("decision_trace", trace_records, trace_checkpoint),
            ):
                table, id_column = _JOURNAL_STREAMS[stream]
                expected_sequence = checkpoint[0] + 1
                previous_hash = checkpoint[1]
                for sequence, record_id, payload_mapping, record_hash, previous, entry in records:
                    payload = dict(payload_mapping)
                    if sequence != expected_sequence:
                        raise ValueError(f"{stream} import sequence is not contiguous")
                    if _canonical_payload(payload)[1] != record_hash:
                        raise ValueError(f"{stream} import record digest mismatch")
                    if previous != previous_hash:
                        raise ValueError(f"{stream} import previous-hash mismatch")
                    expected_entry = _entry_digest(
                        stream, sequence, record_id, record_hash, previous_hash
                    )
                    if entry != expected_entry:
                        raise ValueError(f"{stream} import entry-hash mismatch")
                    encoded, _ = _canonical_payload(payload)
                    cursor.execute(
                        f"""
                        INSERT INTO {table} (
                            tenant_id, sequence, {id_column}, payload, record_sha256,
                            previous_sha256, entry_sha256
                        ) VALUES (%s, %s, %s, %s::jsonb, %s, %s, %s)
                        """,
                        (
                            token.tenant_id, sequence, record_id, encoded,
                            record_hash, previous, entry,
                        ),
                    )
                    cursor.execute(
                        """
                        UPDATE d2d_tenant_storage_counters
                        SET next_sequence = %s
                        WHERE tenant_id = %s AND stream_name = %s
                        """,
                        (sequence, token.tenant_id, stream),
                    )
                    expected_sequence += 1
                    previous_hash = entry

            evidence_sequences = {
                record_id: sequence
                for sequence, record_id, _, _, _, _ in evidence_records
            }
            if query_history_next_sequence < 0:
                raise ValueError("query history next sequence must not be negative")
            previous_history_sequence = 0
            for sequence, evidence_id, payload_mapping, record_hash in query_history_records:
                payload = dict(payload_mapping)
                if sequence <= previous_history_sequence:
                    raise ValueError("query history import sequence must be strictly increasing")
                _validate_query_history_payload(evidence_id, payload)
                if evidence_sequences.get(evidence_id) != payload["evidence_sequence"]:
                    raise ValueError("query history references an unknown Evidence record or sequence")
                if _canonical_payload(payload)[1] != record_hash:
                    raise ValueError("query history import record digest mismatch")
                encoded, _ = _canonical_payload(payload)
                cursor.execute(
                    """
                    INSERT INTO d2d_query_history_records (
                        tenant_id, sequence, evidence_id, payload, record_sha256
                    ) VALUES (%s, %s, %s, %s::jsonb, %s)
                    """,
                    (token.tenant_id, sequence, evidence_id, encoded, record_hash),
                )
                previous_history_sequence = sequence

            if query_history_next_sequence < previous_history_sequence:
                raise ValueError("query history next sequence is below an imported record")
            cursor.execute(
                """
                UPDATE d2d_tenant_storage_counters
                SET next_sequence = %s
                WHERE tenant_id = %s AND stream_name = 'query_history'
                """,
                (query_history_next_sequence, token.tenant_id),
            )
            cursor.execute(
                """
                INSERT INTO d2d_migration_manifests (tenant_id, source_sha256, manifest)
                VALUES (%s, %s, %s::jsonb)
                """,
                (token.tenant_id, source_sha256, manifest_json),
            )
        return True

    def get_record(
        self, token: FencingToken, stream: str, record_id: str
    ) -> tuple[int, dict[str, Any], str] | None:
        """Read one tenant-owned record only while its current fence remains valid."""
        if stream not in _STREAM_TABLES:
            raise ValueError(f"unsupported persistence stream: {stream}")
        table, id_column = _STREAM_TABLES[stream]
        with self.fenced_transaction(token) as cursor:
            cursor.execute(
                f"""
                SELECT sequence, payload, record_sha256
                FROM {table}
                WHERE tenant_id = %s AND {id_column} = %s
                """,
                (token.tenant_id, record_id),
            )
            row = cursor.fetchone()
        if row is None:
            return None
        payload_value = row[1]
        if isinstance(payload_value, dict):
            payload = cast(dict[str, Any], payload_value)
        else:
            decoded = json.loads(cast(str, payload_value))
            if not isinstance(decoded, dict):
                raise RuntimeError("stored PostgreSQL record payload is not an object")
            payload = cast(dict[str, Any], decoded)
        return int(row[0]), payload, str(row[2])

    def list_records(
        self,
        token: FencingToken,
        stream: str,
        *,
        limit: int | None = None,
        descending: bool = False,
    ) -> list[tuple[int, str, dict[str, Any], str]]:
        """Read a tenant's records in sequence order under its current fence."""
        if stream not in _STREAM_TABLES:
            raise ValueError(f"unsupported persistence stream: {stream}")
        if limit is not None and not 1 <= limit <= 1000:
            raise ValueError("record list limit must be between 1 and 1000")
        table, id_column = _STREAM_TABLES[stream]
        order = "DESC" if descending else "ASC"
        query = (
            f"SELECT sequence, {id_column}, payload, record_sha256 "
            f"FROM {table} WHERE tenant_id = %s ORDER BY sequence {order}"
        )
        parameters: tuple[Any, ...] = (token.tenant_id,)
        if limit is not None:
            query += " LIMIT %s"
            parameters += (limit,)
        with self.fenced_transaction(token) as cursor:
            cursor.execute(query, parameters)
            rows = cursor.fetchall()
        records: list[tuple[int, str, dict[str, Any], str]] = []
        for row in rows:
            payload_value = row[2]
            if isinstance(payload_value, dict):
                payload = cast(dict[str, Any], payload_value)
            else:
                decoded = json.loads(cast(str, payload_value))
                if not isinstance(decoded, dict):
                    raise RuntimeError("stored PostgreSQL record payload is not an object")
                payload = cast(dict[str, Any], decoded)
            records.append((int(row[0]), str(row[1]), payload, str(row[3])))
        return records

    def read_paired_journal_checkpoints(
        self, token: FencingToken
    ) -> dict[str, tuple[int, str]]:
        """Read both authoritative journal checkpoints under one fence-row lock.

        The pair is returned from one PostgreSQL transaction so callers cannot
        observe Evidence and DecisionTrace checkpoint values from different
        authority generations or interleave a cooperating tenant mutation.
        """
        with self.fenced_transaction(token) as cursor:
            cursor.execute(
                """
                SELECT stream_name, checkpoint_sequence, checkpoint_sha256
                FROM d2d_journal_checkpoints
                WHERE tenant_id = %s
                  AND stream_name IN ('evidence', 'decision_trace')
                ORDER BY stream_name
                """,
                (token.tenant_id,),
            )
            rows = cursor.fetchall()
        checkpoints = {
            str(row[0]): (int(row[1]), str(row[2])) for row in rows
        }
        if set(checkpoints) != {"evidence", "decision_trace"}:
            raise RuntimeError("both authoritative journal checkpoints are required")
        return checkpoints

    def read_paired_journal_snapshot(
        self, token: FencingToken
    ) -> dict[str, tuple[int, str, list[tuple[int, str, dict[str, Any], str, str, str]]]]:
        """Read both checkpoints and unarchived journal tails in one fenced transaction.

        The tenant fence row remains locked while both streams are read. A
        paired-rotation publisher therefore receives one coherent Evidence /
        DecisionTrace boundary instead of combining two independently timed
        snapshots.
        """
        raw_snapshots: dict[str, tuple[int, str, list[tuple[Any, ...]]]] = {}
        with self.fenced_transaction(token) as cursor:
            cursor.execute(
                """
                SELECT stream_name, checkpoint_sequence, checkpoint_sha256
                FROM d2d_journal_checkpoints
                WHERE tenant_id = %s
                  AND stream_name IN ('evidence', 'decision_trace')
                ORDER BY stream_name
                """,
                (token.tenant_id,),
            )
            checkpoints = {
                str(row[0]): (int(row[1]), str(row[2]))
                for row in cursor.fetchall()
            }
            if set(checkpoints) != {"evidence", "decision_trace"}:
                raise RuntimeError("both authoritative journal checkpoints are required")

            for stream in ("evidence", "decision_trace"):
                table, id_column = _JOURNAL_STREAMS[stream]
                checkpoint_sequence, checkpoint_sha256 = checkpoints[stream]
                cursor.execute(
                    f"""
                    SELECT sequence, {id_column}, payload, record_sha256,
                           previous_sha256, entry_sha256
                    FROM {table}
                    WHERE tenant_id = %s AND sequence > %s
                    ORDER BY sequence
                    """,
                    (token.tenant_id, checkpoint_sequence),
                )
                raw_snapshots[stream] = (
                    checkpoint_sequence,
                    checkpoint_sha256,
                    cursor.fetchall(),
                )

        snapshots: dict[
            str,
            tuple[int, str, list[tuple[int, str, dict[str, Any], str, str, str]]],
        ] = {}
        for stream, (checkpoint_sequence, checkpoint_sha256, rows) in raw_snapshots.items():
            records: list[tuple[int, str, dict[str, Any], str, str, str]] = []
            for row in rows:
                payload_value = row[2]
                if isinstance(payload_value, dict):
                    payload = cast(dict[str, Any], payload_value)
                else:
                    decoded = json.loads(cast(str, payload_value))
                    if not isinstance(decoded, dict):
                        raise RuntimeError(
                            "stored PostgreSQL record payload is not an object"
                        )
                    payload = cast(dict[str, Any], decoded)
                records.append(
                    (
                        int(row[0]),
                        str(row[1]),
                        payload,
                        str(row[3]),
                        str(row[4]),
                        str(row[5]),
                    )
                )
            snapshots[stream] = (
                checkpoint_sequence,
                checkpoint_sha256,
                records,
            )
        return snapshots

    def get_paired_rotation_head(
        self, token: FencingToken
    ) -> PostgresPairedRotationHead:
        """Read the last published paired-rotation checkpoint and pending reservation."""
        with self.fenced_transaction(token) as cursor:
            cursor.execute(
                """
                SELECT tenant_id, paired_head_sha256,
                       evidence_checkpoint_sequence, evidence_checkpoint_sha256,
                       trace_checkpoint_sequence, trace_checkpoint_sha256,
                       last_rotation_id, pending_rotation_id
                FROM d2d_paired_rotation_heads
                WHERE tenant_id = %s
                """,
                (token.tenant_id,),
            )
            row = cursor.fetchone()
        if row is None:
            raise RuntimeError("PostgreSQL paired-rotation head is not initialized")
        return PostgresPairedRotationHead(
            tenant_id=str(row[0]),
            paired_head_sha256=str(row[1]),
            evidence_checkpoint=(int(row[2]), str(row[3])),
            trace_checkpoint=(int(row[4]), str(row[5])),
            last_rotation_id=None if row[6] is None else str(row[6]),
            pending_rotation_id=None if row[7] is None else str(row[7]),
        )

    def list_pending_paired_rotation_intents(
        self, token: FencingToken
    ) -> list[PostgresPairedRotationIntent]:
        """List durable pending pair intents under the current tenant fence."""
        with self.fenced_transaction(token) as cursor:
            cursor.execute(
                """
                SELECT rotation_id, tenant_id, authority_epoch, generation, owner_id,
                       expected_prior_head_sha256,
                       evidence_prior_sequence, evidence_prior_sha256,
                       trace_prior_sequence, trace_prior_sha256,
                       evidence_target_sequence, evidence_target_sha256,
                       trace_target_sequence, trace_target_sha256,
                       evidence_artifact_sha256, evidence_artifact_key,
                       trace_artifact_sha256, trace_artifact_key,
                       pair_manifest_sha256, status
                FROM d2d_paired_rotation_intents
                WHERE tenant_id = %s AND status = 'pending'
                ORDER BY created_at, rotation_id
                """,
                (token.tenant_id,),
            )
            rows = cursor.fetchall()
        return [
            PostgresPairedRotationIntent(
                rotation_id=str(row[0]),
                tenant_id=str(row[1]),
                authority_epoch=UUID(str(row[2])),
                generation=int(row[3]),
                owner_id=UUID(str(row[4])),
                expected_prior_head_sha256=str(row[5]),
                evidence_prior_checkpoint=(int(row[6]), str(row[7])),
                trace_prior_checkpoint=(int(row[8]), str(row[9])),
                evidence_target_checkpoint=(int(row[10]), str(row[11])),
                trace_target_checkpoint=(int(row[12]), str(row[13])),
                evidence_artifact_sha256=str(row[14]),
                evidence_artifact_key=str(row[15]),
                trace_artifact_sha256=str(row[16]),
                trace_artifact_key=str(row[17]),
                pair_manifest_sha256=str(row[18]),
                status=str(row[19]),
            )
            for row in rows
        ]

    def stage_paired_rotation_intent(
        self,
        token: FencingToken,
        *,
        rotation_id: str,
        expected_prior_head_sha256: str,
        evidence_target_checkpoint: tuple[int, str],
        trace_target_checkpoint: tuple[int, str],
        evidence_artifact_sha256: str,
        evidence_artifact_key: str,
        trace_artifact_sha256: str,
        trace_artifact_key: str,
        pair_manifest_sha256: str,
    ) -> bool:
        """Reserve both journal artifacts and checkpoint boundaries in one fenced transaction."""
        _validate_artifact_identity(
            rotation_id,
            expected_prior_head_sha256,
            evidence_artifact_sha256,
            evidence_artifact_key,
        )
        _validate_artifact_identity(
            rotation_id + "-trace",
            expected_prior_head_sha256,
            trace_artifact_sha256,
            trace_artifact_key,
        )
        if (
            len(pair_manifest_sha256) != 64
            or any(character not in "0123456789abcdef" for character in pair_manifest_sha256)
            or evidence_artifact_key == trace_artifact_key
        ):
            raise ValueError("paired rotation manifest digest or artifact identity is invalid")
        for sequence, digest in (evidence_target_checkpoint, trace_target_checkpoint):
            if sequence < 0 or len(digest) != 64 or any(
                character not in "0123456789abcdef" for character in digest
            ):
                raise ValueError("paired rotation checkpoint is invalid")

        with self.fenced_transaction(token) as cursor:
            cursor.execute(
                """
                SELECT tenant_id, authority_epoch, expected_prior_head_sha256,
                       evidence_target_sequence, evidence_target_sha256,
                       trace_target_sequence, trace_target_sha256,
                       evidence_artifact_sha256, evidence_artifact_key,
                       trace_artifact_sha256, trace_artifact_key,
                       pair_manifest_sha256, status
                FROM d2d_paired_rotation_intents
                WHERE rotation_id = %s
                FOR UPDATE
                """,
                (rotation_id,),
            )
            existing = cursor.fetchone()
            if existing is not None:
                same_identity = (
                    str(existing[0]) == token.tenant_id
                    and existing[1] == token.authority_epoch
                    and str(existing[2]) == expected_prior_head_sha256
                    and (int(existing[3]), str(existing[4])) == evidence_target_checkpoint
                    and (int(existing[5]), str(existing[6])) == trace_target_checkpoint
                    and str(existing[7]) == evidence_artifact_sha256
                    and str(existing[8]) == evidence_artifact_key
                    and str(existing[9]) == trace_artifact_sha256
                    and str(existing[10]) == trace_artifact_key
                    and str(existing[11]) == pair_manifest_sha256
                )
                if same_identity and str(existing[12]) in {"pending", "published"}:
                    return False
                raise ValueError("rotation_id is already bound to different or terminal content")

            cursor.execute(
                """
                SELECT paired_head_sha256, evidence_checkpoint_sequence,
                       evidence_checkpoint_sha256, trace_checkpoint_sequence,
                       trace_checkpoint_sha256, pending_rotation_id
                FROM d2d_paired_rotation_heads
                WHERE tenant_id = %s
                FOR UPDATE
                """,
                (token.tenant_id,),
            )
            head = cursor.fetchone()
            if head is None:
                raise RuntimeError("PostgreSQL paired-rotation head is not initialized")
            if head[5] is not None:
                raise ArtifactHeadConflictError("another paired rotation is pending")
            if str(head[0]) != expected_prior_head_sha256:
                raise ArtifactHeadConflictError("expected prior paired head does not match")
            evidence_prior = (int(head[1]), str(head[2]))
            trace_prior = (int(head[3]), str(head[4]))
            if evidence_target_checkpoint[0] < evidence_prior[0] or (
                evidence_target_checkpoint[0] == evidence_prior[0]
                and evidence_target_checkpoint[1] != evidence_prior[1]
            ):
                raise ArtifactHeadConflictError(
                    "Evidence rotation checkpoint regresses or conflicts"
                )
            if trace_target_checkpoint[0] < trace_prior[0] or (
                trace_target_checkpoint[0] == trace_prior[0]
                and trace_target_checkpoint[1] != trace_prior[1]
            ):
                raise ArtifactHeadConflictError(
                    "DecisionTrace rotation checkpoint regresses or conflicts"
                )

            cursor.execute(
                """
                SELECT stream_name, checkpoint_sequence, checkpoint_sha256
                FROM d2d_journal_checkpoints
                WHERE tenant_id = %s
                  AND stream_name IN ('evidence', 'decision_trace')
                ORDER BY stream_name
                """,
                (token.tenant_id,),
            )
            current = {
                str(row[0]): (int(row[1]), str(row[2])) for row in cursor.fetchall()
            }
            if (
                current.get("evidence") != evidence_prior
                or current.get("decision_trace") != trace_prior
            ):
                raise ArtifactHeadConflictError(
                    "journal checkpoints no longer match the expected paired archive head"
                )
            for stream, target, prior in (
                ("evidence", evidence_target_checkpoint, evidence_prior),
                ("decision_trace", trace_target_checkpoint, trace_prior),
            ):
                table, _ = _JOURNAL_STREAMS[stream]
                cursor.execute(
                    f"""
                    SELECT sequence, entry_sha256
                    FROM {table}
                    WHERE tenant_id = %s
                    ORDER BY sequence DESC
                    LIMIT 1
                    """,
                    (token.tenant_id,),
                )
                latest = cursor.fetchone()
                current_head = (
                    (int(latest[0]), str(latest[1])) if latest is not None else prior
                )
                if current_head != target:
                    raise ArtifactHeadConflictError(
                        f"{stream} rotation snapshot does not match the current journal head"
                    )

            cursor.execute(
                """
                INSERT INTO d2d_paired_rotation_intents (
                    rotation_id, tenant_id, authority_epoch, generation, owner_id,
                    expected_prior_head_sha256,
                    evidence_prior_sequence, evidence_prior_sha256,
                    trace_prior_sequence, trace_prior_sha256,
                    evidence_target_sequence, evidence_target_sha256,
                    trace_target_sequence, trace_target_sha256,
                    evidence_artifact_sha256, evidence_artifact_key,
                    trace_artifact_sha256, trace_artifact_key,
                    pair_manifest_sha256, status
                ) VALUES (
                    %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s, %s, %s, %s, %s, 'pending'
                )
                """,
                (
                    rotation_id, token.tenant_id, token.authority_epoch,
                    token.generation, token.owner_id, expected_prior_head_sha256,
                    evidence_prior[0], evidence_prior[1], trace_prior[0], trace_prior[1],
                    evidence_target_checkpoint[0], evidence_target_checkpoint[1],
                    trace_target_checkpoint[0], trace_target_checkpoint[1],
                    evidence_artifact_sha256, evidence_artifact_key,
                    trace_artifact_sha256, trace_artifact_key, pair_manifest_sha256,
                ),
            )
            cursor.execute(
                """
                UPDATE d2d_paired_rotation_heads
                SET pending_rotation_id = %s, updated_at = clock_timestamp()
                WHERE tenant_id = %s AND paired_head_sha256 = %s
                  AND pending_rotation_id IS NULL
                """,
                (rotation_id, token.tenant_id, expected_prior_head_sha256),
            )
            if cursor.rowcount != 1:
                raise ArtifactHeadConflictError(
                    "paired rotation reservation lost its compare-and-swap"
                )
        return True

    def publish_paired_rotation_head(
        self,
        token: FencingToken,
        *,
        rotation_id: str,
        verified_evidence_sha256: str,
        verified_trace_sha256: str,
    ) -> bool:
        """Atomically publish both verified artifacts and advance both archive checkpoints."""
        with self.fenced_transaction(token) as cursor:
            cursor.execute(
                """
                SELECT authority_epoch, generation, owner_id,
                       expected_prior_head_sha256,
                       evidence_target_sequence, evidence_target_sha256,
                       trace_target_sequence, trace_target_sha256,
                       evidence_artifact_sha256, trace_artifact_sha256,
                       pair_manifest_sha256, status,
                       evidence_prior_sequence, evidence_prior_sha256,
                       trace_prior_sequence, trace_prior_sha256
                FROM d2d_paired_rotation_intents
                WHERE tenant_id = %s AND rotation_id = %s
                FOR UPDATE
                """,
                (token.tenant_id, rotation_id),
            )
            intent = cursor.fetchone()
            if intent is None:
                raise KeyError("paired rotation intent does not exist")
            cursor.execute(
                """
                SELECT paired_head_sha256, pending_rotation_id, last_rotation_id
                FROM d2d_paired_rotation_heads
                WHERE tenant_id = %s
                FOR UPDATE
                """,
                (token.tenant_id,),
            )
            head = cursor.fetchone()
            if head is None:
                raise RuntimeError("PostgreSQL paired-rotation head is not initialized")
            if str(intent[11]) == "published":
                if head[2] == rotation_id and str(head[0]) == str(intent[10]):
                    return False
                raise RuntimeError("published paired rotation disagrees with authoritative head")
            if str(intent[11]) != "pending":
                return False
            if (
                intent[0] != token.authority_epoch
                or int(intent[1]) != token.generation
                or intent[2] != token.owner_id
            ):
                cursor.execute(
                    """
                    UPDATE d2d_paired_rotation_intents
                    SET status = 'superseded', attempt_count = attempt_count + 1,
                        last_error_code = 'stale_reservation_owner', updated_at = clock_timestamp()
                    WHERE tenant_id = %s AND rotation_id = %s AND status = 'pending'
                    """,
                    (token.tenant_id, rotation_id),
                )
                if head[1] == rotation_id:
                    cursor.execute(
                        """
                        UPDATE d2d_paired_rotation_heads
                        SET pending_rotation_id = NULL, updated_at = clock_timestamp()
                        WHERE tenant_id = %s AND pending_rotation_id = %s
                        """,
                        (token.tenant_id, rotation_id),
                    )
                return False
            if (
                str(intent[8]) != verified_evidence_sha256
                or str(intent[9]) != verified_trace_sha256
            ):
                raise ValueError(
                    "verified paired artifact digests do not match the reserved intent"
                )
            if str(head[0]) != str(intent[3]) or head[1] != rotation_id:
                raise ArtifactHeadConflictError("paired archive head changed before publication")
            cursor.execute(
                """
                UPDATE d2d_paired_rotation_heads
                SET paired_head_sha256 = %s,
                    evidence_checkpoint_sequence = %s,
                    evidence_checkpoint_sha256 = %s,
                    trace_checkpoint_sequence = %s,
                    trace_checkpoint_sha256 = %s,
                    last_rotation_id = %s, pending_rotation_id = NULL,
                    updated_at = clock_timestamp()
                WHERE tenant_id = %s AND pending_rotation_id = %s
                """,
                (
                    intent[10], intent[4], intent[5], intent[6], intent[7],
                    rotation_id, token.tenant_id, rotation_id,
                ),
            )
            if cursor.rowcount != 1:
                raise ArtifactHeadConflictError(
                    "paired archive head compare-and-swap failed"
                )
            for stream, target_sequence, target_sha256, prior_sequence, prior_sha256 in (
                (
                    "evidence",
                    int(intent[4]),
                    str(intent[5]),
                    int(intent[12]),
                    str(intent[13]),
                ),
                (
                    "decision_trace",
                    int(intent[6]),
                    str(intent[7]),
                    int(intent[14]),
                    str(intent[15]),
                ),
            ):
                cursor.execute(
                    """
                    UPDATE d2d_journal_checkpoints
                    SET checkpoint_sequence = %s, checkpoint_sha256 = %s
                    WHERE tenant_id = %s AND stream_name = %s
                      AND checkpoint_sequence = %s AND checkpoint_sha256 = %s
                    """,
                    (
                        target_sequence,
                        target_sha256,
                        token.tenant_id,
                        stream,
                        prior_sequence,
                        prior_sha256,
                    ),
                )
                if cursor.rowcount != 1:
                    raise ArtifactHeadConflictError(
                        f"{stream} checkpoint compare-and-swap failed"
                    )
            cursor.execute(
                """
                UPDATE d2d_paired_rotation_intents
                SET status = 'published', published_at = clock_timestamp(),
                    attempt_count = attempt_count + 1, last_error_code = NULL,
                    updated_at = clock_timestamp()
                WHERE tenant_id = %s AND rotation_id = %s AND status = 'pending'
                """,
                (token.tenant_id, rotation_id),
            )
            if cursor.rowcount != 1:
                raise RuntimeError("paired rotation acknowledgement lost its pending intent")
        return True

    def read_journal_checkpoint(
        self, token: FencingToken, stream: str
    ) -> tuple[int, str]:
        if stream not in _JOURNAL_STREAMS:
            raise ValueError(f"unsupported journal stream: {stream}")
        with self.fenced_transaction(token) as cursor:
            cursor.execute(
                """
                SELECT checkpoint_sequence, checkpoint_sha256
                FROM d2d_journal_checkpoints
                WHERE tenant_id = %s AND stream_name = %s
                """,
                (token.tenant_id, stream),
            )
            row = cursor.fetchone()
        if row is None:
            raise RuntimeError(f"missing {stream} journal checkpoint")
        return int(row[0]), str(row[1])

    def list_journal_records(
        self, token: FencingToken, stream: str
    ) -> list[tuple[int, str, dict[str, Any], str, str, str]]:
        """Read all checkpoint-linked records under the tenant fence."""
        if stream not in _JOURNAL_STREAMS:
            raise ValueError(f"unsupported journal stream: {stream}")
        table, id_column = _JOURNAL_STREAMS[stream]
        with self.fenced_transaction(token) as cursor:
            cursor.execute(
                f"""
                SELECT sequence, {id_column}, payload, record_sha256,
                       previous_sha256, entry_sha256
                FROM {table}
                WHERE tenant_id = %s ORDER BY sequence
                """,
                (token.tenant_id,),
            )
            rows = cursor.fetchall()
        records: list[tuple[int, str, dict[str, Any], str, str, str]] = []
        for row in rows:
            payload_value = row[2]
            if isinstance(payload_value, dict):
                payload = cast(dict[str, Any], payload_value)
            else:
                decoded = json.loads(cast(str, payload_value))
                if not isinstance(decoded, dict):
                    raise RuntimeError("stored PostgreSQL record payload is not an object")
                payload = cast(dict[str, Any], decoded)
            records.append(
                (
                    int(row[0]), str(row[1]), payload, str(row[3]),
                    str(row[4]), str(row[5]),
                )
            )
        return records

    def read_journal_snapshot(
        self, token: FencingToken, stream: str
    ) -> tuple[int, str, list[tuple[int, str, dict[str, Any], str, str, str]]]:
        """Read one checkpoint and its unarchived journal tail in one fenced snapshot."""
        if stream not in _JOURNAL_STREAMS:
            raise ValueError(f"unsupported journal stream: {stream}")
        table, id_column = _JOURNAL_STREAMS[stream]
        with self.fenced_transaction(token) as cursor:
            cursor.execute(
                """
                SELECT checkpoint_sequence, checkpoint_sha256
                FROM d2d_journal_checkpoints
                WHERE tenant_id = %s AND stream_name = %s
                """,
                (token.tenant_id, stream),
            )
            checkpoint_row = cursor.fetchone()
            if checkpoint_row is None:
                raise RuntimeError(f"missing {stream} journal checkpoint")
            checkpoint_sequence = int(checkpoint_row[0])
            checkpoint_sha256 = str(checkpoint_row[1])
            cursor.execute(
                f"""
                SELECT sequence, {id_column}, payload, record_sha256,
                       previous_sha256, entry_sha256
                FROM {table}
                WHERE tenant_id = %s AND sequence > %s
                ORDER BY sequence
                """,
                (token.tenant_id, checkpoint_sequence),
            )
            rows = cursor.fetchall()
        records: list[tuple[int, str, dict[str, Any], str, str, str]] = []
        for row in rows:
            payload_value = row[2]
            if isinstance(payload_value, dict):
                payload = cast(dict[str, Any], payload_value)
            else:
                decoded = json.loads(cast(str, payload_value))
                if not isinstance(decoded, dict):
                    raise RuntimeError("stored PostgreSQL record payload is not an object")
                payload = cast(dict[str, Any], decoded)
            records.append(
                (
                    int(row[0]), str(row[1]), payload, str(row[3]),
                    str(row[4]), str(row[5]),
                )
            )
        return checkpoint_sequence, checkpoint_sha256, records

    def count_records(self, token: FencingToken, stream: str) -> int:
        """Count records without exposing another tenant's rows."""
        if stream not in _STREAM_TABLES:
            raise ValueError(f"unsupported persistence stream: {stream}")
        table, _ = _STREAM_TABLES[stream]
        with self.fenced_transaction(token) as cursor:
            cursor.execute(
                f"SELECT COUNT(*) FROM {table} WHERE tenant_id = %s",
                (token.tenant_id,),
            )
            row = cursor.fetchone()
        if row is None:
            raise RuntimeError("PostgreSQL record count returned no row")
        return int(row[0])

    def _append(
        self,
        token: FencingToken,
        stream: str,
        record_id: str,
        payload: Mapping[str, Any],
        *,
        max_records: int | None = None,
    ) -> int:
        if stream not in _STREAM_TABLES:
            raise ValueError(f"unsupported persistence stream: {stream}")
        if not record_id.strip():
            raise ValueError("record_id must not be empty")
        encoded, digest = _canonical_payload(payload)
        table, id_column = _STREAM_TABLES[stream]
        idempotency_record_id = record_id
        if stream == "query_history":
            created_at = payload.get("created_at")
            if not isinstance(created_at, str) or not created_at.strip():
                raise ValueError("query-history created_at must be a non-empty string")
            idempotency_record_id = f"{len(record_id)}:{record_id}:{created_at}"
        with self.fenced_transaction(token) as cursor:
            # The tenant fence row serializes all writes for this tenant. Check
            # the durable identity ledger before allocating a sequence so a
            # retry after an ambiguous COMMIT returns the original result.
            cursor.execute(
                """
                SELECT record_sha256, sequence
                FROM d2d_write_idempotency
                WHERE tenant_id = %s AND stream_name = %s AND record_id = %s
                """,
                (token.tenant_id, stream, idempotency_record_id),
            )
            existing = cursor.fetchone()
            if existing is not None:
                if str(existing[0]) == digest:
                    return int(existing[1])
                if stream == "query_history":
                    raise ValueError(
                        "query_history source identity already exists with different "
                        "content"
                    )
                # Evidence and DecisionTrace retain their existing database
                # uniqueness errors for identity reuse with different content.
            cursor.execute(
                """
                INSERT INTO d2d_tenant_storage_counters (tenant_id, stream_name, next_sequence)
                VALUES (%s, %s, 1)
                ON CONFLICT (tenant_id, stream_name)
                DO UPDATE SET next_sequence = d2d_tenant_storage_counters.next_sequence + 1
                RETURNING next_sequence
                """,
                (token.tenant_id, stream),
            )
            sequence_row = cursor.fetchone()
            if sequence_row is None:
                raise RuntimeError("tenant sequence allocation returned no row")
            sequence = int(sequence_row[0])
            if stream in _JOURNAL_STREAMS:
                cursor.execute(
                    """
                    SELECT checkpoint_sequence, checkpoint_sha256
                    FROM d2d_journal_checkpoints
                    WHERE tenant_id = %s AND stream_name = %s
                    """,
                    (token.tenant_id, stream),
                )
                checkpoint = cursor.fetchone()
                if checkpoint is None:
                    raise RuntimeError(f"missing {stream} journal checkpoint")
                previous_sequence, previous_hash = int(checkpoint[0]), str(checkpoint[1])
                cursor.execute(
                    f"""
                    SELECT sequence, entry_sha256 FROM {table}
                    WHERE tenant_id = %s ORDER BY sequence DESC LIMIT 1
                    """,
                    (token.tenant_id,),
                )
                previous_row = cursor.fetchone()
                if previous_row is not None:
                    previous_sequence, previous_hash = int(previous_row[0]), str(previous_row[1])
                if sequence != previous_sequence + 1:
                    raise RuntimeError(f"{stream} sequence counter is not checkpoint-aligned")
                entry_hash = _entry_digest(
                    stream, sequence, record_id, digest, previous_hash
                )
                cursor.execute(
                    f"""
                    INSERT INTO {table} (
                        tenant_id, sequence, {id_column}, payload, record_sha256,
                        previous_sha256, entry_sha256
                    ) VALUES (%s, %s, %s, %s::jsonb, %s, %s, %s)
                    """,
                    (
                        token.tenant_id, sequence, record_id, encoded, digest,
                        previous_hash, entry_hash,
                    ),
                )
            else:
                cursor.execute(
                    f"""
                    INSERT INTO {table} (
                        tenant_id, sequence, {id_column}, payload, record_sha256
                    ) VALUES (%s, %s, %s, %s::jsonb, %s)
                    """,
                    (token.tenant_id, sequence, record_id, encoded, digest),
                )
            cursor.execute(
                """
                INSERT INTO d2d_write_idempotency (
                    tenant_id, stream_name, record_id, record_sha256, sequence
                ) VALUES (%s, %s, %s, %s, %s)
                """,
                (token.tenant_id, stream, idempotency_record_id, digest, sequence),
            )
            if max_records is not None:
                cursor.execute(
                    """
                    DELETE FROM d2d_query_history_records
                    WHERE tenant_id = %s AND sequence <= (
                        SELECT COALESCE(MAX(sequence), 0) - %s
                        FROM d2d_query_history_records WHERE tenant_id = %s
                    )
                    """,
                    (token.tenant_id, max_records, token.tenant_id),
                )
        return sequence


def _validate_query_history_payload(
    evidence_id: str, payload: Mapping[str, Any]
) -> None:
    required_fields = {
        "question", "evidence_sequence", "schema_fingerprint",
        "planner_reference", "created_at",
    }
    allowed_fields = required_fields | {"evidence_id"}
    missing = required_fields - payload.keys()
    unexpected = payload.keys() - allowed_fields
    if missing:
        raise ValueError(f"query history is missing metadata fields: {sorted(missing)}")
    if unexpected:
        raise ValueError(
            f"query history cannot store non-metadata fields: {sorted(unexpected)}"
        )
    if payload.get("evidence_id", evidence_id) != evidence_id:
        raise ValueError("query-history evidence ID does not match its record key")
    if not isinstance(payload["question"], str) or not payload["question"].strip():
        raise ValueError("query-history question must not be empty")
    if (
        not isinstance(payload["evidence_sequence"], int)
        or isinstance(payload["evidence_sequence"], bool)
        or payload["evidence_sequence"] < 1
    ):
        raise ValueError("query-history evidence sequence must be positive")
    if not isinstance(payload["created_at"], str) or not payload["created_at"].strip():
        raise ValueError("query-history created_at must be a non-empty string")


def _validate_recovery_manifest(
    manifest: Mapping[str, Any],
    token: FencingToken,
    verified_snapshot_sha256: str,
) -> str:
    """Validate the immutable recovery identity and return its canonical digest."""
    if len(verified_snapshot_sha256) != 64 or any(
        character not in "0123456789abcdef" for character in verified_snapshot_sha256
    ):
        raise ValueError("verified snapshot digest must be a lowercase SHA-256 digest")
    required = {
        "schema_version",
        "tenant_id",
        "authority_epoch",
        "generation",
        "snapshot_sha256",
        "journal_checkpoints",
        "archive_head",
    }
    if set(manifest) != required:
        raise ValueError("recovery manifest fields do not match the versioned contract")
    if manifest["schema_version"] != 4:
        raise ValueError("recovery manifest schema version is unsupported")
    if manifest["tenant_id"] != token.tenant_id:
        raise ValueError("recovery manifest belongs to another tenant")
    if manifest["authority_epoch"] != str(token.authority_epoch):
        raise ValueError("recovery manifest authority epoch does not match the live tenant")
    if (
        isinstance(manifest["generation"], bool)
        or not isinstance(manifest["generation"], int)
        or manifest["generation"] > token.generation
    ):
        raise ValueError("recovery manifest generation is ahead of the live tenant")
    if manifest["snapshot_sha256"] != verified_snapshot_sha256:
        raise ValueError("verified snapshot digest does not match the recovery manifest")
    checkpoints_value = manifest["journal_checkpoints"]
    if not isinstance(checkpoints_value, dict):
        raise ValueError("recovery manifest must include both journal checkpoints")
    checkpoints = cast(dict[str, Any], checkpoints_value)
    if set(checkpoints) != {"evidence", "decision_trace"}:
        raise ValueError("recovery manifest must include both journal checkpoints")
    for stream, checkpoint_value in checkpoints.items():
        if not isinstance(checkpoint_value, dict):
            raise ValueError(f"recovery manifest checkpoint is invalid: {stream}")
        checkpoint = cast(dict[str, Any], checkpoint_value)
        if set(checkpoint) != {"sequence", "sha256"}:
            raise ValueError(f"recovery manifest checkpoint is invalid: {stream}")
        sequence = checkpoint["sequence"]
        digest = checkpoint["sha256"]
        if isinstance(sequence, bool) or not isinstance(sequence, int) or sequence < 0:
            raise ValueError(f"recovery manifest checkpoint sequence is invalid: {stream}")
        if not isinstance(digest, str) or len(digest) != 64 or any(
            character not in "0123456789abcdef" for character in digest
        ):
            raise ValueError(f"recovery manifest checkpoint digest is invalid: {stream}")
    archive_head_value = manifest["archive_head"]
    if not isinstance(archive_head_value, dict):
        raise ValueError("recovery manifest archive head is invalid")
    archive_head = cast(dict[str, Any], archive_head_value)
    if set(archive_head) != {"sha256", "event_id"}:
        raise ValueError("recovery manifest archive head is invalid")
    head_digest = archive_head["sha256"]
    event_id = archive_head["event_id"]
    if not isinstance(head_digest, str) or len(head_digest) != 64 or any(
        character not in "0123456789abcdef" for character in head_digest
    ):
        raise ValueError("recovery manifest archive-head digest is invalid")
    if event_id is not None and (
        not isinstance(event_id, str) or not event_id or len(event_id) > 128
    ):
        raise ValueError("recovery manifest archive-head event ID is invalid")
    return _canonical_payload(manifest)[1]


def validate_recovery_manifest(
    manifest: Mapping[str, Any],
    token: FencingToken,
    verified_snapshot_sha256: str,
) -> str:
    """Public recovery-manifest validator for backup and restore controllers."""
    return _validate_recovery_manifest(manifest, token, verified_snapshot_sha256)


def _validate_lease(lease_seconds: int) -> None:
    if not 1 <= lease_seconds <= 3600:
        raise ValueError("lease_seconds must be between 1 and 3600")

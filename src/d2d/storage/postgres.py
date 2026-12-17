"""Optional PostgreSQL-authoritative tenant persistence with commit-time fencing.

This adapter is an opt-in foundation. It does not replace the embedded SQLite
stores or enable multi-replica serving until the remaining recovery and outbox
gates are qualified.
"""
from __future__ import annotations

import hashlib
import importlib
import json
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from importlib.resources import files
from typing import Any, cast
from uuid import UUID

ConnectionFactory = Callable[[], Any]
_STREAM_TABLES = {
    "evidence": ("d2d_evidence_records", "evidence_id"),
    "decision_trace": ("d2d_decision_trace_records", "trace_id"),
    "query_history": ("d2d_query_history_records", "evidence_id"),
}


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
                cursor.execute(
                    "SELECT version FROM d2d_schema_migrations ORDER BY version"
                )
                versions = [int(row[0]) for row in cursor.fetchall()]
                if versions != [1]:
                    raise RuntimeError(
                        f"unsupported PostgreSQL storage schema versions: {versions}"
                    )
        finally:
            connection.close()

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
        if not isinstance(payload["evidence_sequence"], int) or payload["evidence_sequence"] < 1:
            raise ValueError("query-history evidence sequence must be positive")
        return self._append(
            token, "query_history", evidence_id, payload, max_records=max_records
        )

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
        with self.fenced_transaction(token) as cursor:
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
            cursor.execute(
                f"""
                INSERT INTO {table} (
                    tenant_id, sequence, {id_column}, payload, record_sha256
                ) VALUES (%s, %s, %s, %s::jsonb, %s)
                """,
                (token.tenant_id, sequence, record_id, encoded, digest),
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


def _validate_lease(lease_seconds: int) -> None:
    if not 1 <= lease_seconds <= 3600:
        raise ValueError("lease_seconds must be between 1 and 3600")

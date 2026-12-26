"""Provider-neutral contracts for bounded full and incremental source reads.

The contracts deliberately describe behavior, identity and provenance only.
They do not load provider SDKs or implement a connector.
"""
from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from types import MappingProxyType
from typing import Literal, Protocol, cast, runtime_checkable

from d2d.connectors.base import DataSource, SchemaSnapshot

SourceReadMode = Literal["full", "incremental"]
SourceChangeType = Literal["upsert", "correction", "delete"]
SourceReadErrorCode = Literal[
    "rate_limited",
    "timeout",
    "schema_changed",
    "cursor_expired",
    "unauthorized",
    "unavailable",
    "invalid_request",
]


def _require_text(value: str, name: str) -> None:
    if not value.strip():
        raise ValueError(f"{name} must not be empty")


def _require_aware(value: datetime, name: str) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware")


def _is_sha256(value: str) -> bool:
    return len(value) == 64 and all(character in "0123456789abcdef" for character in value)


def _freeze_json_tree(value: object) -> object:
    if isinstance(value, dict):
        mapping = cast(dict[str, object], value)
        frozen: dict[str, object] = {}
        for key in mapping:
            if not key:
                raise ValueError("source payload keys must be non-empty strings")
            item: object = mapping[key]
            frozen[key] = _freeze_json_tree(item)
        return MappingProxyType(frozen)
    if isinstance(value, list):
        items = cast(list[object], value)
        return tuple(_freeze_json_tree(item) for item in items)
    return value


def _freeze_json_value(value: object) -> object:
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("source payload numbers must be finite")
        return value
    if isinstance(value, Mapping):
        mapping = cast(Mapping[str, object], value)
        encoded = json.dumps(
            dict(mapping),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
    elif isinstance(value, (list, tuple)):
        encoded = json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
    else:
        raise TypeError("source payload values must be JSON-compatible")
    decoded: object = json.loads(encoded)
    return _freeze_json_tree(decoded)


@dataclass(frozen=True, slots=True)
class SourceIdentity:
    """Stable, non-secret identity for one logical source."""

    source_id: str
    provider_id: str
    provider_version: str
    reference: str

    def __post_init__(self) -> None:
        for name in ("source_id", "provider_id", "provider_version", "reference"):
            _require_text(getattr(self, name), name)


@dataclass(frozen=True, slots=True)
class SourceCapabilities:
    """Explicit read, replay and change guarantees advertised by a source."""

    full_read: bool = True
    incremental_read: bool = False
    pagination: bool = True
    idempotency: bool = True
    deletions: bool = False
    corrections: bool = False
    schema_evolution: bool = True
    max_page_size: int = 1_000
    max_timeout_seconds: float = 60.0
    rate_limit_per_minute: int | None = None

    def __post_init__(self) -> None:
        if not self.full_read and not self.incremental_read:
            raise ValueError("a source must support full reads, incremental reads, or both")
        if self.incremental_read and not self.idempotency:
            raise ValueError("incremental reads require idempotent replay")
        if (self.deletions or self.corrections) and not self.incremental_read:
            raise ValueError("deletions and corrections require incremental reads")
        if self.max_page_size < 1:
            raise ValueError("max_page_size must be positive")
        if not math.isfinite(self.max_timeout_seconds) or self.max_timeout_seconds <= 0:
            raise ValueError("max_timeout_seconds must be finite and positive")
        if self.rate_limit_per_minute is not None and self.rate_limit_per_minute < 1:
            raise ValueError("rate_limit_per_minute must be positive when supplied")


def source_snapshot_digest(
    identity: SourceIdentity,
    *,
    schema_fingerprint: str,
    watermark: str | None,
) -> str:
    """Return a deterministic identity for a source/schema/watermark snapshot."""
    if not _is_sha256(schema_fingerprint):
        raise ValueError("schema_fingerprint must be a lowercase SHA-256 digest")
    payload = {
        "provider_id": identity.provider_id,
        "provider_version": identity.provider_version,
        "schema_fingerprint": schema_fingerprint,
        "source_id": identity.source_id,
        "watermark": watermark,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class SourceSnapshot:
    """Immutable schema and source identity at one deterministic watermark."""

    identity: SourceIdentity
    schema: SchemaSnapshot
    snapshot_id: str
    created_at: datetime
    watermark: str | None = None

    def __post_init__(self) -> None:
        _require_aware(self.created_at, "created_at")
        expected = source_snapshot_digest(
            self.identity,
            schema_fingerprint=self.schema.fingerprint,
            watermark=self.watermark,
        )
        if self.snapshot_id != expected:
            raise ValueError("snapshot_id does not match source, schema and watermark identity")


@dataclass(frozen=True, slots=True)
class SourceCursor:
    """Opaque page cursor owned by one source snapshot.

    The token is intentionally excluded from repr; logs should use token_sha256.
    """

    source_id: str
    snapshot_id: str
    schema_fingerprint: str
    page_sequence: int
    token: str = field(repr=False)
    expires_at: datetime | None = None

    def __post_init__(self) -> None:
        for name in ("source_id", "snapshot_id", "token"):
            _require_text(getattr(self, name), name)
        if not _is_sha256(self.schema_fingerprint):
            raise ValueError("schema_fingerprint must be a lowercase SHA-256 digest")
        if self.page_sequence < 1:
            raise ValueError("cursor page_sequence must be positive")
        if self.expires_at is not None:
            _require_aware(self.expires_at, "expires_at")

    @property
    def token_sha256(self) -> str:
        return hashlib.sha256(self.token.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class SourceReadRequest:
    """One bounded page request; retries must reuse its idempotency key."""

    source_id: str
    snapshot_id: str
    schema_fingerprint: str
    mode: SourceReadMode
    page_size: int
    timeout_seconds: float
    request_id: str
    idempotency_key: str
    cursor: SourceCursor | None = None
    watermark: str | None = None

    def __post_init__(self) -> None:
        for name in (
            "source_id",
            "snapshot_id",
            "request_id",
            "idempotency_key",
        ):
            _require_text(getattr(self, name), name)
        if not _is_sha256(self.schema_fingerprint):
            raise ValueError("schema_fingerprint must be a lowercase SHA-256 digest")
        if self.page_size < 1:
            raise ValueError("page_size must be positive")
        if not math.isfinite(self.timeout_seconds) or self.timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be finite and positive")
        if self.mode not in {"full", "incremental"}:
            raise ValueError("mode must be full or incremental")
        if self.cursor is not None:
            if (
                self.cursor.source_id != self.source_id
                or self.cursor.snapshot_id != self.snapshot_id
                or self.cursor.schema_fingerprint != self.schema_fingerprint
            ):
                raise ValueError("cursor is not owned by the requested source snapshot")
            if self.watermark is not None:
                raise ValueError("a page cursor and initial watermark cannot be combined")
        if self.mode == "full" and self.watermark is not None:
            raise ValueError("full reads cannot supply an incremental watermark")
        if self.mode == "incremental" and self.cursor is None and not self.watermark:
            raise ValueError("the first incremental page requires a watermark")

    @property
    def expected_page_sequence(self) -> int:
        return self.cursor.page_sequence if self.cursor is not None else 0

    def for_next_page(self, cursor: SourceCursor) -> SourceReadRequest:
        """Create a distinct page request while preserving retry identity."""
        if (
            cursor.source_id != self.source_id
            or cursor.snapshot_id != self.snapshot_id
            or cursor.schema_fingerprint != self.schema_fingerprint
            or cursor.page_sequence != self.expected_page_sequence + 1
        ):
            raise ValueError("next-page cursor does not belong to the expected source page")
        return replace(
            self,
            cursor=cursor,
            watermark=None,
            request_id=f"{self.request_id}:page:{cursor.page_sequence}",
            idempotency_key=f"{self.idempotency_key}:page:{cursor.page_sequence}",
        )


@dataclass(frozen=True, slots=True)
class SourceProvenance:
    """Record-level lineage linking a change to its source request and snapshot."""

    source_id: str
    provider_id: str
    provider_version: str
    snapshot_id: str
    schema_fingerprint: str
    record_id: str
    record_version: str
    request_id: str
    idempotency_key: str
    observed_at: datetime
    effective_at: datetime
    cursor_sha256: str | None = None

    def __post_init__(self) -> None:
        for name in (
            "source_id",
            "provider_id",
            "provider_version",
            "snapshot_id",
            "record_id",
            "record_version",
            "request_id",
            "idempotency_key",
        ):
            _require_text(getattr(self, name), name)
        if not _is_sha256(self.schema_fingerprint):
            raise ValueError("schema_fingerprint must be a lowercase SHA-256 digest")
        if self.cursor_sha256 is not None and not _is_sha256(self.cursor_sha256):
            raise ValueError("cursor_sha256 must be a lowercase SHA-256 digest")
        _require_aware(self.observed_at, "observed_at")
        _require_aware(self.effective_at, "effective_at")


@dataclass(frozen=True, slots=True)
class SourceRecordChange:
    """An upsert, correction or tombstone with event-time and observation-time lineage."""

    record_id: str
    change_type: SourceChangeType
    record_version: str
    effective_at: datetime
    observed_at: datetime
    provenance: SourceProvenance
    payload: Mapping[str, object] | None = None
    previous_version: str | None = None

    def __post_init__(self) -> None:
        for name in ("record_id", "record_version"):
            _require_text(getattr(self, name), name)
        if self.change_type not in {"upsert", "correction", "delete"}:
            raise ValueError("change_type must be upsert, correction or delete")
        if self.previous_version is not None:
            _require_text(self.previous_version, "previous_version")
        _require_aware(self.effective_at, "effective_at")
        _require_aware(self.observed_at, "observed_at")
        if (
            self.provenance.record_id != self.record_id
            or self.provenance.record_version != self.record_version
            or self.provenance.effective_at != self.effective_at
            or self.provenance.observed_at != self.observed_at
        ):
            raise ValueError("record provenance does not match the record change")
        if self.change_type == "delete":
            if self.payload is not None or self.previous_version is None:
                raise ValueError("deletions require a previous version and no payload")
        elif self.change_type == "correction":
            if self.payload is None or self.previous_version is None:
                raise ValueError("corrections require a payload and previous version")
        elif self.payload is None:
            raise ValueError("upserts require a payload")
        if self.payload is not None:
            frozen = _freeze_json_value(self.payload)
            if not isinstance(frozen, Mapping):
                raise TypeError("source payload must be a mapping")
            object.__setattr__(self, "payload", frozen)


@dataclass(frozen=True, slots=True)
class SourceReadPage:
    """One ordered page of changes, bound to its request and immutable snapshot."""

    source_id: str
    snapshot_id: str
    schema_fingerprint: str
    request_id: str
    idempotency_key: str
    page_sequence: int
    records: tuple[SourceRecordChange, ...]
    fetched_at: datetime
    has_more: bool
    next_cursor: SourceCursor | None = None
    watermark: str | None = None
    rate_limit_remaining: int | None = None
    rate_limit_reset_at: datetime | None = None

    def __post_init__(self) -> None:
        for name in ("source_id", "snapshot_id", "request_id", "idempotency_key"):
            _require_text(getattr(self, name), name)
        if not _is_sha256(self.schema_fingerprint):
            raise ValueError("schema_fingerprint must be a lowercase SHA-256 digest")
        if self.page_sequence < 0:
            raise ValueError("page_sequence cannot be negative")
        _require_aware(self.fetched_at, "fetched_at")
        if self.rate_limit_remaining is not None and self.rate_limit_remaining < 0:
            raise ValueError("rate_limit_remaining cannot be negative")
        if self.rate_limit_reset_at is not None:
            _require_aware(self.rate_limit_reset_at, "rate_limit_reset_at")
        records = tuple(self.records)
        object.__setattr__(self, "records", records)
        record_ids = tuple(record.record_id for record in records)
        if len(set(record_ids)) != len(record_ids):
            raise ValueError("a source page cannot contain duplicate record IDs")
        if self.has_more:
            if self.next_cursor is None:
                raise ValueError("a paginated source page requires next_cursor")
            if (
                self.next_cursor.source_id != self.source_id
                or self.next_cursor.snapshot_id != self.snapshot_id
                or self.next_cursor.schema_fingerprint != self.schema_fingerprint
                or self.next_cursor.page_sequence != self.page_sequence + 1
            ):
                raise ValueError("next_cursor does not belong to the next page of this snapshot")
        elif self.next_cursor is not None:
            raise ValueError("a completed source page cannot expose next_cursor")
        for record in records:
            provenance = record.provenance
            if (
                provenance.source_id != self.source_id
                or provenance.snapshot_id != self.snapshot_id
                or provenance.schema_fingerprint != self.schema_fingerprint
                or provenance.request_id != self.request_id
                or provenance.idempotency_key != self.idempotency_key
            ):
                raise ValueError("record provenance does not match its source page")


class SourceReadError(RuntimeError):
    """Safe, typed source failure; provider response bodies must not be attached."""

    def __init__(
        self,
        *,
        code: SourceReadErrorCode,
        source_id: str,
        request_id: str,
        safe_message: str,
        retryable: bool,
        retry_after_seconds: float | None = None,
    ) -> None:
        if code not in {
            "rate_limited",
            "timeout",
            "schema_changed",
            "cursor_expired",
            "unauthorized",
            "unavailable",
            "invalid_request",
        }:
            raise ValueError("unsupported source read error code")
        _require_text(source_id, "source_id")
        _require_text(request_id, "request_id")
        _require_text(safe_message, "safe_message")
        if retry_after_seconds is not None and (
            not math.isfinite(retry_after_seconds) or retry_after_seconds < 0
        ):
            raise ValueError("retry_after_seconds must be finite and non-negative")
        if code == "rate_limited" and (not retryable or retry_after_seconds is None):
            raise ValueError("rate-limited failures require a retry delay and retryable=True")
        if code in {"schema_changed", "cursor_expired", "unauthorized", "invalid_request"} and retryable:
            raise ValueError(f"{code} failures are not retryable without a new request or snapshot")
        self.code = code
        self.source_id = source_id
        self.request_id = request_id
        self.safe_message = safe_message
        self.retryable = retryable
        self.retry_after_seconds = retry_after_seconds
        super().__init__(f"{code}: {safe_message}")


@runtime_checkable
class IncrementalSource(DataSource, Protocol):
    """Read-only source with immutable snapshot identity and replayable pages."""

    @property
    def identity(self) -> SourceIdentity: ...

    @property
    def capabilities(self) -> SourceCapabilities: ...

    def source_snapshot(self, *, include_views: bool = False) -> SourceSnapshot: ...

    async def read_page(self, request: SourceReadRequest) -> SourceReadPage: ...


__all__ = [
    "IncrementalSource",
    "SourceCapabilities",
    "SourceChangeType",
    "SourceCursor",
    "SourceIdentity",
    "SourceProvenance",
    "SourceReadError",
    "SourceReadErrorCode",
    "SourceReadMode",
    "SourceReadPage",
    "SourceReadRequest",
    "SourceRecordChange",
    "SourceSnapshot",
    "source_snapshot_digest",
]

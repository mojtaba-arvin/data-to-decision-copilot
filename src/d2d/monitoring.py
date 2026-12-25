"""Deterministic, evidence-bound business metric anomaly monitoring.

Monitoring is opt-in and read-only with respect to source data. Baseline
statistics and lifecycle transitions are explicit; confidence is ordinal,
not a calibrated probability. Alert history is append-only and hash chained.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from d2d.core.journal_backup import JournalBackupReport, create_verified_backup
from d2d.core.journal_lock import journal_write_lock
from d2d.core.metric_evaluation import MetricResult
from d2d.core.semantic_model import MetricCalendar

SCHEMA_VERSION = 1
GENESIS = "0" * 64


def _canonical(value: Any) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
        allow_nan=False,
    ).encode("utf-8")


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


class SeasonalBaselineBucket(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    bucket: str = Field(min_length=1, max_length=64)
    center: Decimal
    median_absolute_deviation: Decimal = Field(ge=0)
    sample_count: int = Field(ge=0)

    @model_validator(mode="after")
    def validate_finite_values(self) -> SeasonalBaselineBucket:
        if not self.center.is_finite() or not self.median_absolute_deviation.is_finite():
            raise ValueError("seasonal baseline numeric values must be finite")
        return self


class MetricBaseline(BaseModel):
    """Versioned baseline bound to one exact governed metric and source contract."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    baseline_id: str = Field(min_length=1, max_length=128)
    version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    metric_id: str = Field(min_length=1, max_length=128)
    metric_version: str = Field(min_length=1, max_length=64)
    metric_definition_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    schema_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    semantic_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    source_id: str = Field(min_length=1, max_length=128)
    source_relation: str = Field(min_length=1, max_length=300)
    grain: str = Field(min_length=1, max_length=200)
    unit: str | None = None
    currency: str | None = None
    timezone: str | None = None
    calendar: MetricCalendar
    method: Literal["robust_mad", "seasonal_robust_mad"]
    sample_count: int = Field(ge=0)
    minimum_sample_count: int = Field(default=12, ge=3, le=100_000)
    center: Decimal | None = None
    median_absolute_deviation: Decimal | None = Field(default=None, ge=0)
    seasonal_buckets: tuple[SeasonalBaselineBucket, ...] = ()
    warning_score: Decimal = Field(default=Decimal("3.5"), gt=0)
    critical_score: Decimal = Field(default=Decimal("6.0"), gt=0)
    lower_bound: Decimal | None = None
    upper_bound: Decimal | None = None
    zero_mad_tolerance: Decimal = Field(default=Decimal("0"), ge=0)
    baseline_window_start: datetime
    baseline_window_end: datetime
    valid_from: datetime
    valid_until: datetime
    dataset_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    evidence_id: str = Field(min_length=1, max_length=200)
    evidence_query_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    evidence_result_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def validate_baseline(self) -> MetricBaseline:
        timestamps = (
            self.baseline_window_start,
            self.baseline_window_end,
            self.valid_from,
            self.valid_until,
        )
        if any(value.tzinfo is None for value in timestamps):
            raise ValueError("baseline timestamps must be timezone-aware")
        if self.center is not None and not self.center.is_finite():
            raise ValueError("seasonal baseline center must be finite")
        if self.median_absolute_deviation is not None and not self.median_absolute_deviation.is_finite():
            raise ValueError("seasonal baseline MAD must be finite")
        if self.baseline_window_start >= self.baseline_window_end:
            raise ValueError("baseline window must have positive duration")
        if self.valid_from >= self.valid_until:
            raise ValueError("baseline validity window must have positive duration")
        numeric_values = (
            self.center,
            self.median_absolute_deviation,
            self.warning_score,
            self.critical_score,
            self.lower_bound,
            self.upper_bound,
            self.zero_mad_tolerance,
        )
        if any(value is not None and not value.is_finite() for value in numeric_values):
            raise ValueError("baseline numeric values must be finite")
        if self.warning_score >= self.critical_score:
            raise ValueError("critical score must be greater than warning score")
        if (
            self.lower_bound is not None
            and self.upper_bound is not None
            and self.lower_bound > self.upper_bound
        ):
            raise ValueError("lower bound cannot exceed upper bound")
        if self.method == "robust_mad":
            if self.center is None or self.median_absolute_deviation is None:
                raise ValueError("robust MAD baseline requires center and MAD")
            if self.seasonal_buckets:
                raise ValueError("non-seasonal baseline cannot contain seasonal buckets")
        if self.method == "seasonal_robust_mad":
            if not self.seasonal_buckets:
                raise ValueError("seasonal baseline requires at least one seasonal bucket")
            buckets = [item.bucket for item in self.seasonal_buckets]
            if len(buckets) != len(set(buckets)):
                raise ValueError("seasonal baseline buckets must be unique")
        return self


class MetricObservation(BaseModel):
    """One evaluated metric row and its expected/observed timing contract."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    metric_result: MetricResult
    row_index: int = Field(default=0, ge=0)
    observed_at: datetime
    expected_at: datetime
    deadline_at: datetime
    seasonal_bucket: str | None = Field(default=None, max_length=64)
    data_quality_status: Literal["passed", "warning", "failed", "unknown"] = "passed"

    @model_validator(mode="after")
    def validate_observation(self) -> MetricObservation:
        if any(
            value.tzinfo is None
            for value in (self.observed_at, self.expected_at, self.deadline_at)
        ):
            raise ValueError("observation timestamps must be timezone-aware")
        if self.deadline_at < self.expected_at:
            raise ValueError("observation deadline cannot precede its expected time")
        if self.row_index >= len(self.metric_result.rows):
            raise ValueError("observation row index is outside the metric result")
        return self


class MetricAnomalyEvaluation(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    decision: Literal["anomaly", "normal", "no_decision"]
    reason: str | None
    metric_id: str
    metric_version: str
    baseline_id: str
    baseline_version: str
    series_key: str = Field(pattern=r"^[0-9a-f]{64}$")
    alert_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    dimension_key_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    direction: Literal["above", "below", "within"] | None
    severity: Literal["warning", "critical"] | None
    confidence: Literal["low", "medium", "high"] | None
    robust_score: Decimal | None
    observed_at: datetime
    dataset_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    evidence_id: str
    evidence_query_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    evidence_result_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    baseline_dataset_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    baseline_evidence_id: str
    baseline_evidence_query_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    baseline_evidence_result_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class MetricAlert(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    alert_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    series_key: str = Field(pattern=r"^[0-9a-f]{64}$")
    metric_id: str
    metric_version: str
    metric_definition_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    baseline_id: str
    baseline_version: str
    baseline_dataset_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    baseline_evidence_id: str
    baseline_evidence_query_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    baseline_evidence_result_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    dataset_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    evidence_id: str
    evidence_query_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    evidence_result_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    dimension_key_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    direction: Literal["above", "below"]
    severity: Literal["warning", "critical"]
    confidence: Literal["low", "medium", "high"]
    status: Literal["open", "acknowledged", "suppressed", "recovered"]
    first_seen: datetime
    last_seen: datetime
    updated_at: datetime
    occurrence_count: int = Field(ge=1)
    last_observation_result_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    acknowledged_by: str | None = None
    suppressed_until: datetime | None = None
    recovery_reason: str | None = None


class AlertHistoryEvent(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    sequence: int = Field(ge=1)
    event_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    alert_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    event_type: Literal[
        "opened",
        "repeated",
        "reopened",
        "acknowledged",
        "suppressed",
        "suppression_expired",
        "recovered",
        "baseline_superseded",
    ]
    from_status: str | None
    to_status: str
    occurred_at: datetime
    actor_id: str | None
    reason: str | None
    observation_result_sha256: str | None
    state_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    record_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    previous_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    entry_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


@dataclass(frozen=True, slots=True)
class AlertStoreVerificationReport:
    valid: bool
    records_checked: int
    error: str | None = None


def _dimension_key(metric_result: MetricResult, row_index: int) -> str:
    row = metric_result.rows[row_index]
    dimensions = sorted(
        (
            {"attribute_id": item.attribute_id, "value": item.value}
            for item in row.dimensions
        ),
        key=lambda item: item["attribute_id"],
    )
    return _digest(dimensions)


def _series_key(metric_id: str, definition_sha256: str, dimension_key: str) -> str:
    return _digest(
        {
            "metric_id": metric_id,
            "metric_definition_sha256": definition_sha256,
            "dimension_key_sha256": dimension_key,
        }
    )


def evaluate_metric_anomaly(
    baseline: MetricBaseline,
    observation: MetricObservation,
) -> MetricAnomalyEvaluation:
    """Evaluate one row against an exact, current baseline; abstain on unsafe inputs."""
    result = observation.metric_result
    row = result.rows[observation.row_index]
    dimension_key = _dimension_key(result, observation.row_index)
    series = _series_key(result.metric_id, result.metric_definition_sha256, dimension_key)
    alert_id = _digest(
        {
            "series_key": series,
            "baseline_id": baseline.baseline_id,
            "baseline_version": baseline.version,
        }
    )

    def no_decision(reason: str) -> MetricAnomalyEvaluation:
        return MetricAnomalyEvaluation(
            decision="no_decision",
            reason=reason,
            metric_id=result.metric_id,
            metric_version=result.metric_version,
            baseline_id=baseline.baseline_id,
            baseline_version=baseline.version,
            series_key=series,
            dimension_key_sha256=dimension_key,
            direction=None,
            severity=None,
            confidence=None,
            robust_score=None,
            observed_at=observation.observed_at,
            dataset_fingerprint=result.dataset_fingerprint,
            evidence_id=result.evidence_id,
            evidence_query_sha256=result.evidence_query_sha256,
            evidence_result_sha256=result.result_sha256,
            baseline_dataset_fingerprint=baseline.dataset_fingerprint,
            baseline_evidence_id=baseline.evidence_id,
            baseline_evidence_query_sha256=baseline.evidence_query_sha256,
            baseline_evidence_result_sha256=baseline.evidence_result_sha256,
        )

    if (
        result.metric_id != baseline.metric_id
        or result.metric_version != baseline.metric_version
        or result.metric_definition_sha256 != baseline.metric_definition_sha256
        or result.schema_fingerprint != baseline.schema_fingerprint
        or result.semantic_fingerprint != baseline.semantic_fingerprint
        or result.source_id != baseline.source_id
        or result.source_relation != baseline.source_relation
        or result.grain != baseline.grain
        or result.unit != baseline.unit
        or result.currency != baseline.currency
        or result.timezone != baseline.timezone
        or result.calendar != baseline.calendar
    ):
        return no_decision("baseline_incompatible")
    if not result.lineage_complete or result.verification_state != "complete":
        return no_decision("incomplete_lineage")
    if observation.data_quality_status != "passed":
        return no_decision("data_quality_not_passed")
    if observation.observed_at < observation.expected_at:
        return no_decision("observation_not_due")
    if observation.observed_at > observation.deadline_at:
        return no_decision("late_data")
    if row.value is None:
        return no_decision("missing_value")
    if observation.observed_at < baseline.valid_from or observation.observed_at > baseline.valid_until:
        return no_decision("baseline_not_current")
    if baseline.sample_count < baseline.minimum_sample_count:
        return no_decision("insufficient_baseline")

    if baseline.method == "seasonal_robust_mad":
        if observation.seasonal_bucket is None:
            return no_decision("seasonal_bucket_missing")
        bucket = next(
            (item for item in baseline.seasonal_buckets if item.bucket == observation.seasonal_bucket),
            None,
        )
        if bucket is None:
            return no_decision("seasonal_baseline_missing")
        if bucket.sample_count < baseline.minimum_sample_count:
            return no_decision("insufficient_seasonal_baseline")
        center = bucket.center
        mad = bucket.median_absolute_deviation
        sample_count = bucket.sample_count
    else:
        assert baseline.center is not None
        assert baseline.median_absolute_deviation is not None
        center = baseline.center
        mad = baseline.median_absolute_deviation
        sample_count = baseline.sample_count

    observed_value = row.value
    delta = observed_value - center
    direction: Literal["above", "below", "within"] = (
        "below" if baseline.lower_bound is not None and observed_value < baseline.lower_bound
        else "above" if baseline.upper_bound is not None and observed_value > baseline.upper_bound
        else "above" if delta > 0 else "below" if delta < 0 else "within"
    )
    robust_score = (
        abs(delta) / (Decimal("1.4826") * mad) if mad > 0 else None
    )
    outside_absolute_bound = (
        baseline.lower_bound is not None and observed_value < baseline.lower_bound
    ) or (
        baseline.upper_bound is not None and observed_value > baseline.upper_bound
    )
    anomalous = outside_absolute_bound or (
        robust_score is not None and robust_score >= baseline.warning_score
    ) or (
        mad == 0 and abs(delta) > baseline.zero_mad_tolerance
    )
    severity: Literal["warning", "critical"] | None = None
    if anomalous:
        severity = (
            "critical"
            if outside_absolute_bound
            or (robust_score is not None and robust_score >= baseline.critical_score)
            else "warning"
        )
    confidence: Literal["low", "medium", "high"] = (
        "high"
        if sample_count >= baseline.minimum_sample_count * 3
        else "medium"
        if sample_count >= baseline.minimum_sample_count * 2
        else "low"
    )
    decision: Literal["anomaly", "normal"] = "anomaly" if anomalous else "normal"
    return MetricAnomalyEvaluation(
        decision=decision,
        reason=None,
        metric_id=result.metric_id,
        metric_version=result.metric_version,
        baseline_id=baseline.baseline_id,
        baseline_version=baseline.version,
        series_key=series,
        alert_id=alert_id if anomalous else None,
        dimension_key_sha256=dimension_key,
        direction=direction,
        severity=severity,
        confidence=confidence,
        robust_score=robust_score,
        observed_at=observation.observed_at,
        dataset_fingerprint=result.dataset_fingerprint,
        evidence_id=result.evidence_id,
        evidence_query_sha256=result.evidence_query_sha256,
        evidence_result_sha256=result.result_sha256,
        baseline_dataset_fingerprint=baseline.dataset_fingerprint,
        baseline_evidence_id=baseline.evidence_id,
        baseline_evidence_query_sha256=baseline.evidence_query_sha256,
        baseline_evidence_result_sha256=baseline.evidence_result_sha256,
    )


class SQLiteMetricAlertStore:
    """Durable alert state plus append-only, verifiable lifecycle history."""

    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        if self.path == ":memory:":
            raise ValueError("metric alert history requires a durable SQLite file")
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as connection:
            tables = {
                str(row[0])
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            required = {"metric_alert_meta", "metric_alerts", "metric_alert_history"}
            if tables:
                if not required.issubset(tables):
                    raise RuntimeError("metric alert store schema is incomplete")
                version = connection.execute(
                    "SELECT value FROM metric_alert_meta WHERE key='schema_version'"
                ).fetchone()
                if version is None or str(version["value"]) != str(SCHEMA_VERSION):
                    raise RuntimeError("unsupported metric alert store schema version")
                triggers = {
                    str(row[0])
                    for row in connection.execute(
                        "SELECT name FROM sqlite_master WHERE type='trigger'"
                    )
                }
                if not {"metric_alerts_no_delete", "metric_alert_history_no_update", "metric_alert_history_no_delete"}.issubset(triggers):
                    raise RuntimeError("metric alert history append-only triggers are missing")
            else:
                connection.execute("BEGIN IMMEDIATE")
                try:
                    connection.execute(
                        "CREATE TABLE metric_alert_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
                    )
                    connection.execute(
                        """
                        CREATE TABLE metric_alerts (
                            alert_id TEXT PRIMARY KEY,
                            series_key TEXT NOT NULL,
                            payload TEXT NOT NULL,
                            updated_at TEXT NOT NULL
                        )
                        """
                    )
                    connection.execute(
                        "CREATE INDEX metric_alerts_series_idx ON metric_alerts(series_key)"
                    )
                    connection.execute(
                        """
                        CREATE TABLE metric_alert_history (
                            sequence INTEGER PRIMARY KEY,
                            event_id TEXT NOT NULL UNIQUE,
                            alert_id TEXT NOT NULL,
                            payload TEXT NOT NULL,
                            record_sha256 TEXT NOT NULL,
                            previous_sha256 TEXT NOT NULL,
                            entry_sha256 TEXT NOT NULL
                        )
                        """
                    )
                    connection.execute(
                        """
                        CREATE TRIGGER metric_alerts_no_delete
                        BEFORE DELETE ON metric_alerts
                        BEGIN SELECT RAISE(ABORT, 'metric alert state cannot be deleted'); END
                        """
                    )
                    connection.execute(
                        """
                        CREATE TRIGGER metric_alert_history_no_update
                        BEFORE UPDATE ON metric_alert_history
                        BEGIN SELECT RAISE(ABORT, 'metric alert history is append-only'); END
                        """
                    )
                    connection.execute(
                        """
                        CREATE TRIGGER metric_alert_history_no_delete
                        BEFORE DELETE ON metric_alert_history
                        BEGIN SELECT RAISE(ABORT, 'metric alert history is append-only'); END
                        """
                    )
                    connection.execute(
                        "INSERT INTO metric_alert_meta(key,value) VALUES ('schema_version',?)",
                        (str(SCHEMA_VERSION),),
                    )
                    connection.commit()
                except Exception:
                    connection.rollback()
                    raise

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=10.0, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=10000")
        connection.execute("PRAGMA synchronous=FULL")
        return connection

    def _append_event(
        self,
        connection: sqlite3.Connection,
        *,
        alert_id: str,
        event_type: Literal[
            "opened", "repeated", "reopened", "acknowledged", "suppressed",
            "suppression_expired", "recovered", "baseline_superseded",
        ],
        from_status: str | None,
        to_status: str,
        occurred_at: datetime,
        actor_id: str | None = None,
        reason: str | None = None,
        observation_result_sha256: str | None = None,
        state: MetricAlert,
    ) -> AlertHistoryEvent:
        last = connection.execute(
            "SELECT sequence, entry_sha256 FROM metric_alert_history ORDER BY sequence DESC LIMIT 1"
        ).fetchone()
        sequence = 1 if last is None else int(last["sequence"]) + 1
        previous = GENESIS if last is None else str(last["entry_sha256"])
        payload = {
            "sequence": sequence,
            "alert_id": alert_id,
            "event_type": event_type,
            "from_status": from_status,
            "to_status": to_status,
            "occurred_at": occurred_at.isoformat(),
            "actor_id": actor_id,
            "reason": reason,
            "observation_result_sha256": observation_result_sha256,
            "state_sha256": _digest(state.model_dump(mode="json")),
        }
        record_hash = _digest(payload)
        event_id = _digest({"sequence": sequence, "payload": payload})
        entry_hash = _digest(
            {
                "schema_version": SCHEMA_VERSION,
                "sequence": sequence,
                "event_id": event_id,
                "record_sha256": record_hash,
                "previous_sha256": previous,
            }
        )
        connection.execute(
            """
            INSERT INTO metric_alert_history
            (sequence,event_id,alert_id,payload,record_sha256,previous_sha256,entry_sha256)
            VALUES (?,?,?,?,?,?,?)
            """,
            (
                sequence,
                event_id,
                alert_id,
                _canonical(payload).decode("utf-8"),
                record_hash,
                previous,
                entry_hash,
            ),
        )
        return AlertHistoryEvent(
            sequence=sequence,
            event_id=event_id,
            alert_id=alert_id,
            event_type=event_type,
            from_status=from_status,
            to_status=to_status,
            occurred_at=occurred_at,
            actor_id=actor_id,
            reason=reason,
            observation_result_sha256=observation_result_sha256,
            state_sha256=str(payload["state_sha256"]),
            record_sha256=record_hash,
            previous_sha256=previous,
            entry_sha256=entry_hash,
        )

    def _save_alert(self, connection: sqlite3.Connection, alert: MetricAlert) -> None:
        connection.execute(
            """
            INSERT INTO metric_alerts(alert_id,series_key,payload,updated_at)
            VALUES (?,?,?,?)
            ON CONFLICT(alert_id) DO UPDATE SET
                series_key=excluded.series_key,
                payload=excluded.payload,
                updated_at=excluded.updated_at
            """,
            (
                alert.alert_id,
                alert.series_key,
                _canonical(alert.model_dump(mode="json")).decode("utf-8"),
                alert.updated_at.isoformat(),
            ),
        )

    def record_anomaly(
        self,
        baseline: MetricBaseline,
        observation: MetricObservation,
        evaluation: MetricAnomalyEvaluation,
    ) -> MetricAlert:
        if evaluation.decision != "anomaly" or evaluation.alert_id is None:
            raise ValueError("only anomaly evaluations can open or update alerts")
        if evaluation.direction not in ("above", "below") or evaluation.severity is None or evaluation.confidence is None:
            raise ValueError("anomaly evaluation is missing direction, severity, or confidence")
        occurred_at = observation.observed_at
        with journal_write_lock(self.path), closing(self._connect()) as connection:
                connection.execute("BEGIN IMMEDIATE")
                try:
                    active_rows = connection.execute(
                        "SELECT payload FROM metric_alerts WHERE series_key=?",
                        (evaluation.series_key,),
                    ).fetchall()
                    for row in active_rows:
                        old = MetricAlert.model_validate_json(row["payload"])
                        if old.status != "recovered" and (
                            old.baseline_id != baseline.baseline_id
                            or old.baseline_version != baseline.version
                        ):
                            superseded = old.model_copy(
                                update={
                                    "status": "recovered",
                                    "last_seen": occurred_at,
                                    "recovery_reason": "baseline_superseded",
                                }
                            )
                            self._save_alert(connection, superseded)
                            self._append_event(
                                connection,
                                alert_id=old.alert_id,
                                event_type="baseline_superseded",
                                from_status=old.status,
                                to_status="recovered",
                                occurred_at=occurred_at,
                                reason="baseline_superseded",
                                observation_result_sha256=observation.metric_result.result_sha256,
                                state=superseded,
                            )
                    current_row = connection.execute(
                        "SELECT payload FROM metric_alerts WHERE alert_id=?",
                        (evaluation.alert_id,),
                    ).fetchone()
                    if current_row is None:
                        alert = MetricAlert(
                            alert_id=evaluation.alert_id,
                            series_key=evaluation.series_key,
                            metric_id=baseline.metric_id,
                            metric_version=baseline.metric_version,
                            metric_definition_sha256=baseline.metric_definition_sha256,
                            baseline_id=baseline.baseline_id,
                            baseline_version=baseline.version,
                            baseline_dataset_fingerprint=baseline.dataset_fingerprint,
                            baseline_evidence_id=baseline.evidence_id,
                            baseline_evidence_query_sha256=baseline.evidence_query_sha256,
                            baseline_evidence_result_sha256=baseline.evidence_result_sha256,
                            dataset_fingerprint=evaluation.dataset_fingerprint,
                            evidence_id=evaluation.evidence_id,
                            evidence_query_sha256=evaluation.evidence_query_sha256,
                            evidence_result_sha256=evaluation.evidence_result_sha256,
                            dimension_key_sha256=evaluation.dimension_key_sha256,
                            direction=evaluation.direction if evaluation.direction in ("above", "below") else "above",
                            severity=evaluation.severity if evaluation.severity is not None else "warning",
                            confidence=evaluation.confidence if evaluation.confidence is not None else "low",
                            status="open",
                            first_seen=occurred_at,
                            last_seen=occurred_at,
                            updated_at=occurred_at,
                            occurrence_count=1,
                            last_observation_result_sha256=observation.metric_result.result_sha256,
                        )
                        event_type: Literal["opened", "repeated", "reopened", "suppression_expired"] = "opened"
                        from_status: str | None = None
                    else:
                        current = MetricAlert.model_validate_json(current_row["payload"])
                        event_type = "reopened" if current.status == "recovered" else "repeated"
                        from_status = current.status
                        next_status: Literal["open", "acknowledged", "suppressed", "recovered"] = current.status
                        suppressed_until = current.suppressed_until
                        if current.status == "suppressed" and (
                            suppressed_until is None or occurred_at >= suppressed_until
                        ):
                            next_status = "open"
                            event_type = "suppression_expired"
                            from_status = "suppressed"
                            suppressed_until = None
                        elif (
                            current.last_observation_result_sha256
                            == observation.metric_result.result_sha256
                            and current.status != "recovered"
                        ):
                            connection.commit()
                            return current
                        if current.status == "recovered":
                            next_status = "open"
                        alert = current.model_copy(
                            update={
                                "dataset_fingerprint": evaluation.dataset_fingerprint,
                                "evidence_id": evaluation.evidence_id,
                                "evidence_query_sha256": evaluation.evidence_query_sha256,
                                "evidence_result_sha256": evaluation.evidence_result_sha256,
                                "direction": evaluation.direction if evaluation.direction in ("above", "below") else current.direction,
                                "severity": (
                                    "critical"
                                    if current.severity == "critical" or evaluation.severity == "critical"
                                    else "warning"
                                ),
                                "confidence": evaluation.confidence or current.confidence,
                                "status": next_status,
                                "last_seen": occurred_at,
                                "updated_at": occurred_at,
                                "occurrence_count": current.occurrence_count + 1,
                                "last_observation_result_sha256": observation.metric_result.result_sha256,
                                "acknowledged_by": (
                                    current.acknowledged_by if next_status == "acknowledged" else None
                                ),
                                "suppressed_until": (
                                    suppressed_until if next_status == "suppressed" else None
                                ),
                                "recovery_reason": None,
                            }
                        )
                    self._save_alert(connection, alert)
                    self._append_event(
                        connection,
                        alert_id=alert.alert_id,
                        event_type=event_type,
                        from_status=from_status,
                        to_status=alert.status,
                        occurred_at=occurred_at,
                        observation_result_sha256=observation.metric_result.result_sha256,
                        state=alert,
                    )
                    connection.commit()
                    return alert
                except Exception:
                    connection.rollback()
                    raise

    def record_recovery(
        self,
        evaluation: MetricAnomalyEvaluation,
        observation: MetricObservation,
    ) -> tuple[MetricAlert, ...]:
        if evaluation.decision != "normal":
            raise ValueError("only normal evaluations can recover alerts")
        recovered: list[MetricAlert] = []
        with journal_write_lock(self.path), closing(self._connect()) as connection:
                connection.execute("BEGIN IMMEDIATE")
                try:
                    rows = connection.execute(
                        "SELECT payload FROM metric_alerts WHERE series_key=?",
                        (evaluation.series_key,),
                    ).fetchall()
                    for row in rows:
                        current = MetricAlert.model_validate_json(row["payload"])
                        if current.status == "recovered":
                            continue
                        alert = current.model_copy(
                            update={
                                "status": "recovered",
                                "last_seen": observation.observed_at,
                                "updated_at": observation.observed_at,
                                "recovery_reason": "within_baseline",
                                "suppressed_until": None,
                            }
                        )
                        superseded = (
                            current.baseline_id != evaluation.baseline_id
                            or current.baseline_version != evaluation.baseline_version
                        )
                        event_type: Literal["recovered", "baseline_superseded"] = (
                            "baseline_superseded" if superseded else "recovered"
                        )
                        recovery_reason = "baseline_superseded" if superseded else "within_baseline"
                        alert = alert.model_copy(update={"recovery_reason": recovery_reason})
                        self._save_alert(connection, alert)
                        self._append_event(
                            connection,
                            alert_id=alert.alert_id,
                            event_type=event_type,
                            from_status=current.status,
                            to_status="recovered",
                            occurred_at=observation.observed_at,
                            reason=recovery_reason,
                            observation_result_sha256=observation.metric_result.result_sha256,
                            state=alert,
                        )
                        recovered.append(alert)
                    connection.commit()
                    return tuple(recovered)
                except Exception:
                    connection.rollback()
                    raise

    def acknowledge(
        self,
        alert_id: str,
        *,
        actor_id: str,
        occurred_at: datetime,
    ) -> MetricAlert:
        if not actor_id.strip() or len(actor_id) > 200 or occurred_at.tzinfo is None:
            raise ValueError("acknowledgement requires a bounded actor ID and aware timestamp")
        return self._transition(
            alert_id,
            target="acknowledged",
            event_type="acknowledged",
            actor_id=actor_id,
            occurred_at=occurred_at,
            reason=None,
        )

    def suppress(
        self,
        alert_id: str,
        *,
        actor_id: str,
        until: datetime,
        occurred_at: datetime,
        reason: str,
    ) -> MetricAlert:
        if (
            not actor_id.strip()
            or len(actor_id) > 200
            or not reason.strip()
            or len(reason) > 500
            or occurred_at.tzinfo is None
            or until.tzinfo is None
            or until <= occurred_at
        ):
            raise ValueError("suppression requires actor, reason, and a future aware expiry")
        return self._transition(
            alert_id,
            target="suppressed",
            event_type="suppressed",
            actor_id=actor_id,
            occurred_at=occurred_at,
            reason=reason,
            suppressed_until=until,
        )

    def _transition(
        self,
        alert_id: str,
        *,
        target: Literal["acknowledged", "suppressed"],
        event_type: Literal["acknowledged", "suppressed"],
        actor_id: str,
        occurred_at: datetime,
        reason: str | None,
        suppressed_until: datetime | None = None,
    ) -> MetricAlert:
        with journal_write_lock(self.path), closing(self._connect()) as connection:
                connection.execute("BEGIN IMMEDIATE")
                try:
                    row = connection.execute(
                        "SELECT payload FROM metric_alerts WHERE alert_id=?",
                        (alert_id,),
                    ).fetchone()
                    if row is None:
                        raise KeyError("metric alert does not exist")
                    current = MetricAlert.model_validate_json(row["payload"])
                    if current.status == "recovered":
                        raise ValueError("recovered alerts cannot be acknowledged or suppressed")
                    alert = current.model_copy(
                        update={
                            "status": target,
                            "acknowledged_by": actor_id if target == "acknowledged" else None,
                            "suppressed_until": suppressed_until,
                            "updated_at": occurred_at,
                        }
                    )
                    self._save_alert(connection, alert)
                    self._append_event(
                        connection,
                        alert_id=alert_id,
                        event_type=event_type,
                        from_status=current.status,
                        to_status=target,
                        occurred_at=occurred_at,
                        actor_id=actor_id,
                        reason=reason,
                        state=alert,
                    )
                    connection.commit()
                    return alert
                except Exception:
                    connection.rollback()
                    raise

    def get_alert(self, alert_id: str) -> MetricAlert | None:
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT payload FROM metric_alerts WHERE alert_id=?",
                (alert_id,),
            ).fetchone()
        return None if row is None else MetricAlert.model_validate_json(row["payload"])

    def list_alerts(
        self,
        *,
        statuses: tuple[str, ...] = ("open", "acknowledged", "suppressed", "recovered"),
    ) -> tuple[MetricAlert, ...]:
        if not statuses or any(
            item not in {"open", "acknowledged", "suppressed", "recovered"} for item in statuses
        ):
            raise ValueError("alert status filter is invalid")
        placeholders = ",".join("?" for _ in statuses)
        with closing(self._connect()) as connection:
            rows = connection.execute(
                f"SELECT payload FROM metric_alerts WHERE json_extract(payload,'$.status') IN ({placeholders}) ORDER BY updated_at DESC",
                statuses,
            ).fetchall()
        return tuple(MetricAlert.model_validate_json(row["payload"]) for row in rows)

    def history(self, alert_id: str) -> tuple[AlertHistoryEvent, ...]:
        with closing(self._connect()) as connection:
            rows = connection.execute(
                "SELECT sequence,event_id,payload,record_sha256,previous_sha256,entry_sha256 "
                "FROM metric_alert_history WHERE alert_id=? ORDER BY sequence",
                (alert_id,),
            ).fetchall()
        events: list[AlertHistoryEvent] = []
        for row in rows:
            payload = json.loads(row["payload"])
            events.append(
                AlertHistoryEvent(
                    sequence=int(row["sequence"]),
                    event_id=str(row["event_id"]),
                    alert_id=alert_id,
                    event_type=payload["event_type"],
                    from_status=payload["from_status"],
                    to_status=payload["to_status"],
                    occurred_at=datetime.fromisoformat(payload["occurred_at"]),
                    actor_id=payload["actor_id"],
                    reason=payload["reason"],
                    observation_result_sha256=payload["observation_result_sha256"],
                    state_sha256=payload["state_sha256"],
                    record_sha256=str(row["record_sha256"]),
                    previous_sha256=str(row["previous_sha256"]),
                    entry_sha256=str(row["entry_sha256"]),
                )
            )
        return tuple(events)

    def verify(self) -> AlertStoreVerificationReport:
        with closing(self._connect()) as connection:
            alert_rows = connection.execute(
                "SELECT alert_id,series_key,payload FROM metric_alerts"
            ).fetchall()
            rows = connection.execute(
                "SELECT sequence,event_id,alert_id,payload,record_sha256,previous_sha256,entry_sha256 "
                "FROM metric_alert_history ORDER BY sequence"
            ).fetchall()
        try:
            history_alert_ids = {str(row["alert_id"]) for row in rows}
            latest_state_hashes: dict[str, str] = {}
            for row in rows:
                payload = json.loads(row["payload"])
                latest_state_hashes[str(row["alert_id"])] = str(payload["state_sha256"])
            state_ids: set[str] = set()
            for alert_row in alert_rows:
                alert = MetricAlert.model_validate_json(alert_row["payload"])
                alert_id = str(alert_row["alert_id"])
                if alert.alert_id != alert_id or alert.series_key != alert_row["series_key"]:
                    return AlertStoreVerificationReport(False, 0, "current alert key mismatch")
                if latest_state_hashes.get(alert_id) != _digest(alert.model_dump(mode="json")):
                    return AlertStoreVerificationReport(False, 0, "current alert state digest mismatch")
                state_ids.add(alert_id)
            if state_ids != history_alert_ids:
                return AlertStoreVerificationReport(False, 0, "alert state/history identity mismatch")
        except (ValueError, KeyError, TypeError) as exc:
            return AlertStoreVerificationReport(False, 0, f"invalid alert state or history payload: {exc}")

        previous = GENESIS
        for expected, row in enumerate(rows, start=1):
            try:
                if int(row["sequence"]) != expected:
                    return AlertStoreVerificationReport(False, expected - 1, "non-contiguous history sequence")
                if str(row["previous_sha256"]) != previous:
                    return AlertStoreVerificationReport(False, expected - 1, "history predecessor mismatch")
                payload = json.loads(row["payload"])
                if _digest(payload) != row["record_sha256"]:
                    return AlertStoreVerificationReport(False, expected - 1, "history record digest mismatch")
                event_id = _digest({"sequence": expected, "payload": payload})
                if event_id != row["event_id"]:
                    return AlertStoreVerificationReport(False, expected - 1, "history event ID mismatch")
                entry = _digest(
                    {
                        "schema_version": SCHEMA_VERSION,
                        "sequence": expected,
                        "event_id": event_id,
                        "record_sha256": row["record_sha256"],
                        "previous_sha256": previous,
                    }
                )
                if entry != row["entry_sha256"]:
                    return AlertStoreVerificationReport(False, expected - 1, "history entry digest mismatch")
                previous = entry
            except (ValueError, KeyError, TypeError) as exc:
                return AlertStoreVerificationReport(False, expected - 1, f"invalid history record: {exc}")
        return AlertStoreVerificationReport(True, len(rows))

    def backup(self, destination: str | Path) -> JournalBackupReport:
        report = self.verify()
        if not report.valid:
            raise ValueError(f"cannot back up invalid metric alert history: {report.error}")
        return create_verified_backup(
            self.path,
            destination,
            verify=lambda path: SQLiteMetricAlertStore(path).verify(),
            table_name="metric_alert_history",
        )


class MetricAlertManager:
    """Evaluate governed metric observations and persist advisory alert transitions."""

    def __init__(self, store: SQLiteMetricAlertStore) -> None:
        self.store = store

    def evaluate(
        self,
        baseline: MetricBaseline,
        observation: MetricObservation,
    ) -> MetricAnomalyEvaluation:
        evaluation = evaluate_metric_anomaly(baseline, observation)
        if evaluation.decision == "anomaly":
            self.store.record_anomaly(baseline, observation, evaluation)
        elif evaluation.decision == "normal":
            self.store.record_recovery(evaluation, observation)
        return evaluation

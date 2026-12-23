"""Shared application service used by the REST, CLI, and MCP interfaces."""
from __future__ import annotations

import math
import os
import re
from pathlib import Path
from typing import TYPE_CHECKING, cast

from d2d.connectors.base import DataSource
from d2d.connectors.duckdb import DuckDBConnector
from d2d.core.contracts import Confidence, Decision, DecisionClaim, DecisionTrace, Evidence
from d2d.core.decision_trace_store import SQLiteDecisionTraceStore
from d2d.core.evidence_store import SQLiteEvidenceStore
from d2d.core.isolated_query_executor import IsolatedDuckDBQueryExecutor
from d2d.core.journal_rotation_coordinator import load_verified_trusted_checkpoints
from d2d.core.model_planning import ModelBackedQueryPlanner, ModelProviderIdentity
from d2d.core.ollama_provider import OllamaStructuredPlanProvider
from d2d.core.query_planning import QueryExecutor, QueryPlanner, QueryPlanningRuntime
from d2d.core.runtime import (
    DecisionPlan,
    DecisionPolicy,
    DecisionRuntime,
    DeterministicPlanner,
)
from d2d.core.semantic_planning import RuleBasedSemanticPlanner
from d2d.core.sql_executor import DuckDBQueryExecutor
from d2d.protocols import (
    Clock,
    EventSink,
    EvidenceStore,
    EvidenceVerification,
    QueryHistoryStore,
    TraceStore,
    TraceVerification,
)
from d2d.query_history import QueryHistoryItem, SQLiteQueryHistoryStore
from d2d.runtime_services import LoggingEventSink, SystemClock
from d2d.validation import validate_postgres_lease_seconds

if TYPE_CHECKING:
    from d2d.storage import PostgresStorageAdapters


class CopilotService:
    """One bounded query runtime with a durable, operator-configurable question history."""

    def __init__(
        self,
        *,
        source: DataSource,
        executor: QueryExecutor,
        evidence_store: EvidenceStore,
        planner: QueryPlanner,
        source_id: str,
        history_store: QueryHistoryStore,
        trace_store: TraceStore,
        clock: Clock | None = None,
        event_sink: EventSink | None = None,
        close_source: bool = True,
        close_history_store: bool = True,
        postgres_storage: PostgresStorageAdapters | None = None,
        authorization_audit_path: str | None = None,
    ) -> None:
        self._source = source
        self._source_id = source_id
        self._history_store = history_store
        self._evidence_store = evidence_store
        self._trace_store = trace_store
        self._planner = planner
        self._clock = clock or SystemClock()
        self._event_sink = event_sink or LoggingEventSink(self._clock)
        self._close_source = close_source
        self._close_history_store = close_history_store
        self._postgres_storage = postgres_storage
        evidence_store_path = getattr(evidence_store, "path", None)
        self._authorization_audit_path = authorization_audit_path or evidence_store_path
        self._runtime = QueryPlanningRuntime(
            source_id=source_id,
            data_source=source,
            executor=executor,
            evidence_store=evidence_store,
            clock=self._clock,
            event_sink=self._event_sink,
        )

    @property
    def authorization_audit_path(self) -> str | None:
        """Return the host-owned per-tenant path used for authorization auditing."""
        return self._authorization_audit_path

    async def query(
        self,
        question: str,
        *,
        max_rows: int | None = None,
        max_output_bytes: int | None = None,
        max_execution_seconds: float | None = None,
    ) -> dict[str, object]:
        """Execute one natural-language query and return its evidence metadata."""
        result = await self._runtime.run(
            question,
            self._planner,
            max_rows=max_rows,
            max_output_bytes=max_output_bytes,
            max_execution_seconds=max_execution_seconds,
        )
        response: dict[str, object] = {
            "question": question,
            "columns": list(result.result.columns),
            "rows": [[_json_value(value) for value in row] for row in result.result.rows],
            "truncated": result.result.truncated,
            "sql": result.query.sql,
            "parameter_count": len(result.query.parameters),
            "evidence_id": result.evidence_id,
            "evidence_sequence": result.evidence_sequence,
            "schema_fingerprint": result.query.schema_fingerprint,
            "semantic_fingerprint": result.query.semantic_fingerprint,
            "planner_reference": result.planner_reference,
            "prompt_sha256": result.prompt_sha256,
            "created_at": self._clock.now().isoformat(),
        }
        try:
            self._history_store.append(
                QueryHistoryItem(
                    question=question,
                    evidence_id=result.evidence_id,
                    evidence_sequence=result.evidence_sequence,
                    schema_fingerprint=result.query.schema_fingerprint,
                    planner_reference=result.planner_reference,
                    created_at=str(response["created_at"]),
                )
            )
        except Exception as exc:
            self._event_sink.emit(
                "query_history_persistence_failed",
                component="query_history_store",
                error=exc,
            )
            raise
        return response

    def decide(
        self, *, question: str, evidence_id: str,
        decision: dict[str, object], claims: list[dict[str, object]],
    ) -> dict[str, object]:
        """Persist a human-authored proposal only after evidence and policy verification.

        This endpoint deliberately does not synthesize recommendations from query rows.
        The caller supplies the proposal; the runtime verifies its evidence references,
        current schema provenance, numeric fact grounding, and fail-closed policy.
        """
        from pydantic import ValidationError

        if not question.strip() or not evidence_id.strip():
            raise ValueError("question and evidence_id must not be empty")
        history_limit = (
            min(1_000, self._history_store.max_records)
            if self._history_store.max_records is not None
            else 1_000
        )
        if not any(
            item.evidence_id == evidence_id and item.question == question
            for item in self._history_store.list(limit=history_limit)
        ):
            raise ValueError("evidence_id is not associated with this exact query in local history")
        try:
            proposal = Decision.model_validate(decision)
            claim_items = tuple(DecisionClaim.model_validate(item) for item in claims)
            plan = DecisionPlan(decision=proposal, claims=claim_items)
        except (ValidationError, TypeError) as exc:
            raise ValueError("invalid decision proposal") from exc
        if proposal.evidence_ids != (evidence_id,):
            raise ValueError("proposal must reference exactly the submitted evidence_id")
        policy = DecisionPolicy(
            policy_id="human-authored-proposal",
            version="1",
            allowed_confidence=(Confidence.LOW, Confidence.MEDIUM),
            reject_truncated_evidence=True,
            require_reversal_conditions=True,
            require_alternatives=True,
        )
        runtime = DecisionRuntime(
            evidence_store=self._evidence_store,
            trace_store=self._trace_store,
            policy=policy,
            clock=self._clock,
            event_sink=self._event_sink,
        )
        result = runtime.run(
            question=question,
            evidence_ids=(evidence_id,),
            planner=DeterministicPlanner(plan_template=plan),
            expected_schema_fingerprints={
                self._source_id: self._source.snapshot().fingerprint,
            },
        )
        return {
            "trace": result.trace.model_dump(mode="json"),
            "sequence": result.sequence,
            "policy": {
                "reference": result.policy_report.policy_reference,
                "allowed": result.policy_report.allowed,
                "violations": list(result.policy_report.violations),
            },
            "proposal_origin": "caller_supplied",
        }

    def schema(self) -> dict[str, object]:
        snapshot = self._source.snapshot()
        return {
            "fingerprint": snapshot.fingerprint,
            "tables": [
                {
                    "catalog": table.table.catalog,
                    "schema": table.table.schema,
                    "name": table.table.name,
                    "type": table.table.table_type,
                    "columns": [
                        {
                            "name": column.name,
                            "type": column.data_type,
                            "nullable": column.nullable,
                        }
                        for column in table.columns
                    ],
                }
                for table in snapshot.tables
            ],
        }

    def history(self, *, limit: int = 100) -> list[dict[str, object]]:
        retention_limit = self._history_store.max_records
        effective_limit = min(limit, retention_limit) if retention_limit is not None else limit
        return [item.as_dict() for item in self._history_store.list(limit=effective_limit)]

    def traces(self, *, limit: int = 100) -> list[dict[str, object]]:
        """Return verified trace summaries; an empty list means no decisions were traced."""
        return [
            {
                "trace_id": trace.trace_id,
                "question": trace.question,
                "action": trace.decision.action,
                "confidence": trace.decision.confidence.value,
                "created_at": trace.created_at.isoformat(),
                "evidence_count": len(trace.evidence),
                "trace_sha256": trace.trace_sha256,
            }
            for trace in self._trace_store.list(
                limit=limit, evidence_store=self._evidence_store
            )
        ]

    def trace(self, trace_id: str) -> dict[str, object] | None:
        """Retrieve a trace only after verifying its journal and linked evidence."""
        try:
            trace = self._trace_store.replay(
                trace_id, evidence_store=self._evidence_store
            )
        except KeyError:
            return None
        return trace.model_dump(mode="json")

    def get_evidence(self, evidence_id: str) -> Evidence | None:
        """Return one immutable evidence record by ID."""
        if not evidence_id.strip():
            raise ValueError("evidence_id must not be empty")
        return self._evidence_store.get(evidence_id)

    def verify_evidence(self) -> EvidenceVerification:
        """Verify the complete evidence journal and return its integrity report."""
        return self._evidence_store.verify()

    def get_trace(self, trace_id: str) -> DecisionTrace | None:
        """Return a trace only after verifying its journal and linked evidence."""
        if not trace_id.strip():
            raise ValueError("trace_id must not be empty")
        try:
            return self._trace_store.replay(
                trace_id, evidence_store=self._evidence_store
            )
        except KeyError:
            return None

    def verify_traces(self) -> TraceVerification:
        """Verify the trace journal and every linked evidence reference."""
        return self._trace_store.verify(evidence_store=self._evidence_store)

    def readiness(self) -> dict[str, object]:
        """Report whether the catalog and durable journals can serve requests.

        This is a lightweight dependency check, distinct from process liveness.
        It deliberately avoids full hash-chain scans on every probe; integrity
        verification belongs in explicit audit, backup, and restore operations.
        Details are categorical and do not expose paths or payloads.
        """
        checks: dict[str, str] = {}
        try:
            self._source.snapshot()
            checks["catalog"] = "ok"
        except Exception:
            checks["catalog"] = "unavailable"
        try:
            self._evidence_store.count()
            checks["evidence_journal"] = "ok"
        except Exception:
            checks["evidence_journal"] = "unavailable"
        try:
            self._trace_store.count()
            checks["decision_trace_journal"] = "ok"
        except Exception:
            checks["decision_trace_journal"] = "unavailable"
        if (
            isinstance(self._planner, ModelBackedQueryPlanner)
            and isinstance(self._planner.provider, OllamaStructuredPlanProvider)
        ):
            checks["model_provider"] = (
                "ok" if self._planner.provider.is_ready() else "unavailable"
            )
        ready = all(value == "ok" for value in checks.values())
        return {"status": "ready" if ready else "not_ready", "checks": checks}

    def rotate_paired_journals(self) -> object:
        """Run one fenced PostgreSQL journal rotation as an explicit maintenance action."""
        if self._postgres_storage is None:
            raise RuntimeError(
                "paired PostgreSQL journal rotation requires storage_backend='postgres'"
            )
        return self._postgres_storage.rotate_paired_journals()

    def close(self) -> None:
        """Close the owned DuckDB catalog connection."""
        if self._close_source and isinstance(self._source, DuckDBConnector):
            self._source.close()
        if self._close_history_store:
            self._history_store.close()


def _database_path_identity(
    value: str,
    *,
    name: str,
    must_exist: bool,
    allow_memory: bool = False,
) -> tuple[object, ...]:
    """Resolve a database path and identify existing hard-link aliases."""
    if value == ":memory:":
        if allow_memory:
            return ("memory", name)
        raise ValueError(f"{name} must use a persistent file path")
    if not value or value != value.strip():
        raise ValueError(f"{name} path must not be empty or contain surrounding whitespace")

    path = Path(value).expanduser()
    if path.exists():
        if not path.is_file():
            raise ValueError(f"{name} path must be a regular file")
    elif must_exist:
        raise ValueError(f"{name} catalog file does not exist")

    parent = path.parent
    while not parent.exists() and parent != parent.parent:
        parent = parent.parent
    if not parent.is_dir():
        raise ValueError(f"{name} parent path must be a directory")

    try:
        resolved = path.resolve(strict=False)
        if path.exists():
            file_stat = path.stat()
            return ("inode", file_stat.st_dev, file_stat.st_ino)
    except (OSError, RuntimeError) as exc:
        raise ValueError(f"{name} path cannot be resolved safely") from exc
    return ("path", os.path.normcase(str(resolved)))


def _validate_service_paths(
    *,
    catalog_path: str,
    evidence_path: str,
    history_path: str,
    trace_path: str,
) -> None:
    """Reject database aliases before opening DuckDB or creating SQLite files."""
    identities = (
        _database_path_identity(
            catalog_path, name="catalog", must_exist=True, allow_memory=True
        ),
        _database_path_identity(evidence_path, name="evidence database", must_exist=False),
        _database_path_identity(history_path, name="query-history database", must_exist=False),
        _database_path_identity(trace_path, name="decision-trace database", must_exist=False),
    )
    if len(set(identities)) != len(identities):
        raise ValueError(
            "catalog, evidence, query-history, and decision-trace paths must be distinct files"
        )


def build_service_with_adapters(
    *,
    source: DataSource,
    executor: QueryExecutor,
    evidence_store: EvidenceStore,
    planner: QueryPlanner,
    source_id: str,
    history_store: QueryHistoryStore,
    trace_store: TraceStore,
    clock: Clock | None = None,
    event_sink: EventSink | None = None,
    close_source: bool = False,
    close_history_store: bool = False,
    postgres_storage: PostgresStorageAdapters | None = None,
) -> CopilotService:
    """Assemble the orchestration service from explicit structural adapters.

    This factory performs no database creation or vendor-specific setup. The
    caller owns construction and lifecycle of supplied adapters by default.
    Set close_source/close_history_store only when ownership is transferred.
    """
    if not source_id.strip():
        raise ValueError("source_id must not be empty")
    return CopilotService(
        source=source,
        executor=executor,
        evidence_store=evidence_store,
        planner=planner,
        source_id=source_id,
        history_store=history_store,
        trace_store=trace_store,
        clock=clock,
        event_sink=event_sink,
        close_source=close_source,
        close_history_store=close_history_store,
        postgres_storage=postgres_storage,
        authorization_audit_path=evidence_path,
    )


def build_service(
    *,
    catalog_path: str,
    evidence_path: str = "d2d-evidence.sqlite",
    history_path: str = "d2d-history.sqlite",
    history_max_records: int | None = None,
    trace_path: str | Path | None = None,
    journal_archive_dir: str | Path | None = None,
    provider: str = "rules",
    model: str = "qwen3:8b",
    ollama_timeout_seconds: float = 30.0,
    isolated_worker: bool = False,
    sandbox_image: str | None = None,
    storage_backend: str = "sqlite",
    postgres_dsn: str | None = None,
    postgres_tenant_id: str | None = None,
    postgres_lease_seconds: int = 30,
    clock: Clock | None = None,
    event_sink: EventSink | None = None,
) -> CopilotService:
    """Build the read-only query pipeline with an explicit, fail-closed storage profile."""
    if history_max_records is not None and history_max_records < 1:
        raise ValueError("history_max_records must be positive when configured")
    if storage_backend not in {"sqlite", "postgres"}:
        raise ValueError("storage_backend must be 'sqlite' or 'postgres'")
    if storage_backend == "postgres":
        if not isinstance(postgres_dsn, str) or not postgres_dsn.strip():
            raise ValueError("PostgreSQL storage requires a non-empty server-side DSN")
        if not isinstance(postgres_tenant_id, str) or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", postgres_tenant_id
        ):
            raise ValueError("PostgreSQL storage requires a valid trusted tenant ID")
        postgres_lease_seconds = validate_postgres_lease_seconds(postgres_lease_seconds)
    elif postgres_dsn is not None or postgres_tenant_id is not None:
        raise ValueError("PostgreSQL DSN and tenant ID require storage_backend='postgres'")
    if isolated_worker and os.name != "posix":
        raise ValueError("isolated query workers require a POSIX platform")
    if isolated_worker and catalog_path == ":memory:":
        raise ValueError("isolated query workers require a persistent catalog file")
    if sandbox_image is not None and not isolated_worker:
        raise ValueError("Docker sandbox requires --isolated-worker")
    if not math.isfinite(ollama_timeout_seconds) or not 0.1 <= ollama_timeout_seconds <= 120:
        raise ValueError("Ollama timeout must be finite and between 0.1 and 120 seconds")
    if trace_path is None:
        evidence_candidate = Path(evidence_path)
        trace_path = str(
            Path("d2d-traces.sqlite")
            if evidence_candidate == Path("d2d-evidence.sqlite")
            else evidence_candidate.with_name("d2d-traces.sqlite")
        )
    else:
        trace_path = str(trace_path)
    _validate_service_paths(
        catalog_path=catalog_path,
        evidence_path=evidence_path,
        history_path=history_path,
        trace_path=trace_path,
    )
    if provider == "rules":
        planner: QueryPlanner = RuleBasedSemanticPlanner()
    elif provider == "ollama":
        planner = ModelBackedQueryPlanner(
            provider=OllamaStructuredPlanProvider(
                model=model, timeout_seconds=ollama_timeout_seconds
            ),
            provider_identity=ModelProviderIdentity(
                provider="ollama", model=model, revision=f"local-tag-{model}",
            ),
        )
    else:
        raise ValueError("provider must be 'rules' or 'ollama'")
    source = DuckDBConnector(catalog_path)
    history_store: SQLiteQueryHistoryStore | None = None
    postgres_storage: PostgresStorageAdapters | None = None
    try:
        source.open()
        executor = (
            IsolatedDuckDBQueryExecutor(catalog_path, container_image=sandbox_image)
            if isolated_worker
            else DuckDBQueryExecutor(catalog_path)
        )
        if storage_backend == "postgres":
            from d2d.storage import create_postgres_storage_adapters

            postgres_storage = create_postgres_storage_adapters(
                postgres_dsn or "",
                tenant_id=postgres_tenant_id or "",
                max_history_records=history_max_records,
                lease_seconds=postgres_lease_seconds,
                artifact_root=(
                    Path(journal_archive_dir) / "postgres-artifacts"
                    if journal_archive_dir is not None
                    else Path(evidence_path).with_name("postgres-artifacts")
                ),
            )
            from d2d.storage.postgres_migration import verify_postgres_runtime_sources

            verify_postgres_runtime_sources(
                evidence_path,
                trace_path,
                history_path,
                store=postgres_storage.store,
                token=postgres_storage.current_token(),
            )
            return build_service_with_adapters(
                source=source,
                executor=executor,
                evidence_store=postgres_storage.evidence_store,
                planner=planner,
                source_id="analytics-catalog",
                history_store=postgres_storage.history_store,
                trace_store=postgres_storage.trace_store,
                clock=clock,
                event_sink=event_sink,
                close_source=True,
                close_history_store=True,
                postgres_storage=postgres_storage,
            )

        evidence_exists = Path(evidence_path).is_file()
        trace_exists = Path(trace_path).is_file()
        if evidence_exists != trace_exists:
            raise RuntimeError(
                "service startup requires both Evidence and DecisionTrace journals; "
                "refusing one-sided bootstrap"
            )
        history_store = SQLiteQueryHistoryStore(history_path, max_records=history_max_records)
        # Bootstrap only a brand-new pair of SQLite schemas. Trust is established
        # below from the independently verified archive chain before use.
        SQLiteEvidenceStore(evidence_path)
        SQLiteDecisionTraceStore(trace_path)
        evidence_checkpoint, trace_checkpoint = load_verified_trusted_checkpoints(
            evidence_path,
            trace_path,
            journal_archive_dir,
        )
        evidence_store = SQLiteEvidenceStore(
            evidence_path, trusted_checkpoint=evidence_checkpoint
        )
        trace_store = SQLiteDecisionTraceStore(
            trace_path, trusted_checkpoint=trace_checkpoint
        )
        return build_service_with_adapters(
            source=source,
            executor=executor,
            evidence_store=evidence_store,
            planner=planner,
            source_id="analytics-catalog",
            history_store=history_store,
            trace_store=trace_store,
            clock=clock,
            event_sink=event_sink,
            close_source=True,
            close_history_store=True,
        )
    except BaseException:
        try:
            if postgres_storage is not None:
                postgres_storage.close()
            if history_store is not None:
                history_store.close()
        finally:
            source.close()
        raise


def _json_value(value: object) -> object:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, tuple):
        return [_json_value(item) for item in cast(tuple[object, ...], value)]
    if isinstance(value, list):
        return [_json_value(item) for item in cast(list[object], value)]
    return str(value)

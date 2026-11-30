# Non-worker subsystem failure monitoring

The existing **d2d doctor --watch** monitor can tail the optional application JSONL event file configured with **--worker-event-log**. The historical option name is retained for compatibility; the file now accepts both isolated-worker failures and the non-worker subsystem events listed below. The monitor opens it read-only and forwards only normalized allowlisted failures.

## Versioned event contract

Subsystem records use schema version 1 and contain a UTC timestamp, stable event code, severity, component code, and (when allowlisted) exception class name. The event producer never serializes exception text or arbitrary context.

| Event | Severity | Component | Meaning / operator response |
|---|---|---|---|
| provider_unavailable | warning | ollama_provider | Local provider could not be reached or returned an HTTP failure; inspect Ollama service status and configured model availability |
| provider_timeout | warning | ollama_provider | Provider exceeded its bounded request deadline; inspect local model load and host capacity |
| provider_malformed_response | critical | ollama_provider | Provider returned an invalid, incomplete, or oversized structured response; preserve the event and investigate provider/model compatibility |
| catalog_open_failed | critical | duckdb_catalog | Read-only catalog open failed; inspect operator-controlled path, permissions, filesystem health, and DuckDB compatibility |
| catalog_validation_failed | critical | duckdb_catalog | Catalog discovery or schema validation failed; inspect the catalog and its supported schema without modifying source data |
| evidence_persistence_failed | critical | evidence_store | Evidence append failed; inspect disk capacity, SQLite contention, and journal integrity before retrying |
| decision_trace_persistence_failed | critical | decision_trace_store | DecisionTrace append failed; inspect disk capacity, SQLite contention, evidence references, and journal integrity |
| query_history_persistence_failed | warning | query_history_store | Query-history append failed; inspect disk capacity, SQLite contention, and configured history storage |

Worker failures retain their existing event codes and metadata contract. Event code and component allowlists are deliberately finite; unknown codes, unknown components, invalid schema versions, malformed timestamps, oversized lines, and unrecognized error types are rejected or omitted.

## Source coverage and boundaries

- **Provider:** generation-time unavailable, timeout, and malformed-response failures are emitted. Readiness probes that return false are not emitted as failures; they are expected dependency checks and may run frequently.
- **Catalog:** DuckDB open failures and schema snapshot/discovery failures are emitted. The event contains no database path, table name, or catalog content.
- **Persistence:** the Evidence, DecisionTrace, and query-history append call sites emit stable failure events and re-raise the original exception. No raw SQL, question, evidence, trace payload, or exception message is included.
- **Background work:** the current application has no scheduled ingestion or background maintenance writer. If such a job is introduced, it must emit a versioned allowlisted event and add deterministic failure/redaction coverage before being enabled.
- **Service lifecycle:** Linux REST process supervision emits version-1 lifecycle records to stderr/journald and, when --worker-event-log is configured, to the same owner-only JSONL sink. The JSONL form contains only a stable event code, UTC timestamp, derived severity, runtime_supervisor component, and allowlisted signal/exit/deadline metadata. It excludes command arguments, executable paths, environment values, credentials, raw exception messages, and child output. If the optional sink becomes unavailable, stderr/journald remains the fallback and process supervision continues unchanged. macOS/Windows service-manager behavior remains a separate platform scope (#153).

Expected model abstention and caller cancellation are not operational failures and must not be reported as provider outages. The events do not prove semantic correctness, successful inference, customer deployment acceptance, or durable delivery.

## Configure and operate

Configure the same owner-only event file for the application and monitor, as described in [the storage monitor runbook](storage-monitor.md):

    d2d serve --isolated-worker --worker-event-log /var/lib/d2d/worker-events.jsonl
    d2d doctor --watch \
      --worker-event-log /var/lib/d2d/worker-events.jsonl \
      --worker-event-interval-seconds 1

The existing optional alert dispatcher accepts subsystem and supervisor failure codes and sends only the event code, derived severity, UTC notification timestamp, component, and bounded allowlisted metadata. Graceful shutdown and ordinary startup records remain local JSONL/journald evidence; critical startup/cleanup/forced-termination failures and abnormal child exits can be forwarded when the dispatcher is explicitly configured. See [external operational alerts](external-alerts.md) for HTTPS destination allowlisting, bounded queue/retries, deduplication, and best-effort delivery semantics.

The JSONL sink is bounded and rotating (1 MiB plus two backups) with owner-only permissions. Monitoring is read-only and best-effort: events can be lost when the file rotates before polling, the process exits, or the alert queue is full. There is no durable cursor, replay queue, exactly-once guarantee, or implicit network path. Keep local journald/JSONL records as the operational evidence source.

Never respond to a persistence or disk-pressure event by deleting journal rows, resetting a sequence, rewriting hashes, or enabling journal pruning. Use the verified journal backup/restore and integrity workflows; preserve the original database and archive evidence during investigation.

# Spec 0028: Provider-neutral incremental source contract

- Status: Implemented in branch \`feat/issue-509-incremental-source-contract\`; pending review and exact-head validation.
- Date: 2026-12-26
- Issue: #509
- Depends on: D2D-01 canonical schema/snapshot identity, #512 field-level provenance, #515 report evidence references.

## 1. Decision

Publish one provider-neutral structural protocol for sources that expose bounded full and/or incremental reads. Keep provider SDKs, credentials, tenant authorization, scheduling, persistence, and concrete connector implementations outside this contract.

The existing \`DataSource\` protocol remains the metadata-discovery contract. \`IncrementalSource\` composes that protocol with explicit source identity/capabilities, deterministic source snapshots, and asynchronous page reads.

## 2. Source identity and capabilities

\`SourceIdentity\` declares a stable non-secret \`source_id\`, \`provider_id\`, \`provider_version\`, and documentation/reference value. It must not contain credentials, access tokens, connection strings, or raw provider responses.

\`SourceCapabilities\` explicitly declares:

- Full and incremental read support.
- Pagination and idempotent replay guarantees.
- Correction and deletion/tombstone support.
- Schema-evolution support.
- Maximum page size, maximum request timeout, and optional per-minute rate limit.

Incremental reads require idempotency. Corrections and deletions require incremental-read support. A source may advertise full-only, incremental-only, or both; consumers must not infer unsupported capabilities.

## 3. Deterministic schema and snapshot identity

\`SourceSnapshot\` binds \`SourceIdentity\`, the existing \`SchemaSnapshot\`, a source watermark, and an aware creation timestamp.

\`source_snapshot_digest\` computes \`snapshot_id\` as SHA-256 over canonical JSON containing:

- \`source_id\`
- \`provider_id\`
- \`provider_version\`
- \`schema_fingerprint\`
- \`watermark\`

Creation time is intentionally excluded so repeated discovery of an unchanged source/schema/watermark produces the same identity. A schema or watermark change produces a different snapshot ID. A cursor is valid only for the exact source ID, snapshot ID, and schema fingerprint that issued it.

## 4. Read requests, pagination and replay

\`SourceReadRequest\` binds every page to source, snapshot, schema fingerprint, read mode, page size, timeout, request ID, and idempotency key.

- A first full read has no cursor or incremental watermark.
- A first incremental read supplies a watermark or source-owned checkpoint cursor.
- A subsequent page supplies the opaque cursor returned by the prior page.
- A retry of the same page reuses the same request and idempotency key.
- \`for_next_page\` creates a new page request and deterministic page-scoped request/idempotency identifiers.
- A cursor from another source, snapshot, schema, or page sequence is rejected before the adapter is called.

\`SourceCursor.token\` is opaque and omitted from repr. Logs and provenance use its SHA-256 digest, never the token itself.

\`SourceReadPage\` echoes source/snapshot/schema/request/idempotency identity and page sequence. \`has_more=True\` requires a cursor for exactly the next sequence; a terminal page cannot expose a cursor. Record IDs must be unique within a page, and the conformance helper rejects duplicates across pages.

## 5. Changes, corrections, deletions and late events

\`SourceRecordChange\` models \`upsert\`, \`correction\`, and \`delete\`:

- Upserts and corrections carry a detached JSON-compatible payload.
- Corrections carry the previous record version.
- Deletions are tombstones: they carry a previous version and no payload.
- \`effective_at\` and \`observed_at\` are separate timezone-aware timestamps. A late-arriving correction may have an effective time earlier than its observation time; the contract preserves both and does not reorder or discard it.

Payload mappings are copied and frozen at the boundary. Non-finite numbers and non-JSON values are rejected.

## 6. Provenance

Every record carries \`SourceProvenance\` linking:

- Source/provider identity and provider version.
- Snapshot ID and schema fingerprint.
- Record ID and record version.
- Request ID and idempotency key.
- Effective and observed timestamps.
- Optional cursor digest.

A page must echo the request identity, and record provenance must match the page. A consumer can therefore distinguish source event time from extraction/observation time and replay the exact source page without persisting an opaque credential-bearing cursor.

## 7. Timeouts, cancellation, rate limits and retries

\`IncrementalSource.read_page\` is asynchronous. The request supplies a positive timeout bounded by the advertised maximum. Callers must propagate task cancellation; the conformance testkit wraps reads with \`asyncio.wait_for\` and does not swallow \`CancelledError\`.

\`SourceReadError\` carries a stable error code, safe message, request/source identity, retryability, and optional retry delay:

| Code | Meaning | Retry rule |
|---|---|---|
| \`rate_limited\` | Provider rate limit reached | Retryable; requires \`retry_after_seconds\`; reuse the same idempotency key for the same page. |
| \`timeout\` | Bounded read timed out | Retryable only when the adapter declares the operation replay-safe. |
| \`unavailable\` | Temporary provider/service failure | Retryability is explicit; same-page retries reuse the idempotency key. |
| \`schema_changed\` | The bound schema fingerprint is stale | Not retryable with the old snapshot/cursor; rediscover schema and start a new snapshot. |
| \`cursor_expired\` | Cursor is no longer valid | Not retryable with that cursor; recover from a source-owned checkpoint/watermark. |
| \`unauthorized\` | Host-supplied authorization is invalid or insufficient | Not retryable without changed host authorization. |
| \`invalid_request\` | Request violates source contract/capability | Not retryable without a corrected request. |

Provider response bodies, headers containing secrets, and raw SDK exceptions must not be copied into \`safe_message\`.

## 8. Schema evolution

A page is bound to the request's snapshot and schema fingerprint. If the provider changes schema during a read, the adapter must not silently return mixed-schema pages. It raises \`SourceReadError(code="schema_changed", retryable=False)\`; the consumer rediscovers schema, records the new snapshot identity, and explicitly restarts or reconciles the read.

A provider that cannot detect schema changes must advertise that limitation rather than claim \`schema_evolution=True\`.

## 9. Conformance

\`d2d.testing.conformance.assert_incremental_source_conforms\` accepts caller-created full and/or incremental requests. It verifies:

- Structural protocol and source identity.
- Stable repeated source snapshot identity.
- Capability/request compatibility and configured page/timeout bounds.
- Request/page/snapshot binding and monotonic cursor sequence.
- Idempotent replay for the same request key.
- Pagination and duplicate-record rejection.
- Correction/deletion capability declarations.
- Record-level provenance and rate-limit metadata.
- Timeout enforcement and cancellation propagation.

The testkit never invents provider cursors, watermarks, tenant identities, or idempotency keys. Adapter authors supply those values from their own deterministic fixtures. A conformance report is a software contract result, not a production-capacity or managed-provider qualification.

## 10. Explicit non-goals

- No provider-specific SDK, API client, connector, importer, or scheduled sync job.
- No credential storage, OAuth flow, tenant provisioning, or authorization policy.
- No durable checkpoint store or automatic retry scheduler.
- No broad ETL runtime, hosted workspace, or public Engine injection promise.
- No claim that a synthetic conformance fixture represents a production provider or cross-host deployment.

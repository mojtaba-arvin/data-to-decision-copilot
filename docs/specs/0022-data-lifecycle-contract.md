# Data Lifecycle, Deletion, and Redaction — Contract

**Contract version:** 1  
**Status:** Implementation boundary and qualification contract for Issue #530  
**Scope:** Define what the current product retains, backs up, exports, deletes, and redacts. This contract does not introduce a broad deletion API or mutate customer source systems.

## 1. Lifecycle terms

- **Logical deletion** removes an object from normal application access while retaining some underlying bytes or audit evidence. The current public API does not implement tenant, dataset, row, Evidence, or DecisionTrace logical deletion.
- **Physical erasure** removes all copies of the target bytes from active storage and controlled replicas. The product does not claim to perform physical erasure.
- **Cryptographic erasure** destroys the only usable key for encrypted copies. Key ownership and destruction remain host/operator responsibilities; the application does not manage customer encryption keys.
- **Retention expiry** makes data eligible for a separately authorized lifecycle action. Expiry alone is not permission to mutate immutable journals or delete a source/catalog object.
- **Redaction** creates a policy-compliant representation that omits protected values. It must not rewrite a signed/hash-chained historical record.
- **Export** is a deliberate transfer to a caller-controlled destination. A backup bundle is a recovery artifact, not a general-purpose export or a redacted report.

Unsupported lifecycle operations must fail closed. A caller must not interpret absence from a UI, an expired policy age, a missing file, or a successful backup as proof of deletion or erasure.

## 2. Surface-by-surface contract

| Surface | Current persistence / backup | Retention and deletion | Redaction / export |
| --- | --- | --- | --- |
| DuckDB catalog and schema metadata | Included in d2d recovery backup; tenant-specific | No row/table/tenant deletion API. Source/catalog retention is operator-managed. | No general catalog export or in-place redaction API. |
| Evidence | Append-only SQLite journal; included in paired-journal and runtime recovery bundles | No per-record deletion or automatic journal pruning. Governed retention can prune only exact archived paired segments after verified-copy, signed-anchor, durable-intent, and recovery checks. | No in-place redaction. Preserve original chain and digests. |
| DecisionTrace | Append-only SQLite journal; included in paired-journal and runtime recovery bundles | No per-record deletion or automatic journal pruning. Same paired-segment retention boundary as Evidence. | No in-place redaction. Preserve evidence references and chain verification. |
| Query history | SQLite database; included in runtime recovery bundle | Retained without automatic pruning by default. Optional --history-max-records is a record-count bound, not a time-based retention policy or erasure guarantee. | No redacted export endpoint. |
| Authorization audit | Stored in the tenant Evidence SQLite database when the Engine audit journal is configured; therefore covered by the same backup boundary | Append-only, hash-chained authorization events. No independent per-event deletion or automatic expiry. It follows the immutable audit retention boundary, not query-history pruning. | Event schema is privacy-safe; it must not contain query text, row values, tokens, credentials, or raw source identifiers. |
| Generated artifacts and logs | Build/test/benchmark/Docker artifacts are created by their owning workflow or operator; they are not automatically included in runtime recovery bundles | Workflow/artifact retention and host log rotation are external operator policies. Do not assume deleting a source record removes derived artifacts. | No general artifact redaction or user-data export API. Scan before publication; restrict access and retention. |
| Backups and off-host archives | Paired-journal backup covers Evidence + DecisionTrace. Runtime recovery covers catalog + Evidence + DecisionTrace + query history. | Existing copies remain until the backup owner expires or destroys them. Backup deletion/expiry is external to the runtime. | Recovery bundles are not redacted exports. Never include secret values, TLS private keys, host configuration, or model weights. |

The runtime recovery bundle includes the authorization audit table because it shares the Evidence SQLite database; no separate audit sidecar is implied. A paired-journal backup must not be described as a complete application backup.

## 3. Retention policy versions and authority

The existing RetentionPolicy schema is a narrowly scoped policy for deleting old paired journal archive segments, not a universal tenant-data lifecycle policy:

- Schema v1 has manual approval semantics. Setting automatic_deletion_enabled=true in v1 does not authorize unattended deletion.
- Schema v2 adds explicit approval_mode and trusted_machine_actor_id. policy_authorized is valid only when automatic deletion is explicitly enabled and the configured actor matches the OS-derived local machine identity.
- Automatic deletion remains disabled by default.
- The coordinator re-verifies the signed anchor, complete paired archives, surviving copies, exact plan digest, policy digest, durable intent, and restart state before and after unlink.
- This mechanism does not delete catalog rows, source files, Evidence/DecisionTrace records outside verified archive-segment pruning, query history, authorization audit events, generated artifacts, backups, or secrets.

A future universal lifecycle policy must have its own explicit schema version, per-surface scope, actor/approval authority, expiry semantics, restore behavior, and migration rules. The archive-retention schema must not be silently repurposed for those operations.

## 4. Immutable audit and redaction

Evidence, DecisionTrace, and authorization audit are integrity-bearing records. Their canonical payloads and hash chains are not rewritten to satisfy a later redaction request. The product currently offers no record-level redaction API.

If a future reporting/export feature needs redaction, it must create a separate derived projection with:
- an explicit policy version and redaction profile;
- an allowlist of output fields;
- bounded, deterministic transformations;
- no raw credentials, secret values, private paths, raw customer identifiers, or unapproved samples;
- provenance to the original immutable record without copying the protected value;
- tests that scan both the projection and generated artifacts for seeded sensitive values.

A derived redacted projection does not erase the original record or any backup copy.

## 5. Backup, restore, and no-resurrection boundary

Runtime recovery validates the catalog and all three SQLite stores, binds tenant identity into the manifest, verifies journal integrity and cross-references, and publishes restore output into a fresh location without replacement. Tenant-bound restore rejects a bundle whose tenant ID does not match the requested tenant. Off-host packing/unpacking preserves the manifest identity.

These guarantees prevent cross-tenant restore and silent corruption; they do not implement deletion tombstones. Since record-level deletion/redaction is not currently supported, the product makes no claim that an externally deleted value cannot reappear when an older backup is restored.

Until a versioned deletion/tombstone protocol exists, an operator handling an external erasure request must:
1. identify every active store, backup, archive, generated artifact, and off-host copy in scope;
2. retain the request and its authority in the host's approved case/audit system without placing secret values in D2D;
3. prevent restoration of pre-erasure backups into service unless the external erasure is reapplied and independently verified;
4. quarantine or expire old backups according to the governing policy and legal hold;
5. record the exact verified outcome and any retained immutable audit evidence.

Do not claim global erasure from a catalog update, a missing local file, a deleted tenant directory, or one successful backup/restore test.

## 6. Secret custody and leak prevention

Secrets remain host-owned. The Engine, catalog metadata, Evidence, DecisionTrace, query history, authorization audit, logs, generated artifacts, exports, and backups may contain bounded secret references only where an explicit contract permits them; they must never contain secret values, bearer tokens, App credentials, TLS private keys, or environment contents.

Secret rotation is an operator-controlled restart procedure. Runtime backups exclude deployment secrets, TLS keys, host configuration, original source files, and Ollama model artifacts. Logs and artifacts must avoid query values and credentials; privacy-safe authorization audit records store decision metadata only.

## 7. Fail-closed diagnostics and unsupported operations

The current public API exposes no general-purpose DELETE, redaction, or data-export route. Unsupported requests must return a stable authorization/unsupported-operation diagnostic and must not mutate storage. There is no implicit fallback from an unsupported API call to filesystem deletion, source-system mutation, or journal rewriting.

The product must preserve the distinction between:
- supported, verified archive-segment retention;
- operator-managed source/catalog and backup lifecycle;
- unsupported record-level deletion, physical/cryptographic erasure, redaction, and general export.

## 8. Acceptance fixtures

- Versioned archive-retention schema v1/v2 tests prove manual versus policy-authorized behavior and default-disabled deletion.
- Journal tests prove append-only integrity, tamper detection, and compatibility across backup/restore.
- Tenant tests prove runtime backup/restore identity and reject cross-tenant restore.
- Secret-leak fixtures seed recognizable fake tokens, private keys, raw identifiers, and sensitive sample values; scan logs, authorization audit, manifests, generated artifacts, and any export-like output without retrieving real secrets.
- Unsupported lifecycle operations are rejected before storage mutation.
- No-resurrection tests must distinguish the supported backup/restore guarantees from the currently unsupported record-level deletion/tombstone workflow.

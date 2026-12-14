# ADR 0018: Initial database schema baseline and migration contract

- Status: Accepted; the published `v0.1.0` fixture baseline is captured, and subsequent stable releases are gated against prior fixtures
- Date: 2026-11-30 (status reconciled 2026-12-13)
- Related: Issue #136

## Context

The project persists application-owned query history, Evidence, and DecisionTrace data in SQLite. It also reads operator-owned DuckDB catalogs. The first supported `v0.1.0` Beta candidate is frozen at annotated tag `v0.1.0`, targeting source commit `97f4a1173098f0b36858ec5397238f1808f896ef`. The tag exists, but no non-prerelease GitHub Release has been published; therefore no immutable fixture from a published supported artifact exists yet. Development databases must not be represented as prior supported-release fixtures.

## Decision

### Application-owned SQLite stores

- Evidence journal: schema version 1, stored in `journal_meta.schema_version`.
- DecisionTrace journal: schema version 1, stored in `trace_store_meta.schema_version`.
- Query history: schema version 1, stored in `query_history_meta.schema_version` and cross-checked against SQLite `PRAGMA user_version`.
- A query-history database created before version metadata existed is treated as unversioned development schema 0. Opening it performs only an additive, transactional 0 → 1 metadata migration. Existing history rows are not rewritten or deleted.
- A present-but-incomplete metadata table, an unsupported schema version, or a malformed schema must fail closed. The application must not silently downgrade, reset, or destructively repair a database.
- New migrations must be explicit, ordered, idempotent, transactional where SQLite supports it, and recorded in tests. Take a verified backup before any migration that changes persisted application data.

### Operator-owned DuckDB catalogs

DuckDB catalogs are external source data, opened read-only by the application. The application does not own their DDL and must not add or mutate a schema-version table in user catalogs. Compatibility is guarded by the canonical schema snapshot/fingerprint persisted with evidence and query history. A changed source schema is treated as a provenance change, not as an application database migration.

### Release and fixture policy

- The first supported release must declare the exact schema baseline and publish its artifact/tag.
- Immutable upgrade fixtures must be generated from that released artifact, with provenance and SHA-256 recorded; current development databases are not acceptable substitutes.
- Upgrade tests must open each supported prior fixture, verify data and journal integrity, and exercise backup/restore.
- Unsupported future versions and corrupt fixtures must be rejected without destructive repair.
- No backward-compatibility claim is made until a released baseline fixture and exact CI evidence exist.

## Consequences

The application-owned stores now have a consistent version marker. Query history receives an additive 0 → 1 migration; Evidence and DecisionTrace already carry version 1. DuckDB source files remain read-only and outside the application's migration boundary. The v0.1.0 immutable fixtures are retained on the release. The candidate publish workflow verifies every earlier stable fixture with the candidate package, including open, integrity, paired-journal backup/restore, and query-history backup/restore. Issue #136 remains open as a rolling gate until a subsequent stable release passes this compatibility workflow.


## Existing-store open contract

Opening an existing Evidence or DecisionTrace database performs a read-only
schema preflight before any schema DDL: the expected metadata and journal
tables, exact column sets, schema-version marker, and append-only UPDATE/DELETE
triggers must all be present and supported. Missing or malformed structures
fail closed and are never silently recreated. A genuinely empty database is
initialized separately with one transaction that creates its tables, triggers,
and schema-version marker together; an interrupted initial creation therefore
cannot leave a partially versioned store.

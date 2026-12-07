# ADR 0004: explicit bounded file sources

## Status
Accepted for the Phase 3 implementation.

## Decision
Implement a dedicated FileDataSource for explicitly listed CSV and Parquet files. Require relative paths beneath a caller-selected root, reject symlinks and traversal, enforce a pre-open file-size ceiling, bound CSV schema inference, and reuse the shared relation/column limits.

Use an isolated in-memory DuckDB connection and expose only the DataSource metadata protocol. Assign generated relation names rather than deriving SQL identifiers from filenames.

## Consequences
- No arbitrary path, glob, or SQL surface is exposed.
- File paths remain caller-controlled configuration and must be protected from concurrent untrusted mutation.
- CSV inference may not discover rare values/types outside its sample; downstream planning must treat inferred types as provisional.
- The adapter does not provide row execution or evidence generation.


## Implementation clarification (2026-12-06)

The source and test suite expose an optional persistent `catalog_path` mode in addition to the default in-memory mode. In persistent mode, FileDataSource materializes explicitly supplied CSV/Parquet relations into a DuckDB file and reopens it read-only before exposing its metadata protocol. It also returns opaque resource IDs, media types, byte sizes, and SHA-256 digests computed while copying the exact no-follow snapshots. The test `test_file_catalog_materializes_sources_and_enforces_total_size` covers persistent catalog materialization.

ADR 0024 governs the product-level local import workflow. The CLI stages the persistent catalog on the destination filesystem, verifies it read-only, writes a private provenance sidecar, and publishes the sidecar before the catalog commit marker using no-overwrite atomic links. The low-level adapter still does not provide the CLI, publication orchestration, Docker onboarding, or semantic qualification.

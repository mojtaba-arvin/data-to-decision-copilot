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

The current source and test suite expose an optional persistent `catalog_path` mode in addition to the default in-memory mode. In persistent mode, FileDataSource materializes the explicitly supplied CSV/Parquet relations into a DuckDB file and reopens that file read-only before exposing its metadata protocol. The test `test_file_catalog_materializes_sources_and_enforces_total_size` covers the persistent catalog path.

ADR 0024 governs how that low-level capability is safely exposed to local users. This adapter does not by itself provide the product-level CLI, table mapping, private provenance sidecar, atomic no-overwrite publication, Docker onboarding, or semantic qualification described in ADR 0024.

# Spec 0004: bounded CSV and Parquet file sources

## Goal

Provide an explicit, bounded CSV/Parquet adapter that can inspect local file schemas and, when an explicit persistent `catalog_path` is supplied, materialize them into a DuckDB catalog. It does not expose arbitrary SQL or a general user-facing ingestion workflow.

## Policy

- Callers provide an explicit list of relative file paths; glob expansion is not supported.
- The configured root must be a directory and must not itself be a symlink.
- Absolute paths, empty paths, traversal components, symlink components, missing files, and non-regular files are rejected.
- Only CSV and Parquet extensions are accepted.
- Each file is stat-checked against a configurable byte ceiling before DuckDB opens it.
- Input files are copied through no-follow descriptors into a private temporary snapshot before parsing.
- Snapshot copying calculates SHA-256 over the exact copied bytes and exposes only opaque resource IDs, media types, byte sizes, hashes, and deterministic generated table names; original paths are not retained in the metadata.
- The adapter enforces a total source-byte ceiling and bounds the file count and discovered columns through shared DiscoveryLimits.
- CSV inference uses an explicit positive sample-size bound.
- `catalog_path=":memory:"` (the default) creates an isolated in-memory catalog; explicit file paths create a persistent DuckDB catalog by materializing relations as `source_0001`, `source_0002`, and so on.
- Persistent mode closes the write connection and reopens the catalog read-only with external access and extension loading disabled before exposing the metadata protocol.
- The adapter exposes DataSource metadata methods and no arbitrary SQL execution method. Row query execution remains a separate QueryExecutor capability.
- The low-level persistent adapter still writes directly to its requested catalog path and does not provide atomic publication or a user-facing CLI. ADR 0024 / Issue #324 defines the higher-level CLI orchestration, staging, provenance sidecar, and no-overwrite publication contract.

## Acceptance criteria

- [x] Explicit CSV and Parquet files can be discovered.
- [x] Paths cannot escape the configured root or traverse symlinks.
- [x] Unsupported extensions and oversized files are rejected before scanning.
- [x] Input files are copied through no-follow descriptors and source mutation during snapshotting is detected.
- [x] CSV inference has a configured sample bound.
- [x] Relation, column, file-count and total-byte limits fail closed.
- [x] The adapter satisfies the structural DataSource protocol.
- [x] An explicit persistent catalog path materializes the relations and reopens the catalog read-only.

## Limitations

The byte ceiling is checked before open and again during snapshot copy; it is not an immutable filesystem lease. CSV sample size bounds inference, not the later cost of reading rows. Parquet metadata parsing can still consume resources proportional to file metadata. A persistent `catalog_path` writes directly to the given path and is not, by itself, the atomic no-overwrite product import workflow. The CLI must stage this adapter output on the destination filesystem, verify it read-only, and publish it with the private sidecar. The adapter does not execute caller SQL, establish semantic correctness, or claim to sandbox future analytical queries.

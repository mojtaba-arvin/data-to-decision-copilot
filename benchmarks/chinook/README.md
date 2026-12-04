# Public relational benchmark: Chinook

## Decision

Use the Chinook sample relational database as an openly downloadable, low-friction
integration fixture for schema discovery, basic aggregate queries and evidence
persistence. It is not a representative enterprise warehouse and cannot validate
customer-specific KPI semantics, row-level authorization, or general text-to-SQL.

## Source and rights

- Upstream: https://github.com/lerocha/chinook-database
- SQLite artifact:
  https://raw.githubusercontent.com/lerocha/chinook-database/master/ChinookDatabase/DataSources/Chinook_Sqlite.sqlite
- License: MIT, as published in the upstream `LICENSE.md`.
- Pinned upstream object SHA-256 is generated at acquisition time and printed by
  the runner; the Git commit and raw artifact digest must be retained with each
  benchmark record.
- No database binary is committed to this repository or package.

The upstream repository and license are public and do not require account
approval. Re-check the license and upstream commit whenever refreshing the
fixture. Preserve the copyright and permission notice when redistributing any
substantial upstream material.

## Reproduction

The runner uses Python's standard-library `sqlite3` module to read the SQLite
source and the project's existing DuckDB dependency to create a local DuckDB
copy. It does not install an extension or connect to a hosted database.

```bash
python benchmarks/chinook_public.py /path/to/Chinook_Sqlite.sqlite \
  --output /tmp/chinook.duckdb \
  --evidence /tmp/chinook-evidence.sqlite
```

It verifies the known Customer and Invoice row counts through the public D2D
query-planning/runtime path and emits source checksum, per-table row counts and
query results. The source database is read-only. The target and evidence files
are local disposable artifacts.

## Boundaries

- This validates one public relational schema and a narrow deterministic query
  path, not natural-language understanding accuracy across arbitrary schemas.
- Chinook's music-store domain is illustrative, not an enterprise customer
  dataset. It has no tenant identities, access-control policy, business glossary,
  or customer-specific KPI definitions.
- Never use this benchmark to claim semantic verification, production readiness,
  or tenant isolation. Those remain governed by their dedicated acceptance issues.

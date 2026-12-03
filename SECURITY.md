# Security model and limitations

## Intended deployment

Data-to-Decision Copilot is a local, read-only analytics tool. The REST server
binds to loopback by default. A non-loopback bind requires a shared bearer token
of at least 32 characters, a PEM TLS certificate, and its private key; the server
enforces TLS 1.2 or newer. The token is read from `D2D_REST_BEARER_TOKEN` by
default (or the environment variable selected with `--bearer-token-env`). The
same process-wide credential is compared in constant time on each implemented
REST API route. Rotate it by changing the deployment secret and restarting the
service.

The legacy shared-token mode authenticates one trusted service boundary.
For per-principal REST authentication, use the owner-managed identity registry:
it provides digest-only credentials, route roles, revocation by controlled
configuration/restart, and a process-local per-principal concurrency ceiling.
It is not a requests-per-second quota, distributed quota, browser session, or
general user-management system.

An optional tenant-resource mode combines the identity registry with an
administrator-managed resource map. On supported Linux hosts, it creates a
separate Engine/service and distinct catalog, Evidence, DecisionTrace, history,
archive, and recovery resources for each configured tenant. It is opt-in and
single-process; the complete adversarial acceptance remains open in #236.
Cross-process and multi-replica coordination/fencing are not provided and are
tracked in #276. Browser sessions and MCP caller authentication remain
responsibilities of the embedding host. Keep remote deployments behind a
network firewall and do not expose them to untrusted networks. TLS and a
shared token are not substitutes for host authorization or deployment-level
network policy.

## Trust boundaries

- User questions, schema names, and model responses are untrusted input.
- A model may return only a bounded, strict JSON QueryPlan. It never receives a
  SQL execution capability and cannot write to the evidence journal.
- QueryPlan identifiers are resolved against a current schema fingerprint.
  Values are bound parameters. SQLGlot validation and the DuckDB executor apply
  independent read-only and resource limits.
- CSV/Parquet inputs must be explicitly listed under a configured root. Symlinks,
  path traversal, unsupported formats, per-file oversize inputs, and excessive
  aggregate input size are rejected.
- Decision claims are typed as Fact, Inference, or Recommendation. Fact grounding
  is a conservative scalar-literal match (including Persian/Arabic-Indic digit
  normalization) plus narrow same-template conflict detection. It is not general
  semantic entailment, calibrated confidence, unit conversion, or robust
  contradiction detection. Human review remains necessary for consequential decisions.

## Operational limits

- The default executor runs DuckDB in the service process and is intended only
  for trusted local catalogs. On POSIX, `--isolated-worker` opts into a fresh,
  supervised child process for each query. The parent enforces a wall-clock
  deadline, bounded IPC, and process-group termination; the worker applies CPU,
  address-space, file-descriptor, and file-size limits before importing DuckDB.
- The supervised worker is process-level isolation, not a complete OS sandbox.
  It does not independently deny network egress or confine filesystem reads.
  Deployments handling untrusted catalogs must add OS/container controls: mount
  only required catalog inputs read-only, deny network egress, and restrict access
  to unrelated filesystem paths. The flag is POSIX-only and remains opt-in.
- A schema fingerprint re-check detects schema changes during planning, but it
  is not a cross-process transaction or snapshot-isolation guarantee.
- SQLite hash chains detect accidental or partial tampering; they do not prevent
  an attacker with full database-file and process access from rewriting the
  entire journal. Higher assurance requires external anchoring or signatures
  with separately protected keys.
- Query history is stored in a local SQLite database and persists questions and
  evidence metadata, but not result rows or raw SQL bind values. It is retained
  without automatic pruning by default; an explicit `--history-max-records N`
  enables bounded retention. Questions may themselves contain sensitive
  information; protect the history database and apply only an explicitly
  approved retention policy.
- Query history is not a substitute for the independently verified Evidence
  journal and DecisionTrace audit stores.
- `d2d recovery backup` creates a local integrity-checked bundle of the
  materialized DuckDB catalog and all three SQLite databases while the serving
  process is stopped. It excludes source snapshots, secrets, TLS keys, host
  configuration, and model weights. The bundle is not encrypted, signed, or
  automatically copied off-host; deployment operators must protect it.
- Evidence and DecisionTrace journals are append-only and currently have no
  automatic pruning/compaction policy. Monitor disk growth and plan verified
  archival/rotation before long-running or high-volume deployments; do not delete
  journal rows in place because doing so invalidates sequence/hash-chain checks.
- The Ollama adapter accepts loopback HTTP only. Model tags are descriptive
  identifiers, not cryptographic model provenance.

## Reporting vulnerabilities

Do not include production data, credentials, database files, or private schema
details in public issues. Provide a minimal reproduction using synthetic data.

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
archive, and recovery resources for each configured tenant. The default
embedded profile remains single-process and uses DuckDB + SQLite.

The source tree also provides an explicit, optional PostgreSQL profile for
Evidence, DecisionTrace, and Query History. The DSN is read from a server-side
environment variable; tenant identity is resolved from the protected tenant
resource registry and authenticated Engine context, never from request-body
fields. The PostgreSQL lease fences those three relational streams. The opt-in
PostgreSQL profile also provides PostgreSQL-native paired Evidence/DecisionTrace
rotation: it snapshots both tails under the tenant fence, publishes immutable
segments plus a digest-bound manifest through an idempotent local-filesystem
outbox, and advances both checkpoints and the authoritative paired head in one
fenced PostgreSQL transaction. Startup reconciles pending intents and verifies
the authoritative artifact/head pair. PostgreSQL-specific recovery bundles
provide verified database/artifact backup, restartable restore, and authority-
epoch rotation. These features do not make filesystem publication part of the
PostgreSQL transaction, qualify remote S3/object-store semantics, or coordinate
the embedded DuckDB + SQLite runtime bundle. Before cutover, all SQLite writers must be stopped
and existing SQLite sources must be imported. If local source files remain,
startup requires the exact source digests to match the fenced PostgreSQL
migration manifest; partial, missing-manifest, or modified sources fail
closed. No dual-write or mixed-profile operation is supported. The REST tenant
pool retains its local process-owner lock. This profile does not qualify
multi-replica/active-active operation; that remains gated by #276 and target-specific external qualification. The self-contained software qualification in #451 is complete but does not prove physical cross-host/managed-service failover. The published 0.1.0 wheel predates this source-tree runtime
integration.

The standalone MCP host does not support the PostgreSQL profile. Browser
sessions and MCP caller authentication remain responsibilities of the
embedding host. Keep remote deployments behind a network firewall and do not
expose them to untrusted networks. TLS and a shared token are not substitutes
for host authorization or deployment-level network policy.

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
- In the default embedded profile, query history is stored in a local SQLite
  database. The optional PostgreSQL profile stores the same question/evidence
  metadata in PostgreSQL; neither profile stores result rows or raw SQL bind
  values. History is retained without automatic pruning by default; an explicit
  `--history-max-records N` enables bounded retention. Questions may themselves
  contain sensitive information; protect the selected database and apply only
  an explicitly approved retention policy.
- Query history is not a substitute for the independently verified Evidence
  journal and DecisionTrace audit stores.
- `d2d recovery backup` is for the embedded DuckDB + SQLite profile. It
  creates a local integrity-checked bundle of the materialized DuckDB catalog
  and all three SQLite databases while the serving process is stopped. It does
  not back up PostgreSQL state or external artifacts. For the opt-in PostgreSQL
  profile, use the PostgreSQL-specific recovery-bundle APIs and runbook; this
  embedded command is not a substitute for that workflow. Neither bundle path
  establishes remote object-store semantics. The embedded bundle is not
  encrypted, signed, or automatically copied off-host; deployment operators
  must protect it.
- Evidence and DecisionTrace journals are append-only and currently have no
  automatic pruning/compaction policy. The PostgreSQL profile enforces
  checkpoint-linked hash chains and append-only database triggers for these
  streams. The PostgreSQL profile also supports paired journal rotation through
  a fenced paired-head/checkpoint transition and immutable local artifacts;
  embedded SQLite rotation remains a separate single-process workflow. Monitor
  disk growth and do not delete journal rows in place because doing so
  invalidates sequence/hash-chain checks.
- The Ollama adapter accepts loopback HTTP only. Model tags are descriptive
  identifiers, not cryptographic model provenance.

## Reporting vulnerabilities

Do not include production data, credentials, database files, or private schema
details in public issues. Provide a minimal reproduction using synthetic data.

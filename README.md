# Data-to-Decision Copilot

An embeddable, evidence-first Python analytics and decision engine. Turn natural-language questions over governed data into bounded, read-only queries with verifiable evidence and explicit decision traces.

## Product documentation

Product intent, scope, competitive context, current naming, and discovery questions are collected in the [product documentation index](docs/README.md). The accepted architecture, execution specification, roadmap, and release records remain the sources of truth for implementation status.


> **Current published release:** [`0.1.0` Beta on PyPI](https://pypi.org/project/data-to-decision-copilot/0.1.0/) and [GitHub Release](https://github.com/mojtaba-arvin/data-to-decision-copilot/releases/tag/v0.1.0), published 2026-12-13 from immutable tag `v0.1.0` (source commit `97f4a1173098f0b36858ec5397238f1808f896ef`). The release includes the authenticated browser/Compose host and optional remote MCP host. Publication run [#49141635315](https://github.com/mojtaba-arvin/data-to-decision-copilot/actions/runs/49141635315) built and smoke-tested wheel/sdist, generated the offline bundle and CycloneDX SBOM, independently verified attestations and negative-evidence rejection, published both PyPI files with Trusted Publishing attestations, and created the GitHub Release assets. The release's SLSA build-provenance identity records the guarded `main` workflow invocation; signed CycloneDX attestations on the distribution artifacts and offline-bundle metadata bind them to the exact `v0.1.0` tag commit. `0.0.2` remains the historical public alpha baseline. The Engine remains DuckDB-backed; PostgreSQL, multi-replica/active-active operation, and autonomous/model-generated decisions are not included.

> **Install the published Beta:** `python -m pip install "data-to-decision-copilot==0.1.0"` using the [0.1.0 installation guide](docs/installation/pypi-beta.md). This release provides the public DuckDB-backed Python Engine, bounded read-only queries, evidence and trace journals, CLI, REST, local MCP tools, the optional authenticated browser host, and the optional OAuth 2.1 Streamable HTTP MCP host. The Compose reference host includes first-admin bootstrap, secure sessions, local user lifecycle, CSRF/Host/Origin checks, role authorization, resource-bound MCP tokens, server-derived tenant identity, scoped tools, and credential revocation. The published 0.1.0 package remains bounded: Python 3.13, Linux x86_64 for the offline bundle, one active process per tenant data root, no PostgreSQL runtime profile, no multi-replica/active-active topology, and no autonomous/model-generated decision planning. The current source tree adds an opt-in PostgreSQL profile for Evidence, DecisionTrace, and Query History; it remains single-process per tenant root and does not qualify multi-replica/active-active operation. The opt-in `--isolated-worker` mode provides process separation and resource limits only; it is not an OS sandbox. The Linux Docker worker backend requires a trusted local Docker Engine whose daemon access is effectively host-root authority; it does not cover macOS/Windows Docker Desktop or imply production qualification. See [the Docker sandbox operations guide](docs/operations/docker-sandbox.md), [#276](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/276), and [#31/#35](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/31).

## Try it locally with Docker (no Git or Python required)

Install Docker Desktop (Windows/macOS) or Docker Engine with the Compose plugin
(Linux), download [compose.yaml](compose.yaml) into an empty folder, then create
the first administrator interactively (no default password is shipped):

```sh
docker compose run --rm --entrypoint d2d copilot host bootstrap \
  --tenant-root /data --auth-db /data/auth/auth.sqlite --tenant-id local --username admin
docker compose up -d
```

The optional authenticated MCP Streamable HTTP endpoint is available through
`docker compose --profile mcp up -d`. Provision a client first with
`d2d host mcp client-create`; the client secret is displayed once. See
[the local Docker guide](docs/operations/local-docker-install.md) for scopes,
revocation, TLS proxy configuration, and full data/auth-volume backup and
restore.

Open [http://127.0.0.1:8765](http://127.0.0.1:8765) and sign in with the
administrator credentials you just created. On first start the container
creates a synthetic sales catalog; try `count rows in sales`. Catalog,
evidence, query history, and decision traces persist in the data volume;
local users, sessions, and MCP client credentials persist in a separate auth
volume. Existing single-volume installs migrate their browser-host database
on first startup after an image update. See the [no-Git Docker installation
guide](docs/operations/local-docker-install.md) for migration, rollback,
security boundaries, and data lifecycle details.

```sh
docker compose logs -f   # view logs
docker compose down      # stop, keep data
docker compose pull && docker compose up -d  # update
docker compose down --volumes  # permanently delete app data
```

The image is published to
`ghcr.io/mojtaba-arvin/data-to-decision-copilot:latest`. The GHCR package must
be public for unauthenticated pulls; verify package visibility if Docker reports
a registry authorization error. See the
[no-Git Docker installation guide](docs/operations/local-docker-install.md)
for the security boundary, update/persistence behavior, and the private
CSV/Parquet import workflow.

## Use the Python package

The package exposes the `d2d` command (Python 3.13+). Install the published
Beta distribution in a clean environment:

```bash
python -m pip install "data-to-decision-copilot==0.1.0"
d2d demo --output ./analytics.duckdb
d2d schema --catalog ./analytics.duckdb
d2d query --catalog ./analytics.duckdb --question "count rows in sales"
```

The demo creates synthetic data and refuses to overwrite an existing catalog.
No model or API key is required for the deterministic rules provider. If the
PyPI index has not propagated in your region yet, use `python -m pip install .`
from a checkout of the tagged source as a temporary fallback. See the
[0.1.0 installation guide](docs/installation/pypi-beta.md) and
[GitHub v0.1.0 release](https://github.com/mojtaba-arvin/data-to-decision-copilot/releases/tag/v0.1.0).

### Embed the Python Engine (0.1.0)

The public facade is included in the published 0.1.0 Beta wheel. Install the release in a clean environment:

```bash
python -m pip install "data-to-decision-copilot==0.1.0"
python examples/python/quickstart.py --catalog ./demo.duckdb
```

The runnable [Python quickstart](examples/python/quickstart.py) uses only public
d2d imports, persists query evidence, retrieves it, and verifies the evidence
and trace journals. The same script is executed against the installed wheel in
CI. See the [public Engine API guide](docs/python-engine-api.md) for sync/async
semantics, capabilities, lifecycle, and current limitations. The 0.1.0 API is
DuckDB-only per public Engine instance. Structural adapter protocols are
available, but PostgreSQL and third-party Engine backends are not supported.

### FastAPI integration example

A complete, executable example lives in
[`examples/fastapi/`](examples/fastapi/). It wraps the current DuckDB-backed
DuckDB-backed reference service in a FastAPI host; it is not a replacement for the public Engine API:

```bash
python -m pip install "fastapi>=0.115,<1" "uvicorn>=0.30,<1"
d2d demo --output ./analytics.duckdb
export D2D_CATALOG=./analytics.duckdb
uvicorn examples.fastapi.app:app --host 127.0.0.1 --port 8000
```

Then send a request:

```bash
curl -sS http://127.0.0.1:8000/ask \
  -H 'content-type: application/json' \
  -d '{"question":"count rows in sales"}'
```

The example owns the D2D service lifecycle and closes it on shutdown. Keep this
sample bound to loopback; add your own authentication, authorization, request
limits, and deployment controls before any remote exposure. The same tested
source is exercised in CI against the built and installed wheel.

### PostgreSQL status

FastAPI applications can connect to PostgreSQL independently (for example via
SQLAlchemy or asyncpg), but **the 0.1.0 D2D engine cannot execute queries against
PostgreSQL**. Its current schema discovery and query executor are DuckDB-backed;
a PostgreSQL URL is not a supported D2D catalog. A route that separately reads
PostgreSQL does not create D2D evidence or provenance for that query. Native
PostgreSQL support requires a coordinated adapter, dialect-aware planning and
compilation, parameter binding, read-only enforcement, and integration tests;
it is not implied by using FastAPI.

See [the Beta installation guide](docs/installation/pypi-beta.md) for package
boundaries and [the FastAPI example](examples/fastapi/app.py) for the exact
runnable code.

## Design principles
- **Evidence before explanation:** every reported metric must trace to an executed query or a recorded deterministic calculation.
- **Read-only by construction:** generated SQL is parsed and constrained to a single read-only query; database credentials must independently enforce read-only access.
- **Honest uncertainty:** insufficient, ambiguous, or unavailable evidence must produce an explicit abstention rather than an invented answer.
- **Provider and database independence:** integrations sit behind narrow interfaces.
- **Multilingual from day one:** language is preserved through the pipeline; presentation layers must support RTL and ICU localization.

## Repository status
- Typed Pydantic v2 decision and evidence contracts.
- AST-based SQL validation using SQLGlot.
- Read-only DuckDB catalog discovery and bounded CSV/Parquet metadata sources.
- A bounded DuckDB executor with read-only file access, conservative function allowlisting, query interruption, and row/byte ceilings.
- Phase 5 immutable execution-derived evidence with query/result digests and source/schema provenance.
- Phase 6 durable local SQLite journal with transactional sequencing, append-only triggers, and independent chain verification.
- Phase 7 immutable decision traces linking each claim to exact execution evidence, query/result digests, source/schema provenance, and planner/policy versions.
- Phase 8 durable SQLite decision-trace journal with transactional sequencing, append-only guards, hash-chain verification, and evidence-aware historical replay.
- Phase 9 provider-independent decision planner protocol, content-addressed planner/policy identities, deterministic policy checks, numeric literal grounding, and policy-gated trace persistence.
- Phase 10 schema-grounded typed query plans, parameterized filters, SQL AST validation, bounded read-only execution, and execution-derived evidence persistence.
- Phase 11 constrained offline semantic grammar, exact-plan regression evaluation, and optional evidence-to-decision orchestration through Phase 9 policy enforcement.
- Phase 12 injectable model-provider boundary that accepts only bounded strict JSON QueryPlans; model output never becomes SQL.
- Phase 13 local Ollama provider using JSON Schema output, bounded non-streaming generation, finite timeouts, and loopback-only HTTP. No hosted API or SDK is required.
- Deterministic tests that do not call an LLM or access a network.
- Governed versioned business metrics are being added in the source tree through [D2D-03](docs/specs/0019-versioned-business-metrics.md); the evaluator binds metric results to exact semantic, dataset, quality, and execution evidence versions. This work is not part of the published 0.1.0 package.

The journal is a local persistence adapter, not a distributed production ledger.

## Development
Requires Python 3.13+ and uv.
```bash
uv sync --locked --all-groups
uv run pytest
uv run ruff check .
uv run pyright
```

### Commit messages

Follow the [canonical commit message policy](docs/governance/commit-message-policy.md). Install the local `commit-msg` hook with `uvx pre-commit install --hook-type commit-msg`; run `python3 scripts/check_commit_message.py --self-test` to verify the validator. The trusted Commit identity workflow's Commit governance gate checks every PR title and commit subject. See the [historical baseline audit](docs/governance/commit-message-legacy-audit.md); legacy history is preserved, not rewritten.

## Local Ollama smoke test
Install Ollama and pull a local model before running this optional check:
```bash
ollama pull qwen3:8b
ollama serve
```
In another terminal, run the Python snippet below from the repository root:
```python
from d2d.connectors.duckdb import DuckDBConnector
from d2d.core.model_planning import ModelBackedQueryPlanner, ModelProviderIdentity
from d2d.core.ollama_provider import OllamaStructuredPlanProvider

provider = OllamaStructuredPlanProvider(model="qwen3:8b", timeout_seconds=60)
planner = ModelBackedQueryPlanner(
    provider=provider,
    provider_identity=ModelProviderIdentity(
        provider="ollama", model="qwen3:8b", revision="local-tag-qwen3-8b"
    ),
)
# Pass planner to QueryPlanningRuntime.run(question, planner), using a configured
# DataSource, DuckDBQueryExecutor, and SQLiteEvidenceStore as usual.
```
The configured tag is descriptive metadata, not a cryptographic model digest. The adapter only accepts loopback HTTP and does not download models or retry failed requests. Automated CI tests mock HTTP and do not claim real inference.

## Local interfaces

Install the package in editable mode, then use the `d2d` command:

```bash
uv sync --locked --all-groups
d2d demo --output ./analytics.duckdb
d2d schema --catalog ./analytics.duckdb
d2d query --catalog ./analytics.duckdb --question "count rows in orders"
d2d query --catalog ./analytics.duckdb --isolated-worker --question "count rows in orders"
d2d query --catalog ./analytics.duckdb --provider ollama --model qwen3:8b --question "تعداد ردیف‌ها در orders"
d2d serve --catalog ./analytics.duckdb --host 127.0.0.1 --port 8765
d2d mcp --catalog ./analytics.duckdb
```


### Optional PostgreSQL relational profile (source checkout)

The published 0.1.0 wheel predates this profile. In a source checkout, install
the optional driver only when PostgreSQL storage is selected:

```bash
python -m pip install 'psycopg[binary]>=3.2,<4'
```

Provide the connection string through the server-side `D2D_POSTGRES_DSN`
environment variable (or select another environment-variable name with
`--postgres-dsn-env`). Never put database credentials in CLI arguments.

A one-shot query uses an explicit trusted tenant ID:

```bash
d2d query --catalog ./analytics.duckdb --storage-backend postgres \
  --postgres-tenant-id tenant-a --question "count rows in orders"
```

For REST serving, use the protected identity registry and tenant resource map
together so the authenticated Engine context selects the tenant and
`TenantServicePool` enforces its local process-owner lock:

```bash
d2d serve --identity-file ./identities.json \
  --tenant-resources ./tenants.json --storage-backend postgres
```

SQLite remains the default and is never used as a silent fallback after
explicit PostgreSQL selection. Stop all SQLite writers before switching a tenant with existing SQLite
files, then run the verified import; startup checks the stored migration
manifest and exact source digests, and rejects incomplete or post-import-modified sources.
New tenants with no SQLite source files may initialize an empty PostgreSQL
profile. This profile fences Evidence, DecisionTrace, and Query History in PostgreSQL transactions. It also provides PostgreSQL-native paired Evidence/DecisionTrace rotation: both journal tails are read under one fence, immutable segment artifacts and a digest-bound manifest are published idempotently, and both checkpoints plus the authoritative paired head advance in one fenced PostgreSQL transaction. Startup reconciles pending rotation intents and verifies the authoritative manifest/artifact pair. PostgreSQL-specific recovery bundles provide verified database/artifact backup, restartable restore, and authority-epoch rotation. These capabilities are opt-in and remain single-owner against one PostgreSQL primary; they do not make filesystem publication part of the PostgreSQL transaction, qualify remote S3/object-store semantics, or coordinate the embedded DuckDB + SQLite runtime bundle. The embedded default remains unchanged. The standalone MCP host is not supported with this profile. Do not enable multi-replica/active-active operation; physical cross-host partition, split-brain prevention, and managed-service failover remain gated by [#276](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/276) and target-specific external qualification. The self-contained software qualification in closed #451 covers same-runner network namespaces and PostgreSQL standby promotion but does not establish those deployment claims. See also the completed [paired-rotation implementation #479](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/479).


The CLI query command always emits JSON. Successful queries exit with status
`0`; validation or policy rejection exits with status `2`; execution and
infrastructure failures exit with status `1` and a stable, redacted
`{"error":"..."}` code. Error output never includes exception text, which may
contain local paths or sensitive provider details. The CLI and REST expose
stable states for invalid input, explicit model abstention, unavailable local
models, query timeouts, worker failures, SQL execution failures, SQLite
contention, storage failures, and unexpected failures. The browser maps the
same query states to English and Persian operator messages. A model abstention
is an explicit structured sentinel, not an empty or malformed provider response.
This contract does not claim semantic correctness or general model quality.

| State | REST status / code | CLI exit |
| --- | --- | ---: |
| Invalid caller input | `400 invalid_input` | 2 |
| Explicit model abstention | `422 query_abstained` | 2 |
| Local model/provider unavailable | `503 model_unavailable` | 1 |

The browser translates these same stable codes into English and Persian
operator-facing messages. Provider details and exception text remain redacted.

The Playwright golden path also checks LTR and RTL layouts at 320, 360, 768,
1024, and 1440 CSS pixels. These are automated viewport/geometry assertions,
not a substitute for human visual review.


Before starting or during operation, inspect the filesystems that hold the catalog and
SQLite stores with the read-only operator diagnostic:

```bash
d2d doctor --catalog ./analytics.duckdb \
  --evidence-db ./d2d-evidence.sqlite \
  --history-db ./d2d-history.sqlite \
  --trace-db ./d2d-traces.sqlite
```

The command reports total/free bytes and free-space percentage for each data path.
It exits non-zero when any filesystem is at or below the critical threshold (5% by
default) or cannot be inspected; the warning threshold is 15%. Thresholds can be
overridden with `--critical-free-percent` and `--warning-free-percent`. This is an
on-demand diagnostic, not a background alerting service, reservation guarantee, or
automatic cleanup mechanism. It never deletes or modifies application data.

The REST API exposes `GET /health`, `GET /v1/schema`, `GET /v1/history`,
`GET /v1/traces`, `GET /v1/traces/{trace_id}`, and `POST /v1/query`.
`POST /v1/decision` accepts a caller-authored proposal tied to the evidence ID
returned by a prior query. The proposal must include a decision, at least one
claim, an alternative with its trade-off, and a reversal condition. The server
re-verifies the evidence journal and current schema, rejects truncated evidence,
checks literal-value grounding for claims marked as facts (including Persian and
Arabic-Indic digits), detects a narrow class of direct conflicting fact claims,
applies a conservative policy (low/medium confidence only), and persists a
DecisionTrace only when all deterministic gates pass. These checks are not
semantic entailment, calibrated confidence, unit reasoning, or general
contradiction detection. The endpoint does not generate recommendations from
query rows; proposal authors remain responsible for semantic correctness. This is an explicit human-in-the-loop decision path,
not an autonomous decision agent.

The REST API binds to loopback by default. A non-loopback bind is rejected unless
a bearer token of at least 32 characters, a PEM TLS certificate, and its private
key are configured. The server enforces TLS 1.2 or newer. The token is read from
`D2D_REST_BEARER_TOKEN` by default (or the environment variable selected with
`--bearer-token-env`); the same shared credential is checked in constant time on
each implemented REST API route. Changing the environment secret and restarting
the service is required to rotate it.

This shared-token mode is for trusted single-tenant deployments. The optional
principal-registry mode authenticates principals and maps them to explicit tenant
resource sets through the Linux-only `TenantServicePool`; it is not browser-session
or MCP authentication, and it does not provide general-purpose user management,
OAuth/SSO, billing, or per-user quotas. Tenant mode requires an administrator-owned
resource map and separate catalog, Evidence, DecisionTrace, history, recovery, and
archive paths per tenant. It is an opt-in, single-process deployment boundary, not
a claim of completed production multi-tenant acceptance: the original host-bound tenant partitioning foundation is tracked by the completed [#236](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/236), while cross-surface authorization, audit, retention, and secret-boundary hardening remains open in [#517](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/517). Multi-replica fencing and failover remain gated by [#276](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/276) and target-specific external qualification; the self-contained software gate in closed #451 is complete.
Keep remote access behind a network firewall and do not expose it to untrusted
networks. The MCP stdio server exposes `query_analytics` and `get_schema`; both
call the same typed QueryPlanningRuntime and cannot execute arbitrary SQL. MCP
caller authentication remains the responsibility of the embedding host.

Serve `ui/index.html` from the same origin as the REST API (or configure a local
reverse proxy) to use the lightweight browser interface. It displays query results,
bounded execution metadata, the evidence identifier, schema fingerprint, planner
identity, and recent query history. In the default embedded profile, query history is
stored in a local SQLite database; in the optional PostgreSQL profile, the same
question/evidence metadata is stored in PostgreSQL. Neither profile stores result rows
or raw SQL bind values. By default, history is retained without automatic pruning. An
operator may explicitly opt into automatic pruning by passing `--history-max-records N`;
the option is available for the embedded `query`, `serve`, `schema`, and `mcp`
commands, and for PostgreSQL-backed `query`, `serve`, and `schema`. Records older
than the newest N are deleted on append. Questions themselves may contain sensitive
information, so protect the selected database and choose a retention limit deliberately.
Evidence and DecisionTrace journals remain separate append-only audit layers and are
never pruned by this option.

The CLI, REST, and MCP interfaces share one service implementation. The default
planner is the deterministic Persian/English grammar; `--provider ollama` opts
into the local structured-plan provider. All query paths remain read-only and
use the same schema validation, SQL AST guard, resource-bounded executor, and
execution-derived Evidence journal.

## Security boundary
SQL validation is defense in depth, not a replacement for database-enforced read-only credentials, OS-level isolation, or network policy. `--isolated-worker` without `--sandbox-image` adds process separation and resource ceilings only; it does not independently deny network egress or confine filesystem access. On Linux, the explicit Docker backend selected with `--sandbox-image` runs a fresh container with network disabled, a read-only root filesystem, one exact read-only catalog mount, an unprivileged UID/GID, and bounded CPU/memory/process/file-descriptor resources. See [the Docker sandbox operations guide](docs/operations/docker-sandbox.md) for image pinning, host prerequisites, and limitations. Docker daemon access is effectively host-root authority; protect the daemon and do not treat Docker Desktop on macOS/Windows as covered. The container does not protect against a compromised host kernel or Docker daemon, and it does not establish production qualification. Never connect this project to production using a privileged account.

Journal limitations and operating guidance are documented in [Spec 0007](docs/specs/0007-evidence-journal.md) and [ADR 0007](docs/adr/0007-evidence-journal.md). 
Paired journal archive rotation, checkpoint advancement, crash recovery, startup trust, signed retained-prefix anchors, and independently located redundant-copy verification are implemented. The local/self-hosted governed retention execution and restart-recovery coordinator is implemented in [Issue #420 / PR #428](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/428): it provides read-only preview, signed next-anchor publication/read-back, exact durable-intent creation, deletion execution, and recovery of one pending intent after a crash. A crash after anchor publication but before intent creation returns an explicit reconciliation blocker; a signed anchor alone never authorizes deletion. Automatic deletion remains disabled by default. Policy schema v1 retains manual approval; unattended execution is available only through explicit schema-v2 `policy_authorized` mode with a configured trusted local machine actor and an audit reference bound to the exact policy revision/digest and plan digest. `LocalRetentionPolicyRunner` resumes pending intents first and processes one exact candidate per invocation. Parent product acceptance is complete in [Issue #149](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/149) and runtime integration in [Issue #409](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/409); implementation slices include [PR #428](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/428) and [PR #433](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/433), with survivor verification #414 and mixed-inventory verification #416. Local execution does not require AWS, DynamoDB, a customer-operated Gateway, or an external monotonic guard; it does not claim resistance to a privileged host administrator rolling back the local trust state. No public CLI or REST deletion endpoint is introduced in this increment. See [ADR 0021](docs/adr/0021-governed-retention-deletion.md), [the governed retention runtime contract](docs/operations/governed-retention-runtime.md), [Spec 0015](docs/specs/0015-journal-archive-rotation.md), [ADR 0015](docs/adr/0015-journal-archive-rotation.md), and the [paired-journal restore runbook](docs/operations/paired-journal-restore.md).

Decision lineage and verification are specified in [Spec 0008](docs/specs/0008-decision-traceability.md) and [ADR 0008](docs/adr/0008-decision-traceability.md). Durable trace storage and historical replay are specified in [Spec 0009](docs/specs/0009-decision-trace-persistence.md) and [ADR 0009](docs/adr/0009-decision-trace-persistence.md). Planner orchestration and policy enforcement are specified in [Spec 0010](docs/specs/0010-planner-runtime-policy.md) and [ADR 0010](docs/adr/0010-planner-runtime-policy.md). Schema-grounded query planning is specified in [Spec 0011](docs/specs/0011-schema-grounded-query-planning.md) and [ADR 0011](docs/adr/0011-typed-query-plan-boundary.md). Constrained offline semantic planning and explicit query-to-decision integration are specified in [Spec 0012](docs/specs/0012-constrained-semantic-planning.md) and [ADR 0012](docs/adr/0012-constrained-semantic-planning.md). The model-to-typed-query-plan boundary is specified in [Spec 0013](docs/specs/0013-model-query-planner-boundary.md) and [ADR 0013](docs/adr/0013-model-query-planner-boundary.md). The local Ollama structured-plan provider is specified in [Spec 0014](docs/specs/0014-ollama-provider.md) and [ADR 0014](docs/adr/0014-ollama-provider.md). Offline wheelhouse preparation and local model deployment are documented in [Offline Installation](docs/offline-install.md).

## Quality and security checks

```bash
uv run pytest tests/test_benchmark.py -q
uv run pytest --cov=d2d --cov-report=term-missing
uv run --with pip-audit pip-audit --skip-editable
uv build
```

The benchmark uses exact QueryPlan matches for a small Persian/English grammar;
it is not a claim of general NL-to-SQL accuracy. Prompt-injection and SQL bypass
regressions run in normal CI. Dependency vulnerability auditing and wheel/sdist
build checks are also CI gates. See [SECURITY.md](SECURITY.md) for trust boundaries,
deployment constraints, and known limitations.

## Examples and release

A synthetic sales catalog and runnable query walkthrough are available in
[examples/](examples/README.md). Release history is tracked in [CHANGELOG.md](CHANGELOG.md).
Use [the release checklist](docs/release-checklist.md) to verify the exact candidate
commit before publishing artifacts.

## License
MIT. See [LICENSE](LICENSE).

## Experimental adapter contracts

The 0.0.2 release exposes structural adapter protocols in `d2d.protocols` and a dependency-light conformance testkit in `d2d.testing.conformance`. These are explicit extension contracts, not an automatic plugin-discovery system; the public Engine facade remains DuckDB-only. See [adapter contract documentation](docs/adapter-conformance.md) and [ADR 0003](docs/architecture/0003-adapter-contracts-and-conformance.md).


## Data enablement roadmap

This repository's BYOD, self-hosted data intake, qualification, provenance, and evaluation decisions are recorded in the [data enablement adoption roadmap](docs/data-enablement-roadmap.md) and [capability execution specification](docs/EXECUTION-SPECIFICATION.md). The product, architecture, and implementation records needed to understand this repository are maintained here.

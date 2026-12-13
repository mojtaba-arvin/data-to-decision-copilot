# Installing the 0.1.0 Beta package

Version 0.1.0 is the first published supported Beta release. It is an embeddable,
evidence-first Python analytics and decision engine with an optional authenticated
reference host. It is not a 1.0 stable API or a production multi-tenant platform.

## Requirements

- Python 3.13 or newer.
- The package wheel is pure Python; DuckDB supplies the native database runtime.
- The offline dependency bundle is qualified for Linux x86_64 / CPython 3.13 only.

## Install from PyPI

Install the exact release in a clean virtual environment:

```bash
python -m pip install "data-to-decision-copilot==0.1.0"
d2d demo --output ./analytics.duckdb
d2d schema --catalog ./analytics.duckdb
d2d query --catalog ./analytics.duckdb --question "count rows in sales"
```

Release files and publisher provenance are available on
[PyPI 0.1.0](https://pypi.org/project/data-to-decision-copilot/0.1.0/).
The immutable source tag is
[`v0.1.0`](https://github.com/mojtaba-arvin/data-to-decision-copilot/tree/v0.1.0).
The [GitHub Release](https://github.com/mojtaba-arvin/data-to-decision-copilot/releases/tag/v0.1.0)
contains the wheel, source distribution, Linux offline bundle, CycloneDX SBOM,
and SHA-256 files.

## Public Engine

The public Engine facade is available from the top-level `d2d` package:

```python
import duckdb
from d2d import Engine, EngineCapability, EngineConfig, ExecutionContext, QueryRequest

catalog = "./analytics.duckdb"
with duckdb.connect(catalog) as connection:
    connection.execute("CREATE TABLE sales (amount DOUBLE)")
    connection.execute("INSERT INTO sales VALUES (10.0), (20.0)")

context = ExecutionContext(
    subject_id="quickstart-user",
    tenant_id="local",
    capabilities=frozenset(EngineCapability),
)
with Engine.open(EngineConfig(catalog_path=catalog)) as engine:
    result = engine.query(QueryRequest("count rows in sales"), context=context)
    print(result.evidence_id)
```

See the [public Engine API guide](../python-engine-api.md) for lifecycle,
sync/async behavior, capabilities, evidence verification, and host authorization
requirements. The public Engine remains DuckDB-backed; PostgreSQL and
third-party Engine backends are not supported.

## Optional reference host

The package includes the optional first-party browser and Streamable HTTP MCP
host used by the Docker Compose reference deployment. Create the first
administrator explicitly; no default password or anonymous admin mode is
shipped. Remote MCP uses OAuth 2.1 client credentials, resource-bound tokens,
server-derived identity, scoped tools, and credential revocation.

For the no-Git reference deployment, follow the
[local Docker installation guide](../operations/local-docker-install.md).
Remote ingress requires a TLS-terminating proxy and exact Host/Origin/resource
allowlists. Keep the default ports loopback-bound unless that boundary is
explicitly configured.

## Supported boundaries

- The offline dependency bundle is qualified only for Linux x86_64 / CPython
  3.13; other OS, architecture, and Python minor versions are not claimed by
  that bundle.
- The Engine is DuckDB-only. A host application's separate PostgreSQL access
  does not create D2D query evidence.
- One active process per tenant data root is supported. Multi-replica and
  active/active operation remain unsupported until [#276](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/276)
  is completed.
- The opt-in isolated worker provides process separation and resource limits,
  not a general OS sandbox. The Linux Docker worker requires a trusted local
  Docker Engine; Docker daemon access is effectively host-root authority.
- Autonomous/model-generated recommendations are excluded. Decision proposals
  are explicitly human-authored.
- Automatic journal/archive prefix deletion remains disabled pending
  [#149](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/149)
  and [#207](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/207).

Read [SECURITY.md](../../SECURITY.md) before exposing any service beyond
loopback. Report compatibility issues in the
[GitHub issue tracker](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues).

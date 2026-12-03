# Installing the 0.0.1 alpha package

The first distribution is an intentionally early alpha baseline. It packages
the current application and interfaces; it does **not** yet promise the future
stable public Engine API described in the architecture roadmap.

## Requirements

- Python 3.13 or newer.
- A supported environment for the DuckDB wheel distributed by PyPI.

## Install the published PyPI distribution

The `0.0.1` distribution was uploaded by the successful PyPI Trusted Publishing
job. Install it from a clean environment:

```bash
python -m pip install "data-to-decision-copilot==0.0.1"
d2d demo --output ./analytics.duckdb
d2d query --catalog ./analytics.duckdb --question "count rows in sales"
```

If your package index or mirror has not propagated the release yet, install
from a checkout of the exact `v0.0.1` tag with `python -m pip install .`.

## Optional integrations

- FastAPI is an optional host dependency; install it separately with `python -m pip install "fastapi>=0.115,<1" "uvicorn>=0.30,<1"`. The executable example is in [examples/fastapi](../../examples/fastapi/); CI runs it against the built wheel.
- The FastAPI example uses the current internal `build_service` integration and is not a stable public Engine API.
- FastAPI does not add PostgreSQL support to D2D. The 0.0.1 query planner and executor are DuckDB-backed; PostgreSQL connections made separately by a host application are outside D2D's evidence and execution path.
- Ollama is optional and is used only when explicitly selected with
  `--provider ollama`.
- REST and MCP are optional interfaces exposed by the same installed command.
- Docker Compose remains the reference application and integration harness;
  it is not required to embed or run the package.

## Alpha boundaries

- Internal Python imports are not yet a stable public API.
- Multi-tenant deployment is not supported.
- Remote REST is restricted to trusted single-tenant deployments with TLS.
- Autonomous decision generation remains disabled pending its independent
  verification gate.
- Read [SECURITY.md](../../SECURITY.md) and the project README before exposing
  any service beyond loopback.

Report defects and compatibility issues at
https://github.com/mojtaba-arvin/data-to-decision-copilot/issues.

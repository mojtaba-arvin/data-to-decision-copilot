# Installing the 0.0.2 alpha package

Version 0.0.2 is the current installable alpha baseline. It includes the public Python Engine facade and host-supplied ExecutionContext contract, but it does **not** claim a stable 1.0 API or production readiness.

## Requirements

- Python 3.13 or newer.
- A supported environment for the DuckDB wheel distributed by PyPI.

## Install the published PyPI distribution

The `0.0.2` distribution was uploaded by the successful PyPI Trusted Publishing
job. Install it from a clean environment:

```bash
python -m pip install "data-to-decision-copilot==0.0.2"
d2d demo --output ./analytics.duckdb
d2d query --catalog ./analytics.duckdb --question "count rows in sales"
```

If your package index or mirror has not propagated the release yet, install
from a checkout of the exact `v0.0.2` tag with `python -m pip install .`.

## Optional integrations

- FastAPI is an optional host dependency; install it separately with `python -m pip install "fastapi>=0.115,<1" "uvicorn>=0.30,<1"`. The executable example is in [examples/fastapi](../../examples/fastapi/); CI runs it against the built wheel.
- The FastAPI example is an optional host integration; new embedding integrations should use the public Engine facade.
- FastAPI does not add PostgreSQL support to D2D. The 0.0.2 query planner and executor are DuckDB-backed; PostgreSQL connections made separately by a host application are outside D2D's evidence and execution path.
- Ollama is optional and is used only when explicitly selected with
  `--provider ollama`.
- REST and MCP are optional interfaces exposed by the same installed command.
- Docker Compose remains the reference application and integration harness;
  it is not required to embed or run the package.

## Alpha boundaries

- Only symbols exported from the top-level `d2d` package are supported public Engine imports; the 0.x API may still evolve.
- Optional tenant-resource mode is Linux-only and single-process; complete adversarial acceptance remains open in #236, and multi-replica coordination remains open in #276.
- Remote REST requires TLS and host-managed identity. Browser sessions and MCP caller authentication remain host responsibilities.
- Autonomous decision generation remains disabled pending its independent
  verification gate.
- Read [SECURITY.md](../../SECURITY.md) and the project README before exposing
  any service beyond loopback.

Report defects and compatibility issues at
https://github.com/mojtaba-arvin/data-to-decision-copilot/issues.

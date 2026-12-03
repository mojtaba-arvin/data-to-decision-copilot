# Public Python Engine API (0.x)

The package now provides a small embeddable Python facade. The current release line supports a local, single-tenant DuckDB catalog. PostgreSQL and third-party adapter replacement are not supported until the adapter protocol/conformance work in #249 is complete.

## Install from this checkout

Until the version containing this API is published to PyPI, install the package from the repository:

~~~bash
python -m pip install .
python examples/python/quickstart.py --catalog ./demo.duckdb
~~~

The quickstart is executable and is run by the test suite and the installed-wheel smoke workflow. It creates a tiny DuckDB catalog, queries it, retrieves the persisted evidence and verifies both evidence and trace journals.

After the matching release is published, this section will be updated to the exact PyPI install command. Do not use the older 0.0.1 PyPI distribution for this API.

## Public imports

~~~python
from d2d import (
    Engine,
    EngineCapability,
    EngineConfig,
    ExecutionContext,
    QueryRequest,
)
~~~

## Lifecycle and sync/async behavior

- Open with Engine.open(EngineConfig(catalog_path=...)) and close with a context manager or Engine.close(). If journal paths are omitted, evidence/history/trace SQLite files are namespaced beside the catalog; explicit paths can override them.
- Engine.query() is a synchronous convenience and must not be called from a running event loop.
- Async applications must use await Engine.aquery(...).
- Cancellation propagates through the async boundary, but interruption of an already-running native DuckDB operation is not guaranteed in this release.
- Engine instances are not guaranteed thread-safe or safe for concurrent calls. Use one instance per worker/task.

## Authorization boundary

The host authenticates the principal and derives the capability set used to create ExecutionContext. The Engine checks the capability required by each public operation. This 0.0.2 candidate does not yet propagate subject identity into evidence/history/trace records; that audit binding belongs to #252. The context object is not proof of identity; do not construct it from caller-controlled request fields. This is an in-process library and cannot isolate malicious Python code in the same process.

This release is explicitly single-tenant. ExecutionContext currently carries capabilities only; it has no subject identity, tenant selector or resource-budget object yet. Identity/audit propagation and budget enforcement remain in #252; tenant isolation remains in #236. Do not infer production multi-tenant support from host-side principal routing; #236 remains the isolation acceptance gate.

Grant only the capabilities needed by the operation:

- query:execute
- evidence:read
- evidence:verify
- trace:read
- trace:verify
- decision:submit (caller-authored proposals only)

## Evidence and trace semantics

Each successful query persists execution evidence and returns evidence_id and evidence_sequence. get_evidence() retrieves the immutable evidence record. verify_evidence() verifies the complete evidence journal.

verify_traces() verifies the decision-trace journal and all evidence references. A query does not create a decision trace. submit_human_proposal() accepts a caller-authored Decision and DecisionClaim set, checks the exact query evidence and existing policy, and persists a trace only when policy allows it. It does not synthesize recommendations. Automatic decision generation remains outside this facade and gated by #31 and #35.

## Public API and compatibility policy

Only symbols exported from the top-level d2d package are supported public imports.
Internal modules such as d2d.application, d2d.core and transport modules remain
implementation details. During the 0.x line, additive public changes may ship in
patch releases; breaking public Python API changes require a minor-version bump
and a changelog entry. Deprecate a public symbol for at least one minor release
when practical. Serialized evidence and trace envelopes retain their own schema
versioning and migration policy. The project will not claim a 1.0 stability
contract until adapter conformance and host ExecutionContext enforcement are
accepted.

## Current backend and non-goals

- Supported backend: local DuckDB only.
- Evidence/history/trace persistence: local SQLite journals.
- Planner: deterministic rules by default; Ollama is an optional runtime provider.
- No PostgreSQL or MySQL adapter yet.
- No built-in authentication, OAuth/SSO, session, user/org lifecycle, billing, UI, scheduling, notification or deployment control plane.
- REST, MCP, CLI and Docker remain host/reference integrations; they are not required to embed the Engine.

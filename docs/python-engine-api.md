# Public Python Engine API (0.x)

The 0.1.0 Beta package provides an embeddable Python facade. The public `Engine` instance is bound to one configured tenant and a local DuckDB catalog. PostgreSQL is not supported. Structural adapter protocols and the conformance testkit are published, but the public Engine facade remains DuckDB-only.

## Install from PyPI

Install the published Beta in a clean environment:

~~~bash
python -m pip install "data-to-decision-copilot==0.1.0"
python examples/python/quickstart.py --catalog ./demo.duckdb
~~~

The quickstart is executable and is run by the test suite and the installed-wheel smoke workflow. It creates a tiny DuckDB catalog, queries it, retrieves the persisted evidence and verifies both evidence and trace journals.

## Public imports

~~~python
from d2d import (
    Engine,
    EngineCapability,
    EngineConfig,
    ExecutionBudget,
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

The host authenticates the principal and constructs an immutable ExecutionContext containing the subject ID, the Engine's tenant ID, the least-privilege capability set, and a per-subject ExecutionBudget. Never deserialize this object from caller-controlled request fields. A remote host must authenticate first, then map its authenticated principal to the context at the trusted boundary. The Engine rejects missing/non-context values, tenant mismatches, unsupported capabilities, and budgets that exceed the EngineConfig hard ceiling.

ExecutionBudget defines maximum concurrent requests per subject, maximum query duration, maximum returned rows, and maximum output bytes. Concurrency is enforced per subject within one Engine process. Row limits are applied to the query plan before execution; output-byte limits are checked before evidence persistence; query-duration limits cancel the async operation at the Engine boundary. Cancellation of an already-running native database operation is not guaranteed. Redacted audit events record only allowlisted event/component/error-type codes; they never serialize subject IDs, tenant IDs, SQL, query text, paths, credentials, or exception messages.

The host remains responsible for authenticating the subject and protecting the code that constructs ExecutionContext. A Python object is not a cryptographic identity token: malicious code running in the same process can construct or alter its own authorization inputs. Remote adapters must not accept client-supplied tenant/subject/capability fields as proof of identity.

Each public Engine instance remains bound to one tenant. The optional REST tenant-runtime mode constructs a separate Engine/service and distinct catalog, Evidence, DecisionTrace, history, recovery, and archive resources for each authenticated tenant using an administrator-managed map. This mode is Linux-only and single-process. The complete adversarial acceptance remains open in #236; cross-process/multi-replica fencing is tracked separately in #276. Do not infer production multi-tenant readiness from the current opt-in runtime.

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
versioning and migration policy. The project will not claim a 1.0 stability contract until the remaining runtime,
security, compatibility, and operational acceptance gates are complete.

## Current backend and non-goals

- Supported backend: local DuckDB only.
- Evidence/history/trace persistence: local SQLite journals.
- Planner: deterministic rules by default; Ollama is an optional runtime provider.
- No PostgreSQL or MySQL adapter yet.
- No built-in authentication, OAuth/SSO, session, user/org lifecycle, billing, UI, scheduling, notification or deployment control plane.
- REST, MCP, CLI and Docker remain host/reference integrations; they are not required to embed the Engine.

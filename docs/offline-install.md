# Offline installation and local Ollama operation

This guide prepares a deployment bundle on a connected machine and installs it
on a machine that has no internet access. Prepare the bundle for the same
operating system, CPU architecture, and Python minor version as the offline host.

## Download a supported-release bundle

Release tags processed by the publication workflow attach a Linux x86_64 /
CPython 3.13 archive named
`data_to_decision_copilot-<VERSION>-offline-linux-x86_64-cp313.tar.gz` and a
matching `.sha256` sidecar in the GitHub Release assets. The published 0.0.2
alpha predates this asset and must not be treated as having it; the first
supported non-alpha release will include the verified bundle and provenance.

```bash
sha256sum --check data_to_decision_copilot-<VERSION>-offline-linux-x86_64-cp313.tar.gz.sha256
mkdir offline-bundle
tar -xzf data_to_decision_copilot-<VERSION>-offline-linux-x86_64-cp313.tar.gz -C offline-bundle
python3.13 offline-bundle/smoke_offline_bundle.py --bundle offline-bundle
```

The smoke verifier checks the inner `SHA256SUMS`, validates the recorded
platform/build metadata, installs the wheel into a fresh virtual environment
with package indexes disabled, runs the bundled public Engine quickstart to
verify Evidence/DecisionTrace, and exercises the installed CLI demo, schema,
and query paths. Then use the bundle's `wheelhouse/` and
`requirements-runtime.txt` for the offline host installation below.

## 1. Build the application and runtime wheelhouse online

Use Python 3.13 and a current `uv` installation:

```bash
mkdir -p deployment-bundle/wheelhouse
uv export --locked --format requirements-txt --no-dev --no-emit-project -o deployment-bundle/requirements-runtime.txt
python -m pip download --only-binary=:all: -r deployment-bundle/requirements-runtime.txt -d deployment-bundle/wheelhouse/
uv build
cp dist/* deployment-bundle/
(cd deployment-bundle && sha256sum *.whl *.tar.gz requirements-runtime.txt wheelhouse/*.whl > SHA256SUMS)
```

The bundle should contain:

- The application wheel and source distribution at the bundle root.
- `wheelhouse/` with all runtime dependency wheels.
- The exact `requirements-runtime.txt` used to prepare the wheelhouse.
- `build-metadata.json` recording the exact commit, workflow run/attempt, OS, architecture, Python version, and per-artifact SHA-256 values.
- `SHA256SUMS` covering the application distributions, dependency manifest, build metadata, and every dependency wheel.
- The application source archive if source-level inspection is required.
- This project's documentation and the intended catalog/data files.

Do not use a wheelhouse prepared for a different OS, architecture, or Python
minor version. Keep the build output and dependency manifest with the bundle.

## 2. Install without network access

On the offline host, create and activate a Python 3.13 virtual environment, then
verify the bundle and install exclusively from its local artifacts:

```bash
cd deployment-bundle
sha256sum --check SHA256SUMS
python3.13 -m venv .venv
. .venv/bin/activate
python -m pip install --no-index --find-links ./wheelhouse --find-links . ./data_to_decision_copilot-0.1.0-py3-none-any.whl
d2d --help
```

The `--no-index` flag prevents pip from contacting a package index. If a
dependency wheel is missing, installation fails rather than silently reaching
the network. Add the missing wheel to the prepared bundle and retry.

## 3. Prepare Ollama and the model before disconnecting

On a connected machine with the same Ollama version and compatible hardware:

```bash
ollama pull qwen3:8b
ollama list
ollama show qwen3:8b
```

Copy the Ollama model store to the offline host using the Ollama-supported model
storage location for that installation. Set `OLLAMA_MODELS` to the transferred
model directory before starting the daemon. Also transfer the Ollama installer
or platform package itself; installing the Python application does not install
Ollama.

On the offline host, verify that the daemon is local and the model is present:

```bash
ollama list
curl --fail http://127.0.0.1:11434/api/tags
```

The provider accepts loopback HTTP only. It does not download models, contact
hosted inference services, or retry failed generations. For REST deployments
using `--provider ollama`, `/ready` performs a one-second metadata-only
`/api/tags` probe and requires the exact configured model tag to be installed.
This does not run inference or warm the model; execute a controlled query before
relying on the model in production.

## 4. Run the application

The default deterministic planner requires no model service:

```bash
d2d schema --catalog ./analytics.duckdb
d2d query --catalog ./analytics.duckdb --question "count rows in orders"
```

Opt into the local Ollama provider explicitly:

```bash
d2d query --catalog ./analytics.duckdb --provider ollama --model qwen3:8b --question "count rows in orders"
```

Keep the REST API bound to loopback unless a trusted deployment explicitly
configures TLS and a high-entropy credential of at least 32 characters. The
legacy shared-token REST profile is trusted single-tenant only. The optional
Linux tenant REST profile maps host-authenticated principals to tenant-specific
Engine/store resources and execution budgets; it remains one active process per
tenant storage root, not an active/active contract.

The optional first-party browser and remote MCP hosts are delivered through the
Docker Compose reference-host profile, not by the base Python wheelhouse. The
browser host provides explicit first-admin bootstrap, secure server-side
sessions, local user lifecycle, role checks, CSRF protection, and Host/Origin
validation. The opt-in Streamable HTTP MCP host uses OAuth 2.1 client
credentials, resource-bound access tokens, host-derived principal/tenant
identity, scoped tools, and credential rotation/revocation. Remote browser/MCP
ingress requires the documented TLS-terminating proxy and exact allowlists.
Local MCP stdio remains a trusted local-operator interface. Do not expose
loopback-default services directly to untrusted users or networks.

## 5. Verify offline behavior

- Disconnect the host from external networks.
- Confirm the model is already present with `ollama list`.
- Run the deterministic query first, then the Ollama query.
- Inspect local logs for failures; do not enable retries that could hide repeated
  inference or execution failures.
- Record the application wheel hash, dependency manifest, Ollama version, model
  tag, and hardware alongside any benchmark results.

A model tag is descriptive metadata, not a cryptographic model attestation.

The repository CI builds this exact-platform bundle, records source
commit/platform/runtime metadata and SHA-256 hashes, then validates it in a
separate Ubuntu consumer job that downloads the artifact and installs/runs it
without checking out the source repository. The consumer disables package-index
access during installation. The CI artifact is validation evidence, not by
itself a published release asset or a claim of support for other platforms.

The artifact-only consumer also runs the public Engine quickstart from the
bundle. It verifies the installed Evidence and DecisionTrace journals, then
exercises the CLI demo, schema, and query paths. Query-history behavior remains
covered by the full repository test suite; this offline smoke does not claim a
separate query-history integrity check.


## Supported platform boundary

The current verified target and explicitly unverified OS/architecture/Python
combinations are listed in the [supported platform matrix](support/platform-matrix.md).
Prepare each offline wheelhouse for the exact target platform; do not infer
Windows, macOS, ARM64, or later Python support from the pure-Python application
wheel name.

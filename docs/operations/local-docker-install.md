# Run Data-to-Decision Copilot locally with Docker

This is the easiest supported way to try the open-source application. It does
not require Git, Python, uv, a source checkout, or a build on the user's
computer. Install Docker Desktop (Windows/macOS) or Docker Engine plus the
Compose plugin (Linux), then use the published image.

## Start

1. Create a new empty folder, for example `d2d-local`.
2. Download [compose.yaml](../../compose.yaml) into that folder. No other
   project files are required.
3. Open a terminal in that folder and run:

```sh
docker compose up -d
```

4. Open [http://localhost:8765](http://localhost:8765).

On the first start, the container creates a small synthetic sales database.
Try the question `count rows in sales`; the sample contains four rows. The
browser UI also supports Persian and English.

To see startup and application logs:

```sh
docker compose logs -f
```

To stop the application without deleting data:

```sh
docker compose down
```

Start it again with `docker compose up -d`. The named Docker volume keeps the
catalog, query history, evidence journal, and decision-trace journal.

## Update

```sh
docker compose pull
docker compose up -d
```

The `latest` image tracks the main branch. For repeatable deployments, change
the image tag in compose.yaml to a published `sha-<commit>` or release tag.

## Inspect storage usage

The read-only usage report measures logical file lengths for the catalog,
Evidence journal, query history, DecisionTrace journal, journal archives, and
recovery bundles. Run it from the Compose project directory:

```sh
docker compose run --rm copilot usage --root /data
```

The report is scoped to the tenant root and refuses symlinks, path traversal,
special files, or incomplete directory scans. It reports logical bytes, not
allocated filesystem blocks; it is a point-in-time measurement, not a quota,
reservation, or prediction of future growth. Missing artifact paths are shown
as zero/absent. Keep backup headroom beyond the reported total.

## Remove

This permanently deletes the application data as well as the container:

```sh
docker compose down --volumes
```

Do not use `--volumes` if you want to keep your catalog, history, and evidence.

## Security boundary

The Compose file publishes port 8765 only on `127.0.0.1`, drops Linux
capabilities, enables no-new-privileges, uses a read-only container root
filesystem, applies CPU/memory/process limits, and persists state in a
dedicated Docker volume.

The app's unauthenticated HTTP listener is enabled only by the explicit
`--allow-insecure-container-bind` option. The CLI cannot verify Docker's host
port-publishing rule: the provided Compose file enforces the loopback-only
host binding. Use this flag only with that Compose configuration. Do not change the
port mapping to `0.0.0.0:8765:8765`, expose it to a LAN/VPN/public interface,
or reuse this mode on a shared/untrusted Docker network. For remote access,
use the separately documented TLS and principal-authentication deployment
configuration. Browser sessions and multi-user authorization are not yet
available in this alpha release.

The default provider is deterministic rules; no model download, API key, or
Ollama installation is required. Ollama can be configured separately by an
operator, but it is not part of this one-command quick start.

## Import your own CSV or Parquet data

The local CLI accepts only explicitly selected relative paths. It does not
crawl directories, expand globs, fetch URLs, or upload source data. The import
requires an explicit operator authorization attestation; this is an assertion,
not legal verification or a redistribution license.

For a no-Git, no-Python workstation workflow, put source files in an `input`
folder and create an `output` folder. Run the official image as a one-shot
container; the source mount is read-only, network access is disabled, and only
the selected output directory is writable:

```sh
mkdir -p input output
docker pull ghcr.io/mojtaba-arvin/data-to-decision-copilot:latest
docker run --rm --network none --read-only \
  --tmpfs /tmp:rw,noexec,nosuid,nodev,size=64m,mode=1777 \
  --user "$(id -u):$(id -g)" \
  -v "$PWD/input:/input:ro" \
  -v "$PWD/output:/data" \
  ghcr.io/mojtaba-arvin/data-to-decision-copilot:latest \
  ingest --root /input \
  --file orders.csv \
  --output /data/analytics.duckdb \
  --i-am-authorized-to-process-inputs
```

Repeat `--file` for each explicitly selected CSV or Parquet file. The first
import uses deterministic table names `source_0001`, `source_0002`, and so
on. The command creates a private catalog and an adjacent
`analytics.duckdb.provenance.json` sidecar. Both refuse overwrite. The sidecar
contains resource hashes, byte sizes, media types, schema fingerprint, table
metadata, catalog digest, and the operator attestation; it contains no source
rows, sample values, or source paths. CSV schema inference is bounded and may
not represent rare values.

To query the imported catalog with the local application, start the image
against the same output directory:

```sh
docker run --rm --read-only \
  --tmpfs /tmp:rw,noexec,nosuid,nodev,size=64m,mode=1777 \
  --user "$(id -u):$(id -g)" \
  -p 127.0.0.1:8765:8765 \
  -v "$PWD/output:/data" \
  ghcr.io/mojtaba-arvin/data-to-decision-copilot:latest \
  serve --catalog /data/analytics.duckdb \
  --evidence-db /data/evidence.sqlite \
  --history-db /data/history.sqlite \
  --trace-db /data/traces.sqlite \
  --host 0.0.0.0 --port 8765 --allow-insecure-container-bind
```

Open [http://localhost:8765](http://localhost:8765). The host port is bound to
loopback only. Stop the container with Ctrl-C. Do not run import concurrently
with a live Engine using the same catalog; stop the application, import, verify,
then restart it.

Technical import validity and queryability do not establish semantic meaning,
business correctness, representativeness, or decision quality. No automatic
cleaning, coercion, imputation, or semantic mapping is performed.

## Registry visibility (maintainer setup)

The image is published to GitHub Container Registry by
`.github/workflows/docker-publish.yml`. After the first successful publish,
the repository maintainer must set the GHCR package visibility to **Public**
once in the package's GitHub settings. Until that is done, anonymous users
cannot pull the image. This is a one-time registry setting, not a setup step
for end users.

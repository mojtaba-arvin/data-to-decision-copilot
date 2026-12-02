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

## Use your own data

The default database is synthetic demo data. To use a prepared DuckDB catalog,
copy it into the Docker volume as `analytics.duckdb` before first startup, or
adapt the Compose volume and `D2D_CATALOG` environment setting for an
operator-managed mount. The application does not currently provide a
non-technical CSV/Excel import wizard.

## Registry visibility (maintainer setup)

The image is published to GitHub Container Registry by
`.github/workflows/docker-publish.yml`. After the first successful publish,
the repository maintainer must set the GHCR package visibility to **Public**
once in the package's GitHub settings. Until that is done, anonymous users
cannot pull the image. This is a one-time registry setting, not a setup step
for end users.

# Run Data-to-Decision Copilot locally with Docker

This is the easiest supported way to try the open-source application. It does
not require Git, Python, uv, a source checkout, or a build on the user's
computer. Install Docker Desktop (Windows/macOS) or Docker Engine plus the
Compose plugin (Linux), then use the published image.

## Start

1. Create a new empty folder, for example `d2d-local`.
2. Download [compose.yaml](../../compose.yaml) into that folder. No other
   project files are required.
3. Create the first administrator interactively. There is no default
   username or password; the password is entered through the terminal and is
   never placed in the Compose file, environment, or image:

```sh
docker compose run --rm --entrypoint d2d copilot host bootstrap \
  --tenant-root /data \
  --auth-db /data/auth.sqlite \
  --tenant-id local \
  --username admin
```

4. Start the application:

```sh
docker compose up -d
```

5. Open [http://localhost:8765](http://localhost:8765) and sign in using the
   administrator credentials created in step 3. On first start, the container
   creates a small synthetic sales database. Try `count rows in sales`; the
   sample contains four rows. The browser UI also supports Persian and English.

The browser host uses an opaque server-side session cookie, CSRF protection,
strict loopback Host/Origin checks, and server-derived user capabilities.
Signing out revokes the session. If the named volume is deleted, the local
users and sessions are deleted with it; bootstrap must be repeated for a fresh
volume.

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
dedicated Docker volume. The default Compose entrypoint runs the authenticated
browser reference host; it does not enable the legacy unauthenticated REST
listener.

The first administrator is created explicitly with `d2d host bootstrap`.
The host refuses to start until the auth database contains a bootstrapped
administrator. Browser requests use server-side opaque sessions, HttpOnly
cookies, CSRF checks, strict Host/Origin validation, and server-derived
ExecutionContext capabilities. The host binds to the container interface only through the explicit
`--allow-container-bind` option and accepts only the configured public origin
`http://127.0.0.1:8765`; Compose publishes that port on host loopback only.
This exception is necessary for Docker's port forwarding to reach the service.
Keep the Compose network private to trusted services, do not attach untrusted
containers to it, and do not change the host mapping to
`0.0.0.0:8765:8765`. Remote access is not enabled by this profile; a separately
reviewed TLS reverse-proxy and authenticated remote-access profile is required.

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

To run the authenticated browser host against the imported catalog,
create the first administrator in the same output directory, then start the
image in host mode:

```sh
docker run --rm -it --entrypoint d2d \
  -v "$PWD/output:/data" \
  ghcr.io/mojtaba-arvin/data-to-decision-copilot:latest \
  host bootstrap --tenant-root /data --auth-db /data/auth.sqlite \
  --tenant-id local --username admin

docker run --rm --read-only \
  --tmpfs /tmp:rw,noexec,nosuid,nodev,size=64m,mode=1777 \
  --publish 127.0.0.1:8765:8765 \
  --env D2D_HOST_MODE=1 \
  --env D2D_DATA_DIR=/data \
  --env D2D_CATALOG=/data/analytics.duckdb \
  --env D2D_AUTH_DB=/data/auth.sqlite \
  --mount "type=bind,source=$PWD/output,target=/data" \
  ghcr.io/mojtaba-arvin/data-to-decision-copilot:latest
```

Open [http://localhost:8765](http://localhost:8765) and sign in with the
administrator credentials. Stop the container with Ctrl-C. Do not run import
concurrently with a live Engine using the same catalog; stop the application,
import, verify, then restart it.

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

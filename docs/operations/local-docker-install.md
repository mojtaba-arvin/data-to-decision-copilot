# Run Data-to-Decision Copilot locally with Docker

This is the supported no-Git, no-Python local installation. Install Docker
Desktop (Windows/macOS) or Docker Engine plus the Compose plugin (Linux), then
use the published image and the single Compose file.

## Start the browser application

1. Create an empty folder, for example `d2d-local`.
2. Download [compose.yaml](../../compose.yaml) into that folder. No other
   project files are required.
3. Create the first administrator interactively. There is no default
   username or password; the password is entered through the terminal and is
   never placed in the Compose file, environment, or image:

```sh
docker compose run --rm --entrypoint d2d copilot host bootstrap \
  --tenant-root /data \
  --auth-db /data/auth/auth.sqlite \
  --tenant-id local \
  --username admin
```

4. Start the application:

```sh
docker compose up -d
```

5. Open [http://127.0.0.1:8765](http://127.0.0.1:8765) and sign in using the
   administrator credentials created in step 3. On first start, the container
   creates a small synthetic sales database. Try `count rows in sales`; the
   sample contains four rows. The browser UI also supports Persian and English.

The browser host uses an opaque server-side session cookie, CSRF protection,
strict loopback Host/Origin checks, and server-derived user capabilities.
Signing out revokes the session. User credentials and sessions live in the
separate auth volume; catalog, query history, evidence, and decision traces
live in the data volume.

## Resource limits

The default browser host limit is 2 GiB, 2 CPU cores, and 64 processes. The
2 GiB / 2-core / 64-process profile is measured by the Docker sizing workflow.
The optional MCP adapter has a separate conservative ceiling of 1 GiB, 1
core, and 64 processes; it is independently configurable and is not a
throughput or latency guarantee.

Override limits in a `.env` file beside `compose.yaml`:

```dotenv
D2D_MEMORY_LIMIT=2g
D2D_CPU_LIMIT=2.0
D2D_PIDS_LIMIT=64
D2D_MCP_MEMORY_LIMIT=1g
D2D_MCP_CPU_LIMIT=1.0
D2D_MCP_PIDS_LIMIT=64
```

The values above are the defaults. Increase or reduce them for the host's
available resources and workload; keep the MCP adapter's limits separate
from the Engine-owning browser host.

## Upgrading an existing single-volume install

The previous Compose layout stored the browser-host database at
`/data/auth.sqlite` inside the data volume. The current layout keeps the
same default data-volume name for a checkout in the
`data-to-decision-copilot` directory and adds a separate auth volume.

1. Stop the old stack with `docker compose down`. Do **not** use
   `--volumes`; the existing data volume must be retained.
2. Back up the old data volume before upgrading.
3. If the old Compose project name was not `data-to-decision-copilot`
   (for example, the file was downloaded into a differently named folder), or
   the volume name was customized, set `D2D_DATA_VOLUME` in `.env` to the
   exact existing Docker volume name. The default is
   `data-to-decision-copilot_d2d-data`.
4. Start the new Compose stack. Before the browser host becomes healthy, its
   entrypoint uses SQLite's backup API to copy the legacy auth database into
   `/data/auth/auth.sqlite`, runs an integrity check, applies private file
   permissions, and removes the legacy database and sidecars from the data
   volume. Existing users are retained; re-bootstrap is not required.
5. The migration fails closed if both the legacy and split auth databases
   already exist. Back up both volumes and reconcile them manually rather
   than allowing the startup path to choose one.

This automatic migration covers the previous default `/data/auth.sqlite`
path. If `D2D_AUTH_DB` was customized, migrate that database explicitly
before starting the new stack.

### Rolling back to the previous Compose layout

Stop the new stack without deleting volumes. Copy the current auth database
back to the legacy path while both volumes are mounted:

```bash
docker compose run --rm --entrypoint python copilot -c 'import os,sqlite3; source=sqlite3.connect("file:/data/auth/auth.sqlite?mode=ro",uri=True); target=sqlite3.connect("/data/auth.sqlite"); source.backup(target); assert target.execute("PRAGMA integrity_check").fetchone()==("ok",); target.close(); source.close(); os.chmod("/data/auth.sqlite",0o600); os.unlink("/data/auth/auth.sqlite"); [os.path.exists(p) and os.unlink(p) for p in ("/data/auth/auth.sqlite-wal","/data/auth/auth.sqlite-shm")]'
```

Then restore the previous Compose file and image and start that stack. The
legacy image uses `/data/auth.sqlite`; the separate auth volume remains
untouched and can be reused if you upgrade again. The opt-in MCP service is
not available while running the previous Compose layout.

## Enable the authenticated MCP endpoint

MCP is opt-in. The default `docker compose up -d` does not start the MCP
process or publish port 8766. First provision a client for an active local
user; the secret is displayed once and is not stored in Compose or the image:

```sh
docker compose run --rm --entrypoint d2d copilot host mcp client-create \
  --tenant-root /data/auth \
  --auth-db /data/auth/auth.sqlite \
  --mcp-auth-db /data/auth/mcp-auth.sqlite \
  --tenant-id local \
  --owner admin \
  --scope mcp:connect \
  --scope query:execute
```

Store the displayed client ID and secret in a suitable client-side secret
manager. Do not put them in `.env`, shell history, Compose files, tickets, or
logs. Start the optional service:

```sh
docker compose --profile mcp up -d
```

The Streamable HTTP endpoint is
[http://127.0.0.1:8766/mcp](http://127.0.0.1:8766/mcp), with OAuth issuer
`http://127.0.0.1:8766`. The client uses OAuth 2.1 client credentials.
The service is published on host loopback only. The MCP container mounts the
auth volume but not the catalog/evidence data volume; it forwards authorized
tools through the authenticated browser host and never opens a second Engine.

Manage client credentials with the operator CLI:

```sh
docker compose run --rm --entrypoint d2d copilot host mcp client-list \
  --tenant-root /data/auth --auth-db /data/auth/auth.sqlite \
  --mcp-auth-db /data/auth/mcp-auth.sqlite --tenant-id local --owner admin

docker compose run --rm --entrypoint d2d copilot host mcp client-revoke \
  --tenant-root /data/auth --auth-db /data/auth/auth.sqlite \
  --mcp-auth-db /data/auth/mcp-auth.sqlite --tenant-id local \
  --client-id CLIENT_ID

docker compose run --rm --entrypoint d2d copilot host mcp client-rotate \
  --tenant-root /data/auth --auth-db /data/auth/auth.sqlite \
  --mcp-auth-db /data/auth/mcp-auth.sqlite --tenant-id local \
  --client-id CLIENT_ID
```

Rotation displays the new secret once and revokes the previous access tokens.
Client grants are intersected with the current owner's role capabilities;
revoking a user, changing the password, or changing the role invalidates the
associated client access.

For a trusted TLS reverse proxy, set the exact public MCP origin, for example
`D2D_MCP_PUBLIC_URL=https://mcp.example.com`, and attach the proxy to the
Compose network so it can reach `mcp:8766`. Configure it to preserve the exact
Host and Origin for that HTTPS origin, terminate TLS, and expose no direct
unauthenticated route. Keep the published host mapping loopback-only and do
not attach untrusted containers to the Compose network. Do not expose port
8766 directly on a LAN interface. The browser UI remains on its loopback
origin; this proxy setting applies to MCP only.

## Stop and restart

To stop without deleting data:

```sh
docker compose --profile mcp down
```

Start the browser host again with `docker compose up -d`. If MCP is enabled,
use `docker compose --profile mcp up -d` to start both services. The named
volumes preserve application data, local users, MCP client digests, and
revocation state.

To see startup and application logs:

```sh
docker compose logs -f
```

## Full-volume backup and restore

Stop the services before taking a filesystem-level backup so SQLite databases
are quiescent. The product recovery command backs up product artifacts; this
full-volume procedure additionally includes the separate local-auth and MCP
credential databases.

The default volume names are
`data-to-decision-copilot_d2d-data` and
`data-to-decision-copilot_d2d-auth`. If you override `D2D_DATA_VOLUME` or
`D2D_AUTH_VOLUME`, substitute those names below.

```sh
docker compose --profile mcp down
mkdir -p backups
chmod 0777 backups

docker run --rm --read-only \
  --mount type=volume,source=data-to-decision-copilot_d2d-data,target=/data,readonly \
  --mount type=volume,source=data-to-decision-copilot_d2d-auth,target=/auth,readonly \
  --mount type=bind,source="$PWD/backups",target=/backup \
  --entrypoint sh ghcr.io/mojtaba-arvin/data-to-decision-copilot:latest -c '
    set -eu
    tar --exclude=./auth -czf /backup/data.tar.gz -C /data .
    tar -czf /backup/auth.tar.gz -C /auth .
  '
```

Protect both archives as sensitive backups. The auth archive contains password
hashes, session state, and digests for MCP client secrets and access tokens;
it must not be published as a CI artifact or stored in an untrusted location.

To restore both volumes from those archives:

```sh
docker volume rm data-to-decision-copilot_d2d-data data-to-decision-copilot_d2d-auth
docker volume create data-to-decision-copilot_d2d-data
docker volume create data-to-decision-copilot_d2d-auth

docker run --rm --user 0:0 --read-only \
  --mount type=volume,source=data-to-decision-copilot_d2d-data,target=/data \
  --mount type=volume,source=data-to-decision-copilot_d2d-auth,target=/auth \
  --mount type=bind,source="$PWD/backups",target=/backup,readonly \
  --entrypoint sh ghcr.io/mojtaba-arvin/data-to-decision-copilot:latest -c '
    set -eu
    tar -xzf /backup/data.tar.gz -C /data
    tar -xzf /backup/auth.tar.gz -C /auth
    chown -R 10001:10001 /data /auth
    chmod -R go-rwx /data /auth
  '

docker compose up -d
# If MCP is enabled:
docker compose --profile mcp up -d
```

Restore both volumes together. Restoring only the data volume loses local
users and MCP credentials; restoring only the auth volume loses the catalog
and evidence state. Verify login, a representative query, and an MCP client
after restore before allowing normal use.

## Update and rollback

Take a full-volume backup before every image update. Then update the browser
profile:

```sh
docker compose pull
docker compose up -d
```

If MCP is enabled, include the profile:

```sh
docker compose --profile mcp pull
docker compose --profile mcp up -d
```

For repeatable deployments, pin the image to a published `sha-<commit>` or
release tag instead of `latest`. The legacy single-volume auth migration and
its reverse copy are documented above. For any other non-backward-compatible
data migration, stop the services and restore both pre-update volumes before
starting the previous image. Until the schema compatibility and stable-release
gates are complete, do not assume that rolling back the image alone reverses
a database migration.

## Inspect storage usage

The read-only usage report measures logical file lengths for the catalog,
evidence journal, query history, DecisionTrace journal, journal archives, and
recovery bundles. Run it from the Compose project directory:

```sh
docker compose run --rm copilot usage --root /data
```

The report is scoped to the tenant data root and refuses symlinks, path
traversal, special files, or incomplete directory scans. It reports logical
bytes, not allocated filesystem blocks; it is a point-in-time measurement,
not a quota, reservation, or prediction of future growth. The auth volume is
separate and is not included in this product-data usage report.

## Remove

This permanently deletes both volumes, including catalog data, local users,
sessions, MCP clients, and revocation state:

```sh
docker compose --profile mcp down --volumes
```

Do not use `--volumes` if you want to keep any of that state.

## Security boundary

The browser and MCP ports are published only on `127.0.0.1`. Both services
drop Linux capabilities, enable no-new-privileges, use read-only container
root filesystems, apply CPU/memory/process limits, and use explicit stop
grace periods. Product data and local credentials use separate named volumes.
The MCP process mounts only the auth volume; it cannot read the catalog or
evidence files directly.

The first administrator is created explicitly with `d2d host bootstrap`.
The browser host refuses to start until the auth database contains a
bootstrapped administrator. Browser requests use server-side opaque sessions,
HttpOnly cookies, CSRF checks, strict Host/Origin validation, and
server-derived ExecutionContext capabilities. The MCP host uses OAuth 2.1
client credentials, server-derived user and tenant identity, per-tool scopes,
short-lived tokens, revocation, and redacted audit events. Secrets are
displayed only at client creation/rotation; only digests are persisted.

The browser host binds to the container interface only through the explicit
`--allow-container-bind` option and accepts only its configured loopback
public origin `http://127.0.0.1:8765`. The MCP service has its own explicit
container-bind opt-in and accepts only the configured MCP public origin.
Keep the Compose network private to trusted services. Do not change either
published host mapping to `0.0.0.0`.

The default provider is deterministic rules; no model download, API key, or
Ollama installation is required. Ollama can be configured separately by an
operator, but it is not part of this one-command quick start.

## Import your own CSV or Parquet data

The local CLI accepts only explicitly selected relative paths. It does not
crawl directories, expand globs, fetch URLs, or upload source data. The import
requires an explicit operator authorization attestation; this is an assertion,
not legal verification or a redistribution license.

For a no-Git, no-Python workstation workflow, put source files in an `input`
folder and create `output` and `auth` folders. Run the official image as a
one-shot container; the source mount is read-only, network access is disabled,
and only the selected output directory is writable:

```sh
mkdir -p input output auth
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

To run the authenticated browser host against the imported catalog, create
the administrator in the separate auth folder, then start the image in host
mode:

```sh
docker run --rm -it --entrypoint d2d \
  -v "$PWD/output:/data" -v "$PWD/auth:/data/auth" \
  ghcr.io/mojtaba-arvin/data-to-decision-copilot:latest \
  host bootstrap --tenant-root /data --auth-db /data/auth/auth.sqlite \
  --tenant-id local --username admin

docker run --rm --read-only \
  --tmpfs /tmp:rw,noexec,nosuid,nodev,size=64m,mode=1777 \
  --publish 127.0.0.1:8765:8765 \
  --env D2D_HOST_MODE=1 \
  --env D2D_DATA_DIR=/data \
  --env D2D_CATALOG=/data/analytics.duckdb \
  --env D2D_AUTH_DB=/data/auth/auth.sqlite \
  --mount "type=bind,source=$PWD/output,target=/data" \
  --mount "type=bind,source=$PWD/auth,target=/data/auth" \
  ghcr.io/mojtaba-arvin/data-to-decision-copilot:latest
```

Open [http://127.0.0.1:8765](http://127.0.0.1:8765) and sign in with the
administrator credentials. Stop the container with Ctrl-C. Do not run import
concurrently with a live Engine using the same catalog; stop the application,
import, verify, then restart it. The optional MCP profile is documented for
the Compose deployment; this one-shot import example starts only the browser
host.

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

# Linux Docker sandbox for untrusted analytics workloads

The existing --isolated-worker option provides process separation and resource
limits only. It is not a security sandbox. For Linux deployments that must
execute untrusted catalog queries, build and explicitly select the Docker
worker image described here. Until the adversarial integration gate passes
on the target deployment, arbitrary untrusted catalogs remain unsupported.

## Build and pin the worker image

Build the image from the repository root:

```sh
docker build --file docker/sandbox.Dockerfile --tag d2d-sandbox:release .
docker image inspect --format="{{.Id}}" d2d-sandbox:release
```

Pass the resulting immutable local image ID (sha256 followed by 64 lowercase
hexadecimal characters) to the CLI. The runtime uses --pull=never, so it
cannot silently download or replace the image during a query.

```sh
d2d query --catalog /srv/d2d/catalog.duckdb \
  --isolated-worker \
  --sandbox-image sha256:IMAGE_ID \
  --question "Summarize the approved catalog"
```

The catalog must be a regular, non-symlink file and readable by numeric
container identity 65534:65534. Grant that identity read-only access using
file permissions or an ACL; do not make the catalog writable. The worker
mounts only that exact file at /catalog/catalog.duckdb, not its parent
directory. Paths containing commas are rejected because Docker mount syntax
uses comma-delimited options.

## Enforced container boundary

Each query runs in a fresh container with:
- Network namespace disabled (--network=none); no outbound network access.
- Read-only container root filesystem and exactly one read-only host bind mount
  for the catalog file.
- Dedicated unprivileged UID/GID 65534:65534, all Linux capabilities dropped,
  and no-new-privileges enabled.
- Docker default seccomp profile; the host may add a stricter AppArmor or
  SELinux policy.
- Memory and memory+swap capped at the configured worker memory ceiling;
  one CPU, at most 32 processes, and 64 file descriptors.
- A 64 MiB noexec/nosuid/nodev tmpfs at /tmp; no writable host mount.
- Parent-side wall-clock deadline. On timeout/cancellation the parent reads
  the container ID file, issues docker kill, and terminates the Docker client
  process group.

The image is built from the project lockfile, runs the worker as UID 65534,
and has no credentials. It does not contain or mount the host Docker socket.

## Trust boundary and limitations

This mode requires a trusted local Linux Docker Engine and a preloaded image.
Access to the Docker daemon is effectively host-root authority; keep the
daemon API/socket private and grant access only to the D2D service identity.
Do not run the worker on a shared Docker daemon controlled by untrusted users.
The container boundary does not defend against a compromised host kernel,
Docker daemon, malicious image supply chain, or unsafe host configuration.

This option is Linux-host only. macOS/Windows Docker Desktop and non-Docker
runtimes are not covered by this guarantee. --isolated-worker without
--sandbox-image remains process isolation only and must not be described as
a complete sandbox.

The dedicated Docker integration workflow builds the image and verifies a
read-only query, denial of an unrelated host file, and denial of network
egress. Production rollout still requires review of host cgroups, daemon
permissions, image provenance, and adversarial tests on the actual deployment
platform. Multi-tenant authorization remains separately blocked on #33.
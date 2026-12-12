# Tenant runtime sizing baseline — 2026-12-12

## Provenance

- Repository: `mojtaba-arvin/data-to-decision-copilot`
- Benchmark source PR: [#363](https://github.com/mojtaba-arvin/data-to-decision-copilot/pull/363)
- PR head used for this run: `65e788a1b29fc282a63e838bb871c11b2236d223`
- Docker image source commit (GitHub pull-request merge ref): `354bc568241a55bf5a6726bb57fb19c88e75f61c`
- Workflow run: [#48944842987 — Docker local install smoke](https://github.com/mojtaba-arvin/data-to-decision-copilot/actions/runs/48944842987)
- Workflow artifact: `d2d-docker-acceptance-354bc568241a55bf5a6726bb57fb19c88e75f61c` (artifact ID `16604660127`; SHA-256 `afabb19c351bf5cc97cdbbfc0cf2f8acc10db57868040720fe1469e45bb0c2de`)
- Artifact expiry: 2027-01-11
- Package: `0.0.2`; Python: `3.13.18`
- Image reference: `d2d-local-smoke:354bc568241a55bf5a6726bb57fb19c88e75f61c`
- Docker image-config digest: `sha256:9bf9febe2212ad36f3cedc2b3477add5630c37f54c1191c31611e4cf35fa3fc8`

The image digest above is the local Docker image **config digest**, not a
registry OCI manifest digest. Each raw JSON report was emitted by the benchmark
script and uploaded under `sizing/` in the workflow artifact.

## Controlled environment

| Resource | Enforced value |
|---|---:|
| CPU quota | 2 cores |
| Container memory limit | 2 GiB |
| PID limit | 64 |
| DuckDB memory limit | 256 MiB |
| DuckDB threads | 1 |
| DuckDB temporary spill | Disabled (`0B`) |
| Network | None |
| Root filesystem | Read-only |
| Container capabilities | Dropped; no-new-privileges enabled |

Each profile ran in a separate container. The cgroup-v2 values, image
reference/digest, package version, and workflow provenance were measured and
asserted by the acceptance workflow.

## Measured results

| Profile | Rows | DuckDB file | Peak RSS | Process CPU | Logical disk growth | Schema p95 | Planning p95 | Query-to-evidence p95 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Small | 10,000 | 0.512 MiB | 95.15 MiB | 0.254 s | 0.543 MiB | 12.031 ms | 1.596 ms | 14.063 ms |
| Moderate | 100,000 | 0.512 MiB | 96.02 MiB | 0.451 s | 0.555 MiB | 5.555 ms | 0.067 ms | 13.580 ms |
| Large | 1,000,000 | 2.512 MiB | 115.82 MiB | 0.480 s | 2.543 MiB | 11.458 ms | 1.684 ms | 13.631 ms |

Evidence journal footprint: small 11 records / 32 KiB; moderate 21 records /
44 KiB; large 11 records / 32 KiB. Each profile includes one warm-up followed
by its configured measured iterations (10, 20, and 10 respectively).

## Interpretation and limits

- The one-million-row synthetic profile completed with 115.82 MiB peak process
  RSS and 2.543 MiB logical file growth under the enforced 2-core / 2-GiB
  container envelope. This is a useful regression baseline for this exact
  synthetic workload and image, not a production capacity guarantee.
- The query-to-evidence latency is for one deterministic `COUNT(*)` query.
  It does not represent broad analytical SQL, concurrent tenants, network
  ingress, authentication overhead, model inference, or mixed read/write load.
- Process CPU time includes dataset generation, setup, warm-up, and benchmark
  execution; it is not query-only CPU time.
- Peak RSS includes setup and warm-up. Disk growth is the sum of logical
  regular-file lengths in the isolated benchmark directory; filesystem
  allocation overhead and physical blocks are excluded.
- DuckDB's 0.512-MiB file size for both 10k and 100k rows reflects file
  allocation/compression behavior and must not be extrapolated linearly.
- Process and cgroup measurements describe the whole benchmark container.
  They are not per-tenant OS accounting and do not weaken the
  single-process-per-tenant-root deployment boundary.
- No external or customer data and no LLM inference were used.

Re-run the profiles using the commands and constraints in
[`benchmarks/README.md`](../README.md). Compare results only when the image,
Python/package versions, dataset generator, and enforced resource envelope are
equivalent.

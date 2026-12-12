# Evaluation and benchmark

Run the deterministic semantic benchmark and the sizing-harness tests with:

```bash
uv run pytest tests/test_benchmark.py -q
uv run pytest --cov=d2d --cov-report=term-missing
```

The semantic benchmark compares exact typed QueryPlans for the supported
English count, aggregation/grouping, and projection forms, and verifies
fail-closed rejection of unsupported SQL-like input. Persian/English plan
equivalence is covered by the dedicated semantic-planner regression tests.
Accuracy is a regression metric for this small supported grammar, not a
measure of general NL-to-SQL capability.

## Reproducible sizing profiles

Run the deterministic synthetic-data profiles:

```bash
uv run python benchmarks/run_benchmark.py --profile small --output artifacts/sizing/small.json
uv run python benchmarks/run_benchmark.py --profile moderate --output artifacts/sizing/moderate.json
uv run python benchmarks/run_benchmark.py --profile large --output artifacts/sizing/large.json
```

The checked-in profile presets are:

| Profile | Rows | Measured iterations | Warm-up |
|---|---:|---:|---:|
| small | 10,000 | 10 | 1 |
| moderate | 100,000 | 20 | 1 |
| large | 1,000,000 | 10 | 1 |

Use `--rows` and `--iterations` only for an explicitly customized run; the
report retains the selected profile name and records the actual values. The
synthetic `sales` table has three columns (`id BIGINT`, `region VARCHAR`,
`amount DOUBLE`) and two deterministic region values. No external or
customer-provided dataset is read.

Each JSON report records:

- Exact dataset row/column dimensions, distinct region count, and DuckDB file size.
- Package and Python versions, platform, image reference, image digest, and digest kind.
- Detected cgroup-v2 CPU, memory, and PID limits with measured/unavailable states.
- Process CPU time, peak RSS, DuckDB memory/thread configuration, and query-stage median/p95 latency.
- Evidence-journal records/bytes and total logical file growth in the isolated benchmark directory.

A measured 2026-12-12 baseline, with the exact source SHA, image-config
digest, workflow artifact digest, and interpretation limits, is published in
[the tenant runtime sizing baseline](results/2026-12-12-tenant-runtime-baseline.md).
The baseline is tied to its recorded benchmark source commit; later runs should
be compared as new observations rather than silently replacing that record.

The Docker acceptance workflow runs all three profiles in separate offline
containers with `--cpus=2 --memory=2g --pids-limit=64`, DuckDB memory limited
to 256 MB, one DuckDB thread, and temporary spill disabled. It verifies that
the observed cgroup limits, image identity, dataset dimensions, peak RSS, and
disk growth are present, then uploads the JSON files under `sizing/` in the
`d2d-docker-acceptance-<commit-sha>` workflow artifact.

For local Docker runs, pass the same resource flags and set
`D2D_IMAGE_REF`, `D2D_IMAGE_DIGEST`, and `D2D_IMAGE_DIGEST_KIND`. A local
Docker image ID is a config digest, not a registry OCI manifest digest; reports
label the digest kind rather than conflating them. Host runs without cgroup v2
or image metadata report those measurements as unavailable instead of
inventing limits.

These are controlled regression measurements, not universal capacity
guarantees. Peak RSS includes setup and warm-up. Disk growth is the sum of
logical regular-file lengths, not allocated filesystem blocks or physical
capacity. Process and cgroup measurements describe the benchmark container,
not per-tenant OS accounting. Record the runner/image identity and compare
profiles only under equivalent limits before using them to guide deployment
sizing. Do not extrapolate linearly beyond the measured range without a
separate workload model.

Model inference is not run in ordinary CI. Local Ollama smoke and model-quality
evaluation must be recorded separately with the model tag, hardware, prompt
version, dataset version, and raw outputs.

# ADR 0024: local user-file catalog onboarding

- **Status:** Accepted; Level 1 importer implemented, final acceptance verification in progress
- **Date:** 2026-12-06
- **Tracking:** [Issue #324](https://github.com/mojtaba-arvin/data-to-decision-copilot/issues/324)
- **Related:** ADR 0003 (bounded DataSource), ADR 0004 (bounded file sources), ADR 0020 (tenant-scoped runtime), ADR 0022 (Python-first Engine), ADR 0023 (host-owned identity and trust boundaries), #236, #276.

## Context

The local product currently starts with a synthetic DuckDB catalog. An operator can replace it with an already prepared DuckDB file by mounting/copying that file into the Docker data volume. The supported local Docker installation guide explicitly states that a non-technical CSV/Excel import wizard is not available.

The repository already has a bounded CSV/Parquet implementation. FileDataSource accepts an explicit list of relative paths under one root, snapshots input files with no-follow descriptors, rejects traversal/symlinks, enforces file/count/column/byte limits, and exposes schema metadata. Its optional persistent catalog_path materializes imported relations into a DuckDB file; tests include a persistent catalog materialization case. This behavior is currently under-documented: ADR/spec 0004 describe only the default in-memory metadata mode and do not explain the persistent catalog option.

The normal DuckDB connector and query executor open persistent catalogs read-only, disable external access and bound execution. The import operation therefore belongs before Engine startup, not in the query path. The implementation gap is a safe user-facing import command, a private provenance sidecar, no-Git Docker onboarding, and a clear separation between import validity and semantic qualification.

The Data-to-Decision product is a Python-first embeddable Engine, not intrinsically an identity provider, upload server or hosted BI/data-workspace application. The host owns authentication, sessions, user/organization lifecycle and deployment. The existing tenant runtime is opt-in Linux single-process per tenant root; multi-replica coordination remains a separate capability gate (#276).

## Decision

### 1. Start at adoption Level 1: governed local intake

Deliver a supported local `d2d ingest` CLI path for explicitly selected CSV and Parquet files. A user attests they are authorized to process the files and builds a new local DuckDB catalog. The first version uses deterministic `source_0001`, `source_0002`, ... table names in explicit file order; user-defined mappings are deferred. The finished catalog is then opened by the existing read-only Engine.

The first version is a local file workflow, not a general Data Workspace. It does not need a browser upload route, user accounts, hosted storage, source discovery, external connectors, a shared catalog service, or multi-replica tenancy.

### 2. Reuse the current FileDataSource; do not add another parser

Use the existing secure snapshot/read path and DuckDB CSV/Parquet reader. Extend the adapter only to return safe metadata and SHA-256 digests for the exact no-follow snapshots. Keep deterministic table naming in the adapter; staging and publication remain CLI orchestration.

The CLI is orchestration and user-facing contract. It must not move file parsing or catalog writes into the Engine's read-only query path. No generic arbitrary-SQL import interface is added.

### 3. Build a fresh catalog and publish atomically

- Accept an explicit list of source paths relative to one configured root; no recursive walk, glob, absolute source path, URL, or implicit external access.
- Require an output catalog destination that does not already exist. Never append to, replace, or mutate an existing user catalog in this workflow.
- Create the staging database in a temporary directory on the destination filesystem, materialize the approved relations, close the writer, and reopen the staging catalog read-only.
- Verify the schema and perform a bounded query smoke check using the same read-only connector/executor contract used at runtime.
- Hash the exact source snapshots, schema snapshot, and final catalog; write a versioned private provenance sidecar with an opaque package ID and intended-use boundary.
- Publish the sidecar first with an atomic no-overwrite link, then publish the catalog with a second atomic no-overwrite link as the final commit marker. A catalog is never visible before its provenance sidecar. On ordinary failure, remove any file published by that attempt and clean staging files. An abrupt termination between the links can leave only an orphan sidecar, never a catalog without provenance; inspect/remove that orphan before retrying. The CLI verifies the staged catalog by reopening it read-only and running bounded table-count queries before publication.
- Do not let import run while an Engine process is actively serving that catalog. Document a stop → import → verify → restart lifecycle for the first release.

The catalog is the final publication marker: the sidecar is linked first and the catalog second, each with no-overwrite atomic filesystem operations on the same destination filesystem. A catalog therefore cannot become visible without its sidecar. A process crash between those operations may leave only an orphan sidecar; the importer never treats that sidecar as a usable catalog and the operator must inspect/remove it before retrying.

### 4. Keep provenance useful and private

The local sidecar is a provenance record, not a new global dataset catalog and not an externally adopted standard. It records only:
- manifest/schema version and a package ID derived from the final catalog digest;
- import timestamp and tool version;
- opaque resource ID, media type, byte size and SHA-256 per exact input snapshot;
- deterministic target table name, bounded table/column metadata and resulting schema fingerprint;
- final DuckDB catalog size and digest;
- declared processing-authorization attestation and the local analytical-query intended-use boundary.

Do not store raw rows, sample values, absolute paths, home directories, credential values, or avoidable personally identifying filename metadata. The user-provided authorization field is an attestation; it is not legal verification, a license grant, or permission to redistribute.

Keep both catalog and sidecar local/private by default. Never send input bytes or samples to GitHub, CI, telemetry, public storage, or a model provider.

### 5. Separate import validity from semantics and evidence

Import validation covers bounded parsing, file/package integrity, schema discovery and successful read-only queryability. It does not establish:
- that column names have the claimed business meaning;
- correct currency, time zone, units, entity relationships or metric definitions;
- completeness, representativeness, bias, provenance truthfulness or label quality;
- that a resulting answer is correct or a recommendation is safe.

The first release maps files in explicit argument order to unique generated names (`source_0001`, `source_0002`, ...); user-defined table mapping is deferred. The Engine's semantic/planning/evidence boundaries remain unchanged. Semantic definitions and query-derived evidence are separate capabilities; imported data alone is not evidence that a business decision is correct.

### 6. Keep the public Engine and host boundaries intact

- No upload HTTP route is added to the Engine.
- No login, browser session, user/org lifecycle, credential, or tenant provisioning is added.
- No tenant identity is inferred from filenames, paths, command arguments, or request fields.
- The initial supported Docker use remains local single-user/loopback. Any future authenticated multi-user import must be implemented in a host application after its authentication, tenant-resource, retention/deletion, and deployment boundaries are separately accepted.
- Do not imply active/active or multi-replica support; #276 remains separate.

### 7. Local Docker is a first-class delivery path

The same import CLI must run from the official image, so workstation users do not need Git, Python, uv, or package installation. The image entrypoint passes explicit commands through to the CLI. Mount the selected input directory read-only and use a writable output mount for the new catalog and manifest. Prevent concurrent import against an active runtime and document the clean stop/import/verify/restart flow.

## Alternatives considered

### Add a browser upload wizard immediately

Rejected for the first slice. The local Docker host currently runs a loopback-only single-user reference application without browser sessions. An HTTP upload endpoint would enlarge the attack surface and require host authentication, per-request identity, file lifecycle, tenancy, storage and deletion behavior. A CLI meets the initial local user need with a smaller and testable boundary.

### Add CSV/Parquet parsing to the Engine or QueryExecutor

Rejected. The Engine opens a finalized catalog read-only. Catalog construction is a separate operator/user import operation; mixing writes into query execution would violate the read-only, evidence-first boundary.

### Create a generic Data Workspace, central platform, or mandatory service

Rejected. One local catalog builder solves the demonstrated gap. Discovery, multi-user catalog management, semantic mapping UX, sharing and managed data lifecycle may justify a later Level 2 Workspace, but are not required to make local user data usable.

### Require the user to prepare DuckDB manually

Rejected as the only supported workflow. It is a workable expert path but unnecessarily requires the user to know DuckDB and pre-materialize CSV/Parquet tables before using the product.

### Broaden the first importer to Excel, databases, URLs and object storage

Rejected. CSV/Parquet support already exists and should be made usable first. Every additional source introduces its own parser, permissions, credentials, resource limits and provenance semantics. Add a source only for a named user need and a separate acceptance contract.

## Consequences

- Users can turn their local CSV/Parquet files into a queryable catalog without waiting for a maintainer dataset or installing the development toolchain.
- The existing read-only Engine and bounded query/evidence execution remain unchanged.
- Table mapping and a provenance sidecar make imports inspectable and repeatable without storing raw data in Git or a shared service.
- The user still owns semantic meaning and source rights; import success is not domain qualification or evidence strength.
- The product remains a local-first alpha; this ADR does not make it production-ready, authenticated for arbitrary users, or multi-replica safe.

## Revisit when

Consider a Level 2 host-owned Data Workspace only after users demonstrate a need for catalog discovery/reuse, semantic mapping UI, multi-dataset lifecycle, authenticated collaboration, or tenant-scoped upload. A later proposal must define host identity/session, authorization, tenant resource mapping, storage isolation, retention/deletion, quotas, sandboxing and exact deployment topology before remote upload is enabled.

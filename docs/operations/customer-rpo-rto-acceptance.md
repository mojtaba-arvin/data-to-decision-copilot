# Customer RPO/RTO acceptance record

> **Status: template only — no service-level objective or customer acceptance is implied.** Complete one record for each named deployment. CI measurements and synthetic fixtures must not be copied into the customer-observed fields below.

## 1. Deployment and approval identity

| Field | Customer/operator value |
|---|---|
| Customer / organization | _Required_ |
| Environment and deployment identifier | _Required_ |
| Service owner / approval authority | _Required_ |
| Recovery operator and escalation contact | _Required_ |
| Change / incident / exercise ticket | _Required_ |
| Assessment date and time (UTC) | _Required_ |
| Planned next exercise / review date | _Required_ |
| Approved maintenance window and time zone | _Required_ |

Do not include credentials, private keys, bearer tokens, production records, or secret-manager values in this document. Use sanitized identifiers and evidence references.

## 2. Customer-approved recovery objectives

The customer must define the acceptable data-loss interval and restoration time from business requirements. Do not infer either value from CI or example measurements.

| Objective | Customer-approved target | Measurement start / stop definition | Business owner | Approval evidence |
|---|---|---|---|---|
| RPO — maximum acceptable data loss | _Required; customer-defined_ | Identify the last recoverable committed business event and the incident/cutoff time | _Required_ | _Required_ |
| RTO — maximum time to restore agreed service | _Required; customer-defined_ | Start at the declared recovery trigger; stop only when the agreed query-to-evidence-to-decision journey is usable | _Required_ | _Required_ |
| Maximum planned backup age | _Required; customer-defined_ | Timestamp of the latest verified recoverable backup | _Required_ | _Required_ |
| Restore exercise cadence | _Required; customer-defined_ | Frequency and trigger for a complete restore/re-query drill | _Required_ | _Required_ |

Document exclusions, dependencies, and business-hour/calendar assumptions. A process restart or successful database open alone is not a completed RTO measurement.

## 3. Backup and rebuild responsibilities

| Data / dependency | Recovery method and cadence | Storage location / system identifier | Encryption and key custody | Owner | Evidence reference |
|---|---|---|---|---|---|
| DuckDB catalog | _Required_ | _Required_ | _Required_ | _Required_ | _Required_ |
| Evidence journal | _Required_ | _Required_ | _Required_ | _Required_ | _Required_ |
| DecisionTrace journal | _Required_ | _Required_ | _Required_ | _Required_ | _Required_ |
| Query history | _Required_ | _Required_ | _Required_ | _Required_ | _Required_ |
| Original CSV/Parquet/source snapshots | _Required; state rebuild vs restore_ | _Required_ | _Required_ | _Required_ | _Required_ |
| Off-host archive copy | _Required; identify separate failure domain_ | _Required_ | _Required_ | _Required_ | _Required_ |
| TLS certificate/private key recovery | _Required; reference secret manager only_ | _Required_ | _Required_ | _Required_ | _Required_ |
| REST bearer credential recovery | _Required; reference secret manager only_ | _Required_ | _Required_ | _Required_ | _Required_ |
| Ollama model/runtime (if used) | _Required; model tag and provisioning source_ | _Required_ | _Required_ | _Required_ | _Required_ |
| Host/network/service configuration | _Required_ | _Required_ | _Required_ | _Required_ | _Required_ |

Record whether the catalog can be rebuilt from immutable source snapshots or must be restored from a full runtime bundle. Identify who verifies source snapshot checksums and who has authority to recover encryption keys. A local recovery bundle is not an off-host encrypted archive; see the separate off-host delivery work in Issue #159.

## 4. Controlled restore exercise plan

| Field | Approved exercise value |
|---|---|
| Exercise scope (full runtime / selected components) | _Required_ |
| Source deployment identifier | _Required_ |
| Target isolated environment identifier | _Required_ |
| Approved downtime window (start/end, UTC) | _Required_ |
| Production impact and traffic isolation | _Required_ |
| Backup/archive artifact identifier | _Required_ |
| Manifest and artifact SHA-256 digests | _Required_ |
| Source snapshot cutoff timestamp (UTC) | _Required_ |
| Recovery trigger timestamp (UTC) | _Required_ |
| Data-loss boundary to verify | _Required_ |
| Rollback trigger and rollback owner | _Required_ |
| Evidence retention location / ticket | _Required_ |

Preconditions:
- [ ] Customer approves the exercise window and scope.
- [ ] Source writes are quiesced or the documented consistency boundary is accepted.
- [ ] Required catalog/source snapshots and all runtime bundle artifacts are present and checksummed.
- [ ] Off-host copy and key/credential recovery dependencies are available.
- [ ] Target environment is isolated from production writes and customer traffic.
- [ ] Rollback and abort authority are assigned.

## 5. Observed exercise evidence

Record actual values after the exercise. Use UTC timestamps and exact artifact digests; do not estimate durations from log fragments.

| Observation | Actual value / evidence |
|---|---|
| Exercise start and recovery-trigger timestamps (UTC) | _Required_ |
| Selected backup/archive ID and manifest SHA-256 | _Required_ |
| Artifact inventory and SHA-256 verification result | _Required_ |
| Source-data snapshot/rebuild result | _Required_ |
| Catalog restore/rebuild and schema fingerprint | _Required_ |
| Evidence journal verification and head/count | _Required_ |
| DecisionTrace verification and evidence-reference replay | _Required_ |
| Query-history verification / accepted data-loss boundary | _Required_ |
| Credential/TLS recovery evidence (no secret values) | _Required_ |
| Service ready timestamp (UTC) | _Required_ |
| First successful agreed query-to-evidence-to-decision timestamp (UTC) | _Required_ |
| Observed data-loss interval / RPO result | _Required_ |
| Observed recovery duration / RTO result | _Required_ |
| Failed steps, deviations, and customer impact | _Required_ |
| Rollback performed? Result and evidence | _Required_ |

A passing exercise requires artifact verification, database/journal integrity, DecisionTrace-to-Evidence replay, the agreed first usable business journey, and customer confirmation of the measured data-loss boundary and recovery duration.

## 6. Deviations and remediation

| Deviation / unmet target | Impact and risk | Containment / workaround | Owner | Due date | Retest evidence |
|---|---|---|---|---|---|
| _None, or record each item_ | | | | | |

Any unmet approved RPO/RTO target remains an open release/acceptance exception until the customer owner approves a documented deviation or a successful retest closes it.

## 7. Customer sign-off

| Role | Name / identity | Decision | Date (UTC) | Ticket / evidence |
|---|---|---|---|---|
| Business/service owner | _Required_ | Approve / reject | _Required_ | _Required_ |
| Recovery operator | _Required_ | Acknowledge | _Required_ | _Required_ |
| Security / key custodian | _Required_ | Approve / reject | _Required_ | _Required_ |

**Acceptance outcome:** Pending / Approved / Rejected

**Scope and validity:** Approval applies only to the named deployment, data sources, backup configuration, keys/credentials, objectives, and tested recovery procedure. Changes to source systems, backup cadence, archive location, encryption/key custody, runtime version, or recovery dependencies require reassessment under the customer's change process.

## 8. Evidence boundary

The synthetic installed deployment drill (#127) validates application behavior and reports a synthetic recovery measurement. It does not set a customer RPO/RTO, prove customer source-data recoverability, validate off-host key custody, or approve downtime. Repository CI and maintainers must not populate customer observations, customer approvals, or production evidence.

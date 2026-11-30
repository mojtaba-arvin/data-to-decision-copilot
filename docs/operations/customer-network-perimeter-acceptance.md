# Customer network-perimeter acceptance record

> **Status: template only — not customer acceptance.** Complete this record for each real deployment that intentionally exposes the REST service beyond loopback. A repository change, synthetic CI probe, or successful application-level bind test cannot approve a customer's network perimeter.

## 1. Deployment identity and approval

| Field | Customer/operator value |
|---|---|
| Customer / organization | _Required_ |
| Environment (production, staging, etc.) | _Required_ |
| Deployment owner and approval authority | _Required_ |
| Technical operator | _Required_ |
| Service identity / host or workload identifier | _Required_ |
| Deployment region / network zone | _Required_ |
| Change / ticket reference | _Required_ |
| Assessment date and time (UTC) | _Required_ |
| Next review date | _Required_ |

Do not place credentials, bearer tokens, private keys, or other secret values in this record.

## 2. Approved service exposure

| Field | Approved value |
|---|---|
| Listen interface and port | _Required_ |
| Reverse proxy / load balancer (if any) | _Required, otherwise N/A_ |
| Public or private ingress address | _Required_ |
| Trusted source CIDRs (smallest practical ranges) | _Required_ |
| Explicitly denied source ranges / default-deny control | _Required_ |
| Egress policy and approved destinations | _Required_ |
| Firewall / security-group rule owner | _Required_ |
| Rule-set revision or evidence reference | _Required_ |

Confirm that the service is still a **single-tenant shared-token deployment**. This record does not grant per-user identity, RBAC, quotas, tenant isolation, or support for untrusted users.

## 3. Ingress and egress controls

Record the actual controls, not intended configuration.

| Direction | Source / destination | Protocol and port | Action | Control location / rule ID | Evidence reference |
|---|---|---|---|---|---|
| Ingress | Approved trusted CIDR | HTTPS / approved port | Allow | _Required_ | _Required_ |
| Ingress | Unapproved source | HTTPS / approved port | Deny | _Required_ | _Required_ |
| Ingress | All other sources | Any | Deny by default | _Required_ | _Required_ |
| Egress | Explicitly approved destinations only | As required | Allow | _Required_ | _Required_ |
| Egress | Other destinations | Any | Deny by default where supported | _Required_ | _Required_ |

Document any exception, its business justification, owner, expiry, and compensating control.

## 4. External reachability tests

Run probes from real, approved network locations. Attach sanitized command output or immutable evidence references; do not include tokens or private network details beyond what the customer approves.

| Probe | Probe location / identity | Expected result | Observed result | Timestamp (UTC) | Evidence reference | Operator |
|---|---|---|---|---|---|---|
| Request from an approved source reaches the intended HTTPS endpoint | _Required_ | Reachable | _Required_ | _Required_ | _Required_ | _Required_ |
| Request from an unapproved source cannot reach the endpoint | _Required_ | Blocked | _Required_ | _Required_ | _Required_ | _Required_ |
| Unintended ingress path is unavailable | _Required_ | Blocked | _Required_ | _Required_ | _Required_ | _Required_ |
| Unapproved outbound destination is blocked (where policy requires) | _Required_ | Blocked | _Required_ | _Required_ | _Required_ | _Required_ |

A probe that was not run must be marked **not tested**, never passed by inference from a firewall rule or CI result.

## 5. TLS and credential handling

- [ ] Verify the certificate chain against the intended trust roots.
- [ ] Verify the hostname/SAN matches the externally used service name.
- [ ] Record certificate issuer, serial/fingerprint, and expiry (never the private key).
- [ ] Verify TLS 1.2 or newer and reject invalid/expired certificates.
- [ ] Confirm the bearer token is injected from the approved secret manager/environment mechanism, not a command-line argument, source file, image, or log.
- [ ] Verify an unauthenticated request is rejected.
- [ ] Verify a request with an invalid token is rejected.
- [ ] Verify the documented credential rotation procedure and controlled service restart.
- [ ] Confirm no secret values appear in logs, tickets, screenshots, or attached evidence.

| Field | Value |
|---|---|
| Certificate fingerprint / serial | _Required_ |
| Certificate expiry (UTC) | _Required_ |
| TLS verification evidence | _Required_ |
| Secret manager / injection reference (no secret value) | _Required_ |
| Rotation procedure / evidence reference | _Required_ |
| Rotation owner and next rotation/review date | _Required_ |

## 6. Findings, exceptions, and remediation

| Finding / exception | Risk | Compensating control | Owner | Due date | Closure evidence |
|---|---|---|---|---|---|
| _None, or record each finding_ | | | | | |

Any failed or untested mandatory probe, missing default-deny control, invalid TLS configuration, or exposed credential blocks approval until remediated and retested.

## 7. Customer approval

| Role | Name / identity | Decision | Date (UTC) | Evidence / ticket |
|---|---|---|---|---|
| Deployment owner | _Required_ | Approve / reject | _Required_ | _Required_ |
| Network/security owner | _Required_ | Approve / reject | _Required_ | _Required_ |
| Service operator | _Required_ | Acknowledge | _Required_ | _Required_ |

**Acceptance outcome:** Pending / Approved / Rejected

**Scope statement:** Approval applies only to the named environment, service identity, approved interface/port, trusted source ranges, and recorded network controls at the assessment time. Changes to ingress, egress, routing, certificates, or trust ranges require reassessment under the customer's change process.

This is external customer evidence. GitHub Actions, repository maintainers, and synthetic test environments must not fill in customer values or simulate customer approval.

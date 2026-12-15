# DynamoDB retention-anchor head guard

This adapter stores the current signed retention-anchor generation and SHA-256
in a dedicated DynamoDB item. It is an integration option for deployments
that already operate AWS; it is not enabled by default and does not make
retention deletion safe by itself.

## Table contract

Create a DynamoDB table with:
- Partition key: `guard_id` (String), no sort key.
- Point-in-time recovery enabled.
- Deletion protection enabled.
- Server-side encryption enabled (AWS-owned or customer-managed KMS key).
- A separately administered AWS account or security boundary from the D2D
  host and archive storage.
- CloudTrail data-plane logging for GetItem and PutItem, with alerting for
  table deletion, restore, policy changes, and unexpected writers.

The adapter uses the single partition key value `retention-anchor-head`.
The item contains only `guard_id`, `generation`, and `sha256`. Strongly
consistent reads and conditional PutItem expressions implement read-head
and compare-and-swap. The adapter accepts only generation one for an empty
head and requires every subsequent replacement to advance by exactly one;
skipped and rollback generations are rejected before a write. No archive
bytes, private keys, or customer data are stored in DynamoDB.

## IAM and custody

Use a dedicated workload role with only `dynamodb:GetItem` and
`dynamodb:PutItem` on the exact table. Do not grant the workload role
`DeleteItem`, `DeleteTable`, `UpdateTable`, `RestoreTableFromBackup`,
or IAM administration. Table administration and recovery must be owned by
a different operator/account. Protect the table KMS key and CloudTrail
configuration under the same independent administration boundary.

Credentials must be supplied by the AWS SDK normal workload identity
chain (for example, an instance/task role or web-identity role). Never place
access keys in CLI arguments, source files, fixtures, logs, or repository
secrets. Configure bounded SDK connect/read timeouts and retry limits in the
host AWS SDK client configuration. An unavailable or ambiguous write must
fail closed; retrying the same replacement is idempotent.

## Python integration

Install and configure boto3 in the deployment environment, then inject its
DynamoDB client into DynamoDBRetentionAnchorHeadGuard:

```python
import boto3

from d2d.core.retention_anchor_dynamodb import DynamoDBRetentionAnchorHeadGuard

client = boto3.client("dynamodb", region_name="REGION")
guard = DynamoDBRetentionAnchorHeadGuard(
    client=client,
    table_name="D2D_RETENTION_ANCHOR_TABLE",
)
```

The client must be configured with explicit finite connection/read timeouts
and exactly one SDK attempt per request (total_max_attempts=1); retry policy
belongs to the caller and must remain bounded. The adapter enforces these
client settings and does not create tables, select a region,
assume roles, or acquire credentials.


## Disposable AWS qualification

The automated qualification script now requires two named AWS CLI profiles:

- `D2D_AWS_GUARD_WORKLOAD_PROFILE`: the application workload role, limited to
  `dynamodb:GetItem` and `dynamodb:PutItem` on this exact table.
- `D2D_AWS_GUARD_ADMIN_PROFILE`: the independently administered table owner.
  It must be able to inspect table protection, encryption, and backup settings.

For the automated cross-account path, the profiles must resolve to different
AWS account IDs. The script refuses to run the destructive-write probe when
both identities resolve to the same account; a same-account but separately
administered security boundary needs a separately reviewed manual evidence
package rather than an environment-variable assertion.

Provision a fresh, empty, disposable table in the administrator account, with
deletion protection, server-side encryption, and point-in-time recovery
enabled. Configure the workload role to access that table cross-account.
Then run from a host with both profiles configured through the AWS SDK profile
chain:

```sh
export AWS_REGION=us-east-1
export D2D_AWS_GUARD_TABLE=d2d-retention-anchor-qualification
export D2D_AWS_GUARD_WORKLOAD_PROFILE=d2d-retention-workload
export D2D_AWS_GUARD_ADMIN_PROFILE=d2d-retention-admin
python scripts/dynamodb_anchor_aws_qualification.py
```

The script verifies the two principal identities, administrator-visible table
deletion protection, encryption and PITR, workload strong-read/CAS behavior,
concurrent writer exclusion, lost-response idempotency, and denial of
`DeleteItem` to the workload principal. It uses only a pre-provisioned
disposable table and never creates, deletes, or modifies table configuration.
The drill mutates the guard head and therefore must never target a production
table. Preserve the command output and CloudTrail evidence under the customer's
controlled evidence process; do not commit account identifiers or logs to the
public repository.

This automated path proves a cross-account boundary and selected AWS controls;
it still does not prove all IAM policy statements, key custody, CloudTrail
retention/alerting, credential rotation/revocation, provider outage recovery,
restore/rollback procedures, or customer approval. Those remain explicit
operator checks in the qualification record.

## Limits and qualification

The deterministic contract tests and the dedicated LocalStack integration
workflow exercise strong-read requests, concurrent initialization, stale,
skipped, and rollback generations, forks, lost responses, provider read/write
outages, and malformed state against a DynamoDB-compatible API. They do not prove AWS account separation, IAM
correctness, provider availability, disaster recovery, or customer
acceptance. Before production use, run a disposable AWS integration drill
with two independent principals and verify concurrent writers, lost responses,
provider outages, credential denial and rotation, restore/rollback attempts,
and recovery. This AWS qualification is optional deployment-specific hardening, not a
product prerequisite. Local/self-hosted automatic retention deletion is governed
by #149's policy, verified-copy, anchor, audit, executor, and crash-recovery
gates and must be testable without AWS. Deployments that require a separately
administered anti-rollback boundary must complete this AWS qualification before
claiming that stronger threat model.

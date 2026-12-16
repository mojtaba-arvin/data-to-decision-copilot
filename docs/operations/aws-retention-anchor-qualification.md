# AWS DynamoDB retention-anchor qualification runbook

This is an optional operator procedure for deployments that explicitly require
an independently administered AWS anti-rollback boundary. Historical Issue #207
is closed as `not_planned`; AWS qualification is not required for local/self-hosted
implementation or use of #149. Run this procedure only when the deployment
selects that stronger threat model. LocalStack remains a compatibility test,
not AWS proof.

## 1. Required separation and evidence

Before provisioning, record:
- guard/archive AWS account ID, region, account owner, and separate administrator;
- workload account ID, workload role ARN, service owner, and operator;
- change ticket, approved maintenance window, and emergency contact;
- KMS key ARN and its independent key-administration owner;
- CloudTrail trail ARN and immutable log-retention location.

The workload principal must not administer the table, KMS key, CloudTrail,
IAM, backup/restore, or account policy. The guard account administrator must
not use the workload role for provisioning or recovery. Record both
sts get-caller-identity outputs as evidence, with session identifiers
redacted where necessary.

## 2. Provision a disposable qualification table

Use a fresh table for the qualification run; the CAS drill permanently advances
the fixed retention-anchor-head item and intentionally does not delete it.
The adapter's table contract is a String partition key named guard_id,
without a sort key.

    export AWS_REGION=us-east-1
    export TABLE_NAME=d2d-retention-anchor-qualification
    export KMS_KEY_ARN=arn:aws:kms:us-east-1:111122223333:key/REPLACE-ME

    aws dynamodb create-table \
      --region "$AWS_REGION" \
      --table-name "$TABLE_NAME" \
      --attribute-definitions AttributeName=guard_id,AttributeType=S \
      --key-schema AttributeName=guard_id,KeyType=HASH \
      --billing-mode PAY_PER_REQUEST \
      --deletion-protection-enabled \
      --sse-specification "Enabled=true,SSEType=KMS,KMSMasterKeyId=$KMS_KEY_ARN"

    aws dynamodb wait table-exists --region "$AWS_REGION" --table-name "$TABLE_NAME"

    aws dynamodb update-continuous-backups \
      --region "$AWS_REGION" --table-name "$TABLE_NAME" \
      --point-in-time-recovery-specification PointInTimeRecoveryEnabled=true

    aws dynamodb describe-table --region "$AWS_REGION" --table-name "$TABLE_NAME"
    aws dynamodb describe-continuous-backups --region "$AWS_REGION" --table-name "$TABLE_NAME"

Capture the table ARN, status, deletion-protection flag, SSE key ARN, and PITR
status. The production guard table must have deletion protection, PITR, SSE,
and a documented restore owner. Apply the same controls to the production
table only after the disposable drill and policy review.

The qualification script validates the returned table ARN against the configured
region, exact table name, and independent administrator account before it
writes anything. It requires `D2D_AWS_GUARD_KMS_KEY_ARN` to contain the exact
customer-managed KMS key ARN and verifies that the table reports `SSEType=KMS`
and the same `KMSMasterKeyArn`; AWS-owned-key SSE or a key in another account
or region is rejected before the guard head is touched. It also requires an `ACTIVE` table with exactly one String
partition key named `guard_id` and no sort key. A similarly named table in a
different account/region, a table with a different key schema, or a table still
being created is rejected before the guard head is touched.

## 3. Least-privilege workload policy

Start from deploy/aws/retention-anchor-workload-policy.json. Replace the three
ARN placeholders with the exact guard region, guard account, and table name.
Attach only this policy to the workload role. The table resource policy in the
guard account must allow the exact workload role ARN for dynamodb:GetItem and
dynamodb:PutItem only. Do not use wildcard principals, table-name wildcards,
or wildcard actions.

The workload role must not receive DeleteItem, DeleteTable, UpdateTable,
RestoreTableFromBackup, UpdateContinuousBackups, PutResourcePolicy, KMS
administration, CloudTrail administration, or IAM administration. Keep table
and KMS administration in the independent guard account. Record the reviewed
identity policy and table resource policy revisions, then run IAM policy
simulation and actual denied-operation probes.

## 4. CloudTrail data events

Enable DynamoDB table data-event logging for the exact table ARN on a trail
whose configuration and log bucket are administered independently of the
workload. Include read and write events. Record the trail ARN, selector
revision, log destination, retention/immutability controls, and an observed
GetItem/PutItem event pair from the qualification session. Also alert on
table-policy changes, deletion-protection changes, table deletion, restore,
PITR changes, and unexpected principals.

## 5. Run the real-AWS adapter drill

Provision a new empty disposable table and assume the least-privilege workload
role through the normal AWS SDK credential chain. Do not export static access
keys. The normal D2D package install does not require AWS tooling. For this
real-AWS DynamoDB qualification only, install the optional SDK in the operator
environment, then run:

    uv pip install 'boto3>=1.35,<2'
    export AWS_REGION=us-east-1
    export D2D_AWS_GUARD_TABLE=d2d-retention-anchor-qualification
    export D2D_AWS_GUARD_KMS_KEY_ARN="$KMS_KEY_ARN"
    uv run python scripts/dynamodb_anchor_aws_qualification.py

The script refuses a table whose fixed retention-anchor head already exists. It does not scan for unrelated table items; use a newly provisioned, dedicated disposable table. It records the caller account/role and
tests strongly consistent reads, initial compare-and-swap, two concurrent
writers (exactly one winner), stale/fork rejection, lost-success-response
retry, and denial of DeleteItem. Preserve stdout, CloudTrail event IDs,
workflow/operator timestamps, and the exact code commit. This disposable
one-shot test does not qualify provider outage recovery, credential rotation,
backup/restore, account recovery, or crash boundaries in the full archive
publication coordinator.

## 6. Optional independent qualification matrix

| Scenario | Required evidence | Result |
|---|---|---|
| Workload identity and account separation | STS identities, trust policy, account ownership | Operator-recorded |
| Least privilege | IAM policy simulation and actual denied actions | Operator-recorded |
| Concurrent writers / stale generation / fork | Script output and CloudTrail events | Script + operator |
| Lost response and bounded retry | Script output, SDK config, CloudTrail events | Script + operator |
| Provider outage / ambiguous outcome | Controlled network/service fault and unchanged/recovered head | Operator-recorded |
| Credential denial and rotation | Old identity denied, replacement identity succeeds | Operator-recorded |
| Guard table restore / rollback attempt | Admin-controlled restore drill and monotonic-head reconciliation | Operator-recorded |
| Crash at every anchor publication boundary | Process-kill fault matrix with external head + archive verification | Operator-recorded |
| Separate administration and incident recovery | IAM/account ownership and recovery exercise | Operator-recorded |

Do not mark an unexecuted row passed. Attach evidence references, exact
timestamps, table ARN, role ARNs, region, adapter commit, and reviewer identity.

## 7. Safety boundary

This runbook and the disposable script do not establish that any real AWS
environment is qualified. Issue #207 is closed as `not_planned`; this optional
procedure does not gate local/self-hosted retention implementation or use.
Deployments that select an independently administered AWS guard must complete
their own account/IAM, provider outage/recovery, credential rotation, rollback,
and crash-boundary review before claiming that stronger threat model. Keep
retention deletion disabled until the separate governed deletion gates in #149
pass. Never use the qualification table for production anchors or customer
archives.

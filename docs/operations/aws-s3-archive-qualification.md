# Real AWS S3 off-host archive qualification

This procedure supports Issue #215. It is intentionally separate from the
provider-neutral S3-compatible tests and from the DynamoDB anti-rollback
qualification in #207. No AWS credentials, private age identities, customer
data, or production artifacts belong in this repository or CI.

## Identity and account separation

Use three AWS IAM Identity Center/assume-role profiles:
- archive administrator profile in the archive account;
- workload-account administrator profile used only for IAM policy simulation;
- workload profile in a separate workload account used for the real upload/restore.

Run aws sso login for both profiles before qualification. The script verifies
the caller identities, account separation, and workload role ARN. It does not
accept static access keys. The administrator profile is used only for bucket
configuration, CloudTrail inspection, and IAM policy simulation. The workload
profile is used for the real encrypted upload and exact-version restore.

The workload role must be limited to the exact archive prefix and the
following actions: GetBucketVersioning, PutObject, GetObjectVersion, and
AbortMultipartUpload. It must not be able to delete object versions, change
bucket policy, change lifecycle, administer KMS, or administer CloudTrail.

## Bucket prerequisites

Before running the drill, the archive administrator and data owner must agree
on:
- region, bucket ARN, exact prefix, archive account, and workload role ARN;
- SSE-KMS key and separate key-administration owner;
- Object Lock mode (GOVERNANCE, COMPLIANCE, or none) and default retention days;
- CloudTrail trail ARN and immutable log destination;
- approved change ticket, RPO/RTO, restore owner, and incident contact.

The script verifies bucket versioning, SSE-KMS, all four public-access-block
settings, a bucket-policy Deny for insecure transport, no public Allow
principal, lifecycle abort for incomplete multipart uploads, exact-prefix
CloudTrail S3 object data events, and IAM policy simulation for required and
forbidden workload actions. It compares Object Lock configuration with the
data-owner declaration; it does not change Object Lock or retention.

## Run

Install the project and age binary in the operator environment. The normal
package install does not include or require AWS tooling. Install boto3 only
for this real-AWS qualification run; AWS credentials are supplied separately
through the named AWS SSO profiles below. From the repository root, run
`uv sync --locked` before the qualification command. The script creates a synthetic DuckDB catalog containing a
random 72 MiB payload, plus empty Evidence, DecisionTrace, and Query History
journals. This forces the existing transport through multipart upload.

    uv sync --locked
    uv pip install 'boto3>=1.35,<2'
    aws sso login --profile archive-admin
    aws sso login --profile workload-admin
    aws sso login --profile d2d-workload

    python scripts/aws_s3_archive_qualification.py \
      --bucket company-d2d-archive \
      --prefix d2d/qualification \
      --region us-east-1 \
      --guard-account-id 111122223333 \
      --admin-profile archive-admin \
      --workload-profile d2d-workload \
      --workload-admin-profile workload-admin \
      --workload-role-arn arn:aws:iam::444455556666:role/d2d-archive-writer \
      --cloudtrail-trail-arn arn:aws:cloudtrail:us-east-1:111122223333:trail/archive-data-events \
      --object-lock-mode GOVERNANCE \
      --object-lock-days 30 \
      --age-recipient age1REPLACE_WITH_PUBLIC_RECIPIENT \
      --age-identity-file ~/.config/age/qualification-identity.txt \
      --restore-output ./aws-s3-restore-qualification \
      --report-output ./aws-s3-qualification-report.json

The script uploads one uniquely named encrypted runtime archive, requires a
non-null VersionId and ciphertext size above the multipart threshold, downloads
that exact VersionId, decrypts it, restores to a fresh directory, and verifies
all four runtime artifacts. It never deletes remote objects or versions. The
JSON report records caller identities, bucket controls, IAM simulation,
object key, VersionId, ciphertext SHA-256, restore verification counts, and
explicit untested areas. Keep the report in the customer-controlled evidence
store; do not commit it to this repository.

## Mandatory follow-up evidence not produced by the script

| Acceptance | Required real evidence |
|---|---|
| Network interruption and retry/abort | Controlled network fault during multipart upload and exact-version restore; CloudTrail event IDs |
| AWS credential rotation/revocation | Old workload role denied after revocation; replacement role succeeds |
| Age recipient rotation | Upload with new recipient; prove old and new object versions restore independently with their corresponding identities |
| Restore after service/region outage | Customer-approved recovery exercise in an isolated host/account |
| Object Lock/legal hold | Data-owner approval, exact retention policy, legal-hold procedure, and compliance evidence |
| Customer RPO/RTO | Approved worksheet and timed restore observation from #160 |
| Network perimeter | Customer firewall/probe acceptance where applicable from #166 |
| Independent monotonic guard | Separate DynamoDB qualification from #207 |

Do not treat IAM simulation alone as proof of cross-account resource-policy
behavior; retain actual workload-role upload/download evidence. Do not delete
the qualification object versions. Do not enable prefix deletion or retention
pruning until #149 and #207 pass. Issue #215 remains open until the real
deployment owner signs the evidence package.

# Encrypted off-host archive delivery: age and S3-compatible storage

This increment provides client-side age encryption and an S3-compatible
version-pinned transport. It remains opt-in and does not change local backup
or restore behavior. Encrypt the complete runtime recovery bundle before it
leaves the host; upload only the ciphertext.

## Encryption and key custody

Use an externally generated age recipient for encryption and an externally
managed identity file for decryption. The application does not generate,
persist, rotate, or back up private identity material. On POSIX, the identity
file must exclude group/other access (0600 or stricter); on Windows, apply an
equivalent owner-only ACL. Do not pass key contents through arguments,
environment variables, repository files, logs, or CI artifacts.

The age executable is an explicit host dependency. Encryption/decryption use
argument arrays without a shell, suppress subprocess output, and enforce a
per-process timeout. Decryption verifies ciphertext size and SHA-256 against
the exact remote object descriptor before invoking age. Outputs are
published with no-overwrite semantics.

## S3-compatible object storage

This is an optional integration, not a requirement of the Python package. A normal install, local DuckDB analytics, the CLI, REST API, MCP server, and Docker deployment do not need boto3, AWS credentials, an AWS account, an AWS region, or AWS environment variables. The S3 SDK is imported only when an off-host upload or restore operation is actually invoked. Install the SDK only on hosts that use this optional transport. LocalStack integration tests use disposable dummy credentials and do not connect to AWS.

Configure a versioned bucket with server-side encryption, access logging,
least-privilege credentials, and lifecycle/object-lock policy appropriate to
the organization. The adapter refuses buckets without versioning and always
returns/requests an exact non-null VersionId. It never treats ETag as SHA-256;
it records a SHA-256 metadata value and independently verifies downloaded
ciphertext bytes before decryption.

Inject a boto3 S3 client configured with finite connect/read timeouts
and exactly one SDK attempt per request (total_max_attempts=1). Any retry
policy belongs to the caller and must remain bounded. Each operation budget
supplied to the adapter must be at least as large as the configured
connect/read timeouts. The adapter does not create buckets, provision
credentials, select a region, or choose retention/object-lock policy. Supply
credentials through a workload identity or the SDK default credential chain.
Do not embed access keys in CLI arguments, source files, fixtures, logs, or
repository secrets.


## Installed CLI workflow

The explicit-path examples below are for unscoped single-tenant deployments.
For tenant-scoped deployments, use `--tenant-resources` and `--tenant-id` on
off-host upload/restore. The CLI derives local source paths, requires the S3
object key to begin with the exact tenant ID, and confines restore output to
that tenant's recovery root. Do not use explicit source paths with a tenant
ID; see [tenant-scoped recovery](tenant-runtime.md#recovery).


Install the optional S3 SDK dependency and the host `age` executable:

```sh
python -m pip install "boto3>=1.35,<2"  # only on hosts using the optional S3 transport
```

With the application stopped and the catalog/journal/history paths available,
create, encrypt, and upload a complete runtime recovery bundle:

```sh
d2d offhost upload \
  --catalog analytics.duckdb \
  --evidence-db d2d-evidence.sqlite \
  --trace-db d2d-traces.sqlite \
  --history-db d2d-history.sqlite \
  --bucket YOUR_VERSIONED_BUCKET \
  --object-key runtime/backup-2026-12-01.age \
  --recipient age1YOUR_PUBLIC_RECIPIENT
```

The command prints the exact S3 `VersionId`, ciphertext byte count, and
SHA-256. Store that version ID with the backup inventory; do not rely on the
current/latest object key for recovery. Credentials are obtained only through
the AWS SDK default credential chain/workload identity. The optional
`--endpoint-url` is intended for an explicitly configured S3-compatible
service, not for passing credentials.

Restore only the exact recorded object version into a new destination:

```sh
d2d offhost restore \
  --bucket YOUR_VERSIONED_BUCKET \
  --object-key runtime/backup-2026-12-01.age \
  --version-id RECORDED_VERSION_ID \
  --identity-file /secure/path/age-identity.txt \
  --output /srv/d2d-restored
```

The restore path verifies the downloaded ciphertext against the exact
version's size and SHA-256 before invoking `age`, rejects archive members
outside the five-file runtime-bundle format (including links and traversal),
then delegates to the normal runtime restore verifier. The destination must
not already exist. The age identity file is referenced by path only; its
contents are never accepted as a command argument or copied into the bundle.


## Destination, credential rotation, and incident handling

AWS credentials are needed only when the configured destination is an actual AWS account. For another S3-compatible service, use that provider's credential mechanism and endpoint. Merely installing the Python package or running its local analytics features must not require any AWS environment variable.

Remote custom endpoints must use HTTPS. Plain HTTP is accepted only for
loopback development/test endpoints (localhost, 127.0.0.1, or ::1); endpoint
URLs containing user information, paths, query strings, or fragments are
rejected. Prefer the AWS regional S3 endpoint and workload identity. The
adapter uses one SDK attempt per request and performs only bounded retries
for idempotent multipart-part and exact-version download operations.

Use short-lived instance/task/web-identity credentials where available; the
AWS SDK credential provider chain refreshes supported role credentials. For
rotation or suspected compromise, revoke the affected role/session and issue
a replacement identity through the organization's IAM process. Never copy
static credentials into CLI arguments, environment templates, manifests, or
repository secrets. The public age recipient can be rotated independently:
encrypt a new immutable object version for the replacement recipient, verify
its restore, then retire the prior ciphertext only under the separate approved
retention policy.

Keep S3 bucket versioning enabled. Configure server-side encryption, access
logging, a lifecycle rule to abort incomplete multipart uploads, and
Object Lock/retention only according to the organization's approved policy.
This feature does not delete old object versions or set retention periods.
Archive deletion remains disabled in the application until #149's independent
governance and fault-injection gates pass.

For a suspected key, credential, or archive compromise: stop backup/restore
jobs; revoke the affected workload identity; preserve the exact object key,
VersionId, digest, and relevant provider audit records; recover to an isolated
fresh destination using a separately protected age identity; verify the
runtime manifest and both journal chains; and record the incident and
credential/key rotation before returning the restored host to service. Do not
overwrite the original object or the source runtime during incident recovery.

## Remaining qualification

Deterministic tests cover encryption command boundaries, ciphertext tamper
rejection, no-overwrite publication, strict runtime bundle packaging/extraction,
CLI option wiring, endpoint allowlisting, version-pinned upload/inspect/download,
and missing bucket-versioning behavior. The off-host integration workflow now
also creates a synthetic runtime, uploads its encrypted full-runtime bundle to
LocalStack, restores the exact object version to a fresh destination, and
checks that all four databases pass the existing runtime restore verifier. They do not prove a real age binary,
provider-specific AWS account/IAM behavior, credential rotation under a real
workload role, network outage recovery, or a customer-qualified RPO/RTO. The LocalStack workflow is a disposable
compatibility drill, not evidence of AWS account separation, production IAM,
customer backup retention, or service-level objectives.
Those remain required before #159 can close. The off-host workflow remains
opt-in and does not include source files, deployment secrets, TLS keys, or
model weights.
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

## Remaining qualification

Deterministic tests cover encryption command boundaries, ciphertext tamper
rejection, no-overwrite publication, version-pinned upload/inspect/download,
and missing bucket-versioning behavior. They do not prove a real age binary,
provider-specific S3 behavior, interrupted multipart cleanup, network outage
recovery, key rotation, or an end-to-end disposable S3-compatible restore.
Those remain required before #159 can close. The off-host workflow remains
opt-in and does not include source files, deployment secrets, TLS keys, or
model weights.
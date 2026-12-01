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


## Installed CLI workflow

Install the optional S3 SDK dependency and the host `age` executable:

```sh
python -m pip install "boto3>=1.35,<2"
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

## Remaining qualification

Deterministic tests cover encryption command boundaries, ciphertext tamper
rejection, no-overwrite publication, strict runtime bundle packaging/extraction,
CLI option wiring, version-pinned upload/inspect/download, and missing
bucket-versioning behavior. The off-host upload and restore commands now wire
the local full-runtime backup/restore verifier to the encrypted S3 transport. They do not prove a real age binary,
provider-specific S3 behavior, interrupted multipart cleanup, network outage
recovery, key rotation, or an end-to-end disposable S3-compatible restore.
Those remain required before #159 can close. The off-host workflow remains
opt-in and does not include source files, deployment secrets, TLS keys, or
model weights.
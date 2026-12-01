# Detached archive signatures and offline trust store

This is an optional producer-authenticity layer. It does not replace canonical
manifest validation, SQLite snapshot verification, hash-chain verification,
or restore drills. Callers must validate the archive manifest and its database
snapshot independently before treating a signed archive as usable.

## Signature envelope

The version-1 detached envelope contains:

- `format_version: 1`
- `algorithm: Ed25519`
- `journal_kind: evidence | decision_trace`
- stable `key_id`
- the manifest's canonical `manifest_sha256` value
- `signed_at_utc`
- a base64-encoded 64-byte Ed25519 signature

The signature covers canonical JSON containing the algorithm, journal kind,
key ID, canonical manifest digest, and signed-at value. The manifest digest is
the manifest's own `manifest_sha256` field, recomputed from its canonical
payload without that field. The detached envelope is separate from the
manifest and SQLite database.

An absent envelope produces an explicit `unsigned` report with
`authentic=false`; a hash chain or checksum is never described as producer
authenticity. Malformed envelopes fail closed. Altered manifests, wrong journal
kinds, unknown keys, and revoked keys cannot verify.

## Private-key custody and providers

Signing requires an explicitly configured `Ed25519KeyProvider`. The built-in
`OpenSSLEd25519KeyProvider` invokes an installed OpenSSL executable using
`pkeyutl`; its constructor receives a mapping from key IDs to private-key
file paths. Private key bytes are never copied into the trust store, archive,
SQLite, command-line arguments, manifest, or logs. On POSIX, the built-in
provider requires a regular, user-owned private-key file with mode 0600 or
stricter. On Windows, the key file's ACL must be restricted by the operator.

HSM/KMS or OS-protected key implementations can implement the same provider
protocol. The provider interface receives the message bytes and key ID; no
network lookup or implicit key generation occurs. The built-in OpenSSL provider
does not accept passphrases on the command line; use an external provider for
hardware-backed or interactive custody.

## Offline trust-store lifecycle

The version-1 trust store contains public PEM keys only, stable key IDs,
algorithm identifiers, lifecycle status, a monotonically increasing generation,
and the previous trust-store digest.

- **Active:** may sign and verify.
- **Retired:** cannot sign through the API, but remains trusted for historical
  verification.
- **Revoked:** all signatures from that key are rejected, including historical
  signatures. Use revocation after suspected compromise.

Rotation retires the old active key and adds a new active key in one new
generation. Revocation is a separate generation update. Unknown key IDs return
`unknown_key`; revoked keys return `revoked_key`.

Trust-store publication uses a cross-process writer lock, expected-generation
and expected-current-digest compare-and-swap, an atomic replacement, and
filesystem durability barriers. This prevents stale concurrent writers from
silently overwriting a newer trust-store generation. The previous-digest chain
makes updates auditable, but a local file cannot defend against an attacker
who can replace the trust store with an older copy. Deployments requiring
adversarial rollback protection must pin the expected generation/digest in an
independent, protected monotonic control plane or hardware-backed anchor.

The envelope's `signed_at_utc` is covered by the signature but is self-asserted.
Without a trusted timestamp authority, it is informational, not proof of when
the signature was created. Retired keys therefore remain verifiable; suspected
compromise requires revocation.

## Integration boundary

The API is deliberately separate from rotation and retention. It does not
change journal rows, checkpoint semantics, active database files, or archive
retention. The current increment provides the envelope, OpenSSL provider,
trust-store lifecycle, and deterministic API tests; CLI and automatic archive
pipeline integration remain follow-up work. Unsigned archives remain supported
and must be reported as unsigned.

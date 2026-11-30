# REST credential and TLS rotation

The REST service reads its bearer token and TLS certificate/key when the
process starts. It does not hot-reload credentials. Rotation therefore
requires a controlled restart; the application supports one active bearer
token per process and does not provide overlapping old/new token slots.

## Bearer-token rotation

1. Generate a new high-entropy token in the deployment secret manager. Require
   at least 32 characters. Do not generate it in a command argument, shell
   history, CI log, repository file, or ticket.
2. Stage the new value under the existing environment-variable name configured
   by `--bearer-token-env` (default: `D2D_REST_BEARER_TOKEN`). If an
   EnvironmentFile is used, restrict it to the service owner (for example,
   mode `0600`) and keep it outside the repository and backup bundle.
3. Update the clients' secret references in the same maintenance window. The
   service accepts only the new token after restart; there is no dual-token
   overlap period.
4. Restart the service through its service manager. Confirm `/health` and
   `/ready` using the new token, then confirm the old token receives HTTP
   `401`. Never include either token in test output.
5. Check local service logs for startup/readiness failures and client
   authentication errors. Revoke the old secret in the secret manager after
   all clients have switched.
6. If the restart fails, restore service with a newly issued token or roll back
   to the previous secret only when it is not compromised. A suspected
   compromised token must be revoked, not restored.

## TLS certificate and private-key rotation

1. Issue a replacement certificate from the deployment's trusted CA. Verify
   the service DNS/IP Subject Alternative Names, validity period, and full
   chain before installation.
2. Stage the certificate and matching private key through the secret manager
   or protected host provisioning. Keep private-key permissions restricted
   (for example, owner-readable only); never commit or include the key in a
   runtime recovery bundle.
3. Validate that the certificate and private key match. Publish them as a
   pair using an atomic deployment step so the service cannot read a
   mismatched intermediate state.
4. Restart the service. From a trusted client, verify the presented
   certificate fingerprint, chain, hostname, and TLS 1.2-or-newer handshake.
   Confirm authenticated `/health` and `/ready` still work.
5. Retain the previous certificate only for the approved rollback window.
   Revoke it promptly if compromise is suspected.

## Operational boundaries

- Rotation is operator-controlled; the application does not issue, store, or
  automatically rotate secrets.
- Credentials are injected through protected environment/secret inputs, never
  CLI argument values, URLs, logs, manifests, or source control.
- The bearer token is a shared single-tenant credential, not per-user identity,
  RBAC, or tenant isolation.
- Restart is required after rotation. Hard-bounded shutdown is supported only
  on the platforms covered by the deployment's exact runtime evidence.
- Test token rotation and certificate rotation in a disposable deployment
  before adopting the procedure for a customer environment.

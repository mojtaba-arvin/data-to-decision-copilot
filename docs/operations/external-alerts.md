# External operational alerts

External delivery is opt-in. The local JSONL/journald transition stream remains
the source of operational evidence; a webhook is a best-effort notification
channel and must not be used as the only monitoring record.

## Configure an explicit HTTPS destination

Use an endpoint operated by the deployment owner. The URL's hostname must
exactly match at least one --alert-allowed-host value. Redirects are rejected,
TLS certificate verification is enabled, and arbitrary host discovery is not
performed.

```bash
export D2D_ALERT_BEARER_TOKEN='inject-a-secret-from-your-secret-manager'
d2d doctor --watch \
  --catalog /var/lib/d2d/catalog.duckdb \
  --evidence-db /var/lib/d2d/evidence.sqlite \
  --history-db /var/lib/d2d/query-history.sqlite \
  --trace-db /var/lib/d2d/decision-traces.sqlite \
  --journal-archive-dir /var/lib/d2d/journal-archive \
  --alert-webhook-url https://alerts.example.invalid/d2d/events \
  --alert-allowed-host alerts.example.invalid
```

The bearer token is optional. If used, supply it only through the
D2D_ALERT_BEARER_TOKEN environment variable or an operator-controlled secret
injection mechanism. Do not put credentials in command-line arguments, unit
files, URLs, manifests, or logs. Restrict the secret-bearing process environment
and rotate the credential at the destination.

## Delivery contract

The dispatcher sends only an allowlisted event code, derived severity, UTC
timestamp, and minimal context (filesystem or journal logical name, status
transition, and free-space percentage when available). Journal events preserve
the bounded states `integrity_failure`, `transient_busy`, and `storage_full`
so an operator can distinguish corruption from contention and capacity failure.
Paths, SQL, query contents, evidence, exception messages, database values, and
credentials are discarded before serialization. Serialized payloads are capped
at 4 KiB.

Delivery runs on a bounded in-memory worker queue and does not block the
monitor's polling loop. Defaults are a three-second request timeout, two
retries with bounded exponential backoff, a queue capacity of 100 events, a
30-second duplicate-suppression window, and a bounded 1,024-key deduplication
cache. Duplicate state-transition payloads are dropped within that window;
the timestamp is excluded from the fingerprint. If the queue is full, submit
returns immediately and the rejected event is not recorded as deduplicated, so
a later retry can be accepted. Queue saturation and terminal delivery failures
are logged locally without changing journal state. Shutdown drains for at most
two seconds by default; pending in-memory notifications may be dropped after
that deadline. There is no durable delivery guarantee, exactly-once guarantee,
or replay queue.

The destination must accept HTTPS POST requests with application/json.
Certificate and hostname verification are explicitly enabled; redirects are
rejected. Configure destination authentication and event retention separately.
Storage-pressure, journal-integrity, isolated-worker, and non-worker subsystem
failure events have allowlisted producers. See the
[non-worker subsystem event contract](subsystem-monitor.md) for source coverage,
severity, redaction, and operator response guidance.

## Security and operations

- Use an exact hostname allowlist; do not allow wildcard hosts.
- Keep TLS verification enabled and use a certificate trusted by the host.
- The dispatcher refuses redirects to prevent allowlist bypass.
- Use a destination with bounded request handling and rate limits.
- Treat webhook delivery as best effort; continue monitoring local logs.
- Do not use notification failure as a reason to mutate or prune journal data.

This is a single-process delivery adapter, not a durable queue or multi-tenant
notification service. It does not configure cloud IAM, create a destination,
or prove end-to-end delivery outside deterministic tests.
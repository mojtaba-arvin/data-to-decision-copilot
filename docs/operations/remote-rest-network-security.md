# Remote REST network security

The default REST listener is loopback-only. A remote listener is accepted only
when TLS 1.2 or newer, an identity registry or a strong shared bearer token,
and one or more trusted client CIDRs are configured.

## Configure an explicitly trusted source range

Use the repeated `--trusted-client-cidr` option on `d2d serve`:

```sh
d2d serve \
  --host 0.0.0.0 \
  --port 8765 \
  --tls-certfile /run/secrets/rest.crt \
  --tls-keyfile /run/secrets/rest.key \
  --identity-file /run/config/identities.json \
  --trusted-client-cidr 10.20.0.0/16 \
  --trusted-client-cidr 192.0.2.44/32
```

The application checks the TCP peer address against the parsed IP networks
before routing GET or POST requests, authentication, or application work.
An untrusted source receives HTTP 403 with
`client_address_not_trusted`. Invalid CIDR values fail during configuration;
a non-loopback listener without an allow-list is rejected before the server
starts. IPv4 and IPv6 networks are supported.

The allow-list is an additional application control, not a replacement for
host firewall rules, TLS certificate validation, authentication, or network
segmentation. When a reverse proxy is used, the application evaluates the
proxy's TCP peer address; it deliberately does not trust caller-controlled
`X-Forwarded-For` headers. Configure the proxy boundary and network path so
only the intended proxy can reach the application.

## Automated acceptance

- Unit/integration tests cover valid and malformed CIDRs, allowed and denied
  source addresses, and rejection of both GET and POST before application work.
- The Docker acceptance workflow creates an isolated bridge network, runs the
  service with a short-lived test TLS certificate and test bearer token, then
  verifies that the allow-listed container succeeds and a second container is
  denied.
- The workflow records only pass/fail outcomes. It does not record private
  keys or bearer-token values.

The Docker scenario is the project's repeatable network-perimeter test. A
customer-owned firewall approval or external deployment sign-off is not a
prerequisite for completing the repository feature.

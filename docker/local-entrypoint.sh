#!/bin/sh
set -eu

# Explicit commands bypass the default long-running server startup.
if [ "$#" -gt 0 ]; then
  exec d2d "$@"
fi

DATA_DIR="${D2D_DATA_DIR:-/data}"
CATALOG="${D2D_CATALOG:-${DATA_DIR}/analytics.duckdb}"
EVIDENCE_DB="${D2D_EVIDENCE_DB:-${DATA_DIR}/evidence.sqlite}"
HISTORY_DB="${D2D_HISTORY_DB:-${DATA_DIR}/history.sqlite}"
TRACE_DB="${D2D_TRACE_DB:-${DATA_DIR}/traces.sqlite}"

mkdir -p "$DATA_DIR" "$DATA_DIR/auth"

if [ ! -e "$CATALOG" ]; then
  echo "No catalog found; creating the built-in synthetic sales demo."
  d2d demo --output "$CATALOG"
fi

if [ "${D2D_HOST_MODE:-0}" = "1" ]; then
  AUTH_DB="${D2D_AUTH_DB:-${DATA_DIR}/auth/auth.sqlite}"
  TENANT_ID="${D2D_TENANT_ID:-local}"
  if [ ! -f "$AUTH_DB" ]; then
    echo "The authenticated browser host has not been bootstrapped." >&2
    echo "Create the first administrator with:" >&2
    echo "  docker compose run --rm --entrypoint d2d copilot host bootstrap --tenant-root /data --auth-db /data/auth/auth.sqlite --tenant-id local --username admin" >&2
    exit 78
  fi
  echo "Starting authenticated Data-to-Decision Copilot browser host on the isolated container interface; public origin is loopback-only."
  exec d2d host serve \
    --tenant-root "$DATA_DIR" \
    --auth-db "$AUTH_DB" \
    --tenant-id "$TENANT_ID" \
    --catalog "$CATALOG" \
    --evidence-db "$EVIDENCE_DB" \
    --history-db "$HISTORY_DB" \
    --trace-db "$TRACE_DB" \
    --host 0.0.0.0 \
    --port 8765 \
    --public-origin http://127.0.0.1:8765 \
    --allow-container-bind
fi

echo "Starting legacy API server; use only for explicit isolated compatibility tests."
exec d2d serve \
  --catalog "$CATALOG" \
  --evidence-db "$EVIDENCE_DB" \
  --history-db "$HISTORY_DB" \
  --trace-db "$TRACE_DB" \
  --host 0.0.0.0 \
  --port 8765 \
  --allow-insecure-container-bind

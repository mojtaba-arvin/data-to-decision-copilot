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
  LEGACY_AUTH_DB="${DATA_DIR}/auth.sqlite"
  if [ -f "$AUTH_DB" ] && [ -f "$LEGACY_AUTH_DB" ]; then
    echo "Both split and legacy auth databases exist; refusing to choose one automatically." >&2
    echo "Back up the volumes and reconcile the two auth stores before restarting." >&2
    exit 78
  fi
  if [ ! -e "$AUTH_DB" ] && [ -e "$LEGACY_AUTH_DB" ]; then
    if [ -L "$LEGACY_AUTH_DB" ] || [ ! -f "$LEGACY_AUTH_DB" ]; then
      echo "Legacy auth database must be a regular file; refusing migration." >&2
      exit 78
    fi
    mkdir -p "$(dirname "$AUTH_DB")"
    (
      umask 077
      D2D_LEGACY_AUTH_DB="$LEGACY_AUTH_DB" D2D_AUTH_DB="$AUTH_DB" python - <<'PY'
import os
import sqlite3

source_path = os.environ["D2D_LEGACY_AUTH_DB"]
target_path = os.environ["D2D_AUTH_DB"]
temporary_path = target_path + ".migration.tmp"
source = sqlite3.connect(f"file:{source_path}?mode=ro", uri=True)
target = None
try:
    target = sqlite3.connect(temporary_path)
    source.backup(target)
    result = target.execute("PRAGMA integrity_check").fetchone()
    if result != ("ok",):
        raise RuntimeError(f"legacy auth database integrity check failed: {result!r}")
    target.close()
    target = None
    os.chmod(temporary_path, 0o600)
    os.replace(temporary_path, target_path)
except Exception:
    if target is not None:
        target.close()
    if os.path.exists(temporary_path):
        os.unlink(temporary_path)
    raise
finally:
    source.close()
PY
    )
    chmod 0600 "$AUTH_DB"
    rm -f "$LEGACY_AUTH_DB" "$LEGACY_AUTH_DB-wal" "$LEGACY_AUTH_DB-shm"
    echo "Migrated the legacy auth database into the separate auth volume."
  fi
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

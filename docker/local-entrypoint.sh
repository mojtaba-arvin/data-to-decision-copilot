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

mkdir -p "$DATA_DIR"

if [ ! -e "$CATALOG" ]; then
  echo "No catalog found; creating the built-in synthetic sales demo."
  d2d demo --output "$CATALOG"
fi

echo "Starting Data-to-Decision Copilot on port 8765."
exec d2d serve \
  --catalog "$CATALOG" \
  --evidence-db "$EVIDENCE_DB" \
  --history-db "$HISTORY_DB" \
  --trace-db "$TRACE_DB" \
  --host 0.0.0.0 \
  --port 8765 \
  --allow-insecure-container-bind

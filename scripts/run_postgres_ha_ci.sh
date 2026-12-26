#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

export D2D_HA_RUN_ID="${GITHUB_RUN_ID:-local-451}"
PROJECT_SUFFIX="$(printf '%s' "$D2D_HA_RUN_ID" | tr '[:upper:]' '[:lower:]' | sed 's/[^a-z0-9_-]//g')"
COMPOSE_PROJECT_NAME="d2d-ha-$PROJECT_SUFFIX"
COMPOSE_FILE="ci/postgres-ha/compose.yml"
ARTIFACT_DIR="${GITHUB_WORKSPACE:-$ROOT_DIR}"
ARTIFACT_DIR="${ARTIFACT_DIR}/artifacts"
mkdir -p "$ARTIFACT_DIR"

compose() {
  docker compose --project-name "$COMPOSE_PROJECT_NAME" --file "$COMPOSE_FILE" "$@"
}

cleanup() {
  set +e
  mkdir -p "$ARTIFACT_DIR"
  compose logs --no-color > "$ARTIFACT_DIR/postgres-ha-compose.log" 2>&1
  compose down --volumes --remove-orphans
}
trap cleanup EXIT

docker compose version
compose config --quiet
compose build owner takeover promotion
compose up --detach postgres-primary

primary_ready=false
for _ in $(seq 1 60); do
  if compose exec --no-TTY postgres-primary pg_isready -U postgres -d d2d >/dev/null 2>&1; then
    primary_ready=true
    break
  fi
  sleep 1
done
if [[ "$primary_ready" != true ]]; then
  echo "Disposable PostgreSQL primary did not become ready." >&2
  exit 1
fi

compose exec --no-TTY postgres-primary psql -v ON_ERROR_STOP=1 -U postgres -d postgres <<'SQL'
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'replicator') THEN
        CREATE ROLE replicator WITH REPLICATION LOGIN PASSWORD 'replicator';
    END IF;
END
$$;
SQL

compose exec --no-TTY postgres-primary bash -lc \
  'printf "\nhost replication replicator all scram-sha-256\n" >> "$PGDATA/pg_hba.conf" && psql -v ON_ERROR_STOP=1 -U postgres -d postgres -c "SELECT pg_reload_conf()"'

compose run --rm --no-deps --user root --entrypoint bash postgres-standby -lc '
set -euo pipefail
chown -R postgres:postgres /var/lib/postgresql/data
su postgres -s /bin/bash -c "PGPASSWORD=replicator pg_basebackup -h postgres-primary -U replicator -D /var/lib/postgresql/data -Fp -Xs -P -R"
su postgres -s /bin/bash -c "printf '\''postgres-primary:5432:replication:replicator:replicator\n'\'' > /var/lib/postgresql/.pgpass && chmod 0600 /var/lib/postgresql/.pgpass"
'

compose up --detach postgres-standby

replication_ready=false
for _ in $(seq 1 90); do
  state="$(compose exec --no-TTY postgres-primary psql -U postgres -d postgres -Atc \
    "SELECT COALESCE(max(state), '') FROM pg_stat_replication" 2>/dev/null | tr -d '\r' || true)"
  recovery="$(compose exec --no-TTY postgres-standby psql -U postgres -d postgres -Atc \
    "SELECT pg_is_in_recovery()" 2>/dev/null | tr -d '\r' || true)"
  if [[ "$state" == streaming && "$recovery" == t ]]; then
    replication_ready=true
    break
  fi
  sleep 1
done
if [[ "$replication_ready" != true ]]; then
  echo "PostgreSQL 17 standby did not enter streaming recovery." >&2
  exit 1
fi

compose up --detach owner takeover
owner_id="$(compose ps --all --quiet owner | head -n 1)"
takeover_id="$(compose ps --all --quiet takeover | head -n 1)"
if [[ -z "$owner_id" || -z "$takeover_id" ]]; then
  echo "Could not resolve disposable owner/takeover client container IDs." >&2
  exit 1
fi

partition_deadline=$((SECONDS + 300))
while (( SECONDS < partition_deadline )); do
  owner_state="$(docker inspect --format '{{.State.Status}}' "$owner_id" 2>/dev/null || printf 'missing')"
  takeover_state="$(docker inspect --format '{{.State.Status}}' "$takeover_id" 2>/dev/null || printf 'missing')"
  if [[ "$owner_state" =~ ^(exited|dead)$ && "$takeover_state" =~ ^(exited|dead)$ ]]; then
    break
  fi
  sleep 2
done

compose logs --no-color owner takeover
owner_state="$(docker inspect --format '{{.State.Status}}' "$owner_id")"
takeover_state="$(docker inspect --format '{{.State.Status}}' "$takeover_id")"
owner_exit="$(docker inspect --format '{{.State.ExitCode}}' "$owner_id")"
takeover_exit="$(docker inspect --format '{{.State.ExitCode}}' "$takeover_id")"
if [[ "$owner_state" == running || "$takeover_state" == running ]]; then
  echo "Partition qualification exceeded its 300-second bound." >&2
  exit 1
fi
if [[ "$owner_exit" != 0 || "$takeover_exit" != 0 ]]; then
  echo "Partition qualification failed: owner exit=$owner_exit takeover exit=$takeover_exit" >&2
  exit 1
fi

compose run --rm promotion

primary_version="$(compose exec --no-TTY postgres-primary psql -U postgres -d postgres -Atc 'SHOW server_version' | tr -d '\r')"
standby_version="$(compose exec --no-TTY postgres-standby psql -U postgres -d postgres -Atc 'SHOW server_version' | tr -d '\r')"
old_primary_read_only="$(compose exec --no-TTY postgres-primary psql -U postgres -d postgres -Atc 'SHOW transaction_read_only' | tr -d '\r')"
promoted_standby_recovery="$(compose exec --no-TTY postgres-standby psql -U postgres -d postgres -Atc 'SELECT pg_is_in_recovery()' | tr -d '\r')"
if [[ "$old_primary_read_only" != on || "$promoted_standby_recovery" != f ]]; then
  echo "Promotion postconditions failed: old_primary_read_only=$old_primary_read_only promoted_standby_recovery=$promoted_standby_recovery" >&2
  exit 1
fi

python - "$D2D_HA_RUN_ID" "$primary_version" "$standby_version" "$old_primary_read_only" "$promoted_standby_recovery" <<'PY'
import json
import sys
from pathlib import Path

run_id, primary_version, standby_version, old_primary_read_only, promoted_standby_recovery = sys.argv[1:]
evidence = {
    "schema_version": 1,
    "run_id": run_id,
    "result": "passed",
    "topology": (
        "PostgreSQL 17 primary/standby containers plus owner/takeover client "
        "containers in independent Docker network namespaces on one runner"
    ),
    "physical_cross_host": False,
    "primary_postgres_version": primary_version,
    "standby_postgres_version": standby_version,
    "partition_and_stale_owner_rejection": "passed",
    "streaming_replication": "passed",
    "standby_promotion": "passed",
    "old_primary_read_only": old_primary_read_only,
    "promoted_standby_in_recovery": promoted_standby_recovery,
    "multi_replica_serving_enabled": False,
    "non_claims": [
        "physical cross-host routing or firewall qualification",
        "managed-service-specific failover controller qualification",
        "production RPO/RTO or cross-region availability",
        "active/active serving authorization",
    ],
}
path = Path("artifacts/postgres-ha-self-contained.json")
path.parent.mkdir(parents=True, exist_ok=True)
path.write_text(json.dumps(evidence, indent=2, sort_keys=True) + "\n", encoding="utf-8")
print(json.dumps(evidence, indent=2, sort_keys=True))
PY

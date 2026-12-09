#!/usr/bin/env bash
# Builds the demo environments from scratch:
#
#   pg-test  / app           = base + test_changes/*   (the release + unreleased WIP)
#   pg-prod  / app           = base + prod_changes/*   (the last release + a hotfix)
#   pg-prod  / app_baseline  = base                    (prod as of the last release)
#
# The patches in patches/ are NOT applied anywhere; they are DeployRisk's input.
set -euo pipefail

DEMO_DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT_DIR="$(dirname "$DEMO_DIR")"
ADMIN_USER="${PG_ADMIN_USER:-postgres}"
DB="${PG_DB:-app}"
BASELINE_DB="${DB}_baseline"

compose() { docker compose -f "$ROOT_DIR/docker-compose.yml" "$@"; }

# psql <service> <database> [files...]: runs stdin, or the given files in order
run_sql() {
  local service=$1 database=$2
  shift 2
  if [[ $# -gt 0 ]]; then
    cat "$@" | compose exec -T "$service" psql -X -q -v ON_ERROR_STOP=1 -U "$ADMIN_USER" -d "$database"
  else
    compose exec -T "$service" psql -X -q -v ON_ERROR_STOP=1 -U "$ADMIN_USER" -d "$database"
  fi
}

reset_db() {
  local service=$1 database=$2
  run_sql "$service" "$database" <<'SQL'
SET client_min_messages = warning;
DROP SCHEMA IF EXISTS loyalty CASCADE;
DROP SCHEMA IF EXISTS reporting CASCADE;
-- objects a patch may have created by mistake in public
DROP FUNCTION IF EXISTS public.points_expiring(timestamptz);
SQL
}

shopt -s nullglob
base=("$DEMO_DIR"/base/*.sql)
test_changes=("$DEMO_DIR"/test_changes/*.sql)
prod_changes=("$DEMO_DIR"/prod_changes/*.sql)

echo "→ pg-test/$DB: base + ${#test_changes[@]} test change(s)"
reset_db pg-test "$DB"
run_sql pg-test "$DB" "${base[@]}" "${test_changes[@]}"

echo "→ pg-prod/$DB: base + ${#prod_changes[@]} prod change(s)"
reset_db pg-prod "$DB"
run_sql pg-prod "$DB" "${base[@]}" "${prod_changes[@]}"

echo "→ pg-prod/$BASELINE_DB: base only"
run_sql pg-prod "$DB" <<SQL
SELECT 'CREATE DATABASE $BASELINE_DB'
WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = '$BASELINE_DB') \gexec
SQL
reset_db pg-prod "$BASELINE_DB"
run_sql pg-prod "$BASELINE_DB" "${base[@]}"

echo "✓ demo dataset loaded"

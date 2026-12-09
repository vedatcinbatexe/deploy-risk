#!/bin/sh
# Runs once, when the container's data directory is first created.
# Creates the read-only role DeployRisk uses to read a customer environment.
#
# - pg_read_all_data (PG14+): SELECT on all tables and USAGE on all schemas,
#   including objects created later. Catalog functions such as
#   pg_get_functiondef() are available to every role.
# - default_transaction_read_only: every session starts read-only, as a
#   second line of defence on top of having no write grants.
set -eu

psql -v ON_ERROR_STOP=1 \
     -v ro_password="${DEPLOYRISK_RO_PASSWORD:-deployrisk_ro}" \
     --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<'EOSQL'
CREATE ROLE deployrisk_ro LOGIN PASSWORD :'ro_password';
GRANT pg_read_all_data TO deployrisk_ro;
ALTER ROLE deployrisk_ro SET default_transaction_read_only = on;
EOSQL

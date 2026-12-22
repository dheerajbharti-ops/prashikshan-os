#!/usr/bin/env bash
# Creates the databases, each with its own owner and password.
# PostgreSQL runs it once, when the data folder is first created. scripts/install.sh
# runs it again for the full edition (safe to repeat: existing roles and databases
# are left alone), so a standalone install can later become a full one.
#   app         always (APP_DB_PASSWORD)
#   keycloak    full edition only (KC_DB_PASSWORD set by docker-compose.full.yml)
#   mattermost  full edition only (CHAT_DB_PASSWORD set by docker-compose.full.yml)
set -euo pipefail

create_db() {
  local name="$1" user="$2" password="$3"
  psql -v ON_ERROR_STOP=1 --username "${POSTGRES_USER:-postgres}" --dbname postgres \
    --set=dbname="$name" --set=dbuser="$user" --set=dbpass="$password" <<'SQL'
SELECT format('CREATE ROLE %I LOGIN PASSWORD %L', :'dbuser', :'dbpass')
 WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'dbuser')
\gexec
SELECT format('CREATE DATABASE %I OWNER %I ENCODING %L', :'dbname', :'dbuser', 'UTF8')
 WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = :'dbname')
\gexec
SELECT format('REVOKE ALL ON DATABASE %I FROM PUBLIC', :'dbname')
\gexec
SQL
  echo "init: database $name ready"
}

if [ -z "${APP_DB_PASSWORD:-}" ]; then
  echo "init: APP_DB_PASSWORD is empty; refusing to create the app database" >&2
  exit 1
fi
create_db app app "$APP_DB_PASSWORD"
# Full edition: only when the overlay hands the passwords in.
if [ -n "${KC_DB_PASSWORD:-}" ]; then
  create_db keycloak keycloak "$KC_DB_PASSWORD"
fi
if [ -n "${CHAT_DB_PASSWORD:-}" ]; then
  create_db mattermost mattermost "$CHAT_DB_PASSWORD"
fi

#!/usr/bin/env bash
# Least-privilege PostgreSQL roles (#11).
#
# The postgres image runs this once, from /docker-entrypoint-initdb.d, when the data volume is
# empty. CI runs it against its service container with PGHOST=localhost. Run it as the superuser:
#   POSTGRES_USER                  superuser to connect as (PGPASSWORD or POSTGRES_PASSWORD if asked)
#   POSTGRES_DB                    database handed to the owner role
#   DB_OWNER_USER / _PASSWORD      owns the database and schema public; Alembic and the seed only
#   DB_APP_USER / _PASSWORD        API and worker: reads and writes rows, never changes the schema
#   APP_ENV=development            also creates au_sports_test, owned by the owner role
# Passwords reach psql through \getenv, so they never appear in argv, SQL text or output.
# Safe to re-run by hand (e.g. to rotate passwords), but a re-run grants the app role
# SELECT/INSERT/UPDATE/DELETE on every existing table in public again: it undoes any per-table
# REVOKE a migration made, so re-apply such a REVOKE afterwards. The one such REVOKE so far
# (migration 0011: alembic_version is read-only for the app role) is re-applied below.
set -euo pipefail

readonly TEST_DATABASE=au_sports_test

fail() {
  printf '01-roles.sh: %s\n' "$1" >&2
  exit 1
}

missing=()
for name in POSTGRES_USER POSTGRES_DB DB_OWNER_USER DB_OWNER_PASSWORD DB_APP_USER DB_APP_PASSWORD; do
  if [[ -z "${!name:-}" ]]; then
    missing+=("$name")
  fi
done
if ((${#missing[@]} > 0)); then
  fail "missing required environment variable(s): ${missing[*]}"
fi

if [[ "$DB_OWNER_USER" == "$DB_APP_USER" ||
  "$DB_OWNER_USER" == "$POSTGRES_USER" ||
  "$DB_APP_USER" == "$POSTGRES_USER" ]]; then
  fail "POSTGRES_USER, DB_OWNER_USER and DB_APP_USER must be three different roles"
fi

psql_version="$(psql --version | awk '{ print $3 }')"
psql_major="${psql_version%%.*}"
if ! [[ "$psql_major" =~ ^[0-9]+$ ]] || ((psql_major < 15)); then
  fail "psql 15 or newer is required (for \\getenv)"
fi

# Same fallback as the image's own entrypoint, for servers that ask the superuser for a password.
if [[ -z "${PGPASSWORD:-}" && -n "${POSTGRES_PASSWORD:-}" ]]; then
  export PGPASSWORD="$POSTGRES_PASSWORD"
fi

run_psql() {
  local database="$1"
  shift
  psql --no-psqlrc --quiet --set ON_ERROR_STOP=1 \
    --username "$POSTGRES_USER" --dbname "$database" \
    --set owner_user="$DB_OWNER_USER" --set app_user="$DB_APP_USER" "$@"
}

# Roles are cluster-wide: create them once, then (re)apply attributes, passwords and settings.
run_psql "$POSTGRES_DB" <<'SQL'
-- Keep statements that carry passwords out of the server log: not logged as statements, by
-- duration (or duration/transaction sampling), or when one fails.
SET log_statement = 'none';
SET log_min_duration_statement = -1;
SET log_min_duration_sample = -1;
SET log_transaction_sample_rate = 0;
SET log_min_error_statement = 'panic';
\getenv owner_password DB_OWNER_PASSWORD
\getenv app_password DB_APP_PASSWORD

SELECT format('CREATE ROLE %I', :'owner_user')
WHERE NOT EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = :'owner_user')
\gexec
SELECT format('CREATE ROLE %I', :'app_user')
WHERE NOT EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = :'app_user')
\gexec

ALTER ROLE :"owner_user" WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS
  PASSWORD :'owner_password';
ALTER ROLE :"app_user" WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS
  PASSWORD :'app_password';

-- A stuck request must not hold a venue row lock for long.
ALTER ROLE :"app_user" SET statement_timeout = '15s';
ALTER ROLE :"app_user" SET idle_in_transaction_session_timeout = '30s';
SQL

# Hands one database and its schema public to the owner role and gives the app role row access
# only. Default privileges cover every table and sequence the owner role creates later.
configure_database() {
  local database="$1"
  run_psql "$database" --set db_name="$database" <<'SQL'
ALTER DATABASE :"db_name" OWNER TO :"owner_user";
REVOKE ALL ON DATABASE :"db_name" FROM PUBLIC;
GRANT CONNECT ON DATABASE :"db_name" TO :"app_user";

ALTER SCHEMA public OWNER TO :"owner_user";
REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO :"app_user";

ALTER DEFAULT PRIVILEGES FOR ROLE :"owner_user" IN SCHEMA public
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO :"app_user";
ALTER DEFAULT PRIVILEGES FOR ROLE :"owner_user" IN SCHEMA public
  GRANT USAGE, SELECT ON SEQUENCES TO :"app_user";

-- A re-run also covers tables that migrations have already created (and so undoes any per-table
-- REVOKE a migration made; see the header).
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO :"app_user";
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO :"app_user";

-- Migration 0011: the app role may read alembic_version but never write it. The GRANT above just
-- gave the writes back, so take them away again (only once migrations have created the table).
SELECT format('REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON public.alembic_version FROM %I',
              :'app_user')
WHERE to_regclass('public.alembic_version') IS NOT NULL
\gexec
SQL
}

configure_database "$POSTGRES_DB"
printf '01-roles.sh: %s owns %s; %s has row access only\n' \
  "$DB_OWNER_USER" "$POSTGRES_DB" "$DB_APP_USER"

# pytest from the host (development only).
if [[ "${APP_ENV:-}" == "development" && "$POSTGRES_DB" != "$TEST_DATABASE" ]]; then
  run_psql "$POSTGRES_DB" --set test_db="$TEST_DATABASE" <<'SQL'
SELECT format('CREATE DATABASE %I OWNER %I', :'test_db', :'owner_user')
WHERE NOT EXISTS (SELECT FROM pg_catalog.pg_database WHERE datname = :'test_db')
\gexec
SQL
  configure_database "$TEST_DATABASE"
  printf '01-roles.sh: %s owns %s\n' "$DB_OWNER_USER" "$TEST_DATABASE"
fi

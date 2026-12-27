#!/usr/bin/env bash
set -Eeuo pipefail

: "\${POSTGRES_USER:?POSTGRES_USER is required}"
: "\${POSTGRES_DB:?POSTGRES_DB is required}"
: "\${SIP_AUTH_DB_USER:?SIP_AUTH_DB_USER is required}"
: "\${SIP_AUTH_DB_PASSWORD:?SIP_AUTH_DB_PASSWORD is required}"

if [[ ! "$SIP_AUTH_DB_USER" =~ ^[A-Za-z_][A-Za-z0-9_]{0,62}$ ]]; then
  echo "Invalid SIP_AUTH_DB_USER identifier." >&2
  exit 2
fi
if [[ ! "$SIP_AUTH_DB_PASSWORD" =~ ^[A-Fa-f0-9]{32,128}$ ]]; then
  echo "SIP_AUTH_DB_PASSWORD must be a 32-128 character hexadecimal secret." >&2
  exit 2
fi

psql \
  --no-psqlrc \
  --set=ON_ERROR_STOP=1 \
  --set=auth_user="$SIP_AUTH_DB_USER" \
  --set=auth_password="$SIP_AUTH_DB_PASSWORD" \
  --set=auth_db="$POSTGRES_DB" \
  --username "$POSTGRES_USER" \
  --dbname "$POSTGRES_DB" <<'SQL'
SELECT format(
    'CREATE ROLE %I LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT',
    :'auth_user',
    :'auth_password'
)
WHERE NOT EXISTS (
    SELECT 1 FROM pg_roles WHERE rolname = :'auth_user'
)
\gexec

SELECT format(
    'ALTER ROLE %I WITH LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT',
    :'auth_user',
    :'auth_password'
)
\gexec

GRANT CONNECT ON DATABASE :"auth_db" TO :"auth_user";
GRANT USAGE ON SCHEMA public TO :"auth_user";
GRANT SELECT ON sip_subscriber_active TO :"auth_user";
SQL

echo "Kamailio SIP auth read-only role is provisioned."

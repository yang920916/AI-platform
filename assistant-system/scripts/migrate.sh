#!/bin/sh
set -eu

: "${PGHOST:?PGHOST is required}"
: "${PGDATABASE:?PGDATABASE is required}"
: "${PGUSER:?PGUSER is required}"
: "${PGPASSWORD:?PGPASSWORD is required}"

if [ -z "${ASSISTANT_DB_PASSWORD:-}" ]; then
    echo "ASSISTANT_DB_PASSWORD 沒有設定（根目錄 .env），略過工具間助理的 migration。" >&2
    exit 0
fi

MIGRATIONS_DIR="${ASSISTANT_MIGRATIONS_DIR:-/assistant-migrations}"
SQL_DIR="${ASSISTANT_SQL_DIR:-/assistant-sql}"
SCHEMA="${ASSISTANT_SCHEMA:-assistant}"
SVC_ROLE="${ASSISTANT_SVC_ROLE:-assistant_svc}"

psql_base() { psql -X -v ON_ERROR_STOP=1 "$@"; }
checksum_file() {
    if command -v sha256sum >/dev/null 2>&1; then
        sha256sum "$1" | awk '{print $1}'
    else
        shasum -a 256 "$1" | awk '{print $1}'
    fi
}

echo "Waiting for PostgreSQL at ${PGHOST}:${PGPORT:-5432}/${PGDATABASE}..."
attempt=1
until psql_base -Atqc "SELECT 1" >/dev/null 2>&1; do
    if [ "$attempt" -ge 30 ]; then
        echo "PostgreSQL did not become ready after ${attempt} attempts." >&2
        exit 1
    fi
    attempt=$((attempt + 1))
    sleep 2
done

psql_base <<SQL
CREATE SCHEMA IF NOT EXISTS ${SCHEMA};
CREATE TABLE IF NOT EXISTS ${SCHEMA}.schema_migrations (
    version TEXT PRIMARY KEY,
    filename TEXT NOT NULL,
    checksum CHAR(64) NOT NULL,
    applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
REVOKE ALL ON SCHEMA ${SCHEMA} FROM PUBLIC;
REVOKE ALL ON ${SCHEMA}.schema_migrations FROM PUBLIC;
SQL

psql_base -q -v svc_password="$ASSISTANT_DB_PASSWORD" -v svc_role="$SVC_ROLE" -v target_schema="$SCHEMA" <<SQL
SET assistant.svc_password = :'svc_password';
SET assistant.svc_role = :'svc_role';
SET assistant.schema = :'target_schema';
\i ${SQL_DIR}/bootstrap_roles.sql
SQL

for migration in "${MIGRATIONS_DIR}"/*.sql; do
    [ -f "$migration" ] || continue
    filename=$(basename "$migration")
    version=${filename%%_*}
    checksum=$(checksum_file "$migration")
    recorded_checksum=$(psql_base -Atq -v version="$version" <<SQL
SELECT checksum FROM ${SCHEMA}.schema_migrations WHERE version = :'version';
SQL
    )
    if [ -n "$recorded_checksum" ]; then
        if [ "$recorded_checksum" != "$checksum" ]; then
            echo "Migration ${filename} was changed after it was applied." >&2
            exit 1
        fi
        echo "Already applied: ${filename}"
        continue
    fi

    echo "Applying: ${filename}"
    rendered=$(mktemp)
    trap 'rm -f "$rendered"' EXIT
    sed -e "s/__SCHEMA__/${SCHEMA}/g" -e "s/__SVC_ROLE__/${SVC_ROLE}/g" "$migration" > "$rendered"
    psql_base -1 -q -v version="$version" -v filename="$filename" -v checksum="$checksum" <<SQL
\i ${rendered}
INSERT INTO ${SCHEMA}.schema_migrations(version, filename, checksum)
VALUES (:'version', :'filename', :'checksum');
SQL
    rm -f "$rendered"
    trap - EXIT
done

psql_base -q -v svc_role="$SVC_ROLE" -v target_schema="$SCHEMA" <<SQL
SET assistant.svc_role = :'svc_role';
SET assistant.schema = :'target_schema';
\i ${SQL_DIR}/grants.sql
SQL
echo "assistant-system database migrations are up to date."

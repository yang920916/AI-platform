#!/bin/sh
set -eu

: "${PGHOST:?PGHOST is required}"
: "${PGDATABASE:?PGDATABASE is required}"
: "${PGUSER:?PGUSER is required}"                       # app_admin
: "${PGPASSWORD:?PGPASSWORD is required}"               # POSTGRES_ADMIN_PASSWORD
: "${RAG_SYSTEM_DB_PASSWORD:?RAG_SYSTEM_DB_PASSWORD is required}"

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

# Tracking table lives INSIDE rag_system, never public.schema_migrations --
# that table belongs to the shared database/scripts/migrate.sh pipeline and
# this script must never read or write it.
psql_base <<'SQL'
CREATE SCHEMA IF NOT EXISTS rag_system;
CREATE TABLE IF NOT EXISTS rag_system.schema_migrations (
    version     TEXT PRIMARY KEY,
    filename    TEXT NOT NULL,
    checksum    CHAR(64) NOT NULL,
    applied_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
REVOKE ALL ON rag_system.schema_migrations FROM PUBLIC;
SQL

for migration in /rag-migrations/*.sql; do
    [ -f "$migration" ] || continue
    filename=$(basename "$migration")
    version=${filename%%_*}
    checksum=$(checksum_file "$migration")
    recorded_checksum=$(psql_base -Atq -v version="$version" <<'SQL'
SELECT checksum FROM rag_system.schema_migrations WHERE version = :'version';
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
    # Schema change, role/grant bootstrap, and version record are one
    # transaction: a crash cannot leave an applied migration without its
    # schema_migrations row.
    psql_base -1 -v version="$version" -v filename="$filename" -v checksum="$checksum" \
        -v rag_system_db_password="$RAG_SYSTEM_DB_PASSWORD" <<SQL
\i $migration
INSERT INTO rag_system.schema_migrations(version, filename, checksum)
VALUES (:'version', :'filename', :'checksum');
SQL
done

echo "rag-system database migrations are up to date."

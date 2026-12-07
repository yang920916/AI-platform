#!/bin/sh
set -eu

: "${PGHOST:?PGHOST is required}"
: "${PGDATABASE:?PGDATABASE is required}"
: "${PGUSER:?PGUSER is required}"
: "${PGPASSWORD:?PGPASSWORD is required}"
: "${CENTRAL_IAM_DB_PASSWORD:?CENTRAL_IAM_DB_PASSWORD is required}"
: "${PII_DB_PASSWORD:?PII_DB_PASSWORD is required}"
: "${EDUTRACK_DB_PASSWORD:?EDUTRACK_DB_PASSWORD is required}"

psql_base() {
    psql -X -v ON_ERROR_STOP=1 "$@"
}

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

psql_base <<'SQL'
CREATE TABLE IF NOT EXISTS public.schema_migrations (
    version     TEXT PRIMARY KEY,
    filename    TEXT NOT NULL,
    checksum    CHAR(64) NOT NULL,
    applied_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
REVOKE ALL ON public.schema_migrations FROM PUBLIC;
SQL

for migration in /database/migrations/*.sql; do
    [ -f "$migration" ] || continue
    filename=$(basename "$migration")
    version=${filename%%_*}
    checksum=$(checksum_file "$migration")
    recorded_checksum=$(psql_base -Atq -v version="$version" <<'SQL'
SELECT checksum FROM public.schema_migrations WHERE version = :'version';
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

    # 0001 早期可能已由開發者手動執行；全部預期資料表都存在時，將它安全地
    # 納入版本紀錄，避免再次 CREATE TABLE。部分建立的狀態仍會直接失敗，要求人工檢查。
    if [ "$version" = "0001" ]; then
        baseline_exists=$(psql_base -Atqc \
            "SELECT bool_and(to_regclass(name) IS NOT NULL) FROM (VALUES
                ('iam.users'), ('iam.clients'), ('iam.user_roles'), ('iam.sessions'),
                ('iam.authorization_codes'), ('iam.audit_logs'), ('iam.password_reset_tokens'),
                ('pii.app_users'), ('pii.app_sessions'), ('pii.audit_logs')
            ) AS expected(name)")
        if [ "$baseline_exists" = "t" ]; then
            echo "Recording existing schema as baseline: ${filename}"
            psql_base -v version="$version" -v filename="$filename" -v checksum="$checksum" <<'SQL'
INSERT INTO public.schema_migrations(version, filename, checksum)
VALUES (:'version', :'filename', :'checksum');
SQL
            continue
        fi
    fi

    echo "Applying: ${filename}"
    # Schema change and version record are one transaction: a crash cannot
    # leave an applied migration without its schema_migrations row.
    psql_base -1 -v version="$version" -v filename="$filename" -v checksum="$checksum" <<SQL
\i $migration
INSERT INTO public.schema_migrations(version, filename, checksum)
VALUES (:'version', :'filename', :'checksum');
SQL
done

psql_base \
    -v central_iam_password="$CENTRAL_IAM_DB_PASSWORD" \
    -v pii_password="$PII_DB_PASSWORD" \
    -v edutrack_password="$EDUTRACK_DB_PASSWORD" \
    -f /database/bootstrap/service_roles.sql

echo "Database migrations and service-role grants are up to date."

#!/bin/sh
# db-overview-system 自己獨立的 migration 管線（比照 rag-system/scripts/migrate.sh）：
# 自己的 migrations/、自己的追蹤表 db_overview.schema_migrations，不碰共用的
# public.schema_migrations。它出錯只會擋住資料庫總覽自己。
#
# 每次執行：
#   1. 建好 schema 與追蹤表；
#   2. 重跑 sql/bootstrap_roles.sql（兩組資料庫帳號，輪替密碼不需要新 migration）；
#   3. 依序套用還沒套用過的 migrations/*.sql（有 checksum 檢查，已套用的檔案被改過就中止）。
set -eu

: "${PGHOST:?PGHOST is required}"
: "${PGDATABASE:?PGDATABASE is required}"
: "${PGUSER:?PGUSER is required}"                              # app_admin
: "${PGPASSWORD:?PGPASSWORD is required}"                      # POSTGRES_ADMIN_PASSWORD

# 資料庫總覽是選用的管理工具：根目錄 .env 還沒設好兩組密碼時，略過（結束代碼 0），
# 不要讓它擋住 docker compose up 對其他系統的部署。db-overview-system 本身會
# 因為連不上資料庫而顯示 unhealthy，設好 .env 再 up 一次就會建立。
if [ -z "${DB_OVERVIEW_DB_PASSWORD:-}" ] || [ -z "${DB_OVERVIEW_LOG_DB_PASSWORD:-}" ]; then
    echo "DB_OVERVIEW_DB_PASSWORD／DB_OVERVIEW_LOG_DB_PASSWORD 沒有設定（根目錄 .env），略過資料庫總覽的 migration。" >&2
    exit 0
fi

MIGRATIONS_DIR="${DB_OVERVIEW_MIGRATIONS_DIR:-/db-overview-migrations}"
SQL_DIR="${DB_OVERVIEW_SQL_DIR:-/db-overview-sql}"
SCHEMA=db_overview
LOG_ROLE=db_overview_log_svc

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
    version     TEXT PRIMARY KEY,
    filename    TEXT NOT NULL,
    checksum    CHAR(64) NOT NULL,
    applied_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
REVOKE ALL ON ${SCHEMA}.schema_migrations FROM PUBLIC;
SQL

# 密碼用 psql 變數傳進 session 設定，不會出現在命令列或輸出裡。
psql_base -q -v viewer_password="$DB_OVERVIEW_DB_PASSWORD" -v log_password="$DB_OVERVIEW_LOG_DB_PASSWORD" <<SQL
SET db_overview.viewer_password = :'viewer_password';
SET db_overview.log_password = :'log_password';
\i ${SQL_DIR}/bootstrap_roles.sql
SQL
echo "Database roles are up to date."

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
    sed -e "s/__SCHEMA__/${SCHEMA}/g" -e "s/__LOG_ROLE__/${LOG_ROLE}/g" "$migration" > "$rendered"
    # 結構變更與版本紀錄是同一個交易：中途失敗不會留下「已套用卻沒有紀錄」的狀態。
    psql_base -1 -q -v version="$version" -v filename="$filename" -v checksum="$checksum" <<SQL
\i ${rendered}
INSERT INTO ${SCHEMA}.schema_migrations(version, filename, checksum)
VALUES (:'version', :'filename', :'checksum');
SQL
    rm -f "$rendered"
done

echo "db-overview-system database migrations are up to date."

#!/bin/sh
# token-tracker 自己獨立的 migration 管線（比照 db-overview-system／rag-system）：
# 自己的 migrations/、自己的追蹤表 token_tracker.schema_migrations，不碰共用的
# public.schema_migrations。它出錯只會擋住 額度監控自己。
#
# 每次執行：
#   1. 建好 schema 與追蹤表；
#   2. 重跑 sql/bootstrap_roles.sql（應用程式的資料庫帳號，輪替密碼不需要新 migration）；
#   3. 依序套用還沒套用過的 migrations/*.sql（有 checksum 檢查，已套用的檔案被改過就中止）。
set -eu

: "${PGHOST:?PGHOST is required}"
: "${PGDATABASE:?PGDATABASE is required}"
: "${PGUSER:?PGUSER is required}"                              # app_admin
: "${PGPASSWORD:?PGPASSWORD is required}"                      # POSTGRES_ADMIN_PASSWORD

# 根目錄 .env 還沒設好 TOKEN_TRACKER_DB_PASSWORD 時略過（結束代碼 0），不要讓它擋住
# docker compose up 對其他系統的部署。token-tracker 本身會因為連不上資料庫而
# 顯示 unhealthy，設好 .env 再 up 一次就會建立。
if [ -z "${TOKEN_TRACKER_DB_PASSWORD:-}" ]; then
    echo "TOKEN_TRACKER_DB_PASSWORD 沒有設定（根目錄 .env），略過 額度監控的 migration。" >&2
    exit 0
fi

MIGRATIONS_DIR="${TOKEN_TRACKER_MIGRATIONS_DIR:-/token-tracker-migrations}"
SQL_DIR="${TOKEN_TRACKER_SQL_DIR:-/token-tracker-sql}"
SCHEMA="${TOKEN_TRACKER_SCHEMA:-token_tracker}"
SVC_ROLE="${TOKEN_TRACKER_SVC_ROLE:-token_tracker_svc}"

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
REVOKE ALL ON SCHEMA ${SCHEMA} FROM PUBLIC;
REVOKE ALL ON ${SCHEMA}.schema_migrations FROM PUBLIC;
SQL

# 密碼用 psql 變數傳進 session 設定，不會出現在命令列或輸出裡。
psql_base -q -v svc_password="$TOKEN_TRACKER_DB_PASSWORD" -v svc_role="$SVC_ROLE" -v target_schema="$SCHEMA" <<SQL
SET token_tracker.svc_password = :'svc_password';
SET token_tracker.svc_role = :'svc_role';
SET token_tracker.schema = :'target_schema';
\i ${SQL_DIR}/bootstrap_roles.sql
SQL
echo "Database role is up to date."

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
    sed -e "s/__SCHEMA__/${SCHEMA}/g" -e "s/__SVC_ROLE__/${SVC_ROLE}/g" "$migration" > "$rendered"
    # 結構變更與版本紀錄是同一個交易：中途失敗不會留下「已套用卻沒有紀錄」的狀態。
    psql_base -1 -q -v version="$version" -v filename="$filename" -v checksum="$checksum" <<SQL
\i ${rendered}
INSERT INTO ${SCHEMA}.schema_migrations(version, filename, checksum)
VALUES (:'version', :'filename', :'checksum');
SQL
    rm -f "$rendered"
done

# 套用完 migration 之後，再把應用程式帳號的權限明確給一次（可重複執行）：備份還原回來的資料表沒有授權，
# 靠這一步，還原之後下一次 docker compose up 就會修好（sql/grants.sql 有說明）。
psql_base -q -v svc_role="$SVC_ROLE" -v target_schema="$SCHEMA" <<SQL
SET token_tracker.svc_role = :'svc_role';
SET token_tracker.schema = :'target_schema';
\i ${SQL_DIR}/grants.sql
SQL
echo "Database permissions are up to date."

echo "token-tracker database migrations are up to date."

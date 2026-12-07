#!/bin/sh
# 在「其他資料來源」的資料庫（例如 CRM 的 Postgres 容器）建立資料庫總覽的唯讀帳號。
# 結構模式：這個帳號只能連線與查目錄，不能讀任何資料表的內容
# （只有 public.schema_migrations 的 filename 一欄，用來顯示結構版本）。
#
# 在資料庫容器裡用 unix socket 以超級使用者連線，所以**不需要資料庫管理密碼**。
# 可重複執行（也用來輪替密碼）。
#
# 唯讀帳號的密碼用「密碼檔」傳入最穩（不依賴 sudo 怎麼處理環境變數，也不會出現在命令列）：
#
#   umask 077; openssl rand -hex 24 > /tmp/dbo_ro_pw
#   sudo sh db-overview-system/scripts/provision_source.sh <資料庫容器名稱> <資料庫名稱> [超級使用者，預設 crm_user] /tmp/dbo_ro_pw
#
# 例（VM 上的 CRM）：
#   sudo sh scripts/provision_source.sh crm-crm-postgres-1 crm_db crm_user /tmp/dbo_ro_pw
#
# 密碼要同時寫進根目錄 .env 的 DB_OVERVIEW_CRM_PASSWORD（從同一個密碼檔讀，用完刪掉密碼檔）。
# 也可以改用環境變數 DBO_RO_PASSWORD（sudo 若不放行環境變數會失敗，例如 `sudo -E` 被忽略時）。
set -eu

CONTAINER="${1:?用法：provision_source.sh <資料庫容器名稱> <資料庫名稱> [超級使用者] [密碼檔]}"
DATABASE="${2:?用法：provision_source.sh <資料庫容器名稱> <資料庫名稱> [超級使用者] [密碼檔]}"
ADMIN="${3:-crm_user}"
PASSWORD_FILE="${4:-}"
if [ -z "${DBO_RO_PASSWORD:-}" ] && [ -n "$PASSWORD_FILE" ]; then
    [ -r "$PASSWORD_FILE" ] || { echo "讀不到密碼檔：$PASSWORD_FILE" >&2; exit 1; }
    DBO_RO_PASSWORD="$(cat "$PASSWORD_FILE")"
    export DBO_RO_PASSWORD
fi
: "${DBO_RO_PASSWORD:?請用第 4 個參數（密碼檔）或環境變數 DBO_RO_PASSWORD 傳入唯讀帳號的密碼}"
ROLE="${DBO_RO_ROLE:-db_overview_ro}"
SQL_FILE="$(cd "$(dirname "$0")/.." && pwd)/sql/source_structure_role.sql"

export DBO_RO_ROLE="$ROLE"
{
    # psql 在容器裡執行，用反引號讀容器內的環境變數；密碼不經過命令列。
    printf '%s\n' '\set ro_password `printenv DBO_RO_PASSWORD`'
    printf '%s\n' '\set ro_role `printenv DBO_RO_ROLE`'
    printf '%s\n' "SET db_overview.viewer_password = :'ro_password';"
    printf '%s\n' "SET db_overview.viewer_role = :'ro_role';"
    cat "$SQL_FILE"
} | docker exec -e DBO_RO_PASSWORD -e DBO_RO_ROLE -i "$CONTAINER" \
    psql -X -q -v ON_ERROR_STOP=1 -U "$ADMIN" -d "$DATABASE"

echo "已在 ${CONTAINER} 的資料庫 ${DATABASE} 建立／更新唯讀帳號 ${ROLE}（結構模式）。"
docker exec -i "$CONTAINER" psql -X -At -U "$ADMIN" -d "$DATABASE" \
    -c "SELECT '  帳號設定：' || array_to_string(rolconfig, ', ') FROM pg_roles WHERE rolname = '${ROLE}'"

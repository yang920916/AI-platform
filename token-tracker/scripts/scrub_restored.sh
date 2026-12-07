#!/bin/sh
# 把「還原到測試環境」的資料庫裡所有連結碼作廢（企劃書 3.7：還原到測試環境時憑證一律清除，避免測試環境誤用正式憑證）。
#
# 本系統沒有供應商憑證，唯一的「憑證」是回報程式用的連結碼，而且連結碼以金鑰（TOKEN_TRACKER_LINK_KEY）保管：
# 測試環境用另一把金鑰，正式的連結碼本來就驗證不過。這個腳本是第二道保險，也是「測試環境不小心用了同一把金鑰」時的補救——
# 把每個帳號的連結碼雜湊改成永遠對不上的值，並在稽核紀錄留一筆。帳號與歷史資料保留，使用者要測試就按「更換連結碼」。
#
# ⚠ 只能對「還原出來的測試環境資料庫」執行，絕對不要對正式環境執行（會讓所有人的回報程式立刻失效）。
#
#   PGHOST=… PGDATABASE=… PGUSER=app_admin PGPASSWORD=… sh scrub_restored.sh --yes
set -eu

: "${PGHOST:?PGHOST is required}"
: "${PGDATABASE:?PGDATABASE is required}"
: "${PGUSER:?PGUSER is required}"
: "${PGPASSWORD:?PGPASSWORD is required}"
SCHEMA="${TOKEN_TRACKER_SCHEMA:-token_tracker}"

if [ "${1:-}" != "--yes" ]; then
    echo "這會把 ${PGHOST} 的資料庫 ${PGDATABASE} 裡所有連結碼作廢（回報程式全部失效）。" >&2
    echo "只能用在還原出來的測試環境；確定的話加上 --yes。" >&2
    exit 1
fi

psql -X -v ON_ERROR_STOP=1 -h "$PGHOST" -p "${PGPORT:-5432}" -U "$PGUSER" -d "$PGDATABASE" -q <<SQL
BEGIN;
INSERT INTO ${SCHEMA}.audit_log (actor, action, owner_username, account_id, account_label, detail)
SELECT 'system', 'access_revoked', owner_username, id, display_name, '還原到測試環境：連結碼已作廢'
FROM ${SCHEMA}.accounts;
UPDATE ${SCHEMA}.accounts SET link_token_hash = 'revoked-' || id::text, refresh_requested_at = NULL;
COMMIT;
SQL

count=$(psql -X -At -h "$PGHOST" -p "${PGPORT:-5432}" -U "$PGUSER" -d "$PGDATABASE" -c "SELECT count(*) FROM ${SCHEMA}.accounts WHERE link_token_hash LIKE 'revoked-%'")
echo "已作廢 ${count} 個連結碼（${PGDATABASE}）。"

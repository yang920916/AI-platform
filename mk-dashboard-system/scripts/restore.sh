#!/bin/sh
# 把 MK_Dashboard 的資料還原成某一份備份（backup.sh 產生的 .dump）。只動 mk_dashboard schema，
# 不影響平台上其他系統。**會取代 MK_Dashboard 目前所有資料**，所以流程是：
#   1. 檢查備份檔可以讀；
#   2. 請你輸入 RESTORE 確認（非互動環境要加 --yes）；
#   3. 停掉 MK_Dashboard 服務（避免還原途中還有人寫入）；
#   4. 先把「還原前的現況」另外備份一份（還原錯了還能回去）；
#   5. 在單一交易裡還原：任何一步失敗就整個回復，不會留下還原一半的狀態；
#   6. 重跑 migration（補上備份之後才新增的資料表、重設應用程式帳號的權限）；
#   7. 啟動服務，印出各項筆數。
#
# 用法（在 VM 的專案根目錄任何位置）：
#   sh mk-dashboard-system/scripts/restore.sh postgres/backups/mk-dashboard/mk_dashboard_<時間>.dump
set -eu

cd "$(dirname "$0")/../.."

[ "${1:-}" ] || { echo "用法：sh mk-dashboard-system/scripts/restore.sh <備份檔.dump> [--yes]" >&2; exit 2; }
backup="$1"
[ -f "$backup" ] || { echo "找不到備份檔：$backup" >&2; exit 2; }

PG_EXEC="${MKD_PG_EXEC:-docker compose exec -T postgres}"
DB="${MKD_DB:-platform}"
ADMIN="${MKD_DB_ADMIN:-app_admin}"
SCHEMA="${MKD_SCHEMA:-mk_dashboard}"
APP_STOP="${MKD_APP_STOP:-docker compose stop mk-dashboard-system}"
APP_START="${MKD_APP_START:-docker compose start mk-dashboard-system}"
MIGRATE="${MKD_MIGRATE:-docker compose run --rm mk-dashboard-migrate}"

tmp_sql=$(mktemp)
chmod 600 "$tmp_sql"

echo "1/7 檢查備份檔…"
entries=$($PG_EXEC pg_restore --list < "$backup" | grep -c "TABLE DATA" || true)
[ "$entries" -ge 1 ] || { echo "這不是有效的 MK_Dashboard 備份（讀不到任何資料表）。" >&2; exit 1; }
echo "    可讀，含 ${entries} 個資料表的資料。"

echo "2/7 確認"
if [ "${2:-}" != "--yes" ]; then
    echo "    這會取代 MK_Dashboard 目前所有資料，還原成：$backup"
    printf "    確定請輸入 RESTORE："
    read -r answer
    [ "$answer" = "RESTORE" ] || { echo "已取消，沒有任何改動。"; exit 1; }
fi

stopped=""
trap 'code=$?; rm -f "$tmp_sql"; if [ "$code" -ne 0 ] && [ -n "$stopped" ]; then echo "" >&2; echo "還原沒有完成，MK_Dashboard 服務目前是停止的。資料沒有被改到一半（還原是單一交易）。" >&2; echo "排除原因後重跑這個指令；要先把服務開回來可執行：$APP_START" >&2; fi' EXIT

echo "3/7 停止 MK_Dashboard 服務…"
sh -c "$APP_STOP"
stopped=1

echo "4/7 先備份目前的狀態（還原錯了可以回到這一份）…"
if [ "$($PG_EXEC psql -U "$ADMIN" -d "$DB" -At -c "SELECT to_regnamespace('$SCHEMA') IS NOT NULL")" = "t" ]; then
    MKD_BACKUP_LABEL=before-restore sh mk-dashboard-system/scripts/backup.sh
else
    echo "    資料庫裡目前沒有 $SCHEMA（可能被整個刪掉了），沒有現況可以備份，略過。"
fi

echo "5/7 還原（單一交易，失敗會整個回復）…"
# 先把備份轉成 SQL 存在暫存檔（轉失敗就在這裡停下，還沒動到資料庫）。
$PG_EXEC pg_restore --no-owner -n "$SCHEMA" -f - < "$backup" > "$tmp_sql"
# 在同一個交易裡「整個 schema 砍掉重建，再灌回備份」：備份之後才新增的資料表也會一併拿掉，還原出來
# 就是備份當時的樣子；中途任何一步失敗，整個交易回復，現有資料原封不動。
# （pg_dump -n 的備份不含「建立 schema」這一步，所以這裡自己建。）
$PG_EXEC psql -U "$ADMIN" -d "$DB" -q -v ON_ERROR_STOP=1 --single-transaction \
    -c "DROP SCHEMA IF EXISTS $SCHEMA CASCADE" \
    -c "CREATE SCHEMA $SCHEMA" \
    -c "COMMENT ON SCHEMA $SCHEMA IS '行銷課專案管理平台（MK_Dashboard）：專案、行程、任務、人員與工作配置。'" \
    -f - < "$tmp_sql"

echo "6/7 重跑 migration（補上這份備份之後才新增的結構，並重設應用程式帳號的權限）…"
sh -c "$MIGRATE"

echo "7/7 啟動 MK_Dashboard 服務…"
sh -c "$APP_START"

echo "還原完成。各項筆數："
$PG_EXEC psql -U "$ADMIN" -d "$DB" -At -c "SELECT 'projects=' || count(*) FROM $SCHEMA.projects UNION ALL SELECT 'tasks=' || count(*) FROM $SCHEMA.tasks UNION ALL SELECT 'people=' || count(*) FROM $SCHEMA.people UNION ALL SELECT 'audit_log=' || count(*) FROM $SCHEMA.audit_log"
echo "請用主管帳號登入確認畫面與資料正常。"

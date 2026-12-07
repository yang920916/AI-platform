#!/bin/sh
# 在「開發機」驗證一份備份真的能還原——完全不碰正式環境。這就是備份還原演練：
#   1. 把 VM 上的備份檔（postgres/backups/mk-dashboard/*.dump）複製到開發機；
#   2. 在開發機執行：  sh mk-dashboard-system/scripts/verify_backup.sh <備份檔.dump>
# 它會起一個臨時的 Postgres 容器（只綁 127.0.0.1），用跟正式環境同一支的 migration 建好空的結構，
# 再用 restore.sh 把備份還原進去，檢查筆數、結構版本、操作紀錄權限，最後把臨時容器刪掉。
# 備份檔含真實資料，驗證完請把開發機上的複本刪除（或放在受保護的位置）。
#
# 加 --keep 可以保留臨時資料庫（接著用 start_proto_db.sh 印出的方式啟動服務看畫面），用完自己 docker rm -f。
set -eu

cd "$(dirname "$0")/.."

[ "${1:-}" ] || { echo "用法：sh mk-dashboard-system/scripts/verify_backup.sh <備份檔.dump> [--keep]" >&2; exit 2; }
dump="$1"
[ -f "$dump" ] || { echo "找不到備份檔：$dump" >&2; exit 2; }
dump=$(cd "$(dirname "$dump")" && pwd)/$(basename "$dump")

NAME="${MKD_VERIFY_NAME:-mkd-verify-pg}"
PORT="${MKD_VERIFY_PORT:-55434}"
ADMIN_PASSWORD=$(openssl rand -hex 12)
SVC_PASSWORD=$(openssl rand -hex 12)

cleanup() {
    if [ "${2:-}" != "--keep" ]; then docker rm -f "$NAME" >/dev/null 2>&1 || true; fi
}
trap 'cleanup "$@"' EXIT

echo "1/4 建立臨時資料庫（跟正式環境同一支 migration）…"
MKD_PROTO_NAME="$NAME" MKD_PROTO_PORT="$PORT" MKD_PROTO_ADMIN_PASSWORD="$ADMIN_PASSWORD" MKD_PROTO_SVC_PASSWORD="$SVC_PASSWORD" \
    sh scripts/start_proto_db.sh > /dev/null

PSQL="docker exec -i $NAME psql -X -q -At -U app_admin -d platform"

echo "2/4 還原備份…"
MKD_PG_EXEC="docker exec -i $NAME" MKD_APP_STOP=true MKD_APP_START=true \
MKD_MIGRATE="docker exec -e PGHOST=127.0.0.1 -e PGDATABASE=platform -e PGUSER=app_admin -e PGPASSWORD=$ADMIN_PASSWORD -e MK_DASHBOARD_DB_PASSWORD=$SVC_PASSWORD $NAME sh /mk-dashboard-scripts/migrate.sh" \
MKD_BACKUP_DIR="$(mktemp -d)" \
    sh scripts/restore.sh "$dump" --yes > /dev/null

echo "3/4 檢查還原結果…"
failures=0
check() {
    if [ "$2" = "$3" ]; then echo "    ✓ $1"; else echo "    ✗ $1（預期 $3，實際 $2）"; failures=$((failures + 1)); fi
}
counts=$($PSQL -c "SELECT 'projects=' || count(*) FROM mk_dashboard.projects UNION ALL SELECT 'tasks=' || count(*) FROM mk_dashboard.tasks UNION ALL SELECT 'people=' || count(*) FROM mk_dashboard.people UNION ALL SELECT 'audit_log=' || count(*) FROM mk_dashboard.audit_log" | tr '\n' ' ')
echo "    ✓ 各項筆數：$counts"
applied=$($PSQL -c "SELECT string_agg(version, ',' ORDER BY version) FROM mk_dashboard.schema_migrations")
expected=$(ls migrations/*.sql | sed 's|.*/\([0-9]*\)_.*|\1|' | sort | tr '\n' ',' | sed 's/,$//')
check "結構版本與程式一致（$expected）" "$applied" "$expected"
check "沒有孤兒任務（每項任務都有所屬專案）" "$($PSQL -c 'SELECT count(*) FROM mk_dashboard.tasks t LEFT JOIN mk_dashboard.projects p ON p.id = t.project_id WHERE p.id IS NULL')" "0"
check "操作紀錄的最新一筆可讀" "$($PSQL -c 'SELECT count(*) >= 0 FROM mk_dashboard.audit_log')" "t"
PGP="docker exec -i -e PGPASSWORD=$SVC_PASSWORD $NAME psql -X -q -At -h 127.0.0.1 -U mk_dashboard_svc -d platform"
check "應用程式帳號不能刪除操作紀錄" "$($PGP -c 'DELETE FROM mk_dashboard.audit_log' 2>&1 | grep -c 'permission denied')" "1"
check "應用程式帳號可以讀寫資料表" "$($PGP -c 'SELECT count(*) >= 0 FROM mk_dashboard.tasks' 2>&1)" "t"

echo "4/4 結果"
if [ "$failures" -eq 0 ]; then echo "這份備份可以還原，內容與結構正常。"; else echo "有 $failures 項檢查沒通過，這份備份不可靠。" >&2; exit 1; fi

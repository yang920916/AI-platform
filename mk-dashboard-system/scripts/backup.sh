#!/bin/sh
# 備份 MK_Dashboard 自己的資料（資料庫裡的 mk_dashboard schema：專案、任務、人員、操作紀錄、提醒紀錄…）。
#
# 為什麼另外做這一份：平台每天整座資料庫備份一次，但還原只能整庫還原（會連其他系統一起退回去）。
# 這份只備份／還原 MK_Dashboard，適合「匯入資料前」「升級前」「誤刪資料後只想救回這個系統」。
#
# 在 VM 的專案根目錄任何位置執行：  sh mk-dashboard-system/scripts/backup.sh
# 結果：postgres/backups/mk-dashboard/mk_dashboard_<UTC 時間>.dump（自訂格式，權限 600，不進 Git）。
# 保留最近 30 份（MKD_BACKUP_KEEP 可改）。備份檔含真實資料：要定期另外複製到別的地方（外接硬碟、
# 公司備份伺服器），只留在同一台機器防不了整台機器損壞。
set -eu

cd "$(dirname "$0")/../.."

PG_EXEC="${MKD_PG_EXEC:-docker compose exec -T postgres}"
DB="${MKD_DB:-platform}"
ADMIN="${MKD_DB_ADMIN:-app_admin}"
SCHEMA="${MKD_SCHEMA:-mk_dashboard}"
OUT_DIR="${MKD_BACKUP_DIR:-postgres/backups/mk-dashboard}"
KEEP="${MKD_BACKUP_KEEP:-30}"

mkdir -p "$OUT_DIR"
chmod 700 "$OUT_DIR"
stamp=$(date -u +%Y%m%dT%H%M%SZ)
label="${MKD_BACKUP_LABEL:+_$MKD_BACKUP_LABEL}"
file="$OUT_DIR/mk_dashboard_${stamp}${label}.dump"
# 同一秒內做兩份備份（例如手動備份後馬上還原，還原會先備份現況）也絕對不能互相覆蓋：撞名就加序號。
n=1
while [ -e "$file" ]; do
    file="$OUT_DIR/mk_dashboard_${stamp}${label}-${n}.dump"
    n=$((n + 1))
done
trap 'rm -f "$file.partial"' EXIT

# 先寫成 .partial，確認內容讀得出來才改名：中途失敗不會留下看起來正常、其實壞掉的備份。
(umask 077; $PG_EXEC pg_dump -U "$ADMIN" -d "$DB" -n "$SCHEMA" --format=custom --no-owner > "$file.partial")
entries=$($PG_EXEC pg_restore --list < "$file.partial" | grep -c "TABLE DATA" || true)
if [ "$entries" -lt 1 ]; then
    echo "備份內容檢查失敗：裡面沒有任何資料表（MK_Dashboard 的資料庫結構還沒建立嗎？）" >&2
    exit 1
fi
mv "$file.partial" "$file"
chmod 600 "$file"

# 只留最近 KEEP 份。
count=0
for old in $(ls -1t "$OUT_DIR"/mk_dashboard_*.dump 2>/dev/null); do
    count=$((count + 1))
    [ "$count" -gt "$KEEP" ] && rm -f "$old"
done

size=$(wc -c < "$file" | tr -d ' ')
echo "備份完成：$file（${size} 位元組，${entries} 個資料表的資料）"

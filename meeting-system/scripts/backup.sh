#!/bin/sh
set -eu

# 跟 database/scripts/backup.sh 同一套邏輯，只是備份對象從 PostgreSQL
# 換成兩個純檔案目錄：run_history/（每次會議的逐字稿與正式紀錄，系統唯一
# 產出正本）、knowledge_base/（管理者人工審核累積的知識庫）。outputs/ 是
# 處理中的暫存工作區、uploads/ 已經有 retention.py 的音檔保留政策在管理，
# 兩者都不在這裡的備份範圍內。

BACKUP_DIR="${BACKUP_DIR:-/backups}"
RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-14}"
INTERVAL_SECONDS="${BACKUP_INTERVAL_SECONDS:-86400}"

mkdir -p "$BACKUP_DIR"

log() {
    echo "[$(date -u +%FT%TZ)] $1"
}

run_backup() {
    timestamp=$(date -u +%Y%m%dT%H%M%SZ)
    dest="$BACKUP_DIR/meeting_data_${timestamp}.tar.gz"
    tmp="${dest}.tmp"

    log "Starting backup -> $dest"
    # -C /data 讓壓縮包裡的路徑是相對路徑（run_history/...、
    # knowledge_base/...），還原時解壓到任何目錄都不會帶著容器內部的
    # 絕對路徑。
    backup_ok=0
    if tar -czf "$tmp" -C /data run_history knowledge_base; then
        if [ -s "$tmp" ]; then
            mv "$tmp" "$dest"
            log "Backup complete: $(du -h "$dest" | cut -f1) written"
            backup_ok=1
        else
            log "Backup FAILED (archive was empty)"
            rm -f "$tmp"
        fi
    else
        log "Backup FAILED"
        rm -f "$tmp"
    fi

    if [ "$backup_ok" -eq 1 ]; then
        find "$BACKUP_DIR" -name "meeting_data_*.tar.gz" -mtime "+${RETENTION_DAYS}" -print -delete \
            | while read -r removed; do log "Removed expired backup: $removed"; done
    else
        log "Skipping retention prune after a failed backup"
    fi
}

log "Backup loop starting (every ${INTERVAL_SECONDS}s, ${RETENTION_DAYS}d retention, dir=${BACKUP_DIR})"
while true; do
    run_backup
    sleep "$INTERVAL_SECONDS"
done

#!/bin/sh
set -eu

: "${PGHOST:?PGHOST is required}"
: "${PGDATABASE:?PGDATABASE is required}"
: "${PGUSER:?PGUSER is required}"
: "${PGPASSWORD:?PGPASSWORD is required}"

BACKUP_DIR="${BACKUP_DIR:-/backups}"
RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-14}"
INTERVAL_SECONDS="${BACKUP_INTERVAL_SECONDS:-86400}"

mkdir -p "$BACKUP_DIR"

log() {
    echo "[$(date -u +%FT%TZ)] $1"
}

run_backup() {
    timestamp=$(date -u +%Y%m%dT%H%M%SZ)
    dest="$BACKUP_DIR/${PGDATABASE}_${timestamp}.sql.gz"
    tmp_sql="$BACKUP_DIR/.${PGDATABASE}_${timestamp}.sql.tmp"
    tmp_gz="${dest}.tmp"
    backup_ok=0

    log "Starting backup -> $dest"
    # pg_dump and gzip are checked separately (not piped straight into one
    # `if`) because /bin/sh's pipeline exit status is gzip's, not pg_dump's --
    # a failed pg_dump piped into a still-succeeding gzip used to produce a
    # valid-looking, empty .sql.gz that this script then happily kept as a
    # "successful" backup.
    if pg_dump -h "$PGHOST" -p "${PGPORT:-5432}" -U "$PGUSER" -d "$PGDATABASE" \
            --no-owner --no-privileges > "$tmp_sql"; then
        if [ -s "$tmp_sql" ] && gzip -c "$tmp_sql" > "$tmp_gz"; then
            mv "$tmp_gz" "$dest"
            log "Backup complete: $(du -h "$dest" | cut -f1) written"
            backup_ok=1
        else
            log "Backup FAILED (dump was empty or compression failed)"
            rm -f "$tmp_gz"
        fi
    else
        log "Backup FAILED (pg_dump exited non-zero)"
    fi
    rm -f "$tmp_sql"

    if [ "$backup_ok" -eq 1 ]; then
        find "$BACKUP_DIR" -name "${PGDATABASE}_*.sql.gz" -mtime "+${RETENTION_DAYS}" -print -delete \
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

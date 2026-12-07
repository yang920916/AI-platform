#!/bin/sh
set -eu

: "${PGHOST:?PGHOST is required}"
: "${PGDATABASE:?PGDATABASE is required}"
: "${PGUSER:?PGUSER is required}"
: "${PGPASSWORD:?PGPASSWORD is required}"

if [ "$#" -ne 1 ]; then
    echo "Usage: restore.sh <path-to-backup.sql.gz>" >&2
    exit 1
fi

backup_file="$1"
if [ ! -f "$backup_file" ]; then
    echo "Backup file not found: $backup_file" >&2
    exit 1
fi

echo "WARNING: this overwrites the current contents of database '${PGDATABASE}' at ${PGHOST}."
echo "Restoring from: ${backup_file}"
printf "Type 'yes' to continue: "
read -r confirm
if [ "$confirm" != "yes" ]; then
    echo "Aborted."
    exit 1
fi

tmp_sql="/tmp/restore_$$.sql"
if ! gunzip -c "$backup_file" > "$tmp_sql"; then
    echo "Restore FAILED: could not decompress $backup_file" >&2
    rm -f "$tmp_sql"
    exit 1
fi
if [ ! -s "$tmp_sql" ]; then
    echo "Restore FAILED: decompressed backup is empty" >&2
    rm -f "$tmp_sql"
    exit 1
fi
psql -X -v ON_ERROR_STOP=1 -h "$PGHOST" -p "${PGPORT:-5432}" -U "$PGUSER" -d "$PGDATABASE" < "$tmp_sql"
rm -f "$tmp_sql"
echo "Restore complete."

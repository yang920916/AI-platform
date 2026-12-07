#!/bin/sh
set -eu

if [ "$#" -ne 1 ]; then
    echo "Usage: restore.sh <path-to-backup.tar.gz>" >&2
    exit 1
fi

backup_file="$1"
if [ ! -f "$backup_file" ]; then
    echo "Backup file not found: $backup_file" >&2
    exit 1
fi

echo "WARNING: this overwrites files currently in run_history/ and knowledge_base/"
echo "with the same name as files in the backup (extra files not present in the"
echo "backup are left untouched)."
echo "Restoring from: ${backup_file}"
printf "Type 'yes' to continue: "
read -r confirm
if [ "$confirm" != "yes" ]; then
    echo "Aborted."
    exit 1
fi

tar -xzf "$backup_file" -C /data
echo "Restore complete."

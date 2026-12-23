#!/bin/bash
# Daily dump of the database, kept BACKUP_KEEP_DAYS days (default 30). Run by cron (see crontab.txt).
# The dumps live on the SAME disk as the database: they do not protect from the loss of the server.
set -u
DIR="${BACKUP_DIR:-/backups}"
KEEP_DAYS="${BACKUP_KEEP_DAYS:-30}"
CONTAINER="${BACKUP_DB_CONTAINER:-olympe-athena}"

umask 077
mkdir -p "$DIR" || exit 1
NAME="athena-$(date +%Y-%m-%d_%H%M%S).dump"
TMP="$DIR/.$NAME.partial"

echo "[BACKUP] $(date) start $NAME"
if docker exec "$CONTAINER" sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' > "$TMP" && [ -s "$TMP" ]; then
  mv "$TMP" "$DIR/$NAME"
  echo "[BACKUP] ok $(wc -c < "$DIR/$NAME") bytes"
  # Old dumps are removed ONLY after a good one exists: a failing dump never empties the folder.
  find "$DIR" -maxdepth 1 -name 'athena-*.dump' -mtime "+$KEEP_DAYS" -delete
else
  echo "[BACKUP] FAILED: no dump written, old dumps kept" >&2
  rm -f "$TMP"
  exit 1
fi

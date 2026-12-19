#!/usr/bin/env bash
# Consistent online SQLite backup (safe while the bot runs, WAL included), keep the last 7.
set -euo pipefail

APP_DIR="${APP_DIR:-/opt/deutsch-lehrer}"
DB="${DB:-$APP_DIR/data/learner_memory.sqlite3}"
DEST="${DEST:-$APP_DIR/data/backups/daily}"
KEEP="${KEEP:-7}"

mkdir -p "$DEST"
chmod 700 "$DEST"
stamp="$(date -u +%Y%m%dT%H%M%SZ)"
target="$DEST/learner_memory_$stamp.sqlite3"

sqlite3 "$DB" ".backup '$target'"
sqlite3 "$target" "PRAGMA integrity_check;" | grep -qx ok
gzip -9 "$target"
chmod 600 "$target.gz"

# Rotation: newest $KEEP stay.
ls -1t "$DEST"/learner_memory_*.sqlite3.gz 2>/dev/null | tail -n +"$((KEEP + 1))" | xargs -r rm --
echo "Backup written: $target.gz"

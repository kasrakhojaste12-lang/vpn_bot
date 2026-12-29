#!/usr/bin/env bash
# Backup for a single bot, every 3 hours:
#   - consistent SQLite snapshot (sqlite3 .backup)
#   - .env copy (permission-restricted, never world-readable)
#   - rotation: keep 14 days by default (BACKUP_KEEP_DAYS)
#   - optional copy of the database to Telegram (BACKUP_BOT_TOKEN + BACKUP_CHAT_ID in .env)
# Installed at /opt/bots/<bot>/bin/backup.sh and run by <bot>-backup.timer.
set -euo pipefail
umask 077

BOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
NAME="$(basename "$BOT_DIR")"
cd "$BOT_DIR"
ENV_FILE="$BOT_DIR/.env"
BACKUP_DIR="$BOT_DIR/backups"
KEEP_DAYS="${BACKUP_KEEP_DAYS:-14}"

mkdir -p "$BACKUP_DIR"
chmod 700 "$BACKUP_DIR"

if [ ! -f "$ENV_FILE" ]; then
  echo "ERROR: $ENV_FILE not found" >&2
  exit 1
fi

get_env() {
  local key="$1" default="${2:-}"
  local line
  line="$(grep -E "^${key}=" "$ENV_FILE" | head -1 || true)"
  if [ -z "$line" ]; then
    printf '%s' "$default"
    return
  fi
  local val="${line#*=}"
  val="${val%\"}"; val="${val#\"}"
  val="${val%\'}"; val="${val#\'}"
  printf '%s' "${val:-$default}"
}

DB_PATH="$(get_env DB_NAME "$BOT_DIR/data/vpnbot.db")"
case "$DB_PATH" in
  /*) ;;
  *) DB_PATH="$BOT_DIR/app/$DB_PATH" ;;
esac

STAMP="$(date +%Y%m%d-%H%M%S)"
TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT

if [ -f "$DB_PATH" ]; then
  sqlite3 "$DB_PATH" ".backup '$TMP_DIR/vpnbot.db'"
  CHECK="$(sqlite3 "$TMP_DIR/vpnbot.db" 'PRAGMA integrity_check;' | head -1)"
  if [ "$CHECK" != "ok" ]; then
    echo "ERROR: SQLite integrity_check failed: $CHECK" >&2
    exit 1
  fi
  chmod 600 "$TMP_DIR/vpnbot.db"
else
  echo "WARN: database not found at $DB_PATH; backing up .env only"
fi

cp -p "$ENV_FILE" "$TMP_DIR/.env"
chmod 600 "$TMP_DIR/.env"

ARCHIVE="$BACKUP_DIR/${NAME}-${STAMP}.tar.gz"
tar -C "$TMP_DIR" -czf "$ARCHIVE" .
chmod 600 "$ARCHIVE"

# Rotation: remove archives older than KEEP_DAYS
find "$BACKUP_DIR" -maxdepth 1 -type f -name "${NAME}-*.tar.gz" -mtime +"$KEEP_DAYS" -delete

echo "Backup created: $ARCHIVE ($(du -h "$ARCHIVE" | cut -f1))"
echo "Keeping archives newer than ${KEEP_DAYS} days in $BACKUP_DIR"
ls -1t "$BACKUP_DIR"/${NAME}-*.tar.gz 2>/dev/null | head -15 || true

TG_TOKEN="$(get_env BACKUP_BOT_TOKEN)"
TG_CHAT="$(get_env BACKUP_CHAT_ID)"
if [ -n "$TG_TOKEN" ] && [ -n "$TG_CHAT" ] && [ -f "$TMP_DIR/vpnbot.db" ]; then
  # Database only: .env holds the bot token and panel key, so it never leaves the server.
  # shortcut: Telegram bots can send 50 MB at most, split the file if the zipped database gets near that.
  COPY="$TMP_DIR/${NAME}-${STAMP}.db.gz"
  gzip -c "$TMP_DIR/vpnbot.db" > "$COPY"
  # The token goes through stdin so other users can't see it in the process list.
  if ! REPLY="$(printf 'url = "https://api.telegram.org/bot%s/sendDocument"\n' "$TG_TOKEN" |
      curl -K - -sS --fail-with-body --retry 4 --connect-timeout 15 --max-time 120 \
        --form-string "chat_id=$TG_CHAT" --form-string "disable_notification=true" \
        --form-string "caption=Backup of $NAME, $(date '+%Y-%m-%d %H:%M')" -F "document=@$COPY" 2>&1)"; then
    echo "ERROR: the backup is saved on the server but was not sent to Telegram: $REPLY" >&2
    exit 1
  fi
  echo "Sent to Telegram: $(basename "$COPY")"
fi

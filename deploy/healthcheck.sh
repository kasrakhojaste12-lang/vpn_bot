#!/usr/bin/env bash
# Simple health check for one bot: systemd service, SQLite DB, local admin panel.
set -euo pipefail

BOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
NAME="$(basename "$BOT_DIR")"
cd "$BOT_DIR"
ENV_FILE="$BOT_DIR/.env"
SERVICE="vpnbot-${NAME}.service"

get_env() {
  local key="$1" default="${2:-}"
  local line
  line="$(grep -E "^${key}=" "$ENV_FILE" | head -1 || true)"
  if [ -z "$line" ]; then printf '%s' "$default"; return; fi
  local val="${line#*=}"
  val="${val%\"}"; val="${val#\"}"; val="${val%\'}"; val="${val#\'}"
  printf '%s' "${val:-$default}"
}

FAIL=0

if systemctl is-active --quiet "$SERVICE"; then
  echo "OK   service $SERVICE active"
else
  echo "FAIL service $SERVICE not active"
  FAIL=1
fi

DB_PATH="$(get_env DB_NAME "$BOT_DIR/data/vpnbot.db")"
case "$DB_PATH" in /*) ;; *) DB_PATH="$BOT_DIR/app/$DB_PATH" ;; esac
if [ -f "$DB_PATH" ] && [ "$(sqlite3 "$DB_PATH" 'PRAGMA quick_check;' 2>/dev/null | head -1)" = "ok" ]; then
  echo "OK   database $DB_PATH"
else
  echo "FAIL database $DB_PATH missing or corrupt"
  FAIL=1
fi

HOST="$(get_env WEBAPP_HOST 127.0.0.1)"
PORT="$(get_env WEBAPP_PORT 8080)"
URL="http://${HOST}:${PORT}/admin/"
if curl -fsS --max-time 5 -o /dev/null "$URL" 2>/dev/null; then
  echo "OK   admin panel $URL"
else
  echo "FAIL admin panel $URL not reachable on localhost"
  FAIL=1
fi

exit "$FAIL"

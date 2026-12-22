#!/usr/bin/env bash
# Per-bot control script.
# Installed as /opt/bots/<bot>/bin/botctl.sh and symlinked to /usr/local/bin/<bot>-ctl.
# Usage: sudo <bot>-ctl status|start|stop|restart|logs [-f] [lines]|health|backup|update|rollback [commit]
set -euo pipefail

INVOKED="$(basename "${0}")"
NAME="${INVOKED%-ctl}"
if [ "$NAME" = "botctl.sh" ] || [ "$NAME" = "$INVOKED" ] || [ -z "$NAME" ]; then
  echo "Invoke through the <bot>-ctl symlink, e.g. sudo bot1-store-ctl status" >&2
  exit 2
fi

BOT_DIR="/opt/bots/${NAME}"
APP="$BOT_DIR/app"
VENV="$BOT_DIR/venv"
SERVICE="vpnbot-${NAME}.service"
BACKUP_SERVICE="${NAME}-backup.service"
BACKUP_TIMER="${NAME}-backup.timer"

require_root() {
  if [ "$(id -u)" -ne 0 ]; then
    echo "This action needs root. Run: sudo ${INVOKED} $*" >&2
    exit 1
  fi
}

as_bot() {
  sudo -u "$NAME" env HOME="$BOT_DIR" "$@"
}

usage() {
  cat <<USAGE
Usage: sudo ${INVOKED} <command>

Commands:
  status              Show service status, boot-enabled state and backup timer
  start               Start the bot service
  stop                Stop the bot service
  restart             Restart the bot service
  logs [-f] [N]       Show last N journald lines (default 100) or follow with -f
  health              Run DB + local admin panel + service health check
  backup              Run an immediate backup now
  update              Pull latest code from git, install requirements, restart
  rollback [commit]   Roll back app code to previous (or given) commit, reinstall deps, restart
USAGE
}

case "${1:-help}" in
  status)
    systemctl status "$SERVICE" --no-pager || true
    echo
    printf 'Boot enabled: '
    systemctl is-enabled "$SERVICE" 2>/dev/null || true
    echo
    systemctl list-timers --all "$BACKUP_TIMER" --no-pager 2>/dev/null || true
    ;;
  start)
    require_root "$@"
    systemctl start "$SERVICE"
    systemctl --no-pager --lines=20 status "$SERVICE" || true
    ;;
  stop)
    require_root "$@"
    systemctl stop "$SERVICE"
    ;;
  restart)
    require_root "$@"
    systemctl restart "$SERVICE"
    sleep 1
    systemctl --no-pager --lines=25 status "$SERVICE" || true
    ;;
  logs)
    shift || true
    if [ "${1:-}" = "-f" ]; then
      shift || true
      exec journalctl -u "$SERVICE" -f ${1:+-n "$1"}
    else
      journalctl -u "$SERVICE" -n "${1:-100}" --no-pager
    fi
    ;;
  health)
    "$BOT_DIR/bin/healthcheck.sh"
    ;;
  backup)
    require_root "$@"
    systemctl start "$BACKUP_SERVICE"
    journalctl -u "$BACKUP_SERVICE" -n 30 --no-pager
    ;;
  update)
    require_root "$@"
    if [ -n "$(as_bot git -C "$APP" status --porcelain)" ]; then
      echo "Refusing update: tracked files have local changes:" >&2
      as_bot git -C "$APP" status --short >&2
      exit 1
    fi
    PREV="$(as_bot git -C "$APP" rev-parse HEAD)"
    printf '%s\n' "$PREV" > "$BOT_DIR/.rollback_commit"
    chown root:root "$BOT_DIR/.rollback_commit"
    chmod 600 "$BOT_DIR/.rollback_commit"
    echo "Previous commit saved for rollback: $PREV"

    # Pre-update backup (best effort; do not block update if DB not initialized yet)
    systemctl start "$BACKUP_SERVICE" || echo "WARN: pre-update backup failed; continuing" >&2

    if [ -f "$APP/config.example.py" ] && [ -f "$APP/config.py" ] && ! cmp -s "$APP/config.example.py" "$APP/config.py"; then
      printf 'Local config.py differs from the original template. Back it up and migrate local values to .env before updating.\n' >&2
      exit 1
    fi
    as_bot env GIT_TERMINAL_PROMPT=0 git -C "$APP" pull --ff-only
    as_bot "$VENV/bin/pip" install -q --upgrade pip wheel
    as_bot "$VENV/bin/pip" install -q -r "$APP/requirements.txt" pillow
    systemctl restart "$SERVICE"
    sleep 1
    echo "Updated to: $(as_bot git -C "$APP" log --oneline -1)"
    systemctl --no-pager --lines=20 status "$SERVICE" || true
    ;;
  rollback)
    require_root "$@"
    TARGET="${2:-}"
    if [ -z "$TARGET" ]; then
      if [ ! -f "$BOT_DIR/.rollback_commit" ]; then
        echo "No rollback commit recorded. Usage: sudo ${INVOKED} rollback <commit>" >&2
        exit 1
      fi
      TARGET="$(cat "$BOT_DIR/.rollback_commit")"
    fi
    if ! as_bot git -C "$APP" cat-file -e "${TARGET}^{commit}" 2>/dev/null; then
      echo "Invalid commit: $TARGET" >&2
      exit 1
    fi
    CUR="$(as_bot git -C "$APP" rev-parse HEAD)"
    echo "Rolling back: $CUR -> $TARGET"
    as_bot git -C "$APP" reset --hard "$TARGET"
    if [ ! -f "$APP/config.py" ] && [ -f "$APP/config.example.py" ]; then
      install -m 640 -o "$NAME" -g "$NAME" "$APP/config.example.py" "$APP/config.py"
    fi
    printf '%s\n' "$CUR" > "$BOT_DIR/.rollback_commit"
    chown root:root "$BOT_DIR/.rollback_commit"
    chmod 600 "$BOT_DIR/.rollback_commit"
    as_bot "$VENV/bin/pip" install -q -r "$APP/requirements.txt" pillow
    systemctl restart "$SERVICE"
    sleep 1
    systemctl --no-pager --lines=20 status "$SERVICE" || true
    ;;
  help|-h|--help)
    usage
    ;;
  *)
    usage >&2
    exit 2
    ;;
esac

#!/usr/bin/env bash
# Add a new isolated Python bot under /opt/bots/<name>/.
# Usage: sudo ./add-bot.sh <bot-name> <localhost-web-port> [git-repo-url]
# Example: sudo ./add-bot.sh bot2 8082 https://github.com/user/repo.git
# The bot is NOT started: fill its .env first, then start vpnbot-<name>.service.
set -euo pipefail

SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
NAME="${1:-}"
PORT="${2:-}"
REPO="${3:-https://github.com/kasrakhojaste12-lang/vpn_bot.git}"

if [ "$(id -u)" -ne 0 ]; then
  echo "Run as root: sudo $0 <bot-name> <localhost-web-port> [git-repo-url]" >&2
  exit 1
fi
if [ -z "$NAME" ] || [ -z "$PORT" ]; then
  echo "Usage: sudo $0 <bot-name> <localhost-web-port> [git-repo-url]" >&2
  exit 2
fi
if ! [[ "$NAME" =~ ^[a-z0-9][a-z0-9-]{1,31}$ ]]; then
  echo "Invalid bot name (use lowercase letters, digits, hyphen; 2-32 chars)." >&2
  exit 2
fi
if ! [[ "$PORT" =~ ^[0-9]+$ ]] || [ "$PORT" -lt 1024 ] || [ "$PORT" -gt 65535 ]; then
  echo "Invalid port (use 1024-65535)." >&2
  exit 2
fi
if id "$NAME" >/dev/null 2>&1 || [ -e "/opt/bots/$NAME" ]; then
  echo "Bot/user/name already exists: $NAME" >&2
  exit 1
fi
# Ensure the port is not used by another bot's .env under /opt/bots
if grep -RhsE "^WEBAPP_PORT=${PORT}$" /opt/bots/*/.env 2>/dev/null | grep -q .; then
  echo "Port $PORT is already configured for another bot under /opt/bots" >&2
  exit 1
fi

BOT_DIR="/opt/bots/$NAME"
SERVICE="vpnbot-${NAME}.service"
BACKUP_SERVICE="${NAME}-backup.service"
BACKUP_TIMER="${NAME}-backup.timer"

echo "==> Creating system user and directories for $NAME"
useradd --system --home-dir "$BOT_DIR" --no-create-home --shell /usr/sbin/nologin "$NAME"
install -d -m 750 -o "$NAME" -g "$NAME" "$BOT_DIR"
install -d -m 750 -o "$NAME" -g "$NAME" "$BOT_DIR/data" "$BOT_DIR/backups" "$BOT_DIR/logs" "$BOT_DIR/bin"

echo "==> Cloning application code"
sudo -u "$NAME" env HOME="$BOT_DIR" GIT_TERMINAL_PROMPT=0 git clone --depth 1 "$REPO" "$BOT_DIR/app"
if [ ! -f "$BOT_DIR/app/config.example.py" ]; then
  echo "ERROR: cloned repo has no config.example.py; adjust this bot manually." >&2
  exit 1
fi
install -m 640 -o "$NAME" -g "$NAME" "$BOT_DIR/app/config.example.py" "$BOT_DIR/app/config.py"

echo "==> Creating placeholder .env (mode 600)"
if [ -f "$BOT_DIR/app/.env.example" ]; then
  install -m 600 -o "$NAME" -g "$NAME" "$BOT_DIR/app/.env.example" "$BOT_DIR/.env"
  sed -i -E \
    -e 's|^BOT_TOKEN=.*|BOT_TOKEN=|' \
    -e 's|^ADMIN_IDS=.*|ADMIN_IDS=|' \
    -e "s|^DB_NAME=.*|DB_NAME=${BOT_DIR}/data/vpnbot.db|" \
    -e 's|^WEBAPP_HOST=.*|WEBAPP_HOST=127.0.0.1|' \
    -e "s|^WEBAPP_PORT=.*|WEBAPP_PORT=${PORT}|" \
    -e 's|^ADMIN_PANEL_PASSWORD=.*|ADMIN_PANEL_PASSWORD=|' \
    "$BOT_DIR/.env"
  chown "$NAME:$NAME" "$BOT_DIR/.env"
  chmod 600 "$BOT_DIR/.env"
else
  echo "WARNING: .env.example missing in repo; create $BOT_DIR/.env manually (mode 600)." >&2
fi
ln -sfn "$BOT_DIR/.env" "$BOT_DIR/app/.env"

echo "==> Installing scripts and virtualenv"
for s in botctl.sh backup.sh healthcheck.sh; do
  install -m 755 -o "$NAME" -g "$NAME" "$SRC_DIR/$s" "$BOT_DIR/bin/$s"
done
ln -sfn "$BOT_DIR/bin/botctl.sh" "/usr/local/bin/${NAME}-ctl"
if [ -f "$SRC_DIR/../README_DEPLOY.md" ]; then
  install -m 644 -o root -g root "$SRC_DIR/../README_DEPLOY.md" "$BOT_DIR/README_DEPLOY.md"
elif [ -f "$SRC_DIR/README_DEPLOY.md" ]; then
  install -m 644 -o root -g root "$SRC_DIR/README_DEPLOY.md" "$BOT_DIR/README_DEPLOY.md"
fi

sudo -u "$NAME" env HOME="$BOT_DIR" python3 -m venv "$BOT_DIR/venv"
sudo -u "$NAME" env HOME="$BOT_DIR" "$BOT_DIR/venv/bin/pip" install -q --upgrade pip wheel
sudo -u "$NAME" env HOME="$BOT_DIR" "$BOT_DIR/venv/bin/pip" install -q -r "$BOT_DIR/app/requirements.txt" pillow

echo "==> Writing systemd units"
cat > "/etc/systemd/system/$SERVICE" <<UNIT
[Unit]
Description=VPN Bot $NAME (aiogram + admin panel)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$NAME
Group=$NAME
WorkingDirectory=$BOT_DIR/app
EnvironmentFile=$BOT_DIR/.env
Environment=PYTHONUNBUFFERED=1
Environment=PYTHONDONTWRITEBYTECODE=1
ExecStart=$BOT_DIR/venv/bin/python $BOT_DIR/app/main.py
Restart=always
RestartSec=5
KillSignal=SIGINT
TimeoutStopSec=20
NoNewPrivileges=true
PrivateTmp=true
PrivateDevices=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths=$BOT_DIR/data $BOT_DIR/logs $BOT_DIR/backups
ProtectKernelTunables=true
ProtectKernelModules=true
ProtectControlGroups=true
ProtectClock=true
ProtectHostname=true
RestrictSUIDSGID=true
RestrictRealtime=true
RestrictNamespaces=true
LockPersonality=true
SystemCallArchitectures=native
CapabilityBoundingSet=
AmbientCapabilities=
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX AF_NETLINK
UMask=0077
StandardOutput=journal
StandardError=journal
SyslogIdentifier=$NAME

[Install]
WantedBy=multi-user.target
UNIT

cat > "/etc/systemd/system/$BACKUP_SERVICE" <<UNIT
[Unit]
Description=Daily backup for VPN Bot $NAME
After=local-fs.target

[Service]
Type=oneshot
User=$NAME
Group=$NAME
WorkingDirectory=$BOT_DIR
Environment=BACKUP_KEEP_DAYS=14
ExecStart=$BOT_DIR/bin/backup.sh
NoNewPrivileges=true
PrivateTmp=true
PrivateDevices=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths=$BOT_DIR/backups
ProtectKernelTunables=true
ProtectKernelModules=true
ProtectControlGroups=true
RestrictSUIDSGID=true
LockPersonality=true
SystemCallArchitectures=native
CapabilityBoundingSet=
UMask=0077
StandardOutput=journal
StandardError=journal
SyslogIdentifier=${NAME}-backup
UNIT

cat > "/etc/systemd/system/$BACKUP_TIMER" <<UNIT
[Unit]
Description=Schedule daily backup for VPN Bot $NAME

[Timer]
OnCalendar=*-*-* 03:30:00
RandomizedDelaySec=15m
Persistent=true
Unit=$BACKUP_SERVICE

[Install]
WantedBy=timers.target
UNIT

chmod 644 "/etc/systemd/system/$SERVICE" "/etc/systemd/system/$BACKUP_SERVICE" "/etc/systemd/system/$BACKUP_TIMER"
systemctl daemon-reload
systemd-analyze verify "/etc/systemd/system/$SERVICE" "/etc/systemd/system/$BACKUP_SERVICE" "/etc/systemd/system/$BACKUP_TIMER" || true
systemctl enable "$SERVICE"
systemctl enable --now "$BACKUP_TIMER"

cat <<DONE

Bot '$NAME' created (not started yet):
  directory : $BOT_DIR
  service   : $SERVICE (enabled at boot)
  web port  : 127.0.0.1:$PORT
  backups   : $BOT_DIR/backups (timer $BACKUP_TIMER, daily 03:30, keep 14 days)
  control   : sudo ${NAME}-ctl status|logs|start|restart|health|backup|update|rollback

Next steps:
  1. Edit $BOT_DIR/.env and set BOT_TOKEN, ADMIN_IDS, admin panel password,
     PasarGuard credentials/URL and card/support values. Keep mode 600.
  2. Verify the port $PORT is not used by another bot.
  3. Start it: sudo systemctl start $SERVICE && sudo ${NAME}-ctl health
DONE

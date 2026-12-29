#!/usr/bin/env bash
# Give a bot's Mini App an HTTPS address without owning a domain: https://<ip>.sslip.io:<port>/
# Usage: sudo ./mini-app-https.sh <bot-name> <public-ipv4> [public-port]
# Touches only /opt/bots/<bot-name>/https, two units named after the bot and two firewall rules.
# Ports 80/443 are not used, so other sites on the server are not affected. Safe to run again.
set -euo pipefail

SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
NAME="${1:-}"
IP="${2:-}"
PORT="${3:-8443}"
CADDY_VERSION=2.11.9
CADDY_SHA512=0e85544340290a16ce4bfb76fe7d65e9de1bf3a6e67f5ccfff30b30d27ea4c73e078077b7bf3e58ae60b6b12e44327705287059c775bca5782e8ee85ea7edd75

if [ "$(id -u)" -ne 0 ]; then echo "Run as root." >&2; exit 1; fi
if ! [[ "$NAME" =~ ^[a-z0-9][a-z0-9-]{1,31}$ ]] || ! [[ "$IP" =~ ^[0-9]+(\.[0-9]+){3}$ ]] || ! [[ "$PORT" =~ ^[0-9]+$ ]]; then
  echo "Usage: sudo $0 <bot-name> <public-ipv4> [public-port]" >&2; exit 2
fi
BOT_DIR="/opt/bots/$NAME"
DIR="$BOT_DIR/https"
HOST="${IP//./-}.sslip.io"
APP_PORT="$(sed -n 's/^WEBAPP_PORT=//p' "$BOT_DIR/.env")"
WEB="${NAME}-https.service"
CERT="${NAME}-https-cert"
as_bot() { sudo -u "$NAME" env HOME="$DIR" "$@"; }

echo "==> Files in $DIR"
install -d -m 750 -o "$NAME" -g "$NAME" "$DIR"
install -m 755 "$SRC_DIR/acme_dns.py" "$DIR/acme_dns.py"
if ! "$DIR/caddy" version 2>/dev/null | grep -q "^v$CADDY_VERSION "; then
  TMP="$(mktemp -d)"
  curl -fsSL -o "$TMP/caddy.tar.gz" "https://github.com/caddyserver/caddy/releases/download/v$CADDY_VERSION/caddy_${CADDY_VERSION}_linux_amd64.tar.gz"
  echo "$CADDY_SHA512  $TMP/caddy.tar.gz" | sha512sum -c --quiet
  tar -xzf "$TMP/caddy.tar.gz" -C "$TMP" caddy
  install -m 755 "$TMP/caddy" "$DIR/caddy"
  rm -rf "$TMP"
fi
[ -x "$DIR/venv/bin/certbot" ] || { as_bot python3 -m venv "$DIR/venv"; as_bot "$DIR/venv/bin/pip" install -q certbot; }

# Only the Mini App is public. The admin panel stays reachable through the SSH tunnel alone.
cat > "$DIR/Caddyfile" <<CADDY
{
	admin unix/$DIR/admin.sock
	auto_https off
	persist_config off
	servers {
		protocols h1 h2
	}
}
https://$HOST:$PORT {
	bind $IP
	tls $DIR/certbot/live/$HOST/fullchain.pem $DIR/certbot/live/$HOST/privkey.pem
	@app path / /static/* /api/*
	@files path / /static/*
	encode @files gzip
	handle @app {
		reverse_proxy 127.0.0.1:$APP_PORT
	}
	respond 404
}
CADDY

HARDENING="User=$NAME
Group=$NAME
Environment=HOME=$DIR
NoNewPrivileges=true
PrivateTmp=true
PrivateDevices=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths=$DIR
InaccessiblePaths=$BOT_DIR/.env $BOT_DIR/data $BOT_DIR/backups
ProtectKernelTunables=true
ProtectKernelModules=true
ProtectControlGroups=true
RestrictSUIDSGID=true
LockPersonality=true
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX AF_NETLINK
UMask=0077"

cat > "/etc/systemd/system/$WEB" <<UNIT
[Unit]
Description=HTTPS address of the Mini App of $NAME
After=network-online.target
Wants=network-online.target

[Service]
ExecStart=$DIR/caddy run --config $DIR/Caddyfile
Restart=always
RestartSec=5
CapabilityBoundingSet=
$HARDENING

[Install]
WantedBy=multi-user.target
UNIT

cat > "/etc/systemd/system/$CERT.service" <<UNIT
[Unit]
Description=Get or renew the HTTPS certificate of $NAME
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
ExecStart=$DIR/venv/bin/certbot certonly --non-interactive --agree-tos --register-unsafely-without-email --keep-until-expiring --config-dir $DIR/certbot --work-dir $DIR/certbot/work --logs-dir $DIR/certbot/logs -d $HOST --manual --preferred-challenges dns --manual-auth-hook "$DIR/acme_dns.py auth $IP" --manual-cleanup-hook "$DIR/acme_dns.py cleanup"
ExecStartPost=-$DIR/caddy reload --force --config $DIR/Caddyfile --address unix/$DIR/admin.sock
AmbientCapabilities=CAP_NET_BIND_SERVICE
CapabilityBoundingSet=CAP_NET_BIND_SERVICE
$HARDENING
UNIT

cat > "/etc/systemd/system/$CERT.timer" <<UNIT
[Unit]
Description=Daily certificate check for $NAME

[Timer]
OnCalendar=daily
RandomizedDelaySec=2h
Persistent=true

[Install]
WantedBy=timers.target
UNIT

echo "==> Firewall"
ufw allow proto udp to "$IP" port 53 comment "$NAME-cert"
ufw allow proto tcp to "$IP" port "$PORT" comment "$NAME-miniapp"

echo "==> Certificate"
systemctl daemon-reload
systemctl start "$CERT.service"
systemctl enable --now "$CERT.timer"
systemctl enable "$WEB"
systemctl restart "$WEB"
echo "Ready. Set WEBAPP_URL=https://$HOST:$PORT/ in $BOT_DIR/.env and restart the bot."

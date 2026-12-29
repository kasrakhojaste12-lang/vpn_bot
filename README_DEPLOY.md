# Deployment & Operations Guide (`bot1-store` on VPS)

This server runs each bot fully isolated under `/opt/bots/<bot-name>/` with its own
system user, Python virtualenv, `.env`, SQLite DB, logs/backups and systemd unit.

## Server baseline

- OS: Ubuntu 26.04 LTS, timezone `Asia/Tehran`
- SSH: key-only (`PasswordAuthentication no`, `PermitRootLogin prohibit-password`), port 22
- Users: `deploy` (sudo, key login for operations) and `bot1-store` (system user, nologin)
- Firewall: UFW configured on request; plan is default deny incoming, allow outgoing, allow 22/tcp only
- Fail2ban: `sshd` jail enabled (5 failures / 10 min -> 1 hour ban)
- Unattended security upgrades enabled, automatic reboot disabled
- Swap: existing 1 GB `/swapfile`
- No public web port for the bot: the aiohttp admin panel/Mini App listens on `127.0.0.1:8081`

## Bot #1 layout

| Item | Value |
|---|---|
| Bot name | `bot1-store` |
| Code | `/opt/bots/bot1-store/app` (git clone of `vpn_bot`) |
| Virtualenv | `/opt/bots/bot1-store/venv` |
| Config | `/opt/bots/bot1-store/app/config.py` (versioned environment loader, no secrets) |
| Secrets | `/opt/bots/bot1-store/.env` (mode `600`, owner `bot1-store`; also symlinked as `app/.env`) |
| Database | `/opt/bots/bot1-store/data/vpnbot.db` |
| Backups | `/opt/bots/bot1-store/backups` (mode `700`, archives `600`) |
| Local web/admin | `http://127.0.0.1:8081/admin/` (localhost only) |
| systemd service | `vpnbot-bot1-store.service` (enabled at boot, Restart=always) |
| Backup timer | `bot1-store-backup.timer` / `bot1-store-backup.service` (every 3 hours, keep 14 days) |
| Control command | `sudo bot1-store-ctl ...` |
| Reserved for bot #2 | user/dir `bot2`, port `8082` |

## 1. Fill `.env` on the server (manual, no secrets in chat/git)

The `.env` is already created with safe placeholders and mode `600`. Fill these before
starting the service (use nano/vim over SSH; do not paste secrets into chat):

```bash
ssh deploy@<SERVER_IP>
sudo nano /opt/bots/bot1-store/.env
sudo chown bot1-store:bot1-store /opt/bots/bot1-store/.env
sudo chmod 600 /opt/bots/bot1-store/.env
```

Required/important values:

- `BOT_TOKEN` - token for **bot #1 only** from @BotFather (never share with bot #2)
- `ADMIN_IDS` - comma-separated numeric Telegram IDs of bot admins
- `ADMIN_PANEL_USERNAME` / `ADMIN_PANEL_PASSWORD` - strong web admin password (or
  `ADMIN_PANEL_PASSWORD_HASH` from `python -m admin_panel.manage hash "..."`)
- `CARD_NUMBER`, `CARD_HOLDER_NAME`, `SUPPORT_USERNAME`, `CHANNEL_LINK`, `TUTORIAL_LINK`
- `PANEL_URL`, `PANEL_AUTH_MODE`, and either `PANEL_API_KEY` or
  `PANEL_USERNAME`/`PANEL_PASSWORD`, plus `PANEL_GROUP_IDS` for this bot's PasarGuard
  panel (must not collide with bot #2's panel credentials)
- Optional: `WEBAPP_URL` later after a domain + HTTPS reverse proxy is configured
- Keep `WEBAPP_HOST=127.0.0.1` and `WEBAPP_PORT=8081`

Start and verify:

```bash
sudo systemctl start vpnbot-bot1-store.service
sudo systemctl enable vpnbot-bot1-store.service   # already enabled
sudo bot1-store-ctl status
sudo bot1-store-ctl logs 100
sudo bot1-store-ctl health
```

The first start initializes the SQLite DB and default menu/texts; check Telegram with
`/start` and `/admin`.

## 2. Accessing the admin panel without a domain (SSH tunnel)

The web server is bound to localhost only, so nothing is exposed to the internet. From
your local computer keep this tunnel open:

```bash
ssh -N -L 8081:127.0.0.1:8081 deploy@<SERVER_IP>
```

Then open `http://127.0.0.1:8081/admin/` in your browser while the ssh command is
running. (On Windows PowerShell/CMD the same `ssh` command works.) When a domain is
available later, install Caddy/Nginx + Let's Encrypt, allow 80/443 in UFW, proxy to
`127.0.0.1:8081`, and set `WEBAPP_URL=https://your-domain/` in `.env`.

### Mini App without a domain

`sudo ./mini-app-https.sh <bot-name> <public-ipv4> [port]` (in `deploy/`) gives the Mini App
the address `https://<ip-with-dashes>.sslip.io:8443/` with a Let's Encrypt certificate. It
does not use ports 80/443, so it can run beside other sites. Only `/`, `/static/` and `/api/`
are public; the admin panel still needs the SSH tunnel. The certificate renews by itself
(`<bot-name>-https-cert.timer`); the site is `<bot-name>-https.service`. The name depends on
the free sslip.io service, so move to an own domain if that ever stops working.

## 3. Daily operations

```bash
sudo bot1-store-ctl status          # systemd status, boot-enabled, backup timer
sudo bot1-store-ctl logs 150        # last 150 journald lines
sudo bot1-store-ctl logs -f         # follow logs
sudo bot1-store-ctl restart         # restart service
sudo bot1-store-ctl health          # service + SQLite integrity + local admin HTTP check
sudo bot1-store-ctl backup          # run a backup now
sudo bot1-store-ctl update          # git pull + pip install + restart (saves rollback commit)
sudo bot1-store-ctl rollback        # rollback tracked code to previous commit, reinstall, restart
sudo bot1-store-ctl rollback <sha>  # rollback to a specific commit
```

Update workflow: commit/push changes to the repo, then on the server run
`sudo bot1-store-ctl update`. Tracked local changes block the update. Credentials belong
in `.env`, outside version control. **Before upgrading from a release with a local,
ignored `config.py`**, back up that file outside `app/`, migrate any local values to
`.env` and check for custom code. The new tracked loader replaces the ignored file.
Verify your database backup before upgrading; rolling back code does not roll back data.
The old commit is recorded in `/opt/bots/bot1-store/.rollback_commit`.

Logs are in journald (`journalctl -u vpnbot-bot1-store -f`); journald handles rotation.
Backups are created by `bot1-store-backup.timer` every 3 hours (00:00, 03:00, …) and rotated
to keep 14 days. Each archive contains a consistent SQLite snapshot (`sqlite3 .backup`)
and a copy of `.env` (all permission `600`). Copy them off-server with:

```bash
# from your local machine (lists available archives)
ssh deploy@<SERVER_IP> "sudo ls -lh /opt/bots/bot1-store/backups"
# download one archive
ssh deploy@<SERVER_IP> "sudo cat /opt/bots/bot1-store/backups/bot1-store-YYYYMMDD-HHMMSS.tar.gz" > bot1-store-backup.tar.gz
```

**A copy in Telegram.** Make a second bot with BotFather, press Start in it, then set
`BACKUP_BOT_TOKEN` and `BACKUP_CHAT_ID` (your numeric ID) in `.env`. Every backup then also
sends the database as `<bot>-<date>.db.gz`. `.env` is never sent, so keep your own copy of it.
The file holds customer data: don't forward it. If sending fails, the server copy is still kept and
`journalctl -u bot1-store-backup` shows why. To restore one, stop the service, then:

```bash
gunzip bot1-store-YYYYMMDD-HHMMSS.db.gz
sudo install -m 640 -o bot1-store -g bot1-store bot1-store-YYYYMMDD-HHMMSS.db /opt/bots/bot1-store/data/vpnbot.db
```

Restore example (stop service first):

```bash
sudo systemctl stop vpnbot-bot1-store.service
sudo install -d -m 750 -o bot1-store -g bot1-store /tmp/restore-bot1
sudo tar -xzf /opt/bots/bot1-store/backups/<archive>.tar.gz -C /tmp/restore-bot1
sudo install -m 600 -o bot1-store -g bot1-store /tmp/restore-bot1/.env /opt/bots/bot1-store/.env
sudo install -m 640 -o bot1-store -g bot1-store /tmp/restore-bot1/vpnbot.db /opt/bots/bot1-store/data/vpnbot.db
sudo rm -rf /tmp/restore-bot1
sudo systemctl start vpnbot-bot1-store.service
```

## 4. Adding bot #2 later (isolated)

The helper is on the server at `/opt/bots/deploy/add-bot.sh` (also in the repo at
`deploy/add-bot.sh`). It creates a separate system user, directory, venv, `.env` (600),
SQLite data dir, systemd service, backup timer, and control command, and enables the
service without starting it. It refuses duplicate names and an already-used
`WEBAPP_PORT`. It assumes a Python/requirements.txt bot following this project layout.

```bash
sudo /opt/bots/deploy/add-bot.sh bot2 8082 [optional-git-repo-url]
sudo nano /opt/bots/bot2/.env   # put bot #2's OWN BOT_TOKEN, PANEL_*, admin creds, etc.
sudo systemctl start vpnbot-bot2.service
sudo bot2-ctl health
```

Never reuse bot #1's `BOT_TOKEN`, database, `.env`, panel credentials, directory, port
or system user for bot #2. If bot #2 is not Python, follow the same layout/units
manually. Each bot's loopback port stays localhost-only; use another SSH tunnel
(`ssh -N -L 8082:127.0.0.1:8082 deploy@<SERVER_IP>`) or a separate reverse-proxy
server block.

## 5. BotFather / manual settings

- Create/keep a separate bot token per bot in @BotFather.
- The bot uses long polling, so no webhook or inbound port is required.
- When a domain + HTTPS is ready later: set the Mini App/Menu Button URL in @BotFather
  (or rely on the bot's `set_chat_menu_button` using `WEBAPP_URL`), open 80/443, and
  configure the reverse proxy to `127.0.0.1:8081`.

## 6. Security notes

- Never commit `.env`, credentials or databases. Do not put secret values in `config.py`.
- `.env` is owned by the bot's system user with mode `600`; backup archives are `600`
  inside a `700` directory.
- SSH is key-only; root key login remains enabled as `prohibit-password` for recovery.
- UFW is not enabled until the server owner approves the planned rules (only 22/tcp
  for now; no public panel port without a domain + reverse proxy).

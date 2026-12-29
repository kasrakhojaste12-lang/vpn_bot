<div align="center">

<img src="docs/images/banner.webp" alt="VPN Sales Bot: the Telegram Mini App on three phones, showing the service list, one service on a globe, and the plans" width="100%">

### Sell VPN plans in Telegram and run the shop from a web panel

![Python 3.11+](https://img.shields.io/badge/Python-3.11+-3776ab?style=flat-square&logo=python&logoColor=white)
![aiogram 3](https://img.shields.io/badge/aiogram-3-2aabee?style=flat-square&logo=telegram&logoColor=white)
![SQLite](https://img.shields.io/badge/SQLite-one_file-0f80cc?style=flat-square&logo=sqlite&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-ready-2496ed?style=flat-square&logo=docker&logoColor=white)
![Panel: PasarGuard](https://img.shields.io/badge/panel-PasarGuard-1f589f?style=flat-square)

[Mini App](#-the-mini-app) · [Admin panel](#-the-admin-panel) · [Features](#-features) · [Quick start](#-quick-start) · [Go live](#-go-live) · [Docs](#-docs)

</div>

---

This is a complete VPN shop in one Python program: a Telegram bot, a Mini App for customers and a web panel for the owner. It takes the order, creates the account in [PasarGuard](https://github.com/PasarGuard/panel), sends the link with a QR code, and reminds the customer before the service runs out.

<div dir="rtl">

**به فارسی:** یک فروشگاه کامل VPN در تلگرام. مشتری پلن را انتخاب می‌کند، از کیف پول می‌پردازد و لینک اتصال را می‌گیرد. مدیر هم منو، متن‌ها، پلن‌ها و سفارش‌ها را از پنل وب مدیریت می‌کند.

</div>

## 📱 The Mini App

| Choose what to extend | See daily usage | Get a VPN app | Your account |
|:---:|:---:|:---:|:---:|
| <img src="docs/images/app-target.webp" alt="Checkout asking which service the purchase should be added to" width="200"> | <img src="docs/images/app-usage.webp" alt="Usage of the last seven days and the service settings" width="200"> | <img src="docs/images/app-apps.webp" alt="VPN apps with download and import buttons" width="200"> | <img src="docs/images/app-account.webp" alt="Account page with photo, ID and totals" width="200"> |

- **Every service has its own page:** data and days left, a 7-day chart, servers, QR code, renewal and a name of your choice.
- **A leaked link can be replaced.** The old one stops working and the remaining data stays.
- **Nine VPN apps** for Android, iPhone, Windows, macOS and Linux, with direct downloads and one-tap import.
- **Made for phones:** full screen in Telegram, Persian and right-to-left, usable on a 320px screen.

## 🛠 The admin panel

<img src="docs/images/admin-overview.webp" alt="Dashboard with wallet total, users, sales, recent transactions and items that need attention" width="100%">

| Build the bot's menu, with a live Telegram preview | Follow every order and its history |
|:---:|:---:|
| <img src="docs/images/admin-menu.webp" alt="Menu editor next to a clickable Telegram preview" width="420"> | <img src="docs/images/admin-orders.webp" alt="Orders with their payment and delivery status" width="420"> |

Buttons, texts, plans, prices, discounts and the PasarGuard connection are all edited here. Changes reach the bot right away, without a restart.

## ✨ Features

| Feature | What it does |
|---|---|
| ⚡ **Instant delivery** | Wallet purchases are created and sent automatically. You can also approve orders by hand. |
| 📦 **Any kind of plan** | By volume, unlimited, or a custom amount with a price per gigabyte. |
| 💳 **Wallet** | Customers top up by card and send the receipt. You approve it in Telegram or in the panel. |
| 🎁 **Free trial** | One per person, with the volume, hours and device limit you set. |
| 🏷 **Discount codes** | Percentages with an end date, a usage limit and a choice of plans. |
| 🔔 **Reminders** | Sent when data runs low, when the end date is near, and when a service ends. |
| 📣 **Broadcasts** | To everyone, or only to customers with a service, without one, or close to the end. |
| 👥 **Invites** | Customers share a link and earn a reward you choose. |
| 🔒 **Channel membership** | Ask people to join your channel before they use the bot. |

## 💰 How a payment works

The customer's money is held first and taken only after the service is delivered.

```mermaid
flowchart LR
  plan([Customer picks a plan]) --> enough{Enough in<br>the wallet?}
  enough -- no --> topup[Top up and<br>send a receipt] --> check[Admin approves it] --> enough
  enough -- yes --> hold[Amount is held]
  hold --> make[Service is created<br>in PasarGuard]
  make -- delivered --> paid([Amount is taken,<br>link and QR are sent])
  make -- failed --> back[Hold is released,<br>bot tries again later]
  make -- unclear --> wait[Hold stays until<br>the result is known]
```

Pressing a button twice or losing the connection can't charge anyone twice. Every change to a wallet is written to a ledger you can read in the panel.

## 🚀 Quick start

You need a bot token from [BotFather](https://t.me/BotFather), your numeric Telegram ID, and a PasarGuard panel with an API key.

```bash
git clone https://github.com/kasrakhojaste12-lang/vpn_bot.git
cd vpn_bot
cp .env.example .env      # then fill it in
docker compose up -d --build
```

<details>
<summary><b>Without Docker</b></summary>

```bash
python -m venv .venv
source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python main.py
```

</details>

The settings to fill in first:

| Setting | What it is |
|---|---|
| `BOT_TOKEN` | The token BotFather gave you |
| `ADMIN_IDS` | Telegram IDs of the admins, separated by commas |
| `CARD_NUMBER`, `CARD_HOLDER_NAME` | The card customers pay to |
| `SUPPORT_USERNAME` | Where customers ask for help |
| `PANEL_URL`, `PANEL_API_KEY` | Your PasarGuard address and key |

If your panel has more than one user group, set `PANEL_GROUP_IDS` too.

Then open <http://127.0.0.1:8080/admin/> and create the admin account. In its **PasarGuard** tab, press **تست اتصال** (test connection).

## 🌐 Go live

On an Ubuntu server, one script gives each bot its own user, service and a backup every 3 hours:

```bash
sudo ./deploy/add-bot.sh myshop 8081          # then fill in /opt/bots/myshop/.env
sudo systemctl enable --now vpnbot-myshop
```

The Mini App needs an `https://` address. **No domain? This script sets one up for free,** with a certificate that renews itself, and leaves ports 80 and 443 alone:

```bash
sudo ./deploy/mini-app-https.sh myshop <server-ip>
```

Put the address it prints in `WEBAPP_URL` and restart the bot. The admin panel is not opened to the internet; you reach it through an SSH tunnel.

To also get each backup in Telegram, make a second bot, press Start in it, and set `BACKUP_BOT_TOKEN` and `BACKUP_CHAT_ID`.

| Day to day | What it does |
|---|---|
| `sudo myshop-ctl status` | Show if it is running |
| `sudo myshop-ctl logs -f` | Watch the log |
| `sudo myshop-ctl backup` | Back up now |
| `sudo myshop-ctl update` | Back up, get the newest version, restart |
| `sudo myshop-ctl rollback` | Return to the version before the last update |

## 🧪 Tests

The tests use a temporary database and a fake PasarGuard panel, so they never touch real customers.

```bash
python -m unittest discover -s tests -t .
node tests/miniapp_checkout.js
```

## 📚 Docs

- **[Technical reference](docs/REFERENCE.md):** every feature, setting, API call and limit
- **[Deployment guide](README_DEPLOY.md):** servers, backups, updates and more than one bot

<details>
<summary><b>Where things are in the code</b></summary>

| Path | What it does |
|---|---|
| `main.py` | Starts the bot, the web server and the background jobs |
| `handlers/`, `menu_service.py` | Bot conversations and the editable menu |
| `services.py`, `provisioning.py` | Orders, delivery and retries |
| `pasarguard.py` | Talks to the PasarGuard panel |
| `database.py` | Tables, wallet and ledger |
| `webapp.py`, `webapp/` | The Mini App and its API |
| `admin_panel/` | The web panel |
| `deploy/` | Server scripts |

</details>

## ⚠️ Good to know

- The bot, Mini App and panel are in Persian, and prices are in toman.
- PasarGuard is the only VPN panel it works with.
- Run one copy per bot. It keeps its data in a single SQLite file.
- The free address relies on [sslip.io](https://sslip.io). If that is blocked for your customers, use your own domain.
- Full screen needs Telegram 8.0 or newer.

## 🙏 Credits

Fonts: [Vazirmatn](https://github.com/rastikerdar/vazirmatn), Estedad and Questrial (OFL). The Telegram Mini App script belongs to Telegram. VPN app names and logos belong to their own projects.

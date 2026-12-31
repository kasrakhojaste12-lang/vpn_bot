# Technical reference

Every feature, setting, API call and limit in detail. For a short introduction, start with the
[README](../README.md).

Telegram bot that sells VPN (v2ray) configs, extended with a fully working,
mobile-friendly **web admin panel** in Persian (RTL), a **database-driven menu**, and
**automatic config provisioning through the PasarGuard panel API** after an order is
approved.

The bot stack is unchanged: Python 3.12, `aiogram` v3, `aiosqlite`, and `aiohttp`
(the same `aiohttp` server that already powered the Telegram Mini App now also serves
the admin panel at `/admin`). `qrcode` (with Pillow) is now listed in `requirements.txt`
to generate the QR code image sent to customers with their subscription link.

---

## Features

### Dynamic bot menu — the whole tree, at every level (no restart needed)
- **All** buttons and sub-buttons — at any depth — are stored in the `menu_items` table
  (self-referencing `parent_id`) and loaded from SQLite on every interaction, so panel
  changes take effect **immediately** without restarting the bot.
- Existing hardcoded menu items **and their sub-buttons** are migrated automatically on
  first start (or on upgrading an existing v1 database) — the bot behaves exactly as
  before until you change something.
- From the panel you can, for **any** button at **any** level: view its children, add a
  sub-button, edit label, change color/style, edit its response message, change its
  action type, reorder (drag & drop or ↑/↓), enable/disable, delete with confirmation
  (cascade, with child count), and move it to another parent. Unlimited nesting depth.
- Every submenu automatically gets a **Back** button to its parent (or to the main menu);
  back navigation works at every level.
- Action types (selectable in the editor):
  | Type | Behaviour |
  |---|---|
  | `text` — نمایش متن پاسخ | Shows `response_text` (supports HTML + placeholders) + Back button |
  | `submenu` — باز کردن زیرمنو | Shows the option's children as buttons + automatic Back button; optional header text |
  | `plan_list` — لیست پلن‌های یک دسته | Shows plan buttons **generated live from the `plans` table** for a category (`unlimited`, `volume`, or `special` = all plans); header text may use `{category_title}` |
  | `custom_volume` — حجم دلخواه | Only allowed under the `volume` plan list; when enabled it renders one extra button («📏 حجم دلخواه» by default) after the regular plans and starts the custom-GB prompt. Label, color, row, order and active state come from this menu item |
  | `builtin` — اکشن داخلی ربات | Runs a fixed bot flow (`menu_my_services`, `menu_renew`, `start_charge`); label/color/position are editable, logic is preserved |
  | `goto` — پرش به منوی دیگر | Shows another menu (submenu/text/plan list) or the main menu (`0`) — used for e.g. the «انصراف» button |
  | `url` / `webapp` | Opens an external link / Telegram Mini App |
  | `confirm_purchase` — تأیید خرید | The «✅ تایید و پرداخت از کیف پول» button shown in the enough-balance state; starts the real purchase flow; label/color/order editable, only allowed inside the purchase-confirm container |
  | `discount_code` — کد تخفیف | The «🏷 کد تخفیف» button in both confirmation states; `label` is the apply label and `response_text` is the alternate label shown after a code is applied (remove code); label/color/order/active editable |
  | `wallet_topup` — شارژ کیف پول | The «💳 شارژ کیف پول» button shown **only in the shortage state** (replaces confirm/pay); starts the existing top-up flow while keeping the pending purchase; label/color/order/active editable |
  | `purchase_confirm` — صفحه تأیید خرید | **System container** (not a button itself): its `response_text` is the plan-summary text (`{plan_title}`, `{plan_price}`, `{balance}`) and its children are the buttons shown after a plan is selected. Default children order: confirm, wallet top-up, discount code, cancel → normal screen renders confirm/discount/cancel; shortage screen renders top-up/discount/cancel |
- **Interactive live Telegram preview**: click buttons in the phone mock-up to navigate
  through submenus, plan lists and the purchase-confirm screen exactly like Telegram;
  a breadcrumb (e.g. `منوی اصلی › 🛒 خرید سرویس › حجمی`) and Back buttons work inside the
  preview too. Draft edits (unsaved label/colour/text) appear live in the preview.
  On the purchase-confirm screen a two-button toggle switches between **موجودی کافی**
  (confirm/discount/cancel) and **کمبود موجودی** (top-up/discount/cancel), rendering from
  the same `menu_items` rows and `purchase_shortage_text` as the real bot.
- **Button colors / styles** — see [Button colors](#button-colors) below.

### Automatic PasarGuard provisioning (after payment approval)
- Once you approve a purchase order (the «⚡ تایید و ساخت کانفیگ (پنل)» button in the
  admin Telegram message, the «تایید و ساخت کانفیگ» button in the web panel's
  **سفارش‌ها** tab, or the bot callback `approve_buy:<order_id>`), the bot talks to the
  **PasarGuard** panel API and:
  1. creates a panel user named `<base>_<counter>` (`base` = sanitized Telegram username,
     or `tg<telegram_id>` fallback; `counter` starts at 1 and is checked in both DB and
     panel) with `data_limit` = plan volume in bytes, `expire` = now + plan duration,
     selected group/inbounds, or extends the customer's existing active panel user (see
     the extension rule below); old-format usernames are never renamed;
  2. fetches the subscription URL and (best-effort) the raw config links from the panel;
  3. sends the customer a Telegram message with the subscription link, a **QR code**
     image (PNG generated with `qrcode`), volume, expiry and short usage instructions;
  4. stores the Telegram user ↔ order ↔ panel username mapping in the bot DB
     (`provisioned_services`, unique per transaction);
  5. shows success/failure in the web panel, notifies the admins, and on failure sends
     the customer a «config is being prepared» message and marks the order for retry.
- **Order states**: `awaiting_delivery` (waiting for approval) → `approved` (atomic
  processing lock) → `provisioned` (created and delivered) or `failed` (retryable).
  The legacy manual-delivery status `delivered` and the manual «📤 ارسال کانفیگ دستی»
  flow are still supported.
- **Reliability / idempotency**: approval uses an atomic `UPDATE ... WHERE status = ...`
  claim and `provisioned_services.transaction_id` is UNIQUE; the panel username is
  deterministic and existence is checked before CREATE (HTTP 409 is also handled), so a
  double click / double approval never creates two panel users. A background loop retries
  failed orders with exponential backoff (up to `PANEL_MAX_AUTO_ATTEMPTS`), and an admin
  can trigger an immediate one-click manual retry from the Telegram message or the web
  panel (manual retries are unlimited).
- **«سرویس‌های من»** reads live data from the panel (remaining/total volume, status,
  expiry, subscription link) and falls back to saved data when the panel is unreachable.
- **Editable texts** (tab «متن‌ها»): `config_delivery_text` (delivery caption with
  `{plan_title}`, `{volume}`, `{expiry}`, `{subscription_link}`, `{config_links}`,
  `{order_id}`, `{panel_username}`, `{first_name}`), `provisioning_pending_text`,
  `my_services_item_text`, `my_services_panel_unavailable_text`.
- Detailed setup, the extension rule and API notes: see [section 4](#4-pasarguard-panel-integration).

### New-user admin notification
- On a user's **first** `/start` (atomic `register_new_user`, so concurrent `/start`
  updates cannot create/notify twice), the bot sends every Telegram ID in `ADMIN_IDS` a
  notification containing the clickable name (`tg://user?id=...`), Telegram ID, username,
  full name, join time (converted to local time) and total user count.
- The message is the editable bot text `admin_new_user_notify_text`
  (vars `{user_mention}`, `{telegram_id}`, `{username}`, `{full_name}`, `{join_time}`,
  `{user_count}`). The on/off toggle and a text editor live in the new panel tab
  **تنظیمات** (`GET/PUT /admin/api/settings`, default enabled, stored in `app_settings`
  key `notify_admin_new_user`, CSRF-protected). Edits apply immediately.
- Each admin send is wrapped separately so a blocked admin (or any Telegram error) is
  only logged and never breaks the user's `/start` flow.

### Dark theme for the web admin panel
- The panel supports **three theme modes**: **light**, **dark**, and **auto** (default;
  follows the operating system's `prefers-color-scheme`).
- A **theme toggle** (sun, moon or monitor) is available in the panel header and on the login
  page. Clicking cycles `auto → light → dark → auto`; the choice is saved in
  `localStorage` (`vpn_admin_theme`) and persists across pages, reloads, logout and
  future sessions.
- `admin_panel/static/theme.js` is loaded in `<head>` **before** the stylesheet and runs
  before the first paint, so the correct theme is applied without a white flash (and the
  CSP remains `script-src 'self'`).
- Theme colors and spacing live in `admin_panel/static/tokens.css`; `base.css` and
  `admin.css` style all 11 views. On phones the right sidebar becomes a drawer.
  Select a review queue row to see matching orders, or use Ctrl/⌘ + K to search users.
  The dashboard uses the existing overview and transactions APIs. It does not store sample data.

### Mandatory channel membership («عضویت اجباری در کانال»)
- When enabled from the admin panel, non-admin users must join **all** configured
  channels before using any bot feature. On `/start`, a non-member receives **one single
  message only**: a short combined welcome + join notice
  (`membership_welcome_join_text`) with one URL button per channel
  (default `📢 عضویت در کانال`) and a `✅ عضو شدم` callback button. No main menu,
  date/time/channel/support block or menu buttons are sent yet.
- Pressing `✅ عضو شدم` calls Telegram `getChatMember`; statuses `member`,
  `administrator`, and `creator` are accepted. If the user is not a member, the bot shows
  the not-joined alert, keeps only the join message/buttons and does **not** open the
  menu. Once verified, the join message is edited to the success message and then the
  normal welcome message + main menu (the same one members get on `/start`) is sent.
  Already-verified members and admins get the normal welcome + main menu directly on
  `/start`. The first `/start` still records referral parameters (`/start ref_<id>`),
  invite counts and the admin new-user notification even when the user is not yet a
  member; these are not repeated or lost through the join flow.
- Until verified, **every** message/command/button/callback (`/buy`, `/services`,
  `/wallet`, `/support`, `/cancel`, menu buttons, purchase/trial/wallet callbacks and
  Mini App API calls) is blocked by a global outer middleware and returns the short
  blocked text plus the join prompt again. Admins in `ADMIN_IDS` are never blocked;
  `/start` and the `✅ عضو شدم` callback bypass the gate; broadcast/system notifications
  are outbound and unaffected.
- Membership results are cached in memory per user for **60 seconds**
  (optional config attribute `MEMBERSHIP_CACHE_TTL_SECONDS`, default 60) to avoid calling Telegram
  on every tap; `✅ عضو شدم` and `/start` always force a fresh check. If a user leaves the
  channel, they are blocked again after the cache expires.
- **Error safety**: if `getChatMember` fails (bot not channel admin, wrong ID, missing
  rights, Telegram 429/API error), the error is logged, admins are notified once per
  30 minutes, and the configurable **«اجازه دادن به کاربران هنگام خطای بررسی عضویت»**
  toggle (default **on**) controls whether users stay allowed (shop never goes down) or
  are blocked. Telegram 429 (`TelegramRetryAfter`) is retried up to 3 attempts with
  capped wait time before falling back.
- All user-facing texts and button labels are editable in **متن‌ها**:
  `membership_welcome_join_text` (combined `/start` welcome + join text, supports
  `{name}` / `{first_name}`), `membership_join_notice_text`, `membership_btn_join`,
  `membership_btn_check`, `membership_not_joined_text`, `membership_success_text`,
  `membership_blocked_text`. Defaults match the exact requested Persian texts.
- Admin panel → **تنظیمات** → **«عضویت اجباری در کانال»**:
  - enable/disable switch (default off until configured; enabling requires at least one
    valid channel),
  - channel list (channel numeric ID or `@username`, join/invite URL, optional button
    label; multiple channels supported; duplicates/invalid IDs/URLs rejected),
  - **«🧪 تست وضعیت ربات در کانال»** button (`POST /admin/api/membership/test`) reporting
    for each channel whether the bot is admin, can read members, member count and clear
    error text (wrong channel ID, bot not admin, not a member, etc.),
  - verified-user counter (`GET/PUT /admin/api/settings` → `membership`).
- Database migration: safe idempotent columns `users.membership_verified` and
  `users.membership_verified_at` are added with `_ensure_column` on startup; existing
  rows are preserved.

### Payment approval / rejection notifications
- **Top-up (charge) approval** — via the Telegram admin flow, Mini App admin or the web panel
  — credits the wallet atomically and sends the customer the editable
  `charge_approved_text` with `{amount}` and `{new_balance}` plus a single inline button
  (editable `btn_charge_approved_buy`, default «🛒 خرید») whose callback opens the purchase
  flow directly (`dm:<menu_buy id>` or `menu_buy` fallback). If the user has an active
  pending purchase created from a shortage screen, the customer instead receives editable
  `charge_approved_pending_text` (`{balance}`, `{plan_title}`, `{shortage}`, …) with
  editable `btn_continue_purchase` (default «🛒 ادامه فرآیند خرید»), which re-validates the
  stored discount code and re-opens the same plan's confirmation or updated shortage screen.
- **Direct purchase payment**: the existing provisioning/config-delivery messages
  (`provisioning_pending_text`, `config_delivery_text` + QR) are kept as the only messages;
  no extra “payment approved” message is sent, avoiding duplicates.
- **Rejection with optional reason**: in the Telegram admin flow clicking «❌ رد» asks for an
  optional reason (typed text or «⏭ رد بدون دلیل», editable label `btn_charge_reject_skip`);
  Mini App and the web panel accept an optional `reason` too. Rejections are stored on
  `transactions.reject_reason` and the customer receives editable `charge_rejected_text`
  (`{reason}`, `{reason_text}`, `{tx_id}`). All user sends catch blocked/deactivated errors
  and only log them; the financial/status change still succeeds.
- **Web admin panel**: pending charge transactions in **سفارش‌ها** now have
  «✅ تایید شارژ» (amount modal), «❌ رد فیش» (reason modal) and «📷 مشاهده فیش» buttons,
  backed by CSRF-protected `POST /admin/api/orders/{id}/approve-charge`,
  `POST /admin/api/orders/{id}/reject-charge` and authenticated
  `GET /admin/api/orders/{id}/receipt`.

### Auto-approve mode («حالت تایید خودکار»)
- **Default is OFF.** Toggle it from either:
  - the Telegram bot admin panel (`/admin` → button label `🔴 حالت تایید خودکار: خاموش` /
    `🟢 حالت تایید خودکار: روشن`, one tap toggles; persisted in `app_settings`), or
  - the web panel **تنظیمات** → card **«حالت تایید خودکار سفارش‌ها»**.
- Safety options (editable in the web panel, stored in `app_settings`, CSRF-protected
  `PUT /admin/api/settings` under `auto_approve`):
  - **Scope**: `wallet` (default — only wallet-paid orders), `wallet_receipt` (wallet +
    card-to-card/receipt), or `all`. The UI warns explicitly that choosing
    `wallet_receipt`/`all` auto-approves receipt payments **without human verification**.
  - **Max amount** (تومان, `0` = unlimited): orders above the cap stay waiting for manual
    admin approval.
  - **Daily auto-approval limit per user** (`0` = unlimited, max 1000): checked atomically
    inside the approval claim in the user's local day.
- When ON and eligible, a new purchase goes through the exact same provisioning/hold/delivery
  pipeline as pressing **«⚡ تایید و ساخت کانفیگ (پنل)»** — no admin click is needed. The
  hold is captured only after successful delivery; on panel/API failure the order becomes
  `failed`. A confirmed pre-write failure releases the hold; an applied or unknown panel
  change keeps the hold until resolved. The customer gets the editable
  «config is being prepared» message, and admins get an informational failure notification
  with retry + refund buttons. The background retry loop/manual retry then work as before.
- **Admin notification**: for every auto-approved order admins receive an informational
  message (no action buttons) with user, plan, amount, transaction id, result
  success/failure and panel username (`admin_auto_approved_success_text` /
  `admin_auto_approved_failed_text`).
- **Audit**: every auto-approval is recorded in `order_history` (`event='auto_approved'`,
  `actor_type='auto'`, `detail='auto'`, timestamp in `transactions.auto_approved_at` /
  `approval_mode='auto'` / `approved_by='auto'`). The web orders table shows a
  `🤖 خودکار (auto)` badge and the order history line; `/admin/api/transactions` and
  `/admin/api/users/{id}` include `auto_approved` + `history`.
- **Idempotency / races**: `db.claim_purchase_for_approval` uses `BEGIN IMMEDIATE` and an
  atomic `UPDATE ... WHERE status='awaiting_delivery' AND refunded_at IS NULL`, so auto
  approval, an admin button tap, a double tap and the retry loop can never approve or
  provision the same order twice. Admin-only checks are enforced server-side (`IsAdmin`
  filters on all admin callbacks, explicit admin check in the toggle, authenticated
  admin session + CSRF on web routes), not just by hiding buttons.
- Editable texts: `admin_new_purchase_text`, `admin_provisioning_success_text`,
  `admin_provisioning_failed_text`, `admin_auto_approve_status_text`,
  `admin_auto_approved_success_text`, `admin_auto_approved_failed_text`,
  `admin_order_approved_text`, `btn_admin_auto_approve_on`,
  `btn_admin_auto_approve_off` (all in the **متن‌ها** tab).

### Instant wallet delivery («ارسال فوری کانفیگ برای خرید از کیف پول»)
- **Default is ON.** Wallet-paid purchases (bot, Mini App and renewals/add-volume) are
  provisioned immediately through the exact same pipeline as
  **«⚡ تایید و ساخت کانفیگ (پنل)»** — PasarGuard user created/extended with the plan
  volume/duration, subscription link + QR delivered to the customer — with no second admin
  approval.
- **Settings**: web panel **تنظیمات** → card «ارسال فوری کانفیگ برای خرید از کیف پول»
  (`PUT /admin/api/settings` under `instant_delivery`):
  - `enabled` (default `true`; turning it OFF returns every wallet purchase to the old
    admin-approval flow),
  - `max_amount` (تومان, empty/`0` = unlimited): orders above the cap use the old flow.
  Separate from «حالت تایید خودکار سفارش‌ها»; they do not conflict (instant runs first for
  wallet orders, auto-approve skips orders that already have an approval mode, and
  receipt-paid orders never take the instant path).
- **Money safety**: the wallet amount is held atomically at order creation and captured
  only after successful delivery (`finalize_order_payment`). A confirmed pre-write failure
  releases the hold; an applied or unknown panel change keeps it. The customer receives the
  editable pending text, and admins get the failure notification with the retry button.
  Retries/auto-retry charge exactly once.
- **Race safety**: confirmation screens and renew buttons carry a per-screen idempotency
  token (Mini App sends `idempotency_key` too); `transactions.idempotency_key` has a
  partial unique index per user. Double taps / retries return the existing order instead of
  creating a second service, and concurrent purchases can never overdraw the wallet.
- **Notifications**: customer gets `purchase_instant_success_text` /
  `purchase_instant_pending_text` (or `renew_instant_*`). Admins receive an informational
  message with user, plan, amount, optional discount line, order id, remaining wallet
  balance and result — **no action buttons** on success
  (`admin_instant_delivery_success_text`); failure uses
  `admin_instant_delivery_failed_text` with the usual retry (+ refund) buttons.
- **Audit**: `approval_mode='instant'`, `approved_by='instant_wallet'`, order history
  event `instant_approved` (`actor_type='system'`, `detail='instant_wallet'`). The web
  orders table shows a `⚡ ارسال فوری (کیف پول)` badge; `/admin/api/transactions` and
  `/admin/api/users/{id}` include `instant_delivery` + `history`.
- **Receipt-based payments** (top-up receipts and legacy/direct receipt-paid purchase
  orders) are unchanged: top-up approval keeps the existing admin receipt flow, and
  receipt-paid purchase orders remain in the old approval path (manual admin approval or
  auto-approve when its scope includes receipts).
- Refunds of delivered orders are refused. If the hold was already released, cancelling
  does not add money to the wallet. See the reconciliation rules below for panel changes.

### «عدم ارسال و بازگشت وجه به کیف پول» (refund) button
- Every new-purchase admin notification now has a third inline button
  **«↩️ عدم ارسال و بازگشت وجه به کیف پول»** (`RefundPurchaseCallback`, editable label
  `btn_refund_action`) below «تایید و ساخت کانفیگ» and «ارسال کانفیگ دستی». Failed-order
  notifications also have it alongside «تلاش مجدد». The same action is available in the
  web orders table for pending/failed orders and in the wallet tab refund candidates
  (pending/failed orders only; delivered/provisioned/in-progress orders are refused).
- **Confirmation step**: clicking it edits the admin message to an «آیا مطمئن هستید؟»
  confirmation with three choices: confirm, confirm with an optional reason
  (`📝 تایید با ذکر دلیل`, then the admin types the reason), or cancel (restores the
  original notification and buttons).
- On confirm (atomic `db.refund_order_to_wallet` inside `BEGIN IMMEDIATE`):
  - order becomes `cancelled`, `payment_state='refunded'`, `refunded_at`/`refunded_by`/
    `refund_reason`/`refund_amount` recorded; no config is created or sent;
  - **held wallet order**: active hold is released and a `wallet_ledger` row of type
    `refund` linked to the order records the final paid amount (discounted amount), with
    available balance restored — the balance was never debited, so the wallet balance
    stays at its pre-purchase value and `available` returns to full;
  - **legacy-charged / receipt-paid order**: the final paid amount (including any
    discount) is actually credited to the user's wallet and logged in `wallet_ledger` as
    `refund` linked to the order;
  - **failed order whose hold was already released**: order is cancelled and a zero-amount
    refund ledger row is recorded (nothing was ever debited);
  - any `reserved`/`used` discount redemption for the order is set to `released`, so the
    code usage is freed;
  - `order_history` gets `event='refunded'` with actor/action/credited/reason, and the
    customer receives the editable `purchase_refunded_text`
    (`{first_name}`, `{amount}`, `{new_balance}`, `{tx_id}`, `{reason}`, `{reason_text}`)
    with new balance and a buy-again button (`btn_refund_buy_again`, opens the purchase
    flow); blocked users are marked without failing the refund;
  - stored admin notifications for the order are edited to the final text
    `admin_refund_done_text` with **buttons removed** (and the current callback message is
    edited too); races/double-taps show a clear error and remove the confirmation buttons.
- **Panel user cleanup choice**: if the order had already created its own PasarGuard user
  (`provisioned_services.action='create'` and the username is owned by this order in
  `panel_username_reservations` or is legacy `tg<uid>_<txid>`, with no other active order
  sharing it), the refund must verify that the account is disabled or absent before
  returning funds.
  If cleanup cannot be verified, the order stays `refund_pending`; retry the refund
  when the panel is reachable. The bot refuses to disable shared accounts or refund an
  applied extension as if it were an unused order.
- **Exactly once / concurrency**: the status/refund checks and ledger/balance updates are
  one SQLite `BEGIN IMMEDIATE` transaction; two admins/two taps cannot double-refund;
  delivered/provisioned or in-progress (`approved`) orders are refused with a clear error.
- **Web panel**: `POST /admin/api/orders/{id}/refund` (auth + CSRF) accepts optional
  `reason` (max 300 chars) and uses the same service; orders tab shows refund reason/by/
  amount and the refund modal asks for an optional reason. Editable texts:
  `admin_refund_confirm_text`, `admin_refund_reason_prompt_text`,
  `admin_refund_done_text`, `purchase_refunded_text`, `btn_refund_action`,
  `btn_refund_confirm`, `btn_refund_reason`, `btn_refund_cancel`, `btn_refund_buy_again`.

### Low-volume / near-expiry / service-ended notifications (background job)
- A background loop (`service_notifications.notification_loop`, started in `main.py` every
  `SERVICE_NOTIFY_INTERVAL_MINUTES`, default **5** so the 5-hour trial ended message arrives
  promptly) checks every provisioned paid service **and every active trial service**
  (current or legacy usernames recorded in the `trials` table). Users are fetched **in pages** with
  `GET /api/users?offset=&limit=` (batch size and inter-batch delay configurable,
  rate-limited), falling back to rate-limited per-user `GET /api/user/{username}` only if
  that endpoint is unavailable. Message sends are also sequentially rate-limited
  (`SERVICE_NOTIFY_SEND_DELAY_SECONDS`).
- Notifications (each **once per service/threshold**, flags stored in `service_notifications`):
  - **Paid services only**: remaining volume ≤ 20% (`service_notify_low_volume_text`) and
    stronger ≤ 5% (`service_notify_critical_volume_text`); remaining time ≤ 3 days
    (`service_notify_expiry_text`) and stronger ≤ 1 day (`service_notify_critical_expiry_text`).
    Each includes service/plan name, remaining volume, expiry date and inline buttons
    «♻️ تمدید / خرید حجم» (`menu_renew`) and «📦 سرویس‌های من» (`menu_my_services`), with
    editable labels `btn_service_notify_renew` / `btn_service_notify_my_services`.
  - **Service ended (paid + trial)**: sent once when the service expires (panel status
    `expired` or `expire` time passed) **or** its data volume is fully used (used ≥ limit or
    panel status `limited`). Stored in `service_notifications.ended_sent`; old DBs get the
    column via migration and rows that already received the old expired/exhausted alerts are
    backfilled as sent. The message contains the real panel username via `{username}`
    (e.g. `kasra_test_2` / legacy `tg5186195433_test`), keeps the editable texts
    `service_notify_ended_trial_text` (default wording with «سرویس‌ تست») and
    `service_notify_ended_paid_text` (paid wording without mentioning a test service), and a
    single inline button «تمدید سرویس» (editable `btn_service_notify_ended_renew`) whose
    callback encodes kind + service id (`endrev:<paid|trial>:<id>`) and is verified
    server-side against the pressing user:
    - **paid**: starts the renew flow for that specific service (same `plan_key`, wallet
      hold/order flow as repeat purchase);
    - **trial**: opens the normal purchase flow (buy categories / plan list).
    The default paid text is:
    ```text
    با سلام خدمت شما کاربر گرامی 👋

    سرویس شما با نام کاربری {username} به پایان رسیده است. امیدواریم تجربه‌ی خوبی از آسودگی و سرعت سرویستون داشته باشین.🌹

    در صورتی که از سرویس خودتون راضی بودین، می‌تونید با تمدید سرویس، از داشتن اینترنت آزاد با نهایت کیفیت لذت ببرید🔥

    🛍 برای تمدید سرویس با کیفیت می‌تونید از دکمه زیر استفاده نمایید:
    ```
    The default trial text is the exact wording requested (mentions «سرویس‌ تست» and
    «برای تهیه سرویس با کیفیت...»); both are editable separately in **متن‌ها**.
- No spam / race protection: before sending an ended message the job re-fetches that service
  with `GET /api/user/{username}`; if it was just renewed/extended it skips the message and
  resets its flags. Deleted panel users, manually `disabled`/`on_hold` services, banned or
  `bot_blocked` users are skipped. If PasarGuard is unavailable/auth fails, the cycle stops
  and retries later without sending anything; Telegram blocked errors mark
  `users.bot_blocked` and never crash the job.
- Flags reset on renewal/volume addition (provisioning success deletes the state row, and the
  checker also detects increased `data_limit`/`expire` and clears recovered thresholds), so a
  later ending triggers a new ended message. The checker also clears `ended_sent` once the
  service is active again. Trial services are intentionally excluded from low-volume /
  near-expiry pre-warnings (5-hour trials would otherwise get a near-expiry warning
  immediately); they only receive the ended notification.
- Panel **تنظیمات** (via `GET/PUT /admin/api/settings`) exposes overall/volume/expiry/ended
  toggles and all four thresholds with validation (critical ≤ normal); the old
  `expired_enabled` key is still accepted as an alias for `ended_enabled`. All message texts
  and button labels are editable in **متن‌ها** (keys listed in Settings). The old
  `service_notify_expired_text` / `service_notify_exhausted_text` keys are kept for
  compatibility but are no longer sent.
- Robustness: panel outage/auth/config errors stop the cycle with a warning (no crash);
  deleted panel users are skipped; banned/`bot_blocked` users are skipped; Telegram blocked
  errors mark `users.bot_blocked` and never stop the run. Logs report checked/sent/errors/deleted.

### Free trial «دریافت تست» (Trial)
- A dynamic main-menu item «🎁 دریافت تست» (`action_type=builtin`, `action_key=get_trial`)
  is seeded and migrated into existing databases if absent. It is managed like every other
  menu item in the **منو و دکمه‌ها** tab (label/colour/order/new-row/active; disabling the
  item hides it from `/start`). The admin can also disable the trial feature itself or
  change its limits in **تنظیمات** — no code changes needed.
- On press, the bot atomically claims a trial slot in the new `trials` table
  (`BEGIN IMMEDIATE`; one row per `telegram_id`), so double taps / simultaneous requests
  cannot create two panel users. A second press shows a clear «قبلاً تست رایگان خود را
  دریافت کرده‌اید» message with the provision date. Failed attempts can be retried; a
  delivery failure after panel creation re-sends the stored link/QR on the next press
  without creating or modifying the panel user again.
- Panel user: username `<base>_test_<counter>` (`base` = sanitized Telegram username or
  `tg<telegram_id>` fallback, same normalization/reserved-name rules as paid services),
  data limit from settings (default **1 GB**),
  expire set to **unix seconds** `now + duration` (default **5 hours**), status `active`,
  default group(s), and `hwid_limit` from settings (default **2**, `0` = not sent).
- **PasarGuard API limitation (verified against official `app/models/user.py` and docs):**
  PasarGuard has **no per-user simultaneous-connections / IP-limit field**. The closest
  supported field is `hwid_limit` (HWID/device-binding limit), so the bot sends
  `hwid_limit=<connection limit>` as the connection/device cap; real enforcement requires
  HWID support to be enabled in your PasarGuard panel version/settings. If the panel
  response omits `hwid_limit`, the bot logs a warning but still delivers the trial. The
  custom connection-limit label in messages is editable via `{connection_limit}`.
- Delivery uses the **same shared function** as paid configs (`provisioning.deliver_config_message`):
  QR PNG + text with the subscription link wrapped in `<code>...</code>` for one-tap copy,
  plus raw config links and the editable `trial_delivery_text` with `{volume}`,
  `{duration_hours}`, `{expiry}`, `{connection_limit}`, `{panel_username}`,
  `{subscription_link}`, `{config_links}`. If the text fits the Telegram caption limit
  (≤1000 visible chars, under 1024), it is sent as the photo caption; otherwise the QR photo
  is sent first and the full text with the link follows as a separate message (with long
  config-link lists capped and long messages safely truncated without losing the link).
  The link is always resolved to a full URL (absolute `subscription_url`, protocol-relative,
  scheme-less configured domain such as `sub.example.com/sub/token`, or `/sub/token` combined
  with `PANEL_URL`), and both QR and text use the same URL. Active trials also appear in
  «سرویس‌های من». Trial texts (`trial_*`) are editable in **متن‌ها**; blocked users are
  caught and marked `bot_blocked` without crashing.
- **Expiry / cleanup choice**: expired trial users are left to PasarGuard's native `expire`
  handling (the panel expires/limits them at the set time); we do not delete users
  automatically, preserving history. The panel settings also list all trial users with
  Telegram ID, name/username, panel username, status/delivery, volume, duration, device
  limit, expiry and dates (`GET /admin/api/trials`, CSRF/auth-protected settings API).
- Settings API (`GET/PUT /admin/api/settings` → `trial`): `enabled`, `data_gb`
  (0.01–1000), `duration_hours` (1–720), `connection_limit` (0–100); validated server-side.

### Broadcast messages (admin only)
- **Web panel** tab **پیام همگانی**: write text (choose HTML / MarkdownV2 / plain), optionally
  upload one photo (JPEG/PNG/WEBP, max 5 MB; uploaded to Telegram once and stored as its
  `file_id`), pick an audience, see a **preview with the recipient count**, confirm, and
  watch live progress plus the final report (sent / failed / blocked) and full history.
- **Telegram bot** (admin only): hidden `/broadcast` command (not listed in the public
  `set_my_commands` menu, so regular users never see it) and the existing
  «📢 ارسال پیام همگانی» button inside `/admin`. Flow: choose audience → send text/photo →
  preview with recipient count → confirm/cancel. All prompts, button labels and the final
  report text are editable in the «متن‌ها» tab (`broadcast_*` keys).
- **Access control**: `/broadcast`, `admin_broadcast`, and all broadcast callbacks live in
  the admin router behind `IsAdmin()` (`from_user.id in ADMIN_IDS`, enforced server-side);
  non-admin commands/callbacks are ignored. Panel endpoints require admin session + CSRF.
- **Audiences** (users marked `bot_blocked` or `is_banned` are always excluded):
  `all` all users · `active` provisioned service with no expiry or `expire_at > now` ·
  `no_service` users with no `status='provisioned'` service record · `expiring` provisioned
  service expiring within `BROADCAST_EXPIRY_SOON_DAYS` (default 3) or already expired.
- **Background queue worker** (`broadcast.py`): FIFO `asyncio.Queue` + single worker shared
  by bot and panel; rate-limited to `BROADCAST_MESSAGES_PER_SECOND` (default **20 msg/s**,
  clamped 1–25). Handles Telegram `429` by retrying the same recipient while respecting
  `retry_after` (up to 3 times), retries transient network errors, marks users who blocked
  the bot / deactivated their account (`TelegramForbiddenError`, “chat not found”, “user is
  deactivated”) in `users.bot_blocked` and skips them in all future broadcasts (the flag is
  cleared when the user next interacts via `/start` or a bot command). Per-recipient errors
  never crash the bot or stop the broadcast; progress is saved to the `broadcasts` table and
  the admin who started it gets a final report in Telegram.

### Purchase confirmation, shortage and pending purchase
- **Normal confirmation screen** (after picking a plan) shows the plan/price/balance summary
  and the default buttons «✅ تایید و پرداخت از کیف پول»، «🏷 کد تخفیف»، «🔙 انصراف» — the
  old «شارژ کیف پول» button and the old “charge your wallet first” sentence are removed
  from this state (the legacy `builtin/start_charge` child is migrated into the editable
  `wallet_topup` menu item, hidden in the enough-balance state).
- **Confirm/pay** checks the wallet against the **final price** (after discount). Enough
  balance → the existing atomic instant/manual purchase flow runs with all idempotency and
  charge-only-after-delivery rules. Not enough → **no order is created and nothing is
  charged**; the same message is edited into the editable `purchase_shortage_text`
  (`{plan_title}`, `{price}`, `{balance}`, `{shortage}`; amounts formatted with thousands
  separator + «تومان») and the confirm button is replaced by «💳 شارژ کیف پول» while the
  discount and cancel buttons remain.
- **Pending purchase** is stored in the `pending_purchases` table (one per user: plan,
  discount code, shortage, unique message token, expiry). It survives browsing the bot,
  and is cleared by purchase success, «انصراف», `/cancel`, choosing another plan, renewal,
  or expiry after `PENDING_PURCHASE_TTL_HOURS` (default **24h**, configurable in `.env`).
- **Top-up from shortage** starts the existing charge flow with the shortage amount
  suggested via editable `charge_pending_suggestion_text` (`{suggested_amount}`,
  `{plan_title}`); the user may still pay another amount. If the wallet is still short
  after approval and «ادامه فرآیند خرید» is pressed, the updated shortage is shown; a code
  that expired or reached its limit is removed with the normal discount error alert.
- On shortage, the discount reservation is released (no order exists) while the code is
  kept on the pending purchase and re-validated/re-reserved when continuing, so usage
  limits are never consumed by an abandoned shortage purchase.
- New editable texts: `purchase_shortage_text`, `charge_approved_pending_text`,
  `btn_continue_purchase`, `charge_pending_suggestion_text`, `pending_purchase_expired_text`,
  `pending_plan_unavailable_text`; all button labels above are editable `menu_items`.

### Discount codes
- **Web panel** tab **کدهای تخفیف**: full CRUD (create/edit/enable-disable/delete), optional
  auto-generated 8-character code, unique case-insensitive codes, percent 1–100, optional
  total usage limit (empty = unlimited), per-user limit (default 1), optional expiry date
  (stored as unix seconds; entered in local time), optional restriction to specific plans
  (none = all plans), active toggle. Per-code stats: successful uses, active reservations,
  remaining uses, total discount given, and the list of users/transactions that used it.
- **Bot purchase flow**: the plan-confirm screen has a **«🏷 کد تخفیف»** menu item
  (type `discount_code`; label/color/order editable in the menu tab, migrated from
  `btn_apply_discount`/`btn_remove_discount`) and also accepts a typed code directly while
  on that screen. Validation errors are clear, editable Persian texts: missing/invalid, inactive,
  expired, total limit reached, per-user limit exceeded, not valid for the selected plan
  (`discount_error_*` keys). On success the editable `discount_applied_text` shows the
  original price, discount %, discount amount and final price; a **«❌ حذف کد تخفیف»**
  button (the same item's alternate `response_text`, default «❌ حذف کد تخفیف») removes
  the code before paying. The discounted amount is
  charged atomically, stored on the transaction (`amount` = final price,
  `original_amount`, `discount_code`, `discount_amount`) and in `discount_redemptions`, and
  shown in the admin order notification and orders table. Mini App `/api/buy` also accepts
  an optional `discount_code`.
- **Counting policy — reserve at checkout, confirm on payment**: applying a code atomically
  reserves one slot (`discount_redemptions.status='reserved'`) inside a `BEGIN IMMEDIATE`
  SQLite transaction that re-checks active/expiry/plan/total/per-user limits, so concurrent
  requests can never exceed the last slot. Paying converts the reservation to `used` (and
  links the transaction) **in the same atomic transaction as the wallet hold + order
  insert**; `/cancel`, navigating away, «حذف کد تخفیف», insufficient available balance, or
  invalid reservation releases it (`released`). Cancelling/refunding an order also releases
  its linked redemption. Reservations older than 30 minutes are released automatically
  before the next count check.
- **Delivered orders / reports**: discount code and discount amount stay stored on the
  order even if the code is later edited or deleted; deleting a code removes its redemption
  history (orders keep their stored discount fields).

### Custom volume («حجم دلخواه»)
- The volume plan list can include an extra dynamic option (`action_type=custom_volume`,
  seeded as «📏 حجم دلخواه» and editable in the menu tab: label, color, `new_row`, order,
  enable/disable). Pressing it sends the editable prompt (`custom_volume_prompt_text`,
  default includes `{min}` / `{max}`) with an editable cancel button; `/cancel`, any other
  command or navigating to another menu clears the waiting state.
- Input is validated server-side: Persian/Arabic and English digits are normalized, spaces
  are trimmed, only whole positive numbers are accepted (decimals, negatives, zero, text
  and emoji are rejected), and the configured min/max range is enforced. Invalid input
  replies with the editable error text (`custom_volume_invalid_text` /
  `custom_volume_out_of_range_text`) and keeps waiting for a valid number.
- Price is always computed on the server as `volume × price_per_gb` (default **3500
  تومان/GB**). The standard confirmation screen is shown with the editable title format
  (`custom_volume_title_format`, default «📊 سرویس حجمی | {volume} گیگابایت | {duration}»;
  `{duration}` renders 30 days as «1 ماهه»), discount codes (custom volume is a selectable
  plan type in the discount settings) and the normal enough-balance / shortage flows.
- Insufficient balance stores the chosen volume, price-per-GB and calculated price on the
  pending purchase. After top-up approval, «🛒 ادامه فرآیند خرید» recalculates from the
  **current** price per GB/duration; if the price changed meanwhile the editable
  `custom_volume_price_changed_text` is sent and the new final price is shown before
  confirmation. Checkout revalidates volume/settings/price atomically, so callback data or
  client-supplied prices cannot manipulate the amount.
- Orders store immutable snapshots plus explicit `plan_type`, `volume_gb` and
  `price_per_gb` columns (admin orders table shows volume and unit price); later settings
  changes do not rewrite old orders/reports. Provisioning maps the volume to
  `volume_gb × 1024³` bytes and uses the configured duration (default 30 days).
- Renewal follows the normal extension rules for the stored volume using the current
  per-GB price and duration, including from the bot renewal list and Mini App renewal API
  (`/api/quote` + `/api/renew`). The Mini App service list marks custom orders renewable
  when the feature is enabled.
- Admin panel **پلن‌ها** tab has a «حجم دلخواه» card: enable/disable (default ON), min GB
  (10), max GB (500), price per GB (3500), duration days (30), validation, save (applies
  immediately without restart) and a live preview of the prompt and confirmation screen.
  All custom-volume texts are editable in the «متن‌ها» tab.
- The Mini App shop has a «حجم دلخواه» row (shown when the feature is enabled). It sends
  `plan_key: "custom_volume"` and an integer `volume_gb` to `/api/quote` and `/api/buy`;
  the range and the price are always taken from the server settings.

### Plan expiry (validity duration)
- Plans have a **duration in days** field (`duration_days`; empty/0 = no expiry) in the
  create/edit modal and plan cards, and existing plans are migrated safely (kept as
  no-expiry until edited; newly seeded plans default to 30 days).
- Bot plan buttons include the duration from editable texts `plan_duration_label`
  (default `{days} روزه`) / `plan_no_expiry_label` («بدون انقضا»), e.g.
  `۵۰ گیگابایت - 30 روزه - 150٬000 تومان`; the Mini App plan list also shows it.
- On approval, PasarGuard receives `expire` as a **unix timestamp in seconds**
  (`approval time + duration_days × 86400`, verified in the official PasarGuard source and
  API docs; `expire = 0` for no expiry; responses in ISO or unix format are both parsed).
- On repurchase/extension: if the latest provisioned panel user is **active**, the new
  duration is added on top of the remaining expiry; if the service is **expired**, expiry
  starts from now (`max(old_expire, now) + duration`). Volume is handled consistently
  (`old + new`, 0 = unlimited). Other statuses (`disabled`, `on_hold`, `limited`) still
  create a new panel user.
- The delivery message and «سرویس‌های من» show the readable expiry date/time
  (`YYYY-MM-DD HH:MM` or «بدون انقضا»).

### Wallet safety: hold now, charge only on successful delivery
- Buying with wallet balance (normal or discounted) creates the order and an **active hold**
  (`wallet_holds`) inside one `BEGIN IMMEDIATE` transaction. The available balance is
  `wallet_balance − SUM(active holds)`; concurrent purchases re-check this atomically, so
  double spending is impossible and the balance can never go negative.
- The real debit (`wallet_balance -= amount`, hold → `captured`, order `payment_state='charged'`)
  happens atomically only after the config was created/extended in PasarGuard **and**
  delivered (auto or manual delivery). Failure before a panel write releases the hold.
  If the panel change was applied or the outcome is uncertain, funds stay reserved until
  the order is reconciled. A rejected manual send remains pending with its hold.
- Retries (manual or auto-retry) re-acquire a hold only if available balance allows it
  (otherwise they fail cleanly without calling the panel and record the reason); finalizing
  an order is idempotent, so a successful retry is charged exactly once and an already
  charged/legacy order is never charged again. Pre-existing orders are migrated as
  `payment_state='legacy_charged'`.
- Every wallet change (top-up, hold, charge, hold release, refund, manual add/deduct) is
  recorded in `wallet_ledger` with balance/available snapshots and shown in the panel tab
  **کیف پول و بازپرداخت** (filterable by user, with active hold summary). Manual wallet
  deductions from the bot admin flow cannot dip into held amounts.
- **Refunding charged-but-undelivered / pending orders**: the unified service
  `services.refund_order_to_wallet` (`db.refund_order_to_wallet`) backs the Telegram admin
  «↩️ عدم ارسال و بازگشت وجه به کیف پول» button, the panel orders table and the
  **کیف پول و بازپرداخت** tab/refund candidates. It is atomic/idempotent, accepts an
  optional reason, logs `refund` in `wallet_ledger` linked to the order, releases discount
  redemptions, records `order_history`, notifies the customer with new balance and a
  buy-again button, edits admin notifications to remove buttons, and (for a newly created
  per-order panel user) disables that user in PasarGuard. A held-but-unpaid order releases
  its hold (balance unchanged, available restored); charged/receipt-paid orders are
  credited to the wallet. Delivered/provisioned and in-progress orders are protected.
  The legacy CLI `python scripts/refund_orders.py` (dry-run by default; `--refund ID...
  --confirm` to apply) remains available; nothing is auto-refunded.

### Recovery after an interruption

- **Manual delivery:** `delivering` means an admin send is underway. If the process
  stops or Telegram times out, `delivery_uncertain` prevents an automatic resend or
  refund. Verify whether the customer actually got the configuration first. From the
  configured bot directory, use **one** of these mutually exclusive commands:
  - Confirmed delivered: `python scripts/refund_orders.py --manual-delivered ID --confirm`
    settles the payment without sending again.
  - Confirmed not delivered: `python scripts/refund_orders.py --manual-not-delivered ID --confirm`
    returns the order to the delivery queue with the funds still held.
  - If you cannot verify delivery, do not guess. Keep the order under review.
- **Automatic provisioning:** retry a failed delivery to fetch the link again without
  adding traffic. An `uncertain` write is checked against the saved target and previous
  values. If neither matches, compare the account identity, quota, expiration and order
  history against PasarGuard before reconciling. Do not remove holds or change order
  status directly in SQLite. An already-applied extension cannot be cancelled by
  disabling a shared account.
- **Admin prompts:** after switching between pending admin requests, reply to the latest
  prompt explicitly or use `/cancel`. Payment buttons from cancelled or restarted
  Telegram sessions expire. Renewals require confirming the price before purchase.

### Slash commands (registered from code)
The Telegram "/" command menu is registered on every startup with
`bot.set_my_commands(...)` (descriptions are read from the editable `bot_texts` keys
`bot_command_<name>_description`, so changing a description in the admin panel takes
effect after the next bot restart):

| Command | Persian description | Behaviour |
|---|---|---|
| `/start` | شروع | Welcome message + main menu (also clears any unfinished FSM step) |
| `/buy` | خرید | Opens the same view as the «🛒 خرید سرویس» main-menu button (live dynamic menu) |
| `/services` | سرویس های من | Opens the same «سرویس‌های من» view as the menu button; `/servics` is kept as a legacy alias |
| `/wallet` | کیف پول | Shows the wallet balance and wallet options (top-up button), same as the «کیف پول» menu button |
| `/support` | پشتیبانی | Opens the same support view as the main-menu «پشتیبانی» option (live editable text) |
| `/cancel` | لغو عملیات در حال انجام | Clears the user's FSM state/data, replies with an editable confirmation and shows the main menu; when nothing is in progress replies «عملیات فعالی برای لغو وجود ندارد». Never deletes or modifies submitted orders/payments |

All command handlers live in `handlers/common_handlers.py`, are registered **before**
the FSM handlers (so a command interrupts a waiting step such as «waiting for receipt
photo» instead of being treated as text/photo input), work in private chats, and
automatically create the user record for first-time users. `/buy`, `/wallet`,
`/services` and `/support` call the same shared view builders as the menu buttons
(`render_legacy_menu_view`, `build_my_services_message`, `render_support_view`), so
admin-panel changes to menus/texts/plans apply identically to both.

### Fonts
- The Persian admin UI uses **Estedad** (variable WOFF2, 100–900), with Vazirmatn
  as a fallback. Both are served locally with `font-display: swap`. See
  `admin_panel/static/fonts/Estedad-OFL.txt`, `fonts/OFL.txt` and `admin_panel/static/THIRD-PARTY.txt`
  for font, icon and component sources. The panel still needs no npm build or CDN.

### Bot texts
Welcome message, `/help`, purchase/renew/wallet/charge/referral messages, error and
banned-user messages and button labels are stored in `bot_texts` and editable from the
panel with `{placeholders}` such as `{first_name}`, `{date}`, `{time}`, `{channel}`,
`{support}`, `{balance}`, `{plan_title}`, `{tx_id}`, ….
Slash-command texts are editable there too: `cancel_done_text`, `cancel_none_text`, and
`bot_command_{start,buy,services,wallet,support,cancel}_description` (command menu
descriptions are applied on next bot startup via `set_my_commands`).

### Basic bot management (based on existing data only)
- **Users**: list/search/paginate, user details + transaction history, ban/unban.
- **Orders / transactions**: list/filter by type and status, paginated.
- **Plans**: create/edit/delete plans (the bot and Mini App read plans from the DB live).
  The plan buttons inside the «خرید سرویس» categories are **generated automatically** from
  this table; the menu editor's `plan_list` option links directly to the «پلن‌ها» tab.

### Security
- Login page with username + password; passwords hashed with **PBKDF2-HMAC-SHA256**
  (600,000 iterations, random salt).
- Random session tokens stored **hashed (SHA-256)** in SQLite; `HttpOnly`, `SameSite=Strict`
  cookie scoped to `/admin`, `Secure` automatically behind HTTPS (`X-Forwarded-Proto`).
- **CSRF protection**: session-bound token (`X-CSRF-Token` header) on every mutating request
  (double-submit cookie for login/setup) + same-origin check.
- Login rate limiting (8 failed attempts / 10 minutes / IP).
- Strict input validation & sanitization on every API endpoint, parameterized SQL,
  strict CSP (`script-src 'self'`), `X-Frame-Options: DENY`, `nosniff`, `no-referrer`.
- No secrets in code: everything comes from `.env` (git-ignored). Local `.env` is loaded
  by a tiny built-in loader in `config.py`.
- Every `/admin/api/*` route requires a valid session (except status/login/setup/logout).

---

## 1. Install & configure

Requirements: Python 3.11+ (3.12 recommended), SQLite with JSON functions (built in since SQLite 3.38), pip. Works on Linux/macOS/Windows.

Upgrading from an ignored `config.py`? Back it up outside the checkout and move
local values into `.env` **before** pulling. The generic `config.py` loader is now
part of the source tree. No copy of a Python template is needed for a fresh install.

```bash
cd vpn_bot
python -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements.txt

cp .env.example .env                 # Windows: copy .env.example .env
```

Edit `.env`:

| Variable | Description |
|---|---|
| `BOT_TOKEN` | Bot token from @BotFather (required, no default in code) |
| `ADMIN_IDS` | Comma-separated numeric Telegram IDs of bot admins |
| `DB_NAME` | SQLite path, default `vpnbot.db` |
| `CARD_NUMBER`, `CARD_HOLDER_NAME` | Payment card shown to users |
| `SUPPORT_USERNAME`, `CHANNEL_LINK`, `TUTORIAL_LINK` | Support/channel/tutorial links |
| `REFERRAL_BONUS_COUNT`, `REFERRAL_BONUS_DESCRIPTION` | Referral reward settings |
| `WEBAPP_URL` | Optional HTTPS URL of the Telegram Mini App (proxied to this server) |
| `WEBAPP_HOST`, `WEBAPP_PORT` | Bind address/port of the aiohttp server, default `127.0.0.1:8080` |
| `ADMIN_PANEL_ENABLED` | `1` (default) serves the panel at `/admin` |
| `ADMIN_PANEL_USERNAME` | Admin panel username (optional, synced on startup) |
| `ADMIN_PANEL_PASSWORD` | Plain password alternative — hashed on startup |
| `ADMIN_PANEL_PASSWORD_HASH` | Recommended: pre-computed hash (see below) |
| `ADMIN_SETUP_TOKEN` | Optional token required by the first-run setup form |
| `ADMIN_SESSION_HOURS` | Session lifetime, default `12` |
| `ADMIN_COOKIE_SECURE` | `auto` (default), `1`, or `0` |
| `USE_NATIVE_BUTTON_STYLE` | `1` (default) = native Telegram `style` when supported |
| `PANEL_URL` | PasarGuard panel base URL, e.g. `https://panel.example.com` (no trailing slash) |
| `PANEL_API_KEY` | PasarGuard API key (`pg_key_...`, created in the panel's API Keys section) — sent via `X-Api-Key` |
| `PANEL_USERNAME`, `PANEL_PASSWORD` | Alternative auth: panel admin username/password; the bot obtains a Bearer token from `POST /api/admin/token` and refreshes it automatically |
| `PANEL_AUTH_MODE` | `auto` (default: API key if set, otherwise username/password), `api_key`, or `password` |
| `PANEL_GROUP_IDS` | Comma-separated default group IDs for new users (the group determines inbounds). Leave empty to auto-pick when the panel has exactly one enabled group |
| `PANEL_TIMEOUT_SECONDS` | HTTP timeout for panel API calls, default `15` |
| `PANEL_HTTP_BACKOFF_SECONDS` | Backoff base for HTTP retries inside the panel client on network errors/5xx, default `0.5` |
| `PANEL_RETRY_INTERVAL_SECONDS` | Interval of the background auto-retry loop, default `60` (`0` disables it) |
| `PANEL_RETRY_BASE_SECONDS` | Backoff base for auto-retry of failed orders (`base × 2^(attempts-1)`, capped at 1 hour), default `60` |
| `PANEL_MAX_AUTO_ATTEMPTS` | Max automatic attempts per failed order, default `8` (manual retries are unlimited) |
| `PENDING_PURCHASE_TTL_HOURS` | Lifetime of a pending purchase created after an insufficient-balance screen, default `24` hours (minimum `1`) |
| `BROADCAST_MESSAGES_PER_SECOND` | Broadcast send rate limit in messages/second, default `20` (clamped to 1–25) |
| `BROADCAST_EXPIRY_SOON_DAYS` | Window in days for the «expired / near-expiry» broadcast audience, default `3` |
| `SERVICE_NOTIFY_INTERVAL_MINUTES` | Service notification check interval in minutes (paid + trial ended messages), default `5` (`0` disables the background job) |
| `SERVICE_NOTIFY_BATCH_SIZE` | Panel user page size for `GET /api/users`, default `100` |
| `SERVICE_NOTIFY_BATCH_DELAY_SECONDS` | Delay between panel pages, default `0.2` |
| `SERVICE_NOTIFY_SEND_DELAY_SECONDS` | Delay between notification sends, default `0.05` |

> All `PANEL_*` values can also be overridden at runtime from the web panel's
> **پنل PasarGuard** tab (stored in the `panel_settings` table; values saved there take
> precedence over `.env`, and «بازنشانی به .env» removes the overrides). Keeping the
> credentials in `.env` is recommended; if you enter them in the web panel they are
> stored as plain text in the SQLite database, so protect the DB file (e.g. `chmod 600`).

### Admin credentials (choose one)

1. **Environment variables (recommended for servers).** Put in `.env`:
   ```env
   ADMIN_PANEL_USERNAME=admin
   ADMIN_PANEL_PASSWORD_HASH=pbkdf2_sha256$600000$...
   ```
   Generate the hash without revealing the password in `.env`:
   ```bash
   python -m admin_panel.manage hash "your-strong-password"
   ```
   (`ADMIN_PANEL_PASSWORD=...` also works; it is hashed and stored in SQLite on startup.
   Changing the env value later updates the admin password on next start.)

2. **CLI:** `python -m admin_panel.manage set-admin admin "your-strong-password"`

3. **First-run setup form.** If no admin account exists (DB + env), opening `/admin/`
   shows a setup page where you create the first admin (username 3–32 chars, password ≥ 8).
   If you plan to expose the panel publicly before setup, set `ADMIN_SETUP_TOKEN` and enter
   it in the form — or just set env credentials first.

> The `.env` file is in `.gitignore`. Keep it `chmod 600` on servers.

---

## 2. Run

```bash
python main.py
```

This starts:
- the Telegram bot (polling), and
- the aiohttp web server on `WEBAPP_HOST:WEBAPP_PORT` (default `127.0.0.1:8080`) serving
  the admin panel at **`/admin/`** (and the Mini App at `/` when `WEBAPP_URL` is set).

On first start, `init_db()` creates the new tables and seeds the default menu/texts/plans
into the existing database **without touching existing users or transactions**.

### Access the panel locally
- Same machine: <http://127.0.0.1:8080/admin/>
- From your laptop via SSH tunnel (server keeps port 8080 bound to loopback):
  ```bash
  ssh -L 8080:127.0.0.1:8080 user@your-server
  # then open http://127.0.0.1:8080/admin/
  ```

### Run with Docker
```bash
cp .env.example .env   # edit it
docker compose up -d --build
docker compose logs -f
```
`docker-compose.yml` passes `.env` into the container (`env_file`), keeps the DB in
`./data/vpnbot.db`, and publishes the web server only on `127.0.0.1:8080` of the host.

---

## 3. Using the admin panel

Tabs (Persian RTL UI):

| Tab | What it does |
|---|---|
| **داشبورد** | Bot stats: users, purchases, charges, wallet sum, pending items, failed provisioning count |
| **منو و دکمه‌ها** | Menu tree + editor + live Telegram preview |
| **متن‌ها** | All static bot texts, grouped with key, description and used variables (incl. provisioning texts) |
| **کاربران** | Search/paginate users, details, transactions, ban/unban |
| **سفارش‌ها** | Transactions/orders with type & status filters; provisioning status, linked panel username, last error, attempts; order history/audit with `🤖 خودکار (auto)` and `⚡ ارسال فوری از کیف پول` badges; «⚡ تایید و ساخت کانفیگ», «🔁 تلاش مجدد» and «↩️ عدم ارسال و بازگشت وجه به کیف پول» (confirmation + optional reason modal) actions |
| **پلن‌ها** | Create/edit/delete plans, including duration in days (`duration_days`) used for panel expiry; 0/empty = no expiry |
| **کدهای تخفیف** | Discount code CRUD (code/percent/total limit/per-user limit/expiry/plan restrictions/active), enable-disable toggle, per-code stats and users/usage modal |
| **پیام همگانی** | Compose broadcast (HTML/MarkdownV2/plain, optional photo upload), audience selector, preview with recipient count, confirmation step, live progress, final report (sent/failed/blocked) and history |
| **کیف پول و بازپرداخت** | Refund candidates (charged-but-undelivered orders) with confirmation + wallet ledger (`wallet_ledger`) filterable by user, with balance/held/available summary |
| **تنظیمات** | New-user admin notification toggle + editable text; **ارسال فوری کانفیگ برای خرید از کیف پول** toggle + optional max amount (blank = unlimited); **حالت تایید خودکار سفارش‌ها** toggle, scope (`wallet`/`wallet_receipt`/`all` with warning), max amount, daily per-user limit; **عضویت اجباری در کانال** switch, channel list (ID/@username + join URL + optional label), allow-on-error fallback, test bot-in-channel status, verified-user count; service low-volume/near-expiry/ended notification toggles, thresholds and message key list; free-trial toggle, data amount, duration, connection/device limit, HWID note and trial-users list with dates |
| **پنل PasarGuard** | Panel URL/credentials/group settings, fetch groups from panel, «تست اتصال», reset overrides to `.env` |

### Full menu tree — how the bot builds sub-buttons

Before this version the bot produced sub-buttons in three different hardcoded ways. All
of them are now rows in `menu_items` (exact same labels, colours, ordering and texts):

| Main button | Sub-buttons the bot showed | How it is stored after migration |
|---|---|---|
| 🛒 خرید سرویس | «نامگذاری»، «حجمی»، «پیشنهاد ویژه» (categories) → plan list per category | `submenu` + 3 × `plan_list` children (`unlimited` / `volume` / `special`) |
| (after selecting a plan) | «✅ تایید و پرداخت از کیف پول»، «🏷 کد تخفیف»، «🔙 انصراف» (and «💳 شارژ کیف پول» only when balance is short) | system container `🧾 صفحه تأیید خرید` (`purchase_confirm`) → `confirm_purchase` + `wallet_topup` + `discount_code` + `goto` (back to 🛒 خرید سرویس) |
| 📦 سرویس‌های من | none (bot flow) | `builtin` → `menu_my_services` |
| ♻️ تمدید سرویس | none (bot flow) | `builtin` → `menu_renew` |
| 💰 کیف پول + شارژ | «💳 شارژ کیف پول» | `submenu` → `builtin` child `start_charge` |
| 🎓 آموزش اتصال | none (text response) | `text` (response text) |
| 🆘 پشتیبانی | none (text response) | `text` (response text) |
| 🎁 دعوت دوستان (بونوس) | none (text response with `{invite_link}`, `{invite_count}`, `{remaining}`) | `text` |
| 🛍 باز کردن فروشگاه (Mini App) | — (hidden unless `WEBAPP_URL` is set) | `webapp` |
| 🎁 دریافت تست | none (trial provisioning flow) | `builtin` → `get_trial` |

After selecting a category, the **plan buttons** (`title - price`) are still generated from
the `plans` table (`plan_list` option) so sales always reflect live prices. They are
managed in the **پلن‌ها** tab — the `plan_list` editor has a «رفتن به تب پلن‌ها» button and
each `plan_list` row in the tree has a 📦 shortcut button. The category's own button
(label, colour, position, header text) is edited in the menu tree.

The plan-summary (purchase-confirm) screen: edit its **text** (with `{plan_title}`,
`{plan_price}`, `{balance}`) and its **buttons** (confirm/pay, wallet top-up for the
shortage state, discount code — whose alternate label lives in the «متن پاسخ» field —
cancel `goto`, and any extra buttons you add) by opening the system node
`🧾 صفحه تأیید خرید` in the tree. Order/color/active state apply to both states; the bot
hides the pay button in shortage and hides the top-up button in the normal state.
Protections that keep sales working:
- the system container cannot be created from scratch, converted, or deleted;
- the last active `confirm_purchase` button cannot be disabled, converted or deleted;
- `discount_code`, `wallet_topup` and `confirm_purchase` can only be created/kept inside
  `purchase_confirm`; all three, plus the cancel `goto`, support reorder/move and
  enable/disable;
- a submenu containing the system container cannot be deleted until the container is moved;
- the purchase handler still falls back to the standard confirm/cancel keyboard if the
  container is missing or misconfigured.

Legacy callbacks (`menu_buy`, `service_cat:<category>`, `menu_wallet`, `menu_invite`)
from old chat messages resolve to the migrated items via the `legacy_key` column and
render the same dynamic views. The old v1 text keys (`buy_categories_text`,
`buy_category_header`, `category_*`, `plan_summary_text`, `wallet_balance_text`,
`invite_text`, `btn_charge_wallet`) are migrated into the corresponding menu option
`response_text` values and removed from `bot_texts`; user customisations are preserved.

### Managing menu options
- **Tree view**: the menu tab shows the full hierarchy (root → submenus → plan
  categories → purchase-confirm container → confirm/top-up/discount/cancel). Rows are expandable
  implicitly (children are always shown indented) and clickable to edit. The editor has a
  breadcrumb (`منوی اصلی › … › current item`) with clickable parents.
- **Add root option**: «＋ افزودن گزینه».
- **Add sub-button**: the **＋** button on any `submenu` or `purchase_confirm` row opens
  the editor with the parent pre-selected; fill label/type/response/colour and save.
  Any submenu row itself can become a parent — nesting depth is unlimited.
- **Edit**: click a row; change label, colour, action type, action-specific fields,
  response text, URL, parent, “شروع در سطر جدید”, active flag; «ذخیره تغییرات».
- **Move to another parent**: change «منوی والد» in the editor (self/descendant parents
  and non-parent-capable types are rejected; the item is appended to the new parent).
- **Reorder**: drag & drop a row onto a sibling (drop indicator above/below), or use
  **↑ / ↓**. Works inside any submenu and inside the purchase-confirm container.
- **Delete**: ✕ button → confirmation dialog (cascade delete; the dialog shows how many
  children will be removed). The system container is not deletable.
- **Enable/disable**: uncheck «فعال» — the option disappears from the bot (and from the
  preview) immediately; re-enable to restore.
- **Preview**: interactive — click buttons in the phone to move between menus, plan
  lists and the purchase-confirm screen; Back buttons in the preview follow the same
  effective-back rules as the bot (inside the system container, Back returns to the
  container's parent). A path/breadcrumb above the phone shows the current position.
- Only `text` response is required for `text` items; `plan_list`, `submenu` and
  `purchase_confirm` header texts are optional (defaults are used when empty).
  For `discount_code`, `response_text` is the optional alternate label used once a code
  has been applied (empty falls back to «❌ حذف کد تخفیف»).

Texts support Telegram HTML (`<b>`, `<code>`, <i>…) and placeholders. Unknown placeholders
are left untouched. The bot reads menu and texts from SQLite on every click/message, so
changes appear in Telegram immediately without restarting.

### Button colors

What the project supports, checked against the installed library:

- The bot uses **aiogram 3.30.0**, whose `InlineKeyboardButton` has the Bot API 9.4
  **`style`** field (`primary`, `success`, `danger`). When this field exists and
  `USE_NATIVE_BUTTON_STYLE=1`, the panel sends **native Telegram button styles**
  (blue / green / red) for those three colors. Other Bot API versions do not allow
  arbitrary colors.
- Because Telegram only has those three native styles (and older clients / older aiogram
  versions ignore the field), the panel **also offers emoji color indicators**
  (🟢 🔴 🔵 🟡 ⚪): «ایموجی» colors are added as a prefix to the button label.
- If the installed aiogram lacks the `style` field or `USE_NATIVE_BUTTON_STYLE=0`, the
  native colors automatically fall back to the matching emoji prefix
  (primary→🔵, success→🟢, danger→🔴). This is decided at runtime by
  `menu_service.native_style_supported()`.
- The panel shows a note explaining which mode is active, and the live preview mirrors
  exactly what is sent to Telegram.

So: **native `style` when available, emoji indicators as the working universal
alternative** — both selectable from the color picker.

### Notes on texts
- The response text of «آموزش اتصال» and «پشتیبانی» is edited in the **menu** tab
  (it's the option's response text), not in the texts tab. The same applies to the
  «خرید سرویس» / category / purchase-confirm / wallet / invite texts.
- Legacy callbacks from old chat messages (`menu_buy`, `service_cat:<cat>`,
  `menu_wallet`, `menu_invite`) resolve to the current dynamic items and show the same
  editable views. Old `menu_tutorial` / `menu_support` / `back_to_main` buttons keep
  working with their default texts.
- New `/help` command answers with the editable `help_text`.

---

## 3.5 Mandatory channel membership — setup steps

1. **Create/choose the channel** and make the **bot an administrator**:
   - Open the channel → **Manage Channel → Administrators → Add Admin** → search your
     bot username (e.g. `@YourBot`) → add it and save.
   - Admin status is required for `getChatMember` to work. The bot does not need posting
     rights; to verify reading members, grant the admin rights requested by Telegram
     (or at minimum keep it as an administrator). If the bot is not an admin, the panel
     «تست» button reports it and, while the failure is active, the fallback setting
     (default: allow users) keeps the shop available.
2. **Get the channel ID**:
   - Public channel: you can use its username directly, e.g. `@my_channel`, and the join
     URL `https://t.me/my_channel`.
   - Private channel or numeric ID: use the numeric ID starting with `-100...` (e.g.
     `-1001234567890`) as the channel ID and the invite link
     (`https://t.me/+...`) as the join URL. Ways to find the numeric ID: add a temporary
     channel-ID helper bot such as `@getidsbot` / `@RawDataBot` to the channel, forward a
     channel post to `@userinfobot`, or use Telegram Web/Desktop inspection tools. Remove
     the helper bot afterwards.
3. **Configure in the panel**: open `/admin/` → **تنظیمات** →
   **«عضویت اجباری در کانال»**:
   - enter the channel ID / `@username` and the join/invite URL (one row per channel;
     «＋ افزودن کانال» adds more; all channels are required for the user),
   - keep **«اجازه دادن به کاربران هنگام خطای بررسی عضویت»** enabled (recommended) so a
     Telegram/API error never locks out customers by accident,
   - click **«🧪 تست وضعیت ربات در کانال»** and confirm the result says the bot is admin
     and can read members,
   - enable **«فعال بودن عضویت اجباری»**, click **«ذخیره تنظیمات عضویت اجباری»**.
4. **Optional**: edit the notice/blocked/success/not-joined texts and the two button
   labels in **متن‌ها** (keys listed above). Changes apply without restarting the bot.
5. **Verify in Telegram**: send `/start` as a non-admin non-member → exactly one
   combined welcome + join message with the join buttons (no main menu yet); try `/buy`
   or an old menu button → blocked message + join prompt; click `✅ عضو شدم` before
   joining → not-joined alert, no menu; join the channel and click `✅ عضو شدم` → success
   message, then the normal welcome + main menu; `/start` again → normal menu directly;
   features now work. Admins are always allowed. Leaving the channel blocks the user
   again after at most the 60-second cache.

## 4. PasarGuard panel integration

### 4.1 Setup
1. In the PasarGuard panel create an **API key** (API Keys section; format `pg_key_...`)
   with access to users and groups — or prepare an admin username/password.
2. Either put the settings in `.env`:
   ```env
   PANEL_URL=https://panel.example.com
   PANEL_API_KEY=pg_key_xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx
   PANEL_AUTH_MODE=api_key        # auto | api_key | password
   PANEL_GROUP_IDS=1              # group(s) whose inbound_tags are assigned to new users
   ```
   or open the web panel tab **پنل PasarGuard**, enter the URL and key (or
   username/password), press «دریافتن گروه‌ها از پنل», tick the desired group(s),
   «ذخیره تنظیمات», then «تست اتصال». Values saved in the web panel override `.env`
   (`panel_settings` table); «بازنشانی به .env» removes the overrides.
3. The panel must have at least one **group** — in PasarGuard a user must belong to a
   group and the group determines the allowed inbounds. If `PANEL_GROUP_IDS` is empty
   and the panel has exactly one enabled group it is picked automatically; with several
   groups provisioning stops with a clear error until you select one.
4. Plans now have **مدت اعتبار (روز)** (`duration_days`): seeded plans use 30 days;
   empty/0 means no expiry (`expire = 0` in the panel). For volume plans
   `data_limit = volume_gb × 1024³` bytes; unlimited plans (`volume_gb` is null) get
   `data_limit = 0` (unlimited traffic in PasarGuard).
5. No secrets are hardcoded: credentials come from `.env` (or the panel override). The
   supplied API key belongs in `PANEL_API_KEY`; passwords/tokens are never logged.

Quick connection check from the CLI (after setting `.env`):
```bash
python -c "import asyncio, provisioning; print(asyncio.run(provisioning.test_panel_connection()))"
```

### 4.2 Approval flow and order states
```
purchase from wallet → order created + amount held (wallet_balance unchanged) → awaiting_delivery
      │ admin approves: Telegram «⚡ تایید و ساخت کانفیگ (پنل)»
      │                  web panel سفارش‌ها → «تایید و ساخت کانفیگ»
      │                  callback approve_buy:<order_id>
      ▼
  approved  (atomic claim/lock: UPDATE transactions SET status='approved'
             WHERE id=? AND status='awaiting_delivery')
      │ panel ok + delivered → finalize: hold captured, wallet charged, status=provisioned
      │ failure → hold released only if no panel change was applied or is in doubt
      ▼                                      ▼
  provisioned                           failed ── auto retry loop / manual «🔁 تلاش مجدد»
                                                │ re-acquires hold (or fails if balance insufficient)
                                                └──────────────► approved → ...
```
- **Panel user** for a new order: `<base>_<counter>` (`base` = sanitized Telegram username
  lowercased to `a-z0-9_`, truncated base-only to fit 128 chars, `tg<telegram_id>` fallback
  when missing/short/reserved; `counter` 1..9999 checked in DB reservations and panel).
  `data_limit` = plan volume in bytes, `expire` = approval time +
  `duration_days × 86400`, `group_ids` = configured groups, `status = active`,
  `data_limit_reset_strategy = no_reset`, short `note` with order/user id.
- **Delivery** (shared with trials via `deliver_config_message`): the bot resolves
  `subscription_url` to a full URL (absolute, protocol-relative, scheme-less domain, or
  relative path combined with `PANEL_URL`) and tries `GET <subscription_url>/raw` for
  individual config links (best-effort; empty if unsupported). It generates a QR PNG
  (`qrcode`) and sends the customer a photo whose caption is the editable
  `config_delivery_text` with the subscription link inside `<code>...</code>` (plan, volume,
  expiry, usage guide). If the rendered message exceeds 1000 visible chars (or Telegram
  rejects the caption), a short caption «QR» is sent with the photo and the full text
  follows in a separate message. For best results configure PasarGuard's subscription
  `url_prefix` with a full `https://...` URL.
- **Database mapping**: `provisioned_services` (one row per transaction, UNIQUE
  `transaction_id`) stores user id, order id, panel username, action (`create`/`extend`),
  `applied` flag, volume/expiry, subscription URL, raw links, attempts and last error.
- **Idempotency**: the atomic status claim means two simultaneous approvals only let one
  through. A matching username alone does not establish ownership. Recovery checks the
  panel account identity, saved limits and order note for a creation attempt. `applied=1`
  makes a retry skip the mutation and only redo delivery.
- **Failure handling**: the order moves to `failed`, the customer gets
  `provisioning_pending_text` («config is being prepared») once, the admins get a
  failure message with a «🔁 تلاش مجدد ساخت کانفیگ» button, retry time is recorded
  (`base × 2^(attempts-1)`, capped at 1 hour) and the background loop retries up to
  `PANEL_MAX_AUTO_ATTEMPTS` times. A stale `approved` lock older than 180 s is recovered
  to `failed` by the loop. Manual retry from the web panel or Telegram has no attempt
  cap. The original manual delivery («📤 ارسال کانفیگ دستی») remains available.

### 4.3 Extension rule (existing active/expired service + new purchase)
A new purchase uses the customer's latest settled service, ordered by when the panel
change was applied, not when the order was placed. Explicit renewals instead target the
selected account. A manually delivered order with no panel account gets a new account.
Panel changes for one customer run serially. The bot checks the live panel status:
- If the panel user exists and its status is **`active` or `expired`**, the new purchase is
  applied to the **same panel user** (action `extend`) instead of creating a new one:
  - `data_limit = old data_limit + new plan volume` — if either value is `0`
    (unlimited), the result is `0` (unlimited).
  - `expire`: if the old expiry is `0` (never expires) it stays `0`; if the plan has no
    duration, a future expiry stays unchanged but an already expired service gets a new
    account with no expiry; otherwise
    `expire = max(old_expire, now) + duration_days × 86400` — for an **active** service
    the new days are added on top of the remaining time; for an **expired** service the
    result is `now + duration` (starts from now).
- Otherwise (no previous panel user, user deleted in the panel, or status is `disabled`,
    `limited`, `on_hold`) a **new** panel user `<base>_<counter>` is created with
    the plan's volume and duration. Renewals/extension purchases always keep the existing
    panel username, including legacy `tg<id>_<txid>` names.
- The subscription link therefore stays the same for extended services; «سرویس‌های من»
  deduplicates by panel username and shows live remaining volume/expiry/status. To guard
  against an ambiguous network failure during an extension, the target volume/expiry is
  stored before the `PUT`; on retry the current panel values are compared with the stored
  target so volume/time is never added twice.

### 4.4 PasarGuard API used (verified against official sources)
Endpoints/fields were checked in the official PasarGuard panel source and docs
(<https://github.com/PasarGuard/panel> — `routers/user.py`, `authentication.py`,
`routers/group.py`, `models/user.py`, `operation/user.py`, `subscription.py`; and
<https://docs.pasarguard.org/>):

| Endpoint | Use |
|---|---|
| `POST /api/admin/token` (form `username`, `password`, `grant_type=password`) | password-mode login → `access_token` (cached, refreshed before JWT expiry or on 401) |
| `GET /api/admin` | auth check / current admin (test connection) |
| `GET /api/groups?limit=100&offset=0` | list groups (`id`, `name`, `inbound_tags`, `is_disabled`, `total_users`) |
| `POST /api/user` | create user (`username`, `status`, `expire` unix seconds, `data_limit`, `data_limit_reset_strategy`, required non-empty `group_ids`, `note`, optional `hwid_limit` for trials) → includes `subscription_url` |
| `GET /api/users?offset=&limit=` | paginated panel users for efficient service notification checks |
| `GET /api/user/{username}` | fetch user (404 if missing) |
| `PUT /api/user/{username}` | modify absolute `data_limit` / `expire`, `status`, `group_ids`, `note` |
| `PUT /api/user/{username}/disabled` | `{"disabled": bool}` enable/disable |
| `POST /api/user/{username}/reset` | reset used traffic |
| `DELETE /api/user/{username}` | delete user |
| `POST /api/user/{username}/revoke_sub` | new link and keys; the old ones stop working (Mini App «ساخت لینک جدید») |
| `GET /api/user/{username}/usage` | traffic per day (Mini App 7-day chart) |
| `GET <subscription_url>/raw` | raw config links (best-effort, unauthenticated) |

Authentication uses `X-Api-Key: pg_key_...` (recommended by PasarGuard) or
`Authorization: Bearer <token>` in password mode. The client (`pasarguard.py`) applies
timeouts, retries reads on network errors/429/5xx with exponential backoff and refreshes
expired tokens. Panel writes are not blindly repeated after transport failures. Order
recovery checks the previous and intended panel values first.

### 4.5 Verification (mock panel vs. real panel)
- **Real panel was not contacted**: no `PANEL_URL` was provided with the API key, so the
  `.env` has `PANEL_URL=` empty. All automated tests run against
  `tests/mock_pasarguard.py` — a local aiohttp mock implementing the endpoints above,
  including PasarGuard-style validation (username regex, required `group_ids`, 409
  duplicates, 404s), subscription `/sub/<token>/raw`, Bearer token auth, 503 outage
  simulation and transient failure injection.
- Covered by tests: API-key and password/token auth (incl. automatic refresh on
  expiry/401, no secret leakage in logs), retries/backoff, full user CRUD/reset/disable,
  subscription links, approve → panel user (exact bytes/expiry/group) → QR delivery,
  double-approve idempotency, outage → `failed` + pending message + admin retry button,
  auto-retry and manual retry, max auto attempts, the extension rule (volume add,
  unlimited, duration, disabled → new user), «سرویس‌های من» live/outage/deleted/legacy
  views, panel settings API (validation, secrets hidden, test connection, groups),
  CSRF/auth checks on approve/retry, plan `duration_days`, bot admin callbacks.
- Headless Chrome E2E (`tests/browser_e2e.py`) saves panel settings against the mock,
  fetches groups, runs «تست اتصال», approves a pending order from the orders tab, and
  exercises the new Discounts tab (create/toggle/stats modal) and Broadcast tab
  (preview with recipient count → confirm → history report), including mobile layout.
- **To verify against your real panel**: set `PANEL_URL` (and check the key/groups) in
  `.env`, restart, run the CLI check above or press «تست اتصال»; then create a test
  purchase, approve it, confirm the panel user/link/QR, buy a second plan for the same
  user to see extension, and delete the test user in PasarGuard.

---

## 5. Deploying on a VPS (HTTPS reverse proxy)

Recommended topology: app listens on `127.0.0.1:8080` only; Nginx or Caddy terminates TLS.

1. Copy the project to `/opt/vpn_bot`, create a venv, install requirements, create `.env`
   (with `ADMIN_PANEL_USERNAME` + `ADMIN_PANEL_PASSWORD_HASH` and optionally
   `WEBAPP_URL=https://vpn.example.com/`), and run a first manual test: `python main.py`.
2. Run it as a service (systemd example `/etc/systemd/system/vpnbot.service`):
   ```ini
   [Unit]
   Description=VPN Bot + Admin Panel
   After=network-online.target
   Wants=network-online.target

   [Service]
   WorkingDirectory=/opt/vpn_bot
   ExecStart=/opt/vpn_bot/.venv/bin/python main.py
   Restart=always
   RestartSec=5
   Environment=PYTHONUNBUFFERED=1

   [Install]
   WantedBy=multi-user.target
   ```
   ```bash
   sudo systemctl daemon-reload && sudo systemctl enable --now vpnbot
   ```
3. **Nginx + Let's Encrypt** (serves both the panel `/admin/` and the Mini App `/`):
   ```nginx
   server {
       listen 80;
       server_name vpn.example.com;
       return 301 https://$host$request_uri;
   }
   server {
       listen 443 ssl http2;
       server_name vpn.example.com;
       ssl_certificate     /etc/letsencrypt/live/vpn.example.com/fullchain.pem;
       ssl_certificate_key /etc/letsencrypt/live/vpn.example.com/privkey.pem;

       client_max_body_size 10m;   # Mini App receipt uploads (max 8 MB)

       location / {
           proxy_pass http://127.0.0.1:8080;
           proxy_set_header Host $host;
           proxy_set_header X-Real-IP $remote_addr;
           proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
           proxy_set_header X-Forwarded-Proto $scheme;
       }
   }
   ```
   `X-Forwarded-Proto` is used to mark the session cookie `Secure` automatically
   (`ADMIN_COOKIE_SECURE=auto`) and by aiohttp/aiogram for Mini App links.
   Or with **Caddy** (automatic HTTPS):
   ```
   vpn.example.com {
       reverse_proxy 127.0.0.1:8080
   }
   ```
   Caddy sets `X-Forwarded-Proto` and passes `Host` automatically.
4. **Do not expose port 8080 publicly.** Bind it to loopback (default) or block it in the
   firewall (`ufw allow 80,443/tcp`, `ufw deny 8080/tcp`). The panel requires
   authentication on every API route, and you can additionally restrict
   `location /admin/` in Nginx by IP allow-list or `auth_basic` for defense in depth.
5. Never serve the panel over plain HTTP on the public internet: passwords would travel in
   clear text even though they are hashed at rest.
6. Back up the SQLite file (`vpnbot.db` / `data/vpnbot.db`) regularly.

---

## 6. Tests

No real Telegram API or real PasarGuard panel is needed. The suite uses a temporary
SQLite DB, the real aiohttp app via `TestClient`, a fake aiogram session that captures
outgoing Bot API calls (`SendMessage`, `SendPhoto`, `EditMessageText`,
`AnswerCallbackQuery`), and a local mock PasarGuard server (`tests/mock_pasarguard.py`)
that implements the panel API contract used by `pasarguard.py` / `provisioning.py`.

```bash
python -m unittest discover -s tests -t . -v
```

Covers:
- unauthenticated access blocked on every admin API, security headers, CSRF, setup/login/
  logout, password change, rate limiting, env admin sync, setup token;
- default seeded menu tree (18 items, exact labels/layout plus the purchase-confirm discount/top-up children) and bot
  metadata for the editor;
- menu CRUD, validation for every action type (`goto` targets/self, `plan_list`
  categories, `builtin` keys, `confirm_purchase`/`purchase_confirm` rules), colors,
  reorder/move (including inside submenus and the purchase-confirm container), moving an
  item to another parent, cascade delete, cycle rejection; protections of the system
  container and the last active confirm button; texts, users/ban, transactions, plans;
- v1 → v2 database migration: existing custom labels/colours/texts preserved, 8-item flat
  menu upgraded to the full tree with the same texts, obsolete text keys removed,
  idempotent on repeated starts;
- bot simulation: default menu matches the original layout/labels exactly (main menu,
  Buy → categories → plan list → plan summary → cancel goto, wallet → charge, invite
  link, legacy callbacks); adding a sub-button under «خرید سرویس» and a sub-sub-button
  (4 levels with Back at every level), renaming/recoloring an existing sub-button,
  reordering, deleting (cascade), adding/moving buttons in the purchase-confirm screen,
  editing its confirm/cancel buttons (label/colour/order) — all reflected in the next
  `/start` and callback payloads; edited texts/plans reflected live; Mini App button;
- PasarGuard integration (`tests/test_pasarguard.py`, 23 tests): API client auth (API key
  and password/token, cache and refresh on 401, no secrets in logs), retries/backoff,
  unavailable server, user CRUD/disable/reset/delete and subscription raw links,
  approve → panel user → QR photo delivery, double-approve idempotency, outage →
  failed/pending message/retry keyboard, manual retry, auto-retry loop and attempt cap,
  extension rule for active services, unlimited plans and relative subscription URLs,
  «سرویس‌های من» live/fallback/legacy, panel settings API (validation, secret hiding,
  test connection, groups, env fallback), plan `duration_days`, and admin bot callbacks;
- headless Chrome E2E also covers the new PasarGuard settings tab (save, fetch groups,
  test connection against the mock) and approving a pending order from the orders tab;
- slash commands (`tests/test_commands.py`, 7 tests): `/buy` matches the buy menu button
  and completes a purchase end-to-end, `/services` (+ `/servics` alias) for new/existing
  users, `/wallet` balance + charge flow, `/support` live editable view, `/cancel` clears
  user and admin FSM state/data, shows the confirmation + main menu, preserves pending
  orders/receipts, works when idle and between `/buy` → `/cancel` → `/buy`, every command
  interrupts an active «waiting for receipt» state, `/start` works from any state, and
  `set_my_commands` registers the exact Persian menu with editable descriptions.
- new features (`tests/test_new_features.py`, 10 tests):
  - **Discounts (bot)**: 20% off / limit 2 full flow — original price, discount %,
    discount amount and final price shown; wallet debited final price; transaction stores
    original amount, code and discount amount; redemption marked used with `transaction_id`;
    same-user reuse rejected (per-user limit); third user rejected (total limit); expired,
    disabled, plan-restricted and nonexistent codes rejected with Persian messages;
    `/cancel` releases a reservation; «حذف کد تخفیف» releases and restores full price;
    6 concurrent `reserve` calls for a 1-slot code → exactly one succeeds (race safety);
    typed code directly on the confirm screen works.
  - **Discounts (panel API)**: create/edit/delete, auto-generated code, case-insensitive
    duplicate 409, field validation, partial `is_active` toggle, usage stats and users
    list, unauthenticated 401 and missing-CSRF 403.
  - **Broadcast**: audience segmentation (all/active/no_service/expiring; blocked/banned
    excluded); worker handles `429` with `retry_after` and retries, marks blocked/
    deactivated users (`bot_blocked`) and skips them in the next broadcast, records
    failed errors without crashing, respects the rate limit, and sends the final report;
    admin-only `/broadcast`/button/callback flow with preview + recipient count + confirm
    in Telegram and non-admin access ignored; hidden from `set_my_commands`; panel API
    preview/create/detail/history, photo upload (`file_id`) and photo broadcast delivery,
    validation, auth/CSRF.
  - **Plan expiry end-to-end** (mock PasarGuard): create 30-day plan → plan button shows
    `30 روزه` (0-day plan shows «بدون انقضا») → buy via bot → approve from panel → panel
    user created with `expire = now + 30 days` as unix seconds; delivery caption and
    «سرویس‌های من» show expiry; active extension adds 30 days on top + 50 GB; expired
    service extension restarts expiry from now + 30 days and adds volume (same panel user).
- wallet safety (`tests/test_wallet_hold.py`, 11 tests): hold/capture/release on panel
  failure/success/retry/auto-retry/double-approval, simultaneous purchases, refunds and
  wallet ledger API, legacy refund protection.
- new-user notification (`tests/test_new_user_notify.py`, 6 tests), payment
  approval/rejection notifications with Buy button and optional reason
  (`tests/test_payment_notifications.py`, 6 tests), and low-volume / near-expiry service
  notifications incl. thresholds, flags/reset, blocked/deleted/outage handling and settings
  API, plus ended notifications for paid + trial services (expiry by time, volume exhaustion,
  exact trial wording with real panel username, single «تمدید سرویس» button, server-side
  ownership checks, paid renew flow / trial buy flow, editable separate texts + button label,
  on/off toggle, renew/reset then re-end, fresh pre-send recheck race, deletion/disabled/
  on_hold/blocked/outage handling, legacy migration backfill)
  (`tests/test_service_notifications.py`, 14 tests).
- free trial (`tests/test_trial.py`, 15 tests): atomic claim / concurrent double tap,
  `<base>_test_<counter>` creation payload (`data_limit=1GB`, `expire` unix seconds `+5h`,
  `hwid_limit=2`, group), QR + copyable `<code>` subscription-link delivery (shared
  function with paid configs), full URL resolution (absolute/relative/scheme-less domain),
  subscription URL HTTP open + raw vless/trojan import check, caption-too-long fallback,
  long config-link/huge-message split keeping the link, once-per-user message, disabled
  mode and editable text, panel failure/retry, partial existing panel user
  modify+reset, delivery-failure redelivery without recreation, blocked marking, panel API
  settings validation/CSRF/auth, trial list API/security, and dynamic menu manageability.
- auto-approve mode and refund-to-wallet (`tests/test_auto_approval_and_refund.py`,
  18 tests): default-off 3-button purchase notification; wallet auto-provision/delivery
  without click with admin info (no buttons) and `order_history` `auto` marker; receipt
  scope behavior (`wallet` waits, `wallet_receipt` auto-approves, unknown method only in
  `all`); max-amount and per-user daily limits; panel outage during auto leaves `failed`
  with hold released/wallet untouched and retry charges once; concurrent approvals
  provision/charge once; refund confirmation/cancel/reason flow, double-tap, two-admin
  concurrency, held/legacy-charged/receipt-paid accounting, discount release, delivered/
  in-progress refusal, panel-user disable vs shared extend untouched, admin message edit
  with buttons removed, customer refund message with buy-again button; bot admin toggle
  persistence 🟢/🔴 and non-admin rejection for toggle/approve/retry/refund callbacks;
  web settings validation/auth/CSRF and `/transactions` history + `/orders/{id}/refund`.
- instant wallet delivery (`tests/test_instant_delivery.py`, 16 tests): default-on
  immediate provisioning with one wallet charge and admin info without buttons; insufficient
  balance shortage screen (`purchase_shortage_text`, 90% shortfall example, no order/no
  charge); PasarGuard outage releases hold, retry button, single charge
  after successful retry; double-tap and concurrent purchases (one service, non-negative
  balance); discount final price/usage count with idempotent retry; switch OFF / max amount
  fallback to old flow; coexistence with auto-approve (no double processing) and receipt
  orders kept on the old path; instant renewals/add-volume; Mini App buy/renew idempotency
  (incl. discount retry); settings/texts API validation + CSRF/auth; order `instant_delivery`
  marker/history and refund rules.
- purchase shortage/pending flow (`tests/test_purchase_shortage.py`, 6 tests): exact normal
  confirm layout and shortage amount, top-up suggestion, full receipt → admin approval →
  `charge_approved_pending_text` + «🛒 ادامه فرآیند خرید» → confirmation → instant delivery
  charged once, double-tap safety; discounted shortage computed from final price with
  reservation release/re-reserve; re-validation of exhausted code and still-insufficient
  updated numbers; pending expiry/cancel/new-plan/`/cancel` clearing and normal buy-button
  fallback; all new texts and labels editable.
- menu migration (`test_live_legacy_flow_buttons_migrate_preserving_customizations`):
  live-style old flow (`confirm` + `builtin/start_charge` + cancel + old charge sentence)
  upgrades to confirm/wallet_topup/discount_code/goto preserving custom labels/colors/text
  and removing only the old sentence; `discount_code`/`wallet_topup` validation, admin text
  keys/variables, custom labels/colors, reorder and disable reflected in the real bot.
- **Runtime test count: 264 tests (`python -m unittest discover -s tests -t .`), all passing.**
  The mandatory-membership tests cover default-off behavior, single-message combined
  `/start` welcome + join buttons (no main menu for non-members), blocking all
  commands/menu callbacks/purchases before verification, the not-joined/success/verified
  flow and direct `/start` for verified members, referral + one-time admin new-user
  notification through the join flow, multi-channel/all-required buttons, admin exemption,
  60-second cache + leave-channel re-block + force refresh, fallback allow/block with
  rate-limited admin alerts, Telegram 429 retries/exhaustion, Mini App API blocking,
  editable texts, admin API validation/CSRF/auth, test endpoint statuses, and safe
  idempotent DB migration. The browser E2E also verifies light/dark/auto theme
  persistence and contrast on every panel tab + login page, and the membership settings
  card (validation, bot-in-channel test, save).

Optional real-browser UI test (headless Chrome/Edge via DevTools protocol, takes
screenshots; skipped if no browser is found). It verifies the self-hosted Estedad font
is loaded, the interactive preview navigation (including plan summary, both enough-balance
and shortage preview states, and Back),
adding a sub-button and sub-sub-button under «خرید سرویس», renaming/recoloring an
existing sub-button, reordering, deleting with confirmation, mobile layout, the
light/dark/auto theme toggle on login and all panel tabs (including contrast and
no-white-box checks), and the mandatory-membership settings card:

```bash
python tests/browser_e2e.py
```

---

## 7. Project structure

```
vpn_bot/
├── main.py                     # bot + web server entry point
├── config.py                   # env-driven config (.env loader)
├── .env.example                # all environment variables, documented
├── defaults.py                 # migrated default menu items & bot texts
├── database.py                 # SQLite layer (users, tx, plans, menu_items, bot_texts, admin_*)
├── menu_service.py             # dynamic keyboard/text rendering, colors, placeholders
├── services.py                 # shared business logic (bot + Mini App)
├── pasarguard.py               # PasarGuard API client (auth, retries, user CRUD, subs)
├── auto_approval.py            # optional auto-approve mode settings + eligibility/try
├── instant_delivery.py         # instant wallet delivery settings + eligibility/try
├── provisioning.py             # approve/retry/provision flow, QR delivery, auto-retry,
│                               #      extension rule, «سرویس‌های من» live view
├── service_notifications.py    # periodic low-volume / near-expiry notification job
├── trial.py                    # free-trial settings + atomic PasarGuard trial provisioning
├── membership.py               # mandatory channel membership gate, cache, 429 retry, fallback, test
├── discounts.py               # discount code validation/reservation policy helpers
├── broadcast.py               # rate-limited background broadcast queue worker + audience
├── webapp.py                   # aiohttp app: Mini App API + mounts admin panel
├── client_apps.py              # VPN client apps and their download links
├── callback_data.py            # CallbackData factories (incl. DynamicMenuCallback)
├── middlewares.py, filters.py, states.py
├── admin_panel/
│   ├── auth.py                 # PBKDF2 hashing, sessions, env sync
│   ├── routes.py               # /admin API + auth/CSRF/security middleware
│   ├── manage.py               # CLI: hash | set-admin | list-admins
│   └── static/                 # index.html, theme.js, admin.css, admin.js (Persian RTL SPA)
│       └── fonts/              # variable Estedad, Vazirmatn fallback and OFL licenses
├── handlers/
│   ├── dynamic_handlers.py     # NEW: dynamic menu callbacks & back navigation
│   ├── membership_handlers.py  # «✅ عضو شدم» callback handler
│   ├── common_handlers.py      # slash commands (/start /buy /services /wallet /support
│   │                           # /cancel) + set_my_commands registration
│   ├── user_handlers.py, wallet_handlers.py, purchase_handlers.py,
│   │   trial_handlers.py, ...
├── keyboards/                  # existing keyboards (main_menu kept for compatibility)
├── webapp/index.html           # Telegram Mini App
├── webapp/open.html            # opens a VPN app with the customer's connection link
├── webapp/apps/                # client app logos recoloured to match (each belongs to its own project)
├── webapp/card/                # digit font (OFL, licence alongside) and Saman logo for the blu card
├── webapp/fonts/               # Vazirmatn subset (OFL, licence alongside)
├── webapp/telegram-web-app.js  # official Telegram SDK (MIT), served locally because
│                               # telegram.org is filtered in Iran
├── tests/
│   ├── test_admin_panel.py     # API + simulated bot tests (unittest)
│   ├── test_pasarguard.py      # PasarGuard client + provisioning + settings tests
│   ├── test_commands.py        # slash command tests (buy/services/wallet/support/cancel)
│   ├── test_new_features.py    # broadcast, discount codes, plan expiry end-to-end tests
│   ├── test_wallet_hold.py     # wallet hold/capture/release, ledger, refunds tests
│   ├── test_new_user_notify.py, test_payment_notifications.py
│   ├── test_service_notifications.py
│   ├── test_trial.py           # free-trial flow, atomic claim, settings/list API tests
│   ├── test_membership.py      # membership gate bot/middleware/API/test-endpoint/migration tests
│   ├── test_instant_delivery.py # instant wallet delivery flow, idempotency, failure/retry, settings/texts
│   ├── mock_pasarguard.py      # local mock PasarGuard API server for tests
│   └── browser_e2e.py          # optional headless-browser UI test
├── docs/REFERENCE.md           # this file
├── Dockerfile, docker-compose.yml
└── README.md
```

---

## 8. Summary of changes to the original bot

**Modified**
- `config.py` / `config.example.py`: secrets removed from code; `.env` is loaded (stdlib
  loader); added `ADMIN_PANEL_*`, `ADMIN_SETUP_TOKEN`, `ADMIN_SESSION_HOURS`,
  `ADMIN_COOKIE_SECURE`, `USE_NATIVE_BUTTON_STYLE`. A local `.env` with the previous values
  was generated (git-ignored).
- `database.py`: added tables `menu_items`, `bot_texts`, `admin_users`, `admin_sessions`
  (+ seeding/migration in `init_db`, idempotent); menu CRUD/reorder/cascade delete; texts;
  admin auth/session functions; user & transaction listing; plan create/update-full/delete.
- `handlers/user_handlers.py`: `/start`, `back_to_main`, «سرویس‌های من», legacy tutorial/
  support/invite handlers now use dynamic menu/texts; added `/help`.
- `handlers/wallet_handlers.py`, `handlers/purchase_handlers.py`, `middlewares.py`:
  static messages/button labels read from `bot_texts` (with the same default text);
  «خرید سرویس», category lists, plan summary screen and wallet/invite views render the
  migrated dynamic items (`menu_buy` / `service_cat:<cat>` / `menu_wallet` / `menu_invite`
  legacy callbacks included); plan-list buttons come from the live plans table.
- `callback_data.py`: `DynamicMenuCallback` (`dm:<id>`), `DynamicBackCallback` (`db:<id>`).
- `main.py`: registers the dynamic router, validates `BOT_TOKEN`, starts the aiohttp server
  whenever the admin panel or Mini App is enabled.
- `webapp.py`: mounts the admin middleware/routes; fixed two stale `PLANS` references
  (`api_transactions`, `api_admin_pending`) that would raise `NameError` now read plans
  from the DB.
- `docker-compose.yml`: loads `.env`, listens on `0.0.0.0:8080` inside the container and
  publishes only `127.0.0.1:8080` on the host.

**Added**
- `defaults.py` (full nested default menu tree + defaults texts), `menu_service.py`
  (all action types, plan list, purchase-confirm view, interactive metadata),
  `handlers/dynamic_handlers.py`, `admin_panel/` (auth, routes, CLI, static SPA,
  self-hosted Vazirmatn fonts + OFL license), `.env.example`, `tests/`.

**v2 upgrade (full tree editing + font)**
- `database.py`: `menu_items.legacy_key` column (auto-added on old DBs), recursive
  default-tree seeding, idempotent `_migrate_menu_v2()` (v1 flat menu → full tree
  preserving custom labels/colours/texts), lookups by legacy key/type key, and
  `get_active_flow_item()`.
- `menu_service.py` / `handlers/dynamic_handlers.py`: new action types (`plan_list`,
  `goto`, `confirm_purchase`, `purchase_confirm`), recursive rendering, effective Back
  target (inside the system container Back returns to its parent), user placeholders
  `{balance}`, `{invite_link}`, `{invite_count}`, `{remaining}`.
- `admin_panel/routes.py`: validation and protections for the new tree/action types;
  metadata for the panel editor/preview.
- `admin_panel/static/admin.js` + `admin.css`: rewritten menu tab (full tree,
  breadcrumbs, add child at any parent, move parent, drag & drop/↑↓, interactive
  Telegram preview with click navigation and draft editing), new action fields,
  linked Plans tab, Vazirmatn `@font-face` (self-hosted woff2, `font-display: swap`).

**PasarGuard integration**
- Added `pasarguard.py` (async PasarGuard API client: `X-Api-Key` or token auth with
  cache/refresh, timeouts, exponential-backoff retries, error mapping, no secret
  logging), `provisioning.py` (atomic approval, create/extend panel user, QR + link
  delivery, editable pending/delivery texts, failure handling, background auto-retry,
  manual retry, live «سرویس‌های من»), `tests/mock_pasarguard.py`, `tests/test_pasarguard.py`.
- `database.py`: `plans.duration_days`; new `provisioned_services` (UNIQUE
  `transaction_id`) and `panel_settings` tables; service-record helpers, retry queue,
  stale-lock recovery, provisioning columns in transaction listings; successful purchase
  counts include `provisioned`.
- `admin_panel/routes.py` + `admin_panel/static/admin.js`: PasarGuard settings/test/
  groups endpoints and tab; order approve/retry endpoints and provisioning column/actions;
  plan duration validation/UI; new transaction statuses (`approved` was already used,
  plus `provisioned`, `failed`); overview failed count.
- `handlers/purchase_handlers.py`, `keyboards/admin_kb.py`, `callback_data.py`: admin
  Telegram buttons «⚡ تایید و ساخت کانفیگ (پنل)» and «🔁 تلاش مجدد ساخت کانفیگ».
- `handlers/user_handlers.py`: «سرویس‌های من» uses live panel data with fallbacks.
- `services.py`: renewal accepts provisioned services; purchase notification mentions
  automatic provisioning.
- `main.py`: starts/cancels the auto-retry loop task; `config.py`/`config.example.py`/
  `.env.example`: all `PANEL_*` settings; `defaults.py`: new editable texts/variables;
  `requirements.txt`: `qrcode>=7.4`.

**Slash commands**
- `handlers/common_handlers.py`: handlers for `/start`, `/buy`, `/services` (+ legacy
  `/servics` alias), `/wallet`, `/support`, `/cancel`; user auto-registration; clearing
  FSM state from any state; `set_my_commands` registration with editable Persian
  descriptions.
- Shared view builders to avoid duplicated logic: `render_legacy_menu_view`,
  `render_support_view`, `find_support_menu_item` (`handlers/dynamic_handlers.py`),
  `build_my_services_message` (`handlers/user_handlers.py`); old menu callbacks
  (`menu_buy`, `menu_wallet`, `menu_support`, `menu_my_services`) now call the same
  builders.
- `database.py`: `_migrate_command_menu_keys` tags the existing «پشتیبانی» menu item with
  `legacy_key='menu_support'` (idempotent, for existing databases); `defaults.py`: new
  editable texts (`cancel_done_text`, `cancel_none_text`, six `bot_command_*_description`
  keys) and `legacy_key='menu_support'` on the default support item.
- `main.py`: calls `register_bot_commands(bot)` on startup; command router is first.

**Broadcast, discount codes & plan expiry**
- `database.py`: non-breaking migrations add tables `discount_codes`, `discount_redemptions`
  (with indexes) and `broadcasts`; columns `users.bot_blocked/_reason/_at`,
  `transactions.original_amount/discount_code/discount_amount`; atomic
  `BEGIN IMMEDIATE` reservation/consume functions, audience queries, discount CRUD + stats,
  broadcast history/progress helpers.
- `broadcast.py`: background queue worker (`BroadcastManager`) with rate limiting, `429`
  `retry_after` retries, blocked/deactivated detection (`bot_blocked`), per-broadcast
  progress and final admin report; payload validation; audience counting.
- `discounts.py`: case-insensitive code normalization, reservation-at-checkout policy
  (30-min TTL), apply/replace/release helpers, editable error text keys.
- `menu_service.py`, `handlers/purchase_handlers.py`, `handlers/common_handlers.py`,
  `handlers/dynamic_handlers.py`, `handlers/admin_handlers.py`, `states.py`,
  `callback_data.py`, `services.py`, `keyboards/admin_kb.py`, `webapp.py`,
  `webapp/index.html`: plan duration on plan buttons; discount button/input/remove/errors
  and discounted confirm screen; atomic discounted purchase storing code/amount on the
  order; `/cancel` and navigation release reservations; full admin-only Telegram broadcast
  flow (audience → content → preview/count → confirm → background queue); `/broadcast`
  hidden from public command menu; Mini App discount code input.
- `provisioning.py`: extension rule now also extends `expired` services from `now`
  (active still adds on top of remaining time); volume logic unchanged.
- `admin_panel/routes.py` + `admin_panel/static/admin.js` + `admin.css`: Discounts tab/API
  (CRUD, toggle, stats/usages) and Broadcast tab/API (preview, photo upload, create,
  history/live progress), all behind existing session + CSRF middleware.
- `config.py` / `config.example.py` / `.env.example`: `BROADCAST_MESSAGES_PER_SECOND`,
  `BROADCAST_EXPIRY_SOON_DAYS`; `defaults.py`: editable duration, discount and broadcast
  texts/labels; `main.py`: broadcast worker lifecycle and interrupted-broadcast cleanup.

**Wallet safety, notifications & free trial**
- `database.py`: hold/capture/release tables (`wallet_holds`, `wallet_ledger`),
  `app_settings`, `service_notifications`, `trials`; atomic wallet order/hold/refund
  helpers, ledger logging, historical refund scan, trial slot claim/state helpers, and
  idempotent menu migration adding «🎁 دریافت تست».
- `services.py`, `provisioning.py`, `handlers/wallet_handlers.py`,
  `handlers/user_handlers.py`, `handlers/trial_handlers.py`, `trial.py`,
  `service_notifications.py`: hold-before-delivery charging with idempotent finalize,
  new-user admin alerts, approval/rejection messages (Buy button + optional reason),
  periodic low-volume/near-expiry checks with once-per-threshold flags, and atomic
  free-trial provisioning (`<base>_test_<counter>`, QR/subscription delivery, redelivery-safe).
- `admin_panel/routes.py` + `admin_panel/static/admin.js`: wallet/refund/ledger API + tab,
  settings tab (new-user, service notifications, trial limits + trial users), charge
  approve/reject/receipt endpoints and order actions; all protected by session + CSRF.
- `pasarguard.py`, `tests/mock_pasarguard.py`: `hwid_limit` support (trial device cap),
  paginated `GET /api/users`; `defaults.py`, `config.example.py`, `.env.example`,
  `scripts/refund_orders.py`: editable texts/variables, service-notify env vars, and
  refund CLI.

**Service-ended notification (paid + trial)**
- `database.py`: `service_notifications.ended_sent` with idempotent migration/backfill
  (old `expired_sent`/`exhausted_sent` rows marked sent), target query now unions paid
  provisioned services and active `trials`, state save includes the new flag.
- `service_notifications.py`: unified ended detection (expired time/status or used ≥ limit /
  `limited`), fresh `GET /api/user/{username}` recheck right before sending, single-button
  ended markup (`btn_service_notify_ended_renew`), separate trial/paid editable templates,
  `{username}` = panel username, ended on/off setting (`service_notify_ended_enabled` with
  legacy `expired_enabled` alias), trial excludes pre-expiry/low-volume warnings, default
  interval `5` minutes.
- `callback_data.py` + `handlers/purchase_handlers.py`: `EndedServiceCallback` (`endrev`),
  server-side ownership validation; paid button reuses the renew flow for the same service,
  trial button opens the normal `menu_buy` flow.
- `defaults.py`: exact trial ended message, adapted paid message, «تمدید سرویس» button label,
  editable in **متن‌ها**; `admin_panel/routes.py` + `admin.js`: ended toggle (paid+trial),
  validation/alias and settings UI; `config.example.py`, `.env.example`, `main.py`: interval
  default 5.

**Kept for compatibility**
- `keyboards/main_menu.py` and the old handlers remain (used by old messages and
  `get_back_to_menu_kb`); the original files are also preserved in git history.

## 9. Limitations / notes

- Slash commands are registered on startup with `set_my_commands` (default scope), which
  replaces the "/" menu with `/start`, `/buy`, `/services`, `/wallet`, `/support`,
  `/cancel`. If BotFather still lists the old `/servics` command in its "Edit Commands"
  screen, update/remove it there too (the `/servics` alias keeps working in code so old
  messages/links never break). Edited command descriptions in the admin panel apply after
  restarting the bot.
- `/cancel` only clears the unfinished FSM step (state + temporary data); it never
  deletes or changes already-submitted transactions, receipts or orders.

- There is exactly **one** system purchase-confirm container (`purchase_confirm`) in the
  database; it is created by the initial seed/migration, cannot be created from the panel,
  converted to another type, or deleted. Its children (confirm_purchase, wallet_topup,
  discount_code, cancel and extra buttons) are fully editable, reorderable and toggleable. Deleting a submenu that contains the container is blocked until the
  container is moved to another parent.
- Plan buttons inside `plan_list` categories are generated from the `plans` table
  (title + price + order); to edit individual plan labels/prices use the «پلن‌ها» tab.
  The category button itself (label/colour/position/header text) is editable in the menu.
- Deleting a plan keeps historical transactions; plan keys cannot be renamed.
- `builtin` actions (`menu_my_services`, `menu_renew`, `start_charge`, `get_trial`) keep their bot
  logic; only label/colour/position/active state are editable.
- Old `menu_tutorial` / `menu_support` callbacks from very old messages use their default
  texts (the visible menu items «آموزش اتصال» / «پشتیبانی» are fully editable).
- Menu changes are stored in SQLite and read on every interaction, so changes apply
  immediately; there is no caching layer to invalidate.
- Native button colors are limited by Telegram/Bot API to `primary`, `success`, `danger`;
  other colors are emoji prefixes. Older Telegram clients may ignore `style` — use emoji
  colors or `USE_NATIVE_BUTTON_STYLE=0` if that matters.
- The panel runs in the same process as the bot (single process, SQLite, aiogram
  `MemoryStorage`) — run one instance only, as before.
- Real Telegram servers were not contacted during verification; instead the exact Bot API
  method payloads produced by aiogram were asserted in tests, and the UI was exercised in
  a real headless browser. Run the bot with your token to see it live in Telegram.
- Plan keys cannot be renamed. Orders store a copy of the plan at checkout so later edits
  and deletion do not change purchased terms. Remove a plan from discount restrictions before
  deleting it. An intentionally empty catalog remains empty after restart.
- Existing open orders are migrated using the last known terms, not an earlier version of
  the plan. If the plan was already missing, verify the order manually. Reusing the key
  will not supply the missing historical terms.
- The old direct broadcast loop was replaced by the admin-only queued broadcast flow
  described above; manual wallet adjustment and ban/unban in the Telegram `/admin` panel
  remain available as before.
- Keep credentials in `.env`, not in the tracked `config.py`. On ordinary restarts
  the bot keeps queued Telegram updates rather than discarding them.

### Broadcast-specific limitations
- The broadcast queue is in-process (single worker, single bot instance). A broadcast that
  is still `pending`/`running` when the bot stops is marked `failed` on next startup
  instead of resuming (so recipients never get duplicates); start it again from the panel
  if needed. There is no cancel button for a running broadcast yet.
- Photo upload in the web panel sends the file to the first Telegram ID in `ADMIN_IDS` to
  obtain a `file_id`; if `ADMIN_IDS` is empty, photo upload is disabled (text broadcasts
  still work). Uploaded images are limited to JPEG/PNG/WEBP, 5 MB; photo captions max 1024
  characters (text-only messages max 4096).
- The Telegram bot flow auto-detects HTML tags in the admin's text and otherwise sends
  plain text; use the web panel's format selector for explicit HTML / MarkdownV2 / plain.
  MarkdownV2 follows Telegram's escaping rules (unescaped special characters will produce
  failed deliveries, reported in the results).
- Audience segments use the latest settled change per panel account, not every
  historical expiry. Legacy manually-delivered configs are not counted as a PasarGuard
  service, and “no service” means no settled panel service. A service is
  “active” when `expire_at` is 0 or in the future (near-expiry services still count as
  active); “expiring” covers `expire_at > 0` already expired or within
  `BROADCAST_EXPIRY_SOON_DAYS`.
- A user marked `bot_blocked` is cleared automatically when they interact with the bot
  again via `/start` or a slash command; blocked/banned users are excluded at send time.

### Discount-specific limitations
- Reservations live in the database and are tied to the bot purchase FSM (30-minute TTL).
  Abandoned reservations are freed on the next validation after TTL; `/cancel`, «حذف کد
  تخفیف», navigating away to another menu, and failed payments release them immediately.
- Discount codes apply to the bot purchase flow and Mini App buy endpoint; the separate
  «تمدید سرویس» renewal flow does not currently offer a discount-code step (renewals use
  the full plan price).
- The Mini App calls `POST /api/quote` before buying or renewing. The quote does not
  reserve a discount. Submit `expected_plan`, `expected_amount` and `idempotency_key`
  with `/api/buy` or `/api/renew`. An outdated quote requires a new confirmation.
  `POST /api/order-status` checks an unresolved key. `/api/abandon-order` prevents a late
  submission for an uncommitted key, but never cancels or refunds a committed order.
- «سرویس‌ها» lists every service when the customer has more than one; each has its own page.
  `POST /api/service/name|usage|configs|new-link` take `{username}` and answer 404 unless the
  service belongs to the caller. Names are stored in `service_names`, never sent to the panel.
- `POST /api/buy` accepts an optional `target`: a service's `username` adds the plan to that
  service, `""` creates a separate one, and leaving it out keeps the bot's rule (extend the
  latest service). The checkout asks whenever the customer has a service that can be extended.
- `GET /api/account` and `GET /api/avatar` fill «حساب من». The server fetches the photo,
  because Telegram's own photo addresses do not open in Iran without a VPN: first through the
  bot, then (when privacy hides it from the bot) from the `photo_url` in the signed login data.
- On phones the Mini App asks for full screen (Telegram 8.0+). `--top` and `--bottom` in
  `index.html` keep content clear of Telegram's floating buttons. After replacing
  `telegram-web-app.js`, raise the `?v=` number so phones do not keep the old file.
- `GET /api/services` also returns `used`/`total` bytes (only when the panel answered), the
  connection `url`, the number of orders still being prepared, and the free trial offer when
  the user can still claim it. `POST /api/trial` claims it with the bot's own rules.
- The wallet draws a blu bank card when `CARD_NUMBER` starts with blu's prefix (`62198618`
  or `62198619`). Any other card gets the plain design, so customers never see a wrong bank.
- `GET /api/apps` lists the client apps (edit them in `client_apps.py`) with official direct
  download links per device. Links whose file name contains a version follow the newest
  GitHub release (checked every 6 hours); if GitHub cannot be reached or a file is missing,
  the last known version is used. `POST /api/qr` turns a connection link into a QR image.
- «افزودن سرویس» opens `/static/open.html#<app>=<link>` in the phone's browser, which opens
  the app's own import link (`happ://`, `v2rayng://`, …). Telegram cannot open those links
  itself. The part after `#` is never sent to the server. To add an app, add it to
  `client_apps.py` and, when it supports import links, to `open.html`.
- Editing a code's percent affects future purchases only; already-paid orders keep their
  stored `discount_code`/`discount_amount`/`original_amount`. Deleting a code deletes its
  redemption history (per-code user list), but order records keep the discount fields.
- 100% discount codes result in a zero-amount wallet debit (supported); there is no
  per-code currency cap beyond percent and usage limits.

### Plan expiry limitations
- Existing plans from older databases keep `duration_days = NULL` (no expiry) until edited
  in «پلن‌ها»; seeded plans default to 30 days. Existing orders/transactions are untouched.
- Extensions use a settled `active` or `expired` service. A no-expiry purchase on an
  expired service, or a `disabled`, `on_hold` or `limited` target, gets a new panel user.
  A changed account identity requires review.
- PasarGuard's `expire` field was verified against the official PasarGuard source/docs and
  exercised against the mock panel as unix seconds (int); the live panel still needs a real
  connection test with your `PANEL_URL`.

### Trial-specific limitations / configuration
- **PasarGuard does not expose a per-user simultaneous-connections/IP limit.** The trial
  therefore uses `hwid_limit` (device/HWID limit, verified in the official PasarGuard User
  model) as the closest supported alternative. Make sure HWID support is enabled in your
  panel; if your panel version ignores `hwid_limit`, the trial is still created with the
  configured volume/duration but the device cap is not enforced. The admin UI shows this
  note next to the setting.
- Trial expiry is delegated to PasarGuard (`expire` is set as unix seconds); the bot does
  not run a deletion job, so trial users remain visible in the panel as expired/limited.
- Trial users are separate from paid `provisioned_services`; they are shown in «سرویس‌های
  من» while active and in the **تنظیمات** trial list, but they are not counted as paid
  purchases/broadcast «active service» audience.
- Changing trial settings affects future trials only; already-created trial users keep
  their original data limit/duration/expiry and their stored panel username (old
  `tg<id>_test` or new `<base>_test_<counter>`).

### Auto-approve / refund limitations
- **Receipt auto-approval is risky by design**: choosing `wallet_receipt` or `all` means
  card-to-card/receipt purchases can be provisioned with no human checking the receipt;
  keep the default `wallet` scope unless you accept that risk. The current codebase's
  regular purchase flow is wallet-paid; receipt classification uses
  `transactions.payment_method` or a non-empty `receipt_photo_id`.
- **Refund panel cleanup is disable, not delete**: an isolated per-order PasarGuard user
  must be disabled or confirmed absent first. A failed cleanup stays `refund_pending`.
  Never disable a shared subscription to cancel one extension.
- **Refund only available before delivery/provisioning**: orders in `delivered`,
  `provisioned` or `approved` (in-progress) state cannot be refunded from this button; an
  order whose hold was already released (failed provisioning) is cancelled with a
  zero-amount refund ledger entry because the wallet was never debited.
- The auto-approve/refund Telegram notifications and panel UI were verified with the mock
  PasarGuard panel and a fake Telegram session, not against a live Telegram bot token or
  live PasarGuard instance.

### PasarGuard-specific limitations
- **Verified against the mock panel, not a live PasarGuard instance**: `PANEL_URL` was
  not provided, so real-panel behavior (exact response shapes of your panel version,
  subscription URL format, `/raw` availability, group/inbound setup) has not been
  exercised live. Set `PANEL_URL` and run «تست اتصال» first; the client was written from
  the official PasarGuard source/docs and handles absolute or relative
  `subscription_url`, ISO or unix `expire` responses, and missing `/raw` links.
- A user must belong to at least one PasarGuard group; if your panel has multiple enabled
  groups and `PANEL_GROUP_IDS` is empty, provisioning fails with a clear message until a
  default group is selected in the «پنل PasarGuard» tab or `.env`.
- Unlimited bot plans (`volume_gb` null) map to PasarGuard `data_limit = 0` (unlimited
  traffic); PasarGuard has no per-plan user-count enforcement from the bot side.
- Plans created before this change have no duration (`duration_days` is null → no expiry
  in the panel) until you edit them in «پلن‌ها»; seeded plans default to 30 days.
- If delivery fails after the panel user was created, retrying does not create or modify
  the panel user again — it only re-fetches the link and resends the message (so the
  customer may already have received the link if the Telegram error was ambiguous).
- Credentials entered in the «پنل PasarGuard» tab are stored in SQLite
  (`panel_settings`); prefer `.env` and restrict permissions on the DB and `.env` files.
- The bot's own admin `/admin` commands (broadcast, wallet, ban) are unchanged; order
  approval/provisioning is available from the web panel «سفارش‌ها» tab and the Telegram
  order-notification buttons.
- `qrcode` (plus Pillow) is now required and must be installed via `requirements.txt`.

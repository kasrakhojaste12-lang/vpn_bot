# -*- coding: utf-8 -*-
"""
لایه دیتابیس ربات با استفاده از aiosqlite (async SQLite)

جداول:
    users        -> اطلاعات کاربران، موجودی کیف پول، تعداد دعوت و ...
    transactions -> تاریخچه تراکنش‌های شارژ کیف پول و خرید سرویس
"""
import aiosqlite
import json
import re
import time
from datetime import datetime
from config import DB_NAME, SUPPORT_USERNAME
import config
import panel_username as panel_naming

_PLAN_JSON = """json_object('plan_key', plan_key, 'price', price, 'title', title,
                           'type', type, 'volume_gb', volume_gb, 'users', users,
                           'duration_days', duration_days)"""
DISCOUNT_RESERVATION_TTL = 30 * 60

# ===================== مقداردهی اولیه دیتابیس =====================

async def init_db():
    """ساخت جداول در صورت عدم وجود - باید هنگام استارت ربات فراخوانی شود"""
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute("BEGIN IMMEDIATE")
        previous = await db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        existing_tables = {row[0] for row in await previous.fetchall()}
        await db.execute("""
            CREATE TABLE IF NOT EXISTS users (
                telegram_id     INTEGER PRIMARY KEY,
                username        TEXT,
                first_name      TEXT,
                wallet_balance  INTEGER DEFAULT 0,
                invite_count    INTEGER DEFAULT 0,
                referred_by     INTEGER,
                is_banned       INTEGER DEFAULT 0,
                membership_verified    INTEGER NOT NULL DEFAULT 0,
                membership_verified_at TEXT,
                created_at      TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS referral_rewards (
                invitee_id INTEGER PRIMARY KEY,
                inviter_id INTEGER NOT NULL,
                notified INTEGER NOT NULL DEFAULT 0,
                delivered INTEGER NOT NULL DEFAULT 0
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS transactions (
                id                INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id           INTEGER NOT NULL,
                amount            INTEGER NOT NULL,
                type              TEXT NOT NULL,   -- 'charge' | 'purchase'
                status            TEXT NOT NULL,   -- 'pending' | 'approved' | 'rejected' | 'awaiting_delivery' | 'delivered'
                receipt_photo_id  TEXT,
                plan_key          TEXT,
                payment_method    TEXT,           -- wallet | receipt
                approval_mode     TEXT,           -- auto | manual
                auto_approved_at  INTEGER DEFAULT 0,
                approved_by       TEXT,
                refund_reason     TEXT,
                refunded_by       TEXT,
                idempotency_key   TEXT,
                created_at        TEXT DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (user_id) REFERENCES users (telegram_id)
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS plans (
                plan_key      TEXT PRIMARY KEY,
                title         TEXT NOT NULL,
                price         INTEGER NOT NULL,
                type          TEXT NOT NULL,
                volume_gb     INTEGER,
                users         INTEGER,
                duration_days INTEGER
            )
        """)
        # ---------- منوی داینامیک (قابل مدیریت از پنل وب) ----------
        await db.execute("""
            CREATE TABLE IF NOT EXISTS menu_items (
                id             INTEGER PRIMARY KEY AUTOINCREMENT,
                parent_id      INTEGER REFERENCES menu_items(id) ON DELETE CASCADE,
                label          TEXT NOT NULL,
                color          TEXT NOT NULL DEFAULT 'default',
                action_type    TEXT NOT NULL DEFAULT 'text',
                response_text  TEXT NOT NULL DEFAULT '',
                action_key     TEXT,
                url            TEXT,
                new_row        INTEGER NOT NULL DEFAULT 1,
                sort_order     INTEGER NOT NULL DEFAULT 0,
                is_active      INTEGER NOT NULL DEFAULT 1,
                legacy_key     TEXT,
                created_at     TEXT DEFAULT CURRENT_TIMESTAMP,
                updated_at     TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)
        await db.execute("CREATE INDEX IF NOT EXISTS idx_menu_items_parent ON menu_items(parent_id, sort_order)")
        # ارتقای دیتابیس‌های ساخته‌شده با نسخه قبلی (افزودن ستون‌های جدید)
        await _ensure_column(db, "menu_items", "legacy_key", "TEXT")
        await _ensure_column(db, "plans", "duration_days", "INTEGER")

        # ---------- متن‌های ثابت ربات ----------
        await db.execute("""
            CREATE TABLE IF NOT EXISTS bot_texts (
                key         TEXT PRIMARY KEY,
                value       TEXT NOT NULL,
                description TEXT,
                updated_at  TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # ---------- احراز هویت پنل مدیریت ----------
        await db.execute("""
            CREATE TABLE IF NOT EXISTS admin_users (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                username      TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                created_at    TEXT DEFAULT CURRENT_TIMESTAMP,
                updated_at    TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS admin_sessions (
                token_hash TEXT PRIMARY KEY,
                user_id    INTEGER NOT NULL,
                csrf_token TEXT NOT NULL,
                created_at INTEGER NOT NULL,
                expires_at INTEGER NOT NULL,
                ip         TEXT,
                user_agent TEXT,
                FOREIGN KEY (user_id) REFERENCES admin_users(id) ON DELETE CASCADE
            )
        """)

        # ---------- یکپارچه‌سازی با پنل PasarGuard ----------
        # نگاشت سفارش ↔ کاربر تلگرام ↔ کاربر پنل؛ UNIQUE(transaction_id) برای جلوگیری از
        # ساخت دوباره کاربر پنل برای یک سفارش (idempotency).
        await db.execute("""
            CREATE TABLE IF NOT EXISTS provisioned_services (
                id               INTEGER PRIMARY KEY AUTOINCREMENT,
                transaction_id   INTEGER NOT NULL UNIQUE,
                user_id          INTEGER NOT NULL,
                panel_username   TEXT NOT NULL,
                action           TEXT NOT NULL DEFAULT 'create',   -- create | extend
                status           TEXT NOT NULL DEFAULT 'pending',  -- pending | provisioned | failed
                applied          INTEGER NOT NULL DEFAULT 0,       -- 1 = create/modify در پنل انجام شده
                subscription_url TEXT,
                config_links     TEXT,                              -- JSON array
                data_limit_bytes INTEGER,
                expire_at        INTEGER,                           -- unix seconds (0 = بدون انقضا)
                panel_user_id    INTEGER,
                attempts         INTEGER NOT NULL DEFAULT 0,
                last_error       TEXT,
                customer_notified INTEGER NOT NULL DEFAULT 0,
                next_retry_at    INTEGER,
                created_at       TEXT DEFAULT CURRENT_TIMESTAMP,
                updated_at       TEXT DEFAULT CURRENT_TIMESTAMP,
                provisioned_at   TEXT
            )
        """)
        # Save both sides of a PUT. A timed-out response is not proof the panel did nothing.
        columns = await db.execute("PRAGMA table_info(provisioned_services)")
        if 'prior_limit' not in {row[1] for row in await columns.fetchall()}:
            # Old extensions saved a target but no baseline. The panel may have applied it.
            await db.execute("ALTER TABLE provisioned_services ADD COLUMN prior_limit INTEGER")
            await db.execute(
                """UPDATE provisioned_services SET status='uncertain'
                   WHERE action='extend' AND applied=0 AND data_limit_bytes IS NOT NULL
                     AND expire_at IS NOT NULL AND status IN ('failed', 'pending')"""
            )
        await _ensure_column(db, "provisioned_services", "prior_expire", "INTEGER")
        await _ensure_column(db, "provisioned_services", "applied_seq", "INTEGER")
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_service_apply_order ON provisioned_services(applied_seq)"
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_provisioned_services_user ON provisioned_services(user_id, id)"
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_provisioned_services_panel ON provisioned_services(panel_username)"
        )
        # ---------- تاریخچه/audit سفارش‌ها (ثبت auto/manual/refund/...) ----------
        await db.execute("""
            CREATE TABLE IF NOT EXISTS order_history (
                id             INTEGER PRIMARY KEY AUTOINCREMENT,
                transaction_id INTEGER NOT NULL,
                event          TEXT NOT NULL,
                actor_type     TEXT NOT NULL DEFAULT 'system',  -- auto | admin | system | user
                actor_id       INTEGER,
                actor_username TEXT,
                detail         TEXT,
                created_at     TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_order_history_tx ON order_history(transaction_id, id)"
        )
        # پیام‌های اعلان ادمین برای هر سفارش تا پس از بازپرداخت/تایید قابل ویرایش باشند
        await db.execute("""
            CREATE TABLE IF NOT EXISTS admin_order_messages (
                id             INTEGER PRIMARY KEY AUTOINCREMENT,
                transaction_id INTEGER NOT NULL,
                admin_id       INTEGER NOT NULL,
                message_id     INTEGER NOT NULL,
                kind           TEXT NOT NULL DEFAULT 'new_purchase',
                created_at     TEXT DEFAULT CURRENT_TIMESTAMP,
                updated_at     TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_admin_order_messages_tx ON admin_order_messages(transaction_id)"
        )
        # تنظیمات پنل PasarGuard (بازنویسی مقادیر .env از پنل وب؛ فقط یک ردیف id=1)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS panel_settings (
                id         INTEGER PRIMARY KEY CHECK (id = 1),
                url        TEXT,
                username   TEXT,
                password   TEXT,
                api_key    TEXT,
                auth_mode  TEXT,
                group_ids  TEXT,
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # ---------- تنظیمات عمومی ربات/پنل (کلید-مقدار) ----------
        await db.execute("""
            CREATE TABLE IF NOT EXISTS app_settings (
                key        TEXT PRIMARY KEY,
                value      TEXT,
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # ---------- وضعیت اعلان‌های سرویس (کمبود حجم / نزدیک انقضا) ----------
        await db.execute("""
            CREATE TABLE IF NOT EXISTS service_notifications (
                panel_username        TEXT PRIMARY KEY,
                user_id               INTEGER NOT NULL,
                low_volume_sent       INTEGER NOT NULL DEFAULT 0,
                critical_volume_sent  INTEGER NOT NULL DEFAULT 0,
                expiry_sent           INTEGER NOT NULL DEFAULT 0,
                critical_expiry_sent  INTEGER NOT NULL DEFAULT 0,
                expired_sent          INTEGER NOT NULL DEFAULT 0,
                exhausted_sent        INTEGER NOT NULL DEFAULT 0,
                ended_sent            INTEGER NOT NULL DEFAULT 0,
                last_data_limit       INTEGER,
                last_expire           INTEGER,
                updated_at            TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_service_notifications_user "
            "ON service_notifications(user_id)"
        )

        # ---------- نامی که مشتری در Mini App روی سرویسش می‌گذارد ----------
        await db.execute("""
            CREATE TABLE IF NOT EXISTS service_names (
                panel_username TEXT PRIMARY KEY,
                name           TEXT NOT NULL
            )
        """)

        # ---------- تست رایگان (Trial) ----------
        await db.execute("""
            CREATE TABLE IF NOT EXISTS trials (
                telegram_id        INTEGER PRIMARY KEY,
                panel_username     TEXT NOT NULL UNIQUE,
                status             TEXT NOT NULL DEFAULT 'processing', -- processing | active | failed
                delivered          INTEGER NOT NULL DEFAULT 0,
                data_limit_bytes   INTEGER NOT NULL DEFAULT 0,
                duration_hours     INTEGER NOT NULL DEFAULT 0,
                connection_limit   INTEGER NOT NULL DEFAULT 2,
                expire_at          INTEGER,
                subscription_url   TEXT,
                config_links       TEXT,
                panel_user_id      INTEGER,
                error              TEXT,
                created_at         TEXT DEFAULT CURRENT_TIMESTAMP,
                updated_at         TEXT DEFAULT CURRENT_TIMESTAMP,
                provisioned_at     TEXT
            )
        """)

        # ---------- رزرو نام کاربری پنل (جلوگیری از تداخل هم‌زمان نام‌ها) ----------
        await db.execute("""
            CREATE TABLE IF NOT EXISTS panel_username_reservations (
                username       TEXT PRIMARY KEY,
                user_id        INTEGER NOT NULL,
                transaction_id INTEGER,
                kind           TEXT NOT NULL DEFAULT 'paid'
                               CHECK (kind IN ('paid', 'trial')),
                created_at     TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_panel_username_reservations_user "
            "ON panel_username_reservations(user_id, kind)"
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_panel_username_reservations_tx "
            "ON panel_username_reservations(transaction_id)"
        )

        # ---------- کدهای تخفیف ----------
        await db.execute("""
            CREATE TABLE IF NOT EXISTS discount_codes (
                id             INTEGER PRIMARY KEY AUTOINCREMENT,
                code           TEXT NOT NULL,
                code_norm      TEXT NOT NULL UNIQUE,
                percent        INTEGER NOT NULL,
                max_uses       INTEGER,
                per_user_limit INTEGER NOT NULL DEFAULT 1,
                expires_at     INTEGER,
                allowed_plans  TEXT,
                is_active      INTEGER NOT NULL DEFAULT 1,
                created_at     TEXT DEFAULT CURRENT_TIMESTAMP,
                updated_at     TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS discount_redemptions (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                code_id         INTEGER NOT NULL,
                code            TEXT NOT NULL,
                user_id         INTEGER NOT NULL,
                plan_key        TEXT,
                transaction_id  INTEGER,
                status          TEXT NOT NULL DEFAULT 'reserved',  -- reserved | used | released
                original_amount INTEGER NOT NULL DEFAULT 0,
                discount_amount INTEGER NOT NULL DEFAULT 0,
                final_amount    INTEGER NOT NULL DEFAULT 0,
                created_at      TEXT DEFAULT CURRENT_TIMESTAMP,
                updated_at      TEXT DEFAULT CURRENT_TIMESTAMP,
                used_at         TEXT
            )
        """)
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_discount_redemptions_code ON discount_redemptions(code_id, status)"
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_discount_redemptions_user ON discount_redemptions(user_id, code_id, status)"
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_discount_redemptions_tx ON discount_redemptions(transaction_id)"
        )

        # ---------- پیام همگانی (Broadcast) ----------
        await db.execute("""
            CREATE TABLE IF NOT EXISTS broadcasts (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                admin_id      INTEGER,
                admin_username TEXT,
                content_type  TEXT NOT NULL DEFAULT 'text',   -- text | photo
                text          TEXT NOT NULL DEFAULT '',
                photo_id      TEXT,
                parse_mode    TEXT,                           -- HTML | MarkdownV2 | NULL
                audience      TEXT NOT NULL DEFAULT 'all',    -- all | active | no_service | expiring
                target_count  INTEGER NOT NULL DEFAULT 0,
                sent_count    INTEGER NOT NULL DEFAULT 0,
                failed_count  INTEGER NOT NULL DEFAULT 0,
                blocked_count INTEGER NOT NULL DEFAULT 0,
                status        TEXT NOT NULL DEFAULT 'pending', -- pending | running | completed | failed
                error         TEXT,
                created_at    TEXT DEFAULT CURRENT_TIMESTAMP,
                started_at    TEXT,
                finished_at   TEXT
            )
        """)

        # ---------- کیف پول: رزرو/هولد و دفتر تراکنش‌های کیف پول ----------
        await db.execute("""
            CREATE TABLE IF NOT EXISTS wallet_holds (
                id             INTEGER PRIMARY KEY AUTOINCREMENT,
                transaction_id INTEGER NOT NULL,
                user_id        INTEGER NOT NULL,
                amount         INTEGER NOT NULL DEFAULT 0,
                status         TEXT NOT NULL DEFAULT 'active',  -- active | captured | released
                created_at     TEXT DEFAULT CURRENT_TIMESTAMP,
                updated_at     TEXT DEFAULT CURRENT_TIMESTAMP,
                captured_at    TEXT,
                released_at    TEXT
            )
        """)
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_wallet_holds_user ON wallet_holds(user_id, status)"
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_wallet_holds_tx ON wallet_holds(transaction_id, status)"
        )
        await db.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_wallet_holds_active_tx "
            "ON wallet_holds(transaction_id) WHERE status = 'active'"
        )
        await db.execute("""
            CREATE TABLE IF NOT EXISTS wallet_ledger (
                id             INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id        INTEGER NOT NULL,
                type           TEXT NOT NULL,
                amount         INTEGER NOT NULL DEFAULT 0,
                hold_amount    INTEGER NOT NULL DEFAULT 0,
                balance_after  INTEGER NOT NULL DEFAULT 0,
                available_after INTEGER NOT NULL DEFAULT 0,
                transaction_id INTEGER,
                description    TEXT,
                created_at     TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_wallet_ledger_user ON wallet_ledger(user_id, id)"
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_wallet_ledger_tx ON wallet_ledger(transaction_id)"
        )

        # ---------- ارتقای جداول موجود (بدون آسیب به داده‌های قبلی) ----------
        await _ensure_column(db, "users", "bot_blocked", "INTEGER NOT NULL DEFAULT 0")
        await _ensure_column(db, "users", "bot_blocked_reason", "TEXT")
        await _ensure_column(db, "users", "bot_blocked_at", "TEXT")
        await _ensure_column(db, "users", "membership_verified", "INTEGER NOT NULL DEFAULT 0")
        await _ensure_column(db, "users", "membership_verified_at", "TEXT")
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_users_membership_verified ON users(membership_verified)"
        )
        await _ensure_column(db, "transactions", "original_amount", "INTEGER")
        await _ensure_column(db, "transactions", "discount_code", "TEXT")
        await _ensure_column(db, "transactions", "discount_amount", "INTEGER DEFAULT 0")
        await _ensure_column(db, "transactions", "payment_state", "TEXT")
        await _ensure_column(db, "transactions", "refunded_at", "TEXT")
        await _ensure_column(db, "transactions", "refund_amount", "INTEGER DEFAULT 0")
        await _ensure_column(db, "transactions", "reject_reason", "TEXT")
        await _ensure_column(db, "transactions", "payment_method", "TEXT")
        await _ensure_column(db, "transactions", "approval_mode", "TEXT")
        await _ensure_column(db, "transactions", "auto_approved_at", "INTEGER DEFAULT 0")
        await _ensure_column(db, "transactions", "approved_by", "TEXT")
        await _ensure_column(db, "transactions", "idempotency_key", "TEXT")
        await _ensure_column(db, "transactions", "plan_snapshot", "TEXT")
        await _ensure_column(db, "transactions", "renewal_username", "TEXT")
        await _ensure_column(db, "transactions", "renewal_source_id", "INTEGER")
        await db.execute("""
            CREATE TABLE IF NOT EXISTS cancelled_checkout_keys (
                user_id INTEGER NOT NULL,
                idempotency_key TEXT NOT NULL,
                PRIMARY KEY (user_id, idempotency_key)
            ) WITHOUT ROWID
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS pending_purchases (
                id                INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id           INTEGER NOT NULL UNIQUE,
                plan_key          TEXT NOT NULL,
                discount_code     TEXT,
                shortage_amount   INTEGER NOT NULL DEFAULT 0,
                checkout_token    TEXT,
                expires_at        INTEGER NOT NULL,
                created_at        TEXT DEFAULT CURRENT_TIMESTAMP,
                updated_at        TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_pending_purchases_expires "
            "ON pending_purchases(expires_at)"
        )
        await db.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_transactions_user_idempotency "
            "ON transactions(user_id, idempotency_key) "
            "WHERE idempotency_key IS NOT NULL AND TRIM(idempotency_key) != ''"
        )
        await _ensure_column(db, "transactions", "refund_reason", "TEXT")
        await _ensure_column(db, "transactions", "refunded_by", "TEXT")
        # Order terms for custom-volume orders (also kept immutably in plan_snapshot)
        await _ensure_column(db, "transactions", "plan_type", "TEXT")
        await _ensure_column(db, "transactions", "volume_gb", "INTEGER")
        await _ensure_column(db, "transactions", "price_per_gb", "INTEGER")
        # Chosen custom volume / quoted price for pending purchases after insufficient balance
        await _ensure_column(db, "pending_purchases", "custom_volume_gb", "INTEGER")
        await _ensure_column(db, "pending_purchases", "custom_price_per_gb", "INTEGER")
        await _ensure_column(db, "pending_purchases", "custom_price", "INTEGER")
        # ارتقای جدول اعلان سرویس: پرچم اعلان «پایان سرویس» (paid + trial)
        # اگر ردیف‌های قبلی اعلان انقضا/پایان حجم گرفته‌اند، ended_sent=1 تا پیام تکراری نیاید.
        await _migrate_service_notification_ended(db)
        # سفارش‌های خرید قدیمی که با منطق قبلی از کیف پول کسر شده‌اند «legacy_charged» علامت می‌خورند
        # تا در جریان جدید (هولد/کسر هنگام تحویل) دوباره از کاربر کسر نشود.
        await db.execute(
            """UPDATE transactions
               SET payment_state = 'legacy_charged'
               WHERE type = 'purchase' AND payment_state IS NULL"""
        )
        # تعیین روش پرداخت سفارش‌های قدیمی: فیش/کارت‌به‌کارت در صورت وجود عکس فیش، در غیر این صورت کیف پول
        await db.execute(
            """UPDATE transactions
               SET payment_method = CASE
                       WHEN receipt_photo_id IS NOT NULL AND TRIM(receipt_photo_id) != '' THEN 'receipt'
                       ELSE 'wallet'
                   END
               WHERE type = 'purchase' AND (payment_method IS NULL OR TRIM(payment_method) = '')"""
        )
        # Only seed a new table. An admin may intentionally empty the catalog.
        if "plans" not in existing_tables:
            from config import PLANS
            for key, plan in PLANS.items():
                await db.execute(
                    """INSERT INTO plans (plan_key, title, price, type, volume_gb, users, duration_days)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (
                        key,
                        plan["title"],
                        plan["price"],
                        plan["type"],
                        plan.get("volume_gb"),
                        plan.get("users"),
                        plan.get("duration_days"),
                    ),
                )

        # Existing open orders have no historical terms. Preserve the last known plan
        # before any further edits, leaving missing plans for explicit review.
        await db.execute(
            f"""UPDATE transactions SET plan_snapshot = COALESCE((
                    SELECT {_PLAN_JSON} FROM plans WHERE plan_key = transactions.plan_key
                ), 'null') WHERE type = 'purchase' AND plan_snapshot IS NULL
                  AND status IN ('awaiting_delivery', 'approved', 'failed')"""
        )

        # Seed/migrate dynamic menu & bot texts with the values that were previously hardcoded.
        from defaults import get_default_texts, get_default_menu_items, migrate_refund_texts

        for key, (value, description) in get_default_texts().items():
            await db.execute(
                "INSERT OR IGNORE INTO bot_texts (key, value, description) VALUES (?, ?, ?)",
                (key, value, description),
            )

        await migrate_refund_texts(db)
        cursor = await db.execute("SELECT COUNT(*) FROM menu_items")
        menu_count = (await cursor.fetchone())[0]
        if menu_count == 0:
            await _insert_default_menu_tree(db, get_default_menu_items())
        else:
            # ارتقای منوی نسخه اول (فقط منوی اصلی) به درخت کامل و قابل ویرایش در همه سطوح
            await _migrate_menu_v2(db)
        # برچسب‌گذاری گزینه‌های منوی پیش‌فرضی که دستور مستقیم دارند (مثل /support)
        await _migrate_command_menu_keys(db)
        await _migrate_flow_buttons(db)
        await _migrate_custom_volume_menu(db)
        await _migrate_panel_username_reservations(db)
        if "trials" not in existing_tables:
            await _migrate_trial_menu_item(db)
        await db.commit()


# ===================== Seed / Migration helpers =====================

async def _ensure_column(conn, table: str, column: str, definition: str) -> None:
    cursor = await conn.execute(f"PRAGMA table_info({table})")
    rows = await cursor.fetchall()
    columns = {row[1] for row in rows}
    if column not in columns:
        await conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


async def _migrate_service_notification_ended(conn) -> None:
    """افزودن ستون ended_sent به جدول اعلان‌ها (idempotent) + backfill عدم تکرار پیام."""
    cursor = await conn.execute("PRAGMA table_info(service_notifications)")
    rows = await cursor.fetchall()
    columns = {row[1] for row in rows}
    if "ended_sent" not in columns:
        await conn.execute(
            "ALTER TABLE service_notifications ADD COLUMN ended_sent INTEGER NOT NULL DEFAULT 0"
        )
        await conn.execute(
            """UPDATE service_notifications
               SET ended_sent = 1
               WHERE expired_sent = 1 OR exhausted_sent = 1"""
        )


async def _insert_default_menu_tree(conn, items: list[dict], parent_id: int | None = None,
                                    keys: dict | None = None, pending: list | None = None) -> dict:
    """درج بازگشتی درخت منوی پیش‌فرض؛ ارجاع‌های @item:<key> بعد از درج به id واقعی تبدیل می‌شوند."""
    if keys is None:
        keys = {}
    if pending is None:
        pending = []
    for index, item in enumerate(items):
        action_key = item.get("action_key")
        is_ref = isinstance(action_key, str) and action_key.startswith("@item:")
        cursor = await conn.execute(
            """INSERT INTO menu_items
               (parent_id, label, color, action_type, response_text, action_key, url,
                new_row, sort_order, is_active, legacy_key)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                parent_id,
                item["label"],
                item.get("color", "default"),
                item["action_type"],
                item.get("response_text", ""),
                None if is_ref else action_key,
                item.get("url", ""),
                int(item.get("new_row", 1)),
                index,
                int(item.get("is_active", 1)),
                item.get("legacy_key"),
            ),
        )
        item_id = cursor.lastrowid
        if is_ref:
            pending.append((item_id, action_key[len("@item:"):]))
        if item.get("key"):
            keys[item["key"]] = item_id
        if item.get("children"):
            await _insert_default_menu_tree(conn, item["children"], item_id, keys, pending)
    if parent_id is None:
        for ref_id, ref_key in pending:
            if ref_key in keys:
                await conn.execute(
                    "UPDATE menu_items SET action_key = ? WHERE id = ?", (str(keys[ref_key]), ref_id)
                )
    return keys


async def _migrate_menu_v2(conn) -> None:
    """ارتقای دیتابیس نسخه اول منوی داینامیک (فقط منوی اصلی هاردکد‌شده در DB) به درخت کامل.

    تغییرات کاربر در نسخه اول (متن‌ها، عنوان دسته‌ها، ترتیب/رنگ/فعال‌بودن گزینه‌های اصلی)
    حفظ می‌شوند و گزینه‌های ساخته‌شده توسط کاربر دست‌نخورده می‌مانند. کاملاً idempotent است.
    """
    from defaults import (
        OBSOLETE_TEXT_KEYS,
        default_buy_categories_text,
        default_category_header_text,
        default_invite_text,
        default_plan_summary_text,
        default_wallet_balance_text,
    )

    previous_row_factory = conn.row_factory
    conn.row_factory = aiosqlite.Row
    try:
        cursor = await conn.execute("SELECT key, value FROM bot_texts")
        texts = {row["key"]: row["value"] for row in await cursor.fetchall()}

        async def children_count(pid: int) -> int:
            c = await conn.execute("SELECT COUNT(*) FROM menu_items WHERE parent_id = ?", (pid,))
            return (await c.fetchone())[0]

        async def next_sort(pid: int | None) -> int:
            if pid is None:
                c = await conn.execute(
                    "SELECT COALESCE(MAX(sort_order), -1) FROM menu_items WHERE parent_id IS NULL"
                )
            else:
                c = await conn.execute(
                    "SELECT COALESCE(MAX(sort_order), -1) FROM menu_items WHERE parent_id = ?", (pid,)
                )
            return (await c.fetchone())[0] + 1

        async def insert(parent_id, label, action_type, response_text, action_key, sort_order):
            c = await conn.execute(
                """INSERT INTO menu_items
                   (parent_id, label, color, action_type, response_text, action_key, url,
                    new_row, sort_order, is_active, legacy_key)
                   VALUES (?, ?, 'default', ?, ?, ?, '', 1, ?, 1, NULL)""",
                (parent_id, label, action_type, response_text, action_key, sort_order),
            )
            return c.lastrowid

        # 1) «خرید سرویس»: builtin menu_buy -> زیرمنو + دسته‌های پلن
        cursor = await conn.execute(
            "SELECT id FROM menu_items WHERE action_type = 'builtin' AND action_key = 'menu_buy' AND legacy_key IS NULL ORDER BY id"
        )
        buy_rows = [row["id"] for row in await cursor.fetchall()]
        buy_text = texts.get("buy_categories_text", default_buy_categories_text())
        header_text = texts.get("buy_category_header", default_category_header_text())
        header_text = header_text.replace("{category}", "{category_title}")
        cat_labels = [
            ("unlimited", texts.get("category_unlimited", "نامگذاری")),
            ("volume", texts.get("category_volume", "حجمی")),
            ("special", texts.get("category_special", "پیشنهاد ویژه")),
        ]
        first_buy_id = None
        for buy_id in buy_rows:
            await conn.execute(
                """UPDATE menu_items
                   SET action_type = 'submenu', action_key = NULL, response_text = ?,
                       legacy_key = 'menu_buy', updated_at = CURRENT_TIMESTAMP
                   WHERE id = ?""",
                (buy_text, buy_id),
            )
            if first_buy_id is None:
                first_buy_id = buy_id
            if await children_count(buy_id) == 0:
                for idx, (cat_key, cat_label) in enumerate(cat_labels):
                    await insert(buy_id, cat_label, "plan_list", header_text, cat_key, idx)

        # 2) گروه سیستمی «صفحه تأیید خرید» (فقط یک نمونه در کل دیتابیس)
        cursor = await conn.execute("SELECT id FROM menu_items WHERE action_type = 'purchase_confirm' LIMIT 1")
        has_flow = (await cursor.fetchone()) is not None
        if not has_flow:
            flow_sort = await next_sort(first_buy_id) if first_buy_id is not None else 0
            flow_id = await insert(
                first_buy_id,
                "🧾 صفحه تأیید خرید",
                "purchase_confirm",
                texts.get("plan_summary_text", default_plan_summary_text()),
                None,
                flow_sort,
            )
            await insert(flow_id, "✅ تایید و پرداخت از کیف پول", "confirm_purchase", "", None, 0)
            await insert(flow_id, "🔙 انصراف", "goto", "", str(first_buy_id or 0), 1)

        # 3) «کیف پول + شارژ»: builtin menu_wallet -> زیرمنو + دکمه شارژ
        cursor = await conn.execute(
            "SELECT id FROM menu_items WHERE action_type = 'builtin' AND action_key = 'menu_wallet' AND legacy_key IS NULL ORDER BY id"
        )
        wallet_rows = [row["id"] for row in await cursor.fetchall()]
        wallet_text = texts.get("wallet_balance_text", default_wallet_balance_text())
        charge_label = texts.get("btn_charge_wallet", "💳 شارژ کیف پول")
        for wallet_id in wallet_rows:
            await conn.execute(
                """UPDATE menu_items
                   SET action_type = 'submenu', action_key = NULL, response_text = ?,
                       legacy_key = 'menu_wallet', updated_at = CURRENT_TIMESTAMP
                   WHERE id = ?""",
                (wallet_text, wallet_id),
            )
            if await children_count(wallet_id) == 0:
                await insert(wallet_id, charge_label, "builtin", "", "start_charge", 0)

        # 4) «دعوت دوستان»: builtin menu_invite -> گزینه متنی با الگوی قابل ویرایش
        cursor = await conn.execute(
            "SELECT id FROM menu_items WHERE action_type = 'builtin' AND action_key = 'menu_invite' AND legacy_key IS NULL ORDER BY id"
        )
        invite_rows = [row["id"] for row in await cursor.fetchall()]
        invite_text = texts.get("invite_text", default_invite_text())
        for invite_id in invite_rows:
            await conn.execute(
                """UPDATE menu_items
                   SET action_type = 'text', action_key = NULL, response_text = ?,
                       legacy_key = 'menu_invite', updated_at = CURRENT_TIMESTAMP
                   WHERE id = ?""",
                (invite_text, invite_id),
            )

        # 5) کلیدهای متنی قدیمی که محتوایشان به پاسخ گزینه‌های منو منتقل شد
        for key in OBSOLETE_TEXT_KEYS:
            await conn.execute("DELETE FROM bot_texts WHERE key = ?", (key,))
    finally:
        conn.row_factory = previous_row_factory


async def _migrate_flow_buttons(conn) -> None:
    """یک‌بار ارتقای دکمه‌های صفحه تأیید خرید: افزودن دکمه‌های کد تخفیف و شارژ
    کمبود موجودی به‌صورت آیتم‌های منو، تبدیل دکمه قدیمی شارژ (builtin) به آیتم
    قابل ویرایش، و حذف جمله قدیمی «شارژ کیف پول» از متن صفحه.

    تنظیمات و برچسب/رنگ/ترتیب سفارشی موجود حفظ می‌شود و اجرای دوباره بی‌اثر است.
    """
    cursor = await conn.execute(
        "SELECT value FROM app_settings WHERE key = 'migration_flow_buttons_v1'"
    )
    row = await cursor.fetchone()
    if row and str(row[0]) == "1":
        return

    previous_row_factory = conn.row_factory
    conn.row_factory = aiosqlite.Row
    try:
        cursor = await conn.execute(
            """SELECT * FROM menu_items
               WHERE action_type = 'purchase_confirm'
               ORDER BY is_active DESC, id LIMIT 1"""
        )
        flow = await cursor.fetchone()
        if flow is None:
            return
        flow_id = int(flow["id"])

        # حذف جمله قدیمی راهنمای شارژ از متن خلاصه خرید (فقط همین متن مشخص)
        old_text = flow["response_text"] or ""
        old_sentence = "اگر موجودی کیف پول کافی نیست از قسمت شارژ کیف پول، حساب خودتو شارژ کن!"
        if old_sentence in old_text:
            new_text = re.sub(r"\n{3,}", "\n\n", old_text.replace(old_sentence, "")).strip()
            await conn.execute(
                "UPDATE menu_items SET response_text = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (new_text, flow_id),
            )

        cursor = await conn.execute(
            "SELECT * FROM menu_items WHERE parent_id = ? ORDER BY sort_order, id",
            (flow_id,),
        )
        children = [dict(r) for r in await cursor.fetchall()]

        # تبدیل دکمه قدیمی «شارژ کیف پول» (builtin/start_charge) به آیتم مخصوص کمبود موجودی
        for child in children:
            if child["action_type"] == "builtin" and child["action_key"] == "start_charge":
                label = (child["label"] or "").strip()
                if label == "شارژ کیف پول":
                    label = "💳 شارژ کیف پول"
                await conn.execute(
                    """UPDATE menu_items
                       SET action_type = 'wallet_topup', action_key = NULL, label = ?,
                           response_text = '', updated_at = CURRENT_TIMESTAMP
                       WHERE id = ?""",
                    (label, child["id"]),
                )
                child["action_type"] = "wallet_topup"
                child["action_key"] = None
                child["label"] = label
                child["response_text"] = ""

        async def current_text(key: str, fallback: str) -> str:
            c = await conn.execute("SELECT value FROM bot_texts WHERE key = ?", (key,))
            r = await c.fetchone()
            value = (r[0] if r else None) or ""
            return value.strip() or fallback

        apply_label = await current_text("btn_apply_discount", "🏷 کد تخفیف")
        remove_label = await current_text("btn_remove_discount", "❌ حذف کد تخفیف")

        confirm_idx = next(
            (i for i, c in enumerate(children) if c["action_type"] == "confirm_purchase"), -1
        )

        async def add_child(action_type: str, label: str, response_text: str, pos: int) -> None:
            c = await conn.execute(
                """INSERT INTO menu_items
                   (parent_id, label, color, action_type, response_text, action_key, url,
                    new_row, sort_order, is_active)
                   VALUES (?, ?, 'default', ?, ?, NULL, '', 1, ?, 1)""",
                (flow_id, label, action_type, response_text, pos),
            )
            item = {
                "id": c.lastrowid, "parent_id": flow_id, "label": label,
                "color": "default", "action_type": action_type,
                "response_text": response_text, "action_key": None, "url": "",
                "new_row": 1, "sort_order": pos, "is_active": 1,
            }
            children.insert(pos, item)

        has_topup = any(c["action_type"] == "wallet_topup" for c in children)
        if not has_topup:
            pos = confirm_idx + 1 if confirm_idx >= 0 else len(children)
            await add_child("wallet_topup", "💳 شارژ کیف پول", "", pos)

        has_discount = any(c["action_type"] == "discount_code" for c in children)
        if not has_discount:
            topup_idx = next(
                (i for i, c in enumerate(children) if c["action_type"] == "wallet_topup"), -1
            )
            if topup_idx >= 0:
                pos = topup_idx + 1
            elif confirm_idx >= 0:
                pos = confirm_idx + 1
            else:
                pos = next(
                    (i for i, c in enumerate(children) if c["action_type"] == "goto"),
                    len(children),
                )
            await add_child("discount_code", apply_label, remove_label, pos)

        # بازنویسی ترتیب فقط برای همین فرزندان (حفظ ترتیب نسبی موجود)
        for idx, child in enumerate(children):
            if int(child.get("sort_order", -1)) != idx:
                await conn.execute(
                    "UPDATE menu_items SET sort_order = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (idx, child["id"]),
                )

        await conn.execute(
            """INSERT INTO app_settings (key, value, updated_at)
               VALUES ('migration_flow_buttons_v1', '1', CURRENT_TIMESTAMP)
               ON CONFLICT(key) DO UPDATE SET
                   value = excluded.value, updated_at = CURRENT_TIMESTAMP"""
        )
    finally:
        conn.row_factory = previous_row_factory


async def _migrate_custom_volume_menu(conn) -> None:
    """افزودن یک‌باره گزینه داینامیک «حجم دلخواه» داخل لیست پلن‌های حجمی (idempotent).

    اگر مدیر بعداً آن را حذف/غیرفعال کند دیگر دوباره ساخته نمی‌شود؛ نشانگر
    migration_custom_volume_v1 فقط پس از بررسی/درج موفق ثبت می‌شود.
    """
    cursor = await conn.execute(
        "SELECT value FROM app_settings WHERE key = 'migration_custom_volume_v1'"
    )
    row = await cursor.fetchone()
    if row and str(row[0]) == "1":
        return
    cursor = await conn.execute(
        """SELECT id FROM menu_items
           WHERE action_type = 'plan_list' AND action_key = 'volume'
           ORDER BY id LIMIT 1"""
    )
    volume_item = await cursor.fetchone()
    if not volume_item:
        # هنوز دسته حجمی ساخته نشده؛ در استارت بعدی دوباره بررسی می‌شود.
        return
    volume_id = int(volume_item[0])
    cursor = await conn.execute(
        "SELECT id FROM menu_items WHERE action_type = 'custom_volume' LIMIT 1"
    )
    existing = await cursor.fetchone()
    if not existing:
        cursor = await conn.execute(
            "SELECT COALESCE(MAX(sort_order), -1) FROM menu_items WHERE parent_id = ?",
            (volume_id,),
        )
        next_order = int((await cursor.fetchone())[0]) + 1
        await conn.execute(
            """INSERT INTO menu_items
               (parent_id, label, color, action_type, response_text, action_key, url,
                new_row, sort_order, is_active)
               VALUES (?, ?, 'default', 'custom_volume', '', NULL, '', 1, ?, 1)""",
            (volume_id, "📏 حجم دلخواه", next_order),
        )
    await conn.execute(
        """INSERT INTO app_settings (key, value, updated_at)
           VALUES ('migration_custom_volume_v1', '1', CURRENT_TIMESTAMP)
           ON CONFLICT(key) DO UPDATE SET
               value = excluded.value, updated_at = CURRENT_TIMESTAMP"""
    )


async def _migrate_command_menu_keys(conn) -> None:
    """برچسب‌گذاری legacy_key گزینه‌های منوی پیش‌فرض برای دستورات ربات (مثل /support).

    دیتابیس‌های قبلی گزینه «پشتیبانی» را بدون legacy_key ساخته بودند؛ این تابع آن را
    یک بار (به‌صورت idempotent) پیدا و برچسب‌گذاری می‌کند تا دستور /support دقیقاً همان
    نمای دکمه منو را نشان دهد، حتی اگر بعداً عنوان/متن آن از پنل تغییر کند.
    """
    from defaults import default_support_text

    cursor = await conn.execute(
        "SELECT id FROM menu_items WHERE legacy_key = 'menu_support' LIMIT 1"
    )
    if await cursor.fetchone() is not None:
        return

    previous_row_factory = conn.row_factory
    conn.row_factory = aiosqlite.Row
    try:
        cursor = await conn.execute(
            """SELECT id, label, response_text FROM menu_items
               WHERE parent_id IS NULL AND action_type = 'text' AND legacy_key IS NULL
               ORDER BY sort_order ASC, id ASC"""
        )
        rows = await cursor.fetchall()
        target = None
        for row in rows:
            if (row["label"] or "").strip() == "🆘 پشتیبانی":
                target = row["id"]
                break
        if target is None:
            default_text = default_support_text().strip()
            support_username = str(SUPPORT_USERNAME or "").strip()
            for row in rows:
                text = (row["response_text"] or "").strip()
                if text == default_text or (support_username and support_username in text):
                    target = row["id"]
                    break
        if target is not None:
            await conn.execute(
                """UPDATE menu_items
                   SET legacy_key = 'menu_support', updated_at = CURRENT_TIMESTAMP
                   WHERE id = ?""",
                (target,),
            )
    finally:
        conn.row_factory = previous_row_factory


async def _migrate_panel_username_reservations(conn) -> None:
    """Backfill reservations for existing paid/trial panel usernames once.

    Existing names are never renamed or modified; the table only records ownership
    so new services never pick a name that an old service already uses.
    """
    cursor = await conn.execute(
        "SELECT value FROM app_settings WHERE key = 'migration_panel_username_reservations_v1'"
    )
    row = await cursor.fetchone()
    if row and str(row[0]) == "1":
        return
    await conn.execute(
        """INSERT OR IGNORE INTO panel_username_reservations
           (username, user_id, transaction_id, kind, created_at)
           SELECT panel_username, user_id, transaction_id, 'paid', created_at
           FROM provisioned_services
           WHERE TRIM(COALESCE(panel_username, '')) != ''
             AND panel_username NOT LIKE 'pending:%'
           ORDER BY CASE WHEN action = 'create' THEN 0 ELSE 1 END, id ASC"""
    )
    await conn.execute(
        """INSERT OR IGNORE INTO panel_username_reservations
           (username, user_id, transaction_id, kind, created_at)
           SELECT panel_username, telegram_id, NULL, 'trial', created_at
           FROM trials
           WHERE TRIM(COALESCE(panel_username, '')) != ''
             AND panel_username NOT LIKE 'pending:%'"""
    )
    await conn.execute(
        """INSERT INTO app_settings (key, value, updated_at)
           VALUES ('migration_panel_username_reservations_v1', '1', CURRENT_TIMESTAMP)
           ON CONFLICT(key) DO UPDATE SET
               value = excluded.value, updated_at = CURRENT_TIMESTAMP"""
    )


async def _migrate_trial_menu_item(conn) -> None:
    """افزودن گزینه داینامیک «دریافت تست» به منوی اصلی در صورت نبودن (idempotent)."""
    cursor = await conn.execute(
        "SELECT id FROM menu_items WHERE action_type = 'builtin' "
        "AND action_key = 'get_trial' LIMIT 1"
    )
    if await cursor.fetchone() is not None:
        return
    cursor = await conn.execute(
        "SELECT COALESCE(MAX(sort_order), -1) FROM menu_items WHERE parent_id IS NULL"
    )
    row = await cursor.fetchone()
    next_order = int(row[0]) + 1 if row and row[0] is not None else 0
    await conn.execute(
        """INSERT INTO menu_items
           (parent_id, label, color, action_type, response_text, action_key, url,
            new_row, sort_order, is_active, legacy_key)
           VALUES (NULL, ?, 'default', 'builtin', '', 'get_trial', '', 1, ?, 1, NULL)""",
        ("🎁 دریافت تست", next_order),
    )


# ===================== توابع مربوط به کاربران =====================

async def get_or_create_user(telegram_id: int, username: str = None,
                              first_name: str = None, referred_by: int = None) -> dict:
    """اگر کاربر وجود ندارد می‌سازد، در غیر این صورت اطلاعات فعلی را برمی‌گرداند"""
    user, _ = await register_new_user(telegram_id, username, first_name, referred_by)
    return user


async def register_new_user(telegram_id: int, username: str = None,
                            first_name: str = None, referred_by: int = None,
                            referral_target: int = 0) -> tuple[dict, bool]:
    """ثبت اتمیک کاربر و برگرداندن (user, is_new).

    با BEGIN IMMEDIATE انجام می‌شود تا دو /start همزمان نتوانند دو بار «کاربر جدید»
    بسازند/اعلان بفرستند.
    """
    async with aiosqlite.connect(DB_NAME, isolation_level=None) as db:
        db.row_factory = aiosqlite.Row
        await db.execute("BEGIN IMMEDIATE")
        try:
            cursor = await db.execute(
                "SELECT * FROM users WHERE telegram_id = ?", (int(telegram_id),)
            )
            row = await cursor.fetchone()
            if row:
                await db.rollback()
                return dict(row), False
            await db.execute(
                """INSERT INTO users (telegram_id, username, first_name, referred_by)
                   VALUES (?, ?, ?, ?)""",
                (int(telegram_id), username, first_name, referred_by),
            )
            if referred_by and referred_by != telegram_id and referral_target > 0:
                await db.execute(
                    """UPDATE users SET invite_count = invite_count + 1
                       WHERE telegram_id = ? AND is_banned = 0""", (referred_by,),
                )
                reward = await db.execute(
                    """UPDATE users SET invite_count = invite_count - ?
                       WHERE telegram_id = ? AND is_banned = 0 AND invite_count >= ?""",
                    (referral_target, referred_by, referral_target),
                )
                if reward.rowcount:
                    await db.execute(
                        "INSERT INTO referral_rewards (invitee_id, inviter_id) VALUES (?, ?)",
                        (telegram_id, referred_by),
                    )
            cursor = await db.execute(
                "SELECT * FROM users WHERE telegram_id = ?", (int(telegram_id),)
            )
            row = await cursor.fetchone()
            await db.commit()
            return dict(row), True
        except Exception:
            await db.rollback()
            raise


async def get_user_count() -> int:
    async with aiosqlite.connect(DB_NAME) as db:
        cursor = await db.execute("SELECT COUNT(*) FROM users")
        row = await cursor.fetchone()
        return int(row[0]) if row else 0


async def get_user(telegram_id: int) -> dict | None:
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            "SELECT * FROM users WHERE telegram_id = ?", (telegram_id,)
        )
        row = await cursor.fetchone()
        return dict(row) if row else None


async def update_user_profile(telegram_id: int, username: str | None = None,
                               first_name: str | None = None, *,
                               update_username: bool = True,
                               update_first_name: bool = False) -> None:
    """Refresh the latest Telegram profile; ownership is always telegram_id."""
    fields = []
    params: list = []
    if update_username:
        fields.append("username = ?")
        params.append(username)
    if update_first_name:
        fields.append("first_name = ?")
        params.append(first_name)
    if not fields:
        return
    params.append(int(telegram_id))
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute(
            f"UPDATE users SET {', '.join(fields)} WHERE telegram_id = ?", params
        )
        await db.commit()


async def update_balance(telegram_id: int, delta: int) -> int:
    """
    مبلغ delta را به موجودی کاربر اضافه می‌کند (برای کسر، عدد منفی بدهید).
    موجودی جدید را برمی‌گرداند.
    """
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute(
            "UPDATE users SET wallet_balance = wallet_balance + ? WHERE telegram_id = ?",
            (delta, telegram_id)
        )
        await db.commit()
        cursor = await db.execute(
            "SELECT wallet_balance FROM users WHERE telegram_id = ?", (telegram_id,)
        )
        row = await cursor.fetchone()
        return row[0] if row else 0


async def debit_wallet(telegram_id: int, amount: int) -> bool:
    """
    کسر atomic از کیف پول: فقط در صورتی کسر می‌کند که موجودی کافی باشد.
    (جلوگیری از موجودی منفی در صورت کلیک دوباره یا درخواست‌های همزمان)
    """
    async with aiosqlite.connect(DB_NAME) as db:
        cursor = await db.execute(
            """UPDATE users SET wallet_balance = wallet_balance - ?
               WHERE telegram_id = ? AND wallet_balance >= ?""",
            (amount, telegram_id, amount)
        )
        await db.commit()
        return cursor.rowcount == 1


async def set_ban_status(telegram_id: int, is_banned: bool):
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute(
            "UPDATE users SET is_banned = ? WHERE telegram_id = ?",
            (1 if is_banned else 0, telegram_id)
        )
        await db.commit()


async def set_user_membership_verified(telegram_id: int, verified: bool) -> None:
    """ثبت آخرین وضعیت تأیید عضویت کانال برای شمارنده کاربران تأییدشده."""
    async with aiosqlite.connect(DB_NAME) as db:
        if verified:
            await db.execute(
                """UPDATE users
                   SET membership_verified = 1,
                       membership_verified_at = CURRENT_TIMESTAMP
                   WHERE telegram_id = ?""",
                (int(telegram_id),),
            )
        else:
            await db.execute(
                """UPDATE users
                   SET membership_verified = 0,
                       membership_verified_at = NULL
                   WHERE telegram_id = ?""",
                (int(telegram_id),),
            )
        await db.commit()


async def get_membership_verified_count() -> int:
    """تعداد کاربرانی که آخرین بررسی عضویت آن‌ها موفق بوده است."""
    async with aiosqlite.connect(DB_NAME) as db:
        cursor = await db.execute(
            "SELECT COUNT(*) FROM users WHERE membership_verified = 1"
        )
        row = await cursor.fetchone()
        return int(row[0]) if row else 0


async def pending_referral_rewards(invitee_id: int | None = None) -> list[dict]:
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            """SELECT invitee_id, inviter_id FROM referral_rewards
               WHERE delivered = 0 AND notified = 0 AND (? IS NULL OR invitee_id = ?)
               ORDER BY invitee_id LIMIT 20""", (invitee_id, invitee_id),
        )
        return [dict(row) for row in await cursor.fetchall()]


async def mark_reward_notified(invitee_id: int):
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute("UPDATE referral_rewards SET notified = 1 WHERE invitee_id = ?", (invitee_id,))
        await db.commit()


async def claim_referral_reward(invitee_id: int, inviter_id: int, *, release=False) -> bool:
    async with aiosqlite.connect(DB_NAME) as db:
        cursor = await db.execute(
            """UPDATE referral_rewards SET delivered = ?
               WHERE invitee_id = ? AND inviter_id = ? AND delivered = ?""",
            (int(not release), invitee_id, inviter_id, int(release)),
        )
        await db.commit()
        return cursor.rowcount == 1


async def clear_bot_blocked(telegram_id: int) -> None:
    """وقتی کاربر دوباره با ربات تعامل می‌کند، نشانهٔ مسدودکردن ربات را پاک می‌کند."""
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute(
            """UPDATE users
               SET bot_blocked = 0, bot_blocked_reason = NULL, bot_blocked_at = NULL
               WHERE telegram_id = ? AND bot_blocked = 1""",
            (telegram_id,),
        )
        await db.commit()


async def mark_bot_blocked(telegram_id: int, reason: str = "blocked") -> None:
    """کاربری که ربات را بلاک/غیرفعال کرده را علامت می‌زند تا در پیام‌های همگانی بعدی نادیده گرفته شود."""
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute(
            """UPDATE users
               SET bot_blocked = 1, bot_blocked_reason = ?, bot_blocked_at = CURRENT_TIMESTAMP
               WHERE telegram_id = ?""",
            (reason, telegram_id),
        )
        await db.commit()


async def get_all_user_ids() -> list[int]:
    async with aiosqlite.connect(DB_NAME) as db:
        cursor = await db.execute(
            "SELECT telegram_id FROM users WHERE is_banned = 0 AND COALESCE(bot_blocked, 0) = 0"
        )
        rows = await cursor.fetchall()
        return [r[0] for r in rows]


# ===================== توابع مربوط به تراکنش‌ها =====================

async def create_transaction(user_id: int, amount: int, tx_type: str,
                              status: str, receipt_photo_id: str = None,
                              plan_key: str = None, original_amount: int = None,
                              discount_code: str = None,
                              discount_amount: int = 0,
                              payment_state: str | None = None,
                              payment_method: str | None = None) -> int:
    """یک تراکنش جدید می‌سازد و id آن را برمی‌گرداند.

    برای خریدهای مستقیمِ تست/قدیمی اگر payment_state داده نشود legacy_charged
    در نظر گرفته می‌شود؛ مسیر واقعی خرید از create_purchase_order_with_hold
    استفاده می‌کند که payment_state='held' ثبت می‌کند.
    """
    if tx_type == "purchase" and payment_state is None:
        payment_state = "legacy_charged"
    if tx_type == "purchase" and not payment_method:
        payment_method = "receipt" if (receipt_photo_id and str(receipt_photo_id).strip()) else "wallet"
    async with aiosqlite.connect(DB_NAME) as db:
        cursor = await db.execute(
            f"""INSERT INTO transactions
               (user_id, amount, type, status, receipt_photo_id, plan_key,
                original_amount, discount_code, discount_amount, payment_state, payment_method,
                plan_snapshot)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                       (SELECT {_PLAN_JSON} FROM plans WHERE plan_key = ?))""",
            (user_id, amount, tx_type, status, receipt_photo_id, plan_key,
             original_amount, discount_code, int(discount_amount or 0), payment_state, payment_method,
             plan_key if tx_type == "purchase" else None)
        )
        await db.commit()
        return cursor.lastrowid


async def get_transaction(tx_id: int) -> dict | None:
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute("SELECT * FROM transactions WHERE id = ?", (tx_id,))
        row = await cursor.fetchone()
        return dict(row) if row else None


async def get_transaction_by_idempotency_key(user_id: int,
                                             idempotency_key: str | None) -> dict | None:
    key = str(idempotency_key or "").strip()[:128]
    if not key:
        return None
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            "SELECT * FROM transactions WHERE user_id = ? AND idempotency_key = ?",
            (int(user_id), key),
        )
        row = await cursor.fetchone()
        return dict(row) if row else None


async def abandon_checkout(user_id: int, key: str) -> dict | None:
    """Return an already placed order, or prevent its delayed submission. Never refund here."""
    key = key.strip()
    if not key or len(key) > 128:
        raise ValueError("Invalid checkout key")
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        await db.execute("BEGIN IMMEDIATE")
        cursor = await db.execute(
            "SELECT * FROM transactions WHERE user_id = ? AND idempotency_key = ?", (user_id, key)
        )
        order = await cursor.fetchone()
        if order:
            return dict(order)
        await db.execute("INSERT OR IGNORE INTO cancelled_checkout_keys VALUES (?, ?)", (user_id, key))
        await db.commit()
    return None


async def _checkout_cancelled(conn, user_id: int, key: str) -> bool:
    cursor = await conn.execute(
        "SELECT 1 FROM cancelled_checkout_keys WHERE user_id = ? AND idempotency_key = ?", (user_id, key)
    )
    return await cursor.fetchone() is not None


# ===================== خرید معلق (پس از کمبود موجودی) =====================

def _pending_ttl_seconds(ttl_seconds: int | None = None) -> int:
    if ttl_seconds is not None:
        return max(1, int(ttl_seconds))
    hours = max(1, int(getattr(config, "PENDING_PURCHASE_TTL_HOURS", 24) or 24))
    return hours * 3600


async def upsert_pending_purchase(user_id: int, plan_key: str, *,
                                  discount_code: str | None = None,
                                  shortage_amount: int = 0,
                                  checkout_token: str | None = None,
                                  custom_volume_gb: int | None = None,
                                  custom_price_per_gb: int | None = None,
                                  custom_price: int | None = None,
                                  now_ts: int | None = None,
                                  ttl_seconds: int | None = None) -> dict:
    """ثبت/به‌روزرسانی خرید معلق یک کاربر (یک ردیف فعال برای هر کاربر)."""
    now = int(now_ts if now_ts is not None else time.time())
    expires_at = now + _pending_ttl_seconds(ttl_seconds)
    code = str(discount_code).strip() if discount_code else None
    code = code or None
    token = str(checkout_token).strip() if checkout_token else None
    token = token or None
    shortage = max(0, int(shortage_amount or 0))
    async with aiosqlite.connect(DB_NAME, isolation_level=None) as db:
        db.row_factory = aiosqlite.Row
        await db.execute("BEGIN IMMEDIATE")
        try:
            await db.execute(
                "DELETE FROM pending_purchases WHERE user_id = ? AND expires_at <= ?",
                (int(user_id), now),
            )
            cursor = await db.execute(
                "SELECT id FROM pending_purchases WHERE user_id = ?", (int(user_id),)
            )
            existing = await cursor.fetchone()
            if existing:
                pending_id = int(existing["id"])
                await db.execute(
                    """UPDATE pending_purchases
                       SET plan_key = ?, discount_code = ?, shortage_amount = ?,
                           checkout_token = ?, expires_at = ?,
                           custom_volume_gb = ?, custom_price_per_gb = ?, custom_price = ?,
                           updated_at = CURRENT_TIMESTAMP
                       WHERE id = ?""",
                    (str(plan_key), code, shortage, token, expires_at,
                     custom_volume_gb, custom_price_per_gb, custom_price, pending_id),
                )
            else:
                cursor = await db.execute(
                    """INSERT INTO pending_purchases
                       (user_id, plan_key, discount_code, shortage_amount, checkout_token, expires_at,
                        custom_volume_gb, custom_price_per_gb, custom_price)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (int(user_id), str(plan_key), code, shortage, token, expires_at,
                     custom_volume_gb, custom_price_per_gb, custom_price),
                )
                pending_id = int(cursor.lastrowid)
            await db.commit()
            cursor = await db.execute(
                "SELECT * FROM pending_purchases WHERE id = ?", (pending_id,)
            )
            row = await cursor.fetchone()
            return dict(row) if row else {}
        except Exception:
            await db.rollback()
            raise


async def get_pending_purchase(user_id: int, now_ts: int | None = None) -> dict | None:
    now = int(now_ts if now_ts is not None else time.time())
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            "SELECT * FROM pending_purchases WHERE user_id = ?", (int(user_id),)
        )
        row = await cursor.fetchone()
        if row is None:
            return None
        if int(row["expires_at"] or 0) <= now:
            await db.execute("DELETE FROM pending_purchases WHERE id = ?", (int(row["id"]),))
            await db.commit()
            return None
        return dict(row)


async def get_pending_purchase_by_id(pending_id: int, user_id: int | None = None,
                                     now_ts: int | None = None) -> dict | None:
    now = int(now_ts if now_ts is not None else time.time())
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        if user_id is None:
            cursor = await db.execute(
                "SELECT * FROM pending_purchases WHERE id = ?", (int(pending_id),)
            )
        else:
            cursor = await db.execute(
                "SELECT * FROM pending_purchases WHERE id = ? AND user_id = ?",
                (int(pending_id), int(user_id)),
            )
        row = await cursor.fetchone()
        if row is None:
            return None
        if int(row["expires_at"] or 0) <= now:
            await db.execute("DELETE FROM pending_purchases WHERE id = ?", (int(row["id"]),))
            await db.commit()
            return None
        return dict(row)


async def update_pending_purchase(user_id: int, *,
                                  plan_key: str | None = None,
                                  discount_code: str | None = None,
                                  set_discount_code: bool = False,
                                  shortage_amount: int | None = None,
                                  checkout_token: str | None = None,
                                  set_checkout_token: bool = False,
                                  custom_volume_gb: int | None = None,
                                  custom_price_per_gb: int | None = None,
                                  custom_price: int | None = None,
                                  set_custom_fields: bool = False,
                                  refresh_expiry: bool = False,
                                  now_ts: int | None = None,
                                  ttl_seconds: int | None = None) -> dict | None:
    """به‌روزرسانی انتخابی خرید معلق (بدون حذف ردیف در صورت نبودن)."""
    fields: list[str] = []
    params: list = []
    if plan_key is not None:
        fields.append("plan_key = ?")
        params.append(str(plan_key))
    if set_discount_code:
        code = str(discount_code).strip() if discount_code else None
        fields.append("discount_code = ?")
        params.append(code or None)
    if shortage_amount is not None:
        fields.append("shortage_amount = ?")
        params.append(max(0, int(shortage_amount)))
    if set_checkout_token:
        token = str(checkout_token).strip() if checkout_token else None
        fields.append("checkout_token = ?")
        params.append(token or None)
    if set_custom_fields:
        fields.append("custom_volume_gb = ?")
        params.append(custom_volume_gb)
        fields.append("custom_price_per_gb = ?")
        params.append(custom_price_per_gb)
        fields.append("custom_price = ?")
        params.append(custom_price)
    if refresh_expiry:
        now = int(now_ts if now_ts is not None else time.time())
        fields.append("expires_at = ?")
        params.append(now + _pending_ttl_seconds(ttl_seconds))
    if not fields:
        return await get_pending_purchase(user_id, now_ts=now_ts)
    fields.append("updated_at = CURRENT_TIMESTAMP")
    params.append(int(user_id))
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            f"UPDATE pending_purchases SET {', '.join(fields)} WHERE user_id = ?",
            params,
        )
        await db.commit()
        if cursor.rowcount == 0:
            return None
        cursor = await db.execute(
            "SELECT * FROM pending_purchases WHERE user_id = ?", (int(user_id),)
        )
        row = await cursor.fetchone()
        return dict(row) if row else None


async def clear_pending_purchase(user_id: int) -> None:
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute("DELETE FROM pending_purchases WHERE user_id = ?", (int(user_id),))
        await db.commit()


async def purge_expired_pending_purchases(now_ts: int | None = None) -> int:
    now = int(now_ts if now_ts is not None else time.time())
    async with aiosqlite.connect(DB_NAME) as db:
        cursor = await db.execute(
            "DELETE FROM pending_purchases WHERE expires_at <= ?", (now,)
        )
        await db.commit()
        return cursor.rowcount


async def update_transaction_status(tx_id: int, status: str, amount: int = None):
    async with aiosqlite.connect(DB_NAME) as db:
        if amount is not None:
            await db.execute(
                "UPDATE transactions SET status = ?, amount = ? WHERE id = ?",
                (status, amount, tx_id)
            )
        else:
            await db.execute(
                "UPDATE transactions SET status = ? WHERE id = ?",
                (status, tx_id)
            )
        await db.commit()


async def set_receipt_photo(tx_id: int, photo_id: str):
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute(
            "UPDATE transactions SET receipt_photo_id = ? WHERE id = ?",
            (photo_id, tx_id)
        )
        await db.commit()


async def claim_transaction(tx_id: int, tx_type: str, expected_status: str,
                            new_status: str, amount: int = None) -> bool:
    """
    تغییر وضعیت فقط در صورتی که وضعیت فعلی همان expected_status باشد (atomic).
    برمی‌گرداند True اگر این فراخوانی واقعاً تراکنش را تغییر داد.
    از دوبار تایید/تحویل شدن یک تراکنش جلوگیری می‌کند.
    """
    async with aiosqlite.connect(DB_NAME) as db:
        cursor = await db.execute(
            """UPDATE transactions
               SET status = ?, amount = COALESCE(?, amount)
               WHERE id = ? AND type = ? AND status = ?""",
            (new_status, amount, tx_id, tx_type, expected_status)
        )
        await db.commit()
        return cursor.rowcount == 1


async def get_user_purchases(user_id: int) -> list[dict]:
    """لیست خریدهای موفق (تحویل داده شده) یک کاربر - برای بخش «سرویس‌های من»"""
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            """SELECT * FROM transactions
               WHERE user_id = ? AND type = 'purchase' AND status IN ('delivered', 'provisioned')
               ORDER BY created_at DESC""",
            (user_id,)
        )
        rows = await cursor.fetchall()
        return [dict(r) for r in rows]


async def get_user_transactions(user_id: int, limit: int = 50) -> list[dict]:
    """همه تراکنش‌های یک کاربر (شارژ و خرید) - جدیدترین اول"""
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            """SELECT * FROM transactions WHERE user_id = ?
               ORDER BY id DESC LIMIT ?""",
            (user_id, limit)
        )
        rows = await cursor.fetchall()
        return [dict(r) for r in rows]


# ===================== مدیریت محصولات و قیمت‌ها =====================

async def get_all_plans() -> dict:
    """همه پلن‌ها را به صورت دیکشنری {plan_key: {title, price, type, ...}} برمی‌گرداند"""
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute("SELECT * FROM plans ORDER BY rowid ASC")
        rows = await cursor.fetchall()
    plans = {}
    for r in rows:
        d = dict(r)
        key = d.pop("plan_key")
        plans[key] = d
    return plans


async def list_plans() -> list[dict]:
    """همه پلن‌ها به صورت لیست (با plan_key) - برای پنل مدیریت"""
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute("SELECT * FROM plans ORDER BY rowid ASC")
        rows = await cursor.fetchall()
    return [dict(r) for r in rows]


async def create_plan(plan_key: str, title: str, price: int, plan_type: str,
                      volume_gb: int | None, users: int | None,
                      duration_days: int | None = None) -> bool:
    """ساخت پلن جدید. False اگر کلید تکراری باشد."""
    async with aiosqlite.connect(DB_NAME) as db:
        try:
            await db.execute(
                """INSERT INTO plans (plan_key, title, price, type, volume_gb, users, duration_days)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (plan_key, title, price, plan_type, volume_gb, users, duration_days),
            )
            await db.commit()
            return True
        except aiosqlite.IntegrityError:
            return False


async def update_plan_full(plan_key: str, title: str, price: int, plan_type: str,
                           volume_gb: int | None, users: int | None,
                           duration_days: int | None = None) -> bool:
    async with aiosqlite.connect(DB_NAME) as db:
        cursor = await db.execute(
            """UPDATE plans SET title = ?, price = ?, type = ?, volume_gb = ?, users = ?,
                      duration_days = ?
               WHERE plan_key = ?""",
            (title, price, plan_type, volume_gb, users, duration_days, plan_key),
        )
        await db.commit()
        return cursor.rowcount == 1


async def delete_plan(plan_key: str) -> bool:
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute("BEGIN IMMEDIATE")
        rows = await db.execute("SELECT allowed_plans FROM discount_codes WHERE allowed_plans IS NOT NULL")
        if any(plan_key in _decode_allowed_plans(row[0]) for row in await rows.fetchall()):
            raise ValueError("ابتدا این پلن را از محدودیت کدهای تخفیف حذف کنید.")
        pending = await db.execute(
            """SELECT 1 FROM transactions WHERE type = 'purchase' AND plan_key = ?
               AND plan_snapshot IS NULL AND status IN ('awaiting_delivery', 'approved', 'failed') LIMIT 1""",
            (plan_key,),
        )
        if await pending.fetchone():
            raise ValueError("این پلن سفارش قدیمی در انتظار تحویل دارد.")
        cursor = await db.execute("DELETE FROM plans WHERE plan_key = ?", (plan_key,))
        await db.commit()
        return cursor.rowcount == 1


async def get_plan(plan_key: str) -> dict | None:
    """یک پلن خاص را بر اساس کلید برمی‌گرداند"""
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute("SELECT * FROM plans WHERE plan_key = ?", (plan_key,))
        row = await cursor.fetchone()
    return dict(row) if row else None


async def get_order_plan(tx: dict) -> dict | None:
    """Fulfill the terms saved at checkout, not a later edit to the catalog."""
    if tx.get("plan_snapshot"):
        return json.loads(tx["plan_snapshot"]) or None
    return await get_plan(tx["plan_key"]) if tx.get("plan_key") else None


async def update_plan(plan_key: str, title: str, price: int) -> bool:
    """عنوان و قیمت یک پلن را به‌روزرسانی می‌کند. True اگر پلن پیدا و اصلاح شد."""
    async with aiosqlite.connect(DB_NAME) as db:
        cursor = await db.execute(
            "UPDATE plans SET title = ?, price = ? WHERE plan_key = ?",
            (title, price, plan_key),
        )
        await db.commit()
        return cursor.rowcount == 1


async def get_transactions_by_status(tx_type: str, status: str) -> list[dict]:
    """تراکنش‌ها بر اساس نوع و وضعیت - برای لیست‌های انتظار ادمین"""
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            "SELECT * FROM transactions WHERE type = ? AND status = ? ORDER BY id ASC",
            (tx_type, status)
        )
        rows = await cursor.fetchall()
        return [dict(r) for r in rows]


# ===================== آمار ربات (برای پنل ادمین) =====================

async def get_bot_stats() -> dict:
    async with aiosqlite.connect(DB_NAME) as db:
        cursor = await db.execute("SELECT COUNT(*) FROM users")
        total_users = (await cursor.fetchone())[0]

        cursor = await db.execute("SELECT COUNT(*) FROM users WHERE is_banned = 1")
        banned_users = (await cursor.fetchone())[0]

        cursor = await db.execute(
            "SELECT COUNT(*) FROM transactions WHERE type = 'purchase' AND status IN ('delivered', 'provisioned')"
        )
        successful_purchases = (await cursor.fetchone())[0]

        cursor = await db.execute(
            "SELECT COUNT(*) FROM transactions WHERE type = 'charge' AND status = 'approved'"
        )
        successful_charges = (await cursor.fetchone())[0]

        cursor = await db.execute(
            "SELECT COALESCE(SUM(wallet_balance), 0) FROM users"
        )
        total_wallet_sum = (await cursor.fetchone())[0]

        return {
            "total_users": total_users,
            "banned_users": banned_users,
            "active_users": total_users - banned_users,
            "successful_purchases": successful_purchases,
            "successful_charges": successful_charges,
            "total_wallet_sum": total_wallet_sum,
        }


# ===================== منوی داینامیک =====================

_MENU_COLUMNS = (
    "id, parent_id, label, color, action_type, response_text, action_key, url, "
    "new_row, sort_order, is_active, legacy_key, created_at, updated_at"
)


async def get_all_menu_items() -> list[dict]:
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            f"SELECT {_MENU_COLUMNS} FROM menu_items ORDER BY COALESCE(parent_id, 0), sort_order, id"
        )
        rows = await cursor.fetchall()
    return [dict(r) for r in rows]


async def get_menu_children(parent_id: int | None, only_active: bool = False) -> list[dict]:
    """فرزندان یک منو به ترتیب نمایش (parent_id=None یعنی منوی اصلی)"""
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        if parent_id is None:
            sql = f"SELECT {_MENU_COLUMNS} FROM menu_items WHERE parent_id IS NULL"
            params: tuple = ()
        else:
            sql = f"SELECT {_MENU_COLUMNS} FROM menu_items WHERE parent_id = ?"
            params = (parent_id,)
        if only_active:
            sql += " AND is_active = 1"
        sql += " ORDER BY sort_order ASC, id ASC"
        cursor = await db.execute(sql, params)
        rows = await cursor.fetchall()
    return [dict(r) for r in rows]


async def get_menu_item(item_id: int) -> dict | None:
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            f"SELECT {_MENU_COLUMNS} FROM menu_items WHERE id = ?", (item_id,)
        )
        row = await cursor.fetchone()
    return dict(row) if row else None


async def get_menu_item_by_legacy_key(legacy_key: str) -> dict | None:
    """یافتن گزینه منو بر اساس کلید قدیمی (برای پشتیبانی از دکمه‌های پیام‌های قبلی)"""
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            f"SELECT {_MENU_COLUMNS} FROM menu_items WHERE legacy_key = ? ORDER BY id LIMIT 1",
            (legacy_key,),
        )
        row = await cursor.fetchone()
    return dict(row) if row else None


async def get_menu_item_by_type_key(action_type: str, action_key: str) -> dict | None:
    """یافتن گزینه منو بر اساس نوع اکشن و کلید آن (مثلاً plan_list با دسته volume)"""
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            f"""SELECT {_MENU_COLUMNS} FROM menu_items
                WHERE action_type = ? AND action_key = ? AND is_active = 1
                ORDER BY id LIMIT 1""",
            (action_type, action_key),
        )
        row = await cursor.fetchone()
    return dict(row) if row else None


async def get_active_flow_item() -> dict | None:
    """گروه سیستمی فعال «صفحه تأیید خرید» (action_type = purchase_confirm)"""
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            f"""SELECT {_MENU_COLUMNS} FROM menu_items
                WHERE action_type = 'purchase_confirm' AND is_active = 1
                ORDER BY id LIMIT 1"""
        )
        row = await cursor.fetchone()
    return dict(row) if row else None


async def create_menu_item(parent_id: int | None, label: str, color: str, action_type: str,
                           response_text: str = "", action_key: str | None = None,
                           url: str | None = None, new_row: int = 1,
                           is_active: int = 1) -> int:
    async with aiosqlite.connect(DB_NAME) as db:
        if parent_id is None:
            cursor = await db.execute(
                "SELECT COALESCE(MAX(sort_order), -1) FROM menu_items WHERE parent_id IS NULL"
            )
        else:
            cursor = await db.execute(
                "SELECT COALESCE(MAX(sort_order), -1) FROM menu_items WHERE parent_id = ?",
                (parent_id,),
            )
        next_order = (await cursor.fetchone())[0] + 1
        cursor = await db.execute(
            """INSERT INTO menu_items
               (parent_id, label, color, action_type, response_text, action_key, url,
                new_row, sort_order, is_active)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (parent_id, label, color, action_type, response_text, action_key, url,
             int(bool(new_row)), next_order, int(bool(is_active))),
        )
        await db.commit()
        return cursor.lastrowid


async def update_menu_item(item_id: int, fields: dict) -> bool:
    allowed = {
        "parent_id", "label", "color", "action_type", "response_text",
        "action_key", "url", "new_row", "is_active", "sort_order",
    }
    updates = {k: v for k, v in fields.items() if k in allowed}
    if not updates:
        return False
    set_clause = ", ".join(f"{k} = ?" for k in updates)
    params = list(updates.values()) + [item_id]
    async with aiosqlite.connect(DB_NAME) as db:
        cursor = await db.execute(
            f"UPDATE menu_items SET {set_clause}, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            params,
        )
        await db.commit()
        return cursor.rowcount == 1


async def delete_menu_item(item_id: int) -> int:
    """حذف گزینه و همه زیرمنوهای آن. تعداد ردیف‌های حذف‌شده را برمی‌گرداند."""
    async with aiosqlite.connect(DB_NAME) as db:
        before = db.total_changes
        await db.execute(
            """WITH RECURSIVE sub(id) AS (
                   SELECT id FROM menu_items WHERE id = ?
                   UNION ALL
                   SELECT m.id FROM menu_items m JOIN sub ON m.parent_id = sub.id
               )
               DELETE FROM menu_items WHERE id IN (SELECT id FROM sub)""",
            (item_id,),
        )
        await db.commit()
        return db.total_changes - before


async def get_menu_descendant_ids(item_id: int) -> list[int]:
    async with aiosqlite.connect(DB_NAME) as db:
        cursor = await db.execute(
            """WITH RECURSIVE sub(id) AS (
                   SELECT id FROM menu_items WHERE parent_id = ?
                   UNION ALL
                   SELECT m.id FROM menu_items m JOIN sub ON m.parent_id = sub.id
               )
               SELECT id FROM sub""",
            (item_id,),
        )
        rows = await cursor.fetchall()
    return [r[0] for r in rows]


async def count_menu_children(parent_id: int) -> int:
    async with aiosqlite.connect(DB_NAME) as db:
        cursor = await db.execute(
            "SELECT COUNT(*) FROM menu_items WHERE parent_id = ?", (parent_id,)
        )
        return (await cursor.fetchone())[0]


async def set_menu_order(parent_id: int | None, ordered_ids: list[int]) -> None:
    """ذخیره ترتیب جدید گزینه‌های یک منو (sort_order = ایندکس)"""
    async with aiosqlite.connect(DB_NAME) as db:
        for index, item_id in enumerate(ordered_ids):
            await db.execute(
                "UPDATE menu_items SET sort_order = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (index, item_id),
            )
        await db.commit()


# ===================== متن‌های ربات =====================

async def get_all_texts() -> list[dict]:
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            "SELECT key, value, description, updated_at FROM bot_texts ORDER BY key"
        )
        rows = await cursor.fetchall()
    return [dict(r) for r in rows]


async def get_text(key: str) -> str | None:
    async with aiosqlite.connect(DB_NAME) as db:
        cursor = await db.execute("SELECT value FROM bot_texts WHERE key = ?", (key,))
        row = await cursor.fetchone()
    return row[0] if row else None


async def set_text(key: str, value: str, description: str | None = None) -> None:
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute(
            """INSERT INTO bot_texts (key, value, description, updated_at)
               VALUES (?, ?, ?, CURRENT_TIMESTAMP)
               ON CONFLICT(key) DO UPDATE SET
                   value = excluded.value,
                   description = COALESCE(excluded.description, bot_texts.description),
                   updated_at = CURRENT_TIMESTAMP""",
            (key, value, description),
        )
        await db.commit()


# ===================== لیست کاربران و تراکنش‌ها (پنل مدیریت) =====================

async def list_users(search: str | None, limit: int, offset: int) -> tuple[list[dict], int]:
    where = ""
    params: list = []
    if search:
        like = f"%{search}%"
        where = (
            "WHERE CAST(telegram_id AS TEXT) LIKE ? OR COALESCE(username, '') LIKE ? "
            "OR COALESCE(first_name, '') LIKE ?"
        )
        params = [like, like, like]
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(f"SELECT COUNT(*) FROM users {where}", params)
        total = (await cursor.fetchone())[0]
        cursor = await db.execute(
            f"""SELECT telegram_id, username, first_name, wallet_balance, invite_count,
                       referred_by, is_banned, created_at
                FROM users {where}
                ORDER BY created_at DESC, telegram_id DESC LIMIT ? OFFSET ?""",
            params + [limit, offset],
        )
        rows = await cursor.fetchall()
    return [dict(r) for r in rows], total


async def list_transactions(tx_type: str | None, status: str | None,
                            limit: int, offset: int) -> tuple[list[dict], int]:
    clauses = []
    params: list = []
    if tx_type:
        clauses.append("t.type = ?")
        params.append(tx_type)
    if status:
        clauses.append("t.status = ?")
        params.append(status)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(f"SELECT COUNT(*) FROM transactions t {where}", params)
        total = (await cursor.fetchone())[0]
        cursor = await db.execute(
            f"""SELECT t.id, t.user_id, t.amount, t.type, t.status, t.plan_key,
                       t.created_at, t.receipt_photo_id,
                       t.original_amount, t.discount_code, t.discount_amount,
                       t.payment_state, t.payment_method, t.approval_mode,
                       t.auto_approved_at, t.approved_by, t.refunded_at,
                       t.refund_amount, t.refund_reason, t.refunded_by, t.reject_reason,
                       u.username, u.first_name,
                       COALESCE(json_extract(t.plan_snapshot, '$.title'), p.title) AS plan_title,
                       COALESCE(t.plan_type, json_extract(t.plan_snapshot, '$.type')) AS plan_type,
                       COALESCE(t.volume_gb, json_extract(t.plan_snapshot, '$.volume_gb')) AS volume_gb,
                       COALESCE(t.price_per_gb, json_extract(t.plan_snapshot, '$.price_per_gb')) AS price_per_gb,
                       ps.status AS provisioning_status,
                       ps.panel_username AS panel_username,
                       ps.action AS provisioning_action, ps.applied AS provisioning_applied,
                       ps.last_error AS provisioning_error,
                       ps.attempts AS provisioning_attempts,
                       ps.subscription_url AS subscription_url
                FROM transactions t
                LEFT JOIN users u ON u.telegram_id = t.user_id
                LEFT JOIN plans p ON p.plan_key = t.plan_key
                LEFT JOIN provisioned_services ps ON ps.transaction_id = t.id
                {where}
                ORDER BY t.id DESC LIMIT ? OFFSET ?""",
            params + [limit, offset],
        )
        rows = await cursor.fetchall()
    return [dict(r) for r in rows], total


# ===================== احراز هویت پنل مدیریت =====================

async def admin_count() -> int:
    async with aiosqlite.connect(DB_NAME) as db:
        cursor = await db.execute("SELECT COUNT(*) FROM admin_users")
        return (await cursor.fetchone())[0]


async def get_admin_by_username(username: str) -> dict | None:
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute("SELECT * FROM admin_users WHERE username = ?", (username,))
        row = await cursor.fetchone()
    return dict(row) if row else None


async def get_admin_by_id(admin_id: int) -> dict | None:
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute("SELECT * FROM admin_users WHERE id = ?", (admin_id,))
        row = await cursor.fetchone()
    return dict(row) if row else None


async def create_admin(username: str, password_hash: str) -> int | None:
    """ساخت ادمین. اگر نام کاربری تکراری باشد None برمی‌گرداند."""
    async with aiosqlite.connect(DB_NAME) as db:
        try:
            cursor = await db.execute(
                "INSERT INTO admin_users (username, password_hash) VALUES (?, ?)",
                (username, password_hash),
            )
            await db.commit()
            return cursor.lastrowid
        except aiosqlite.IntegrityError:
            return None


async def create_first_admin(username: str, password_hash: str) -> int | None:
    """ساخت اولین ادمین فقط در صورتی که هیچ ادمینی وجود نداشته باشد (atomic)."""
    async with aiosqlite.connect(DB_NAME) as db:
        cursor = await db.execute(
            """INSERT INTO admin_users (username, password_hash)
               SELECT ?, ? WHERE NOT EXISTS (SELECT 1 FROM admin_users)""",
            (username, password_hash),
        )
        await db.commit()
        return cursor.lastrowid if cursor.rowcount == 1 else None


async def update_admin_password(admin_id: int, password_hash: str) -> None:
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute(
            "UPDATE admin_users SET password_hash = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (password_hash, admin_id),
        )
        await db.commit()


async def create_admin_session(token_hash: str, user_id: int, csrf_token: str,
                               created_at: int, expires_at: int,
                               ip: str | None, user_agent: str | None) -> None:
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute(
            """INSERT INTO admin_sessions
               (token_hash, user_id, csrf_token, created_at, expires_at, ip, user_agent)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (token_hash, user_id, csrf_token, created_at, expires_at, ip, user_agent),
        )
        await db.commit()


async def get_admin_session(token_hash: str) -> dict | None:
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            """SELECT s.token_hash, s.user_id, s.csrf_token, s.created_at, s.expires_at,
                      u.username
               FROM admin_sessions s JOIN admin_users u ON u.id = s.user_id
               WHERE s.token_hash = ?""",
            (token_hash,),
        )
        row = await cursor.fetchone()
    return dict(row) if row else None


async def delete_admin_session(token_hash: str) -> None:
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute("DELETE FROM admin_sessions WHERE token_hash = ?", (token_hash,))
        await db.commit()


async def delete_admin_sessions_for_user(user_id: int) -> None:
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute("DELETE FROM admin_sessions WHERE user_id = ?", (user_id,))
        await db.commit()


async def delete_expired_admin_sessions(now_ts: int) -> None:
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute("DELETE FROM admin_sessions WHERE expires_at < ?", (now_ts,))
        await db.commit()


# ===================== یکپارچه‌سازی با پنل PasarGuard =====================

_SERVICE_FIELDS = {
    "panel_username", "action", "status", "applied", "subscription_url",
    "config_links", "data_limit_bytes", "expire_at", "panel_user_id",
    "attempts", "last_error", "customer_notified", "next_retry_at",
    "prior_limit", "prior_expire",
}


async def get_service_by_transaction(transaction_id: int) -> dict | None:
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            "SELECT * FROM provisioned_services WHERE transaction_id = ?", (transaction_id,)
        )
        row = await cursor.fetchone()
    return dict(row) if row else None


async def get_or_create_service_record(transaction_id: int, user_id: int,
                                       panel_username: str) -> dict:
    """ساخت رکورد نگاشت سفارش ↔ کاربر پنل؛ اگر وجود دارد همان را برمی‌گرداند.

    UNIQUE(transaction_id) تضمین می‌کند برای یک سفارش فقط یک رکورد ساخته شود.
    """
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute(
            """INSERT OR IGNORE INTO provisioned_services
               (transaction_id, user_id, panel_username, action, status)
               VALUES (?, ?, ?, 'create', 'pending')""",
            (transaction_id, user_id, panel_username),
        )
        await db.execute(
            "UPDATE provisioned_services SET updated_at = CURRENT_TIMESTAMP WHERE transaction_id = ?",
            (transaction_id,),
        )
        await db.commit()
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            "SELECT * FROM provisioned_services WHERE transaction_id = ?", (transaction_id,)
        )
        row = await cursor.fetchone()
    return dict(row)


async def update_service_record(transaction_id: int, **fields) -> bool:
    updates = {k: v for k, v in fields.items() if k in _SERVICE_FIELDS}
    async with aiosqlite.connect(DB_NAME) as db:
        set_parts = [f"{k} = ?" for k in updates]
        params: list = list(updates.values())
        if updates.get("applied"):
            # SQLite evaluates RHS expressions against the old row, under the write lock.
            set_parts.append(
                "applied_seq = CASE WHEN applied=0 THEN "
                "(SELECT COALESCE(MAX(applied_seq),0)+1 FROM provisioned_services) ELSE applied_seq END"
            )
        if fields.get("mark_provisioned"):
            set_parts.append("provisioned_at = COALESCE(provisioned_at, CURRENT_TIMESTAMP)")
        set_parts.append("updated_at = CURRENT_TIMESTAMP")
        params.append(transaction_id)
        cursor = await db.execute(
            f"UPDATE provisioned_services SET {', '.join(set_parts)} WHERE transaction_id = ?",
            params,
        )
        await db.commit()
        return cursor.rowcount == 1


async def get_latest_provisioned_service(user_id: int,
                                         exclude_transaction_id: int | None = None, *,
                                         panel_username: str | None = None) -> dict | None:
    """آخرین سرویس ساخته‌شده در پنل برای یک کاربر تلگرام (برای قانون تمدید/افزایش حجم)"""
    sql = (
        "SELECT * FROM provisioned_services ps "
        "WHERE user_id = ? AND status = 'provisioned' AND applied = 1 "
        "AND EXISTS (SELECT 1 FROM transactions t WHERE t.id = ps.transaction_id "
        "AND t.user_id = ps.user_id AND t.status = 'provisioned' "
        "AND t.payment_state IN ('charged','legacy_charged'))"
    )
    params: list = [user_id]
    if panel_username is not None:
        sql += " AND ps.panel_username = ?"
        params.append(panel_username)
    if exclude_transaction_id is not None:
        sql += " AND transaction_id != ?"
        params.append(exclude_transaction_id)
    sql += " ORDER BY COALESCE(ps.applied_seq, 0) DESC, ps.id DESC LIMIT 1"
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(sql, params)
        row = await cursor.fetchone()
    return dict(row) if row else None


async def list_provisioned_services(user_id: int) -> list[dict]:
    """همه سفارش‌های دارای سرویس ساخته‌شده در پنل برای یک کاربر (جدیدترین اول)"""
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            """SELECT ps.*, t.plan_key, t.amount, t.status AS tx_status, t.created_at AS tx_created_at,
                      COALESCE(json_extract(t.plan_snapshot,'$.title'), p.title) AS plan_title
               FROM provisioned_services ps
               JOIN transactions t ON t.id = ps.transaction_id AND t.user_id = ps.user_id
               LEFT JOIN plans p ON p.plan_key = t.plan_key
               WHERE ps.user_id = ? AND ps.status = 'provisioned' AND ps.applied = 1
                 AND t.status = 'provisioned' AND t.payment_state IN ('charged','legacy_charged')
               ORDER BY COALESCE(ps.applied_seq, 0) DESC, ps.id DESC""",
            (user_id,),
        )
        rows = await cursor.fetchall()
    return [dict(r) for r in rows]


async def get_service_names(usernames: list[str]) -> dict[str, str]:
    marks = ",".join("?" * len(usernames))
    async with aiosqlite.connect(DB_NAME) as db:
        cursor = await db.execute(
            f"SELECT panel_username, name FROM service_names WHERE panel_username IN ({marks})", usernames)
        return dict(await cursor.fetchall())


async def set_service_name(panel_username: str, name: str) -> None:
    """نام خالی یعنی برگشت به عنوان پلن"""
    async with aiosqlite.connect(DB_NAME) as db:
        if name:
            await db.execute("INSERT OR REPLACE INTO service_names VALUES (?, ?)", (panel_username, name))
        else:
            await db.execute("DELETE FROM service_names WHERE panel_username = ?", (panel_username,))
        await db.commit()


async def replace_subscription_url(panel_username: str, url: str) -> None:
    """لینک و کانفیگ‌های ذخیره‌شده بعد از ساخت لینک جدید دیگر کار نمی‌کنند"""
    async with aiosqlite.connect(DB_NAME) as db:
        for table in ("provisioned_services", "trials"):
            await db.execute(
                f"UPDATE {table} SET subscription_url = ?, config_links = NULL WHERE panel_username = ?",
                (url, panel_username))
        await db.commit()


async def get_purchase_totals(user_id: int) -> tuple[int, int]:
    """تعداد و مبلغ خریدهای تحویل‌شده"""
    async with aiosqlite.connect(DB_NAME) as db:
        cursor = await db.execute(
            """SELECT COUNT(*), COALESCE(SUM(amount), 0) FROM transactions
               WHERE user_id = ? AND type = 'purchase' AND status IN ('delivered', 'provisioned')""", (user_id,))
        return tuple(await cursor.fetchone())


async def pending_panel_write(user_id: int, tx_id: int) -> dict | None:
    """An older interrupted write must be reconciled before changing its target."""
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            """SELECT ps.* FROM provisioned_services ps JOIN transactions t ON t.id=ps.transaction_id
               WHERE ps.user_id=? AND ps.transaction_id!=? AND t.status IN ('approved','failed','refund_pending')
                 AND (ps.status='uncertain' OR t.status='refund_pending')
               ORDER BY ps.id LIMIT 1""", (user_id, tx_id),
        )
        row = await cursor.fetchone()
        return dict(row) if row else None


async def get_failed_purchases_due(now_ts: int, max_attempts: int, limit: int = 10) -> list[dict]:
    """سفارش‌های خرید ناموفق که نوبت تلاش مجدد خودکارشان رسیده است"""
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            """SELECT t.*, ps.attempts AS service_attempts, ps.panel_username AS service_panel_username
               FROM transactions t
               JOIN provisioned_services ps ON ps.transaction_id = t.id
               WHERE t.type = 'purchase' AND t.status = 'failed'
                 AND (json_extract(t.plan_snapshot,'$.plan_key') IS NOT NULL OR
                      (t.plan_snapshot IS NULL AND EXISTS
                       (SELECT 1 FROM plans p WHERE p.plan_key = t.plan_key)))
                 AND COALESCE(ps.next_retry_at, 0) <= ?
                 AND ps.attempts < ?
               ORDER BY t.id ASC LIMIT ?""",
            (now_ts, max_attempts, limit),
        )
        rows = await cursor.fetchall()
    return [dict(r) for r in rows]


async def requeue_stale_approved_purchases(age_seconds: int, now_ts: int, *, busy=None) -> int:
    """Recover interrupted orders, including legacy approvals without a service row."""
    recovered = 0
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute('BEGIN IMMEDIATE')
        cursor = await db.execute(
            """SELECT t.id, t.user_id FROM transactions t
               LEFT JOIN provisioned_services ps ON ps.transaction_id = t.id
               WHERE t.type = 'purchase' AND t.status = 'approved'
                 AND (ps.id IS NULL OR ps.updated_at <= datetime(?, 'unixepoch'))""",
            (now_ts - age_seconds,),
        )
        for tx_id, uid in await cursor.fetchall():
            if busy and busy(uid):
                continue
            await db.execute(
                """INSERT OR IGNORE INTO provisioned_services
                   (transaction_id, user_id, panel_username) VALUES (?, ?, '')""",
                (tx_id, uid),
            )
            await db.execute("UPDATE transactions SET status='failed' WHERE id=?", (tx_id,))
            await db.execute(
                """UPDATE provisioned_services
                   SET status = CASE WHEN status = 'uncertain' THEN status ELSE 'failed' END,
                       last_error = COALESCE(last_error, 'زمان پردازش بیش از حد طول کشید'),
                       next_retry_at = ?, updated_at = CURRENT_TIMESTAMP
                   WHERE transaction_id = ?""",
                (now_ts, tx_id),
            )
            recovered += 1
        await db.commit()
    return recovered


async def get_panel_settings_row() -> dict | None:
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute("SELECT * FROM panel_settings WHERE id = 1")
        row = await cursor.fetchone()
    return dict(row) if row else None


# ===================== تنظیمات عمومی کلید-مقدار =====================

async def get_setting(key: str, default: str | None = None) -> str | None:
    async with aiosqlite.connect(DB_NAME) as db:
        cursor = await db.execute("SELECT value FROM app_settings WHERE key = ?", (key,))
        row = await cursor.fetchone()
    if row is None or row[0] is None:
        return default
    return str(row[0])


async def set_setting(key: str, value: str) -> None:
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute(
            """INSERT INTO app_settings (key, value, updated_at)
               VALUES (?, ?, CURRENT_TIMESTAMP)
               ON CONFLICT(key) DO UPDATE SET
                   value = excluded.value, updated_at = CURRENT_TIMESTAMP""",
            (key, str(value)),
        )
        await db.commit()


async def get_bool_setting(key: str, default: bool = False) -> bool:
    raw = await get_setting(key, None)
    if raw is None:
        return bool(default)
    return str(raw).strip().lower() in ("1", "true", "yes", "on")


async def get_int_setting(key: str, default: int, min_value: int | None = None,
                          max_value: int | None = None) -> int:
    raw = await get_setting(key, None)
    try:
        value = int(str(raw).strip()) if raw is not None else int(default)
    except (TypeError, ValueError):
        value = int(default)
    if min_value is not None:
        value = max(min_value, value)
    if max_value is not None:
        value = min(max_value, value)
    return value


async def get_all_settings() -> dict[str, str]:
    async with aiosqlite.connect(DB_NAME) as db:
        cursor = await db.execute("SELECT key, value FROM app_settings")
        rows = await cursor.fetchall()
    return {str(r[0]): (str(r[1]) if r[1] is not None else "") for r in rows}


# ===================== وضعیت اعلان‌های سرویس =====================

SERVICE_NOTIFICATION_FLAG_COLUMNS = (
    "low_volume_sent",
    "critical_volume_sent",
    "expiry_sent",
    "critical_expiry_sent",
    "expired_sent",
    "exhausted_sent",
    "ended_sent",
)


# A failed or unpaid extension must never hide an earlier settled order.
_CURRENT_SERVICE_IDS = """
    SELECT id FROM (
        SELECT s.id, ROW_NUMBER() OVER (
            PARTITION BY s.user_id, s.panel_username
            ORDER BY COALESCE(s.applied_seq, 0) DESC, s.id DESC
        ) AS position
        FROM provisioned_services s
        JOIN transactions t ON t.id = s.transaction_id AND t.user_id = s.user_id
        WHERE s.status = 'provisioned' AND s.applied = 1 AND s.panel_username != ''
          AND t.type = 'purchase' AND t.status IN ('provisioned', 'delivered')
          AND t.payment_state IN ('charged', 'legacy_charged') AND t.refunded_at IS NULL
    ) WHERE position = 1
"""


async def list_service_notification_targets() -> list[dict]:
    """سرویس‌های قابل بررسی اعلان: سرویس‌های پولی provisioned + سرویس‌های تست active."""
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            f"""SELECT ps.id, ps.transaction_id, ps.user_id, ps.panel_username,
                      ps.data_limit_bytes, ps.expire_at,
                      COALESCE(json_extract(t.plan_snapshot,'$.title'), p.title) AS plan_title, t.plan_key
               FROM provisioned_services ps
               JOIN transactions t ON t.id = ps.transaction_id
               LEFT JOIN plans p ON p.plan_key = t.plan_key
               WHERE ps.id IN ({_CURRENT_SERVICE_IDS})
               ORDER BY ps.id ASC"""
        )
        paid_rows = [dict(r) for r in await cursor.fetchall()]
        for row in paid_rows:
            row["service_kind"] = "paid"
            row["is_trial"] = 0
            row.setdefault("trial_id", None)

        cursor = await db.execute(
            """SELECT tr.telegram_id AS user_id, tr.telegram_id AS trial_id,
                      tr.panel_username, tr.data_limit_bytes, tr.expire_at,
                      tr.provisioned_at, 'تست رایگان' AS plan_title,
                      'trial' AS plan_key, NULL AS transaction_id, NULL AS id
               FROM trials tr
               WHERE tr.status = 'active' AND tr.delivered = 1
                 AND tr.panel_username IS NOT NULL AND tr.panel_username != ''
               ORDER BY tr.telegram_id ASC"""
        )
        trial_rows = [dict(r) for r in await cursor.fetchall()]
        for row in trial_rows:
            row["service_kind"] = "trial"
            row["is_trial"] = 1

    result: list[dict] = []
    seen: set[str] = set()
    for row in [*paid_rows, *trial_rows]:
        username = str(row.get("panel_username") or "")
        if not username or username in seen:
            continue
        seen.add(username)
        result.append(row)
    return result


async def get_service_notification_state(panel_username: str) -> dict | None:
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            "SELECT * FROM service_notifications WHERE panel_username = ?",
            (str(panel_username),),
        )
        row = await cursor.fetchone()
    return dict(row) if row else None


async def save_service_notification_state(panel_username: str, user_id: int,
                                           flags: dict, last_data_limit: int | None,
                                           last_expire: int | None) -> None:
    values = [int(bool(flags.get(col))) for col in SERVICE_NOTIFICATION_FLAG_COLUMNS]
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute(
            """INSERT INTO service_notifications
               (panel_username, user_id, low_volume_sent, critical_volume_sent,
                expiry_sent, critical_expiry_sent, expired_sent, exhausted_sent, ended_sent,
                last_data_limit, last_expire, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
               ON CONFLICT(panel_username) DO UPDATE SET
                   user_id = excluded.user_id,
                   low_volume_sent = excluded.low_volume_sent,
                   critical_volume_sent = excluded.critical_volume_sent,
                   expiry_sent = excluded.expiry_sent,
                   critical_expiry_sent = excluded.critical_expiry_sent,
                   expired_sent = excluded.expired_sent,
                   exhausted_sent = excluded.exhausted_sent,
                   ended_sent = excluded.ended_sent,
                   last_data_limit = excluded.last_data_limit,
                   last_expire = excluded.last_expire,
                   updated_at = CURRENT_TIMESTAMP""",
            (str(panel_username), int(user_id), *values, last_data_limit, last_expire),
        )
        await db.commit()


async def reset_service_notifications(panel_username: str) -> None:
    """پاک‌کردن پرچم‌های اعلان یک سرویس (هنگام تمدید/افزایش حجم یا ساخت مجدد)."""
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute(
            "DELETE FROM service_notifications WHERE panel_username = ?",
            (str(panel_username),),
        )
        await db.commit()


# ===================== سرویس تست رایگان (Trial) =====================

async def claim_panel_username_candidate(username: str, user_id: int,
                                         transaction_id: int | None = None,
                                         kind: str = "paid") -> bool:
    """Atomically reserve a candidate in DB if it is unused by DB and reservations."""
    username = str(username or "").strip()
    if not username:
        return False
    kind = "trial" if kind == "trial" else "paid"
    uid = int(user_id)
    tx_id = int(transaction_id) if transaction_id is not None else None
    async with aiosqlite.connect(DB_NAME, isolation_level=None) as db:
        await db.execute("BEGIN IMMEDIATE")
        try:
            cursor = await db.execute(
                "SELECT 1 FROM panel_username_reservations WHERE username = ? LIMIT 1",
                (username,),
            )
            if await cursor.fetchone():
                await db.rollback()
                return False
            if tx_id is not None:
                cursor = await db.execute(
                    """SELECT 1 FROM provisioned_services
                       WHERE panel_username = ? AND transaction_id != ? LIMIT 1""",
                    (username, tx_id),
                )
            else:
                cursor = await db.execute(
                    "SELECT 1 FROM provisioned_services WHERE panel_username = ? LIMIT 1",
                    (username,),
                )
            if await cursor.fetchone():
                await db.rollback()
                return False
            if kind == "trial":
                cursor = await db.execute(
                    "SELECT 1 FROM trials WHERE panel_username = ? AND telegram_id != ? LIMIT 1",
                    (username, uid),
                )
            else:
                cursor = await db.execute(
                    "SELECT 1 FROM trials WHERE panel_username = ? LIMIT 1",
                    (username,),
                )
            if await cursor.fetchone():
                await db.rollback()
                return False
            await db.execute(
                """INSERT INTO panel_username_reservations
                   (username, user_id, transaction_id, kind)
                   VALUES (?, ?, ?, ?)""",
                (username, uid, tx_id, kind),
            )
            await db.commit()
            return True
        except Exception:
            await db.rollback()
            raise


async def release_panel_username(username: str, kind: str, user_id: int,
                                 transaction_id: int | None = None) -> None:
    """Release a reservation previously claimed by this owner/order."""
    username = str(username or "").strip()
    if not username:
        return
    kind = "trial" if kind == "trial" else "paid"
    tx_id = int(transaction_id) if transaction_id is not None else None
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute(
            """DELETE FROM panel_username_reservations
               WHERE username = ? AND kind = ? AND user_id = ?
                 AND transaction_id IS ?""",
            (username, kind, int(user_id), tx_id),
        )
        await db.commit()


async def set_trial_panel_username(telegram_id: int, username: str) -> None:
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute(
            """UPDATE trials SET panel_username = ?, updated_at = CURRENT_TIMESTAMP
               WHERE telegram_id = ?""",
            (str(username), int(telegram_id)),
        )
        await db.commit()


async def reset_trial_panel_username(telegram_id: int) -> None:
    await set_trial_panel_username(
        telegram_id, panel_naming.trial_pending_placeholder(telegram_id)
    )


async def get_trial(telegram_id: int) -> dict | None:
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            "SELECT * FROM trials WHERE telegram_id = ?", (int(telegram_id),)
        )
        row = await cursor.fetchone()
    return dict(row) if row else None


async def claim_trial_slot(telegram_id: int, data_limit_bytes: int,
                           duration_hours: int, connection_limit: int) -> dict:
    """رزرو اتمیک تست برای یک کاربر تلگرام (جلوگیری از ساخت دو کاربر با دو کلیک هم‌زمان).

    خروجی: {"action": "create"|"redeliver"|"already_used"|"in_progress", "trial": dict|None}
    """
    telegram_id = int(telegram_id)
    username = panel_naming.trial_pending_placeholder(telegram_id)
    async with aiosqlite.connect(DB_NAME, isolation_level=None) as db:
        db.row_factory = aiosqlite.Row
        await db.execute("BEGIN IMMEDIATE")
        try:
            cursor = await db.execute(
                "SELECT * FROM trials WHERE telegram_id = ?", (telegram_id,)
            )
            row = await cursor.fetchone()
            if row is None:
                await db.execute(
                    """INSERT INTO trials
                       (telegram_id, panel_username, status, delivered,
                        data_limit_bytes, duration_hours, connection_limit,
                        created_at, updated_at)
                       VALUES (?, ?, 'processing', 0, ?, ?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)""",
                    (telegram_id, username, int(data_limit_bytes),
                     int(duration_hours), int(connection_limit)),
                )
                cursor = await db.execute(
                    "SELECT * FROM trials WHERE telegram_id = ?", (telegram_id,)
                )
                row = await cursor.fetchone()
                await db.commit()
                return {"action": "create", "trial": dict(row)}

            status = str(row["status"] or "")
            if int(row["delivered"] or 0) == 1:
                await db.commit()
                return {"action": "already_used", "trial": dict(row)}
            if status == "processing":
                # اگر پردازش قبلی بیش از ۵ دقیقه معلق مانده (مثلاً کرش)، قفل را آزاد می‌کنیم
                cursor = await db.execute(
                    """SELECT CASE WHEN updated_at IS NOT NULL
                                    AND updated_at < datetime('now', '-5 minutes')
                               THEN 1 ELSE 0 END AS stale
                       FROM trials WHERE telegram_id = ?""",
                    (telegram_id,),
                )
                stale_row = await cursor.fetchone()
                if not stale_row or not int(stale_row["stale"] or 0):
                    await db.commit()
                    return {"action": "in_progress", "trial": dict(row)}
            # A saved subscription already has a running allowance, even after a crash.
            if row["subscription_url"]:
                await db.execute(
                    """UPDATE trials SET status = 'processing', updated_at = CURRENT_TIMESTAMP
                       WHERE telegram_id = ?""", (telegram_id,),
                )
                await db.commit()
                return {"action": "redeliver", "trial": dict(row, status="processing")}

            # failed (یا وضعیت ناشناخته): اجازه تلاش مجدد؛ نامی که قبلاً انتخاب شده
            # برای بازیابی/بررسی مجدد حفظ می‌شود و فقط placeholder دوباره ساخته می‌شود.
            await db.execute(
                """UPDATE trials
                   SET panel_username = CASE
                           WHEN panel_username IS NULL OR TRIM(panel_username) = ''
                                OR panel_username LIKE 'pending:%'
                           THEN ? ELSE panel_username END,
                       status = 'processing', delivered = 0,
                       data_limit_bytes = ?, duration_hours = ?, connection_limit = ?,
                       error = NULL, updated_at = CURRENT_TIMESTAMP
                   WHERE telegram_id = ?""",
                (username, int(data_limit_bytes), int(duration_hours),
                 int(connection_limit), telegram_id),
            )
            cursor = await db.execute(
                "SELECT * FROM trials WHERE telegram_id = ?", (telegram_id,)
            )
            row = await cursor.fetchone()
            await db.commit()
            return {"action": "create", "trial": dict(row)}
        except Exception:
            await db.rollback()
            raise


async def mark_trial_active(telegram_id: int, *, subscription_url: str,
                            config_links: list, expire_at: int,
                            panel_user_id: int | None = None,
                            delivered: bool = False, sending: bool = False) -> None:
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute(
            """UPDATE trials
               SET status = ?, delivered = ?,
                   subscription_url = ?, config_links = ?, expire_at = ?,
                   panel_user_id = ?, error = NULL,
                   provisioned_at = COALESCE(provisioned_at, CURRENT_TIMESTAMP),
                   updated_at = CURRENT_TIMESTAMP
               WHERE telegram_id = ? AND delivered = 0""",
            ("processing" if sending else "active", int(delivered),
             str(subscription_url), json.dumps(config_links, ensure_ascii=False),
             int(expire_at or 0), panel_user_id, int(telegram_id)),
        )
        await db.commit()


async def mark_trial_delivered(telegram_id: int) -> None:
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute(
            """UPDATE trials SET delivered = 1, status = 'active',
                   error = NULL, updated_at = CURRENT_TIMESTAMP
               WHERE telegram_id = ?""",
            (int(telegram_id),),
        )
        await db.commit()


async def mark_trial_failed(telegram_id: int, error: str) -> None:
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute(
            """UPDATE trials
               SET status = CASE WHEN COALESCE(subscription_url, '') = '' THEN 'failed' ELSE 'active' END,
                   error = ?, updated_at = CURRENT_TIMESTAMP
               WHERE telegram_id = ? AND delivered = 0""",
            (str(error or "")[:500], int(telegram_id)),
        )
        await db.commit()


async def list_trials(limit: int = 50, offset: int = 0, search: str | None = None) -> tuple[list[dict], int]:
    limit = max(1, min(200, int(limit or 50)))
    offset = max(0, int(offset or 0))
    where = ""
    params: list = []
    if search:
        like = f"%{str(search).strip()[:80]}%"
        where = ("WHERE CAST(tr.telegram_id AS TEXT) LIKE ? OR tr.panel_username LIKE ? "
                 "OR u.username LIKE ? OR u.first_name LIKE ?")
        params = [like, like, like, like]
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            f"""SELECT tr.*, u.username AS tg_username, u.first_name AS tg_first_name
                FROM trials tr LEFT JOIN users u ON u.telegram_id = tr.telegram_id
                {where}
                ORDER BY tr.created_at DESC, tr.telegram_id DESC
                LIMIT ? OFFSET ?""",
            [*params, limit, offset],
        )
        rows = [dict(r) for r in await cursor.fetchall()]
        cursor = await db.execute(
            f"""SELECT COUNT(*) FROM trials tr
                LEFT JOIN users u ON u.telegram_id = tr.telegram_id
                {where}""",
            params,
        )
        total_row = await cursor.fetchone()
    return rows, int(total_row[0]) if total_row else 0


async def save_panel_settings(fields: dict) -> dict:
    """ذخیره بازنویسی تنظیمات پنل (فقط کلیدهای مجاز). مقدار None یعنی حذف بازنویسی."""
    allowed = ("url", "username", "password", "api_key", "auth_mode", "group_ids")
    updates = {k: v for k, v in fields.items() if k in allowed}
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute("INSERT OR IGNORE INTO panel_settings (id) VALUES (1)")
        if updates:
            set_clause = ", ".join(f"{k} = ?" for k in updates)
            await db.execute(
                f"UPDATE panel_settings SET {set_clause}, updated_at = CURRENT_TIMESTAMP WHERE id = 1",
                list(updates.values()),
            )
        await db.commit()
    return await get_panel_settings_row() or {}


# ===================== کیف پول: هولد، دفتر تراکنش و بازپرداخت =====================

async def _wallet_balance_and_held(conn, user_id: int) -> tuple[int | None, int]:
    cursor = await conn.execute(
        "SELECT wallet_balance FROM users WHERE telegram_id = ?", (user_id,)
    )
    row = await cursor.fetchone()
    if not row:
        return None, 0
    balance = int(row[0] if not isinstance(row, aiosqlite.Row) else row["wallet_balance"])
    cursor = await conn.execute(
        "SELECT COALESCE(SUM(amount), 0) FROM wallet_holds "
        "WHERE user_id = ? AND status = 'active'",
        (user_id,),
    )
    held_row = await cursor.fetchone()
    held = int(held_row[0] if held_row else 0)
    return balance, held


async def _insert_wallet_ledger(conn, user_id: int, type_: str, amount: int,
                                hold_amount: int, balance_after: int,
                                held_after: int, transaction_id: int | None = None,
                                description: str | None = None) -> None:
    available_after = int(balance_after) - int(held_after)
    await conn.execute(
        """INSERT INTO wallet_ledger
           (user_id, type, amount, hold_amount, balance_after, available_after,
            transaction_id, description)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (int(user_id), type_, int(amount), int(hold_amount), int(balance_after),
         int(available_after), transaction_id, description),
    )


async def get_wallet_summary(user_id: int) -> dict:
    async with aiosqlite.connect(DB_NAME) as db:
        balance, held = await _wallet_balance_and_held(db, int(user_id))
    balance = int(balance or 0)
    return {
        "user_id": int(user_id),
        "balance": balance,
        "held": held,
        "available": balance - held,
    }


async def list_wallet_ledger(user_id: int | None, limit: int = 50,
                             offset: int = 0) -> tuple[list[dict], int]:
    clauses = []
    params: list = []
    if user_id is not None:
        clauses.append("l.user_id = ?")
        params.append(int(user_id))
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(f"SELECT COUNT(*) FROM wallet_ledger l {where}", params)
        total = int((await cursor.fetchone())[0])
        cursor = await db.execute(
            f"""SELECT l.*, u.username, u.first_name
                FROM wallet_ledger l
                LEFT JOIN users u ON u.telegram_id = l.user_id
                {where}
                ORDER BY l.id DESC LIMIT ? OFFSET ?""",
            params + [int(limit), int(offset)],
        )
        rows = await cursor.fetchall()
    return [dict(r) for r in rows], total


async def get_transaction_wallet_state(tx_id: int) -> dict | None:
    """وضعیت پرداخت/هولد یک تراکنش برای نمایش در پنل و تست‌ها."""
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute("SELECT * FROM transactions WHERE id = ?", (tx_id,))
        tx = await cursor.fetchone()
        if not tx:
            return None
        cursor = await db.execute(
            "SELECT * FROM wallet_holds WHERE transaction_id = ? ORDER BY id DESC LIMIT 1",
            (tx_id,),
        )
        hold = await cursor.fetchone()
    return {
        "transaction": dict(tx),
        "hold": dict(hold) if hold else None,
    }


async def credit_wallet(user_id: int, amount: int, type_: str = "topup",
                        transaction_id: int | None = None,
                        description: str | None = None) -> dict:
    """افزایش موجودی با ثبت در دفتر کیف پول (اتمیک)."""
    amount = int(amount)
    if amount <= 0:
        return {"ok": False, "error": "invalid_amount"}
    async with aiosqlite.connect(DB_NAME, isolation_level=None) as db:
        db.row_factory = aiosqlite.Row
        await db.execute("BEGIN IMMEDIATE")
        try:
            balance, held = await _wallet_balance_and_held(db, int(user_id))
            if balance is None:
                await db.rollback()
                return {"ok": False, "error": "user_not_found"}
            new_balance = int(balance) + amount
            await db.execute(
                "UPDATE users SET wallet_balance = wallet_balance + ? WHERE telegram_id = ?",
                (amount, int(user_id)),
            )
            await _insert_wallet_ledger(
                db, int(user_id), type_, amount, 0, new_balance, held,
                transaction_id, description,
            )
            await db.commit()
            return {
                "ok": True,
                "balance": new_balance,
                "held": held,
                "available": new_balance - held,
            }
        except Exception:
            await db.rollback()
            raise


async def manual_adjust_wallet(user_id: int, delta: int,
                               description: str | None = None) -> dict:
    """افزایش/کاهش دستی موجودی؛ کاهش هرگز از موجودی قابل‌استفاده (بدون مبالغ رزروشده) بیشتر نمی‌شود."""
    delta = int(delta)
    if delta == 0:
        summary = await get_wallet_summary(user_id)
        user = await get_user(int(user_id))
        if not user:
            return {"ok": False, "error": "user_not_found"}
        return {"ok": True, **summary}
    async with aiosqlite.connect(DB_NAME, isolation_level=None) as db:
        db.row_factory = aiosqlite.Row
        await db.execute("BEGIN IMMEDIATE")
        try:
            balance, held = await _wallet_balance_and_held(db, int(user_id))
            if balance is None:
                await db.rollback()
                return {"ok": False, "error": "user_not_found"}
            available = int(balance) - int(held)
            new_balance = int(balance) + delta
            if new_balance < 0 or (delta < 0 and available + delta < 0):
                await db.rollback()
                return {
                    "ok": False,
                    "error": "insufficient_available",
                    "balance": int(balance),
                    "held": int(held),
                    "available": available,
                }
            await db.execute(
                "UPDATE users SET wallet_balance = ? WHERE telegram_id = ?",
                (new_balance, int(user_id)),
            )
            ledger_type = "manual_add" if delta > 0 else "manual_deduct"
            await _insert_wallet_ledger(
                db, int(user_id), ledger_type, delta, 0, new_balance, held,
                None, description or "تغییر دستی موجودی توسط ادمین",
            )
            await db.commit()
            return {
                "ok": True,
                "balance": new_balance,
                "held": held,
                "available": new_balance - held,
            }
        except Exception:
            await db.rollback()
            raise


def _snapshot_order_columns(snapshot_json: str | None) -> tuple[str | None, int | None, int | None]:
    """(plan_type, volume_gb, price_per_gb) از اسنپ‌شات سفارش برای ستون‌های گزارش‌گیری."""
    try:
        plan = json.loads(snapshot_json) if snapshot_json else None
    except (TypeError, ValueError):
        plan = None
    if not isinstance(plan, dict):
        return None, None, None
    plan_type = plan.get("type")
    volume = plan.get("volume_gb")
    ppg = plan.get("price_per_gb")
    try:
        volume = int(volume) if volume is not None else None
    except (TypeError, ValueError):
        volume = None
    try:
        ppg = int(ppg) if ppg is not None else None
    except (TypeError, ValueError):
        ppg = None
    return (str(plan_type) if plan_type is not None else None, volume, ppg)


async def _custom_volume_checkout_snapshot(conn, volume_gb: int) -> str | None:
    """ساخت اسنپ‌شات پلن حجم دلخواه از تنظیمات فعلی، در همان تراکنش/قفل نوشتن DB."""
    import custom_volume

    cursor = await conn.execute(
        "SELECT key, value FROM app_settings WHERE key IN (?, ?, ?, ?, ?)",
        (
            custom_volume.SETTING_ENABLED,
            custom_volume.SETTING_MIN_GB,
            custom_volume.SETTING_MAX_GB,
            custom_volume.SETTING_PRICE_PER_GB,
            custom_volume.SETTING_DURATION_DAYS,
        ),
    )
    raw = {row[0]: row[1] for row in await cursor.fetchall()}
    settings = custom_volume.settings_from_raw(raw)
    if not settings.get("enabled"):
        return None
    try:
        volume = int(volume_gb)
    except (TypeError, ValueError):
        return None
    if volume < int(settings["min_gb"]) or volume > int(settings["max_gb"]):
        return None
    cursor = await conn.execute(
        "SELECT value FROM bot_texts WHERE key = ?", (custom_volume.TEXT_TITLE_FORMAT,)
    )
    row = await cursor.fetchone()
    title_template = ""
    if row and row[0] is not None:
        title_template = str(row[0])
    if not title_template.strip():
        from defaults import get_default_texts

        title_template = get_default_texts()[custom_volume.TEXT_TITLE_FORMAT][0]
    plan = custom_volume.plan_from_settings(volume, settings, title_template)
    return json.dumps(plan, ensure_ascii=False)


async def _checkout_plan(conn, plan_key: str, price: int, expected_plan: dict | None) -> str | None:
    # Must run under the same write lock as the order and hold.
    import custom_volume

    if str(plan_key) == custom_volume.CUSTOM_PLAN_KEY:
        volume = expected_plan.get("volume_gb") if isinstance(expected_plan, dict) else None
        if type(volume) is not int or volume <= 0:
            return None
        snapshot = await _custom_volume_checkout_snapshot(conn, volume)
        if not snapshot:
            return None
        current = json.loads(snapshot)
        if int(current.get("price") or 0) != int(price):
            return None
        if expected_plan is not None and current != expected_plan:
            return None
        return snapshot
    cursor = await conn.execute(
        f"SELECT {_PLAN_JSON} FROM plans WHERE plan_key = ? AND price = ?", (plan_key, price)
    )
    row = await cursor.fetchone()
    if not row or (expected_plan is not None and json.loads(row[0]) != expected_plan):
        return None
    return row[0]


async def create_purchase_order_with_hold(user_id: int, plan_key: str, amount: int,
                                          original_amount: int | None = None,
                                          discount_code: str | None = None,
                                          discount_amount: int = 0,
                                          idempotency_key: str | None = None,
                                          renewal_username: str | None = None,
                                          renewal_source_id: int | None = None,
                                          expected_amount: int | None = None,
                                          expected_plan: dict | None = None) -> dict:
    """ثبت سفارش خرید + رزرو مبلغ (هولد) در یک تراکنش اتمیک.

    موجودی کیف پول در این مرحله کسر نمی‌شود؛ فقط «قابل‌استفاده» کاهش می‌یابد تا
    از خرج‌شدن دوباره جلوگیری شود. کسر واقعی هنگام تحویل موفق انجام می‌شود.
    اگر idempotency_key تکراری برای همان کاربر ارسال شود، سفارش قبلی برگردانده
    می‌شود (بدون ساخت سفارش/هولد جدید)؛ برای جلوگیری از double-tap.
    """
    amount = int(amount)
    if amount < 0:
        return {"ok": False, "error": "invalid_amount"}
    idem_key = str(idempotency_key).strip()[:128] if idempotency_key else None
    if idem_key == "":
        idem_key = None
    async with aiosqlite.connect(DB_NAME, isolation_level=None) as db:
        db.row_factory = aiosqlite.Row
        await db.execute("BEGIN IMMEDIATE")
        try:
            if idem_key:
                if await _checkout_cancelled(db, user_id, idem_key):
                    await db.rollback()
                    return {"ok": False, "error": "cancelled"}
                cursor = await db.execute(
                    "SELECT * FROM transactions WHERE user_id = ? AND idempotency_key = ?",
                    (int(user_id), idem_key),
                )
                existing = await cursor.fetchone()
                if existing:
                    balance, held = await _wallet_balance_and_held(db, int(user_id))
                    await db.rollback()
                    return {
                        "ok": True,
                        "duplicate": True,
                        "tx_id": int(existing["id"]),
                        "amount": int(existing["amount"] or 0),
                        "balance": int(balance or 0),
                        "held": int(held or 0),
                        "available": int(balance or 0) - int(held or 0),
                    }
            original = int(original_amount) if original_amount is not None else amount
            snapshot = await _checkout_plan(db, plan_key, original, expected_plan)
            if not snapshot or (expected_amount is not None and expected_amount != amount):
                await db.rollback()
                return {"ok": False, "error": "price_changed"}
            balance, held = await _wallet_balance_and_held(db, int(user_id))
            if balance is None:
                await db.rollback()
                return {"ok": False, "error": "user_not_found"}
            available = int(balance) - int(held)
            if available < amount:
                await db.rollback()
                return {
                    "ok": False, "error": "insufficient_balance",
                    "balance": int(balance), "held": int(held), "available": available,
                }
            plan_type, volume_gb, price_per_gb = _snapshot_order_columns(snapshot)
            cursor = await db.execute(
                """INSERT INTO transactions
                   (user_id, amount, type, status, plan_key, original_amount,
                    discount_code, discount_amount, payment_state, payment_method,
                    idempotency_key, plan_snapshot, renewal_username, renewal_source_id,
                    plan_type, volume_gb, price_per_gb)
                   VALUES (?, ?, 'purchase', 'awaiting_delivery', ?, ?, ?, ?, 'held', 'wallet', ?, ?, ?, ?, ?, ?, ?)""",
                (int(user_id), amount, plan_key, original, discount_code, int(discount_amount or 0),
                 idem_key, snapshot, renewal_username, renewal_source_id,
                 plan_type, volume_gb, price_per_gb),
            )
            tx_id = cursor.lastrowid
            cursor = await db.execute(
                """INSERT INTO wallet_holds (transaction_id, user_id, amount, status)
                   VALUES (?, ?, ?, 'active')""",
                (tx_id, int(user_id), amount),
            )
            hold_id = cursor.lastrowid
            new_held = int(held) + amount
            await _insert_wallet_ledger(
                db, int(user_id), "purchase_hold", 0, amount,
                int(balance), new_held, tx_id, f"رزرو مبلغ سفارش #{tx_id}",
            )
            await db.commit()
            return {
                "ok": True,
                "tx_id": tx_id,
                "hold_id": hold_id,
                "amount": amount,
                "balance": int(balance),
                "held": new_held,
                "available": int(balance) - new_held,
            }
        except Exception:
            await db.rollback()
            raise


async def _ensure_purchase_hold(db, tx) -> bool:
    """Called only inside the same BEGIN IMMEDIATE that claims the order."""
    if tx['payment_state'] in ('legacy_charged', 'charged'):
        return True
    tx_id, uid, amount = tx['id'], tx['user_id'], tx['amount']
    hold = await db.execute(
        "SELECT user_id, amount FROM wallet_holds WHERE transaction_id=? AND status='active'",
        (tx_id,),
    )
    existing = await hold.fetchone()
    if existing:
        return existing['user_id'] == uid and existing['amount'] == amount
    balance, held = await _wallet_balance_and_held(db, uid)
    if balance is None or amount < 0 or balance - held < amount:
        return False
    await db.execute(
        "INSERT INTO wallet_holds (transaction_id, user_id, amount, status) VALUES (?, ?, ?, 'active')",
        (tx_id, uid, amount),
    )
    await db.execute("UPDATE transactions SET payment_state='held' WHERE id=?", (tx_id,))
    await _insert_wallet_ledger(db, uid, 'purchase_hold', 0, amount, balance, held + amount,
                                tx_id, f'رزرو مجدد مبلغ سفارش #{tx_id}')
    return True


async def fail_provisioning(tx_id: int, error: str, attempts: int, next_retry_at: int) -> bool:
    """Never release backing funds for an applied or still-ambiguous panel write."""
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute('BEGIN IMMEDIATE')
        claimed = await db.execute(
            "UPDATE transactions SET status='failed' WHERE id=? AND type='purchase' AND status='approved'",
            (tx_id,),
        )
        if claimed.rowcount != 1:
            return False
        await db.execute(
            """UPDATE provisioned_services SET attempts=?, last_error=?, next_retry_at=?,
                   status=CASE WHEN status='uncertain' THEN status ELSE 'failed' END,
                   updated_at=CURRENT_TIMESTAMP WHERE transaction_id=?""",
            (attempts, error, next_retry_at, tx_id),
        )
        hold = await db.execute(
            """SELECT h.user_id, h.amount FROM wallet_holds h
               JOIN provisioned_services ps ON ps.transaction_id=h.transaction_id
               WHERE h.transaction_id=? AND h.status='active'
                 AND ps.applied=0 AND ps.status!='uncertain'""", (tx_id,),
        )
        active = await hold.fetchone()
        if active:
            uid, amount = active
            balance, held = await _wallet_balance_and_held(db, uid)
            await db.execute(
                """UPDATE wallet_holds SET status='released', released_at=CURRENT_TIMESTAMP,
                       updated_at=CURRENT_TIMESTAMP WHERE transaction_id=? AND status='active'""",
                (tx_id,),
            )
            await db.execute("UPDATE transactions SET payment_state='released' WHERE id=?", (tx_id,))
            await _insert_wallet_ledger(db, uid, 'purchase_release', 0, -amount, balance,
                                        held - amount, tx_id, f'ساخت ناموفق سفارش #{tx_id}: {error[:100]}')
        await db.commit()
    return True


async def finalize_order_payment(tx_id: int, expected_status: str | None = None,
                                 new_status: str = "provisioned") -> dict:
    """نهایی‌سازی پرداخت یک سفارش پس از تحویل موفق (اتمیک و idempotent).

    - اگر سفارش legacy_charged/charged باشد: فقط وضعیت عوض می‌شود (دوباره کسر نمی‌شود).
    - در غیر این صورت هولد فعال به کسر واقعی موجودی تبدیل (capture) می‌شود و
      وضعیت سفارش هم در همان تراکنش تغییر می‌کند.
    """
    tx_id = int(tx_id)
    async with aiosqlite.connect(DB_NAME, isolation_level=None) as db:
        db.row_factory = aiosqlite.Row
        await db.execute("BEGIN IMMEDIATE")
        try:
            cursor = await db.execute("SELECT * FROM transactions WHERE id = ?", (tx_id,))
            tx = await cursor.fetchone()
            if not tx or tx["type"] != "purchase":
                await db.rollback()
                return {"ok": False, "error": "not_found"}
            if tx["status"] == "cancelled" or tx["refunded_at"] or tx["payment_state"] == "refunded":
                await db.rollback()
                return {"ok": False, "error": "order_cancelled"}
            if tx["payment_state"] in ("legacy_charged", "charged"):
                if expected_status and tx["status"] not in (expected_status, new_status):
                    await db.rollback()
                    return {"ok": False, "error": "status_mismatch",
                            "current_status": tx["status"]}
                if tx["status"] != new_status:
                    await db.execute(
                        "UPDATE transactions SET status = ? WHERE id = ?",
                        (new_status, tx_id),
                    )
                await db.commit()
                return {"ok": True, "already_paid": True, "charged": 0,
                        "payment_state": tx["payment_state"]}
            if expected_status and tx["status"] not in (expected_status, new_status):
                await db.rollback()
                return {"ok": False, "error": "status_mismatch",
                        "current_status": tx["status"]}

            uid = int(tx["user_id"])
            cursor = await db.execute(
                """SELECT * FROM wallet_holds
                   WHERE transaction_id = ? AND status = 'active' ORDER BY id DESC LIMIT 1""",
                (tx_id,),
            )
            hold = await cursor.fetchone()
            hold = dict(hold) if hold else None
            balance, held = await _wallet_balance_and_held(db, uid)
            if balance is None:
                await db.rollback()
                return {"ok": False, "error": "user_not_found"}

            if not hold:
                hold_amount = int(tx["amount"] or 0)
                if hold_amount > 0:
                    available = int(balance) - int(held)
                    if available < hold_amount:
                        await db.rollback()
                        return {
                            "ok": False, "error": "insufficient_balance",
                            "balance": int(balance), "held": int(held),
                            "available": available,
                        }
                    cursor = await db.execute(
                        """INSERT INTO wallet_holds
                           (transaction_id, user_id, amount, status)
                           VALUES (?, ?, ?, 'active')""",
                        (tx_id, uid, hold_amount),
                    )
                    hold_id = cursor.lastrowid
                    await _insert_wallet_ledger(
                        db, uid, "purchase_hold", 0, hold_amount, int(balance),
                        int(held) + hold_amount, tx_id,
                        f"رزرو مبلغ سفارش #{tx_id}",
                    )
                    held = int(held) + hold_amount
                    hold = {"id": hold_id, "amount": hold_amount, "user_id": uid}
                else:
                    hold = {"id": None, "amount": 0, "user_id": uid}

            amount = int(hold["amount"])
            if int(balance) < amount:
                await db.rollback()
                return {
                    "ok": False, "error": "insufficient_balance",
                    "balance": int(balance), "held": int(held),
                    "available": int(balance) - int(held),
                }
            new_balance = int(balance) - amount
            cursor = await db.execute(
                """UPDATE users SET wallet_balance = wallet_balance - ?
                   WHERE telegram_id = ? AND wallet_balance >= ?""",
                (amount, uid, amount),
            )
            if cursor.rowcount != 1:
                await db.rollback()
                return {"ok": False, "error": "insufficient_balance",
                        "balance": int(balance), "held": int(held)}
            if hold.get("id") is not None:
                await db.execute(
                    """UPDATE wallet_holds
                       SET status = 'captured', captured_at = CURRENT_TIMESTAMP,
                           updated_at = CURRENT_TIMESTAMP
                       WHERE id = ?""",
                    (int(hold["id"]),),
                )
            new_held = max(0, int(held) - amount)
            await db.execute(
                """UPDATE transactions
                   SET status = ?, payment_state = 'charged'
                   WHERE id = ?""",
                (new_status, tx_id),
            )
            await _insert_wallet_ledger(
                db, uid, "purchase_charge", -amount, -amount, new_balance,
                new_held, tx_id, f"پرداخت سفارش #{tx_id} پس از تحویل موفق",
            )
            await db.commit()
            return {
                "ok": True,
                "charged": amount,
                "balance": new_balance,
                "held": new_held,
                "available": new_balance - new_held,
                "hold_id": hold.get("id"),
            }
        except Exception:
            await db.rollback()
            raise


async def approve_charge_transaction(tx_id: int, amount: int) -> dict:
    """تایید اتمیک شارژ: claim وضعیت pending→approved + افزایش موجودی + ثبت دفتر."""
    amount = int(amount)
    if amount <= 0:
        return {"ok": False, "error": "invalid_amount"}
    tx_id = int(tx_id)
    async with aiosqlite.connect(DB_NAME, isolation_level=None) as db:
        db.row_factory = aiosqlite.Row
        await db.execute("BEGIN IMMEDIATE")
        try:
            cursor = await db.execute("SELECT * FROM transactions WHERE id = ?", (tx_id,))
            tx = await cursor.fetchone()
            if not tx or tx["type"] != "charge":
                await db.rollback()
                return {"ok": False, "error": "not_found"}
            if tx["status"] != "pending":
                await db.rollback()
                return {"ok": False, "error": "already_processed"}
            uid = int(tx["user_id"])
            balance, held = await _wallet_balance_and_held(db, uid)
            if balance is None:
                await db.rollback()
                return {"ok": False, "error": "user_not_found"}
            await db.execute(
                "UPDATE transactions SET status = 'approved', amount = ? WHERE id = ?",
                (amount, tx_id),
            )
            new_balance = int(balance) + amount
            await db.execute(
                "UPDATE users SET wallet_balance = wallet_balance + ? WHERE telegram_id = ?",
                (amount, uid),
            )
            await _insert_wallet_ledger(
                db, uid, "topup", amount, 0, new_balance, held, tx_id,
                f"تایید شارژ کیف پول (تراکنش #{tx_id})",
            )
            await db.commit()
            return {"ok": True, "balance": new_balance, "held": held,
                    "available": new_balance - held, "user_id": uid}
        except Exception:
            await db.rollback()
            raise


async def reject_charge_transaction(tx_id: int, reason: str | None = None) -> dict:
    """رد اتمیک شارژ: claim وضعیت pending→rejected و ذخیره دلیل اختیاری."""
    tx_id = int(tx_id)
    reason = (str(reason).strip()[:300] or None) if reason is not None else None
    async with aiosqlite.connect(DB_NAME, isolation_level=None) as db:
        db.row_factory = aiosqlite.Row
        await db.execute("BEGIN IMMEDIATE")
        try:
            cursor = await db.execute("SELECT * FROM transactions WHERE id = ?", (tx_id,))
            tx = await cursor.fetchone()
            if not tx or tx["type"] != "charge":
                await db.rollback()
                return {"ok": False, "error": "not_found"}
            if tx["status"] != "pending":
                await db.rollback()
                return {"ok": False, "error": "already_processed"}
            await db.execute(
                "UPDATE transactions SET status = 'rejected', reject_reason = ? WHERE id = ?",
                (reason, tx_id),
            )
            await db.commit()
            return {
                "ok": True,
                "user_id": int(tx["user_id"]),
                "amount": int(tx["amount"] or 0),
                "tx_id": tx_id,
                "reject_reason": reason,
            }
        except Exception:
            await db.rollback()
            raise


async def claim_manual_delivery(tx_id: int) -> bool:
    """Claim a funded pending order before contacting Telegram."""
    async with aiosqlite.connect(DB_NAME) as db:
        cursor = await db.execute(
            """UPDATE transactions SET status = 'delivering'
               WHERE id = ? AND type = 'purchase' AND status = 'awaiting_delivery'
                 AND refunded_at IS NULL
                 AND (payment_state IN ('legacy_charged', 'charged') OR
                      (payment_state = 'held' AND EXISTS (
                          SELECT 1 FROM wallet_holds h WHERE h.transaction_id = transactions.id
                            AND h.user_id = transactions.user_id AND h.amount = transactions.amount
                            AND h.status = 'active')))
                 AND NOT EXISTS (SELECT 1 FROM provisioned_services ps
                                 WHERE ps.transaction_id = transactions.id
                                   AND (ps.applied = 1 OR ps.status = 'uncertain'))""",
            (tx_id,),
        )
        await db.commit()
        return cursor.rowcount == 1


async def recover_interrupted_manual_deliveries() -> int:
    """Only on bot startup: do not infer whether an interrupted send reached Telegram."""
    async with aiosqlite.connect(DB_NAME) as db:
        cursor = await db.execute(
            """UPDATE transactions SET status = 'delivery_uncertain'
               WHERE type = 'purchase' AND (status = 'delivering' OR
                     (status = 'delivered' AND payment_state = 'held'))"""
        )
        await db.commit()
        return cursor.rowcount


async def reconcile_manual_delivery(tx_id: int, delivered: bool) -> bool:
    """Resolve only an interrupted manual send, without repeating the send itself."""
    if delivered:
        tx = await get_transaction(tx_id)
        if not tx or tx["status"] != "delivery_uncertain":
            return False
        result = await finalize_order_payment(tx_id, expected_status="delivery_uncertain",
                                              new_status="delivered")
        if not result["ok"] or result.get("already_paid") and tx["payment_state"] == "held":
            return False
    elif not await claim_transaction(tx_id, "purchase", "delivery_uncertain", "awaiting_delivery"):
        return False
    await add_order_history(tx_id, "manual_reconciled", "admin", actor_username="refund_orders.py",
                            detail="delivered" if delivered else "not_delivered")
    return True


# A paid extension, an uncertain write, or another user of the same account
# requires reconciliation; never disable a shared account as a side effect.
_REFUND_SAFE_PANEL = """
    COALESCE(ps.status, '') != 'uncertain'
    AND (COALESCE(ps.applied, 0) = 0 OR (
         ps.action = 'create' AND ps.user_id = t.user_id
         AND (ps.panel_username = 'tg' || t.user_id || '_' || t.id
              OR EXISTS (
                  SELECT 1 FROM panel_username_reservations r
                  WHERE r.username = ps.panel_username
                    AND r.kind = 'paid'
                    AND r.transaction_id = t.id
                    AND r.user_id = t.user_id
              ))
         AND NOT EXISTS (
            SELECT 1 FROM provisioned_services other
            JOIN transactions ot ON ot.id = other.transaction_id
            WHERE other.panel_username = ps.panel_username AND other.transaction_id != t.id
              AND ot.status != 'cancelled'
              AND (other.applied = 1 OR other.status = 'uncertain'
                   OR ot.status IN ('approved', 'provisioned', 'delivered'))
         )
    ))
"""


async def find_refund_candidates() -> list[dict]:
    """Only charged, unfulfilled orders; never offer an in-progress send or extension."""
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            f"""SELECT t.id, t.user_id, t.amount, t.plan_key, t.status, t.payment_state,
                      t.created_at, t.original_amount, t.discount_code, t.discount_amount,
                      u.username, u.first_name,
                      ps.status AS service_status, ps.panel_username,
                      ps.last_error AS service_error
               FROM transactions t
               LEFT JOIN users u ON u.telegram_id = t.user_id
               LEFT JOIN provisioned_services ps ON ps.transaction_id = t.id
               WHERE t.type = 'purchase'
                 AND COALESCE(t.refunded_at, '') = ''
                 AND t.status IN ('awaiting_delivery', 'pending', 'failed', 'refund_pending')
                 AND {_REFUND_SAFE_PANEL}
                 AND (t.payment_state IN ('legacy_charged', 'charged')
                      OR (t.payment_state IS NULL AND t.amount > 0))
               ORDER BY t.id DESC"""
        )
        rows = await cursor.fetchall()
    return [dict(r) for r in rows]


async def refund_purchase_order(tx_id: int, admin_username: str | None = None,
                                reason: str | None = None) -> dict:
    """Compatibility for old DB callers. Cleanup requiring a panel must use services."""
    result = await refund_order_to_wallet(tx_id, admin_username, reason)
    if result.get("already"):
        return {**result, "ok": True}
    return result


# ===================== تاریخچه سفارش، تایید خودکار و بازگشت وجه =====================

async def add_order_history(transaction_id: int, event: str, actor_type: str = "system",
                            actor_id: int | None = None, actor_username: str | None = None,
                            detail: str | None = None) -> None:
    """ثبت یک رویداد در تاریخچه یک سفارش (برای audit در پنل وب)."""
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute(
            """INSERT INTO order_history
               (transaction_id, event, actor_type, actor_id, actor_username, detail)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (int(transaction_id), str(event), str(actor_type or "system"),
             actor_id, actor_username, (str(detail)[:500] if detail is not None else None)),
        )
        await db.commit()


async def list_order_history(transaction_id: int) -> list[dict]:
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            """SELECT * FROM order_history
               WHERE transaction_id = ? ORDER BY id ASC""",
            (int(transaction_id),),
        )
        rows = await cursor.fetchall()
    return [dict(r) for r in rows]


async def get_order_history_map(transaction_ids: list[int]) -> dict[int, list[dict]]:
    ids = [int(i) for i in transaction_ids if int(i) > 0]
    if not ids:
        return {}
    placeholders = ",".join("?" for _ in ids)
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            f"""SELECT * FROM order_history
                WHERE transaction_id IN ({placeholders}) ORDER BY id ASC""",
            ids,
        )
        rows = await cursor.fetchall()
    result: dict[int, list[dict]] = {i: [] for i in ids}
    for row in rows:
        result.setdefault(int(row["transaction_id"]), []).append(dict(row))
    return result


async def count_auto_approved_for_user(user_id: int, since_ts: int) -> int:
    """تعداد سفارش‌های تایید خودکارشده یک کاربر از زمان مشخص (ابتدای روز)."""
    async with aiosqlite.connect(DB_NAME) as db:
        cursor = await db.execute(
            """SELECT COUNT(*) FROM transactions
               WHERE user_id = ? AND type = 'purchase' AND approval_mode = 'auto'
                 AND auto_approved_at IS NOT NULL AND auto_approved_at >= ?""",
            (int(user_id), int(since_ts)),
        )
        row = await cursor.fetchone()
    return int(row[0] if row else 0)


async def claim_purchase_for_approval(tx_id: int, *, auto: bool = False,
                                      instant: bool = False,
                                      retry: bool = False,
                                      actor_username: str | None = None,
                                      actor_id: int | None = None,
                                      daily_limit: int = 0,
                                      day_start_ts: int | None = None,
                                      now_ts: int | None = None) -> dict:
    """claim اتمیک سفارش awaiting_delivery → approved همراه با ثبت auto/instant/manual.

    instant=True مسیر «ارسال فوری از کیف پول» است (جدا از حالت تایید خودکار و بدون
    سهمیه روزانه آن). خروجی: {"ok": True, "approval_mode": "auto"|"instant"|"manual"}
    یا {"ok": False, "error": ...}
    """
    tx_id = int(tx_id)
    now_ts = int(now_ts if now_ts is not None else time.time())
    async with aiosqlite.connect(DB_NAME, isolation_level=None) as db:
        db.row_factory = aiosqlite.Row
        await db.execute("BEGIN IMMEDIATE")
        try:
            cursor = await db.execute("SELECT * FROM transactions WHERE id = ?", (tx_id,))
            tx = await cursor.fetchone()
            if not tx or tx["type"] != "purchase":
                await db.rollback()
                return {"ok": False, "error": "not_found"}
            if tx["status"] in ("approved", "refund_pending", "delivering", "delivery_uncertain"):
                await db.rollback()
                return {"ok": False, "error": "in_progress"}
            if tx["status"] in ("provisioned", "delivered"):
                await db.rollback()
                return {"ok": False, "error": "already_done"}
            if tx["status"] == "failed" and not retry:
                await db.rollback()
                return {"ok": False, "error": "failed_use_retry"}
            if tx["status"] == "cancelled" or tx["refunded_at"] or tx["payment_state"] == "refunded":
                await db.rollback()
                return {"ok": False, "error": "order_cancelled"}
            if tx["status"] != ("failed" if retry else "awaiting_delivery"):
                await db.rollback()
                return {"ok": False, "error": "invalid_status"}
            if auto and int(daily_limit or 0) > 0 and day_start_ts is not None:
                cursor = await db.execute(
                    """SELECT COUNT(*) FROM transactions
                       WHERE user_id = ? AND type = 'purchase' AND approval_mode = 'auto'
                         AND auto_approved_at IS NOT NULL AND auto_approved_at >= ?""",
                    (int(tx["user_id"]), int(day_start_ts)),
                )
                count = int((await cursor.fetchone())[0])
                if count >= int(daily_limit):
                    await db.rollback()
                    return {"ok": False, "error": "daily_limit", "count": count,
                            "daily_limit": int(daily_limit)}
            if not await _ensure_purchase_hold(db, tx):
                await db.rollback()
                return {"ok": False, "error": "insufficient_balance"}
            await db.execute(
                """INSERT INTO provisioned_services (transaction_id, user_id, panel_username)
                   VALUES (?, ?, '') ON CONFLICT(transaction_id) DO UPDATE SET
                       next_retry_at=NULL, updated_at=CURRENT_TIMESTAMP""",
                (tx_id, tx['user_id']),
            )
            if retry:
                await db.execute("UPDATE transactions SET status='approved' WHERE id=?", (tx_id,))
                await db.execute(
                    """INSERT INTO order_history (transaction_id, event, actor_type, detail)
                       VALUES (?, 'retry_started', ?, ?)""",
                    (tx_id, 'system' if auto else 'admin', 'auto_retry' if auto else 'manual_retry'),
                )
                await db.commit()
                return {"ok": True, "approval_mode": tx['approval_mode']}
            if instant:
                approval_mode = "instant"
                approved_by = "instant_wallet"
                auto_approved_at = 0
                event = "instant_approved"
                actor_type = "system"
                history_actor_id = None
                history_actor_username = "instant_wallet"
                detail = "instant_wallet"
            elif auto:
                approval_mode = "auto"
                approved_by = "auto"
                auto_approved_at = now_ts
                event = "auto_approved"
                actor_type = "auto"
                history_actor_id = None
                history_actor_username = "auto"
                detail = "auto"
            else:
                approval_mode = "manual"
                approved_by = actor_username or None
                auto_approved_at = 0
                event = "manual_approved"
                actor_type = "admin"
                history_actor_id = actor_id
                history_actor_username = actor_username
                detail = actor_username or "manual"
            cursor = await db.execute(
                """UPDATE transactions
                   SET status = 'approved', approval_mode = ?, approved_by = ?,
                       auto_approved_at = ?
                   WHERE id = ? AND type = 'purchase' AND status = 'awaiting_delivery'
                     AND COALESCE(refunded_at, '') = ''""",
                (approval_mode, approved_by, auto_approved_at, tx_id),
            )
            if cursor.rowcount != 1:
                await db.rollback()
                return {"ok": False, "error": "in_progress"}
            await db.execute(
                """INSERT INTO order_history
                   (transaction_id, event, actor_type, actor_id, actor_username, detail)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (tx_id, event, actor_type, history_actor_id,
                 history_actor_username, detail),
            )
            await db.commit()
            return {"ok": True, "approval_mode": approval_mode}
        except Exception:
            await db.rollback()
            raise


async def record_admin_order_message(transaction_id: int, admin_id: int,
                                     message_id: int, kind: str = "new_purchase") -> None:
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute(
            """INSERT INTO admin_order_messages
               (transaction_id, admin_id, message_id, kind)
               VALUES (?, ?, ?, ?)""",
            (int(transaction_id), int(admin_id), int(message_id), str(kind or "new_purchase")),
        )
        await db.commit()


async def get_admin_order_messages(transaction_id: int) -> list[dict]:
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            """SELECT * FROM admin_order_messages
               WHERE transaction_id = ? ORDER BY id ASC""",
            (int(transaction_id),),
        )
        rows = await cursor.fetchall()
    return [dict(r) for r in rows]


async def refund_order_to_wallet(tx_id: int, admin_username: str | None = None,
                                 reason: str | None = None, *,
                                 begin_cleanup: bool = False,
                                 disabled_username: str | None = None) -> dict:
    """«عدم ارسال و بازگشت وجه به کیف پول» — اتمیک و دقیقاً یک بار.

    - سفارش‌های تحویل‌شده/ساخته‌شده (provisioned/delivered) قابل بازگشت نیستند.
    - سفارش در حال پردازش (approved) قابل بازگشت نیست.
    - سفارش هولدشده: هولد آزاد می‌شود و مبلغ در دفتر کیف پول با نوع refund ثبت می‌شود
      (موجودی کل تغییر نمی‌کند چون قبلاً کسر نشده بود؛ موجودی قابل‌استفاده کامل می‌شود).
    - سفارش پرداخت‌شده/فیشی (charged/legacy_charged): مبلغ نهایی پرداخت‌شده به کیف پول
      اضافه و در دفتر به‌عنوان refund ثبت می‌شود.
    - کد تخفیف مصرف‌شده آزاد می‌شود و رویداد refunded در تاریخچه سفارش ثبت می‌شود.
    """
    tx_id = int(tx_id)
    reason = str(reason).strip()[:300] if reason is not None and str(reason).strip() else None
    async with aiosqlite.connect(DB_NAME, isolation_level=None) as db:
        db.row_factory = aiosqlite.Row
        await db.execute("BEGIN IMMEDIATE")
        try:
            cursor = await db.execute("SELECT * FROM transactions WHERE id = ?", (tx_id,))
            tx = await cursor.fetchone()
            if not tx or tx["type"] != "purchase":
                await db.rollback()
                return {"ok": False, "error": "not_found"}
            if tx["status"] == "cancelled" or tx["refunded_at"] or tx["payment_state"] == "refunded":
                await db.rollback()
                return {"ok": False, "error": "already_refunded", "already": True,
                        "transaction_id": tx_id,
                        "refunded_amount": int(tx["refund_amount"] or 0)}
            if tx["status"] in ("delivered", "provisioned"):
                await db.rollback()
                return {"ok": False, "error": "already_delivered", "status": tx["status"]}
            if tx["status"] not in ("awaiting_delivery", "failed", "pending", "refund_pending"):
                await db.rollback()
                return {"ok": False, "error": "in_progress"}

            # The CLI runs in a separate process. Persist an exclusive cleanup claim before
            # disabling the panel account; do not hold SQLite's write lock over HTTP.
            cursor = await db.execute(
                f"""SELECT ps.applied, ps.panel_username FROM transactions t
                    LEFT JOIN provisioned_services ps ON ps.transaction_id = t.id
                    WHERE t.id = ? AND {_REFUND_SAFE_PANEL}""", (tx_id,)
            )
            service = await cursor.fetchone()
            if not service:
                await db.rollback()
                return {"ok": False, "error": "reconciliation_required"}
            if service["applied"]:
                username = service["panel_username"]
                if begin_cleanup:
                    await db.execute(
                        """UPDATE transactions SET status = 'refund_pending',
                           refund_reason = COALESCE(?, refund_reason) WHERE id = ?""",
                        (reason, tx_id),
                    )
                    await db.commit()
                    return {"ok": False, "error": "panel_cleanup_required", "panel_username": username}
                if tx["status"] != "refund_pending" or username != disabled_username:
                    await db.rollback()
                    return {"ok": False, "error": "panel_cleanup_required"}
            elif tx["status"] == "refund_pending" or disabled_username is not None:
                await db.rollback()
                return {"ok": False, "error": "reconciliation_required"}

            uid = int(tx["user_id"])
            balance, held = await _wallet_balance_and_held(db, uid)
            if balance is None:
                await db.rollback()
                return {"ok": False, "error": "user_not_found"}
            paid_amount = max(0, int(tx["amount"] or 0))
            payment_method = str(tx["payment_method"] or "").strip().lower()
            if payment_method not in ("wallet", "receipt"):
                payment_method = "receipt" if tx["receipt_photo_id"] else "wallet"
            cursor = await db.execute(
                """SELECT * FROM wallet_holds
                   WHERE transaction_id = ? AND status = 'active' ORDER BY id DESC LIMIT 1""",
                (tx_id,),
            )
            active_hold = await cursor.fetchone()
            note = f"سفارش #{tx_id}" + (f" — {reason}" if reason else "")
            if admin_username:
                note += f" (ادمین: {admin_username})"
            payment_state = str(tx["payment_state"] or "").strip().lower()
            credited = released = 0
            new_balance = int(balance)
            new_held = int(held)

            if active_hold:
                hold_amount = int(active_hold["amount"])
                await db.execute(
                    """UPDATE wallet_holds
                       SET status = 'released', released_at = CURRENT_TIMESTAMP,
                           updated_at = CURRENT_TIMESTAMP
                       WHERE id = ?""",
                    (int(active_hold["id"]),),
                )
                new_held = max(0, int(held) - hold_amount)
                released = hold_amount
                await _insert_wallet_ledger(
                    db, uid, "refund", released, -hold_amount, new_balance,
                    new_held, tx_id,
                    f"عدم ارسال و بازگشت وجه به کیف پول (آزادسازی رزرو): {note}",
                )
                action = "refunded_hold"
            elif payment_state in ("legacy_charged", "charged") or (
                payment_state not in ("held", "released", "refunded")
                and tx["payment_state"] is None and paid_amount > 0
            ):
                # پرداخت نقدی/فیشی خارج از ربات یا سفارش قدیمی کسرشده → افزایش واقعی موجودی
                if paid_amount > 0:
                    new_balance = int(balance) + paid_amount
                    await db.execute(
                        "UPDATE users SET wallet_balance = wallet_balance + ? WHERE telegram_id = ?",
                        (paid_amount, uid),
                    )
                    await _insert_wallet_ledger(
                        db, uid, "refund", paid_amount, 0, new_balance, int(held), tx_id,
                        f"عدم ارسال و بازگشت وجه به کیف پول: {note}",
                    )
                    credited = paid_amount
                else:
                    await _insert_wallet_ledger(
                        db, uid, "refund", 0, 0, new_balance, int(held), tx_id,
                        f"عدم ارسال و لغو سفارش بدون مبلغ قابل بازگشت: {note}",
                    )
                action = "refunded"
            else:
                # سفارش هولدشده‌ای که هولد آن قبلاً آزاد شده (مثلاً provisioning ناموفق): پولی کسر نشده
                await _insert_wallet_ledger(
                    db, uid, "refund", 0, 0, new_balance, int(held), tx_id,
                    f"عدم ارسال و لغو سفارش (مبلغ قبلاً آزاد شده بود): {note}",
                )
                action = "cancelled"

            await db.execute(
                """UPDATE transactions
                   SET status = 'cancelled', payment_state = 'refunded',
                       refund_amount = ?, refunded_at = CURRENT_TIMESTAMP,
                       refund_reason = ?, refunded_by = ?
                   WHERE id = ?""",
                (credited + released, reason, admin_username, tx_id),
            )
            await db.execute(
                """UPDATE discount_redemptions
                   SET status = 'released', updated_at = CURRENT_TIMESTAMP
                   WHERE transaction_id = ? AND status IN ('reserved', 'used')""",
                (tx_id,),
            )
            detail_bits = [f"action={action}", f"credited={credited}", f"released={released}"]
            if reason:
                detail_bits.append(f"reason={reason}")
            await db.execute(
                """INSERT INTO order_history
                   (transaction_id, event, actor_type, actor_username, detail)
                   VALUES (?, 'refunded', 'admin', ?, ?)""",
                (tx_id, admin_username or "system", " | ".join(detail_bits)[:500]),
            )
            await db.commit()
            return {
                "ok": True,
                "action": action,
                "transaction_id": tx_id,
                "user_id": uid,
                "amount": paid_amount,
                "credited": credited,
                "released_amount": released,
                "refunded_amount": credited + released,
                "balance": new_balance,
                "held": new_held,
                "available": new_balance - new_held,
                "payment_method": payment_method,
                "payment_state": "refunded",
                "from_hold": bool(active_hold),
                "already": False,
            }
        except Exception:
            await db.rollback()
            raise


# ===================== کدهای تخفیف =====================

def _decode_allowed_plans(raw) -> list[str]:
    if not raw:
        return []
    if isinstance(raw, (list, tuple)):
        return [str(x) for x in raw if str(x).strip()]
    try:
        val = json.loads(raw)
        if isinstance(val, list):
            return [str(x) for x in val if str(x).strip()]
    except (TypeError, ValueError, json.JSONDecodeError):
        pass
    return [x.strip() for x in str(raw).split(",") if x.strip()]


def _discount_row_to_dict(row) -> dict:
    d = dict(row)
    d["allowed_plans"] = _decode_allowed_plans(d.get("allowed_plans"))
    d["is_active"] = bool(d.get("is_active"))
    return d


async def _expire_reservations(conn, ttl: int = DISCOUNT_RESERVATION_TTL):
    await conn.execute(
        """UPDATE discount_redemptions SET status = 'released', updated_at = CURRENT_TIMESTAMP
           WHERE status = 'reserved' AND created_at <= datetime('now', ?)""",
        (f"-{int(ttl)} seconds",),
    )


async def list_discount_codes_with_stats() -> list[dict]:
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        await _expire_reservations(db)
        await db.commit()
        cursor = await db.execute(
            """SELECT dc.*,
                      (SELECT COUNT(*) FROM discount_redemptions r
                        WHERE r.code_id = dc.id AND r.status = 'used') AS used_count,
                      (SELECT COUNT(*) FROM discount_redemptions r
                        WHERE r.code_id = dc.id AND r.status = 'reserved') AS reserved_count,
                      (SELECT COUNT(*) FROM discount_redemptions r
                        WHERE r.code_id = dc.id AND r.status = 'released') AS released_count,
                      (SELECT COALESCE(SUM(r.discount_amount), 0) FROM discount_redemptions r
                        WHERE r.code_id = dc.id AND r.status = 'used') AS total_discount
               FROM discount_codes dc
               ORDER BY dc.id DESC"""
        )
        rows = await cursor.fetchall()
    result = []
    for row in rows:
        d = _discount_row_to_dict(row)
        used = int(d.get("used_count") or 0)
        reserved = int(d.get("reserved_count") or 0)
        max_uses = d.get("max_uses")
        if max_uses is None:
            d["remaining_uses"] = None
        else:
            d["remaining_uses"] = max(0, int(max_uses) - used - reserved)
        result.append(d)
    return result


async def get_discount_code(code_id: int) -> dict | None:
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute("SELECT * FROM discount_codes WHERE id = ?", (code_id,))
        row = await cursor.fetchone()
    return _discount_row_to_dict(row) if row else None


async def get_discount_code_by_norm(code_norm: str) -> dict | None:
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            "SELECT * FROM discount_codes WHERE code_norm = ?", (code_norm,)
        )
        row = await cursor.fetchone()
    return _discount_row_to_dict(row) if row else None


async def create_discount_code(code: str, code_norm: str, percent: int,
                               max_uses: int | None, per_user_limit: int,
                               expires_at: int | None,
                               allowed_plans: list[str] | None,
                               is_active: bool = True) -> int:
    allowed_json = json.dumps(allowed_plans, ensure_ascii=False) if allowed_plans else None
    async with aiosqlite.connect(DB_NAME) as db:
        cursor = await db.execute(
            """INSERT INTO discount_codes
               (code, code_norm, percent, max_uses, per_user_limit, expires_at,
                allowed_plans, is_active)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (code, code_norm, int(percent), max_uses, int(per_user_limit),
             expires_at, allowed_json, 1 if is_active else 0),
        )
        await db.commit()
        return cursor.lastrowid


async def update_discount_code(code_id: int, fields: dict) -> bool:
    allowed = {
        "code", "code_norm", "percent", "max_uses", "per_user_limit",
        "expires_at", "allowed_plans", "is_active",
    }
    updates = {}
    for k, v in fields.items():
        if k not in allowed:
            continue
        if k == "allowed_plans":
            v = json.dumps(v, ensure_ascii=False) if v else None
        elif k == "is_active":
            v = 1 if v else 0
        updates[k] = v
    if not updates:
        return False
    set_clause = ", ".join(f"{k} = ?" for k in updates)
    async with aiosqlite.connect(DB_NAME) as db:
        cursor = await db.execute(
            f"UPDATE discount_codes SET {set_clause}, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            list(updates.values()) + [code_id],
        )
        await db.commit()
        return cursor.rowcount == 1


async def delete_discount_code(code_id: int) -> bool:
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute("DELETE FROM discount_redemptions WHERE code_id = ?", (code_id,))
        cursor = await db.execute("DELETE FROM discount_codes WHERE id = ?", (code_id,))
        await db.commit()
        return cursor.rowcount == 1


async def list_discount_redemptions(code_id: int, limit: int = 200) -> list[dict]:
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        await _expire_reservations(db)
        await db.commit()
        cursor = await db.execute(
            """SELECT r.*, u.username, u.first_name
               FROM discount_redemptions r
               LEFT JOIN users u ON u.telegram_id = r.user_id
               WHERE r.code_id = ?
               ORDER BY r.id DESC LIMIT ?""",
            (code_id, int(limit)),
        )
        rows = await cursor.fetchall()
    return [dict(r) for r in rows]


async def _discount_error(conn, code, user_id, plan_key, now_ts, exclude_id=None):
    if not code:
        return "not_found"
    if not code["is_active"]:
        return "inactive"
    if code["expires_at"] and code["expires_at"] <= now_ts:
        return "expired"
    allowed = _decode_allowed_plans(code["allowed_plans"])
    if allowed and plan_key not in allowed:
        return "plan"
    cursor = await conn.execute(
        """SELECT COUNT(*), COALESCE(SUM(user_id = ?), 0) FROM discount_redemptions
           WHERE code_id = ? AND status IN ('reserved', 'used') AND id IS NOT ?""",
        (user_id, code["id"], exclude_id),
    )
    total, personal = await cursor.fetchone()
    if code["max_uses"] is not None and total >= code["max_uses"]:
        return "limit"
    if personal >= code["per_user_limit"]:
        return "user_limit"
    return None


async def preview_discount(code_norm: str, user_id: int, plan_key: str, now_ts: int) -> dict:
    """Quote a discount without claiming a slot. Checkout rechecks it under lock."""
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        await _expire_reservations(db)
        cursor = await db.execute("SELECT * FROM discount_codes WHERE code_norm = ?", (code_norm,))
        code = await cursor.fetchone()
        error = await _discount_error(db, code, user_id, plan_key, now_ts)
        await db.commit()
    if error:
        return {"ok": False, "error": error}
    return {"ok": True, "percent": code["percent"]}


async def reserve_discount_redemption(code_norm: str, user_id: int, plan_key: str,
                                      plan_price: int, now_ts: int,
                                      reservation_ttl_seconds: int = DISCOUNT_RESERVATION_TTL,
                                      existing_id: int | None = None) -> dict:
    """رزرو اتمیک یک استفاده از کد تخفیف.

    با BEGIN IMMEDIATE همهٔ بررسی‌ها و درج رزرو در یک تراکنش انجام می‌شود تا در
    درخواست‌های هم‌زمان، سقف کل و سقف هر کاربر هرگز رد نشود. رزروهای کهنهٔ
    منقضی‌شده (قدیمی‌تر از TTL) پیش از شمارش آزاد می‌شوند.
    """
    async with aiosqlite.connect(DB_NAME, isolation_level=None) as db:
        db.row_factory = aiosqlite.Row
        await db.execute("BEGIN IMMEDIATE")
        try:
            await _expire_reservations(db, reservation_ttl_seconds)
            cursor = await db.execute(
                "SELECT * FROM discount_codes WHERE code_norm = ?", (code_norm,)
            )
            code = await cursor.fetchone()
            prior = None
            if existing_id and code:
                cursor = await db.execute(
                    """SELECT * FROM discount_redemptions WHERE id = ? AND user_id = ?
                       AND code_id = ? AND plan_key = ? AND status = 'reserved'""",
                    (existing_id, user_id, code["id"], plan_key),
                )
                prior = await cursor.fetchone()
            error = await _discount_error(db, code, user_id, plan_key, now_ts,
                                         prior["id"] if prior else None)
            if error:
                await db.commit()
                return {"ok": False, "error": error}

            percent = int(code["percent"])
            original = int(plan_price)
            discount_amount = (original * percent) // 100
            final_amount = max(0, original - discount_amount)
            if prior:
                redemption_id = prior["id"]
                await db.execute(
                    """UPDATE discount_redemptions SET original_amount = ?, discount_amount = ?,
                       final_amount = ?, code = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?""",
                    (original, discount_amount, final_amount, code["code"], redemption_id),
                )
            else:
                cursor = await db.execute(
                    """INSERT INTO discount_redemptions
                       (code_id, code, user_id, plan_key, status,
                        original_amount, discount_amount, final_amount)
                       VALUES (?, ?, ?, ?, 'reserved', ?, ?, ?)""",
                    (code["id"], code["code"], user_id, plan_key,
                     original, discount_amount, final_amount),
                )
                redemption_id = cursor.lastrowid
                if existing_id:
                    await db.execute(
                        """UPDATE discount_redemptions SET status = 'released', updated_at = CURRENT_TIMESTAMP
                           WHERE id = ? AND user_id = ? AND status = 'reserved'""",
                        (existing_id, user_id),
                    )
            await db.commit()
            return {
                "ok": True,
                "already": bool(prior),
                "redemption_id": redemption_id,
                "code_id": code["id"],
                "code": code["code"],
                "percent": percent,
                "original_amount": original,
                "discount_amount": discount_amount,
                "final_amount": final_amount,
            }
        except Exception:
            await db.rollback()
            raise


async def get_discount_redemption(redemption_id: int) -> dict | None:
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            "SELECT * FROM discount_redemptions WHERE id = ?", (redemption_id,)
        )
        row = await cursor.fetchone()
    return dict(row) if row else None


async def release_discount_redemption(redemption_id: int,
                                      user_id: int | None = None) -> bool:
    """آزادسازی رزرو (فقط از وضعیت reserved)؛ استفاده‌شده‌ها تغییر نمی‌کنند."""
    async with aiosqlite.connect(DB_NAME) as db:
        if user_id is None:
            cursor = await db.execute(
                """UPDATE discount_redemptions
                   SET status = 'released', updated_at = CURRENT_TIMESTAMP
                   WHERE id = ? AND status = 'reserved'""",
                (redemption_id,),
            )
        else:
            cursor = await db.execute(
                """UPDATE discount_redemptions
                   SET status = 'released', updated_at = CURRENT_TIMESTAMP
                   WHERE id = ? AND user_id = ? AND status = 'reserved'""",
                (redemption_id, user_id),
            )
        await db.commit()
        return cursor.rowcount == 1


async def complete_discounted_purchase(user_id: int, plan_key: str,
                                       plan_price: int, redemption_id: int,
                                       now_ts: int,
                                       reservation_ttl_seconds: int = DISCOUNT_RESERVATION_TTL,
                                       idempotency_key: str | None = None,
                                       expected_amount: int | None = None,
                                       expected_plan: dict | None = None,
                                       renewal_username: str | None = None) -> dict:
    """ثبت اتمیک سفارش خرید با کد تخفیف + رزرو مبلغ (هولد).

    بررسی اعتبار رزرو/کد، بررسی موجودی قابل‌استفاده (با احتساب هولدهای فعال)،
    ثبت تراکنش با مبلغ نهایی، هولد مبلغ و تبدیل رزرو کد تخفیف به «استفاده‌شده»
    همه در یک تراکنش BEGIN IMMEDIATE انجام می‌شوند. موجودی کیف پول اینجا کسر
    نمی‌شود؛ کسر واقعی هنگام تحویل موفق انجام می‌شود.
    idempotency_key تکراری برای همان کاربر → همان سفارش قبلی بدون مصرف دوباره کد.
    """
    idem_key = str(idempotency_key).strip()[:128] if idempotency_key else None
    if idem_key == "":
        idem_key = None
    async with aiosqlite.connect(DB_NAME, isolation_level=None) as db:
        db.row_factory = aiosqlite.Row
        await db.execute("BEGIN IMMEDIATE")
        try:
            if idem_key:
                if await _checkout_cancelled(db, user_id, idem_key):
                    await db.rollback()
                    return {"ok": False, "error": "cancelled"}
                cursor = await db.execute(
                    "SELECT * FROM transactions WHERE user_id = ? AND idempotency_key = ?",
                    (int(user_id), idem_key),
                )
                existing = await cursor.fetchone()
                if existing:
                    balance, held = await _wallet_balance_and_held(db, int(user_id))
                    await db.rollback()
                    original = int(existing["original_amount"] or existing["amount"] or 0)
                    amount = int(existing["amount"] or 0)
                    discount_amount = int(existing["discount_amount"] or 0)
                    percent = int(round(discount_amount * 100 / original)) if original > 0 else 0
                    return {
                        "ok": True,
                        "duplicate": True,
                        "tx_id": int(existing["id"]),
                        "amount": amount,
                        "original_amount": original,
                        "discount_amount": discount_amount,
                        "discount_code": existing["discount_code"],
                        "discount_percent": percent,
                        "balance": int(balance or 0),
                        "held": int(held or 0),
                        "available": int(balance or 0) - int(held or 0),
                    }
            await _expire_reservations(db, reservation_ttl_seconds)
            cursor = await db.execute(
                "SELECT * FROM discount_redemptions WHERE id = ? AND user_id = ?",
                (redemption_id, user_id),
            )
            red = await cursor.fetchone()
            if not red or red["status"] != "reserved":
                await db.commit()
                return {"ok": False, "error": "invalid_redemption"}
            cursor = await db.execute(
                "SELECT * FROM discount_codes WHERE id = ?", (red["code_id"],)
            )
            code = await cursor.fetchone()
            error = await _discount_error(db, code, user_id, plan_key, now_ts, redemption_id)
            original = int(plan_price)
            snapshot = await _checkout_plan(db, plan_key, original, expected_plan)
            percent = int(code["percent"]) if code else 0
            discount_amount = (original * percent) // 100
            final_amount = max(0, original - discount_amount)
            if red["plan_key"] != plan_key:
                error = "plan"
            elif not error and (not snapshot or red["code"] != code["code"]
                                or original != red["original_amount"] or final_amount != red["final_amount"]
                                or (expected_amount is not None and expected_amount != final_amount)):
                error = "invalid_redemption"
            if error:
                await db.execute(
                    """UPDATE discount_redemptions SET status = 'released', updated_at = CURRENT_TIMESTAMP
                       WHERE id = ?""", (redemption_id,),
                )
                await db.commit()
                return {"ok": False, "error": error}

            balance, held = await _wallet_balance_and_held(db, user_id)
            if balance is None:
                await db.rollback()
                return {"ok": False, "error": "user_not_found"}
            available = int(balance) - int(held)
            if available < final_amount:
                await db.rollback()
                return {
                    "ok": False,
                    "error": "insufficient_balance",
                    "balance": int(balance),
                    "held": int(held),
                    "available": available,
                }

            plan_type, volume_gb, price_per_gb = _snapshot_order_columns(snapshot)
            cursor = await db.execute(
                """INSERT INTO transactions
                   (user_id, amount, type, status, plan_key,
                    original_amount, discount_code, discount_amount, payment_state, payment_method,
                    idempotency_key, plan_snapshot, renewal_username, plan_type, volume_gb, price_per_gb)
                   VALUES (?, ?, 'purchase', 'awaiting_delivery', ?, ?, ?, ?, 'held', 'wallet', ?, ?, ?, ?, ?, ?)""",
                (user_id, final_amount, plan_key, original, code["code"],
                 discount_amount, idem_key, snapshot, renewal_username, plan_type, volume_gb, price_per_gb),
            )
            tx_id = cursor.lastrowid
            cursor = await db.execute(
                """INSERT INTO wallet_holds (transaction_id, user_id, amount, status)
                   VALUES (?, ?, ?, 'active')""",
                (tx_id, user_id, final_amount),
            )
            hold_id = cursor.lastrowid
            new_held = int(held) + final_amount
            await _insert_wallet_ledger(
                db, user_id, "purchase_hold", 0, final_amount, int(balance),
                new_held, tx_id, f"رزرو مبلغ سفارش #{tx_id} (کد تخفیف {code['code']})",
            )
            cursor = await db.execute(
                """UPDATE discount_redemptions
                   SET status = 'used', transaction_id = ?, original_amount = ?,
                       discount_amount = ?, final_amount = ?,
                       used_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP
                   WHERE id = ? AND status = 'reserved'""",
                (tx_id, original, discount_amount, final_amount, redemption_id),
            )
            if cursor.rowcount != 1:
                await db.rollback()
                return {"ok": False, "error": "invalid_redemption"}
            await db.commit()
            return {
                "ok": True,
                "tx_id": tx_id,
                "hold_id": hold_id,
                "amount": final_amount,
                "original_amount": original,
                "discount_amount": discount_amount,
                "discount_code": code["code"],
                "discount_percent": percent,
                "balance": int(balance),
                "held": new_held,
                "available": int(balance) - new_held,
            }
        except Exception:
            await db.rollback()
            raise


# ===================== پیام همگانی (Broadcast) =====================

async def get_broadcast_recipient_ids(audience: str, near_expiry_days: int,
                                      now_ts: int) -> list[int]:
    """شناسه تلگرام گیرندگان یک دستهٔ پیام همگانی.

    کاربران مسدودشده (bot_blocked) و مسدود از ربات (is_banned) حذف می‌شوند.
    """
    sql = "SELECT u.telegram_id FROM users u WHERE u.is_banned = 0 AND COALESCE(u.bot_blocked, 0) = 0"
    params: list = []
    if audience != "all":
        services = f"SELECT user_id FROM provisioned_services WHERE id IN ({_CURRENT_SERVICE_IDS})"
        if audience == "active":
            services += " AND (COALESCE(expire_at, 0) = 0 OR expire_at > ?)"
            params.append(int(now_ts))
        elif audience == "expiring":
            services += " AND expire_at > 0 AND expire_at <= ?"
            params.append(int(now_ts) + max(0, int(near_expiry_days)) * 86400)
        elif audience != "no_service":
            return []
        operator = "NOT IN" if audience == "no_service" else "IN"
        sql += f" AND u.telegram_id {operator} ({services})"
    sql += " ORDER BY u.telegram_id ASC"
    async with aiosqlite.connect(DB_NAME) as db:
        cursor = await db.execute(sql, params)
        rows = await cursor.fetchall()
    return [int(r[0]) for r in rows]


async def create_broadcast(admin_id: int | None, admin_username: str | None,
                           content_type: str, text: str, photo_id: str | None,
                           parse_mode: str | None, audience: str,
                           target_count: int) -> int:
    async with aiosqlite.connect(DB_NAME) as db:
        cursor = await db.execute(
            """INSERT INTO broadcasts
               (admin_id, admin_username, content_type, text, photo_id,
                parse_mode, audience, target_count, status)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending')""",
            (admin_id, admin_username, content_type, text, photo_id,
             parse_mode, audience, int(target_count)),
        )
        await db.commit()
        return cursor.lastrowid


async def get_broadcast(broadcast_id: int) -> dict | None:
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute("SELECT * FROM broadcasts WHERE id = ?", (broadcast_id,))
        row = await cursor.fetchone()
    return dict(row) if row else None


async def list_broadcasts(limit: int = 100) -> list[dict]:
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            "SELECT * FROM broadcasts ORDER BY id DESC LIMIT ?", (int(limit),)
        )
        rows = await cursor.fetchall()
    return [dict(r) for r in rows]


async def start_broadcast_run(broadcast_id: int, target_count: int) -> None:
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute(
            """UPDATE broadcasts
               SET status = 'running', target_count = ?, started_at = CURRENT_TIMESTAMP,
                   sent_count = 0, failed_count = 0, blocked_count = 0, error = NULL
               WHERE id = ?""",
            (int(target_count), broadcast_id),
        )
        await db.commit()


async def update_broadcast_progress(broadcast_id: int, sent: int, failed: int,
                                    blocked: int) -> None:
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute(
            """UPDATE broadcasts
               SET sent_count = ?, failed_count = ?, blocked_count = ?
               WHERE id = ?""",
            (int(sent), int(failed), int(blocked), broadcast_id),
        )
        await db.commit()


async def finish_broadcast_run(broadcast_id: int, sent: int, failed: int,
                               blocked: int, status: str = "completed",
                               error: str | None = None) -> None:
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute(
            """UPDATE broadcasts
               SET status = ?, sent_count = ?, failed_count = ?, blocked_count = ?,
                   error = ?, finished_at = CURRENT_TIMESTAMP
               WHERE id = ?""",
            (status, int(sent), int(failed), int(blocked), error, broadcast_id),
        )
        await db.commit()


async def fail_interrupted_broadcasts(error: str) -> int:
    """پیام‌های همگانی در حال اجرا از اجرای قبلی را پس از راه‌اندازی مجدد ناموفق علامت می‌زند."""
    async with aiosqlite.connect(DB_NAME) as db:
        cursor = await db.execute(
            """UPDATE broadcasts
               SET status = 'failed', error = ?, finished_at = CURRENT_TIMESTAMP
               WHERE status IN ('pending', 'running')""",
            (error,),
        )
        await db.commit()
        return cursor.rowcount

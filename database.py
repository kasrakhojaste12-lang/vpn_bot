# -*- coding: utf-8 -*-
"""
لایه دیتابیس ربات با استفاده از aiosqlite (async SQLite)

جداول:
    users        -> اطلاعات کاربران، موجودی کیف پول، تعداد دعوت و ...
    transactions -> تاریخچه تراکنش‌های شارژ کیف پول و خرید سرویس
"""
import aiosqlite
from datetime import datetime
from config import DB_NAME

# ===================== مقداردهی اولیه دیتابیس =====================

async def init_db():
    """ساخت جداول در صورت عدم وجود - باید هنگام استارت ربات فراخوانی شود"""
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS users (
                telegram_id     INTEGER PRIMARY KEY,
                username        TEXT,
                first_name      TEXT,
                wallet_balance  INTEGER DEFAULT 0,
                invite_count    INTEGER DEFAULT 0,
                referred_by     INTEGER,
                is_banned       INTEGER DEFAULT 0,
                created_at      TEXT DEFAULT CURRENT_TIMESTAMP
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
                created_at        TEXT DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (user_id) REFERENCES users (telegram_id)
            )
        """)
        await db.commit()


# ===================== توابع مربوط به کاربران =====================

async def get_or_create_user(telegram_id: int, username: str = None,
                              first_name: str = None, referred_by: int = None) -> dict:
    """اگر کاربر وجود ندارد می‌سازد، در غیر این صورت اطلاعات فعلی را برمی‌گرداند"""
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            "SELECT * FROM users WHERE telegram_id = ?", (telegram_id,)
        )
        row = await cursor.fetchone()
        if row:
            return dict(row)

        await db.execute(
            """INSERT INTO users (telegram_id, username, first_name, referred_by)
               VALUES (?, ?, ?, ?)""",
            (telegram_id, username, first_name, referred_by)
        )
        await db.commit()

        cursor = await db.execute(
            "SELECT * FROM users WHERE telegram_id = ?", (telegram_id,)
        )
        row = await cursor.fetchone()
        return dict(row)


async def get_user(telegram_id: int) -> dict | None:
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            "SELECT * FROM users WHERE telegram_id = ?", (telegram_id,)
        )
        row = await cursor.fetchone()
        return dict(row) if row else None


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


async def increment_invite_count(telegram_id: int) -> int:
    """تعداد دعوت‌های موفق را یکی اضافه می‌کند و مقدار جدید را برمی‌گرداند"""
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute(
            "UPDATE users SET invite_count = invite_count + 1 WHERE telegram_id = ?",
            (telegram_id,)
        )
        await db.commit()
        cursor = await db.execute(
            "SELECT invite_count FROM users WHERE telegram_id = ?", (telegram_id,)
        )
        row = await cursor.fetchone()
        return row[0] if row else 0


async def reset_invite_count(telegram_id: int):
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute(
            "UPDATE users SET invite_count = 0 WHERE telegram_id = ?", (telegram_id,)
        )
        await db.commit()


async def get_all_user_ids() -> list[int]:
    async with aiosqlite.connect(DB_NAME) as db:
        cursor = await db.execute("SELECT telegram_id FROM users WHERE is_banned = 0")
        rows = await cursor.fetchall()
        return [r[0] for r in rows]


# ===================== توابع مربوط به تراکنش‌ها =====================

async def create_transaction(user_id: int, amount: int, tx_type: str,
                              status: str, receipt_photo_id: str = None,
                              plan_key: str = None) -> int:
    """یک تراکنش جدید می‌سازد و id آن را برمی‌گرداند"""
    async with aiosqlite.connect(DB_NAME) as db:
        cursor = await db.execute(
            """INSERT INTO transactions (user_id, amount, type, status, receipt_photo_id, plan_key)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (user_id, amount, tx_type, status, receipt_photo_id, plan_key)
        )
        await db.commit()
        return cursor.lastrowid


async def get_transaction(tx_id: int) -> dict | None:
    async with aiosqlite.connect(DB_NAME) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute("SELECT * FROM transactions WHERE id = ?", (tx_id,))
        row = await cursor.fetchone()
        return dict(row) if row else None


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
               WHERE user_id = ? AND type = 'purchase' AND status = 'delivered'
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
            "SELECT COUNT(*) FROM transactions WHERE type = 'purchase' AND status = 'delivered'"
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

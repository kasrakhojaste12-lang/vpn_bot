# -*- coding: utf-8 -*-
"""
احراز هویت پنل مدیریت وب

- رمز عبور با PBKDF2-HMAC-SHA256 (۶۰۰هزار تکرار + Salt تصادفی) هش می‌شود.
- نشست‌ها به‌صورت توکن تصادفی در کوکی HttpOnly نگهداری و هش SHA-256 آن‌ها در دیتابیس ذخیره می‌شود.
- هر نشست یک CSRF Token مخصوص خود دارد.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import re
import secrets
import time

import config
import database as db

logger = logging.getLogger(__name__)

PBKDF2_ALGORITHM = "pbkdf2_sha256"
PBKDF2_ITERATIONS = 600_000
SALT_BYTES = 16
SESSION_TOKEN_BYTES = 32
CSRF_TOKEN_BYTES = 24

USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{3,32}$")
PASSWORD_MIN_LEN = 8
PASSWORD_MAX_LEN = 128

# هش ساختگی برای یکسان‌سازی زمان پاسخ در صورت ناموجود بودن نام کاربری
_DUMMY_HASH = None


def hash_password(password: str, iterations: int = PBKDF2_ITERATIONS) -> str:
    salt = secrets.token_bytes(SALT_BYTES)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return f"{PBKDF2_ALGORITHM}${iterations}${salt.hex()}${dk.hex()}"


def is_valid_hash_format(stored: str) -> bool:
    try:
        algo, iters, salt_hex, hash_hex = stored.split("$")
        if algo != PBKDF2_ALGORITHM:
            return False
        iterations = int(iters)
        if iterations < 100_000 or iterations > 5_000_000:
            return False
        if len(salt_hex) < 16 or len(hash_hex) != 64:
            return False
        bytes.fromhex(salt_hex)
        bytes.fromhex(hash_hex)
        return True
    except (ValueError, AttributeError):
        return False


def verify_password(password: str, stored: str) -> bool:
    if not is_valid_hash_format(stored):
        return False
    try:
        _algo, iters, salt_hex, hash_hex = stored.split("$")
        dk = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), int(iters)
        )
        return hmac.compare_digest(dk.hex(), hash_hex)
    except (ValueError, TypeError):
        return False


def _burn_time(password: str) -> None:
    """محاسبه یک هش ساختگی تا زمان پاسخ برای نام کاربری ناموجود مشابه حالت عادی باشد"""
    global _DUMMY_HASH
    if _DUMMY_HASH is None:
        _DUMMY_HASH = hash_password("dummy-password-for-timing", 200_000)
    verify_password(password, _DUMMY_HASH)


def validate_username(username: str) -> str | None:
    if not isinstance(username, str) or not USERNAME_RE.match(username):
        return "نام کاربری باید ۳ تا ۳۲ نویسه شامل حروف انگلیسی، عدد، _ . - باشد."
    return None


def validate_password_strength(password: str) -> str | None:
    if not isinstance(password, str) or len(password) < PASSWORD_MIN_LEN:
        return f"رمز عبور باید حداقل {PASSWORD_MIN_LEN} نویسه باشد."
    if len(password) > PASSWORD_MAX_LEN:
        return f"رمز عبور نباید بیشتر از {PASSWORD_MAX_LEN} نویسه باشد."
    return None


def new_session_token() -> str:
    return secrets.token_urlsafe(SESSION_TOKEN_BYTES)


def new_csrf_token() -> str:
    return secrets.token_urlsafe(CSRF_TOKEN_BYTES)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def session_ttl_seconds() -> int:
    hours = getattr(config, "ADMIN_SESSION_HOURS", 12)
    try:
        hours = max(1, min(int(hours), 24 * 30))
    except (TypeError, ValueError):
        hours = 12
    return hours * 3600


async def create_session(user_id: int, ip: str | None, user_agent: str | None) -> tuple[str, str, int]:
    """ساخت نشست جدید. برمی‌گرداند: (توکن خام کوکی، csrf token، expires_at)"""
    token = new_session_token()
    csrf = new_csrf_token()
    now = int(time.time())
    expires_at = now + session_ttl_seconds()
    await db.create_admin_session(
        hash_token(token), user_id, csrf, now, expires_at, ip, (user_agent or "")[:300]
    )
    await db.delete_expired_admin_sessions(now)
    return token, csrf, expires_at


async def sync_env_admin() -> None:
    """همگام‌سازی ادمین پنل با متغیرهای محیطی (ADMIN_PANEL_USERNAME / PASSWORD / PASSWORD_HASH)"""
    username = (getattr(config, "ADMIN_PANEL_USERNAME", "") or "").strip()
    if not username:
        return
    if validate_username(username):
        logger.warning("ADMIN_PANEL_USERNAME نامعتبر است؛ از ساخت ادمین محیطی صرف‌نظر شد.")
        return

    raw_password = getattr(config, "ADMIN_PANEL_PASSWORD", "") or ""
    raw_hash = (getattr(config, "ADMIN_PANEL_PASSWORD_HASH", "") or "").strip()

    password_hash = None
    if raw_hash:
        if is_valid_hash_format(raw_hash):
            password_hash = raw_hash
        else:
            logger.warning("ADMIN_PANEL_PASSWORD_HASH فرمت معتبری ندارد (pbkdf2_sha256$iter$salt$hash).")
    elif raw_password:
        if validate_password_strength(raw_password):
            logger.warning("ADMIN_PANEL_PASSWORD ضعیف/نامعتبر است (حداقل ۸ نویسه).")
        else:
            password_hash = None  # پایین‌تر تعیین می‌شود

    existing = await db.get_admin_by_username(username)
    if existing is None:
        if password_hash is None and raw_password:
            password_hash = hash_password(raw_password)
        if password_hash:
            await db.create_admin(username, password_hash)
            logger.info("ادمین پنل مدیریت «%s» از تنظیمات محیطی ساخته شد.", username)
    else:
        if password_hash and existing["password_hash"] != password_hash:
            await db.update_admin_password(existing["id"], password_hash)
            logger.info("رمز ادمین پنل «%s» با تنظیمات محیطی به‌روزرسانی شد.", username)
        elif not password_hash and raw_password and not verify_password(raw_password, existing["password_hash"]):
            if not validate_password_strength(raw_password):
                await db.update_admin_password(existing["id"], hash_password(raw_password))
                logger.info("رمز ادمین پنل «%s» با تنظیمات محیطی به‌روزرسانی شد.", username)

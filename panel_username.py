# -*- coding: utf-8 -*-
"""نام کاربری کاربران پنل PasarGuard برای سرویس‌های جدید.

هویت مالکیت همیشه با telegram_id در دیتابیس نگهداری می‌شود؛ نام کاربری پنل فقط
یک برچسب یکتا است. الگوی جدید: ``<base>_<counter>`` و برای تست رایگان
``<base>_test_<counter>``. کاربران قدیمی هرگز تغییر نام داده نمی‌شوند.
"""
from __future__ import annotations

import re

MIN_USERNAME_LENGTH = 3
MAX_USERNAME_LENGTH = 128
MAX_COUNTER = 9999
DEFAULT_BASE_MIN_LENGTH = 3
TRIAL_MARKER = "test"
TRIAL_PENDING_PREFIX = "pending:trial:"


def trial_pending_placeholder(telegram_id: int) -> str:
    """A non-panel value stored while a trial has not chosen a real username yet."""
    return f"{TRIAL_PENDING_PREFIX}{int(telegram_id)}"


def is_pending_username(value: object) -> bool:
    text = str(value or "").strip()
    return not text or text.startswith("pending:")

# Exact base names and underscore-separated segments that look like panel/admin
# accounts and must never be assigned to a customer as a generated base.
RESERVED_BASES = frozenset({
    "admin", "administrator", "root", "support", "test", "tester", "system",
    "bot", "owner", "moderator", "mod", "api", "panel", "pasarguard",
    "staff", "operator", "superuser", "sudo", "guest", "demo", "null",
    "undefined", "official",
})

_ALLOWED_RE = re.compile(r"[^a-z0-9_]+")
_MULTI_UNDERSCORE_RE = re.compile(r"_+")


def sanitize_base(raw_username: object) -> str:
    """Lowercase, strip @/spaces, keep a-z 0-9 _, collapse/strip underscores."""
    text = str(raw_username or "").strip()
    if text.startswith("@"):
        text = text[1:]
    text = text.lower()
    text = _ALLOWED_RE.sub("", text)
    text = _MULTI_UNDERSCORE_RE.sub("_", text)
    return text.strip("_")


def fallback_base(telegram_id: int) -> str:
    return f"tg{int(telegram_id)}"


def is_reserved_base(base: str) -> bool:
    if not base:
        return False
    if base in RESERVED_BASES:
        return True
    return any(part in RESERVED_BASES for part in base.split("_") if part)


def max_base_length(marker: str | None = None) -> int:
    suffix = f"_{marker}_{MAX_COUNTER}" if marker else f"_{MAX_COUNTER}"
    return MAX_USERNAME_LENGTH - len(suffix)


def build_base(telegram_username: object, telegram_id: int,
               marker: str | None = None) -> str:
    """Return a valid, normalized base (never includes the counter suffix)."""
    base = sanitize_base(telegram_username)
    if (len(base) < DEFAULT_BASE_MIN_LENGTH or is_reserved_base(base)):
        base = fallback_base(telegram_id)

    limit = max_base_length(marker)
    if len(base) > limit:
        base = base[:limit].rstrip("_")

    if (len(base) < DEFAULT_BASE_MIN_LENGTH or is_reserved_base(base)
            or len(base) > limit):
        base = fallback_base(telegram_id)
        if len(base) > limit:
            base = base[:limit].rstrip("_") or "tg"
    return base


def build_candidate(base: str, counter: int, marker: str | None = None) -> str:
    n = int(counter)
    if n < 1 or n > MAX_COUNTER:
        raise ValueError("counter_out_of_range")
    if marker:
        return f"{base}_{marker}_{n}"
    return f"{base}_{n}"


def candidate_for_user(telegram_username: object, telegram_id: int,
                       counter: int, marker: str | None = None) -> str:
    return build_candidate(build_base(telegram_username, telegram_id, marker),
                           counter, marker)

# -*- coding: utf-8 -*-
"""
عضویت اجباری در کانال (Membership gate)

- تنظیمات در جدول app_settings ذخیره می‌شود (پنل وب → «عضویت اجباری»).
- بررسی عضویت با getChatMember انجام می‌شود و نتیجه هر کاربر حدود ۶۰ ثانیه
  کش می‌شود تا با هر کلیک/پیام به API تلگرام فشار نیاید؛ دکمه «عضو شدم» و
  /start همیشه بررسی تازه (force) انجام می‌دهند.
- اگر بررسی با خطا مواجه شود (ربات ادمین نیست، شناسه اشتباه، خطای API):
  خطا لاگ می‌شود، به ادمین‌ها با محدودیت نرخ اطلاع داده می‌شود و بر اساس تنظیم
  «اجازه دادن به کاربران هنگام خطا» (پیش‌فرض: روشن) تصمیم گرفته می‌شود.
- 429 (TelegramRetryAfter) با انتظار و تلاش مجدد مدیریت می‌شود.
"""
from __future__ import annotations

import asyncio
import html
import json
import logging
import re
import time
from dataclasses import dataclass
from urllib.parse import urlparse

from aiogram.exceptions import TelegramRetryAfter
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

import config
import database as db
import menu_service

logger = logging.getLogger(__name__)

# ---------- کلیدهای تنظیمات (app_settings) ----------
SETTING_ENABLED = "membership_gate_enabled"
SETTING_CHANNELS = "membership_channels"
SETTING_ALLOW_ON_ERROR = "membership_allow_on_error"
SETTING_LAST_ALERT_AT = "membership_last_admin_alert_at"

# دکمه بررسی عضویت (callback_data)
MEMBERSHIP_CALLBACK = "membership_check"

# وضعیت‌های عضویت طبق Bot API که عضو محسوب می‌شوند
MEMBER_STATUSES = {"member", "administrator", "creator"}

# کش کوتاه‌مدت نتیجه بررسی هر کاربر (ثانیه)
CACHE_TTL_SECONDS = 60.0
# فاصله حداقلی بین اعلان‌های خطای ادمین (ثانیه)
ALERT_COOLDOWN_SECONDS = 1800.0
# تعداد کل تلاش‌ها در صورت دریافت 429
MAX_ATTEMPTS = 3
RETRY_MAX_SLEEP_SECONDS = 30.0
MAX_CHANNELS = 20

CHANNEL_ID_RE = re.compile(r"^(?:@[A-Za-z0-9_]{3,64}|-?\d{4,20})$")
JOIN_URL_MAX_LEN = 400
LABEL_MAX_LEN = 64

# کلیدهای متنی قابل ویرایش این قابلیت (در تب «متن‌ها»)
TEXT_KEYS = (
    "membership_welcome_join_text",
    "membership_join_notice_text",
    "membership_btn_join",
    "membership_btn_check",
    "membership_not_joined_text",
    "membership_success_text",
    "membership_blocked_text",
)


class MembershipCheckError(Exception):
    """خطای بررسی عضویت با پیام کوتاه قابل نمایش در اعلان ادمین."""

    def __init__(self, message: str, detail: str | None = None):
        super().__init__(message)
        self.message = message
        self.detail = detail


@dataclass
class MembershipResult:
    allowed: bool
    status: str  # disabled | member | not_member | error_allowed | error_blocked
    verified: bool = False
    error: str | None = None


# کش درون‌حافظه: user_id -> (expires_monotonic, MembershipResult)
_cache: dict[int, tuple[float, MembershipResult]] = {}


# ===================== مدیریت کش =====================

def clear_cache(user_id: int | None = None) -> None:
    if user_id is None:
        _cache.clear()
    else:
        _cache.pop(int(user_id), None)


def reset_state() -> None:
    """پاک‌سازی وضعیت درون‌حافظه (برای تست‌ها)."""
    _cache.clear()


def _cache_get(user_id: int) -> MembershipResult | None:
    entry = _cache.get(int(user_id))
    if not entry:
        return None
    expires_at, result = entry
    if expires_at <= time.monotonic():
        _cache.pop(int(user_id), None)
        return None
    return result


def _cache_set(user_id: int, result: MembershipResult) -> None:
    if len(_cache) > 5000:
        now = time.monotonic()
        for uid in [k for k, (exp, _r) in _cache.items() if exp <= now]:
            _cache.pop(uid, None)
        if len(_cache) > 5000:
            _cache.clear()
    _cache[int(user_id)] = (time.monotonic() + _cache_ttl(), result)


def _cache_ttl() -> float:
    try:
        value = float(getattr(config, "MEMBERSHIP_CACHE_TTL_SECONDS", CACHE_TTL_SECONDS))
    except (TypeError, ValueError):
        value = CACHE_TTL_SECONDS
    return max(1.0, value)


# ===================== اعتبارسنجی و نرمال‌سازی کانال‌ها =====================

def is_valid_channel_id(value: str) -> bool:
    return bool(CHANNEL_ID_RE.match(str(value or "").strip()))


def is_valid_join_url(value: str) -> bool:
    raw = str(value or "").strip()
    if not raw or len(raw) > JOIN_URL_MAX_LEN or any(ch.isspace() for ch in raw):
        return False
    try:
        parsed = urlparse(raw)
    except ValueError:
        return False
    if parsed.scheme.lower() not in ("http", "https", "tg"):
        return False
    if parsed.scheme.lower() == "tg":
        return bool(parsed.netloc)
    return bool(parsed.netloc)


def normalize_channel_entry(raw) -> dict | None:
    """یک ردیف کانال را به شکل استاندارد درمی‌آورد؛ نامعتبر → None."""
    if not isinstance(raw, dict):
        return None
    chat_id = str(
        raw.get("chat_id") if raw.get("chat_id") is not None else raw.get("channel_id", "")
    ).strip()
    join_url = str(
        raw.get("join_url") if raw.get("join_url") is not None
        else (raw.get("url") if raw.get("url") is not None else raw.get("link", ""))
    ).strip()
    label = str(raw.get("label") or "").strip()
    if not chat_id or not join_url:
        return None
    if not is_valid_channel_id(chat_id) or not is_valid_join_url(join_url):
        return None
    if len(label) > LABEL_MAX_LEN:
        label = label[:LABEL_MAX_LEN]
    return {"chat_id": chat_id, "join_url": join_url, "label": label}


def normalize_channels(raw_list) -> list[dict]:
    """لیست کانال‌های معتبر و یکتا (بر اساس chat_id)."""
    if not isinstance(raw_list, list):
        return []
    result: list[dict] = []
    seen: set[str] = set()
    for raw in raw_list:
        entry = normalize_channel_entry(raw)
        if not entry:
            continue
        key = entry["chat_id"].lower()
        if key in seen:
            continue
        seen.add(key)
        result.append(entry)
        if len(result) >= MAX_CHANNELS:
            break
    return result


# ===================== تنظیمات =====================

async def get_settings() -> dict:
    raw_enabled = await db.get_bool_setting(SETTING_ENABLED, False)
    raw_channels = await db.get_setting(SETTING_CHANNELS, "[]")
    channels: list[dict] = []
    try:
        parsed = json.loads(raw_channels or "[]")
        channels = normalize_channels(parsed)
    except (TypeError, ValueError, json.JSONDecodeError):
        logger.warning("تنظیمات کانال‌های عضویت اجباری نامعتبر است؛ نادیده گرفته شد.")
        channels = []
    allow_on_error = await db.get_bool_setting(SETTING_ALLOW_ON_ERROR, True)
    return {
        "enabled": bool(raw_enabled),
        "active": bool(raw_enabled and channels),
        "channels": channels,
        "allow_on_error": bool(allow_on_error),
    }


async def save_settings(updates: dict) -> None:
    if "enabled" in updates:
        await db.set_setting(SETTING_ENABLED, "1" if updates["enabled"] else "0")
    if "allow_on_error" in updates:
        await db.set_setting(SETTING_ALLOW_ON_ERROR, "1" if updates["allow_on_error"] else "0")
    if "channels" in updates:
        channels = normalize_channels(updates["channels"])
        await db.set_setting(SETTING_CHANNELS, json.dumps(channels, ensure_ascii=False))
    # تغییر تنظیمات باید فوراً روی کاربران کش‌شده اثر بگذارد
    clear_cache()


# ===================== بررسی عضویت =====================

def is_admin(user_id: int | None) -> bool:
    if user_id is None:
        return False
    try:
        admin_ids = getattr(config, "ADMIN_IDS", None) or []
        return int(user_id) in {int(a) for a in admin_ids}
    except (TypeError, ValueError):
        return False


def _normalize_status(raw) -> str:
    value = getattr(raw, "value", raw)
    return str(value or "").strip().lower()


def _describe_error(exc: Exception) -> MembershipCheckError:
    raw_text = str(exc)
    low = raw_text.lower()
    if "chat not found" in low or "chat_id" in low and "invalid" in low:
        hint = "کانال پیدا نشد یا شناسه/یوزرنیم کانال اشتباه است"
    elif (
        "member list is inaccessible" in low
        or "not enough rights" in low
        or "chat_admin_required" in low
        or "need administrator rights" in low
        or "bot is not a member" in low
        or "bot was kicked" in low
        or "not a member of the chat" in low
    ):
        hint = "ربات در کانال ادمین نیست یا اجازه خواندن اعضا را ندارد"
    elif "user not found" in low:
        hint = "کاربر در تلگرام پیدا نشد"
    else:
        hint = "بررسی عضویت با خطای تلگرام ناموفق بود"
    detail = f"{type(exc).__name__}: {raw_text[:300]}"
    return MembershipCheckError(hint, detail)


async def _call_get_chat_member(bot, chat_id: str, user_id: int):
    """فراخوانی getChatMember با مدیریت 429 (TelegramRetryAfter) و تلاش مجدد."""
    last_retry_after = None
    for attempt in range(MAX_ATTEMPTS):
        try:
            return await bot.get_chat_member(chat_id=chat_id, user_id=int(user_id))
        except TelegramRetryAfter as exc:
            try:
                wait = float(getattr(exc, "retry_after", 1) or 1)
            except (TypeError, ValueError):
                wait = 1.0
            last_retry_after = wait
            if attempt < MAX_ATTEMPTS - 1:
                sleep_for = min(max(wait, 0.0), RETRY_MAX_SLEEP_SECONDS)
                logger.warning(
                    "محدودیت نرخ تلگرام (429) در بررسی عضویت کانال %s؛ تلاش مجدد پس از %.1f ثانیه (تلاش %d/%d)",
                    chat_id, sleep_for, attempt + 2, MAX_ATTEMPTS,
                )
                await asyncio.sleep(sleep_for)
                continue
            raise MembershipCheckError(
                "محدودیت نرخ تلگرام (429) در بررسی عضویت",
                f"TelegramRetryAfter: retry_after={last_retry_after}",
            ) from exc
        except Exception as exc:
            raise _describe_error(exc) from exc
    raise MembershipCheckError(
        "محدودیت نرخ تلگرام (429) در بررسی عضویت",
        f"TelegramRetryAfter: retry_after={last_retry_after}",
    )


async def _set_verified_flag(user_id: int, verified: bool) -> None:
    try:
        await db.set_user_membership_verified(int(user_id), verified)
    except Exception:
        logger.debug("ثبت وضعیت تأیید عضویت کاربر %s ناموفق بود", user_id, exc_info=True)


async def _notify_admins_once(bot, errors: list[str], allow_on_error: bool) -> None:
    """اعلان خطای بررسی عضویت به ادمین‌ها با محدودیت نرخ (پیش‌فرض: هر ۳۰ دقیقه یک بار)."""
    if bot is None:
        return
    admin_ids = []
    try:
        raw_ids = getattr(config, "ADMIN_IDS", None) or []
        for a in raw_ids:
            try:
                admin_ids.append(int(a))
            except (TypeError, ValueError):
                continue
    except Exception:
        admin_ids = []
    admin_ids = list(dict.fromkeys(admin_ids))
    if not admin_ids:
        return

    now = int(time.time())
    try:
        last_raw = await db.get_setting(SETTING_LAST_ALERT_AT, "0")
        last_ts = int(float(last_raw or 0))
    except Exception:
        last_ts = 0
    if now - last_ts < ALERT_COOLDOWN_SECONDS:
        return
    try:
        await db.set_setting(SETTING_LAST_ALERT_AT, str(now))
    except Exception:
        logger.debug("ذخیره زمان آخرین اعلان عضویت ناموفق بود", exc_info=True)

    error_lines = "\n".join(f"• {html.escape(e)}" for e in errors[:10]) or "• خطای نامشخص"
    fallback_text = (
        "به‌دلیل فعال بودن گزینه «اجازه دادن به کاربران هنگام خطا»، کاربران فعلاً می‌توانند از ربات استفاده کنند."
        if allow_on_error else
        "گزینه «اجازه دادن به کاربران هنگام خطا» خاموش است؛ بنابراین کاربران غیرادمین تا رفع مشکل مسدود می‌مانند."
    )
    text = (
        "⚠️ <b>خطا در بررسی عضویت اجباری کانال</b>\n\n"
        "بررسی عضویت کاربران با خطا مواجه شد. معمولاً یکی از این دلایل است:\n"
        "• ربات در کانال ادمین نیست\n"
        "• شناسه یا @username کانال اشتباه است\n"
        "• ربات دسترسی خواندن اعضای کانال را ندارد\n\n"
        f"جزئیات خطا:\n{error_lines}\n\n"
        f"{fallback_text}\n"
        "لطفاً تنظیمات «عضویت اجباری» را در پنل مدیریت بررسی و دکمه «تست وضعیت ربات در کانال» را بزنید."
    )
    for admin_id in admin_ids:
        try:
            await bot.send_message(chat_id=admin_id, text=text)
        except Exception as exc:
            logger.warning(
                "ارسال اعلان خطای عضویت اجباری به ادمین %s ناموفق بود: %s",
                admin_id, type(exc).__name__,
            )


async def check_membership(bot, user_id: int, force: bool = False,
                           use_cache: bool = True) -> MembershipResult:
    """بررسی عضویت کاربر در همه کانال‌های تنظیم‌شده.

    ترتیب تصمیم:
    1) اگر قابلیت خاموش است یا کانالی تنظیم نشده → مجاز (disabled).
    2) اگر کش معتبر است و force=False → همان نتیجه.
    3) اگر کاربر در هر کانالی عضو نباشد → مسدود (not_member).
    4) اگر بررسی همه/برخی کانال‌ها با خطا مواجه شود → اعلان ادمین + fallback.
    """
    settings = await get_settings()
    if not settings["active"]:
        return MembershipResult(True, "disabled")

    if not force and use_cache:
        cached = _cache_get(user_id)
        if cached is not None:
            return cached

    channels = settings["channels"]
    errors: list[str] = []
    not_member_in: list[str] = []

    for ch in channels:
        chat_id = ch["chat_id"]
        if bot is None:
            errors.append(f"{chat_id}: ربات در دسترس نیست")
            continue
        try:
            member = await _call_get_chat_member(bot, chat_id, user_id)
            status = _normalize_status(getattr(member, "status", ""))
            if status not in MEMBER_STATUSES:
                not_member_in.append(chat_id)
                break
        except MembershipCheckError as exc:
            detail = f"{exc.message}"
            if exc.detail:
                detail = f"{detail} ({exc.detail})"
            errors.append(f"{chat_id}: {detail}")
            logger.warning(
                "خطای بررسی عضویت کاربر %s در کانال %s: %s",
                user_id, chat_id, exc.detail or exc.message,
            )
        except Exception as exc:
            wrapped = _describe_error(exc)
            errors.append(f"{chat_id}: {wrapped.message} ({wrapped.detail})")
            logger.exception("خطای غیرمنتظره در بررسی عضویت کاربر %s", user_id)

    if not_member_in:
        result = MembershipResult(False, "not_member")
        await _set_verified_flag(user_id, False)
        if errors:
            logger.warning(
                "بررسی عضویت کاربر %s: عدم عضویت در %s و خطا در برخی کانال‌ها: %s",
                user_id, ", ".join(not_member_in), "; ".join(errors),
            )
            # حتی وقتی کاربر در کانال دیگری عضو نیست، خطای کانال معیوب باید به ادمین اطلاع داده شود
            await _notify_admins_once(bot, errors, settings["allow_on_error"])
        _cache_set(user_id, result)
        return result

    if errors:
        await _notify_admins_once(bot, errors, settings["allow_on_error"])
        if settings["allow_on_error"]:
            result = MembershipResult(True, "error_allowed", error="; ".join(errors))
        else:
            result = MembershipResult(False, "error_blocked", error="; ".join(errors))
        _cache_set(user_id, result)
        return result

    result = MembershipResult(True, "member", verified=True)
    await _set_verified_flag(user_id, True)
    _cache_set(user_id, result)
    return result


async def is_allowed(bot, user_id: int, force: bool = False) -> MembershipResult:
    """بررسی سریع مجاز بودن کاربر (ادمین‌ها همیشه مجاز هستند)."""
    settings = await get_settings()
    if not settings["active"]:
        return MembershipResult(True, "disabled")
    if is_admin(user_id):
        return MembershipResult(True, "admin")
    return await check_membership(bot, user_id, force=force)


# ===================== نما و کیبورد درخواست عضویت =====================

def _name_vars(first_name: str = "") -> dict:
    safe_name = menu_service.safe_first_name(first_name)
    return {"first_name": safe_name, "name": safe_name}


async def welcome_join_text(first_name: str = "") -> str:
    """متن ترکیبی خوش‌آمدگویی کوتاه + درخواست عضویت برای /start کاربران غیرعضو."""
    return await menu_service.text("membership_welcome_join_text", **_name_vars(first_name))


async def join_notice_text(first_name: str = "") -> str:
    return await menu_service.text("membership_join_notice_text", **_name_vars(first_name))


async def blocked_text(first_name: str = "") -> str:
    return await menu_service.text("membership_blocked_text", **_name_vars(first_name))


async def not_joined_text(first_name: str = "") -> str:
    return await menu_service.text("membership_not_joined_text", **_name_vars(first_name))


async def success_text(first_name: str = "") -> str:
    return await menu_service.text("membership_success_text", **_name_vars(first_name))


async def build_join_keyboard(channels: list[dict] | None = None) -> InlineKeyboardMarkup:
    """یک دکمه URL برای هر کانال + دکمه «✅ عضو شدم» (callback)."""
    if channels is None:
        settings = await get_settings()
        channels = settings["channels"]
    join_label = await menu_service.get_template("membership_btn_join")
    check_label = await menu_service.get_template("membership_btn_check")
    rows: list[list[InlineKeyboardButton]] = []
    for ch in normalize_channels(channels):
        label = (ch.get("label") or "").strip() or join_label
        rows.append([InlineKeyboardButton(text=label, url=ch["join_url"])])
    rows.append([InlineKeyboardButton(text=check_label, callback_data=MEMBERSHIP_CALLBACK)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def join_prompt_view(first_name: str = "", channels: list[dict] | None = None):
    text = await join_notice_text(first_name)
    markup = await build_join_keyboard(channels)
    return text, markup


async def welcome_join_prompt_view(first_name: str = "", channels: list[dict] | None = None):
    """پیام واحد /start برای کاربر غیرعضو: متن ترکیبی + دکمه‌های عضویت."""
    text = await welcome_join_text(first_name)
    markup = await build_join_keyboard(channels)
    return text, markup


# ===================== تست وضعیت ربات در کانال (پنل مدیریت) =====================

async def test_channel_status(bot, chat_id: str) -> dict:
    """بررسی اینکه ربات در کانال ادمین است و می‌تواند اعضا را بخواند."""
    chat_id = str(chat_id or "").strip()
    result = {
        "chat_id": chat_id,
        "ok": False,
        "title": "",
        "bot_status": "",
        "is_admin": False,
        "can_read_members": False,
        "members_count": None,
        "message": "",
        "error": None,
    }
    if not is_valid_channel_id(chat_id):
        result["message"] = "شناسه کانال نامعتبر است. باید عددی (مثل -100...) یا @username باشد."
        result["error"] = "invalid_channel_id"
        return result
    if bot is None:
        result["message"] = "ربات در دسترس نیست."
        result["error"] = "bot_unavailable"
        return result

    bot_id = getattr(bot, "id", None)
    if bot_id is None:
        try:
            me = await bot.get_me()
            bot_id = getattr(me, "id", None)
        except Exception as exc:
            result["message"] = "دریافت اطلاعات ربات ناموفق بود."
            result["error"] = str(exc)[:200]
            return result
    if bot_id is None:
        result["message"] = "شناسه ربات مشخص نیست."
        result["error"] = "no_bot_id"
        return result

    title = ""
    try:
        if hasattr(bot, "get_chat"):
            chat = await bot.get_chat(chat_id=chat_id)
            title = str(getattr(chat, "title", None) or getattr(chat, "username", None) or "")
        result["title"] = title
    except Exception as exc:
        err = _describe_error(exc)
        result["message"] = f"{err.message}. جزئیات: {err.detail}"
        result["error"] = err.detail
        return result

    try:
        member = await _call_get_chat_member(bot, chat_id, int(bot_id))
        status = _normalize_status(getattr(member, "status", ""))
        result["bot_status"] = status
        is_admin = status in ("administrator", "creator")
        result["is_admin"] = is_admin
        if is_admin:
            can_read = True
            read_error = None
            count_method = getattr(bot, "get_chat_member_count", None)
            if callable(count_method):
                try:
                    count = await count_method(chat_id=chat_id)
                    if isinstance(count, int):
                        result["members_count"] = count
                except Exception as exc:
                    # اگر شمارش اعضا خطا داد، ممکن است دسترسی خواندن اعضا محدود باشد
                    can_read = False
                    read_error = _describe_error(exc)
                    logger.warning("دریافت تعداد اعضای کانال %s ناموفق بود: %s", chat_id, read_error.detail)
            result["can_read_members"] = can_read
            if can_read:
                result["ok"] = True
                result["message"] = "✅ ربات در این کانال ادمین است و می‌تواند عضویت اعضا را بررسی کند."
            else:
                result["message"] = (
                    "⚠️ ربات ادمین است اما خواندن اعضای کانال ناموفق بود: "
                    + (read_error.message if read_error else "خطای نامشخص")
                )
        elif status in ("left", "kicked"):
            result["message"] = "❌ ربات عضو این کانال نیست. ابتدا ربات را به کانال اضافه و ادمین کنید."
        else:
            result["message"] = "❌ ربات در این کانال ادمین نیست. برای بررسی عضویت، ربات باید ادمین کانال باشد."
    except MembershipCheckError as exc:
        result["message"] = f"❌ {exc.message}" + (f" ({exc.detail})" if exc.detail else "")
        result["error"] = exc.detail or exc.message
    except Exception as exc:
        wrapped = _describe_error(exc)
        result["message"] = f"❌ {wrapped.message}" + (f" ({wrapped.detail})" if wrapped.detail else "")
        result["error"] = wrapped.detail or wrapped.message
    return result

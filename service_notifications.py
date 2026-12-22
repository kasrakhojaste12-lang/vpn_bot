# -*- coding: utf-8 -*-
"""
بررسی دوره‌ای سرویس‌های مشتریان در پنل PasarGuard و ارسال اعلان‌های:

  - کمبود حجم (پیش‌فرض ≤ ۲۰٪ و هشدار شدید ≤ ۵٪)
  - نزدیک‌شدن به انقضا (پیش‌فرض ≤ ۳ روز و هشدار شدید ≤ ۱ روز)
  - انقضای سرویس یا تمام‌شدن کامل حجم

اصول:
  - دریافت کاربران پنل به‌صورت صفحه‌ای/گروهی (GET /api/users?offset=&limit=) با
    محدودیت نرخ؛ در صورت نبود این endpoint، fallback تک‌به‌تک با Semaphore و تأخیر.
  - هر پرچم (آستانه) برای هر سرویس فقط یک بار ارسال می‌شود و در جدول
    service_notifications ذخیره می‌گردد؛ تمدید/افزایش حجم پرچم‌ها را ریست می‌کند
    (هم در provisioning و هم با تشخیص افزایش data_limit/expire در همین ماژول).
  - خطای پنل، کاربر حذف‌شده، کاربر مسدود/بلاک‌کرده ربات هیچ‌وقت job را متوقف نمی‌کند.
"""
from __future__ import annotations

import asyncio
import html
import logging
import time

import config
import database as db
import menu_service
import provisioning
from pasarguard import (
    PasarGuardAuthError,
    PasarGuardError,
    PasarGuardNotFound,
    PasarGuardUnavailable,
)

logger = logging.getLogger(__name__)

# ---------- کلیدهای تنظیمات در app_settings ----------
SETTING_ENABLED = "service_notify_enabled"
SETTING_VOLUME_ENABLED = "service_notify_volume_enabled"
SETTING_EXPIRY_ENABLED = "service_notify_expiry_enabled"
SETTING_EXPIRED_ENABLED = "service_notify_expired_enabled"  # legacy alias (kept synced)
SETTING_ENDED_ENABLED = "service_notify_ended_enabled"
SETTING_LOW_PERCENT = "service_notify_low_volume_percent"
SETTING_CRITICAL_PERCENT = "service_notify_critical_volume_percent"
SETTING_EXPIRY_DAYS = "service_notify_expiry_days"
SETTING_CRITICAL_EXPIRY_DAYS = "service_notify_critical_expiry_days"

DEFAULT_LOW_PERCENT = 20
DEFAULT_CRITICAL_PERCENT = 5
DEFAULT_EXPIRY_DAYS = 3
DEFAULT_CRITICAL_EXPIRY_DAYS = 1

NOTIFY_TEXT_KEYS = (
    "service_notify_low_volume_text",
    "service_notify_critical_volume_text",
    "service_notify_expiry_text",
    "service_notify_critical_expiry_text",
    "service_notify_expired_text",
    "service_notify_exhausted_text",
    "service_notify_ended_trial_text",
    "service_notify_ended_paid_text",
    "btn_service_notify_renew",
    "btn_service_notify_my_services",
    "btn_service_notify_ended_renew",
)

FLAG_COLUMNS = db.SERVICE_NOTIFICATION_FLAG_COLUMNS


async def get_settings() -> dict:
    enabled = await db.get_bool_setting(SETTING_ENABLED, True)
    volume_enabled = await db.get_bool_setting(SETTING_VOLUME_ENABLED, True)
    expiry_enabled = await db.get_bool_setting(SETTING_EXPIRY_ENABLED, True)
    legacy_expired_enabled = await db.get_bool_setting(SETTING_EXPIRED_ENABLED, True)
    ended_enabled = await db.get_bool_setting(SETTING_ENDED_ENABLED, legacy_expired_enabled)
    low_percent = await db.get_int_setting(SETTING_LOW_PERCENT, DEFAULT_LOW_PERCENT, 1, 99)
    critical_percent = await db.get_int_setting(
        SETTING_CRITICAL_PERCENT, DEFAULT_CRITICAL_PERCENT, 1, 99
    )
    if critical_percent > low_percent:
        critical_percent = low_percent
    expiry_days = await db.get_int_setting(SETTING_EXPIRY_DAYS, DEFAULT_EXPIRY_DAYS, 1, 365)
    critical_expiry_days = await db.get_int_setting(
        SETTING_CRITICAL_EXPIRY_DAYS, DEFAULT_CRITICAL_EXPIRY_DAYS, 1, 365
    )
    if critical_expiry_days > expiry_days:
        critical_expiry_days = expiry_days
    return {
        "enabled": enabled,
        "volume_enabled": volume_enabled,
        "expiry_enabled": expiry_enabled,
        # expired_enabled قدیمی برای سازگاری با کلاینت‌های قبلی هم‌ارز ended_enabled برگردانده می‌شود
        "expired_enabled": ended_enabled,
        "ended_enabled": ended_enabled,
        "low_volume_percent": low_percent,
        "critical_volume_percent": critical_percent,
        "expiry_days": expiry_days,
        "critical_expiry_days": critical_expiry_days,
    }


async def save_settings(values: dict) -> dict:
    """ذخیره تنظیمات (ورودی باید از قبل اعتبارسنجی شده باشد)."""
    bool_map = {
        "enabled": SETTING_ENABLED,
        "volume_enabled": SETTING_VOLUME_ENABLED,
        "expiry_enabled": SETTING_EXPIRY_ENABLED,
    }
    int_map = {
        "low_volume_percent": SETTING_LOW_PERCENT,
        "critical_volume_percent": SETTING_CRITICAL_PERCENT,
        "expiry_days": SETTING_EXPIRY_DAYS,
        "critical_expiry_days": SETTING_CRITICAL_EXPIRY_DAYS,
    }
    for key, setting_key in bool_map.items():
        if key in values and values[key] is not None:
            await db.set_setting(setting_key, "1" if values[key] else "0")
    ended_value = None
    if values.get("ended_enabled") is not None:
        ended_value = bool(values["ended_enabled"])
    elif values.get("expired_enabled") is not None:
        ended_value = bool(values["expired_enabled"])
    if ended_value is not None:
        await db.set_setting(SETTING_ENDED_ENABLED, "1" if ended_value else "0")
        await db.set_setting(SETTING_EXPIRED_ENABLED, "1" if ended_value else "0")
    for key, setting_key in int_map.items():
        if key in values and values[key] is not None:
            await db.set_setting(setting_key, str(int(values[key])))
    return await get_settings()


# ===================== دریافت کاربران پنل =====================

async def _fetch_individually(client, usernames: list[str]) -> dict[str, dict]:
    """fallback: دریافت تک‌به‌تک با محدودیت همزمانی و تأخیر (برای پنل‌های قدیمی‌تر)."""
    concurrency = max(1, min(int(getattr(config, "SERVICE_NOTIFY_FETCH_CONCURRENCY", 5) or 5), 20))
    delay = max(0.0, float(getattr(config, "SERVICE_NOTIFY_REQUEST_DELAY_SECONDS", 0.1) or 0))
    result: dict[str, dict] = {}

    async def fetch_one(username: str):
        try:
            data = await client.get_user(username)
            if not isinstance(data, dict) or not data:
                raise PasarGuardError("پاسخ سرویس نامعتبر است.")
            result[username] = data
        except PasarGuardNotFound:
            return

    # Only a confirmed 404 means deletion. Stop the batch on lookup errors.
    for i in range(0, len(usernames), concurrency):
        outcomes = await asyncio.gather(
            *(fetch_one(u) for u in usernames[i:i + concurrency]), return_exceptions=True
        )
        for outcome in outcomes:
            if isinstance(outcome, BaseException):
                raise outcome
        if delay > 0 and i + concurrency < len(usernames):
            await asyncio.sleep(delay)
    return result


async def _fetch_panel_users(client, usernames: list[str]) -> dict[str, dict]:
    """دریافت گروهی کاربران پنل از GET /api/users با صفحه‌بندی و تأخیر بین صفحات."""
    wanted = {str(u) for u in usernames if u}
    if not wanted:
        return {}
    batch_size = int(getattr(config, "SERVICE_NOTIFY_BATCH_SIZE", 100) or 100)
    batch_size = max(1, min(batch_size, 1000))
    delay = max(0.0, float(getattr(config, "SERVICE_NOTIFY_BATCH_DELAY_SECONDS", 0.2) or 0))
    result: dict[str, dict] = {}
    offset = 0
    pages = 0
    try:
        while True:
            data = await client.list_users(offset=offset, limit=batch_size)
            if not isinstance(data, dict):
                break
            users = data.get("users") or []
            try:
                total = int(data.get("total") or 0)
            except (TypeError, ValueError):
                total = len(users)
            for item in users:
                if isinstance(item, dict) and item.get("username"):
                    result[str(item["username"])] = item
            pages += 1
            offset += len(users)
            if wanted.issubset(result.keys()):
                break
            if not users or offset >= total or len(users) < batch_size:
                break
            if pages >= 10000:
                break
            if delay > 0:
                await asyncio.sleep(delay)
        return result
    except PasarGuardError as exc:
        if isinstance(exc, PasarGuardNotFound) or exc.status in (404, 405):
            logger.info(
                "endpoint لیست کاربران PasarGuard در دسترس نیست؛ دریافت تک‌به‌تک با محدودیت نرخ"
            )
            return await _fetch_individually(client, list(wanted))
        raise


# ===================== ساخت پیام و دکمه‌ها =====================

async def _build_markup():
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    renew_label = await menu_service.get_template("btn_service_notify_renew") or "♻️ تمدید / خرید حجم"
    services_label = await menu_service.get_template("btn_service_notify_my_services") or "📦 سرویس‌های من"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=renew_label, callback_data="menu_renew")],
            [InlineKeyboardButton(text=services_label, callback_data="menu_my_services")],
        ]
    )


async def _build_ended_markup(target: dict):
    """دکمه «تمدید سرویس» اعلان پایان سرویس با callback امن شامل نوع و شناسه سرویس."""
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
    from callback_data import EndedServiceCallback

    label = await menu_service.get_template("btn_service_notify_ended_renew") or "تمدید سرویس"
    kind = "trial" if target.get("service_kind") == "trial" else "paid"
    if kind == "trial":
        service_id = int(target.get("user_id") or 0)
    else:
        service_id = int(target.get("transaction_id") or 0)
    callback_data = EndedServiceCallback(kind=kind, service_id=service_id).pack()
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text=label, callback_data=callback_data)]]
    )


def _looks_blocked(exc: Exception) -> bool:
    name = type(exc).__name__
    text = str(exc).lower()
    if name in ("TelegramForbiddenError", "TelegramNotFound", "TelegramBadRequest"):
        if any(k in text for k in ("blocked", "deactivated", "chat not found", "user is deactivated", "forbidden")):
            return True
    return any(k in text for k in (
        "bot was blocked", "user is deactivated", "chat not found", "forbidden: bot",
    ))


def _format_percent(percent: float | None) -> str:
    if percent is None:
        return "نامحدود"
    if percent >= 100:
        return "100"
    value = f"{percent:.1f}".rstrip("0").rstrip(".")
    return value or "0"


def _volume_added(old_limit, new_limit) -> bool:
    try:
        old = int(old_limit)
        new = int(new_limit)
    except (TypeError, ValueError):
        return False
    if old <= 0:
        return False
    return new == 0 or new > old


def _expire_extended(old_expire, new_expire) -> bool:
    try:
        old = int(old_expire)
        new = int(new_expire)
    except (TypeError, ValueError):
        return False
    if old <= 0:
        return False
    return new == 0 or new > old + 60


def _build_message_values(target: dict, panel_user: dict, user: dict,
                          now_ts: int) -> dict:
    total = int(panel_user.get("data_limit") or 0)
    used = int(panel_user.get("used_traffic") or 0)
    remaining = max(total - used, 0) if total > 0 else None
    percent = (remaining * 100.0 / total) if (total > 0 and remaining is not None) else None
    expire = provisioning.parse_panel_expire(panel_user.get("expire"))
    days_left = 0
    if expire > 0:
        days_left = max(0, int((expire - now_ts + 86399) // 86400))
    service_name = (
        target.get("plan_title")
        or target.get("plan_key")
        or target.get("panel_username")
        or "سرویس VPN"
    )
    status = str(panel_user.get("status") or "").lower()
    return {
        "service_name": html.escape(str(service_name)),
        "panel_username": html.escape(str(target.get("panel_username") or "")),
        "username": html.escape(str(target.get("panel_username") or "")),
        "remaining_volume": "نامحدود" if remaining is None else provisioning.format_traffic(remaining),
        "total_volume": "نامحدود" if total <= 0 else provisioning.format_traffic(total),
        "used_volume": "نامحدود" if total <= 0 else provisioning.format_traffic(used),
        "remaining_percent": _format_percent(percent),
        "expiry": provisioning.format_expiry(expire),
        "days_left": str(days_left),
        "status": provisioning.panel_status_label(status),
        "first_name": menu_service.safe_first_name((user or {}).get("first_name") or ""),
    }


async def _send_notification(bot, user_id: int, template_key: str, values: dict,
                             markup=None) -> tuple[bool, bool]:
    """ارسال پیام؛ خروجی (موفق؟، بلاک‌شده؟). هیچ استثنایی بیرون نمی‌دهد."""
    try:
        text = await menu_service.text(template_key, **values)
        if markup is None:
            markup = await _build_markup()
        await bot.send_message(user_id, text, reply_markup=markup)
        return True, False
    except Exception as exc:
        blocked = _looks_blocked(exc)
        if blocked:
            try:
                await db.mark_bot_blocked(user_id, "blocked_service_notify")
            except Exception:
                pass
            logger.info("کاربر %s ربات را بلاک کرده؛ اعلان سرویس ارسال نشد.", user_id)
        else:
            logger.warning(
                "ارسال اعلان سرویس به کاربر %s ناموفق بود: %s", user_id, type(exc).__name__
            )
        return False, blocked


# ===================== هسته بررسی =====================

def _evaluate_service_state(panel_user: dict, now_ts: int) -> dict:
    """محاسبه وضعیت سرویس از پاسخ PasarGuard: حجم/انقضا/پایان‌یافتن."""
    status = str(panel_user.get("status") or "").lower()
    try:
        total = max(0, int(panel_user.get("data_limit") or 0))
        used = max(0, int(panel_user.get("used_traffic") or 0))
    except (TypeError, ValueError):
        total, used = 0, 0
    remaining = max(total - used, 0) if total > 0 else None
    remaining_pct = (remaining * 100.0 / total) if (total > 0 and remaining is not None) else None
    expire = provisioning.parse_panel_expire(panel_user.get("expire"))
    is_expired = status == "expired" or (expire > 0 and expire <= now_ts)
    is_exhausted = (total > 0 and used >= total) or status == "limited"
    return {
        "status": status,
        "total": total,
        "used": used,
        "remaining": remaining,
        "remaining_pct": remaining_pct,
        "expire": expire,
        "is_expired": is_expired,
        "is_exhausted": is_exhausted,
        "is_ended": bool(is_expired or is_exhausted),
    }


async def check_services(bot, now: int | None = None, settings: dict | None = None,
                         client=None) -> dict:
    """یک دور بررسی همه سرویس‌های مشتریان (پولی + تست) و ارسال اعلان‌های لازم."""
    now_ts = int(now if now is not None else time.time())
    stats = {
        "checked": 0,
        "notified": 0,
        "skipped": 0,
        "skipped_blocked": 0,
        "deleted": 0,
        "errors": 0,
        "disabled": False,
        "ok": True,
    }
    if bot is None:
        stats["ok"] = False
        stats["errors"] = 1
        logger.warning("بررسی اعلان‌های سرویس بدون ربات ممکن نیست.")
        return stats

    settings = settings or await get_settings()
    if not settings.get("enabled"):
        stats["disabled"] = True
        return stats

    targets = await db.list_service_notification_targets()
    if not targets:
        return stats

    if client is None:
        try:
            client = await provisioning.get_client()
        except PasarGuardError as exc:
            stats["ok"] = False
            stats["errors"] = 1
            logger.warning("بررسی اعلان سرویس‌ها متوقف شد؛ خطای تنظیمات پنل: %s", exc.message)
            return stats

    usernames = [str(t["panel_username"]) for t in targets]
    try:
        panel_users = await _fetch_panel_users(client, usernames)
    except PasarGuardError as exc:
        stats["ok"] = False
        stats["errors"] = 1
        logger.warning("بررسی اعلان سرویس‌ها متوقف شد؛ خطای پنل PasarGuard: %s", exc.message)
        return stats
    except Exception as exc:
        stats["ok"] = False
        stats["errors"] = 1
        logger.warning(
            "بررسی اعلان سرویس‌ها متوقف شد؛ خطای غیرمنتظره در دریافت لیست پنل: %s",
            type(exc).__name__,
        )
        return stats

    send_delay = max(0.0, float(getattr(config, "SERVICE_NOTIFY_SEND_DELAY_SECONDS", 0.05) or 0))

    for target in targets:
        username = str(target.get("panel_username") or "")
        user_id = int(target.get("user_id") or 0)
        panel_user = panel_users.get(username)
        if panel_user is None:
            stats["deleted"] += 1
            logger.debug("سرویس %s در پنل PasarGuard یافت نشد (حذف‌شده)؛ رد شد.", username)
            continue

        user = await db.get_user(user_id)
        if not user:
            stats["skipped"] += 1
            continue
        if int(user.get("is_banned") or 0) == 1 or int(user.get("bot_blocked") or 0) == 1:
            stats["skipped_blocked"] += 1
            continue

        stats["checked"] += 1

        snap = _evaluate_service_state(panel_user, now_ts)
        if snap["status"] in ("disabled", "on_hold"):
            stats["skipped"] += 1
            continue

        state = await db.get_service_notification_state(username)
        flags = {col: int((state or {}).get(col) or 0) for col in FLAG_COLUMNS}
        if state and int(state.get("user_id") or 0) != user_id:
            flags = {col: 0 for col in FLAG_COLUMNS}
            state = None
        baseline_reset = False
        if state is not None:
            old_limit = state.get("last_data_limit")
            old_expire = state.get("last_expire")
            if old_limit is not None and old_expire is not None:
                if _volume_added(old_limit, snap["total"]) or _expire_extended(old_expire, snap["expire"]):
                    flags = {col: 0 for col in FLAG_COLUMNS}
                    baseline_reset = True
                    logger.info("تمدید/افزایش حجم سرویس %s تشخیص داده شد؛ پرچم‌های اعلان ریست شدند.", username)

        # بازیابی: اگر حجم/زمان مجدداً کافی شد، پرچم‌ها پاک می‌شوند تا هشدار بعدی ممکن باشد
        if not baseline_reset:
            if (snap["total"] > 0 and snap["remaining_pct"] is not None
                    and snap["remaining_pct"] > settings["low_volume_percent"]):
                flags["low_volume_sent"] = 0
                flags["critical_volume_sent"] = 0
            if not snap["is_exhausted"] and (snap["total"] <= 0 or snap["remaining"] > 0):
                flags["exhausted_sent"] = 0
            if snap["expire"] > 0 and snap["expire"] > now_ts + settings["expiry_days"] * 86400:
                flags["expiry_sent"] = 0
                flags["critical_expiry_sent"] = 0
            if not snap["is_expired"] and snap["status"] != "expired":
                flags["expired_sent"] = 0
            if not snap["is_ended"]:
                # سرویس دوباره فعال/تمدید شده → اعلان پایان بعدی باید دوباره ارسال شود
                flags["ended_sent"] = 0

        chosen_kind = None
        template_key = None
        ended_markup = None

        if snap["is_ended"]:
            if settings.get("ended_enabled", True) and not flags["ended_sent"]:
                # بازبینی تازه از پنل درست پیش از ارسال تا سرویسِ تازه‌تمدیدشده پیام پایان نگیرد
                try:
                    fresh = await client.get_user(username)
                except PasarGuardNotFound:
                    stats["deleted"] += 1
                    logger.info("سرویس %s پیش از ارسال اعلان پایان در پنل حذف شده بود؛ رد شد.", username)
                    continue
                except PasarGuardError as exc:
                    if isinstance(exc, (PasarGuardAuthError, PasarGuardUnavailable)):
                        stats["ok"] = False
                        stats["errors"] += 1
                        logger.warning(
                            "بررسی اعلان سرویس‌ها در بازبینی پیش از ارسال متوقف شد: %s", exc.message
                        )
                        return stats
                    stats["errors"] += 1
                    logger.warning(
                        "بازبینی سرویس %s پیش از اعلان پایان ناموفق بود: %s", username, exc.message
                    )
                    continue
                except Exception as exc:
                    stats["errors"] += 1
                    logger.warning(
                        "بازبینی سرویس %s پیش از اعلان پایان ناموفق بود: %s",
                        username, type(exc).__name__,
                    )
                    continue
                if not isinstance(fresh, dict):
                    stats["errors"] += 1
                    continue
                fresh_snap = _evaluate_service_state(fresh, now_ts)
                if fresh_snap["status"] in ("disabled", "on_hold"):
                    stats["skipped"] += 1
                    continue
                panel_user = fresh
                snap = fresh_snap
                if not snap["is_ended"]:
                    # درست پیش از ارسال تمدید/شارژ شده است → هیچ پیام پایانی ارسال نمی‌شود
                    flags = {col: 0 for col in FLAG_COLUMNS}
                    baseline_reset = True
                    await db.save_service_notification_state(
                        username, user_id, flags, snap["total"], snap["expire"]
                    )
                    stats["skipped"] += 1
                    logger.info(
                        "سرویس %s پیش از ارسال اعلان پایان تمدید/شارژ شد؛ اعلان پایان ارسال نشد.",
                        username,
                    )
                    continue
                chosen_kind = "ended"
                template_key = (
                    "service_notify_ended_trial_text"
                    if target.get("service_kind") == "trial"
                    else "service_notify_ended_paid_text"
                )
                ended_markup = await _build_ended_markup(target)
        elif target.get("service_kind") != "trial":
            # هشدارهای کمبود حجم/نزدیک انقضا مخصوص سرویس‌های پولی هستند؛
            # سرویس تست (۵ ساعته) فقط اعلان «پایان سرویس» می‌گیرد.
            if (settings["volume_enabled"] and snap["total"] > 0 and snap["remaining_pct"] is not None
                    and not snap["is_expired"] and not snap["is_exhausted"]):
                if (snap["remaining_pct"] <= settings["critical_volume_percent"]
                        and not flags["critical_volume_sent"]):
                    chosen_kind, template_key = "critical_volume", "service_notify_critical_volume_text"
                elif (snap["remaining_pct"] <= settings["low_volume_percent"]
                      and not flags["low_volume_sent"]):
                    chosen_kind, template_key = "low_volume", "service_notify_low_volume_text"

            if chosen_kind is None and settings["expiry_enabled"] and snap["expire"] > 0 and not snap["is_expired"]:
                seconds_left = snap["expire"] - now_ts
                if (seconds_left <= settings["critical_expiry_days"] * 86400
                        and not flags["critical_expiry_sent"]):
                    chosen_kind, template_key = "critical_expiry", "service_notify_critical_expiry_text"
                elif (seconds_left <= settings["expiry_days"] * 86400
                      and not flags["expiry_sent"]):
                    chosen_kind, template_key = "expiry", "service_notify_expiry_text"

        sent_any = False
        if chosen_kind and template_key:
            # The panel recheck may have taken several network retries.
            user = await db.get_user(user_id)
            if not user or user.get("is_banned") or user.get("bot_blocked"):
                stats["skipped_blocked"] += 1
                continue
            values = _build_message_values(target, panel_user, user, now_ts)
            if chosen_kind == "ended":
                ok, _blocked = await _send_notification(
                    bot, user_id, template_key, values, markup=ended_markup
                )
            else:
                ok, _blocked = await _send_notification(bot, user_id, template_key, values)
            if ok:
                sent_any = True
                stats["notified"] += 1
                if chosen_kind == "critical_volume":
                    flags["critical_volume_sent"] = 1
                    flags["low_volume_sent"] = 1
                elif chosen_kind == "low_volume":
                    flags["low_volume_sent"] = 1
                elif chosen_kind == "critical_expiry":
                    flags["critical_expiry_sent"] = 1
                    flags["expiry_sent"] = 1
                elif chosen_kind == "expiry":
                    flags["expiry_sent"] = 1
                elif chosen_kind == "ended":
                    flags["ended_sent"] = 1
                    if snap["is_expired"]:
                        flags["expired_sent"] = 1
                        flags["expiry_sent"] = 1
                        flags["critical_expiry_sent"] = 1
                    if snap["is_exhausted"]:
                        flags["exhausted_sent"] = 1
                        flags["low_volume_sent"] = 1
                        flags["critical_volume_sent"] = 1
                logger.info(
                    "اعلان سرویس (%s) برای کاربر %s / سرویس %s ارسال شد",
                    chosen_kind, user_id, username,
                )
            else:
                stats["errors"] += 1

        old_limit_saved = None if state is None else state.get("last_data_limit")
        old_expire_saved = None if state is None else state.get("last_expire")
        if (state is None or baseline_reset or sent_any
                or old_limit_saved != snap["total"] or old_expire_saved != snap["expire"]
                or any(state.get(key) != value for key, value in flags.items())):
            # Finish the write before pacing or propagating an orderly shutdown.
            save = asyncio.create_task(db.save_service_notification_state(
                username, user_id, flags, snap["total"], snap["expire"]
            ))
            try:
                await asyncio.shield(save)
            except asyncio.CancelledError:
                await save
                raise
        if chosen_kind and send_delay > 0:
            await asyncio.sleep(send_delay)

    if stats["notified"] or stats["errors"]:
        logger.info(
            "بررسی اعلان سرویس‌ها: بررسی‌شده=%s، ارسال‌شده=%s، خطا=%s، حذف‌شده=%s، رد‌شده=%s",
            stats["checked"], stats["notified"], stats["errors"],
            stats["deleted"], stats["skipped_blocked"],
        )
    else:
        logger.debug(
            "بررسی اعلان سرویس‌ها بدون ارسال: بررسی‌شده=%s، حذف‌شده=%s",
            stats["checked"], stats["deleted"],
        )
    return stats


async def notification_loop(bot) -> None:
    """حلقه پس‌زمینه دوره‌ای (از main.py اجرا می‌شود)."""
    try:
        interval_minutes = float(getattr(config, "SERVICE_NOTIFY_INTERVAL_MINUTES", 5) or 0)
    except (TypeError, ValueError):
        interval_minutes = 5
    if interval_minutes <= 0:
        logger.info("حلقه اعلان‌های سرویس غیرفعال است (SERVICE_NOTIFY_INTERVAL_MINUTES=0)")
        return
    interval_seconds = max(30.0, interval_minutes * 60.0)
    logger.info("حلقه اعلان‌های سرویس هر %.1f دقیقه اجرا می‌شود", interval_seconds / 60.0)
    while True:
        try:
            await asyncio.sleep(interval_seconds)
            await check_services(bot)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("خطا در حلقه بررسی اعلان‌های سرویس")

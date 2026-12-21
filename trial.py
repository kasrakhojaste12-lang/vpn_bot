# -*- coding: utf-8 -*-
"""
سرویس تست رایگان (Free Trial)

- هر کاربر تلگرام فقط یک بار می‌تواند تست بگیرد (رکورد یکتا در جدول trials با
  claim اتمیک BEGIN IMMEDIATE؛ دو کلیک هم‌زمان فقط یک کاربر پنل می‌سازند).
- کاربر پنل با الگوی tg<telegram_id>_test در PasarGuard ساخته می‌شود.
- حجم/مدت/محدودیت دستگاه از تنظیمات پنل مدیریت (app_settings) خوانده می‌شود.
- یادداشت مهم درباره PasarGuard: مدل رسمی User فیلدی برای «حداکثر اتصال هم‌زمان/IP»
  ندارد؛ نزدیک‌ترین گزینه پشتیبانی‌شده hwid_limit (محدودیت دستگاه‌های مجاز/HWID) است
  که در این ماژول ارسال می‌شود. expire نیز به‌صورت unix timestamp (ثانیه) ارسال می‌شود.
- انقضای سرویس تست به خود PasarGuard واگذار می‌شود (expire ست می‌شود و پنل خودش
  کاربر را در زمان مقرر منقضی/غیرفعال می‌کند)؛ حذف خودکار انجام نمی‌دهیم تا سابقه
  تست در پنل و دیتابیس حفظ شود.
"""
from __future__ import annotations

import html
import json
import logging
import time

import config
import database as db
import menu_service
import provisioning
from pasarguard import PasarGuardError, PasarGuardNotFound

logger = logging.getLogger(__name__)

GB = 1024 * 1024 * 1024

SETTING_ENABLED = "trial_enabled"
SETTING_DATA_GB = "trial_data_gb"
SETTING_DURATION_HOURS = "trial_duration_hours"
SETTING_CONNECTION_LIMIT = "trial_connection_limit"

DEFAULT_ENABLED = True
DEFAULT_DATA_GB = 1.0
DEFAULT_DURATION_HOURS = 5
DEFAULT_CONNECTION_LIMIT = 2  # 0 = بدون محدودیت (hwid_limit ارسال نمی‌شود)

HWID_NOTE = (
    "PasarGuard فیلد محدودیت «اتصال هم‌زمان/IP» به‌ازای هر کاربر ندارد؛ "
    "نزدیک‌ترین گزینه رسمی hwid_limit (محدودیت دستگاه/HWID) است که برای کاربر تست ارسال می‌شود. "
    "برای اعمال واقعی آن باید قابلیت HWID در پنل PasarGuard فعال باشد."
)


async def get_settings() -> dict:
    enabled = await db.get_bool_setting(SETTING_ENABLED, DEFAULT_ENABLED)
    raw_gb = await db.get_setting(SETTING_DATA_GB, None)
    try:
        data_gb = float(str(raw_gb).strip()) if raw_gb is not None else DEFAULT_DATA_GB
    except (TypeError, ValueError):
        data_gb = DEFAULT_DATA_GB
    if data_gb <= 0 or data_gb > 1000:
        data_gb = DEFAULT_DATA_GB
    data_gb = round(data_gb, 3)
    duration_hours = await db.get_int_setting(
        SETTING_DURATION_HOURS, DEFAULT_DURATION_HOURS, 1, 720
    )
    connection_limit = await db.get_int_setting(
        SETTING_CONNECTION_LIMIT, DEFAULT_CONNECTION_LIMIT, 0, 100
    )
    return {
        "enabled": enabled,
        "data_gb": data_gb,
        "data_limit_bytes": int(round(data_gb * GB)),
        "duration_hours": duration_hours,
        "connection_limit": connection_limit,
        "hwid_note": HWID_NOTE,
    }


async def save_settings(values: dict) -> dict:
    """ذخیره تنظیمات (ورودی باید از قبل اعتبارسنجی شده باشد)."""
    if "enabled" in values and values["enabled"] is not None:
        await db.set_setting(SETTING_ENABLED, "1" if values["enabled"] else "0")
    if "data_gb" in values and values["data_gb"] is not None:
        await db.set_setting(SETTING_DATA_GB, str(round(float(values["data_gb"]), 3)))
    if "duration_hours" in values and values["duration_hours"] is not None:
        await db.set_setting(SETTING_DURATION_HOURS, str(int(values["duration_hours"])))
    if "connection_limit" in values and values["connection_limit"] is not None:
        await db.set_setting(SETTING_CONNECTION_LIMIT, str(int(values["connection_limit"])))
    return await get_settings()


def _connection_limit_text(limit: int) -> str:
    try:
        value = int(limit)
    except (TypeError, ValueError):
        value = 0
    if value <= 0:
        return "نامحدود"
    return f"{value} دستگاه"


def _looks_blocked(exc: Exception) -> bool:
    name = type(exc).__name__
    text = str(exc).lower()
    if "forbidden" in name.lower():
        return True
    return any(
        marker in text
        for marker in ("bot was blocked", "user is deactivated", "chat not found", "forbidden: bot")
    )


async def _deliver_trial_message(bot, telegram_id: int, first_name: str, trial: dict) -> None:
    """ارسال لینک اشتراک (قابل کپی) + QR + حجم/مدت/محدودیت دستگاه با تابع مشترک تحویل."""
    if bot is None:
        raise RuntimeError("bot_unavailable")
    sub_url = str(trial.get("subscription_url") or "").strip()
    if not sub_url:
        raise RuntimeError("missing_subscription_url")
    try:
        raw_links = json.loads(trial.get("config_links") or "[]")
        if not isinstance(raw_links, list):
            raw_links = []
    except (TypeError, ValueError):
        raw_links = []

    template = await menu_service.get_template("trial_delivery_text")
    message = menu_service.render(
        template,
        first_name=menu_service.safe_first_name(first_name),
        volume=provisioning.format_traffic(int(trial.get("data_limit_bytes") or 0)),
        duration_hours=str(int(trial.get("duration_hours") or 0)),
        expiry=provisioning.format_expiry(trial.get("expire_at")),
        connection_limit=_connection_limit_text(trial.get("connection_limit")),
        panel_username=html.escape(str(trial.get("panel_username") or "")),
        subscription_link=provisioning.subscription_link_html(sub_url),
        config_links=provisioning.escape_config_links(raw_links),
    )

    await provisioning.deliver_config_message(
        bot, telegram_id, message, sub_url, qr_filename="trial_qr.png",
    )


async def request_trial(bot, telegram_id: int, first_name: str = "") -> dict:
    """پردازش کامل درخواست تست رایگان.

    خروجی: {"status": "success"|"disabled"|"already_used"|"in_progress"|
                        "delivery_failed"|"error", ...}
    """
    telegram_id = int(telegram_id)
    settings = await get_settings()
    if not settings["enabled"]:
        return {"status": "disabled"}

    data_limit_bytes = int(settings["data_limit_bytes"])
    duration_hours = int(settings["duration_hours"])
    connection_limit = int(settings["connection_limit"])

    claim = await db.claim_trial_slot(
        telegram_id, data_limit_bytes, duration_hours, connection_limit
    )
    action = claim["action"]
    trial = claim.get("trial") or {}

    if action == "already_used":
        return {"status": "already_used", "trial": trial}
    if action == "in_progress":
        return {"status": "in_progress", "trial": trial}

    if action == "redeliver":
        try:
            await _deliver_trial_message(bot, telegram_id, first_name, trial)
        except Exception as exc:
            if _looks_blocked(exc):
                try:
                    await db.mark_bot_blocked(telegram_id, "blocked_trial_delivery")
                except Exception:
                    pass
            logger.warning(
                "ارسال مجدد تست رایگان به کاربر %s ناموفق بود: %s",
                telegram_id, type(exc).__name__,
            )
            # برگرداندن وضعیت به active/delivered=0 تا کلیک بعدی دوباره تلاش کند
            try:
                await db.mark_trial_active(
                    telegram_id,
                    subscription_url=str(trial.get("subscription_url") or ""),
                    config_links=json.loads(trial.get("config_links") or "[]") if trial.get("config_links") else [],
                    expire_at=int(trial.get("expire_at") or 0),
                    panel_user_id=trial.get("panel_user_id"),
                    delivered=False,
                )
            except Exception:
                pass
            return {"status": "delivery_failed", "trial": trial}
        await db.mark_trial_delivered(telegram_id)
        return {"status": "success", "trial": await db.get_trial(telegram_id)}

    username = db.trial_panel_username(telegram_id)
    expire_at_target = int(time.time()) + duration_hours * 3600
    hwid_limit = connection_limit if connection_limit > 0 else None

    # ---------- ساخت/ویرایش کاربر در PasarGuard ----------
    try:
        client = await provisioning.get_client()
        account = None
        try:
            existing = await client.get_user(username)
        except PasarGuardNotFound:
            existing = None

        if existing:
            # تلاش نیمه‌کاره قبلی: همان کاربر پنل دوباره تنظیم و مصرفش صفر می‌شود
            updated = await client.modify_user(
                username,
                data_limit=data_limit_bytes,
                expire=expire_at_target,
                status="active",
                hwid_limit=hwid_limit,
            )
            try:
                await client.reset_usage(username)
            except PasarGuardError as exc:
                logger.info("ریست مصرف تست %s ناموفق بود: %s", username, exc.message)
            account = updated or await client.get_user(username)
        else:
            try:
                account = await client.create_user(
                    username,
                    data_limit=data_limit_bytes,
                    expire=expire_at_target,
                    note=f"free trial tg {telegram_id}",
                    hwid_limit=hwid_limit,
                )
            except PasarGuardError as exc:
                if exc.status == 409:
                    updated = await client.modify_user(
                        username,
                        data_limit=data_limit_bytes,
                        expire=expire_at_target,
                        status="active",
                        hwid_limit=hwid_limit,
                    )
                    account = updated or await client.get_user(username)
                else:
                    raise
        if not account:
            account = await client.get_user(username)

        if hwid_limit is not None and isinstance(account, dict) and "hwid_limit" not in account:
            logger.warning(
                "پنل پاسخ hwid_limit را برای کاربر تست %s برنگرداند؛ ممکن است نسخه پنل از HWID پشتیبانی نکند.",
                username,
            )

        sub_url = client._absolute_url(str(account.get("subscription_url") or ""))
        if not sub_url:
            account = await client.get_user(username)
            sub_url = client._absolute_url(str(account.get("subscription_url") or ""))
        if not sub_url:
            raise PasarGuardError("پنل لینک اشتراک را برای کاربر تست برنگرداند.")
        raw_links = await client.fetch_raw_links(sub_url)
        expire_at_actual = provisioning.parse_panel_expire(account.get("expire")) or expire_at_target
        await db.mark_trial_active(
            telegram_id,
            subscription_url=sub_url,
            config_links=raw_links,
            expire_at=expire_at_actual,
            panel_user_id=account.get("id"),
            delivered=False,
        )
    except PasarGuardError as exc:
        logger.warning("ساخت تست رایگان برای کاربر %s ناموفق بود: %s", telegram_id, exc.message)
        await db.mark_trial_failed(telegram_id, exc.message)
        return {"status": "error", "error": exc.message}
    except Exception as exc:
        logger.exception("خطای داخلی ساخت تست رایگان برای کاربر %s", telegram_id)
        await db.mark_trial_failed(telegram_id, f"internal:{type(exc).__name__}")
        return {"status": "error", "error": "internal_error"}

    # ---------- تحویل به کاربر ----------
    trial = await db.get_trial(telegram_id)
    try:
        await _deliver_trial_message(bot, telegram_id, first_name, trial or {})
    except Exception as exc:
        if _looks_blocked(exc):
            try:
                await db.mark_bot_blocked(telegram_id, "blocked_trial_delivery")
            except Exception:
                pass
        logger.warning(
            "ارسال پیام تست رایگان به کاربر %s ناموفق بود: %s",
            telegram_id, type(exc).__name__,
        )
        return {"status": "delivery_failed", "trial": trial}

    await db.mark_trial_delivered(telegram_id)
    return {"status": "success", "trial": await db.get_trial(telegram_id)}

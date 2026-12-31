# -*- coding: utf-8 -*-
"""
سرویس تست رایگان (Free Trial)

- هر کاربر تلگرام فقط یک بار می‌تواند تست بگیرد (رکورد یکتا در جدول trials با
  claim اتمیک BEGIN IMMEDIATE؛ دو کلیک هم‌زمان فقط یک کاربر پنل می‌سازند).
- کاربر پنل جدید با الگوی <base>_test_<counter> ساخته می‌شود (base از نام کاربری تلگرام و در نبود آن tg<telegram_id>).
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
import panel_username as panel_naming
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


# A slow live send must not be mistaken for an abandoned database claim after 5 minutes.
_in_flight: set[int] = set()


async def request_trial(bot, telegram_id: int, first_name: str = "") -> dict:
    telegram_id = int(telegram_id)
    if telegram_id in _in_flight:
        return {"status": "in_progress"}
    _in_flight.add(telegram_id)
    try:
        return await _request_trial(bot, telegram_id, first_name)
    finally:
        _in_flight.discard(telegram_id)


def _trial_note(telegram_id: int) -> str:
    return f"free trial tg {int(telegram_id)}"


async def _activate_existing_trial_account(client, username: str, data_limit: int,
                                           expire: int, hwid_limit: int | None):
    """Re-use a trial account that already belongs to this trial (partial/crash)."""
    account = await client.modify_user(
        username,
        data_limit=data_limit,
        expire=expire,
        status="active",
        hwid_limit=hwid_limit,
    )
    await client.reset_usage(username)
    return account or await client.get_user(username)


async def _reconcile_stored_trial_account(client, telegram_id: int, username: str,
                                          data_limit: int, expire: int,
                                          hwid_limit: int | None):
    note = _trial_note(telegram_id)
    try:
        existing = await client.get_user(username)
    except PasarGuardNotFound:
        existing = None
    if existing is not None:
        if str(existing.get("note") or "") != note:
            raise PasarGuardError("نام کاربری تست در پنل متعلق به این کاربر نیست؛ نیاز به بررسی دستی دارد.")
        return await _activate_existing_trial_account(
            client, username, data_limit, expire, hwid_limit
        )
    try:
        account = await client.create_user(
            username,
            data_limit=data_limit,
            expire=expire,
            note=note,
            hwid_limit=hwid_limit,
        )
        return account or await client.get_user(username)
    except PasarGuardError as exc:
        if exc.status != 409:
            raise
        existing = await client.get_user(username)
        if not existing or str(existing.get("note") or "") != note:
            raise PasarGuardError("نام کاربری تست در پنل متعلق به این کاربر نیست؛ نیاز به بررسی دستی دارد.")
        return await _activate_existing_trial_account(
            client, username, data_limit, expire, hwid_limit
        )


async def _allocate_fresh_trial_account(client, telegram_id: int, data_limit: int,
                                        expire: int, hwid_limit: int | None):
    note = _trial_note(telegram_id)
    user = await db.get_user(telegram_id)
    base = panel_naming.build_base(
        (user or {}).get("username"), telegram_id, panel_naming.TRIAL_MARKER
    )
    for counter in range(1, panel_naming.MAX_COUNTER + 1):
        candidate = panel_naming.build_candidate(
            base, counter, panel_naming.TRIAL_MARKER
        )
        if not await db.claim_panel_username_candidate(
            candidate, telegram_id, None, kind="trial"
        ):
            continue
        try:
            existing = await client.get_user(candidate)
        except PasarGuardNotFound:
            existing = None
        except PasarGuardError:
            await db.release_panel_username(candidate, "trial", telegram_id, None)
            raise
        if existing is not None:
            await db.release_panel_username(candidate, "trial", telegram_id, None)
            continue
        try:
            await db.set_trial_panel_username(telegram_id, candidate)
        except Exception:
            await db.release_panel_username(candidate, "trial", telegram_id, None)
            raise
        try:
            account = await client.create_user(
                candidate,
                data_limit=data_limit,
                expire=expire,
                note=note,
                hwid_limit=hwid_limit,
            )
            return candidate, (account or await client.get_user(candidate))
        except PasarGuardError as exc:
            if exc.status == 409:
                await db.release_panel_username(candidate, "trial", telegram_id, None)
                await db.reset_trial_panel_username(telegram_id)
                continue
            if exc.status in (400, 401, 403, 404, 422):
                await db.release_panel_username(candidate, "trial", telegram_id, None)
                await db.reset_trial_panel_username(telegram_id)
            raise
    raise PasarGuardError("نام کاربری آزاد برای ساخت تست پیدا نشد؛ لطفاً بعداً تلاش کنید.")


async def _request_trial(bot, telegram_id: int, first_name: str) -> dict:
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
        return await _send_claimed_trial(bot, telegram_id, first_name, trial)

    stored_username = str(trial.get("panel_username") or "").strip()
    expire_at_target = int(time.time()) + duration_hours * 3600
    hwid_limit = connection_limit if connection_limit > 0 else None

    # ---------- ساخت/ویرایش کاربر در PasarGuard ----------
    try:
        client = await provisioning.get_client()
        if panel_naming.is_pending_username(stored_username):
            username, account = await _allocate_fresh_trial_account(
                client, telegram_id, data_limit_bytes, expire_at_target, hwid_limit,
            )
        else:
            username = stored_username
            account = await _reconcile_stored_trial_account(
                client, telegram_id, username, data_limit_bytes,
                expire_at_target, hwid_limit,
            )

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
            sending=True,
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
    return await _send_claimed_trial(bot, telegram_id, first_name, await db.get_trial(telegram_id))


async def _send_claimed_trial(bot, telegram_id: int, first_name: str, trial: dict) -> dict:
    try:
        await _deliver_trial_message(bot, telegram_id, first_name, trial)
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
        await db.mark_trial_failed(telegram_id, f"delivery:{type(exc).__name__}")
        return {"status": "delivery_failed", "trial": await db.get_trial(telegram_id)}

    await db.mark_trial_delivered(telegram_id)
    return {"status": "success", "trial": await db.get_trial(telegram_id)}

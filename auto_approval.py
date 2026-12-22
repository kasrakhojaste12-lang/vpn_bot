# -*- coding: utf-8 -*-
"""حالت تایید خودکار سفارش‌های خرید.

تنظیمات در جدول app_settings ذخیره می‌شود:
  - auto_approve_enabled               (پیش‌فرض: خاموش)
  - auto_approve_scope                 wallet | wallet_receipt | all (پیش‌فرض: wallet)
  - auto_approve_max_amount            سقف مبلغ به تومان؛ 0 = بدون محدودیت
  - auto_approve_daily_limit_per_user  سقف تعداد سفارش خودکار هر کاربر در روز؛ 0 = بدون محدودیت
"""
from __future__ import annotations

import logging
import time
from datetime import datetime

import database as db
import menu_service
from config import format_toman

logger = logging.getLogger(__name__)

SETTING_ENABLED = "auto_approve_enabled"
SETTING_SCOPE = "auto_approve_scope"
SETTING_MAX_AMOUNT = "auto_approve_max_amount"
SETTING_DAILY_LIMIT = "auto_approve_daily_limit_per_user"

SCOPE_WALLET = "wallet"
SCOPE_WALLET_RECEIPT = "wallet_receipt"
SCOPE_ALL = "all"
VALID_SCOPES = (SCOPE_WALLET, SCOPE_WALLET_RECEIPT, SCOPE_ALL)
DEFAULT_SCOPE = SCOPE_WALLET

SCOPE_OPTIONS = [
    {"key": SCOPE_WALLET, "label": "فقط پرداخت از کیف پول (پیش‌فرض)"},
    {"key": SCOPE_WALLET_RECEIPT, "label": "کیف پول + کارت‌به‌کارت/فیش"},
    {"key": SCOPE_ALL, "label": "همه سفارش‌ها"},
]
SCOPE_LABELS = {item["key"]: item["label"] for item in SCOPE_OPTIONS}

MAX_AMOUNT_LIMIT = 10 ** 12
MAX_DAILY_LIMIT = 1000


async def get_settings() -> dict:
    enabled = await db.get_bool_setting(SETTING_ENABLED, False)
    scope = str(await db.get_setting(SETTING_SCOPE, DEFAULT_SCOPE) or DEFAULT_SCOPE).strip().lower()
    if scope not in VALID_SCOPES:
        scope = DEFAULT_SCOPE
    max_amount = await db.get_int_setting(SETTING_MAX_AMOUNT, 0, 0, MAX_AMOUNT_LIMIT)
    daily_limit = await db.get_int_setting(SETTING_DAILY_LIMIT, 0, 0, MAX_DAILY_LIMIT)
    return {
        "enabled": enabled,
        "scope": scope,
        "scope_label": SCOPE_LABELS.get(scope, scope),
        "max_amount": max_amount,
        "daily_limit_per_user": daily_limit,
    }


async def save_settings(values: dict) -> dict:
    if values.get("enabled") is not None:
        await db.set_setting(SETTING_ENABLED, "1" if values["enabled"] else "0")
    if values.get("scope") is not None:
        scope = str(values["scope"]).strip().lower()
        if scope in VALID_SCOPES:
            await db.set_setting(SETTING_SCOPE, scope)
    if values.get("max_amount") is not None:
        value = max(0, min(MAX_AMOUNT_LIMIT, int(values["max_amount"])))
        await db.set_setting(SETTING_MAX_AMOUNT, str(value))
    if values.get("daily_limit_per_user") is not None:
        value = max(0, min(MAX_DAILY_LIMIT, int(values["daily_limit_per_user"])))
        await db.set_setting(SETTING_DAILY_LIMIT, str(value))
    return await get_settings()


async def set_enabled(enabled: bool) -> dict:
    await db.set_setting(SETTING_ENABLED, "1" if enabled else "0")
    return await get_settings()


def day_start_timestamp(now_ts: int | None = None) -> int:
    """ابتدای روز محلی (ساعت ۰۰:۰۰) برای سهمیه روزانه."""
    ts = int(now_ts if now_ts is not None else time.time())
    dt = datetime.fromtimestamp(ts).replace(hour=0, minute=0, second=0, microsecond=0)
    return int(dt.timestamp())


def classify_payment_method(tx: dict) -> str:
    """روش پرداخت سفارش: wallet یا receipt (یا other برای مقادیر ناشناخته)."""
    explicit = str((tx or {}).get("payment_method") or "").strip().lower()
    if explicit in ("wallet", "receipt"):
        return explicit
    if explicit:
        # مقدار صریح ناشناخته نباید در دامنه wallet/wallet_receipt خودکار تایید شود
        return "receipt" if (tx or {}).get("receipt_photo_id") else "other"
    if (tx or {}).get("receipt_photo_id"):
        return "receipt"
    payment_state = str((tx or {}).get("payment_state") or "").strip().lower()
    if payment_state in ("", "held", "charged", "legacy_charged", "released", "refunded"):
        return "wallet"
    return "other"


def scope_allows(scope: str, payment_method: str) -> bool:
    if scope == SCOPE_WALLET:
        return payment_method == "wallet"
    if scope == SCOPE_WALLET_RECEIPT:
        return payment_method in ("wallet", "receipt")
    if scope == SCOPE_ALL:
        return True
    return False


def evaluate_eligibility(tx: dict, settings: dict, auto_count_today: int = 0) -> tuple[bool, str]:
    if not settings.get("enabled"):
        return False, "disabled"
    method = classify_payment_method(tx)
    if not scope_allows(str(settings.get("scope") or DEFAULT_SCOPE), method):
        return False, "scope"
    max_amount = int(settings.get("max_amount") or 0)
    if max_amount > 0 and int(tx.get("amount") or 0) > max_amount:
        return False, "max_amount"
    daily_limit = int(settings.get("daily_limit_per_user") or 0)
    if daily_limit > 0 and int(auto_count_today or 0) >= daily_limit:
        return False, "daily_limit"
    return True, "ok"


async def try_auto_approve(bot, tx_id: int) -> dict:
    """اگر سفارش واجد شرایط حالت تایید خودکار باشد، آن را اتمیک تایید و provision می‌کند.

    خروجی:
      {"handled": True, "auto": True, "result": {...}}
      {"handled": False, "reason": "disabled"|"scope"|"max_amount"|"daily_limit"|...}
    """
    tx = await db.get_transaction(int(tx_id))
    if not tx or tx["type"] != "purchase":
        return {"handled": False, "reason": "not_found"}
    # سفارش‌های قبلاً پردازش‌شده (از جمله تحویل فوری/instant، auto یا manual) هرگز
    # نباید دوباره توسط حالت تایید خودکار پردازش شوند.
    if tx.get("approval_mode") or tx.get("status") != "awaiting_delivery":
        return {"handled": False, "reason": "already_processed"}
    settings = await get_settings()
    now_ts = int(time.time())
    day_start = day_start_timestamp(now_ts)
    auto_count = 0
    if settings.get("enabled"):
        auto_count = await db.count_auto_approved_for_user(int(tx["user_id"]), day_start)
    eligible, reason = evaluate_eligibility(tx, settings, auto_count)
    if not eligible:
        return {"handled": False, "reason": reason}

    import provisioning  # import محلی برای جلوگیری از چرخه
    try:
        result = await provisioning.approve_purchase(
            bot, int(tx_id),
            auto=True,
            actor_username="auto",
            daily_limit=int(settings.get("daily_limit_per_user") or 0),
            day_start_ts=day_start,
            now_ts=now_ts,
        )
    except provisioning.ProvisioningError as exc:
        code = getattr(exc, "code", None)
        if code == "daily_limit":
            return {"handled": False, "reason": "daily_limit"}
        fresh = await db.get_transaction(int(tx_id))
        if code in ("order_cancelled",) or not fresh or fresh["status"] != "awaiting_delivery":
            return {"handled": True, "auto": True,
                    "result": {"ok": False, "status": "error", "message": str(exc)}}
        return {"handled": False, "reason": code or "error", "error": str(exc)}
    return {"handled": True, "auto": True, "result": result}


async def status_text(settings: dict | None = None) -> str:
    settings = settings or await get_settings()
    status_line = "🟢 روشن" if settings.get("enabled") else "🔴 خاموش"
    max_amount = int(settings.get("max_amount") or 0)
    daily_limit = int(settings.get("daily_limit_per_user") or 0)
    return await menu_service.text(
        "admin_auto_approve_status_text",
        status=status_line,
        scope=settings.get("scope_label") or settings.get("scope") or DEFAULT_SCOPE,
        max_amount=(format_toman(max_amount) if max_amount > 0 else "بدون محدودیت"),
        daily_limit=(str(daily_limit) if daily_limit > 0 else "بدون محدودیت"),
    )

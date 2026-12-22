# -*- coding: utf-8 -*-
"""ارسال فوری کانفیگ برای خرید از کیف پول (Instant wallet delivery).

این قابلیت جدا از «حالت تایید خودکار» است:
  - فقط برای سفارش‌های خرید پرداخت‌شده از کیف پول (payment_method = wallet) اعمال می‌شود.
  - پیش‌فرض روشن است و می‌توان سقف مبلغ هر خرید فوری را تعیین کرد (۰ = بدون محدودیت).
  - در صورت واجد شرایط بودن، سفارش بلافاصله از همان مسیر امن provisioning
    (هولد → ساخت/تمدید در پنل → تحویل → کسر نهایی؛ خطا → failed + آزادسازی هولد + تلاش مجدد)
    پردازش می‌شود و دیگر نیازی به تایید ادمین نیست.
  - اگر خاموش باشد یا مبلغ از سقف بیشتر باشد، مسیر قبلی (حالت تایید خودکار در صورت
    فعال بودن، وگرنه اعلان ادمین با دکمه‌های تایید/ارسال دستی/بازگشت وجه) اجرا می‌شود.
  - سفارش‌های فیشی/کارت‌به‌کارت هرگز توسط این قابلیت تحویل فوری نمی‌شوند.

تنظیمات در جدول app_settings:
  - instant_wallet_delivery_enabled   (پیش‌فرض: True)
  - instant_wallet_delivery_max_amount (تومان؛ ۰ = بدون محدودیت)
"""
from __future__ import annotations

import logging

import database as db

logger = logging.getLogger(__name__)

SETTING_ENABLED = "instant_wallet_delivery_enabled"
SETTING_MAX_AMOUNT = "instant_wallet_delivery_max_amount"

DEFAULT_ENABLED = True
MAX_AMOUNT_LIMIT = 10 ** 12

APPROVAL_MODE = "instant"
APPROVED_BY = "instant_wallet"
HISTORY_EVENT = "instant_approved"
HISTORY_DETAIL = "instant_wallet"


async def get_settings() -> dict:
    enabled = await db.get_bool_setting(SETTING_ENABLED, DEFAULT_ENABLED)
    max_amount = await db.get_int_setting(SETTING_MAX_AMOUNT, 0, 0, MAX_AMOUNT_LIMIT)
    return {
        "enabled": bool(enabled),
        "max_amount": int(max_amount),
        "default_enabled": DEFAULT_ENABLED,
        "max_amount_limit": MAX_AMOUNT_LIMIT,
    }


async def save_settings(values: dict) -> dict:
    if values.get("enabled") is not None:
        await db.set_setting(SETTING_ENABLED, "1" if values["enabled"] else "0")
    if values.get("max_amount") is not None:
        value = max(0, min(MAX_AMOUNT_LIMIT, int(values["max_amount"])))
        await db.set_setting(SETTING_MAX_AMOUNT, str(value))
    return await get_settings()


def is_wallet_purchase(tx: dict | None) -> bool:
    """آیا این تراکنش خرید از کیف پول است (نه فیش/کارت‌به‌کارت)؟"""
    if not tx or tx.get("type") != "purchase":
        return False
    if tx.get("receipt_photo_id"):
        return False
    explicit = str(tx.get("payment_method") or "").strip().lower()
    if explicit:
        return explicit == "wallet"
    # سازگاری با سفارش‌های قدیمی که ستون payment_method ندارند
    payment_state = str(tx.get("payment_state") or "").strip().lower()
    return payment_state in ("", "held")


def evaluate_eligibility(tx: dict, settings: dict) -> tuple[bool, str]:
    """بررسی واجد شرایط بودن سفارش برای ارسال فوری از کیف پول."""
    if not settings.get("enabled"):
        return False, "disabled"
    if not is_wallet_purchase(tx):
        return False, "not_wallet"
    max_amount = int(settings.get("max_amount") or 0)
    if max_amount > 0 and int(tx.get("amount") or 0) > max_amount:
        return False, "max_amount"
    return True, "ok"


async def try_instant_delivery(bot, tx_id: int) -> dict:
    """اگر سفارش واجد شرایط باشد، آن را اتمیک با نشانه instant/wallet پردازش می‌کند.

    خروجی:
      {"handled": True, "instant": True, "result": {...}}
      {"handled": False, "reason": "disabled"|"not_wallet"|"max_amount"|"already_processed"|...}
    """
    tx = await db.get_transaction(int(tx_id))
    if not tx or tx["type"] != "purchase":
        return {"handled": False, "reason": "not_found"}
    if tx.get("approval_mode") or tx.get("status") != "awaiting_delivery":
        # قبلاً توسط مسیر دیگری (instant/auto/manual) پردازش شده یا در وضعیت مناسب نیست
        return {"handled": False, "reason": "already_processed"}
    settings = await get_settings()
    eligible, reason = evaluate_eligibility(tx, settings)
    if not eligible:
        return {"handled": False, "reason": reason}

    import provisioning  # import محلی برای جلوگیری از چرخه
    try:
        result = await provisioning.approve_purchase(
            bot, int(tx_id),
            instant=True,
            actor_username=APPROVED_BY,
        )
    except provisioning.ProvisioningError as exc:
        code = getattr(exc, "code", None)
        fresh = await db.get_transaction(int(tx_id))
        if (code in ("in_progress", "already_done", "failed_use_retry", "order_cancelled")
                or not fresh or fresh["status"] != "awaiting_delivery"
                or fresh.get("approval_mode")):
            return {
                "handled": True,
                "instant": True,
                "result": {"ok": False, "status": "error", "message": str(exc)},
            }
        logger.warning("ارسال فوری سفارش #%s پیش از claim ناموفق بود: %s", tx_id, exc)
        return {"handled": False, "reason": code or "error", "error": str(exc)}
    return {"handled": True, "instant": True, "result": result}

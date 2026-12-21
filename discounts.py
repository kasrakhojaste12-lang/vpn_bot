# -*- coding: utf-8 -*-
"""منطق کسب‌وکار کدهای تخفیف.

سیاست شمارش استفاده: هر کد هنگام «اعمال روی صفحه تأیید خرید» یک استفاده را
به‌صورت اتمیک رزرو می‌کند (status='reserved') تا ظرفیت کد هرگز در درخواست‌های
هم‌زمان رد نشود. هنگام پرداخت موفق، رزرو به «استفاده‌شده» (used) تبدیل می‌شود؛
در صورت لغو با /cancel یا رها کردن خرید، رزرو آزاد (released) می‌شود. رزروهای
کهنه‌تر از RESERVATION_TTL_SECONDS نیز به‌صورت خودکار پیش از شمارش بعدی آزاد
می‌شوند.
"""
import re
import time

import database as db
import menu_service

RESERVATION_TTL_SECONDS = 30 * 60
MAX_CODE_LENGTH = 32

ERROR_TEXT_KEYS = {
    "not_found": "discount_error_not_found",
    "inactive": "discount_error_inactive",
    "expired": "discount_error_expired",
    "limit": "discount_error_limit_reached",
    "user_limit": "discount_error_user_limit",
    "plan": "discount_error_plan",
    "invalid_redemption": "discount_error_invalid_reservation",
    "insufficient_balance": "insufficient_balance_text",
}


def normalize_code(raw: str | None) -> str:
    """کد تخفیف بدون فاصله و به حروف بزرگ (مقایسه غیرحساس به بزرگی/کوچکی)."""
    if raw is None:
        return ""
    text = str(raw).strip()
    text = re.sub(r"\s+", "", text)
    return text.upper()


async def error_message(error_code: str) -> str:
    key = ERROR_TEXT_KEYS.get(str(error_code), "discount_error_not_found")
    return await menu_service.text(key)


async def apply_discount(user_id: int, raw_code: str, plan: dict,
                         existing_discount: dict | None = None) -> dict:
    """اعتبارسنجی و رزرو کد تخفیف برای یک پلن.

    خروجی: {"ok": True, "discount": {...}} یا {"ok": False, "error": "<code>"}
    اگر همان کد قبلاً روی همین پلن رزرو شده باشد، همان رزرو برگردانده می‌شود.
    در صورت جایگزینی کد قبلی با کد جدید، ابتدا کد جدید رزرو و سپس رزرو قدیمی
    آزاد می‌شود تا در صورت خطای کد جدید، تخفیف قبلی از دست نرود.
    """
    normalized = normalize_code(raw_code)
    if not normalized or len(normalized) > MAX_CODE_LENGTH:
        return {"ok": False, "error": "not_found"}
    plan_key = str(plan.get("plan_key") or "")

    if (existing_discount
            and existing_discount.get("plan_key") == plan_key
            and existing_discount.get("code_norm") == normalized
            and existing_discount.get("redemption_id")):
        red = await db.get_discount_redemption(int(existing_discount["redemption_id"]))
        if red and red["status"] == "reserved":
            return {"ok": True, "discount": existing_discount, "already": True}

    result = await db.reserve_discount_redemption(
        normalized, int(user_id), plan_key, int(plan.get("price") or 0),
        int(time.time()), RESERVATION_TTL_SECONDS,
    )
    if not result.get("ok"):
        return result

    if existing_discount and existing_discount.get("redemption_id"):
        await db.release_discount_redemption(
            int(existing_discount["redemption_id"]), int(user_id)
        )

    discount = {
        "redemption_id": result["redemption_id"],
        "code_id": result["code_id"],
        "code": result["code"],
        "code_norm": normalized,
        "percent": int(result["percent"]),
        "plan_key": plan_key,
        "original_amount": int(result["original_amount"]),
        "discount_amount": int(result["discount_amount"]),
        "final_amount": int(result["final_amount"]),
    }
    return {"ok": True, "discount": discount}


async def release_from_state(state, user_id: int | None) -> None:
    """اگر در FSM یک رزرو کد تخفیف وجود دارد، آن را آزاد می‌کند. هرگز خطا پرتاب نمی‌کند."""
    if state is None or user_id is None:
        return
    try:
        data = await state.get_data()
    except Exception:
        return
    if not isinstance(data, dict):
        return
    discount = data.get("discount")
    if not isinstance(discount, dict):
        return
    rid = discount.get("redemption_id")
    if not rid:
        return
    try:
        await db.release_discount_redemption(int(rid), int(user_id))
    except Exception:
        pass


async def release_discount_dict(discount: dict | None, user_id: int | None) -> None:
    if not discount or not user_id:
        return
    rid = discount.get("redemption_id")
    if rid:
        try:
            await db.release_discount_redemption(int(rid), int(user_id))
        except Exception:
            pass

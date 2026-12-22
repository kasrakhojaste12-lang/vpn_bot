# -*- coding: utf-8 -*-
"""
منطق مشترک کسب‌وکار (Business logic)
این توابع هم توسط هندلرهای ربات و هم توسط Mini App (API) استفاده می‌شوند،
تا قوانین مالی فقط در یک جا تعریف شده باشند.

همه تغییرات وضعیت تراکنش با claim_transaction (شرطی/atomic) انجام می‌شود
تا یک تراکنش دوبار تایید، دوبار تحویل یا دوبار کسر نشود.
"""
import html
import logging
import time

from aiogram import Bot

import database as db
import menu_service
import config
from config import ADMIN_IDS, format_toman
import auto_approval
import instant_delivery

logger = logging.getLogger(__name__)


class ServiceError(Exception):
    """خطای قابل نمایش به کاربر"""


class RefundError(ServiceError):
    """خطای بازگشت وجه به کیف پول (با کد خطا برای نگاشت در API/هندلرها)"""

    def __init__(self, message: str, code: str | None = None):
        super().__init__(message)
        self.code = code


class InsufficientBalance(ServiceError):
    def __init__(self, balance: int):
        super().__init__("موجودی کیف پول کافی نیست.")
        self.balance = balance


class DiscountError(ServiceError):
    """خطای اعتبارسنجی/اعتبار کد تخفیف هنگام نهایی‌سازی خرید."""

    def __init__(self, error_code: str):
        super().__init__(error_code)
        self.error_code = error_code


# ===================== خرید و تمدید =====================

async def buy_plan_detailed(bot: Bot, telegram_id: int, plan_key: str,
                           username: str | None = None,
                           discount: dict | None = None,
                           idempotency_key: str | None = None) -> dict:
    """خرید پلن از کیف پول و برگرداندن جزئیات کامل نتیجه.

    مبلغ در این مرحله از کیف پول کسر نمی‌شود؛ به‌صورت اتمیک «رزرو (هولد)» می‌شود
    تا موجودی قابل‌استفاده کاهش یافته و از خرج دوباره جلوگیری شود. کسر واقعی
    فقط پس از ساخت/تحویل موفق کانفیگ (finalize_order_payment) انجام می‌شود و در
    صورت خطا هولد آزاد می‌گردد.

    اگر idempotency_key تکراری برای همین کاربر بیاید (double-tap/درخواست تکراری)،
    همان سفارش قبلی برگردانده می‌شود و سفارش/سرویس دوم ساخته نمی‌شود.
    """
    plan = await db.get_plan(plan_key)
    if not plan:
        raise ServiceError("پلن یافت نشد.")

    original_price = int(plan["price"])
    final_price = original_price
    discount_code = None
    discount_amount = 0
    discount_percent = 0

    if discount:
        redemption_id = int(discount.get("redemption_id") or 0)
        if not redemption_id:
            raise DiscountError("invalid_redemption")
        import time as _time
        result = await db.complete_discounted_purchase(
            telegram_id, plan_key, original_price, redemption_id, int(_time.time()),
            idempotency_key=idempotency_key,
        )
        if not result.get("ok"):
            err = result.get("error") or "invalid_redemption"
            if err == "insufficient_balance":
                raise InsufficientBalance(int(result.get("available", result.get("balance")) or 0))
            raise DiscountError(err)
        tx_id = int(result["tx_id"])
        final_price = int(result["amount"])
        original_price = int(result["original_amount"])
        discount_amount = int(result["discount_amount"])
        discount_code = result.get("discount_code")
        discount_percent = int(result.get("discount_percent") or 0)
    else:
        result = await db.create_purchase_order_with_hold(
            telegram_id, plan_key, original_price, original_amount=original_price,
            idempotency_key=idempotency_key,
        )
        if not result.get("ok"):
            err = result.get("error")
            if err == "insufficient_balance":
                raise InsufficientBalance(int(result.get("available", result.get("balance")) or 0))
            if err == "user_not_found":
                raise ServiceError("کاربر یافت نشد. لطفاً /start را بزنید.")
            raise ServiceError("ثبت سفارش ناموفق بود.")
        tx_id = int(result["tx_id"])

    if result.get("duplicate"):
        tx = await db.get_transaction(tx_id)
        return {
            "tx_id": tx_id,
            "duplicate": True,
            "instant": bool(tx and str(tx.get("approval_mode") or "") == instant_delivery.APPROVAL_MODE),
            "status": tx.get("status") if tx else None,
            "result": None,
            "amount": int((tx or {}).get("amount") or result.get("amount") or 0),
        }

    outcome = await handle_new_purchase(bot, tx_id)
    tx = await db.get_transaction(tx_id)
    return {
        "tx_id": tx_id,
        "duplicate": False,
        "instant": bool(tx and str(tx.get("approval_mode") or "") == instant_delivery.APPROVAL_MODE),
        "status": tx.get("status") if tx else None,
        "result": outcome.get("result") if isinstance(outcome, dict) else None,
        "outcome": outcome,
        "amount": int((tx or {}).get("amount") or result.get("amount") or final_price or 0),
        "original_amount": original_price,
        "discount_amount": discount_amount,
        "discount_code": discount_code,
        "discount_percent": discount_percent,
    }


async def buy_plan(bot: Bot, telegram_id: int, plan_key: str, username: str | None = None,
                   discount: dict | None = None,
                   idempotency_key: str | None = None) -> int:
    """خرید پلن از کیف پول؛ شناسه تراکنش را برمی‌گرداند (wrapper buy_plan_detailed)."""
    info = await buy_plan_detailed(
        bot, telegram_id, plan_key, username,
        discount=discount, idempotency_key=idempotency_key,
    )
    return int(info["tx_id"])


def _price_line_for_transaction(tx: dict) -> str:
    amount = int(tx.get("amount") or 0)
    original = int(tx.get("original_amount") or amount)
    discount_code = tx.get("discount_code")
    discount_amount = int(tx.get("discount_amount") or 0)
    price_line = f"💵 مبلغ: {format_toman(amount)}"
    if discount_amount > 0 or discount_code:
        percent = 0
        if original > 0 and discount_amount > 0:
            percent = int(round(discount_amount * 100 / original))
        price_line += (
            f"\n🏷 کد تخفیف: {html.escape(str(discount_code or '-'))} ({percent}٪)"
            f"\n💵 قیمت اصلی: {format_toman(original)}"
            f"\n🎁 مبلغ تخفیف: {format_toman(discount_amount)}"
        )
    return price_line


async def build_new_purchase_admin_text(tx: dict, plan: dict | None = None,
                                        user: dict | None = None) -> str:
    """متن قابل ویرایش اعلان «خرید جدید» برای ادمین‌ها."""
    if plan is None:
        plan = await db.get_plan(tx["plan_key"]) if tx.get("plan_key") else None
    if user is None:
        user = await db.get_user(int(tx["user_id"])) or {}
    username = f"@{user.get('username')}" if user.get("username") else "ندارد"
    return await menu_service.text(
        "admin_new_purchase_text",
        user_id=str(tx["user_id"]),
        username=html.escape(username),
        plan_title=html.escape(str((plan or {}).get("title") or tx.get("plan_key") or "")),
        price_line=_price_line_for_transaction(tx),
        tx_id=str(tx["id"]),
    )


async def handle_new_purchase(bot, tx_id: int) -> dict:
    """پردازش سفارش خرید جدید.

    ترتیب:
      1) ارسال فوری از کیف پول (در صورت روشن بودن و واجد شرایط بودن) — جدا از
         حالت تایید خودکار و با نشانه instant/wallet.
      2) حالت تایید خودکار (در صورت فعال بودن/واجد شرایط).
      3) اعلان ادمین با ۳ دکمه (تایید/ارسال دستی/بازگشت وجه).
    """
    tx = await db.get_transaction(int(tx_id))
    if not tx or tx["type"] != "purchase":
        return {"handled": False, "reason": "not_found"}
    if tx.get("approval_mode") or tx.get("status") != "awaiting_delivery":
        return {"handled": False, "reason": "already_processed"}

    # ۱) مسیر ارسال فوری کانفیگ برای خرید از کیف پول
    try:
        instant_outcome = await instant_delivery.try_instant_delivery(bot, int(tx_id))
    except Exception:
        logger.exception("خطا در مسیر ارسال فوری سفارش #%s", tx_id)
        instant_outcome = {"handled": False, "reason": "error"}
    if instant_outcome.get("handled"):
        return instant_outcome

    # ۲) حالت تایید خودکار (رفتار قبلی؛ دست‌نخورده)
    try:
        outcome = await auto_approval.try_auto_approve(bot, int(tx_id))
    except Exception:
        logger.exception("خطا در مسیر تایید خودکار سفارش #%s", tx_id)
        outcome = {"handled": False, "reason": "error"}
    if outcome.get("handled"):
        return outcome
    fresh = await db.get_transaction(int(tx_id))
    if not fresh or fresh["status"] not in ("awaiting_delivery", "pending"):
        return outcome
    if fresh.get("approval_mode"):
        return outcome
    text = await build_new_purchase_admin_text(fresh)
    from keyboards.admin_kb import get_send_config_kb
    refund_label = await menu_service.get_template("btn_refund_action")
    await _notify_admins(
        bot, text, reply_markup=get_send_config_kb(int(tx_id), refund_label=refund_label),
        tx_id=int(tx_id), kind="new_purchase",
    )
    return outcome


async def renew_plan_detailed(bot: Bot, telegram_id: int, old_tx_id: int,
                              username: str | None = None,
                              idempotency_key: str | None = None) -> dict:
    """تمدید یک سرویس تحویل‌شده (جزئیات کامل). فقط صاحب همان سرویس مجاز است."""
    old_tx = await db.get_transaction(old_tx_id)
    if (
        not old_tx
        or old_tx["user_id"] != telegram_id
        or old_tx["type"] != "purchase"
        or old_tx["status"] not in ("delivered", "provisioned")
        or not old_tx.get("plan_key")
    ):
        raise ServiceError("سرویس یافت نشد.")
    return await buy_plan_detailed(
        bot, telegram_id, old_tx["plan_key"], username,
        idempotency_key=idempotency_key,
    )


async def renew_plan(bot: Bot, telegram_id: int, old_tx_id: int, username: str | None = None,
                     idempotency_key: str | None = None) -> int:
    """
    تمدید یک سرویس تحویل‌شده. فقط صاحب همان سرویس می‌تواند تمدید کند.
    """
    info = await renew_plan_detailed(
        bot, telegram_id, old_tx_id, username, idempotency_key=idempotency_key,
    )
    return int(info["tx_id"])


async def deliver_config(bot: Bot, tx_id: int, config_text: str) -> None:
    """
    ارسال کانفیگ به کاربر برای یک خرید.
    ابتدا وضعیت را claim می‌کنیم تا دو ادمین همزمان دو بار ارسال نکنند.
    """
    if not config_text or not config_text.strip():
        raise ServiceError("متن کانفیگ خالی است.")

    tx = await db.get_transaction(tx_id)
    if not tx or tx["type"] != "purchase":
        raise ServiceError("تراکنش یافت نشد.")

    claimed = await db.claim_transaction(tx_id, "purchase", "awaiting_delivery", "delivered")
    if not claimed:
        raise ServiceError("این سفارش قبلاً تحویل داده شده یا در وضعیت نامعتبر است.")

    try:
        await bot.send_message(
            tx["user_id"],
            f"🎉 کانفیگ سرویس شما آماده است:\n\n{config_text}"
        )
    except Exception as e:
        # ارسال ناموفق: وضعیت را برگردان تا ادمین دوباره بتواند تلاش کند؛ هولد فعال می‌ماند
        await db.claim_transaction(tx_id, "purchase", "delivered", "awaiting_delivery")
        raise ServiceError(f"خطا در ارسال کانفیگ به کاربر: {e}")

    # تحویل موفق → کسر نهایی مبلغ از هولد (idempotent؛ برای سفارش‌های قدیمی دوباره کسر نمی‌شود)
    finalized = await db.finalize_order_payment(tx_id, expected_status="delivered", new_status="delivered")
    if not finalized.get("ok"):
        await db.claim_transaction(tx_id, "purchase", "delivered", "awaiting_delivery")
        raise ServiceError("خطا در نهایی‌سازی پرداخت سفارش.")
    try:
        await db.add_order_history(tx_id, "delivered", "admin", detail="manual_delivery")
    except Exception:
        logger.debug("ثبت تاریخچه تحویل دستی سفارش #%s ناموفق بود", tx_id)


async def deliver_referral_config(bot: Bot, target_user_id: int, config_text: str) -> None:
    """ارسال جایزه دعوت (کانفیگ رایگان) به کاربر"""
    if not config_text or not config_text.strip():
        raise ServiceError("متن کانفیگ خالی است.")
    try:
        await bot.send_message(
            target_user_id,
            f"🎁 تبریک! جایزه دعوت دوستان شما آماده است:\n\n{config_text}"
        )
    except Exception as e:
        raise ServiceError(f"خطا در ارسال: {e}")


# ===================== شارژ کیف پول =====================

async def build_buy_now_markup(label_key: str = "btn_charge_approved_buy"):
    """کیبورد یک‌دکمه‌ای برای باز کردن مستقیم جریان خرید (تایید شارژ/بازگشت وجه)."""
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
    from callback_data import DynamicMenuCallback

    label = await menu_service.get_template(label_key)
    callback_data = "menu_buy"
    try:
        item = await db.get_menu_item_by_legacy_key("menu_buy")
        if item and item.get("is_active"):
            action_type = item.get("action_type")
            if action_type in ("submenu", "text", "plan_list", "goto"):
                callback_data = DynamicMenuCallback(id=int(item["id"])).pack()
            elif action_type == "builtin" and item.get("action_key"):
                callback_data = str(item["action_key"])
    except Exception:
        logger.debug("buy menu item lookup failed", exc_info=True)
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text=label, callback_data=callback_data)]]
    )


async def _approved_buy_markup():
    return await build_buy_now_markup("btn_charge_approved_buy")


async def approve_charge(bot: Bot, tx_id: int, amount: int) -> int:
    """
    تایید یک فیش شارژ با مبلغ مشخص. برمی‌گرداند موجودی جدید کاربر.
    فقط یک بار روی تراکنش «pending» اثر می‌کند.
    پس از تایید، پیام قابل ویرایش charge_approved_text با مبلغ و موجودی جدید و
    دکمه «خرید» برای کاربر ارسال می‌شود؛ خطای ارسال (مثلاً بلاک بودن کاربر) فقط لاگ می‌شود.
    """
    if amount <= 0:
        raise ServiceError("مبلغ باید بزرگ‌تر از صفر باشد.")

    tx = await db.get_transaction(tx_id)
    if not tx or tx["type"] != "charge":
        raise ServiceError("تراکنش یافت نشد.")

    result = await db.approve_charge_transaction(tx_id, amount)
    if not result.get("ok"):
        if result.get("error") == "already_processed":
            raise ServiceError("این تراکنش قبلاً پردازش شده است.")
        if result.get("error") == "not_found":
            raise ServiceError("تراکنش یافت نشد.")
        raise ServiceError("تایید شارژ ناموفق بود.")
    new_balance = int(result["balance"])
    # اطلاعات لازم برای پیام تایید (مبلغ و موجودی جدید) در دسترس هندلرهاست
    tx = await db.get_transaction(tx_id)
    try:
        user = await db.get_user(int(tx["user_id"]))
        first_name = menu_service.safe_first_name((user or {}).get("first_name") or "")
        text = await menu_service.text(
            "charge_approved_text",
            amount=format_toman(amount),
            new_balance=format_toman(new_balance),
            tx_id=str(tx_id),
            first_name=first_name,
        )
        markup = await _approved_buy_markup()
        await bot.send_message(int(tx["user_id"]), text, reply_markup=markup)
    except Exception as exc:
        logger.warning(
            "ارسال پیام تایید شارژ به کاربر %s ناموفق بود: %s",
            tx.get("user_id"), type(exc).__name__,
        )
    return new_balance


async def reject_charge(bot: Bot, tx_id: int, reason: str | None = None) -> None:
    """رد فیش شارژ همراه با دلیل اختیاری و پیام قابل ویرایش به کاربر (خطای ارسال نادیده)."""
    tx = await db.get_transaction(tx_id)
    if not tx or tx["type"] != "charge":
        raise ServiceError("تراکنش یافت نشد.")

    result = await db.reject_charge_transaction(tx_id, reason=reason)
    if not result.get("ok"):
        if result.get("error") == "already_processed":
            raise ServiceError("این تراکنش قبلاً پردازش شده است.")
        if result.get("error") == "not_found":
            raise ServiceError("تراکنش یافت نشد.")
        raise ServiceError("رد تراکنش ناموفق بود.")

    clean_reason = str(result.get("reject_reason") or "").strip()
    try:
        user = await db.get_user(int(result["user_id"]))
        first_name = menu_service.safe_first_name((user or {}).get("first_name") or "")
        if clean_reason:
            escaped_reason = html.escape(clean_reason)
            reason_value = escaped_reason
            reason_text = f"📝 دلیل رد: {escaped_reason}\n\n"
        else:
            reason_value = "ذکر نشده"
            reason_text = ""
        text = await menu_service.text(
            "charge_rejected_text",
            reason=reason_value,
            reason_text=reason_text,
            tx_id=str(tx_id),
            first_name=first_name,
        )
        await bot.send_message(int(result["user_id"]), text)
    except Exception as exc:
        logger.warning(
            "ارسال پیام رد شارژ به کاربر %s ناموفق بود: %s",
            result.get("user_id"), type(exc).__name__,
        )


async def create_charge_request(bot: Bot, telegram_id: int, photo_bytes: bytes,
                                username: str | None = None) -> int:
    """
    ثبت درخواست شارژ با عکس فیش (از Mini App). فیش برای ادمین‌ها ارسال می‌شود.
    برمی‌گرداند شناسه تراکنش.
    """
    from aiogram.types import BufferedInputFile
    from keyboards.admin_kb import get_charge_decision_kb

    tx_id = await db.create_transaction(
        user_id=telegram_id, amount=0, tx_type="charge", status="pending",
    )
    uname = f"@{username}" if username else "ندارد"
    caption = (
        f"🧾 فیش واریزی جدید (Mini App)!\n\n"
        f"👤 کاربر: <code>{telegram_id}</code> ({uname})\n"
        f"🔢 شناسه تراکنش: {tx_id}\n\n"
        f"لطفاً بررسی و تایید یا رد کنید."
    )
    file_id = None
    for admin_id in ADMIN_IDS:
        try:
            msg = await bot.send_photo(
                admin_id,
                photo=BufferedInputFile(photo_bytes, filename="receipt.jpg"),
                caption=caption,
                reply_markup=get_charge_decision_kb(tx_id),
            )
            if file_id is None and msg.photo:
                file_id = msg.photo[-1].file_id
        except Exception:
            pass
    if file_id:
        await db.set_receipt_photo(tx_id, file_id)
    return tx_id


_REFUND_ERROR_MESSAGES = {
    "not_found": "سفارش خرید یافت نشد.",
    "already_delivered": "این سفارش تحویل داده شده و امکان بازگشت وجه وجود ندارد.",
    "already_refunded": "این سفارش قبلاً لغو و مبلغ آن بازگردانده شده است.",
    "in_progress": "این سفارش در حال پردازش است و فعلاً قابل بازگشت وجه نیست.",
    "user_not_found": "کاربر صاحب سفارش یافت نشد.",
}


async def refund_order_to_wallet(bot: Bot | None, tx_id: int,
                                 admin_username: str | None = None,
                                 reason: str | None = None) -> dict:
    """«عدم ارسال و بازگشت وجه به کیف پول» برای یک سفارش تحویل‌نشده.

    - تغییر مالی/وضعیت در db.refund_order_to_wallet به‌صورت اتمیک و دقیقاً یک بار است.
    - در صورت ساخته‌شدن کاربر پنلِ مخصوص همین سفارش (action=create)، آن کاربر در پنل
      غیرفعال (disabled) می‌شود؛ سرویس‌های قبلی که فقط تمدید شده‌اند دست‌کاری نمی‌شوند.
    - پیام قابل ویرایش به کاربر (مبلغ، موجودی جدید، دلیل اختیاری، دکمه خرید مجدد) ارسال
      و پیام‌های اعلان ثبت‌شده ادمین‌ها ویرایش/بدون دکمه می‌شوند.
    """
    clean_reason = str(reason).strip()[:300] if reason is not None and str(reason).strip() else None
    result = await db.refund_order_to_wallet(
        int(tx_id), admin_username=admin_username, reason=clean_reason
    )
    if not result.get("ok"):
        err = result.get("error") or "refund_failed"
        raise RefundError(
            _REFUND_ERROR_MESSAGES.get(err, "بازگشت وجه سفارش ناموفق بود."), err
        )

    tx_id = int(result["transaction_id"])
    uid = int(result["user_id"])
    amount = int(result.get("amount") or 0)
    new_balance = int(result.get("balance") or 0)

    # ---------- پاک‌سازی کاربر پنل (فقط کاربر اختصاصی همین سفارش) ----------
    cleanup = "skipped"
    record = None
    try:
        import provisioning
        record = await db.get_service_by_transaction(tx_id)
        if (record
                and str(record.get("action") or "create") == "create"
                and record.get("panel_username")
                and str(record.get("panel_username")) == provisioning.build_panel_username(uid, tx_id)
                and (int(record.get("applied") or 0) == 1
                     or str(record.get("status") or "") in ("failed", "provisioned"))):
            try:
                client = await provisioning.get_client()
                try:
                    await client.set_disabled(str(record["panel_username"]), True)
                    cleanup = "disabled"
                except Exception as exc:
                    try:
                        from pasarguard import PasarGuardNotFound
                        if isinstance(exc, PasarGuardNotFound):
                            cleanup = "not_found"
                        else:
                            cleanup = "panel_error"
                    except Exception:
                        cleanup = "panel_error"
            except Exception:
                cleanup = "panel_error"
    except Exception:
        cleanup = "error"
    if cleanup != "skipped":
        try:
            await db.add_order_history(
                tx_id, "panel_cleanup", "system",
                detail=f"panel_username={record.get('panel_username') if isinstance(record, dict) else ''} result={cleanup}",
            )
        except Exception:
            logger.debug("ثبت تاریخچه پاک‌سازی پنل سفارش #%s ناموفق بود", tx_id)

    # ---------- متن نهایی اعلان ادمین ----------
    admin_name = admin_username or "سیستم"
    final_admin_text = await menu_service.text(
        "admin_refund_done_text",
        tx_id=str(tx_id),
        admin=html.escape(str(admin_name)),
        user_id=str(uid),
        amount=html.escape(config.format_toman(amount)),
        new_balance=html.escape(config.format_toman(new_balance)),
        reason=html.escape(clean_reason) if clean_reason else "ذکر نشده",
    )
    result["admin_text"] = final_admin_text
    result["reason"] = clean_reason
    result["panel_cleanup"] = cleanup

    # ---------- ویرایش پیام‌های ذخیره‌شده ادمین‌ها (در صورت وجود) ----------
    if bot is not None:
        try:
            import provisioning
            await provisioning.edit_admin_order_messages(bot, tx_id, final_admin_text, reply_markup=None)
        except Exception:
            logger.debug("ویرایش پیام‌های ادمین سفارش #%s ناموفق بود", tx_id)

    # ---------- پیام کاربر ----------
    notified = False
    if bot is not None:
        try:
            user = await db.get_user(uid) or {}
            first_name = menu_service.safe_first_name(user.get("first_name") or "")
            escaped_reason = html.escape(clean_reason) if clean_reason else ""
            reason_text = f"📝 دلیل: {escaped_reason}\n\n" if clean_reason else ""
            user_text = await menu_service.text(
                "purchase_refunded_text",
                first_name=first_name,
                amount=html.escape(config.format_toman(amount)),
                new_balance=html.escape(config.format_toman(new_balance)),
                tx_id=str(tx_id),
                reason=(escaped_reason or "ذکر نشده"),
                reason_text=reason_text,
            )
            markup = await build_buy_now_markup("btn_refund_buy_again")
            await bot.send_message(uid, user_text, reply_markup=markup)
            notified = True
        except Exception as exc:
            logger.warning(
                "ارسال پیام بازگشت وجه سفارش #%s به کاربر %s ناموفق بود: %s",
                tx_id, uid, type(exc).__name__,
            )
            if "blocked" in str(exc).lower() or "deactivated" in str(exc).lower():
                try:
                    await db.mark_bot_blocked(uid, "blocked_refund_notify")
                except Exception:
                    pass
    result["customer_notified"] = notified
    return result


# ===================== helpers =====================

async def _notify_admins(bot: Bot, text: str, reply_markup=None, *,
                         tx_id: int | None = None, kind: str = "new_purchase") -> None:
    if bot is None:
        return
    for admin_id in (getattr(config, "ADMIN_IDS", None) or ADMIN_IDS):
        try:
            sent = await bot.send_message(admin_id, text, reply_markup=reply_markup)
            if tx_id is not None and sent is not None:
                message_id = getattr(sent, "message_id", None)
                if message_id:
                    try:
                        await db.record_admin_order_message(int(tx_id), int(admin_id),
                                                            int(message_id), kind)
                    except Exception:
                        logger.debug("ثبت شناسه پیام ادمین سفارش #%s ناموفق بود", tx_id)
        except Exception:
            pass

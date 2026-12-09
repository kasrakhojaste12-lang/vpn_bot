# -*- coding: utf-8 -*-
"""
منطق مشترک کسب‌وکار (Business logic)
این توابع هم توسط هندلرهای ربات و هم توسط Mini App (API) استفاده می‌شوند،
تا قوانین مالی فقط در یک جا تعریف شده باشند.

همه تغییرات وضعیت تراکنش با claim_transaction (شرطی/atomic) انجام می‌شود
تا یک تراکنش دوبار تایید، دوبار تحویل یا دوبار کسر نشود.
"""
from aiogram import Bot

import database as db
from config import ADMIN_IDS, PLANS, format_toman


class ServiceError(Exception):
    """خطای قابل نمایش به کاربر"""


class InsufficientBalance(ServiceError):
    def __init__(self, balance: int):
        super().__init__("موجودی کیف پول کافی نیست.")
        self.balance = balance


# ===================== خرید و تمدید =====================

async def buy_plan(bot: Bot, telegram_id: int, plan_key: str, username: str | None = None) -> int:
    """
    خرید یک پلن از کیف پول. برمی‌گرداند شناسه تراکنش.
    کسر موجودی atomic است: یا کاملاً کسر می‌شود یا هیچ.
    """
    plan = PLANS.get(plan_key)
    if not plan:
        raise ServiceError("پلن یافت نشد.")

    if not await db.debit_wallet(telegram_id, plan["price"]):
        user = await db.get_user(telegram_id)
        raise InsufficientBalance(user["wallet_balance"] if user else 0)

    tx_id = await db.create_transaction(
        user_id=telegram_id,
        amount=plan["price"],
        tx_type="purchase",
        status="awaiting_delivery",
        plan_key=plan_key,
    )

    uname = f"@{username}" if username else "ندارد"
    admin_text = (
        f"🛒 خرید جدید ثبت شد!\n\n"
        f"👤 کاربر: <code>{telegram_id}</code> ({uname})\n"
        f"📦 پلن: {plan['title']}\n"
        f"💵 مبلغ: {format_toman(plan['price'])}\n"
        f"🔢 شناسه تراکنش: {tx_id}\n\n"
        f"لطفاً کانفیگ مربوطه را ارسال کنید."
    )
    # import داخل تابع برای جلوگیری از چرخه import با keyboards
    from keyboards.admin_kb import get_send_config_kb
    await _notify_admins(bot, admin_text, reply_markup=get_send_config_kb(tx_id))
    return tx_id


async def renew_plan(bot: Bot, telegram_id: int, old_tx_id: int, username: str | None = None) -> int:
    """
    تمدید یک سرویس تحویل‌شده. فقط صاحب همان سرویس می‌تواند تمدید کند.
    """
    old_tx = await db.get_transaction(old_tx_id)
    if (
        not old_tx
        or old_tx["user_id"] != telegram_id
        or old_tx["type"] != "purchase"
        or old_tx["status"] != "delivered"
        or not old_tx.get("plan_key")
    ):
        raise ServiceError("سرویس یافت نشد.")
    return await buy_plan(bot, telegram_id, old_tx["plan_key"], username)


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
        # ارسال ناموفق: وضعیت را برگردان تا ادمین دوباره بتواند تلاش کند
        await db.claim_transaction(tx_id, "purchase", "delivered", "awaiting_delivery")
        raise ServiceError(f"خطا در ارسال کانفیگ به کاربر: {e}")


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

async def approve_charge(bot: Bot, tx_id: int, amount: int) -> int:
    """
    تایید یک فیش شارژ با مبلغ مشخص. برمی‌گرداند موجودی جدید کاربر.
    فقط یک بار روی تراکنش «pending» اثر می‌کند.
    """
    if amount <= 0:
        raise ServiceError("مبلغ باید بزرگ‌تر از صفر باشد.")

    tx = await db.get_transaction(tx_id)
    if not tx or tx["type"] != "charge":
        raise ServiceError("تراکنش یافت نشد.")

    claimed = await db.claim_transaction(tx_id, "charge", "pending", "approved", amount=amount)
    if not claimed:
        raise ServiceError("این تراکنش قبلاً پردازش شده است.")

    new_balance = await db.update_balance(tx["user_id"], amount)
    try:
        await bot.send_message(
            tx["user_id"],
            f"✅ کیف پول شما به مبلغ {format_toman(amount)} شارژ شد.\n"
            f"💰 موجودی جدید: {format_toman(new_balance)}"
        )
    except Exception:
        pass
    return new_balance


async def reject_charge(bot: Bot, tx_id: int) -> None:
    tx = await db.get_transaction(tx_id)
    if not tx or tx["type"] != "charge":
        raise ServiceError("تراکنش یافت نشد.")

    claimed = await db.claim_transaction(tx_id, "charge", "pending", "rejected")
    if not claimed:
        raise ServiceError("این تراکنش قبلاً پردازش شده است.")

    try:
        await bot.send_message(
            tx["user_id"],
            "❌ متاسفانه فیش واریزی شما رد شد. در صورت اشتباه، با پشتیبانی در ارتباط باشید."
        )
    except Exception:
        pass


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


# ===================== helpers =====================

async def _notify_admins(bot: Bot, text: str, reply_markup=None) -> None:
    for admin_id in ADMIN_IDS:
        try:
            await bot.send_message(admin_id, text, reply_markup=reply_markup)
        except Exception:
            pass

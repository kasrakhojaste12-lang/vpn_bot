# -*- coding: utf-8 -*-
"""
هندلرهای کیف پول:
- نمایش موجودی
- شروع فرآیند شارژ (ارسال اطلاعات کارت + دریافت عکس فیش)
- فوروارد فیش به ادمین با دکمه تایید/رد
- FSM ادمین برای وارد کردن مبلغ فیش و به‌روزرسانی موجودی کاربر
"""
from aiogram import Router, F, Bot
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

import database as db
from config import ADMIN_IDS, CARD_NUMBER, CARD_HOLDER_NAME, format_toman
from callback_data import ChargeDecisionCallback
from keyboards.main_menu import get_back_to_menu_kb
from keyboards.admin_kb import get_charge_decision_kb
from states import WalletStates, AdminApproveStates

router = Router(name="wallet_handlers")


# ===================== نمایش کیف پول =====================

@router.callback_query(F.data == "menu_wallet")
async def cb_wallet_menu(callback: CallbackQuery):
    user = await db.get_user(callback.from_user.id)
    balance = user["wallet_balance"] if user else 0

    builder = InlineKeyboardBuilder()
    builder.button(text="💳 شارژ کیف پول", callback_data="start_charge")
    builder.button(text="🔙 بازگشت", callback_data="back_to_main")
    builder.adjust(1)

    text = f"💰 موجودی فعلی کیف پول شما:\n\n{format_toman(balance)}"
    await callback.message.edit_text(text, reply_markup=builder.as_markup())
    await callback.answer()


# ===================== شروع فرآیند شارژ =====================

@router.callback_query(F.data == "start_charge")
async def cb_start_charge(callback: CallbackQuery, state: FSMContext):
    text = (
        "💳 اطلاعات کارت جهت واریز:\n\n"
        f"شماره کارت: <code>{CARD_NUMBER}</code>\n"
        f"به نام: {CARD_HOLDER_NAME}\n\n"
        "پس از واریز مبلغ دلخواه، لطفاً عکس فیش/رسید واریزی را همین‌جا ارسال کنید. 📸"
    )
    await callback.message.edit_text(text, reply_markup=get_back_to_menu_kb())
    await state.set_state(WalletStates.waiting_receipt)
    await callback.answer()


@router.message(WalletStates.waiting_receipt, F.photo)
async def process_receipt_photo(message: Message, state: FSMContext, bot: Bot):
    telegram_id = message.from_user.id
    photo_id = message.photo[-1].file_id

    # ساخت تراکنش شارژ با وضعیت pending (مبلغ هنوز توسط ادمین مشخص نشده -> 0)
    tx_id = await db.create_transaction(
        user_id=telegram_id,
        amount=0,
        tx_type="charge",
        status="pending",
        receipt_photo_id=photo_id,
    )

    await message.answer("✅ فیش شما دریافت شد و برای بررسی به پشتیبانی ارسال گردید.\nلطفاً منتظر تایید بمانید.")
    await state.clear()

    username = f"@{message.from_user.username}" if message.from_user.username else "ندارد"
    caption = (
        f"🧾 فیش واریزی جدید دریافت شد!\n\n"
        f"👤 کاربر: <code>{telegram_id}</code> ({username})\n"
        f"🔢 شناسه تراکنش: {tx_id}\n\n"
        f"لطفاً بررسی و تایید یا رد کنید."
    )
    for admin_id in ADMIN_IDS:
        try:
            await bot.send_photo(
                admin_id, photo=photo_id, caption=caption,
                reply_markup=get_charge_decision_kb(tx_id),
            )
        except Exception:
            pass


@router.message(WalletStates.waiting_receipt)
async def process_receipt_invalid(message: Message):
    """اگر کاربر به‌جای عکس، متن ارسال کند"""
    await message.answer("لطفاً فقط عکس فیش واریزی را ارسال کنید. 📸")


# ===================== تصمیم ادمین روی فیش (تایید/رد) =====================

@router.callback_query(ChargeDecisionCallback.filter(F.action == "reject"))
async def cb_reject_charge(callback: CallbackQuery, callback_data: ChargeDecisionCallback, bot: Bot):
    tx = await db.get_transaction(callback_data.tx_id)
    if not tx:
        await callback.answer("تراکنش یافت نشد.", show_alert=True)
        return

    await db.update_transaction_status(callback_data.tx_id, "rejected")

    try:
        await bot.send_message(tx["user_id"], "❌ متاسفانه فیش واریزی شما رد شد. در صورت اشتباه، با پشتیبانی در ارتباط باشید.")
    except Exception:
        pass

    await callback.message.edit_caption(caption=callback.message.caption + "\n\n❌ این فیش رد شد.")
    await callback.answer("رد شد.")


@router.callback_query(ChargeDecisionCallback.filter(F.action == "approve"))
async def cb_approve_charge_start(callback: CallbackQuery, callback_data: ChargeDecisionCallback, state: FSMContext):
    tx = await db.get_transaction(callback_data.tx_id)
    if not tx:
        await callback.answer("تراکنش یافت نشد.", show_alert=True)
        return
    if tx["status"] != "pending":
        await callback.answer("این تراکنش قبلاً پردازش شده است.", show_alert=True)
        return

    await state.update_data(tx_id=callback_data.tx_id)
    await state.set_state(AdminApproveStates.waiting_amount)
    await callback.message.answer(f"💵 لطفاً مبلغ فیش (تومان) برای تراکنش شماره {callback_data.tx_id} را وارد کنید:")
    await callback.answer()


@router.message(AdminApproveStates.waiting_amount, F.text.regexp(r"^\d+$"))
async def process_approve_amount(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    tx_id = data.get("tx_id")
    amount = int(message.text)

    tx = await db.get_transaction(tx_id)
    if not tx:
        await message.answer("❌ تراکنش یافت نشد.")
        await state.clear()
        return

    # به‌روزرسانی وضعیت تراکنش و افزایش موجودی کاربر
    await db.update_transaction_status(tx_id, "approved", amount=amount)
    new_balance = await db.update_balance(tx["user_id"], amount)

    await message.answer(f"✅ مبلغ {format_toman(amount)} به کیف پول کاربر اضافه شد.")

    try:
        await bot.send_message(
            tx["user_id"],
            f"✅ کیف پول شما به مبلغ {format_toman(amount)} شارژ شد.\n"
            f"💰 موجودی جدید: {format_toman(new_balance)}"
        )
    except Exception:
        pass

    await state.clear()


@router.message(AdminApproveStates.waiting_amount)
async def process_approve_amount_invalid(message: Message):
    await message.answer("لطفاً فقط عدد (مبلغ به تومان) ارسال کنید.")

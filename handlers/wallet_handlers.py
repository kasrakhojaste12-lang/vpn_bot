# -*- coding: utf-8 -*-
"""
هندلرهای کیف پول:
- نمایش موجودی
- شروع فرآیند شارژ (ارسال اطلاعات کارت + دریافت عکس فیش)
- فوروارد فیش به ادمین با دکمه تایید/رد
- FSM ادمین برای وارد کردن مبلغ فیش و به‌روزرسانی موجودی کاربر
"""
import html

from aiogram import Router, F, Bot
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

import custom_volume
import database as db
import menu_service
from config import ADMIN_IDS, format_toman
from callback_data import ChargeDecisionCallback, PurchaseTopupCallback
from handlers.admin_input import bind_prompt, matches_prompt
from handlers.dynamic_handlers import _release_purchase_draft, render_legacy_menu_view
from keyboards.admin_kb import get_charge_decision_kb, get_charge_reject_reason_kb
from states import WalletStates, AdminApproveStates, AdminRejectStates
from filters import IsAdmin
import services

router = Router(name="wallet_handlers")


# ===================== نمایش کیف پول =====================

@router.callback_query(F.data == "menu_wallet")
async def cb_wallet_menu(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _release_purchase_draft(callback, state)
    # مسیر قدیمی (دکمه‌های پیام‌های قبلی)؛ نمای زیرمنوی داینامیک کیف پول از دیتابیس
    first_name = callback.from_user.first_name or ""
    text, markup = await render_legacy_menu_view("menu_wallet", first_name, callback.from_user.id, bot)
    await callback.message.edit_text(text, reply_markup=markup)
    await callback.answer()


# ===================== شروع فرآیند شارژ =====================

async def _begin_charge_flow(callback: CallbackQuery, state: FSMContext,
                             pending: dict | None = None) -> None:
    """شروع جریان موجود شارژ کیف پول؛ در صورت وجود خرید معلق، مبلغ پیشنهادی کمبود
    نمایش داده می‌شود و خرید معلق در دیتابیس حفظ می‌شود (پاک نمی‌شود)."""
    uid = callback.from_user.id if callback.from_user else None
    await _release_purchase_draft(callback, state)
    text = await menu_service.text("charge_info_text")
    if pending is None and uid is not None:
        pending = await db.get_pending_purchase(int(uid))
    if pending:
        if pending["plan_key"] == custom_volume.CUSTOM_PLAN_KEY:
            plan_title = html.escape(await custom_volume.pending_title(pending))
        else:
            plan = await db.get_plan(pending["plan_key"])
            plan_title = html.escape(str((plan or {}).get("title") or pending["plan_key"]))
        suggestion = await menu_service.text(
            "charge_pending_suggestion_text",
            suggested_amount=format_toman(int(pending.get("shortage_amount") or 0)),
            plan_title=plan_title,
        )
        text = f"{text}\n\n{suggestion}"
    await callback.message.edit_text(text, reply_markup=await menu_service.back_to_main_markup())
    await state.set_state(WalletStates.waiting_receipt)
    await callback.answer()


@router.callback_query(F.data == "start_charge")
async def cb_start_charge(callback: CallbackQuery, state: FSMContext):
    await _begin_charge_flow(callback, state)


@router.callback_query(PurchaseTopupCallback.filter())
async def cb_purchase_topup(callback: CallbackQuery, callback_data: PurchaseTopupCallback,
                            state: FSMContext):
    uid = int(callback.from_user.id)
    pending = await db.get_pending_purchase_by_id(int(callback_data.pending_id), uid)
    if not pending:
        await callback.answer(str(await menu_service.text("pending_purchase_expired_text")), show_alert=True)
        return
    await _begin_charge_flow(callback, state, pending=pending)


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

    await message.answer(await menu_service.text("charge_received_text"))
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
    await message.answer(await menu_service.text("charge_invalid_receipt_text"))


# ===================== تصمیم ادمین روی فیش (تایید/رد) =====================

@router.callback_query(ChargeDecisionCallback.filter(F.action == "reject"), IsAdmin())
async def cb_reject_charge(callback: CallbackQuery, callback_data: ChargeDecisionCallback,
                           state: FSMContext):
    tx = await db.get_transaction(callback_data.tx_id)
    if not tx or tx["type"] != "charge":
        await callback.answer("تراکنش یافت نشد.", show_alert=True)
        return
    if tx["status"] != "pending":
        await callback.answer("این تراکنش قبلاً پردازش شده است.", show_alert=True)
        return
    prompt = await menu_service.text("charge_reject_reason_prompt_text")
    skip_label = await menu_service.get_template("btn_charge_reject_skip")
    sent = await callback.message.answer(
        prompt,
        reply_markup=get_charge_reject_reason_kb(callback_data.tx_id, skip_label),
    )
    await bind_prompt(state, AdminRejectStates.waiting_reason, sent, tx_id=callback_data.tx_id)
    await callback.answer()


@router.callback_query(ChargeDecisionCallback.filter(F.action == "reject_skip"), IsAdmin())
async def cb_reject_charge_skip(callback: CallbackQuery, callback_data: ChargeDecisionCallback,
                                bot: Bot, state: FSMContext):
    if (await state.get_state() != AdminRejectStates.waiting_reason.state
            or (await state.get_data()).get("tx_id") != callback_data.tx_id):
        await callback.answer("درخواست رد فیش منقضی شده است.", show_alert=True)
        return
    try:
        await services.reject_charge(bot, callback_data.tx_id, reason=None)
    except services.ServiceError as e:
        await callback.answer(str(e), show_alert=True)
        return
    await state.clear()
    try:
        if getattr(callback.message, "caption", None):
            await callback.message.edit_caption(
                caption=(callback.message.caption or "") + "\n\n❌ این فیش رد شد."
            )
        elif callback.message is not None:
            await callback.message.edit_text("❌ این فیش بدون ذکر دلیل رد شد و به کاربر اطلاع داده شد.")
    except Exception:
        pass
    await callback.answer("رد شد.")


@router.message(AdminRejectStates.waiting_reason, F.text)
async def process_reject_charge_reason(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    if not await matches_prompt(message, data):
        return
    tx_id = data.get("tx_id")
    await state.clear()
    if not tx_id:
        await message.answer("❌ تراکنش مشخص نیست.")
        return
    raw = (message.text or "").strip()
    if raw in ("-", "skip", "بدون دلیل"):
        reason = None
    else:
        reason = raw[:300] or None
    try:
        await services.reject_charge(bot, int(tx_id), reason=reason)
    except services.ServiceError as e:
        await message.answer(f"❌ {e}")
        return
    if reason:
        await message.answer("✅ فیش رد شد و دلیل برای کاربر ارسال شد.")
    else:
        await message.answer("✅ فیش بدون ذکر دلیل رد شد و به کاربر اطلاع داده شد.")


@router.message(AdminRejectStates.waiting_reason)
async def process_reject_charge_reason_invalid(message: Message):
    await message.answer(await menu_service.text("charge_reject_reason_prompt_text"))


@router.callback_query(ChargeDecisionCallback.filter(F.action == "approve"), IsAdmin())
async def cb_approve_charge_start(callback: CallbackQuery, callback_data: ChargeDecisionCallback, state: FSMContext):
    tx = await db.get_transaction(callback_data.tx_id)
    if not tx:
        await callback.answer("تراکنش یافت نشد.", show_alert=True)
        return
    if tx["status"] != "pending":
        await callback.answer("این تراکنش قبلاً پردازش شده است.", show_alert=True)
        return

    sent = await callback.message.answer(f"💵 لطفاً مبلغ فیش (تومان) برای تراکنش شماره {callback_data.tx_id} را وارد کنید:")
    await bind_prompt(state, AdminApproveStates.waiting_amount, sent, tx_id=callback_data.tx_id)
    await callback.answer()


@router.message(AdminApproveStates.waiting_amount, F.text.regexp(r"^\d+$"))
async def process_approve_amount(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    if not await matches_prompt(message, data):
        return
    tx_id = data.get("tx_id")
    amount = int(message.text)

    try:
        await services.approve_charge(bot, tx_id, amount)
        await message.answer(f"✅ مبلغ {format_toman(amount)} به کیف پول کاربر اضافه شد.")
    except services.ServiceError as e:
        await message.answer(f"❌ {e}")

    await state.clear()


@router.message(AdminApproveStates.waiting_amount)
async def process_approve_amount_invalid(message: Message):
    await message.answer("لطفاً فقط عدد (مبلغ به تومان) ارسال کنید.")

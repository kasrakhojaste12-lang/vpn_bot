# -*- coding: utf-8 -*-
"""
هندلر تکمیل جریان جایزه دعوت:
وقتی ادمین روی دکمه «ارسال کانفیگ جایزه» بزند، از او متن کانفیگ خواسته می‌شود
و سپس مستقیماً برای کاربر برنده ارسال می‌گردد.
"""
from aiogram import Router, Bot
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

import database as db
from handlers.admin_input import bind_prompt, matches_prompt
from callback_data import ReferralSendConfigCallback
from states import ReferralConfigStates
from filters import IsAdmin
import services

router = Router(name="referral_handlers")


@router.callback_query(ReferralSendConfigCallback.filter(), IsAdmin())
async def cb_referral_send_config_start(callback: CallbackQuery, callback_data: ReferralSendConfigCallback, state: FSMContext):
    sent = await callback.message.answer(
        f"✍️ لطفاً متن کانفیگ جایزه را برای کاربر <code>{callback_data.user_id}</code> ارسال کنید:"
    )
    await bind_prompt(state, ReferralConfigStates.waiting_config_text, sent,
                      target_user_id=callback_data.user_id, invitee_id=callback_data.invitee_id)
    await callback.answer()


@router.message(ReferralConfigStates.waiting_config_text, IsAdmin())
async def process_referral_config_text(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    if not await matches_prompt(message, data):
        return
    target_user_id = data["target_user_id"]
    invitee = data["invitee_id"]
    await state.clear()
    if not await db.claim_referral_reward(invitee, target_user_id):
        await message.answer("این جایزه قبلاً ارسال شده یا معتبر نیست.")
        return
    try:
        await services.deliver_referral_config(bot, target_user_id, message.text)
    except services.ServiceError as e:
        await db.claim_referral_reward(invitee, target_user_id, release=True)
        await message.answer(f"❌ {e}")
        return
    await message.answer("✅ کانفیگ جایزه با موفقیت برای کاربر ارسال شد.")

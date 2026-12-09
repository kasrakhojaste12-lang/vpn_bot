# -*- coding: utf-8 -*-
"""
هندلر تکمیل جریان جایزه دعوت:
وقتی ادمین روی دکمه «ارسال کانفیگ جایزه» بزند، از او متن کانفیگ خواسته می‌شود
و سپس مستقیماً برای کاربر برنده ارسال می‌گردد.
"""
from aiogram import Router, Bot
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from callback_data import ReferralSendConfigCallback
from states import ReferralConfigStates
from filters import IsAdmin

router = Router(name="referral_handlers")


@router.callback_query(ReferralSendConfigCallback.filter(), IsAdmin())
async def cb_referral_send_config_start(callback: CallbackQuery, callback_data: ReferralSendConfigCallback, state: FSMContext):
    await state.update_data(target_user_id=callback_data.user_id)
    await state.set_state(ReferralConfigStates.waiting_config_text)
    await callback.message.answer(
        f"✍️ لطفاً متن کانفیگ جایزه را برای کاربر <code>{callback_data.user_id}</code> ارسال کنید:"
    )
    await callback.answer()


@router.message(ReferralConfigStates.waiting_config_text, IsAdmin())
async def process_referral_config_text(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    target_user_id = data.get("target_user_id")

    try:
        await bot.send_message(
            target_user_id,
            f"🎁 تبریک! جایزه دعوت دوستان شما آماده است:\n\n{message.text}"
        )
        await message.answer("✅ کانفیگ جایزه با موفقیت برای کاربر ارسال شد.")
    except Exception as e:
        await message.answer(f"❌ خطا در ارسال: {e}")

    await state.clear()

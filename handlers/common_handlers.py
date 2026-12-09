# -*- coding: utf-8 -*-
"""
هندلرهای عمومی که در هر حالتی کار می‌کنند:
- /cancel: لغو هر جریان FSM (شارژ، ارسال کانفیگ، بن و ...)
  بدون این دستور، کاربر یا ادمین ممکن است در یک state گیر کند.
"""
from aiogram import Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import Message

router = Router(name="common_handlers")


@router.message(Command("cancel"))
async def cmd_cancel(message: Message, state: FSMContext):
    current = await state.get_state()
    await state.clear()
    if current is None:
        await message.answer("عملیات جاری وجود ندارد.")
    else:
        await message.answer("❌ عملیات لغو شد. /start را بزنید تا به منوی اصلی برگردید.")

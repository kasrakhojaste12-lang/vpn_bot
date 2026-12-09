# -*- coding: utf-8 -*-
"""
میان‌افزار (Middleware) بررسی بن بودن کاربر
اگر کاربر بن شده باشد و ادمین نباشد، هیچ هندلری اجرا نمی‌شود.
"""
from typing import Callable, Dict, Any, Awaitable
from aiogram import BaseMiddleware
from aiogram.types import TelegramObject, Message, CallbackQuery

import database as db
from config import ADMIN_IDS


class BanCheckMiddleware(BaseMiddleware):
    async def __call__(
        self,
        handler: Callable[[TelegramObject, Dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: Dict[str, Any],
    ) -> Any:
        user = None
        if isinstance(event, (Message, CallbackQuery)):
            user = event.from_user

        if user and user.id not in ADMIN_IDS:
            db_user = await db.get_user(user.id)
            if db_user and db_user["is_banned"]:
                if isinstance(event, CallbackQuery):
                    await event.answer("⛔️ دسترسی شما مسدود شده است.", show_alert=True)
                elif isinstance(event, Message):
                    await event.answer("⛔️ دسترسی شما به ربات مسدود شده است.")
                return  # هندلر بعدی اجرا نمی‌شود

        return await handler(event, data)

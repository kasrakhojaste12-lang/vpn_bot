# -*- coding: utf-8 -*-
"""
فیلترهای سفارشی aiogram
"""
from aiogram.filters import BaseFilter
from aiogram.types import Message, CallbackQuery

from config import ADMIN_IDS


class IsAdmin(BaseFilter):
    """فقط ادمین‌های تعریف‌شده در config.py اجازه عبور دارند"""

    async def __call__(self, event: Message | CallbackQuery) -> bool:
        return event.from_user.id in ADMIN_IDS

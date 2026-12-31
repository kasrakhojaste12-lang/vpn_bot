# -*- coding: utf-8 -*-
"""
میان‌افزارهای سراسری ربات:
- BanCheckMiddleware: جلوگیری از استفاده کاربران مسدود
- MembershipGateMiddleware: بررسی اجباری عضویت در کانال (در صورت فعال بودن در پنل)
"""
import logging
import re
from typing import Callable, Dict, Any, Awaitable

from aiogram import BaseMiddleware
from aiogram.types import TelegramObject, Message, CallbackQuery

import database as db
import membership
import menu_service

logger = logging.getLogger(__name__)

_START_COMMAND_RE = re.compile(r"^/start(?:@[A-Za-z0-9_]+)?(?:\s|$)", re.IGNORECASE)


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

        if user and not membership.is_admin(user.id):
            db_user = await db.get_user(user.id)
            if db_user:
                latest_username = getattr(user, "username", None) or None
                stored_username = db_user.get("username") or None
                if stored_username != latest_username:
                    try:
                        await db.update_user_profile(user.id, username=latest_username)
                    except Exception:
                        logging.getLogger(__name__).debug(
                            "به‌روزرسانی نام کاربری تلگرام ناموفق بود", exc_info=True
                        )
            if db_user and db_user["is_banned"]:
                banned_text = await menu_service.text("error_banned_text")
                if isinstance(event, CallbackQuery):
                    await event.answer(banned_text, show_alert=True)
                elif isinstance(event, Message):
                    await event.answer(banned_text)
                return  # هندلر بعدی اجرا نمی‌شود

        return await handler(event, data)


class MembershipGateMiddleware(BaseMiddleware):
    """بررسی عضویت کاربر در کانال(های) اجباری برای همه پیام‌ها و کال‌بک‌ها.

    - ادمین‌ها (ADMIN_IDS) همیشه مجاز هستند.
    - /start و کال‌بک «✅ عضو شدم» از بررسی معاف‌اند.
    - اگر قابلیت در پنل خاموش باشد یا کانالی تنظیم نشده باشد، عبور می‌کند.
    """

    async def __call__(
        self,
        handler: Callable[[TelegramObject, Dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: Dict[str, Any],
    ) -> Any:
        if not isinstance(event, (Message, CallbackQuery)):
            return await handler(event, data)

        user = getattr(event, "from_user", None)
        if user is None or getattr(user, "is_bot", False):
            return await handler(event, data)

        # ادمین‌ها هرگز مسدود نمی‌شوند
        if membership.is_admin(user.id):
            return await handler(event, data)

        if isinstance(event, Message):
            text = (event.text or "").lstrip()
            if _START_COMMAND_RE.match(text):
                return await handler(event, data)
        elif isinstance(event, CallbackQuery):
            if (event.data or "") == membership.MEMBERSHIP_CALLBACK:
                return await handler(event, data)

        bot = data.get("bot")
        try:
            result = await membership.is_allowed(bot, user.id)
        except Exception:
            # خطای غیرمنتظره نباید ربات را برای همه کاربران ببندد
            logger.exception("خطای غیرمنتظره در میان‌افزار عضویت اجباری (رد شد)")
            return await handler(event, data)

        if result.allowed:
            return await handler(event, data)

        # کاربر عضو نیست: پیام کوتاه + نمایش دوباره درخواست عضویت با دکمه‌ها
        blocked = await membership.blocked_text(user.first_name or "")
        join_text, join_kb = await membership.join_prompt_view(user.first_name or "")
        try:
            if isinstance(event, CallbackQuery):
                try:
                    await event.answer(blocked, show_alert=True)
                except Exception:
                    logger.debug("answer کال‌بک مسدودشده ناموفق بود", exc_info=True)
                shown = False
                if event.message is not None:
                    try:
                        await event.message.edit_text(join_text, reply_markup=join_kb)
                        shown = True
                    except Exception:
                        try:
                            await event.message.edit_reply_markup(reply_markup=join_kb)
                            shown = True
                        except Exception:
                            shown = False
                if not shown and bot is not None:
                    chat_id = getattr(getattr(event.message, "chat", None), "id", None) or user.id
                    await bot.send_message(chat_id=chat_id, text=join_text, reply_markup=join_kb)
            elif isinstance(event, Message):
                await event.answer(blocked)
                await event.answer(join_text, reply_markup=join_kb)
        except Exception:
            logger.exception("ارسال پیام عضویت اجباری ناموفق بود")
        return None

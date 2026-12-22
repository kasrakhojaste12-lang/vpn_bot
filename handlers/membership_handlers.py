# -*- coding: utf-8 -*-
"""
هندلر دکمه «✅ عضو شدم» در پیام عضویت اجباری کانال.
"""
import logging

from aiogram import Bot, F, Router
from aiogram.types import CallbackQuery

import membership
import menu_service

logger = logging.getLogger(__name__)
router = Router(name="membership_handlers")


async def _show_success_and_menu(bot: Bot, callback: CallbackQuery, first_name: str) -> None:
    user_id = callback.from_user.id
    success = await membership.success_text(first_name)
    shown = False
    if callback.message is not None:
        try:
            await callback.message.edit_text(success)
            shown = True
        except Exception:
            shown = False
    if not shown:
        try:
            await bot.send_message(chat_id=user_id, text=success)
        except Exception:
            logger.warning("ارسال پیام موفقیت عضویت به کاربر %s ناموفق بود", user_id, exc_info=True)
    menu_text, menu_kb = await menu_service.main_menu_view(first_name)
    try:
        await bot.send_message(chat_id=user_id, text=menu_text, reply_markup=menu_kb)
    except Exception:
        logger.warning("ارسال منوی اصلی پس از تأیید عضویت برای کاربر %s ناموفق بود", user_id, exc_info=True)


async def _show_menu_only(bot: Bot, callback: CallbackQuery, first_name: str) -> None:
    menu_text, menu_kb = await menu_service.main_menu_view(first_name)
    if callback.message is not None:
        try:
            await callback.message.edit_text(menu_text, reply_markup=menu_kb)
            return
        except Exception:
            pass
    try:
        await bot.send_message(chat_id=callback.from_user.id, text=menu_text, reply_markup=menu_kb)
    except Exception:
        logger.warning("ارسال منوی اصلی برای کاربر %s ناموفق بود", callback.from_user.id, exc_info=True)


@router.callback_query(F.data == membership.MEMBERSHIP_CALLBACK)
async def cb_membership_check(callback: CallbackQuery, bot: Bot):
    user = callback.from_user
    first_name = user.first_name or ""
    try:
        settings = await membership.get_settings()
        if not settings["active"]:
            await callback.answer()
            await _show_menu_only(bot, callback, first_name)
            return
        if membership.is_admin(user.id):
            await callback.answer()
            await _show_menu_only(bot, callback, first_name)
            return
        result = await membership.check_membership(bot, user.id, force=True)
    except Exception:
        # خطای غیرمنتظره: طبق سیاست پیش‌فرض «باز ماندن فروشگاه» کاربر را راه بده
        logger.exception("خطای غیرمنتظره در بررسی عضویت کال‌بک (کاربر %s)", user.id)
        try:
            await callback.answer()
        except Exception:
            pass
        await _show_menu_only(bot, callback, first_name)
        return

    if result.allowed:
        try:
            await callback.answer()
        except Exception:
            pass
        if result.verified:
            await _show_success_and_menu(bot, callback, first_name)
        else:
            await _show_menu_only(bot, callback, first_name)
        return

    # هنوز عضو نشده: هشدار کوتاه، بدون باز کردن منو؛ دکمه‌ها حفظ می‌شوند تا دوباره تلاش کند
    not_joined = await membership.not_joined_text(first_name)
    try:
        await callback.answer(not_joined, show_alert=True)
    except Exception:
        try:
            await callback.answer()
        except Exception:
            pass
    try:
        _text, kb = await membership.join_prompt_view(first_name)
        if callback.message is not None:
            await callback.message.edit_reply_markup(reply_markup=kb)
    except Exception:
        logger.debug("به‌روزرسانی دکمه‌های عضویت ناموفق بود", exc_info=True)

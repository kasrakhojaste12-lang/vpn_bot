# -*- coding: utf-8 -*-
"""
هندلر دکمه «دریافت تست» (تست رایگان)
"""
import html
import logging

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery

import menu_service
import trial
from handlers.dynamic_handlers import _release_purchase_draft, _safe_edit

router = Router(name="trial_handlers")
logger = logging.getLogger(__name__)


async def _show(callback: CallbackQuery, text: str) -> None:
    try:
        markup = await menu_service.back_to_main_markup()
    except Exception:
        markup = None
    await _safe_edit(callback, text, markup)


@router.callback_query(F.data == "get_trial")
async def cb_get_trial(callback: CallbackQuery, bot: Bot, state: FSMContext):
    if callback.from_user is None:
        await callback.answer()
        return
    await _release_purchase_draft(callback, state)
    telegram_id = callback.from_user.id
    first_name = callback.from_user.first_name or ""

    settings = await trial.get_settings()
    await callback.answer()
    if not settings["enabled"]:
        await _show(callback, await menu_service.text("trial_disabled_text"))
        return

    # نمایش پیام انتظار پیش از تماس شبکه‌ای با پنل
    try:
        if callback.message is not None:
            await callback.message.edit_text(
                await menu_service.text("trial_starting_text"),
                reply_markup=await menu_service.back_to_main_markup(),
            )
    except Exception:
        pass

    result = await trial.request_trial(bot, telegram_id, first_name)
    status = result.get("status")

    if status == "disabled":
        await _show(callback, await menu_service.text("trial_disabled_text"))
    elif status == "in_progress":
        await _show(callback, await menu_service.text("trial_processing_text"))
    elif status == "already_used":
        record = result.get("trial") or {}
        raw_date = str(record.get("provisioned_at") or record.get("created_at") or "").strip()
        trial_date = html.escape(raw_date[:16].replace("T", " ")) or "—"
        await _show(
            callback,
            await menu_service.text("trial_already_used_text", trial_date=trial_date),
        )
    elif status == "delivery_failed":
        await _show(callback, await menu_service.text("trial_delivery_failed_text"))
    elif status == "success":
        await _show(callback, await menu_service.text("trial_success_text"))
    else:
        await _show(callback, await menu_service.text("trial_error_text"))

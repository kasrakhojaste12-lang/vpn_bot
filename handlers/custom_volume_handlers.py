# -*- coding: utf-8 -*-
"""جریان ورود «حجم دلخواه» در ربات.

- شروع از گزینه داینامیک داخل لیست پلن‌های حجمی
- اعتبارسنجی سمت سرور (اعداد فارسی/عربی/انگلیسی، عدد صحیح مثبت، بازه مجاز)
- حفظ وضعیت در ورودی نامعتبر و خروج تمیز با انصراف/دستور/هر دکمه منو
- ساخت پلن با قیمت و مدت تنظیمات فعلی و نمایش صفحه تأیید استاندارد
"""
from __future__ import annotations

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

import custom_volume
import database as db
import menu_service
from callback_data import PurchaseCancelCallback
from handlers.purchase_handlers import _clear_purchase_state, _show_quote
from states import PurchaseStates

router = Router(name="custom_volume_handlers")


async def _cancel_markup(parent_id: int):
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(
            text=await custom_volume.cancel_label(),
            callback_data=PurchaseCancelCallback(target_id=int(parent_id or 0)).pack(),
        )
    ]])


async def start_custom_volume_prompt(callback: CallbackQuery, state: FSMContext, item: dict) -> None:
    uid = int(callback.from_user.id)
    await _clear_purchase_state(state, uid)
    await db.clear_pending_purchase(uid)
    settings = await custom_volume.get_settings()
    if not settings.get("enabled"):
        await callback.answer(await custom_volume.disabled_text(), show_alert=True)
        return
    prompt = await custom_volume.prompt_text(settings)
    parent_id = int(item.get("parent_id") or 0)
    markup = await _cancel_markup(parent_id)
    chat_id = callback.message.chat.id if callback.message is not None else uid
    message_id = callback.message.message_id if callback.message is not None else None
    try:
        if callback.message is None:
            raise RuntimeError("missing message")
        await callback.message.edit_text(prompt, reply_markup=markup)
    except Exception:
        sent = await callback.bot.send_message(chat_id, prompt, reply_markup=markup)
        message_id = sent.message_id
    await state.set_data({
        "custom_volume_chat_id": chat_id,
        "custom_volume_message_id": message_id,
        "custom_volume_parent_id": parent_id,
    })
    await state.set_state(PurchaseStates.custom_volume)
    await callback.answer()


@router.message(PurchaseStates.custom_volume, F.text.startswith("/"))
async def process_custom_volume_command(message: Message, state: FSMContext):
    """هر دستور دیگری (غیر از دستورهای شناخته‌شده که در common_handlers ثبت شده‌اند)
    جریان حجم دلخواه را قطع می‌کند و متن را هرگز به‌عنوان حجم نمی‌خواند."""
    uid = int(message.from_user.id)
    await _clear_purchase_state(state, uid)
    await message.answer(await menu_service.text("cancel_done_text"))
    menu_text, menu_kb = await menu_service.main_menu_view(message.from_user.first_name or "")
    await message.answer(menu_text, reply_markup=menu_kb)


@router.message(PurchaseStates.custom_volume, F.text)
async def process_custom_volume_input(message: Message, state: FSMContext, bot: Bot):
    uid = int(message.from_user.id)
    data = await state.get_data()
    parent_id = int(data.get("custom_volume_parent_id") or 0)
    settings = await custom_volume.get_settings()
    if not settings.get("enabled"):
        await _clear_purchase_state(state, uid)
        await message.answer(await custom_volume.disabled_text(),
                             reply_markup=await menu_service.back_to_main_markup())
        return
    volume, error = custom_volume.validate_volume_input(message.text or "", settings)
    if error:
        text = (await custom_volume.out_of_range_text(settings) if error == "out_of_range"
                else await custom_volume.invalid_input_text(settings))
        await message.answer(text, reply_markup=await _cancel_markup(parent_id))
        return
    plan = await custom_volume.plan_for_volume(volume, settings=settings)
    if not plan:
        await message.answer(await custom_volume.out_of_range_text(settings),
                             reply_markup=await _cancel_markup(parent_id))
        return
    chat_id = int(data.get("custom_volume_chat_id") or message.chat.id)
    message_id = data.get("custom_volume_message_id")
    await _show_quote(bot, state, uid, plan, chat_id, message_id)


@router.message(PurchaseStates.custom_volume)
async def process_custom_volume_non_text(message: Message, state: FSMContext):
    uid = int(message.from_user.id)
    data = await state.get_data()
    parent_id = int(data.get("custom_volume_parent_id") or 0)
    settings = await custom_volume.get_settings()
    if not settings.get("enabled"):
        await _clear_purchase_state(state, uid)
        await message.answer(await custom_volume.disabled_text(),
                             reply_markup=await menu_service.back_to_main_markup())
        return
    await message.answer(await custom_volume.invalid_input_text(settings),
                         reply_markup=await _cancel_markup(parent_id))

# -*- coding: utf-8 -*-
"""
هندلرهای منوی داینامیک (همه سطوح)

- کلیک روی گزینه‌ها: زیرمنو، متن پاسخ، لیست پلن‌ها، پرش (goto)
- بازگشت خودکار از هر سطح به منوی والد یا منوی اصلی

همه چیز در هر کلیک از دیتابیس خوانده می‌شود، پس تغییرات پنل بلافاصله اعمال می‌شود.
"""
import logging

from aiogram import Bot, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery

import config
import database as db
import discounts
import menu_service
from callback_data import DynamicBackCallback, DynamicMenuCallback
from states import PurchaseStates, WalletStates

router = Router(name="dynamic_handlers")
logger = logging.getLogger(__name__)


async def _safe_edit(callback: CallbackQuery, text: str, markup) -> None:
    """ویرایش پیام با مدیریت خطاهای رایج تلگرام"""
    if callback.message is None:
        return
    try:
        await callback.message.edit_text(text, reply_markup=markup)
    except TelegramBadRequest as e:
        error = str(e)
        if "message is not modified" in error:
            return
        logger.warning("edit_text failed (%s); retrying as plain text", error)
        try:
            await callback.message.edit_text(text, reply_markup=markup, parse_mode=None)
        except TelegramBadRequest as e2:
            if "message is not modified" not in str(e2):
                logger.error("Could not render dynamic menu: %s", e2)


async def render_dynamic_item(item: dict, first_name: str, user_id: int | None, bot: Bot | None,
                              depth: int = 0) -> tuple[str, object] | None:
    """رندر نمای یک گزینه داینامیک (متن/زیرمنو/لیست پلن/goto). در صورت عدم پشتیبانی None."""
    extra = await menu_service.user_context(user_id, bot)
    action_type = item.get("action_type")
    if action_type == "submenu":
        return await menu_service.submenu_view(item, first_name, extra)
    if action_type == "text":
        return await menu_service.text_item_view(item, first_name, extra)
    if action_type == "plan_list":
        return await menu_service.plan_list_view(item, extra)
    if action_type == "goto":
        target = menu_service._goto_target(item)
        if target <= 0:
            return await menu_service.main_menu_view(first_name, extra)
        if depth >= 3:
            return await menu_service.main_menu_view(first_name, extra)
        target_item = await db.get_menu_item(target)
        if (
            target_item
            and target_item["is_active"]
            and target_item["action_type"] in menu_service.GOTO_TARGET_TYPES
        ):
            return await render_dynamic_item(target_item, first_name, user_id, bot, depth + 1)
        return await menu_service.main_menu_view(first_name, extra)
    return None


async def render_target_view(target_id: int, first_name: str, user_id: int | None,
                             bot: Bot | None) -> tuple[str, object]:
    """نمای مقصد بازگشت: target_id=0 منوی اصلی، در غیر این صورت نمای آن گزینه"""
    extra = await menu_service.user_context(user_id, bot)
    if target_id > 0:
        item = await db.get_menu_item(target_id)
        if item and item["is_active"]:
            if item["action_type"] == "purchase_confirm":
                # گروه سیستمی خودش صفحه مستقل ندارد؛ به والدش برمی‌گردیم
                if item.get("parent_id") is not None:
                    return await render_target_view(int(item["parent_id"]), first_name, user_id, bot)
                return await menu_service.main_menu_view(first_name, extra)
            view = await render_dynamic_item(item, first_name, user_id, bot)
            if view is not None:
                return view
    return await menu_service.main_menu_view(first_name, extra)


async def render_legacy_menu_view(legacy_key: str, first_name: str, user_id: int | None,
                                  bot: Bot | None = None) -> tuple[str, object]:
    """نمای یک گزینه اصلی منو بر اساس legacy_key.

    هم دکمه‌های منو (مسیر قدیمی) و هم دستورات متنی مثل /buy و /wallet از همین تابع
    استفاده می‌کنند تا رفتارشان دقیقاً یکی باشد و تغییرات پنل روی هر دو اعمال شود.
    """
    item = await db.get_menu_item_by_legacy_key(legacy_key)
    view = None
    if item and item["is_active"]:
        view = await render_dynamic_item(item, first_name, user_id, bot)
    if view is None:
        view = await menu_service.main_menu_view(first_name)
    return view


async def find_support_menu_item() -> dict | None:
    """یافتن گزینه «پشتیبانی» در منوی اصلی (برای دستور /support)"""
    item = await db.get_menu_item_by_legacy_key("menu_support")
    if item:
        return item
    # سازگاری با دیتابیس‌های قدیمی‌تر که این گزینه legacy_key نداشت
    items = await db.get_menu_children(None, only_active=False)
    text_items = [it for it in items if it.get("action_type") == "text"]
    for it in text_items:
        if (it.get("label") or "").strip() == "🆘 پشتیبانی":
            return it
    support_username = str(getattr(config, "SUPPORT_USERNAME", "") or "").strip()
    if support_username:
        for it in text_items:
            if support_username in (it.get("response_text") or ""):
                return it
    return None


async def render_support_view(first_name: str, user_id: int | None,
                              bot: Bot | None = None) -> tuple[str, object]:
    """نمای پشتیبانی؛ مشترک بین دکمه منوی اصلی، دکمه‌های قدیمی و دستور /support"""
    item = await find_support_menu_item()
    if item and item.get("is_active"):
        view = await render_dynamic_item(item, first_name, user_id, bot)
        if view is not None:
            return view
    # fallback: همان متن قابل ویرایش support_text (سازگاری با دکمه‌های قدیمی)
    return await menu_service.text("support_text"), await menu_service.back_to_main_markup()


async def _release_purchase_draft(callback: CallbackQuery, state: FSMContext | None) -> None:
    """اگر کاربر از صفحه خرید به منوی دیگر رفته، رزرو کد تخفیف را آزاد می‌کند."""
    if state is None or callback.from_user is None:
        return
    try:
        current = await state.get_state()
        data = await state.get_data()
    except Exception:
        return
    if (current in (PurchaseStates.confirm.state, PurchaseStates.waiting_discount_code.state,
                    PurchaseStates.renew.state, PurchaseStates.custom_volume.state,
                    WalletStates.waiting_receipt.state)
            or (isinstance(data, dict) and data.get("discount"))):
        await discounts.release_from_state(state, callback.from_user.id)
        try:
            await state.clear()
        except Exception:
            pass


@router.callback_query(DynamicMenuCallback.filter())
async def cb_dynamic_menu(callback: CallbackQuery, callback_data: DynamicMenuCallback,
                          bot: Bot, state: FSMContext):
    item = await db.get_menu_item(callback_data.id)
    if not item or not item["is_active"]:
        await callback.answer(await menu_service.text("error_option_not_found"), show_alert=True)
        return

    await _release_purchase_draft(callback, state)
    if item.get("action_type") == "custom_volume":
        from handlers.custom_volume_handlers import start_custom_volume_prompt
        await start_custom_volume_prompt(callback, state, item)
        return
    first_name = callback.from_user.first_name if callback.from_user else ""
    view = await render_dynamic_item(item, first_name, callback.from_user.id, bot)
    if view is None:
        await callback.answer(await menu_service.text("error_option_not_found"), show_alert=True)
        return

    message, markup = view
    await _safe_edit(callback, message, markup)
    await callback.answer()


@router.callback_query(DynamicBackCallback.filter())
async def cb_dynamic_back(callback: CallbackQuery, callback_data: DynamicBackCallback,
                          bot: Bot, state: FSMContext):
    await _release_purchase_draft(callback, state)
    first_name = callback.from_user.first_name if callback.from_user else ""
    message, markup = await render_target_view(
        callback_data.target_id, first_name, callback.from_user.id, bot
    )
    await _safe_edit(callback, message, markup)
    await callback.answer()

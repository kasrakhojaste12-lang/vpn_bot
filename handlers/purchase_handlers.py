# -*- coding: utf-8 -*-
"""
هندلرهای مربوط به:
- خرید سرویس (کسر از کیف پول)
- تمدید سرویس
- ارسال کانفیگ توسط ادمین (تحویل دستی)
"""
import html
import time
import uuid

from aiogram import Router, F, Bot
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message, InlineKeyboardButton, InlineKeyboardMarkup

import database as db
import discounts
import instant_delivery
import menu_service
from config import format_toman
from callback_data import (
    PlanCallback, ConfirmPurchaseCallback, SendConfigCallback, MyServiceRenewCallback,
    EndedServiceCallback,
    ServiceCategoryCallback, ApprovePurchaseCallback, RetryProvisioningCallback,
    RefundPurchaseCallback, RefundDecisionCallback,
    DiscountApplyCallback, DiscountRemoveCallback, DiscountBackCallback,
)
from handlers.dynamic_handlers import render_legacy_menu_view
import provisioning
from keyboards.admin_kb import (
    get_send_config_kb,
    get_retry_provisioning_kb,
    get_refund_confirm_kb,
    get_refund_cancel_kb,
)
from states import AdminConfigStates, PurchaseStates, AdminRefundStates
from filters import IsAdmin
import services

router = Router(name="purchase_handlers")

# توکن‌های idempotency برای صفحه تأیید خرید و دکمه‌های تمدید (جلوگیری از double-tap)
_CONFIRM_INTENTS: dict[tuple[int, int | None, str], dict] = {}
_RENEW_INTENTS: dict[tuple[int, int | None, int], dict] = {}
_RENEW_INTENT_TTL_SECONDS = 120.0


def _confirm_intent_key(user_id: int, message_id: int | None, plan_key: str):
    return (int(user_id), int(message_id) if message_id is not None else None, str(plan_key))


def _reset_confirm_intent(user_id: int, message_id: int | None, plan_key: str) -> dict:
    if len(_CONFIRM_INTENTS) > 2000:
        _CONFIRM_INTENTS.clear()
    entry = {
        "token": f"bot-buy:{uuid.uuid4().hex}",
        "created": time.monotonic(),
        "result_tx_id": None,
    }
    _CONFIRM_INTENTS[_confirm_intent_key(user_id, message_id, plan_key)] = entry
    return entry


def _get_confirm_intent(user_id: int, message_id: int | None, plan_key: str) -> dict:
    key = _confirm_intent_key(user_id, message_id, plan_key)
    entry = _CONFIRM_INTENTS.get(key)
    if entry is None:
        # دکمه قدیمی پس از ری‌استارت/بدون state: کلید ثابت برای همان پیام/پلن
        suffix = f"msg{message_id}" if message_id is not None else uuid.uuid4().hex
        entry = {
            "token": f"bot-buy:legacy:{user_id}:{plan_key}:{suffix}",
            "created": time.monotonic(),
            "result_tx_id": None,
        }
        _CONFIRM_INTENTS[key] = entry
    return entry


def _clear_renew_intents(user_id: int, message_id: int | None) -> None:
    uid = int(user_id)
    mid = int(message_id) if message_id is not None else None
    for key in [k for k in _RENEW_INTENTS if k[0] == uid and k[1] == mid]:
        _RENEW_INTENTS.pop(key, None)


def _get_renew_intent(user_id: int, message_id: int | None, old_tx_id: int) -> dict:
    key = (int(user_id), int(message_id) if message_id is not None else None, int(old_tx_id))
    now = time.monotonic()
    entry = _RENEW_INTENTS.get(key)
    if entry is None or now - float(entry.get("created") or 0) > _RENEW_INTENT_TTL_SECONDS:
        if len(_RENEW_INTENTS) > 2000:
            _RENEW_INTENTS.clear()
        entry = {
            "token": f"bot-renew:{uuid.uuid4().hex}",
            "created": now,
            "result_tx_id": None,
        }
        _RENEW_INTENTS[key] = entry
    return entry


async def _clear_purchase_state(state: FSMContext | None, user_id: int | None,
                                release: bool = True) -> None:
    """پاک‌کردن وضعیت خرید و آزادسازی رزرو کد تخفیف در صورت وجود."""
    if state is None:
        return
    if release:
        await discounts.release_from_state(state, user_id)
    try:
        await state.clear()
    except Exception:
        pass


def _callback_chat_message(callback: CallbackQuery) -> tuple[int | None, int | None]:
    if callback.message is not None:
        return callback.message.chat.id, callback.message.message_id
    chat = callback.from_user.id if callback.from_user else None
    return chat, None


async def _show_purchase_screen(bot: Bot, state: FSMContext | None, fallback_message: Message | None,
                                text: str, markup, user_id: int | None = None) -> None:
    """ویرایش پیام تأیید خرید ذخیره‌شده در FSM؛ در صورت خطا ارسال پیام جدید."""
    data = {}
    if state is not None:
        try:
            data = await state.get_data()
        except Exception:
            data = {}
    chat_id = data.get("confirm_chat_id") or (fallback_message.chat.id if fallback_message else None)
    message_id = data.get("confirm_message_id")
    if chat_id and message_id:
        try:
            await bot.edit_message_text(
                chat_id=int(chat_id), message_id=int(message_id),
                text=text, reply_markup=markup,
            )
            return
        except Exception:
            pass
    sent = await bot.send_message(chat_id or user_id, text, reply_markup=markup)
    if state is not None and sent is not None and getattr(sent, "message_id", None):
        await state.update_data(
            confirm_chat_id=int(sent.chat.id) if getattr(sent, "chat", None) else chat_id,
            confirm_message_id=int(sent.message_id),
        )
        plan_key = data.get("plan_key")
        if plan_key and user_id is not None:
            _reset_confirm_intent(int(user_id), int(sent.message_id), str(plan_key))


# ===================== نمایش دسته‌بندی‌های سرویس (مسیر قدیمی) =====================
# دکمه «خرید سرویس» اکنون یک زیرمنوی داینامیک است؛ این هندلرها فقط برای دکمه‌های
# پیام‌های قدیمی (callback_data = menu_buy / service_cat:...) نگه داشته شده‌اند و
# همان نمای داینامیک فعلی را از دیتابیس رندر می‌کنند.

@router.callback_query(F.data == "menu_buy")
async def cb_show_plans(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _clear_purchase_state(state, callback.from_user.id)
    first_name = callback.from_user.first_name or ""
    text, markup = await render_legacy_menu_view("menu_buy", first_name, callback.from_user.id, bot)
    await callback.message.edit_text(text, reply_markup=markup)
    await callback.answer()


@router.callback_query(ServiceCategoryCallback.filter())
async def cb_service_category(callback: CallbackQuery, callback_data: ServiceCategoryCallback,
                              bot: Bot, state: FSMContext):
    await _clear_purchase_state(state, callback.from_user.id)
    category = callback_data.category
    item = None
    if category in menu_service.PLAN_CATEGORIES:
        item = await db.get_menu_item_by_type_key("plan_list", category)
    if not item:
        await callback.answer(str(await menu_service.text("error_option_not_found")), show_alert=True)
        return
    extra = await menu_service.user_context(callback.from_user.id, bot)
    text, markup = await menu_service.plan_list_view(item, extra)
    await callback.message.edit_text(text, reply_markup=markup)
    await callback.answer()


# ===================== نمایش لیست پلن‌ها =====================

@router.callback_query(PlanCallback.filter())
async def cb_plan_selected(callback: CallbackQuery, callback_data: PlanCallback, state: FSMContext):
    plan = await db.get_plan(callback_data.key)
    if not plan:
        await callback.answer("پلن یافت نشد.", show_alert=True)
        return

    await _clear_purchase_state(state, callback.from_user.id)
    user = await db.get_user(callback.from_user.id)
    balance = user["wallet_balance"] if user else 0

    chat_id, message_id = _callback_chat_message(callback)
    await state.set_state(PurchaseStates.confirm)
    await state.update_data(
        plan_key=str(plan["plan_key"]),
        confirm_chat_id=chat_id,
        confirm_message_id=message_id,
    )
    _reset_confirm_intent(callback.from_user.id, message_id, str(plan["plan_key"]))
    text, markup = await menu_service.confirm_purchase_view(plan, balance)
    await callback.message.edit_text(text, reply_markup=markup)
    await callback.answer()


# ===================== کد تخفیف در صفحه تأیید خرید =====================

@router.callback_query(DiscountApplyCallback.filter())
async def cb_discount_apply(callback: CallbackQuery, callback_data: DiscountApplyCallback,
                            state: FSMContext, bot: Bot):
    plan = await db.get_plan(callback_data.plan_key)
    if not plan:
        await callback.answer("پلن یافت نشد.", show_alert=True)
        return
    plan_key = str(plan["plan_key"])
    data = await state.get_data()
    if data.get("plan_key") != plan_key:
        await _clear_purchase_state(state, callback.from_user.id)
    chat_id, message_id = _callback_chat_message(callback)
    if chat_id:
        await state.update_data(confirm_chat_id=chat_id)
    if message_id:
        await state.update_data(confirm_message_id=message_id)
    await state.update_data(plan_key=plan_key)
    await state.set_state(PurchaseStates.waiting_discount_code)

    prompt = await menu_service.text(
        "discount_enter_code_text",
        plan_title=html.escape(str(plan.get("title") or "")),
    )
    back_label = await menu_service.get_template("btn_back_to_confirm")
    markup = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(
            text=back_label,
            callback_data=DiscountBackCallback(plan_key=plan_key).pack(),
        )
    ]])
    if callback.message is not None:
        try:
            await callback.message.edit_text(prompt, reply_markup=markup)
        except Exception:
            await _show_purchase_screen(bot, state, callback.message, prompt, markup, callback.from_user.id)
    else:
        await _show_purchase_screen(bot, state, None, prompt, markup, callback.from_user.id)
    await callback.answer()


@router.callback_query(DiscountBackCallback.filter())
async def cb_discount_back(callback: CallbackQuery, callback_data: DiscountBackCallback,
                           state: FSMContext, bot: Bot):
    plan = await db.get_plan(callback_data.plan_key)
    if not plan:
        await callback.answer("پلن یافت نشد.", show_alert=True)
        return
    plan_key = str(plan["plan_key"])
    data = await state.get_data()
    discount = data.get("discount") if (
        isinstance(data.get("discount"), dict) and data.get("plan_key") == plan_key
    ) else None
    await state.set_state(PurchaseStates.confirm)
    chat_id, message_id = _callback_chat_message(callback)
    await state.update_data(
        plan_key=plan_key,
        confirm_chat_id=chat_id,
        confirm_message_id=message_id,
    )
    _reset_confirm_intent(callback.from_user.id, message_id, plan_key)
    user = await db.get_user(callback.from_user.id)
    balance = user["wallet_balance"] if user else 0
    text, markup = await menu_service.confirm_purchase_view(plan, balance, discount=discount)
    if callback.message is not None:
        await callback.message.edit_text(text, reply_markup=markup)
    else:
        await _show_purchase_screen(bot, state, None, text, markup, callback.from_user.id)
    await callback.answer()


@router.callback_query(DiscountRemoveCallback.filter())
async def cb_discount_remove(callback: CallbackQuery, callback_data: DiscountRemoveCallback,
                             state: FSMContext, bot: Bot):
    plan = await db.get_plan(callback_data.plan_key)
    if not plan:
        await callback.answer("پلن یافت نشد.", show_alert=True)
        return
    plan_key = str(plan["plan_key"])
    data = await state.get_data()
    discount = data.get("discount") if (
        isinstance(data.get("discount"), dict) and data.get("plan_key") == plan_key
    ) else None
    if discount:
        await discounts.release_discount_dict(discount, callback.from_user.id)
    await state.set_state(PurchaseStates.confirm)
    chat_id, message_id = _callback_chat_message(callback)
    await state.update_data(
        plan_key=plan_key,
        discount=None,
        confirm_chat_id=chat_id,
        confirm_message_id=message_id,
    )
    _reset_confirm_intent(callback.from_user.id, message_id, plan_key)
    user = await db.get_user(callback.from_user.id)
    balance = user["wallet_balance"] if user else 0
    text, markup = await menu_service.confirm_purchase_view(plan, balance)
    if callback.message is not None:
        await callback.message.edit_text(text, reply_markup=markup)
    else:
        await _show_purchase_screen(bot, state, None, text, markup, callback.from_user.id)
    await callback.answer(str(await menu_service.text("discount_removed_text")))


async def _process_discount_code_input(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    plan_key = data.get("plan_key")
    plan = await db.get_plan(plan_key) if plan_key else None
    if not plan:
        await state.clear()
        await message.answer(str(await menu_service.text("discount_error_not_found")))
        return
    existing = data.get("discount") if (
        isinstance(data.get("discount"), dict) and data.get("plan_key") == plan_key
    ) else None
    result = await discounts.apply_discount(
        message.from_user.id, message.text or "", plan, existing_discount=existing,
    )
    if not result.get("ok"):
        await message.answer(await discounts.error_message(result.get("error") or "not_found"))
        return

    discount = result["discount"]
    await state.set_state(PurchaseStates.confirm)
    await state.update_data(plan_key=str(plan["plan_key"]), discount=discount)
    user = await db.get_user(message.from_user.id)
    balance = user["wallet_balance"] if user else 0
    text, markup = await menu_service.confirm_purchase_view(plan, balance, discount=discount)
    await _show_purchase_screen(bot, state, message, text, markup, message.from_user.id)


@router.message(PurchaseStates.waiting_discount_code, F.text, ~F.text.startswith("/"))
async def process_discount_code_waiting(message: Message, state: FSMContext, bot: Bot):
    await _process_discount_code_input(message, state, bot)


@router.message(PurchaseStates.confirm, F.text, ~F.text.startswith("/"))
async def process_discount_code_direct(message: Message, state: FSMContext, bot: Bot):
    await _process_discount_code_input(message, state, bot)


@router.message(PurchaseStates.waiting_discount_code, ~F.text)
async def process_discount_code_non_text(message: Message):
    await message.answer(str(await menu_service.text("discount_code_required_text")))


# ===================== تایید نهایی خرید =====================

@router.callback_query(ConfirmPurchaseCallback.filter())
async def cb_confirm_purchase(callback: CallbackQuery, callback_data: ConfirmPurchaseCallback,
                              state: FSMContext, bot: Bot):
    await _process_purchase(callback, callback_data.key, bot, state)


async def _process_purchase(callback: CallbackQuery, plan_key: str, bot: Bot,
                            state: FSMContext | None = None):
    """خرید از کیف پول (منطق اصلی در services.buy_plan_detailed است)."""
    user_id = callback.from_user.id
    message = getattr(callback, "message", None)
    message_id = getattr(message, "message_id", None) if message is not None else None
    intent = _get_confirm_intent(user_id, message_id, plan_key)
    # کلیک تکراری روی همان صفحه تأیید (double-tap یا دکمه قدیمی) → سفارش دوم ساخته نمی‌شود
    if intent.get("result_tx_id"):
        await callback.answer("این خرید قبلاً ثبت شده است.")
        return

    data = {}
    if state is not None:
        try:
            data = await state.get_data()
        except Exception:
            data = {}
    discount = None
    if (isinstance(data.get("discount"), dict)
            and data.get("plan_key") == plan_key):
        discount = data.get("discount")

    try:
        result = await services.buy_plan_detailed(
            bot, user_id, plan_key, callback.from_user.username,
            discount=discount, idempotency_key=intent["token"],
        )
    except services.InsufficientBalance as e:
        await _clear_purchase_state(state, user_id, release=True)
        plan = await db.get_plan(plan_key)
        await callback.message.edit_text(
            await menu_service.text(
                "insufficient_balance_text",
                balance=format_toman(e.balance),
                plan_price=format_toman(plan["price"]) if plan else "—",
            ),
            reply_markup=await menu_service.back_to_main_markup(),
        )
        await callback.answer()
        return
    except services.DiscountError as e:
        await _clear_purchase_state(state, user_id, release=True)
        plan = await db.get_plan(plan_key)
        err_text = await discounts.error_message(e.error_code)
        if plan:
            user = await db.get_user(user_id)
            balance = user["wallet_balance"] if user else 0
            text, markup = await menu_service.confirm_purchase_view(plan, balance)
            try:
                await callback.message.edit_text(text, reply_markup=markup)
            except Exception:
                pass
        await callback.answer(err_text, show_alert=True)
        return
    except services.ServiceError as e:
        await callback.answer(str(e), show_alert=True)
        return

    tx_id = int(result["tx_id"])
    intent["result_tx_id"] = tx_id
    if result.get("duplicate"):
        # درخواست همزمان/تکراری؛ هندلر اول مسئول ویرایش پیام و نمایش نتیجه است
        await callback.answer("این خرید قبلاً ثبت شده است.")
        return

    if state is not None:
        other_discount = data.get("discount") if (
            isinstance(data.get("discount"), dict) and data.get("plan_key") != plan_key
        ) else None
        if other_discount:
            await discounts.release_discount_dict(other_discount, user_id)
        try:
            await state.clear()
        except Exception:
            pass

    tx = await db.get_transaction(tx_id)
    if tx and str(tx.get("approval_mode") or "") == instant_delivery.APPROVAL_MODE:
        text_key = (
            "purchase_instant_success_text"
            if tx.get("status") in ("provisioned", "delivered")
            else "purchase_instant_pending_text"
        )
        text = await menu_service.text(text_key, tx_id=tx_id)
    else:
        text = await menu_service.text("purchase_success_text", tx_id=tx_id)
    await callback.message.edit_text(
        text,
        reply_markup=await menu_service.back_to_main_markup(),
    )
    await callback.answer()


# ===================== تمدید سرویس =====================

@router.callback_query(F.data == "menu_renew")
async def cb_renew_list(callback: CallbackQuery):
    _clear_renew_intents(
        callback.from_user.id,
        getattr(getattr(callback, "message", None), "message_id", None),
    )
    purchases = await db.get_user_purchases(callback.from_user.id)

    if not purchases:
        await callback.message.edit_text(
            await menu_service.text("renew_empty_text"),
            reply_markup=await menu_service.back_to_main_markup(),
        )
        await callback.answer()
        return

    from aiogram.utils.keyboard import InlineKeyboardBuilder
    builder = InlineKeyboardBuilder()
    for p in purchases:
        plan = await db.get_plan(p["plan_key"])
        title = plan.get("title", p["plan_key"]) if plan else p["plan_key"]
        builder.button(
            text=f"♻️ تمدید {title}",
            callback_data=MyServiceRenewCallback(tx_id=p["id"]).pack(),
        )
    builder.button(text=await menu_service.get_template("btn_back"), callback_data="back_to_main")
    builder.adjust(1)

    await callback.message.edit_text(
        await menu_service.text("renew_select_text"), reply_markup=builder.as_markup()
    )
    await callback.answer()


@router.callback_query(MyServiceRenewCallback.filter())
async def cb_renew_selected(callback: CallbackQuery, callback_data: MyServiceRenewCallback, bot: Bot):
    await _perform_renew(callback, bot, callback_data.tx_id)


async def _perform_renew(callback: CallbackQuery, bot: Bot, tx_id: int) -> None:
    # services.renew_plan_detailed مالکیت سرویس را بررسی می‌کند (هر کاربر فقط سرویس خودش)
    message = getattr(callback, "message", None)
    message_id = getattr(message, "message_id", None) if message is not None else None
    intent = _get_renew_intent(callback.from_user.id, message_id, tx_id)
    if intent.get("result_tx_id"):
        await callback.answer("این تمدید قبلاً ثبت شده است.")
        return
    try:
        result = await services.renew_plan_detailed(
            bot, callback.from_user.id, tx_id, callback.from_user.username,
            idempotency_key=intent["token"],
        )
    except services.InsufficientBalance as e:
        if callback.message is not None:
            await callback.message.edit_text(
                await menu_service.text("renew_insufficient_text", balance=format_toman(e.balance)),
                reply_markup=await menu_service.back_to_main_markup(),
            )
        await callback.answer()
        return
    except services.ServiceError as e:
        await callback.answer(str(e), show_alert=True)
        return

    new_tx_id = int(result["tx_id"])
    intent["result_tx_id"] = new_tx_id
    if result.get("duplicate"):
        await callback.answer("این تمدید قبلاً ثبت شده است.")
        return

    tx = await db.get_transaction(new_tx_id)
    if tx and str(tx.get("approval_mode") or "") == instant_delivery.APPROVAL_MODE:
        text_key = (
            "renew_instant_success_text"
            if tx.get("status") in ("provisioned", "delivered")
            else "renew_instant_pending_text"
        )
        text = await menu_service.text(text_key, tx_id=new_tx_id)
    else:
        text = await menu_service.text("renew_success_text", tx_id=new_tx_id)
    if callback.message is not None:
        await callback.message.edit_text(
            text,
            reply_markup=await menu_service.back_to_main_markup(),
        )
    await callback.answer()


@router.callback_query(EndedServiceCallback.filter())
async def cb_ended_service_action(callback: CallbackQuery, callback_data: EndedServiceCallback,
                                 bot: Bot, state: FSMContext):
    """دکمه «تمدید سرویس» پیام پایان سرویس.
    - سرویس پولی: شروع جریان تمدید همان سرویس (پس از بررسی مالکیت در سرور)
    - سرویس تست: ورود به جریان عادی خرید سرویس (فهرست پلن‌ها)
    """
    uid = int(callback.from_user.id)
    kind = str(callback_data.kind or "").strip().lower()
    service_id = int(callback_data.service_id or 0)

    if kind == "paid":
        tx = await db.get_transaction(service_id)
        service = await db.get_service_by_transaction(service_id)
        if (not tx or int(tx.get("user_id") or 0) != uid
                or tx.get("type") != "purchase"
                or tx.get("status") not in ("delivered", "provisioned")
                or not tx.get("plan_key")
                or not service or int(service.get("user_id") or 0) != uid):
            await callback.answer("سرویس یافت نشد.", show_alert=True)
            return
        await _clear_purchase_state(state, uid)
        await _perform_renew(callback, bot, service_id)
        return

    if kind == "trial":
        trial = await db.get_trial(uid)
        if (service_id != uid or not trial
                or int(trial.get("telegram_id") or 0) != uid):
            await callback.answer("سرویس یافت نشد.", show_alert=True)
            return
        await _clear_purchase_state(state, uid)
        first_name = callback.from_user.first_name or ""
        text, markup = await render_legacy_menu_view("menu_buy", first_name, uid, bot)
        if callback.message is not None:
            await callback.message.edit_text(text, reply_markup=markup)
        await callback.answer()
        return

    await callback.answer("سرویس یافت نشد.", show_alert=True)


# ===================== ساخت خودکار کانفیگ در پنل PasarGuard =====================

def _callback_admin_identity(callback: CallbackQuery) -> tuple[str, int | None]:
    user = getattr(callback, "from_user", None)
    uid = getattr(user, "id", None) if user is not None else None
    username = getattr(user, "username", None) if user is not None else None
    if username:
        return str(username), uid
    if uid is not None:
        return f"id:{uid}", uid
    return "admin", uid


async def _callback_edit_or_answer(callback: CallbackQuery, text: str, reply_markup=None) -> None:
    """ویرایش پیام اصلی اعلان؛ اگر ممکن نبود (یا در تست‌ها پیام ساده باشد) پیام جدید می‌فرستد."""
    message = getattr(callback, "message", None)
    if message is None:
        return
    if hasattr(message, "edit_text"):
        try:
            await message.edit_text(text, reply_markup=reply_markup)
            return
        except Exception:
            pass
    try:
        if reply_markup is None:
            await message.answer(text)
        else:
            await message.answer(text, reply_markup=reply_markup)
    except Exception:
        pass


async def _run_provision_action(callback: CallbackQuery, tx_id: int, action: str, bot: Bot) -> None:
    await callback.answer("⏳ در حال پردازش…")
    admin_name, admin_id = _callback_admin_identity(callback)
    try:
        if action == "approve":
            result = await provisioning.approve_purchase(
                bot, tx_id, auto=False, actor_username=admin_name,
                actor_id=admin_id,
            )
        else:
            result = await provisioning.retry_purchase(bot, tx_id)
    except provisioning.ProvisioningError as e:
        await _callback_edit_or_answer(callback, f"❌ {e}")
        return
    if result.get("ok"):
        detail = (
            f"✅ {result.get('message')}\n"
            f"🔢 سفارش: {tx_id}\n"
            f"🧑‍💻 نام کاربری پنل: <code>{html.escape(str(result.get('panel_username') or '—'))}</code>"
        )
        text = await menu_service.text(
            "admin_order_approved_text",
            tx_id=str(tx_id), admin=html.escape(admin_name), result=detail,
        )
        await _callback_edit_or_answer(callback, text, None)
        try:
            await provisioning.edit_admin_order_messages(bot, tx_id, text, reply_markup=None)
        except Exception:
            pass
    else:
        text = (
            f"❌ {result.get('message')}\n"
            f"🔢 سفارش: {tx_id}\n"
            "سفارش در وضعیت «ناموفق» ثبت شد و به‌صورت خودکار تلاش مجدد می‌شود؛ "
            "از پنل وب یا دکمه «تلاش مجدد» می‌توانید فوراً دوباره امتحان کنید."
        )
        await _callback_edit_or_answer(callback, text, None)
        try:
            await provisioning.edit_admin_order_messages(bot, tx_id, text, reply_markup=None)
        except Exception:
            pass


@router.callback_query(ApprovePurchaseCallback.filter(), IsAdmin())
async def cb_approve_purchase(callback: CallbackQuery, callback_data: ApprovePurchaseCallback, bot: Bot):
    await _run_provision_action(callback, callback_data.tx_id, "approve", bot)


@router.callback_query(RetryProvisioningCallback.filter(), IsAdmin())
async def cb_retry_provisioning(callback: CallbackQuery, callback_data: RetryProvisioningCallback, bot: Bot):
    await _run_provision_action(callback, callback_data.tx_id, "retry", bot)


# ===================== عدم ارسال و بازگشت وجه به کیف پول =====================

def _refund_error_text(tx: dict | None) -> str | None:
    if not tx or tx.get("type") != "purchase":
        return "سفارش خرید یافت نشد."
    if tx.get("status") in ("delivered", "provisioned"):
        return "این سفارش تحویل داده شده و امکان بازگشت وجه وجود ندارد."
    if tx.get("status") == "cancelled" or tx.get("refunded_at") or tx.get("payment_state") == "refunded":
        return "این سفارش قبلاً لغو و مبلغ آن بازگردانده شده است."
    if tx.get("status") == "approved":
        return "این سفارش در حال پردازش است و فعلاً قابل بازگشت وجه نیست."
    return None


async def _refund_confirm_text(tx: dict) -> str:
    plan = await db.get_plan(tx["plan_key"]) if tx.get("plan_key") else None
    user = await db.get_user(int(tx["user_id"])) or {}
    username = f"@{user.get('username')}" if user.get("username") else "ندارد"
    return await menu_service.text(
        "admin_refund_confirm_text",
        tx_id=str(tx["id"]),
        user_id=str(tx["user_id"]),
        username=html.escape(username),
        plan_title=html.escape(str((plan or {}).get("title") or tx.get("plan_key") or "")),
        amount=html.escape(format_toman(int(tx.get("amount") or 0))),
    )


async def _restore_admin_order_message(tx: dict):
    """بازسازی متن/دکمه‌های اعلان ادمین هنگام انصراف از تاییدیه بازگشت وجه."""
    tx_id = int(tx["id"])
    refund_label = await menu_service.get_template("btn_refund_action")
    status = tx.get("status")
    if status == "awaiting_delivery":
        text = await services.build_new_purchase_admin_text(tx)
        return text, get_send_config_kb(tx_id, refund_label=refund_label)
    if status == "failed":
        plan = await db.get_plan(tx["plan_key"]) if tx.get("plan_key") else None
        record = await db.get_service_by_transaction(tx_id) or {}
        error = html.escape(str(record.get("last_error") or "خطای نامشخص"))
        panel_username = html.escape(str(record.get("panel_username") or ""))
        plan_title = html.escape(str((plan or {}).get("title") or tx.get("plan_key") or ""))
        if str(tx.get("approval_mode") or "").lower() == "auto":
            user = await db.get_user(int(tx["user_id"])) or {}
            username = f"@{user.get('username')}" if user.get("username") else "ندارد"
            text = await menu_service.text(
                "admin_auto_approved_failed_text",
                tx_id=str(tx_id), user_id=str(tx["user_id"]),
                username=html.escape(username), plan_title=plan_title,
                amount=html.escape(format_toman(int(tx.get("amount") or 0))),
                panel_username=panel_username, error=error,
            )
        else:
            text = await menu_service.text(
                "admin_provisioning_failed_text",
                tx_id=str(tx_id), user_id=str(tx["user_id"]),
                plan_title=plan_title, panel_username=panel_username, error=error,
            )
        return text, get_retry_provisioning_kb(tx_id, refund_label=refund_label)
    return "وضعیت این سفارش تغییر کرده است.", None


@router.callback_query(RefundPurchaseCallback.filter(), IsAdmin())
async def cb_refund_purchase_start(callback: CallbackQuery, callback_data: RefundPurchaseCallback,
                                  state: FSMContext):
    tx_id = int(callback_data.tx_id)
    tx = await db.get_transaction(tx_id)
    err = _refund_error_text(tx)
    if err:
        await callback.answer(err, show_alert=True)
        if tx and tx.get("type") == "purchase" and (
            tx.get("status") in ("delivered", "provisioned", "cancelled")
            or tx.get("refunded_at") or tx.get("payment_state") == "refunded"
        ):
            await _callback_edit_or_answer(callback, f"❌ {err}", None)
        return
    await state.clear()
    confirm_text = await _refund_confirm_text(tx)
    confirm_label = await menu_service.get_template("btn_refund_confirm")
    reason_label = await menu_service.get_template("btn_refund_reason")
    cancel_label = await menu_service.get_template("btn_refund_cancel")
    markup = get_refund_confirm_kb(
        tx_id, confirm_label=confirm_label, reason_label=reason_label,
        cancel_label=cancel_label,
    )
    await _callback_edit_or_answer(callback, confirm_text, markup)
    await callback.answer("برای جلوگیری از اشتباه، تایید کنید.")


@router.callback_query(RefundDecisionCallback.filter(), IsAdmin())
async def cb_refund_decision(callback: CallbackQuery, callback_data: RefundDecisionCallback,
                            bot: Bot, state: FSMContext):
    tx_id = int(callback_data.tx_id)
    action = str(callback_data.action or "").strip().lower()
    if action == "cancel":
        await state.clear()
        tx = await db.get_transaction(tx_id)
        if tx and tx.get("type") == "purchase":
            text, markup = await _restore_admin_order_message(tx)
            await _callback_edit_or_answer(callback, text, markup)
        else:
            await _callback_edit_or_answer(callback, "عملیات بازگشت وجه لغو شد.", None)
        await callback.answer("لغو شد.")
        return
    if action == "reason":
        tx = await db.get_transaction(tx_id)
        err = _refund_error_text(tx)
        if err:
            await callback.answer(err, show_alert=True)
            return
        chat_id = message_id = None
        msg = getattr(callback, "message", None)
        if msg is not None:
            chat_id = getattr(getattr(msg, "chat", None), "id", None)
            message_id = getattr(msg, "message_id", None)
        if chat_id is None:
            chat_id = getattr(getattr(callback, "from_user", None), "id", None)
        await state.set_state(AdminRefundStates.waiting_reason)
        await state.update_data(tx_id=tx_id, refund_chat_id=chat_id, refund_message_id=message_id)
        prompt = await menu_service.text("admin_refund_reason_prompt_text", tx_id=str(tx_id))
        cancel_label = await menu_service.get_template("btn_refund_cancel")
        await _callback_edit_or_answer(callback, prompt, get_refund_cancel_kb(tx_id, cancel_label))
        await callback.answer()
        return
    if action != "confirm":
        await callback.answer("عملیات نامعتبر است.", show_alert=True)
        return
    await state.clear()
    admin_name, _admin_id = _callback_admin_identity(callback)
    try:
        result = await services.refund_order_to_wallet(
            bot, tx_id, admin_username=admin_name, reason=None,
        )
    except services.RefundError as exc:
        await callback.answer(str(exc), show_alert=True)
        # دکمه‌های تاییدیه را حذف کن تا ادمین دوباره روی سفارش بسته/لغوشده کلیک نکند
        await _callback_edit_or_answer(callback, f"❌ {exc}", None)
        return
    final_text = str(result.get("admin_text") or "✅ بازگشت وجه انجام شد.")
    await _callback_edit_or_answer(callback, final_text, None)
    await callback.answer("✅ بازگشت وجه انجام شد و پیام برای کاربر ارسال شد.")


@router.message(AdminRefundStates.waiting_reason, F.text, IsAdmin())
async def process_refund_reason(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    tx_id = data.get("tx_id")
    await state.clear()
    if not tx_id:
        await message.answer("❌ سفارش مشخص نیست.")
        return
    raw = (message.text or "").strip()
    reason = None if (not raw or raw.startswith("/")) else raw[:300]
    admin_name, _admin_id = _callback_admin_identity(SimpleCallback(message))
    try:
        result = await services.refund_order_to_wallet(
            bot, int(tx_id), admin_username=admin_name, reason=reason,
        )
    except services.RefundError as exc:
        chat_id = data.get("refund_chat_id")
        message_id = data.get("refund_message_id")
        if chat_id and message_id:
            try:
                await bot.edit_message_text(
                    chat_id=int(chat_id), message_id=int(message_id), text=f"❌ {exc}",
                )
            except Exception:
                pass
        await message.answer(f"❌ {exc}")
        return
    final_text = str(result.get("admin_text") or "✅ بازگشت وجه انجام شد.")
    chat_id = data.get("refund_chat_id")
    message_id = data.get("refund_message_id")
    if chat_id and message_id:
        try:
            await bot.edit_message_text(
                chat_id=int(chat_id), message_id=int(message_id), text=final_text,
            )
        except Exception:
            pass
    await message.answer("✅ بازگشت وجه انجام شد و پیام برای کاربر ارسال شد.")


class SimpleCallback:
    """پوشش سبک برای استفاده از نام کاربر در هندلرهای پیام ادمین."""

    def __init__(self, message: Message):
        self.from_user = getattr(message, "from_user", None)
        self.message = message


@router.message(AdminRefundStates.waiting_reason, IsAdmin())
async def process_refund_reason_invalid(message: Message):
    await message.answer(
        "📝 لطفاً دلیل را به‌صورت متن ارسال کنید یا از دکمه انصراف / دستور /cancel استفاده کنید."
    )


# ===================== ارسال کانفیگ توسط ادمین =====================

@router.callback_query(SendConfigCallback.filter(), IsAdmin())
async def cb_admin_send_config_start(callback: CallbackQuery, callback_data: SendConfigCallback, state: FSMContext):
    await state.update_data(tx_id=callback_data.tx_id)
    await state.set_state(AdminConfigStates.waiting_config_text)
    await callback.message.answer(
        f"✍️ لطفاً متن کانفیگ را برای تراکنش شماره {callback_data.tx_id} ارسال کنید:"
    )
    await callback.answer()


@router.message(AdminConfigStates.waiting_config_text, IsAdmin())
async def process_admin_config_text(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    tx_id = data.get("tx_id")

    try:
        await services.deliver_config(bot, tx_id, message.text)
        await message.answer("✅ کانفیگ با موفقیت برای کاربر ارسال شد.")
    except services.ServiceError as e:
        await message.answer(f"❌ {e}")

    await state.clear()

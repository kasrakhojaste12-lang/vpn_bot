# -*- coding: utf-8 -*-
"""
هندلرهای مربوط به:
- خرید سرویس (کسر از کیف پول)
- تمدید سرویس
- ارسال کانفیگ توسط ادمین (تحویل دستی)
"""
import html
import uuid

from aiogram import Router, F, Bot
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message, InlineKeyboardButton, InlineKeyboardMarkup

import custom_volume
import database as db
import discounts
import menu_service
from config import format_toman
from callback_data import (
    PlanCallback, ConfirmPurchaseCallback, SendConfigCallback, MyServiceRenewCallback,
    EndedServiceCallback,
    ServiceCategoryCallback, ApprovePurchaseCallback, RetryProvisioningCallback,
    RefundPurchaseCallback, RefundDecisionCallback,
    DiscountApplyCallback, DiscountRemoveCallback, DiscountBackCallback,
    PurchaseCancelCallback, ResumePurchaseCallback,
)
from handlers.admin_input import bind_prompt, matches_prompt
from handlers.dynamic_handlers import (
    _release_purchase_draft,
    render_legacy_menu_view,
    render_target_view,
)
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

async def _clear_purchase_state(state: FSMContext, user_id: int) -> None:
    await discounts.release_from_state(state, user_id)
    await state.clear()


async def _active_draft(callback: CallbackQuery, state: FSMContext, step,
                        *, plan_key=None, token=None) -> dict | None:
    data = await state.get_data()
    message = callback.message
    if (message and await state.get_state() == step.state
            and data.get("confirm_chat_id") == message.chat.id
            and data.get("confirm_message_id") == message.message_id
            and (plan_key is None or data.get("plan_key") == plan_key)
            and (token is None or data.get("token") == token)):
        return data
    await callback.answer("این درخواست منقضی شده است. لطفاً دوباره انتخاب کنید.", show_alert=True)
    return None


async def _sync_pending_quote(user_id: int, plan: dict, discount: dict | None,
                              balance: int) -> None:
    """اگر خرید معلقی برای همین پلن وجود دارد، کد تخفیف/کمبود آن را با صفحه جدید همگام کن."""
    try:
        pending = await db.get_pending_purchase(int(user_id))
    except Exception:
        return
    if not pending or pending.get("plan_key") != str(plan.get("plan_key") or ""):
        return
    is_custom = custom_volume.is_custom_plan(plan)
    if is_custom:
        try:
            pending_volume = int(pending.get("custom_volume_gb") or 0)
            plan_volume = int(plan.get("volume_gb") or 0)
        except (TypeError, ValueError):
            pending_volume, plan_volume = 0, -1
        if pending_volume != plan_volume:
            return
    price = int(discount["final_amount"]) if discount else int(plan.get("price") or 0)
    shortage = max(price - int(balance or 0), 0)
    try:
        kwargs = dict(
            set_discount_code=True,
            discount_code=(discount.get("code") if discount else None),
            shortage_amount=shortage,
        )
        if is_custom:
            kwargs.update(
                set_custom_fields=True,
                custom_volume_gb=int(plan.get("volume_gb") or 0),
                custom_price_per_gb=int(plan.get("price_per_gb") or 0),
                custom_price=int(plan.get("price") or 0),
            )
        await db.update_pending_purchase(int(user_id), **kwargs)
    except Exception:
        pass


async def _show_quote(bot: Bot, state: FSMContext, user_id: int, plan: dict,
                      chat_id: int, message_id: int | None, *, discount=None, renewal=None):
    # The button identifies this exact quote, never just the plan. A restart
    # invalidates outstanding screens rather than reconstructing an order.
    token = uuid.uuid4().hex
    balance = (await db.get_wallet_summary(user_id))["available"]
    if renewal is not None:
        name = html.escape(renewal["account"])
        duration = await menu_service.plan_duration_text(plan)
        text = (f"♻️ تمدید سرویس {name}\n📦 {html.escape(plan['title'])} - {duration}\n"
                f"💵 مبلغ تمدید: {format_toman(plan['price'])}\n💰 قابل‌استفاده: {format_toman(balance)}")
        markup = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="✅ تأیید و پرداخت تمدید",
                                  callback_data=ConfirmPurchaseCallback(key=token).pack())],
            [InlineKeyboardButton(text=await menu_service.get_template("btn_back"), callback_data="menu_renew")],
        ])
    else:
        discount = discount if isinstance(discount, dict) else None
        text, markup = await menu_service.confirm_purchase_view(plan, balance, token, discount=discount)
    try:
        if not chat_id or not message_id:
            raise RuntimeError("missing confirm message")
        await bot.edit_message_text(chat_id=chat_id, message_id=message_id, text=text, reply_markup=markup)
    except Exception:
        try:
            sent = await bot.send_message(chat_id or user_id, text, reply_markup=markup)
            message_id = sent.message_id
        except Exception:
            await state.clear()
            await discounts.release_discount_dict(discount, user_id)
            raise
    data = {
        "confirm_chat_id": chat_id or user_id, "confirm_message_id": message_id, "token": token,
        "plan_key": plan["plan_key"], "plan": plan, "discount": discount,
        "renewal": renewal,
    }
    await state.set_data(data)
    await state.set_state(PurchaseStates.renew if renewal else PurchaseStates.confirm)
    if renewal is None:
        await _sync_pending_quote(user_id, plan, discount, balance)


async def _show_shortage(bot: Bot, state: FSMContext, user_id: int, plan: dict,
                         chat_id: int, message_id: int | None, *,
                         discount=None, balance: int = 0, shortage: int = 0):
    """نمایش صفحه کمبود موجودی، ثبت خرید معلق و غیرفعال‌کردن دکمه تأیید قبلی.

    رزرو کد تخفیف آزاد می‌شود (سفارشی ثبت نشده) اما کد در خرید معلق ذخیره می‌ماند تا
    هنگام ادامه پس از شارژ، دوباره اعتبارسنجی و رزرو شود.
    """
    token = uuid.uuid4().hex
    balance = int(balance or 0)
    shortage = max(0, int(shortage or 0))
    if discount:
        await discounts.release_discount_dict(discount, user_id)
    is_custom = custom_volume.is_custom_plan(plan)
    pending = await db.upsert_pending_purchase(
        int(user_id), str(plan["plan_key"]),
        discount_code=(discount.get("code") if discount else None),
        shortage_amount=shortage, checkout_token=token,
        custom_volume_gb=(int(plan.get("volume_gb") or 0) if is_custom else None),
        custom_price_per_gb=(int(plan.get("price_per_gb") or 0) if is_custom else None),
        custom_price=(int(plan.get("price") or 0) if is_custom else None),
    )
    pending_id = int(pending["id"])
    text, markup = await menu_service.purchase_shortage_view(
        plan, balance, token, shortage, discount=discount, pending_id=pending_id,
    )
    chat_id = chat_id or user_id
    try:
        if not message_id:
            raise RuntimeError("missing confirm message")
        await bot.edit_message_text(chat_id=chat_id, message_id=message_id, text=text, reply_markup=markup)
    except Exception:
        try:
            sent = await bot.send_message(chat_id, text, reply_markup=markup)
            message_id = sent.message_id
            chat_id = int(sent.chat.id) if getattr(sent, "chat", None) else chat_id
        except Exception:
            await state.clear()
            await discounts.release_discount_dict(discount, user_id)
            raise
    await state.set_data({
        "confirm_chat_id": chat_id, "confirm_message_id": message_id, "token": token,
        "plan_key": plan["plan_key"], "plan": plan, "discount": discount,
        "renewal": None, "shortage": True, "pending_id": pending_id,
    })
    await state.set_state(PurchaseStates.confirm)
    return pending, token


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
    # شروع انتخاب/خرید جدید، خرید معلق قبلی را باطل می‌کند
    await db.clear_pending_purchase(callback.from_user.id)
    await _show_quote(callback.bot, state, callback.from_user.id, plan,
                      callback.message.chat.id, callback.message.message_id)
    await callback.answer()


# ===================== کد تخفیف در صفحه تأیید خرید =====================

@router.callback_query(DiscountApplyCallback.filter())
async def cb_discount_apply(callback: CallbackQuery, callback_data: DiscountApplyCallback,
                            state: FSMContext):
    plan_key = callback_data.plan_key
    draft = await _active_draft(callback, state, PurchaseStates.confirm, plan_key=plan_key)
    if not draft:
        return
    plan = draft["plan"]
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
    await callback.message.edit_text(prompt, reply_markup=markup)
    await state.set_state(PurchaseStates.waiting_discount_code)
    await callback.answer()


@router.callback_query(DiscountBackCallback.filter())
async def cb_discount_back(callback: CallbackQuery, callback_data: DiscountBackCallback,
                           state: FSMContext, bot: Bot):
    draft = await _active_draft(callback, state, PurchaseStates.waiting_discount_code,
                                plan_key=callback_data.plan_key)
    if not draft:
        return
    await _show_quote(bot, state, callback.from_user.id, draft["plan"], draft["confirm_chat_id"],
                      draft["confirm_message_id"], discount=draft.get("discount"))
    await callback.answer()


@router.callback_query(DiscountRemoveCallback.filter())
async def cb_discount_remove(callback: CallbackQuery, callback_data: DiscountRemoveCallback,
                             state: FSMContext, bot: Bot):
    draft = await _active_draft(callback, state, PurchaseStates.confirm, plan_key=callback_data.plan_key)
    if not draft:
        return
    await discounts.release_discount_dict(draft.get("discount"), callback.from_user.id)
    await _show_quote(bot, state, callback.from_user.id, draft["plan"], draft["confirm_chat_id"],
                      draft["confirm_message_id"])
    await callback.answer(str(await menu_service.text("discount_removed_text")))


async def _process_discount_code_input(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    plan = data.get("plan")
    if custom_volume.is_custom_plan(plan):
        current = await custom_volume.plan_is_current(plan)
    else:
        current = bool(plan) and await db.get_plan(plan["plan_key"]) == plan
    if not plan or not current:
        await _clear_purchase_state(state, message.from_user.id)
        await message.answer("مشخصات پلن تغییر کرده است. لطفاً دوباره انتخاب کنید.")
        return
    existing = data.get("discount")
    result = await discounts.apply_discount(
        message.from_user.id, message.text or "", plan, existing_discount=existing,
    )
    if not result.get("ok"):
        await message.answer(await discounts.error_message(result.get("error") or "not_found"))
        return

    await _show_quote(bot, state, message.from_user.id, plan, data["confirm_chat_id"],
                      data["confirm_message_id"], discount=result["discount"])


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
    user_id = callback.from_user.id
    renewing = await state.get_state() == PurchaseStates.renew.state
    step = PurchaseStates.renew if renewing else PurchaseStates.confirm
    draft = await _active_draft(callback, state, step, token=callback_data.key)
    if not draft:
        return
    plan = draft["plan"]
    discount = draft.get("discount")
    kind = "renew" if renewing else "purchase"
    expected = discount["final_amount"] if discount else plan["price"]
    kwargs = dict(expected_amount=expected, expected_plan=plan,
                  idempotency_key=f"bot-{kind}:{draft['token']}")
    try:
        if renewing:
            result = await services.renew_plan_detailed(
                bot, user_id, draft["renewal"]["tx_id"], callback.from_user.username, **kwargs,
            )
        else:
            if custom_volume.is_custom_plan(plan):
                kwargs["custom_volume_gb"] = int(plan.get("volume_gb") or 0)
            result = await services.buy_plan_detailed(
                bot, user_id, plan["plan_key"], callback.from_user.username, discount=discount, **kwargs,
            )
    except services.InsufficientBalance as exc:
        if renewing:
            await _clear_purchase_state(state, user_id)
            text = await menu_service.text(
                "renew_insufficient_text",
                balance=format_toman(exc.balance), plan_price=format_toman(expected),
            )
        else:
            # موجودی کافی نیست: هیچ سفارشی ثبت نمی‌شود؛ همان پیام به صفحه کمبود
            # موجودی تبدیل می‌شود و دکمه پرداخت با دکمه شارژ کیف پول عوض می‌شود.
            available = max(0, int(exc.balance))
            final_price = int(expected)
            shortage = max(final_price - available, 0)
            if shortage <= 0:
                shortage = 1
            chat_id = callback.message.chat.id if callback.message else user_id
            message_id = callback.message.message_id if callback.message else None
            await _show_shortage(
                bot, state, user_id, plan, chat_id, message_id,
                discount=discount, balance=available, shortage=shortage,
            )
            await callback.answer()
            return
    except services.ServiceError as exc:
        await _clear_purchase_state(state, user_id)
        error = await discounts.error_message(exc.error_code) if isinstance(exc, services.DiscountError) else str(exc)
        await callback.answer(error, show_alert=True)
        await callback.message.edit_text(error, reply_markup=await menu_service.back_to_main_markup())
        return
    else:
        await state.clear()
        await db.clear_pending_purchase(user_id)
        if result["duplicate"]:
            await callback.answer("این سفارش قبلاً ثبت شده است.")
            return
        status = result["status"]
        if status in ("provisioned", "delivered"):
            key = f"{kind}_instant_success_text"
        elif status == "awaiting_delivery":
            key = f"{kind}_success_text"
        else:
            key = f"{kind}_instant_pending_text"
        text = await menu_service.text(key, tx_id=result["tx_id"])
    await callback.message.edit_text(text, reply_markup=await menu_service.back_to_main_markup())
    await callback.answer()


@router.callback_query(PurchaseCancelCallback.filter())
async def cb_purchase_cancel(callback: CallbackQuery, callback_data: PurchaseCancelCallback,
                             state: FSMContext, bot: Bot):
    """انصراف از صفحه تأیید خرید یا کمبود موجودی: پاک‌کردن کامل خرید معلق/رزروها."""
    uid = int(callback.from_user.id)
    data: dict = {}
    try:
        data = await state.get_data()
    except Exception:
        data = {}
    token = data.get("token") if isinstance(data, dict) else None
    kind = "renew" if isinstance(data, dict) and data.get("renewal") else "purchase"
    await _clear_purchase_state(state, uid)
    await db.clear_pending_purchase(uid)
    if token:
        try:
            await db.abandon_checkout(uid, f"bot-{kind}:{token}")
        except Exception:
            pass
    target = int(callback_data.target_id or 0)
    first_name = callback.from_user.first_name or ""
    text, markup = await render_target_view(target, first_name, uid, bot)
    if callback.message is not None:
        await callback.message.edit_text(text, reply_markup=markup)
    await callback.answer()


@router.callback_query(ResumePurchaseCallback.filter())
async def cb_resume_purchase(callback: CallbackQuery, callback_data: ResumePurchaseCallback,
                             state: FSMContext, bot: Bot):
    """ادامه خرید معلق پس از تایید شارژ کیف پول (اعتبارسنجی دوباره کد تخفیف)."""
    uid = int(callback.from_user.id)
    pending = await db.get_pending_purchase_by_id(int(callback_data.pending_id), uid)
    if not pending:
        await callback.answer(str(await menu_service.text("pending_purchase_expired_text")), show_alert=True)
        return
    notice_text = None
    if pending["plan_key"] == custom_volume.CUSTOM_PLAN_KEY:
        volume = await custom_volume.pending_volume(pending)
        settings = await custom_volume.get_settings()
        if volume is None:
            await db.clear_pending_purchase(uid)
            await callback.answer(str(await menu_service.text("pending_plan_unavailable_text")), show_alert=True)
            return
        if not settings.get("enabled"):
            await db.clear_pending_purchase(uid)
            await callback.answer(await custom_volume.disabled_text(), show_alert=True)
            return
        plan = await custom_volume.plan_for_volume(volume, settings=settings)
        if not plan:
            await db.clear_pending_purchase(uid)
            await callback.answer(str(await menu_service.text("pending_plan_unavailable_text")), show_alert=True)
            return
        try:
            old_price = int(pending.get("custom_price") or 0)
            old_ppg = int(pending.get("custom_price_per_gb") or 0)
        except (TypeError, ValueError):
            old_price, old_ppg = 0, 0
        if old_price > 0 and (
            old_price != int(plan["price"])
            or (old_ppg > 0 and old_ppg != int(plan["price_per_gb"]))
        ):
            notice_text = await custom_volume.price_changed_text(plan, old_price=old_price)
    else:
        plan = await db.get_plan(pending["plan_key"])
        if not plan:
            await db.clear_pending_purchase(uid)
            await callback.answer(str(await menu_service.text("pending_plan_unavailable_text")), show_alert=True)
            return

    await _clear_purchase_state(state, uid)
    if notice_text:
        try:
            await bot.send_message(uid, notice_text)
        except Exception:
            pass
    discount = None
    discount_error = None
    code = (pending.get("discount_code") or "").strip()
    if code:
        result = await discounts.apply_discount(uid, code, plan)
        if result.get("ok"):
            discount = result["discount"]
        else:
            discount_error = await discounts.error_message(result.get("error") or "not_found")
            await db.update_pending_purchase(uid, set_discount_code=True, discount_code=None)

    balance = (await db.get_wallet_summary(uid))["available"]
    final_price = int(discount["final_amount"]) if discount else int(plan["price"])
    chat_id = callback.message.chat.id if callback.message is not None else uid
    message_id = callback.message.message_id if callback.message is not None else None
    if int(balance) >= final_price:
        await _show_quote(bot, state, uid, plan, chat_id, message_id, discount=discount)
    else:
        shortage = max(final_price - int(balance), 0)
        await _show_shortage(
            bot, state, uid, plan, chat_id, message_id,
            discount=discount, balance=int(balance), shortage=shortage,
        )
    if discount_error:
        await callback.answer(discount_error, show_alert=True)
    else:
        await callback.answer()


# ===================== تمدید سرویس =====================

@router.callback_query(F.data == "menu_renew")
async def cb_renew_list(callback: CallbackQuery, state: FSMContext):
    from aiogram.utils.keyboard import InlineKeyboardBuilder

    uid = callback.from_user.id
    await _clear_purchase_state(state, uid)
    await db.clear_pending_purchase(uid)
    # Panel rows are sorted by application, not order creation: a late retry
    # can be the newest renewal even when it has a smaller transaction ID.
    accounts = {}
    for row in await db.list_provisioned_services(uid):
        accounts.setdefault(row["panel_username"], (row["transaction_id"], row["plan_key"]))
    for order in await db.get_user_purchases(uid):
        if order["status"] == "delivered":
            accounts[f"#{order['id']}"] = (order["id"], order["plan_key"])
    plans = await db.get_all_plans()
    builder = InlineKeyboardBuilder()
    for account, (tx_id, plan_key) in accounts.items():
        plan = plans.get(plan_key)
        if plan is None and plan_key == custom_volume.CUSTOM_PLAN_KEY:
            plan = await custom_volume.renewal_plan_for_tx(await db.get_transaction(tx_id))
        if plan:
            builder.button(text=f"♻️ {account} — {plan['title']} — {format_toman(plan['price'])}",
                           callback_data=MyServiceRenewCallback(tx_id=tx_id).pack())
    if not builder.export():
        await callback.message.edit_text(await menu_service.text("renew_empty_text"),
                                         reply_markup=await menu_service.back_to_main_markup())
    else:
        builder.button(text=await menu_service.get_template("btn_back"), callback_data="back_to_main")
        builder.adjust(1)
        await callback.message.edit_text(await menu_service.text("renew_select_text"),
                                         reply_markup=builder.as_markup())
    await callback.answer()


async def _show_renewal(callback: CallbackQuery, state: FSMContext, tx_id: int, *, require_service=False):
    uid = callback.from_user.id
    tx = await db.get_transaction(tx_id)
    service = await db.get_service_by_transaction(tx_id)
    if (not tx or tx["user_id"] != uid or tx["type"] != "purchase"
            or tx["status"] not in ("delivered", "provisioned") or not tx.get("plan_key")
            or (require_service and not service) or (service and service["user_id"] != uid)):
        await callback.answer("سرویس یافت نشد.", show_alert=True)
        return
    if tx["plan_key"] == custom_volume.CUSTOM_PLAN_KEY:
        plan = await custom_volume.renewal_plan_for_tx(tx)
    else:
        plan = await db.get_plan(tx["plan_key"])
    if not plan:
        await callback.answer("این پلن دیگر برای تمدید موجود نیست.", show_alert=True)
        return
    await _clear_purchase_state(state, uid)
    await db.clear_pending_purchase(uid)
    account = (service or {}).get("panel_username") or f"#{tx_id}"
    await _show_quote(callback.bot, state, uid, plan, callback.message.chat.id, callback.message.message_id,
                      renewal={"tx_id": tx_id, "account": account})
    await callback.answer()


@router.callback_query(MyServiceRenewCallback.filter())
async def cb_renew_selected(callback: CallbackQuery, callback_data: MyServiceRenewCallback, state: FSMContext):
    await _show_renewal(callback, state, callback_data.tx_id)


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
        await _show_renewal(callback, state, service_id, require_service=True)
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


async def _callback_edit_or_answer(callback: CallbackQuery, text: str, reply_markup=None):
    """ویرایش پیام اصلی اعلان؛ اگر ممکن نبود (یا در تست‌ها پیام ساده باشد) پیام جدید می‌فرستد."""
    message = getattr(callback, "message", None)
    if message is None:
        return
    if hasattr(message, "edit_text"):
        try:
            await message.edit_text(text, reply_markup=reply_markup)
            return message
        except Exception:
            pass
    try:
        if reply_markup is None:
            return await message.answer(text)
        return await message.answer(text, reply_markup=reply_markup)
    except Exception:
        return None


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
        await _callback_edit_or_answer(callback, f"❌ {html.escape(str(e))}", await _recovery_markup(tx_id))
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
        text = f"❌ {html.escape(str(result.get('message')))}\n🔢 سفارش: {tx_id}"
        await _callback_edit_or_answer(callback, text, await _recovery_markup(tx_id))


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
    if tx.get("status") in ("approved", "delivering", "delivery_uncertain"):
        return "این سفارش در حال پردازش است و فعلاً قابل بازگشت وجه نیست."
    return None


async def _refund_confirm_text(tx: dict) -> str:
    plan = await db.get_order_plan(tx)
    user = await db.get_user(int(tx["user_id"])) or {}
    username = f"@{user.get('username')}" if user.get("username") else "ندارد"
    return await menu_service.text(
        "admin_refund_confirm_text",
        tx_id=str(tx["id"]),
        user_id=str(tx["user_id"]),
        username=html.escape(username),
        plan_title=html.escape(str((plan or {}).get("title") or tx.get("plan_key") or "")),
        amount=format_toman(0 if tx.get("payment_state") == "released" else tx["amount"]),
    )


async def _recovery_markup(tx_id: int):
    tx = await db.get_transaction(tx_id)
    if tx and tx["status"] in ("failed", "refund_pending", "awaiting_delivery"):
        _, markup = await _restore_admin_order_message(tx)
        return markup
    return None


async def _restore_admin_order_message(tx: dict):
    """بازسازی متن/دکمه‌های اعلان ادمین هنگام انصراف از تاییدیه بازگشت وجه."""
    tx_id = int(tx["id"])
    refund_label = await menu_service.get_template("btn_refund_action")
    status = tx.get("status")
    if status == "refund_pending":
        button = InlineKeyboardButton(text="🔁 تلاش مجدد بازگشت وجه",
                                      callback_data=RefundPurchaseCallback(tx_id=tx_id).pack())
        return f"سفارش #{tx_id} در انتظار تکمیل بازگشت وجه است.", InlineKeyboardMarkup(inline_keyboard=[[button]])
    if status == "awaiting_delivery":
        text = await services.build_new_purchase_admin_text(tx)
        return text, get_send_config_kb(tx_id, refund_label=refund_label)
    if status == "failed":
        plan = await db.get_order_plan(tx)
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
    await _release_purchase_draft(callback, state)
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
        if (await state.get_state() == AdminRefundStates.waiting_reason.state
                and (await state.get_data()).get("tx_id") == tx_id):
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
        prompt = await menu_service.text("admin_refund_reason_prompt_text", tx_id=str(tx_id))
        cancel_label = await menu_service.get_template("btn_refund_cancel")
        msg = await _callback_edit_or_answer(callback, prompt, get_refund_cancel_kb(tx_id, cancel_label))
        if not getattr(msg, "message_id", None):
            await callback.answer("نمایش درخواست ناموفق بود، دوباره تلاش کنید.", show_alert=True)
            return
        await bind_prompt(state, AdminRefundStates.waiting_reason, msg, tx_id=tx_id,
                          refund_chat_id=msg.chat.id, refund_message_id=msg.message_id)
        await callback.answer()
        return
    if action != "confirm":
        await callback.answer("عملیات نامعتبر است.", show_alert=True)
        return
    if (await state.get_state() == AdminRefundStates.waiting_reason.state
            and (await state.get_data()).get("tx_id") == tx_id):
        await state.clear()
    admin_name, _admin_id = _callback_admin_identity(callback)
    try:
        result = await services.refund_order_to_wallet(
            bot, tx_id, admin_username=admin_name, reason=None,
        )
    except services.RefundError as exc:
        await callback.answer(str(exc), show_alert=True)
        # دکمه‌های تاییدیه را حذف کن تا ادمین دوباره روی سفارش بسته/لغوشده کلیک نکند
        await _callback_edit_or_answer(callback, f"❌ {html.escape(str(exc))}", await _recovery_markup(tx_id))
        return
    final_text = str(result.get("admin_text") or "✅ بازگشت وجه انجام شد.")
    await _callback_edit_or_answer(callback, final_text, None)
    await callback.answer(_refund_status(result))


def _refund_status(result):
    if result["customer_notified"]:
        return "✅ سفارش لغو شد و پیام برای کاربر ارسال شد."
    return "⚠️ سفارش لغو شد ولی ارسال پیام برای کاربر ناموفق بود."


@router.message(AdminRefundStates.waiting_reason, F.text, IsAdmin())
async def process_refund_reason(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    if not await matches_prompt(message, data):
        return
    tx_id = data.get("tx_id")
    await state.clear()
    if not tx_id:
        await message.answer("❌ سفارش مشخص نیست.")
        return
    raw = (message.text or "").strip()
    reason = raw[:300] or None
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
                    chat_id=int(chat_id), message_id=int(message_id), text=f"❌ {html.escape(str(exc))}",
                    reply_markup=await _recovery_markup(int(tx_id)),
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
    await message.answer(_refund_status(result))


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
    tx = await db.get_transaction(callback_data.tx_id)
    if not tx or tx["type"] != "purchase" or tx["status"] != "awaiting_delivery":
        await callback.answer("این سفارش قابل تحویل دستی نیست.", show_alert=True)
        return
    sent = await callback.message.answer(
        f"✍️ لطفاً متن کانفیگ را برای تراکنش شماره {callback_data.tx_id} ارسال کنید:"
    )
    await bind_prompt(state, AdminConfigStates.waiting_config_text, sent, tx_id=callback_data.tx_id)
    await callback.answer()


@router.message(AdminConfigStates.waiting_config_text, IsAdmin())
async def process_admin_config_text(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    if not await matches_prompt(message, data):
        return
    tx_id = data.get("tx_id")

    try:
        await services.deliver_config(bot, tx_id, message.text)
        await message.answer("✅ کانفیگ با موفقیت برای کاربر ارسال شد.")
    except services.ServiceError as e:
        await message.answer(f"❌ {e}")

    await state.clear()

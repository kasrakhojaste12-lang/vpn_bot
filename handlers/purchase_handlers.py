# -*- coding: utf-8 -*-
"""
هندلرهای مربوط به:
- خرید سرویس (کسر از کیف پول)
- تمدید سرویس
- ارسال کانفیگ توسط ادمین (تحویل دستی)
"""
from aiogram import Router, F, Bot
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

import database as db
from config import PLANS, format_toman
from callback_data import PlanCallback, ConfirmPurchaseCallback, SendConfigCallback, MyServiceRenewCallback, ServiceCategoryCallback
from keyboards.plans_kb import get_plans_kb, get_confirm_purchase_kb, get_service_categories_kb, get_category_plans_kb
from keyboards.main_menu import get_back_to_menu_kb
from states import AdminConfigStates
from filters import IsAdmin
import services

router = Router(name="purchase_handlers")


# ===================== نمایش دسته‌بندی‌های سرویس =====================

@router.callback_query(F.data == "menu_buy")
async def cb_show_plans(callback: CallbackQuery):
    text = "دسته بندی سرویس مورد نظرت رو انتخاب کن."
    await callback.message.edit_text(text, reply_markup=get_service_categories_kb())
    await callback.answer()


@router.callback_query(ServiceCategoryCallback.filter())
async def cb_service_category(callback: CallbackQuery, callback_data: ServiceCategoryCallback):
    category = callback_data.category
    titles = {
        "unlimited": "نامگذاری",
        "volume": "حجمی",
        "special": "پیشنهاد ویژه",
    }
    text = f"دسته‌بندی: {titles.get(category, category)}\nیک پلن را انتخاب کنید:"
    await callback.message.edit_text(text, reply_markup=get_category_plans_kb(category))
    await callback.answer()


# ===================== نمایش لیست پلن‌ها =====================

@router.callback_query(PlanCallback.filter())
async def cb_plan_selected(callback: CallbackQuery, callback_data: PlanCallback):
    plan = PLANS.get(callback_data.key)
    if not plan:
        await callback.answer("پلن یافت نشد.", show_alert=True)
        return

    user = await db.get_user(callback.from_user.id)
    balance = user["wallet_balance"] if user else 0

    text = (
        f"📦 پلن انتخابی: {plan['title']}\n"
        f"💵 قیمت: {format_toman(plan['price'])}\n"
        f"💰 موجودی فعلی کیف پول شما: {format_toman(balance)}\n\n"
        f"در صورت تایید، مبلغ فوق از کیف پول شما کسر می‌شود."
    )
    await callback.message.edit_text(text, reply_markup=get_confirm_purchase_kb(callback_data.key))
    await callback.answer()


# ===================== تایید نهایی خرید =====================

@router.callback_query(ConfirmPurchaseCallback.filter())
async def cb_confirm_purchase(callback: CallbackQuery, callback_data: ConfirmPurchaseCallback, bot: Bot):
    await _process_purchase(callback, callback_data.key, bot)


async def _process_purchase(callback: CallbackQuery, plan_key: str, bot: Bot):
    """خرید از کیف پول (منطق اصلی در services.buy_plan است)"""
    try:
        tx_id = await services.buy_plan(
            bot, callback.from_user.id, plan_key, callback.from_user.username
        )
    except services.InsufficientBalance as e:
        plan = PLANS[plan_key]
        await callback.message.edit_text(
            f"❌ موجودی کیف پول شما کافی نیست.\n"
            f"💰 موجودی فعلی: {format_toman(e.balance)}\n"
            f"💵 قیمت پلن: {format_toman(plan['price'])}\n\n"
            f"لطفاً ابتدا کیف پول خود را شارژ کنید.",
            reply_markup=get_back_to_menu_kb(),
        )
        await callback.answer()
        return
    except services.ServiceError as e:
        await callback.answer(str(e), show_alert=True)
        return

    await callback.message.edit_text(
        "✅ خرید شما با موفقیت ثبت شد!\n"
        f"🔢 شناسه سفارش: {tx_id}\n"
        "کانفیگ سرویس شما پس از بررسی توسط پشتیبانی، در همین ربات برایتان ارسال خواهد شد.\n"
        "لطفاً چند لحظه شکیبا باشید. 🙏",
        reply_markup=get_back_to_menu_kb(),
    )
    await callback.answer()


# ===================== تمدید سرویس =====================

@router.callback_query(F.data == "menu_renew")
async def cb_renew_list(callback: CallbackQuery):
    purchases = await db.get_user_purchases(callback.from_user.id)

    if not purchases:
        await callback.message.edit_text(
            "شما هیچ سرویس فعالی برای تمدید ندارید.\nابتدا یک سرویس خریداری کنید.",
            reply_markup=get_back_to_menu_kb(),
        )
        await callback.answer()
        return

    from aiogram.utils.keyboard import InlineKeyboardBuilder
    builder = InlineKeyboardBuilder()
    for p in purchases:
        plan = PLANS.get(p["plan_key"], {})
        title = plan.get("title", p["plan_key"])
        builder.button(
            text=f"♻️ تمدید {title}",
            callback_data=MyServiceRenewCallback(tx_id=p["id"]).pack(),
        )
    builder.button(text="🔙 بازگشت", callback_data="back_to_main")
    builder.adjust(1)

    await callback.message.edit_text("لطفاً سرویسی که می‌خواهید تمدید کنید را انتخاب نمایید:", reply_markup=builder.as_markup())
    await callback.answer()


@router.callback_query(MyServiceRenewCallback.filter())
async def cb_renew_selected(callback: CallbackQuery, callback_data: MyServiceRenewCallback, bot: Bot):
    # services.renew_plan مالکیت سرویس را بررسی می‌کند (هر کاربر فقط سرویس خودش)
    try:
        tx_id = await services.renew_plan(
            bot, callback.from_user.id, callback_data.tx_id, callback.from_user.username
        )
    except services.InsufficientBalance as e:
        await callback.message.edit_text(
            f"❌ موجودی کیف پول برای تمدید کافی نیست.\n"
            f"💰 موجودی فعلی: {format_toman(e.balance)}\n\n"
            f"لطفاً ابتدا کیف پول خود را شارژ کنید.",
            reply_markup=get_back_to_menu_kb(),
        )
        await callback.answer()
        return
    except services.ServiceError as e:
        await callback.answer(str(e), show_alert=True)
        return

    await callback.message.edit_text(
        "✅ تمدید سرویس با موفقیت ثبت شد!\n"
        f"🔢 شناسه سفارش: {tx_id}\n"
        "پس از بررسی توسط پشتیبانی، کانفیگ جدید برایتان ارسال خواهد شد. 🙏",
        reply_markup=get_back_to_menu_kb(),
    )
    await callback.answer()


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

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
from config import ADMIN_IDS, PLANS, format_toman
from callback_data import PlanCallback, ConfirmPurchaseCallback, SendConfigCallback, MyServiceRenewCallback
from keyboards.plans_kb import get_plans_kb, get_confirm_purchase_kb
from keyboards.main_menu import get_back_to_menu_kb
from keyboards.admin_kb import get_send_config_kb
from states import AdminConfigStates

router = Router(name="purchase_handlers")


# ===================== نمایش لیست پلن‌ها =====================

@router.callback_query(F.data == "menu_buy")
async def cb_show_plans(callback: CallbackQuery):
    text = "🛒 لطفاً یکی از پلن‌های زیر را انتخاب کنید:"
    await callback.message.edit_text(text, reply_markup=get_plans_kb())
    await callback.answer()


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
    """منطق مشترک خرید/تمدید: بررسی موجودی، کسر مبلغ، ساخت تراکنش و اطلاع به ادمین"""
    plan = PLANS.get(plan_key)
    if not plan:
        await callback.answer("پلن یافت نشد.", show_alert=True)
        return

    telegram_id = callback.from_user.id
    user = await db.get_user(telegram_id)
    balance = user["wallet_balance"] if user else 0

    if balance < plan["price"]:
        await callback.message.edit_text(
            f"❌ موجودی کیف پول شما کافی نیست.\n"
            f"💰 موجودی فعلی: {format_toman(balance)}\n"
            f"💵 قیمت پلن: {format_toman(plan['price'])}\n\n"
            f"لطفاً ابتدا کیف پول خود را شارژ کنید.",
            reply_markup=get_back_to_menu_kb(),
        )
        await callback.answer()
        return

    # کسر مبلغ از کیف پول
    await db.update_balance(telegram_id, -plan["price"])

    # ساخت تراکنش خرید با وضعیت "در انتظار تحویل دستی"
    tx_id = await db.create_transaction(
        user_id=telegram_id,
        amount=plan["price"],
        tx_type="purchase",
        status="awaiting_delivery",
        plan_key=plan_key,
    )

    await callback.message.edit_text(
        "✅ خرید شما با موفقیت ثبت شد!\n"
        "کانفیگ سرویس شما پس از بررسی توسط پشتیبانی، در همین ربات برایتان ارسال خواهد شد.\n"
        "لطفاً چند لحظه شکیبا باشید. 🙏",
        reply_markup=get_back_to_menu_kb(),
    )
    await callback.answer()

    # اطلاع‌رسانی به ادمین برای تحویل دستی کانفیگ
    username = f"@{callback.from_user.username}" if callback.from_user.username else "ندارد"
    admin_text = (
        f"🛒 خرید جدید ثبت شد!\n\n"
        f"👤 کاربر: <code>{telegram_id}</code> ({username})\n"
        f"📦 پلن: {plan['title']}\n"
        f"💵 مبلغ: {format_toman(plan['price'])}\n"
        f"🔢 شناسه تراکنش: {tx_id}\n\n"
        f"لطفاً کانفیگ مربوطه را ارسال کنید."
    )
    for admin_id in ADMIN_IDS:
        try:
            await bot.send_message(admin_id, admin_text, reply_markup=get_send_config_kb(tx_id))
        except Exception:
            pass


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
    old_tx = await db.get_transaction(callback_data.tx_id)
    if not old_tx or not old_tx.get("plan_key"):
        await callback.answer("تراکنش یافت نشد.", show_alert=True)
        return
    # از همان منطق خرید برای تمدید استفاده می‌کنیم
    await _process_purchase(callback, old_tx["plan_key"], bot)


# ===================== ارسال کانفیگ توسط ادمین =====================

@router.callback_query(SendConfigCallback.filter())
async def cb_admin_send_config_start(callback: CallbackQuery, callback_data: SendConfigCallback, state: FSMContext):
    await state.update_data(tx_id=callback_data.tx_id)
    await state.set_state(AdminConfigStates.waiting_config_text)
    await callback.message.answer(
        f"✍️ لطفاً متن کانفیگ را برای تراکنش شماره {callback_data.tx_id} ارسال کنید:"
    )
    await callback.answer()


@router.message(AdminConfigStates.waiting_config_text)
async def process_admin_config_text(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    tx_id = data.get("tx_id")
    tx = await db.get_transaction(tx_id)

    if not tx:
        await message.answer("❌ تراکنش یافت نشد.")
        await state.clear()
        return

    # ارسال کانفیگ به کاربر
    try:
        await bot.send_message(
            tx["user_id"],
            f"🎉 کانفیگ سرویس شما آماده است:\n\n{message.text}"
        )
        await db.update_transaction_status(tx_id, "delivered")
        await message.answer("✅ کانفیگ با موفقیت برای کاربر ارسال شد.")
    except Exception as e:
        await message.answer(f"❌ خطا در ارسال کانفیگ به کاربر: {e}")

    await state.clear()

# -*- coding: utf-8 -*-
"""
پنل مدیریت ادمین:
- ورود به پنل با دستور /admin
- ارسال پیام همگانی (Broadcast) - متن یا عکس
- مدیریت دستی موجودی کیف پول (افزایش/کاهش)
- بن / آنبن کاربر
- نمایش آمار ربات
"""
import asyncio
from aiogram import Router, F, Bot
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

import database as db
from filters import IsAdmin
from callback_data import AdminWalletActionCallback
from keyboards.admin_kb import get_admin_panel_kb, get_wallet_manage_action_kb
from states import AdminWalletManageStates, BroadcastStates, AdminBanStates

router = Router(name="admin_handlers")
router.message.filter(IsAdmin())          # همه پیام‌های این روتر فقط برای ادمین
router.callback_query.filter(IsAdmin())   # همه کال‌بک‌های این روتر فقط برای ادمین


# ===================== ورود به پنل ادمین =====================

@router.message(Command("admin"))
async def cmd_admin_panel(message: Message):
    await message.answer("🛠 پنل مدیریت ربات", reply_markup=get_admin_panel_kb())


@router.callback_query(F.data == "admin_panel_back")
async def cb_admin_panel_back(callback: CallbackQuery):
    await callback.message.edit_text("🛠 پنل مدیریت ربات", reply_markup=get_admin_panel_kb())
    await callback.answer()


# ===================== آمار ربات =====================

@router.callback_query(F.data == "admin_stats")
async def cb_admin_stats(callback: CallbackQuery):
    stats = await db.get_bot_stats()
    text = (
        "📊 آمار ربات:\n\n"
        f"👥 کل کاربران: {stats['total_users']}\n"
        f"✅ کاربران فعال: {stats['active_users']}\n"
        f"🚫 کاربران مسدود: {stats['banned_users']}\n"
        f"🛒 خریدهای موفق: {stats['successful_purchases']}\n"
        f"💳 شارژهای تایید شده: {stats['successful_charges']}\n"
        f"💰 مجموع موجودی کیف پول‌ها: {stats['total_wallet_sum']:,} تومان".replace(",", "٬")
    )
    await callback.message.edit_text(text, reply_markup=get_admin_panel_kb())
    await callback.answer()


# ===================== ارسال پیام همگانی (Broadcast) =====================

@router.callback_query(F.data == "admin_broadcast")
async def cb_broadcast_start(callback: CallbackQuery, state: FSMContext):
    await state.set_state(BroadcastStates.waiting_content)
    await callback.message.answer("📢 پیام مورد نظر (متن یا عکس با کپشن) را برای ارسال همگانی وارد کنید:")
    await callback.answer()


@router.message(BroadcastStates.waiting_content)
async def process_broadcast_content(message: Message, state: FSMContext, bot: Bot):
    user_ids = await db.get_all_user_ids()
    success, failed = 0, 0

    status_msg = await message.answer(f"⏳ در حال ارسال پیام به {len(user_ids)} کاربر...")

    for uid in user_ids:
        try:
            await message.copy_to(chat_id=uid)
            success += 1
        except Exception:
            failed += 1
        await asyncio.sleep(0.05)  # جلوگیری از محدودیت نرخ ارسال تلگرام

    await status_msg.edit_text(f"✅ ارسال همگانی پایان یافت.\nموفق: {success}\nناموفق: {failed}")
    await state.clear()


# ===================== مدیریت دستی کیف پول =====================

@router.callback_query(F.data == "admin_wallet_manage")
async def cb_wallet_manage_start(callback: CallbackQuery):
    await callback.message.edit_text(
        "💳 مدیریت دستی کیف پول\nلطفاً نوع عملیات را انتخاب کنید:",
        reply_markup=get_wallet_manage_action_kb(),
    )
    await callback.answer()


@router.callback_query(AdminWalletActionCallback.filter())
async def cb_wallet_manage_action(callback: CallbackQuery, callback_data: AdminWalletActionCallback, state: FSMContext):
    await state.update_data(action=callback_data.action)
    await state.set_state(AdminWalletManageStates.waiting_user_id)
    await callback.message.answer("👤 آیدی عددی (Telegram ID) کاربر را وارد کنید:")
    await callback.answer()


@router.message(AdminWalletManageStates.waiting_user_id, F.text.regexp(r"^\d+$"))
async def process_wallet_manage_user_id(message: Message, state: FSMContext):
    user_id = int(message.text)
    user = await db.get_user(user_id)
    if not user:
        await message.answer("❌ چنین کاربری در دیتابیس یافت نشد.")
        await state.clear()
        return

    await state.update_data(target_user_id=user_id)
    await state.set_state(AdminWalletManageStates.waiting_amount)
    await message.answer("💵 مبلغ (تومان) را وارد کنید:")


@router.message(AdminWalletManageStates.waiting_user_id)
async def process_wallet_manage_user_id_invalid(message: Message):
    await message.answer("لطفاً فقط آیدی عددی معتبر ارسال کنید.")


@router.message(AdminWalletManageStates.waiting_amount, F.text.regexp(r"^\d+$"))
async def process_wallet_manage_amount(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    action = data.get("action")
    target_user_id = data.get("target_user_id")
    amount = int(message.text)

    delta = amount if action == "add" else -amount
    new_balance = await db.update_balance(target_user_id, delta)

    action_text = "افزایش" if action == "add" else "کاهش"
    await message.answer(
        f"✅ موجودی کاربر <code>{target_user_id}</code> به میزان {amount:,} تومان {action_text} یافت.\n"
        f"موجودی جدید: {new_balance:,} تومان".replace(",", "٬")
    )

    try:
        await bot.send_message(
            target_user_id,
            f"💰 موجودی کیف پول شما توسط پشتیبانی {action_text} یافت.\n"
            f"موجودی جدید: {new_balance:,} تومان".replace(",", "٬")
        )
    except Exception:
        pass

    await state.clear()


@router.message(AdminWalletManageStates.waiting_amount)
async def process_wallet_manage_amount_invalid(message: Message):
    await message.answer("لطفاً فقط عدد (مبلغ به تومان) ارسال کنید.")


# ===================== بن / آنبن کاربر =====================

@router.callback_query(F.data == "admin_ban")
async def cb_ban_start(callback: CallbackQuery, state: FSMContext):
    await state.set_state(AdminBanStates.waiting_user_id_ban)
    await callback.message.answer("🚫 آیدی عددی کاربری که می‌خواهید بن کنید را وارد کنید:")
    await callback.answer()


@router.message(AdminBanStates.waiting_user_id_ban, F.text.regexp(r"^\d+$"))
async def process_ban_user_id(message: Message, state: FSMContext, bot: Bot):
    user_id = int(message.text)
    user = await db.get_user(user_id)
    if not user:
        await message.answer("❌ چنین کاربری یافت نشد.")
    else:
        await db.set_ban_status(user_id, True)
        await message.answer(f"✅ کاربر {user_id} بن شد.")
        try:
            await bot.send_message(user_id, "⛔️ دسترسی شما به ربات مسدود شد.")
        except Exception:
            pass
    await state.clear()


@router.message(AdminBanStates.waiting_user_id_ban)
async def process_ban_user_id_invalid(message: Message):
    await message.answer("لطفاً فقط آیدی عددی معتبر ارسال کنید.")


@router.callback_query(F.data == "admin_unban")
async def cb_unban_start(callback: CallbackQuery, state: FSMContext):
    await state.set_state(AdminBanStates.waiting_user_id_unban)
    await callback.message.answer("✅ آیدی عددی کاربری که می‌خواهید آنبن کنید را وارد کنید:")
    await callback.answer()


@router.message(AdminBanStates.waiting_user_id_unban, F.text.regexp(r"^\d+$"))
async def process_unban_user_id(message: Message, state: FSMContext, bot: Bot):
    user_id = int(message.text)
    user = await db.get_user(user_id)
    if not user:
        await message.answer("❌ چنین کاربری یافت نشد.")
    else:
        await db.set_ban_status(user_id, False)
        await message.answer(f"✅ کاربر {user_id} آنبن شد.")
        try:
            await bot.send_message(user_id, "✅ دسترسی شما به ربات مجدداً فعال شد.")
        except Exception:
            pass
    await state.clear()


@router.message(AdminBanStates.waiting_user_id_unban)
async def process_unban_user_id_invalid(message: Message):
    await message.answer("لطفاً فقط آیدی عددی معتبر ارسال کنید.")

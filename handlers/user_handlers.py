# -*- coding: utf-8 -*-
"""
هندلرهای عمومی کاربر:
- /start (شامل مدیریت لینک دعوت)
- نمایش منوی اصلی
- سرویس‌های من
- آموزش اتصال
- پشتیبانی
- دعوت دوستان (بونوس)
"""
from aiogram import Router, F, Bot
from aiogram.filters import CommandStart
from aiogram.types import Message, CallbackQuery
from aiogram.utils.keyboard import InlineKeyboardBuilder

import database as db
from config import (
    ADMIN_IDS, SUPPORT_USERNAME, TUTORIAL_LINK, PLANS,
    REFERRAL_BONUS_COUNT, REFERRAL_BONUS_DESCRIPTION, format_toman
)
from keyboards.main_menu import get_main_menu_text, get_main_menu_kb, get_back_to_menu_kb
from keyboards.admin_kb import get_referral_send_config_kb

router = Router(name="user_handlers")


# ===================== /start (با پشتیبانی از لینک دعوت) =====================

@router.message(CommandStart())
async def cmd_start(message: Message, bot: Bot):
    telegram_id = message.from_user.id
    username = message.from_user.username
    first_name = message.from_user.first_name or ""

    # بررسی پارامتر دعوت: /start ref_123456789
    referred_by = None
    args = message.text.split(maxsplit=1)
    if len(args) > 1 and args[1].startswith("ref_"):
        try:
            ref_id = int(args[1].replace("ref_", ""))
            if ref_id != telegram_id:
                referred_by = ref_id
        except ValueError:
            referred_by = None

    user = await db.get_user(telegram_id)
    is_new_user = user is None

    user = await db.get_or_create_user(
        telegram_id=telegram_id,
        username=username,
        first_name=first_name,
        referred_by=referred_by if is_new_user else None,
    )

    if user["is_banned"]:
        await message.answer("⛔️ دسترسی شما به ربات مسدود شده است.")
        return

    # اگر کاربر جدید بود و از طریق دعوت آمده، شمارنده دعوت‌کننده را افزایش بده
    if is_new_user and referred_by:
        inviter = await db.get_user(referred_by)
        if inviter and not inviter["is_banned"]:
            new_count = await db.increment_invite_count(referred_by)
            if new_count >= REFERRAL_BONUS_COUNT:
                # اطلاع به ادمین برای ارسال دستی جایزه دعوت
                await bot.send_message(
                    chat_id=ADMIN_IDS[0] if ADMIN_IDS else referred_by,
                    text=(
                        f"🎉 کاربر <code>{referred_by}</code> موفق به دعوت "
                        f"{REFERRAL_BONUS_COUNT} نفر شد!\n"
                        f"لطفاً جایزه ({REFERRAL_BONUS_DESCRIPTION}) را برایش ارسال کنید."
                    ),
                    reply_markup=get_referral_send_config_kb(referred_by),
                )
                await db.reset_invite_count(referred_by)

    await message.answer(
        get_main_menu_text(first_name),
        reply_markup=get_main_menu_kb(),
    )


# ===================== بازگشت به منوی اصلی =====================

@router.callback_query(F.data == "back_to_main")
async def cb_back_to_main(callback: CallbackQuery):
    await callback.message.edit_text(
        get_main_menu_text(callback.from_user.first_name or ""),
        reply_markup=get_main_menu_kb(),
    )
    await callback.answer()


# ===================== سرویس‌های من =====================

@router.callback_query(F.data == "menu_my_services")
async def cb_my_services(callback: CallbackQuery):
    purchases = await db.get_user_purchases(callback.from_user.id)

    if not purchases:
        text = "📦 شما در حال حاضر هیچ سرویس فعالی ندارید.\n\nبرای خرید از دکمه «خرید سرویس» استفاده کنید."
    else:
        lines = ["📦 سرویس‌های فعال شما:\n"]
        for p in purchases:
            plan = PLANS.get(p["plan_key"], {})
            title = plan.get("title", p["plan_key"])
            lines.append(f"• {title} - {format_toman(p['amount'])} - تاریخ: {p['created_at'][:10]}")
        text = "\n".join(lines)

    await callback.message.edit_text(text, reply_markup=get_back_to_menu_kb())
    await callback.answer()


# ===================== آموزش اتصال =====================

@router.callback_query(F.data == "menu_tutorial")
async def cb_tutorial(callback: CallbackQuery):
    text = (
        "🎓 آموزش نصب و اتصال:\n\n"
        f"لطفاً برای مشاهده آموزش کامل نصب اپلیکیشن و اتصال به سرویس، به لینک زیر مراجعه کنید:\n"
        f"{TUTORIAL_LINK}"
    )
    await callback.message.edit_text(text, reply_markup=get_back_to_menu_kb())
    await callback.answer()


# ===================== پشتیبانی =====================

@router.callback_query(F.data == "menu_support")
async def cb_support(callback: CallbackQuery):
    text = (
        "🆘 پشتیبانی\n\n"
        f"در صورت بروز هرگونه مشکل، از طریق آیدی زیر با پشتیبانی در ارتباط باشید:\n"
        f"{SUPPORT_USERNAME}"
    )
    await callback.message.edit_text(text, reply_markup=get_back_to_menu_kb())
    await callback.answer()


# ===================== دعوت دوستان (بونوس) =====================

@router.callback_query(F.data == "menu_invite")
async def cb_invite(callback: CallbackQuery, bot: Bot):
    telegram_id = callback.from_user.id
    user = await db.get_user(telegram_id)
    bot_info = await bot.get_me()

    invite_link = f"https://t.me/{bot_info.username}?start=ref_{telegram_id}"
    current_count = user["invite_count"] if user else 0
    remaining = max(REFERRAL_BONUS_COUNT - current_count, 0)

    text = (
        "🎁 دعوت دوستان و دریافت بونوس\n\n"
        f"لینک اختصاصی شما:\n{invite_link}\n\n"
        f"تعداد دعوت موفق شما: {current_count}\n"
        f"با دعوت {REFERRAL_BONUS_COUNT} نفر، جایزه «{REFERRAL_BONUS_DESCRIPTION}» دریافت می‌کنید.\n"
        f"تعداد باقی‌مانده تا دریافت جایزه: {remaining}"
    )
    await callback.message.edit_text(text, reply_markup=get_back_to_menu_kb())
    await callback.answer()

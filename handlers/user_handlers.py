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
import html
import logging
from datetime import datetime, timezone

from aiogram import Router, F, Bot
from aiogram.filters import CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import Message, CallbackQuery
from aiogram.utils.keyboard import InlineKeyboardBuilder

import config
import database as db
import membership
import menu_service
from config import (
    ADMIN_IDS, REFERRAL_BONUS_COUNT, REFERRAL_BONUS_DESCRIPTION, format_toman
)
from defaults import NEW_USER_NOTIFY_SETTING_KEY
from handlers.dynamic_handlers import _release_purchase_draft, render_dynamic_item, render_support_view
from keyboards.admin_kb import get_referral_send_config_kb

logger = logging.getLogger(__name__)

router = Router(name="user_handlers")


# ===================== /start (با پشتیبانی از لینک دعوت) =====================

def _format_join_time(raw) -> str:
    text = str(raw or "").strip()
    if not text:
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        dt = datetime.strptime(text[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
        return dt.astimezone().strftime("%Y-%m-%d %H:%M:%S")
    except (ValueError, OSError, OverflowError):
        return text


async def _notify_admins_new_user(message: Message, bot: Bot, user: dict) -> None:
    """اعلان کاربر جدید به همه ادمین‌ها؛ هر خطا فقط لاگ می‌شود تا /start خراب نشود."""
    try:
        if not await db.get_bool_setting(NEW_USER_NOTIFY_SETTING_KEY, True):
            return
        tg_user = message.from_user
        telegram_id = int(user["telegram_id"])
        first_name = (getattr(tg_user, "first_name", None) or user.get("first_name") or "").strip()
        last_name = (getattr(tg_user, "last_name", None) or "").strip()
        full_name_raw = " ".join(part for part in (first_name, last_name) if part).strip() or "کاربر"
        full_name_escaped = html.escape(full_name_raw)
        user_mention = f'<a href="tg://user?id={telegram_id}">{full_name_escaped}</a>'
        username = getattr(tg_user, "username", None) or user.get("username")
        username_text = f"@{html.escape(str(username))}" if username else "ندارد"
        join_time = _format_join_time(user.get("created_at"))
        user_count = await db.get_user_count()
        text = await menu_service.text(
            "admin_new_user_notify_text",
            user_mention=user_mention,
            telegram_id=str(telegram_id),
            username=username_text,
            full_name=full_name_escaped,
            join_time=join_time,
            user_count=str(user_count),
        )
        admin_ids = getattr(config, "ADMIN_IDS", None) or ADMIN_IDS or []
        for admin_id in list(admin_ids):
            try:
                await bot.send_message(int(admin_id), text)
            except Exception as exc:
                logger.warning(
                    "ارسال اعلان کاربر جدید به ادمین %s ناموفق بود: %s",
                    admin_id, type(exc).__name__,
                )
    except Exception:
        logger.exception("خطا در اعلان کاربر جدید به ادمین‌ها (نادیده گرفته شد)")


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
            ref_id = int(args[1][4:])
            if 0 < ref_id < 2**63 and ref_id != telegram_id:
                referred_by = ref_id
        except ValueError:
            referred_by = None

    # ثبت اتمیک کاربر؛ is_new_user فقط برای /start اولین‌بار True است
    user, is_new_user = await db.register_new_user(
        telegram_id=telegram_id,
        username=username,
        first_name=first_name,
        referred_by=referred_by,
        referral_target=REFERRAL_BONUS_COUNT,
    )
    if not is_new_user:
        latest_username = username or None
        if (user.get("username") or None) != latest_username:
            await db.update_user_profile(telegram_id, username=latest_username)
            user = {**user, "username": latest_username}

    if user["is_banned"]:
        await message.answer(await menu_service.text("error_banned_text"))
        return

    if is_new_user:
        await _notify_admins_new_user(message, bot, user)

    if user.get("referred_by"):
        await notify_pending_rewards(bot, telegram_id)

    # عضویت اجباری کانال: ادمین‌ها همیشه مجاز هستند و در صورت خاموش بودن قابلیت
    # هیچ بررسی/درخواست اضافه‌ای ارسال نمی‌شود. ثبت کاربر، کد دعوت و اعلان کاربر
    # جدید بالاتر از این بررسی انجام شده تا با رفتن کاربر به مرحله عضویت از دست نروند.
    if not membership.is_admin(telegram_id):
        try:
            result = await membership.check_membership(bot, telegram_id, force=True)
        except Exception:
            logger.exception("بررسی عضویت اجباری در /start ناموفق بود (کاربر %s)", telegram_id)
            result = None
        if result is not None and not result.allowed:
            # کاربر غیرعضو: فقط یک پیام کوتاه (خوش‌آمد + دعوت به عضویت) با دکمه‌های عضویت؛
            # منوی اصلی بعد از تأیید عضویت با دکمه «✅ عضو شدم» ارسال می‌شود.
            join_text, join_kb = await membership.welcome_join_prompt_view(first_name)
            await message.answer(join_text, reply_markup=join_kb)
            return

    menu_text, menu_kb = await menu_service.main_menu_view(first_name)
    await message.answer(menu_text, reply_markup=menu_kb)


async def notify_pending_rewards(bot: Bot, invitee_id: int | None = None):
    """Retry notices lost to Telegram outages on /start and on admin panel entry."""
    try:
        for reward in await db.pending_referral_rewards(invitee_id):
            inviter = reward["inviter_id"]
            for admin in config.ADMIN_IDS:
                try:
                    await bot.send_message(
                        chat_id=admin,
                        text=(f"🎉 کاربر <code>{inviter}</code> موفق به دعوت "
                              f"{REFERRAL_BONUS_COUNT} نفر شد!\n"
                              f"لطفاً جایزه ({html.escape(REFERRAL_BONUS_DESCRIPTION)}) را برایش ارسال کنید."),
                        reply_markup=get_referral_send_config_kb(inviter, reward["invitee_id"]),
                    )
                except Exception:
                    logger.warning("ارسال اعلان جایزه به ادمین %s ناموفق بود", admin)
                    continue
                await db.mark_reward_notified(reward["invitee_id"])
                break
    except Exception:
        logger.exception("ثبت ارسال اعلان جایزه دعوت ناموفق بود")


# ===================== بازگشت به منوی اصلی =====================

@router.callback_query(F.data == "back_to_main")
async def cb_back_to_main(callback: CallbackQuery, state: FSMContext):
    await _release_purchase_draft(callback, state)
    menu_text, menu_kb = await menu_service.main_menu_view(callback.from_user.first_name or "")
    await callback.message.edit_text(menu_text, reply_markup=menu_kb)
    await callback.answer()


# ===================== سرویس‌های من =====================

async def build_my_services_message(user_id: int) -> str:
    """متن «سرویس‌های من»؛ مشترک بین دکمه منو و دستور /services"""
    import provisioning
    try:
        return await provisioning.build_my_services_text(user_id)
    except Exception:
        # fallback: اطلاعات قدیمی ذخیره‌شده در دیتابیس
        purchases = await db.get_user_purchases(user_id)
        if not purchases:
            return await menu_service.text("my_services_empty_text")
        lines = [await menu_service.text("my_services_header")]
        for p in purchases:
            plan = await db.get_order_plan(p)
            title = plan.get("title", p["plan_key"]) if plan else p["plan_key"]
            lines.append(f"• {title} - {format_toman(p['amount'])} - تاریخ: {p['created_at'][:10]}")
        return "\n".join(lines)


@router.callback_query(F.data == "menu_my_services")
async def cb_my_services(callback: CallbackQuery, state: FSMContext):
    await _release_purchase_draft(callback, state)
    text = await build_my_services_message(callback.from_user.id)
    await callback.message.edit_text(text, reply_markup=await menu_service.back_to_main_markup())
    await callback.answer()


# ===================== آموزش اتصال (مسیر قدیمی) =====================

@router.callback_query(F.data == "menu_tutorial")
async def cb_tutorial(callback: CallbackQuery, state: FSMContext):
    await _release_purchase_draft(callback, state)
    # مسیر قدیمی (دکمه‌های پیام‌های قبلی)؛ متن از جدول متن‌های ربات خوانده می‌شود
    text = await menu_service.text("tutorial_text")
    await callback.message.edit_text(text, reply_markup=await menu_service.back_to_main_markup())
    await callback.answer()


# ===================== پشتیبانی (مسیر قدیمی) =====================

@router.callback_query(F.data == "menu_support")
async def cb_support(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _release_purchase_draft(callback, state)
    # مسیر قدیمی (دکمه‌های پیام‌های قبلی)؛ همان نمای گزینه «پشتیبانی» منوی اصلی
    text, markup = await render_support_view(callback.from_user.first_name or "", callback.from_user.id, bot)
    await callback.message.edit_text(text, reply_markup=markup)
    await callback.answer()


# ===================== دعوت دوستان (مسیر قدیمی) =====================

@router.callback_query(F.data == "menu_invite")
async def cb_invite(callback: CallbackQuery, bot: Bot, state: FSMContext):
    await _release_purchase_draft(callback, state)
    # مسیر قدیمی (دکمه‌های پیام‌های قبلی)؛ گزینه داینامیک «دعوت دوستان» را رندر می‌کند
    first_name = callback.from_user.first_name or ""
    item = await db.get_menu_item_by_legacy_key("menu_invite")
    view = None
    if item and item["is_active"]:
        view = await render_dynamic_item(item, first_name, callback.from_user.id, bot)
    if view is None:
        extra = await menu_service.user_context(callback.from_user.id, bot)
        text = menu_service.render(
            menu_service.default_text("invite_text"),
            first_name=menu_service.safe_first_name(first_name),
            **extra,
        )
        view = (text, await menu_service.back_to_main_markup())
    text, markup = view
    await callback.message.edit_text(text, reply_markup=markup)
    await callback.answer()

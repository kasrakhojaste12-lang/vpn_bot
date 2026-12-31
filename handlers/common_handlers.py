# -*- coding: utf-8 -*-
"""
هندلرهای عمومی که در هر حالتی کار می‌کنند (قبل از هندلرهای FSM ثبت می‌شوند):
- /start   شروع / نمایش منوی اصلی (از هر وضعیت، با پاک کردن وضعیت نیمه‌کاره)
- /buy     خرید سرویس — دقیقاً همان نمای دکمه «خرید سرویس» منوی اصلی
- /services نمایش «سرویس‌های من» — همان دکمه منو؛ /servics نیز به‌عنوان alias پشتیبانی می‌شود
- /wallet  نمایش موجودی کیف پول و گزینه‌های شارژ — همان دکمه «کیف پول»
- /support پشتیبانی — همان گزینه «پشتیبانی» منوی اصلی
- /cancel  لغو عملیات نیمه‌کاره (FSM) + نمایش منوی اصلی، بدون دست‌زدن به سفارش‌ها/پرداخت‌ها
- ثبت منوی دستورات تلگرام با set_my_commands از روی متن‌های قابل ویرایش پنل
"""
import logging

from aiogram import Router, Bot
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import BotCommand, Message

import database as db
import discounts
import menu_service
from handlers import user_handlers
from handlers.dynamic_handlers import (
    render_legacy_menu_view,
    render_support_view,
)

logger = logging.getLogger(__name__)

router = Router(name="common_handlers")

# (نام دستور، کلید متن توضیح در bot_texts، توضیح پیش‌فرض)
BOT_COMMAND_SPECS = (
    ("start", "bot_command_start_description", "شروع"),
    ("buy", "bot_command_buy_description", "خرید"),
    ("services", "bot_command_services_description", "سرویس های من"),
    ("wallet", "bot_command_wallet_description", "کیف پول"),
    ("support", "bot_command_support_description", "پشتیبانی"),
    ("cancel", "bot_command_cancel_description", "لغو عملیات در حال انجام"),
)


async def _register_user(message: Message) -> tuple[int, str] | None:
    """اطمینان از وجود رکورد کاربر (برای کاربران تازه‌وارد) و برگرداندن (آیدی، نام)"""
    user = message.from_user
    if user is None:
        return None
    first_name = user.first_name or ""
    await db.get_or_create_user(
        telegram_id=user.id,
        username=user.username,
        first_name=first_name,
    )
    await db.update_user_profile(
        user.id,
        username=user.username or None,
        first_name=first_name,
        update_username=True,
        update_first_name=True,
    )
    try:
        await db.clear_bot_blocked(user.id)
    except Exception:
        pass
    return user.id, first_name


async def _clear_user_state(state: FSMContext, user_id: int | None) -> None:
    """پاک‌کردن وضعیت نیمه‌کاره و آزادسازی رزرو کد تخفیف (در صورت وجود)."""
    if user_id is not None:
        await discounts.release_from_state(state, user_id)
    await state.clear()


# ===================== /start (از هر وضعیت) =====================

@router.message(CommandStart())
async def cmd_start_any_state(message: Message, state: FSMContext, bot: Bot):
    uid = message.from_user.id if message.from_user else None
    await _clear_user_state(state, uid)
    if uid is not None:
        try:
            await db.clear_bot_blocked(uid)
        except Exception:
            pass
    await user_handlers.cmd_start(message, bot)


@router.message(Command("help"))
async def cmd_help(message: Message, state: FSMContext):
    await _clear_user_state(state, message.from_user.id)
    markup = await menu_service.build_main_menu_markup()
    await message.answer(
        await menu_service.text("help_text", first_name=menu_service.safe_first_name(message.from_user.first_name)),
        reply_markup=markup,
    )


# ===================== /buy =====================

@router.message(Command("buy"))
async def cmd_buy(message: Message, state: FSMContext, bot: Bot):
    uid = message.from_user.id if message.from_user else None
    await _clear_user_state(state, uid)
    registered = await _register_user(message)
    if registered is None:
        return
    user_id, first_name = registered
    text, markup = await render_legacy_menu_view("menu_buy", first_name, user_id, bot)
    await message.answer(text, reply_markup=markup)


# ===================== /services (و alias قدیمی /servics) =====================

@router.message(Command("services", "servics"))
async def cmd_services(message: Message, state: FSMContext):
    uid = message.from_user.id if message.from_user else None
    await _clear_user_state(state, uid)
    registered = await _register_user(message)
    if registered is None:
        return
    user_id, _first_name = registered
    text = await user_handlers.build_my_services_message(user_id)
    await message.answer(text, reply_markup=await menu_service.back_to_main_markup())


# ===================== /wallet =====================

@router.message(Command("wallet"))
async def cmd_wallet(message: Message, state: FSMContext, bot: Bot):
    uid = message.from_user.id if message.from_user else None
    await _clear_user_state(state, uid)
    registered = await _register_user(message)
    if registered is None:
        return
    user_id, first_name = registered
    text, markup = await render_legacy_menu_view("menu_wallet", first_name, user_id, bot)
    await message.answer(text, reply_markup=markup)


# ===================== /support =====================

@router.message(Command("support"))
async def cmd_support(message: Message, state: FSMContext, bot: Bot):
    uid = message.from_user.id if message.from_user else None
    await _clear_user_state(state, uid)
    registered = await _register_user(message)
    if registered is None:
        return
    user_id, first_name = registered
    text, markup = await render_support_view(first_name, user_id, bot)
    await message.answer(text, reply_markup=markup)


# ===================== /cancel =====================

@router.message(Command("cancel"))
async def cmd_cancel(message: Message, state: FSMContext):
    current_state = await state.get_state()
    current_data = await state.get_data()
    uid = message.from_user.id if message.from_user else None
    pending = await db.get_pending_purchase(uid) if uid is not None else None
    was_active = current_state is not None or bool(current_data) or pending is not None
    await _clear_user_state(state, uid)
    if uid is not None:
        await db.clear_pending_purchase(uid)

    user = message.from_user
    first_name = (user.first_name or "") if user else ""
    confirmation = await menu_service.text("cancel_done_text" if was_active else "cancel_none_text")
    await message.answer(confirmation)

    menu_text, menu_kb = await menu_service.main_menu_view(first_name)
    await message.answer(menu_text, reply_markup=menu_kb)


# ===================== ثبت دستورات در منوی تلگرام =====================

async def get_bot_commands() -> list[BotCommand]:
    """ساخت لیست دستورات از روی متن‌های قابل ویرایش پنل (bot_texts)"""
    commands: list[BotCommand] = []
    for name, text_key, default_description in BOT_COMMAND_SPECS:
        raw = await db.get_text(text_key)
        description = (raw if raw is not None else default_description).strip().replace("\n", " ")
        if not description:
            description = default_description
        commands.append(BotCommand(command=name, description=description[:256]))
    return commands


async def register_bot_commands(bot: Bot) -> None:
    """ثبت منوی دستورات ربات با Telegram (set_my_commands) هنگام استارت"""
    try:
        commands = await get_bot_commands()
        await bot.set_my_commands(commands)
        logger.info("منوی دستورات ربات ثبت شد: %s", ", ".join(f"/{c.command}" for c in commands))
    except Exception:
        logger.exception("ثبت منوی دستورات ربات (set_my_commands) ناموفق بود")

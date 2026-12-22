# -*- coding: utf-8 -*-
"""
پنل مدیریت ادمین:
- ورود به پنل با دستور /admin
- ارسال پیام همگانی (Broadcast) - متن یا عکس
- مدیریت دستی موجودی کیف پول (افزایش/کاهش)
- بن / آنبن کاربر
- نمایش آمار ربات
"""
import html
import logging
import re
import uuid

from aiogram import Router, F, Bot
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

import broadcast
import config
import database as db
import auto_approval
import menu_service
from filters import IsAdmin
from handlers.admin_input import bind_prompt, matches_prompt
from handlers.user_handlers import notify_pending_rewards
from callback_data import (
    AdminWalletActionCallback,
    BroadcastAudienceCallback,
    BroadcastConfirmCallback,
)
from keyboards.admin_kb import get_admin_panel_kb, get_wallet_manage_action_kb
from states import AdminWalletManageStates, BroadcastStates, AdminBanStates

router = Router(name="admin_handlers")
router.message.filter(IsAdmin())          # همه پیام‌های این روتر فقط برای ادمین
router.callback_query.filter(IsAdmin())   # همه کال‌بک‌های این روتر فقط برای ادمین
logger = logging.getLogger(__name__)

_HTML_TAG_RE = re.compile(
    r"</?(b|strong|i|em|u|ins|s|strike|del|a|code|pre|span|tg-spoiler|blockquote)\b",
    re.IGNORECASE,
)


async def _admin_panel_markup():
    label = await menu_service.get_template("btn_admin_broadcast")
    auto_settings = await auto_approval.get_settings()
    auto_label = await menu_service.get_template(
        "btn_admin_auto_approve_on" if auto_settings.get("enabled")
        else "btn_admin_auto_approve_off"
    )
    return get_admin_panel_kb(broadcast_label=label, auto_approve_label=auto_label)


def _event_is_admin(event) -> bool:
    user = getattr(event, "from_user", None)
    return bool(user and int(user.id) in {int(x) for x in (config.ADMIN_IDS or [])})


async def _audience_markup():
    builder = InlineKeyboardBuilder()
    keys = (
        ("all", "broadcast_btn_aud_all"),
        ("active", "broadcast_btn_aud_active"),
        ("no_service", "broadcast_btn_aud_no_service"),
        ("expiring", "broadcast_btn_aud_expiring"),
    )
    for audience, text_key in keys:
        builder.button(
            text=str(await menu_service.get_template(text_key)),
            callback_data=BroadcastAudienceCallback(audience=audience).pack(),
        )
    builder.adjust(1)
    return builder.as_markup()


# ===================== ورود به پنل ادمین =====================

@router.message(Command("admin"))
async def cmd_admin_panel(message: Message, state: FSMContext, bot: Bot):
    await state.clear()
    await message.answer("🛠 پنل مدیریت ربات", reply_markup=await _admin_panel_markup())
    await notify_pending_rewards(bot)


@router.callback_query(F.data == "admin_panel_back")
async def cb_admin_panel_back(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    await callback.message.edit_text("🛠 پنل مدیریت ربات", reply_markup=await _admin_panel_markup())
    await callback.answer()


# ===================== حالت تایید خودکار (فقط ادمین) =====================

@router.callback_query(F.data == "admin_toggle_auto_approve")
async def cb_toggle_auto_approve(callback: CallbackQuery, state: FSMContext):
    if not _event_is_admin(callback):
        await callback.answer("دسترسی غیرمجاز.", show_alert=True)
        return
    await state.clear()
    current = await auto_approval.get_settings()
    updated = await auto_approval.set_enabled(not bool(current.get("enabled")))
    text = await auto_approval.status_text(updated)
    markup = await _admin_panel_markup()
    if callback.message is not None:
        try:
            await callback.message.edit_text(text, reply_markup=markup)
        except Exception:
            await callback.message.answer(text, reply_markup=markup)
    await callback.answer("🟢 روشن شد" if updated.get("enabled") else "🔴 خاموش شد")
    logger.info(
        "حالت تایید خودکار توسط ادمین %s تغییر کرد به %s",
        callback.from_user.id, updated.get("enabled"),
    )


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
    await callback.message.edit_text(text, reply_markup=await _admin_panel_markup())
    await callback.answer()


# ===================== ارسال پیام همگانی (Broadcast - فقط ادمین) =====================
# دستور /broadcast در منوی عمومی تلگرام ثبت نمی‌شود تا کاربران عادی آن را نبینند؛
# همه هندلرهای این روتر با فیلتر IsAdmin محافظت می‌شوند.

async def _show_audience_choices(target, state: FSMContext, edit: bool = False):
    await state.clear()
    text = str(await menu_service.get_template("broadcast_choose_audience_text"))
    markup = await _audience_markup()
    if edit and isinstance(target, CallbackQuery) and target.message is not None:
        await target.message.edit_text(text, reply_markup=markup)
    elif isinstance(target, CallbackQuery):
        if target.message is not None:
            await target.message.answer(text, reply_markup=markup)
        else:
            await target.bot.send_message(target.from_user.id, text, reply_markup=markup)
    else:
        await target.answer(text, reply_markup=markup)


@router.message(Command("broadcast"))
async def cmd_broadcast(message: Message, state: FSMContext):
    await _show_audience_choices(message, state, edit=False)


@router.callback_query(F.data == "admin_broadcast")
async def cb_broadcast_start(callback: CallbackQuery, state: FSMContext):
    await _show_audience_choices(callback, state, edit=True)
    await callback.answer()


@router.callback_query(BroadcastAudienceCallback.filter())
async def cb_broadcast_audience(callback: CallbackQuery, callback_data: BroadcastAudienceCallback,
                                state: FSMContext):
    audience = callback_data.audience
    if audience not in broadcast.VALID_AUDIENCES:
        await callback.answer("دسته گیرندگان نامعتبر است.", show_alert=True)
        return
    await state.clear()
    await state.set_state(BroadcastStates.waiting_content)
    await state.update_data(audience=audience)
    prompt = str(await menu_service.get_template("broadcast_send_content_text"))
    if callback.message is not None:
        await callback.message.edit_text(prompt)
    else:
        await callback.bot.send_message(callback.from_user.id, prompt)
    await callback.answer()


def _detect_parse_mode(text: str) -> str | None:
    if text and _HTML_TAG_RE.search(text):
        return "HTML"
    return None


@router.message(BroadcastStates.waiting_content)
async def process_broadcast_content(message: Message, state: FSMContext, bot: Bot):
    if (message.text or message.caption or "").strip().startswith("/"):
        await message.answer("دستور به‌عنوان متن پیام همگانی پذیرفته نمی‌شود. برای انصراف /cancel را بزنید.")
        return
    data = await state.get_data()
    audience = data.get("audience")
    if audience not in broadcast.VALID_AUDIENCES:
        await state.clear()
        await message.answer(str(await menu_service.get_template("broadcast_choose_audience_text")))
        return

    content_type = "text"
    photo_id = None
    text = message.text or ""
    parse_mode = None
    if message.photo:
        content_type = "photo"
        photo_id = message.photo[-1].file_id
        text = message.caption or ""
        parse_mode = _detect_parse_mode(text)
        if len(text) > broadcast.MAX_CAPTION_LENGTH:
            await message.answer(await menu_service.text(
                "broadcast_content_too_long_text", limit=str(broadcast.MAX_CAPTION_LENGTH)
            ))
            return
    elif message.text is not None:
        text = message.text
        parse_mode = _detect_parse_mode(text)
        if not text.strip():
            await message.answer(str(await menu_service.get_template("broadcast_content_empty_text")))
            return
        if len(text) > broadcast.MAX_TEXT_LENGTH:
            await message.answer(await menu_service.text(
                "broadcast_content_too_long_text", limit=str(broadcast.MAX_TEXT_LENGTH)
            ))
            return
    else:
        await message.answer(str(await menu_service.get_template("broadcast_content_not_supported_text")))
        return

    normalized, errors = broadcast.validate_broadcast_payload({
        "text": text,
        "photo_id": photo_id,
        "parse_mode": parse_mode,
        "audience": audience,
    })
    if errors:
        if "text" in errors:
            limit = broadcast.MAX_CAPTION_LENGTH if content_type == "photo" else broadcast.MAX_TEXT_LENGTH
            await message.answer(await menu_service.text(
                "broadcast_content_too_long_text", limit=str(limit)
            ))
        else:
            await message.answer(str(await menu_service.get_template("error_option_not_found")))
        return

    count = await broadcast.count_recipients(audience)
    audience_label = await broadcast.audience_label(audience)
    header = await menu_service.text(
        "broadcast_preview_header_text",
        audience=audience_label,
        count=str(count),
    )
    try:
        await message.answer(header)
        if normalized["content_type"] == "photo":
            await bot.send_photo(
                chat_id=message.chat.id,
                photo=normalized["photo_id"],
                caption=normalized["text"] or None,
                parse_mode=normalized["parse_mode"],
            )
        else:
            await bot.send_message(
                chat_id=message.chat.id,
                text=normalized["text"],
                parse_mode=normalized["parse_mode"],
            )
    except Exception as exc:
        await message.answer(await menu_service.text(
            "broadcast_preview_failed_text", error=html.escape(str(exc))
        ))
        return

    confirm_text = await menu_service.text(
        "broadcast_confirm_prompt_text", count=str(count)
    )
    preview = uuid.uuid4().hex
    builder = InlineKeyboardBuilder()
    builder.button(
        text=str(await menu_service.get_template("broadcast_btn_confirm")),
        callback_data=BroadcastConfirmCallback(action="send", preview=preview).pack(),
    )
    builder.button(
        text=str(await menu_service.get_template("broadcast_btn_cancel")),
        callback_data=BroadcastConfirmCallback(action="cancel", preview=preview).pack(),
    )
    builder.adjust(2)
    sent = await message.answer(confirm_text, reply_markup=builder.as_markup())
    await state.update_data(
        preview=preview, preview_message_id=getattr(sent, "message_id", None),
        content_type=normalized["content_type"],
        text=normalized["text"],
        photo_id=normalized["photo_id"],
        parse_mode=normalized["parse_mode"],
        preview_count=count,
    )
    await state.set_state(BroadcastStates.waiting_confirm)


@router.callback_query(BroadcastConfirmCallback.filter())
async def cb_broadcast_confirm(callback: CallbackQuery, callback_data: BroadcastConfirmCallback,
                               state: FSMContext, bot: Bot):
    data = await state.get_data()
    if (await state.get_state() != BroadcastStates.waiting_confirm.state
            or data.get("preview") != callback_data.preview
            or (data.get("preview_message_id") and
                data["preview_message_id"] != getattr(callback.message, "message_id", None))):
        await callback.answer("این پیش‌نمایش دیگر معتبر نیست.", show_alert=True)
        return
    action = callback_data.action
    if action == "cancel":
        await state.clear()
        if callback.message is not None:
            await callback.message.edit_text(str(await menu_service.get_template("broadcast_cancelled_text")))
        await callback.answer()
        return
    if action != "send":
        await callback.answer()
        return

    if not data.get("audience") or data.get("content_type") not in ("text", "photo"):
        await state.clear()
        await callback.answer(str(await menu_service.get_template("error_option_not_found")), show_alert=True)
        return

    payload = {
        "text": data.get("text") or "",
        "photo_id": data.get("photo_id"),
        "parse_mode": data.get("parse_mode"),
        "audience": data.get("audience"),
    }
    try:
        broadcast_id, count, _normalized = await broadcast.create_and_enqueue(
            bot,
            admin_id=callback.from_user.id if callback.from_user else None,
            admin_username=callback.from_user.username if callback.from_user else None,
            data=payload,
        )
    except ValueError as exc:
        await callback.answer(str(exc), show_alert=True)
        return
    except Exception as exc:
        await callback.answer(f"❌ خطا در شروع ارسال: {exc}", show_alert=True)
        return

    await state.clear()
    started = await menu_service.text("broadcast_started_text", count=str(count))
    if callback.message is not None:
        await callback.message.edit_text(started)
    await callback.answer()


@router.message(BroadcastStates.waiting_confirm)
async def process_broadcast_waiting_confirm(message: Message):
    await message.answer(str(await menu_service.get_template("broadcast_waiting_confirm_text")))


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
    sent = await callback.message.answer("👤 آیدی عددی (Telegram ID) کاربر را وارد کنید:")
    await bind_prompt(state, AdminWalletManageStates.waiting_user_id, sent, action=callback_data.action)
    await callback.answer()


@router.message(AdminWalletManageStates.waiting_user_id, F.text.regexp(r"^\d+$"))
async def process_wallet_manage_user_id(message: Message, state: FSMContext):
    if not await matches_prompt(message, await state.get_data()):
        return
    user_id = int(message.text)
    user = await db.get_user(user_id)
    if not user:
        await message.answer("❌ چنین کاربری در دیتابیس یافت نشد.")
        await state.clear()
        return

    sent = await message.answer(f"💵 مبلغ (تومان) برای کاربر {user_id} را وارد کنید:")
    await state.update_data(target_user_id=user_id, prompt_id=getattr(sent, "message_id", None), reply_required=False)
    await state.set_state(AdminWalletManageStates.waiting_amount)


@router.message(AdminWalletManageStates.waiting_user_id)
async def process_wallet_manage_user_id_invalid(message: Message):
    await message.answer("لطفاً فقط آیدی عددی معتبر ارسال کنید.")


@router.message(AdminWalletManageStates.waiting_amount, F.text.regexp(r"^\d+$"))
async def process_wallet_manage_amount(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    if not await matches_prompt(message, data):
        return
    action = data.get("action")
    target_user_id = data.get("target_user_id")
    amount = int(message.text)

    delta = amount if action == "add" else -amount
    action_text = "افزایش" if action == "add" else "کاهش"
    result = await db.manual_adjust_wallet(
        target_user_id, delta, description=f"تغییر دستی موجودی توسط ادمین ({action_text})"
    )
    if not result.get("ok"):
        if result.get("error") == "insufficient_available":
            await message.answer(
                "❌ موجودی قابل‌استفاده کاربر کافی نیست (بخشی از موجودی برای سفارش‌های "
                "در انتظار رزرو شده است).\n"
                f"موجودی کل: {int(result.get('balance') or 0):,} تومان\n"
                f"رزروشده: {int(result.get('held') or 0):,} تومان\n"
                f"قابل‌استفاده: {int(result.get('available') or 0):,} تومان".replace(",", "٬")
            )
        else:
            await message.answer("❌ کاربر یافت نشد.")
        await state.clear()
        return
    new_balance = int(result["balance"])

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
    sent = await callback.message.answer("🚫 آیدی عددی کاربری که می‌خواهید بن کنید را وارد کنید:")
    await bind_prompt(state, AdminBanStates.waiting_user_id_ban, sent)
    await callback.answer()


@router.message(AdminBanStates.waiting_user_id_ban, F.text.regexp(r"^\d+$"))
async def process_ban_user_id(message: Message, state: FSMContext, bot: Bot):
    if not await matches_prompt(message, await state.get_data()):
        return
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
    sent = await callback.message.answer("✅ آیدی عددی کاربری که می‌خواهید آنبن کنید را وارد کنید:")
    await bind_prompt(state, AdminBanStates.waiting_user_id_unban, sent)
    await callback.answer()


@router.message(AdminBanStates.waiting_user_id_unban, F.text.regexp(r"^\d+$"))
async def process_unban_user_id(message: Message, state: FSMContext, bot: Bot):
    if not await matches_prompt(message, await state.get_data()):
        return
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

# -*- coding: utf-8 -*-
"""
کیبوردهای پنل ادمین
"""
from aiogram.types import InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from callback_data import (
    ChargeDecisionCallback,
    SendConfigCallback,
    AdminWalletActionCallback,
    ReferralSendConfigCallback,
)


def get_admin_panel_kb() -> InlineKeyboardMarkup:
    """منوی اصلی پنل ادمین"""
    builder = InlineKeyboardBuilder()
    builder.button(text="📢 ارسال پیام همگانی", callback_data="admin_broadcast")
    builder.button(text="💳 مدیریت دستی کیف پول", callback_data="admin_wallet_manage")
    builder.button(text="🚫 بن کاربر", callback_data="admin_ban")
    builder.button(text="✅ آنبن کاربر", callback_data="admin_unban")
    builder.button(text="📊 آمار ربات", callback_data="admin_stats")
    builder.adjust(1)
    return builder.as_markup()


def get_charge_decision_kb(tx_id: int) -> InlineKeyboardMarkup:
    """دکمه‌های تایید/رد فیش واریزی - زیر پیام فوروارد شده به ادمین"""
    builder = InlineKeyboardBuilder()
    builder.button(
        text="✅ تایید",
        callback_data=ChargeDecisionCallback(action="approve", tx_id=tx_id).pack()
    )
    builder.button(
        text="❌ رد",
        callback_data=ChargeDecisionCallback(action="reject", tx_id=tx_id).pack()
    )
    builder.adjust(2)
    return builder.as_markup()


def get_send_config_kb(tx_id: int) -> InlineKeyboardMarkup:
    """دکمه ارسال کانفیگ - زیر نوتیفیکیشن خرید موفق کاربر برای ادمین"""
    builder = InlineKeyboardBuilder()
    builder.button(
        text="📤 ارسال کانفیگ",
        callback_data=SendConfigCallback(tx_id=tx_id).pack()
    )
    return builder.as_markup()


def get_wallet_manage_action_kb() -> InlineKeyboardMarkup:
    """انتخاب افزایش یا کاهش موجودی"""
    builder = InlineKeyboardBuilder()
    builder.button(text="➕ افزایش موجودی", callback_data=AdminWalletActionCallback(action="add").pack())
    builder.button(text="➖ کاهش موجودی", callback_data=AdminWalletActionCallback(action="deduct").pack())
    builder.adjust(2)
    return builder.as_markup()


def get_referral_send_config_kb(user_id: int) -> InlineKeyboardMarkup:
    """دکمه ارسال جایزه دعوت (کانفیگ رایگان) به کاربر خاص"""
    builder = InlineKeyboardBuilder()
    builder.button(
        text="🎁 ارسال کانفیگ جایزه",
        callback_data=ReferralSendConfigCallback(user_id=user_id).pack()
    )
    return builder.as_markup()

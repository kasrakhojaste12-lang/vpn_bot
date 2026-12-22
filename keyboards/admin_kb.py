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
    ApprovePurchaseCallback,
    RetryProvisioningCallback,
    RefundPurchaseCallback,
    RefundDecisionCallback,
)


def get_admin_panel_kb(broadcast_label: str = "📢 ارسال پیام همگانی",
                       auto_approve_label: str | None = None) -> InlineKeyboardMarkup:
    """منوی اصلی پنل ادمین"""
    builder = InlineKeyboardBuilder()
    builder.button(text=broadcast_label or "📢 ارسال پیام همگانی", callback_data="admin_broadcast")
    builder.button(
        text=auto_approve_label or "⚙️ حالت تایید خودکار",
        callback_data="admin_toggle_auto_approve",
    )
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


def get_charge_reject_reason_kb(tx_id: int, label: str = "⏭ رد بدون دلیل") -> InlineKeyboardMarkup:
    """دکمه رد فیش بدون ذکر دلیل (در مرحله دریافت دلیل اختیاری)"""
    builder = InlineKeyboardBuilder()
    builder.button(
        text=label or "⏭ رد بدون دلیل",
        callback_data=ChargeDecisionCallback(action="reject_skip", tx_id=tx_id).pack(),
    )
    return builder.as_markup()


def get_send_config_kb(tx_id: int, refund_label: str | None = None) -> InlineKeyboardMarkup:
    """دکمه‌های سفارش جدید برای ادمین: تایید خودکار + ارسال دستی + بازگشت وجه"""
    builder = InlineKeyboardBuilder()
    builder.button(
        text="⚡ تایید و ساخت کانفیگ (پنل)",
        callback_data=ApprovePurchaseCallback(tx_id=tx_id).pack()
    )
    builder.button(
        text="📤 ارسال کانفیگ دستی",
        callback_data=SendConfigCallback(tx_id=tx_id).pack()
    )
    builder.button(
        text=refund_label or "↩️ عدم ارسال و بازگشت وجه به کیف پول",
        callback_data=RefundPurchaseCallback(tx_id=tx_id).pack()
    )
    builder.adjust(1)
    return builder.as_markup()


def get_retry_provisioning_kb(tx_id: int, refund_label: str | None = None) -> InlineKeyboardMarkup:
    """دکمه‌های سفارش ناموفق برای ادمین: تلاش مجدد + بازگشت وجه"""
    builder = InlineKeyboardBuilder()
    builder.button(
        text="🔁 تلاش مجدد ساخت کانفیگ",
        callback_data=RetryProvisioningCallback(tx_id=tx_id).pack()
    )
    builder.button(
        text=refund_label or "↩️ عدم ارسال و بازگشت وجه به کیف پول",
        callback_data=RefundPurchaseCallback(tx_id=tx_id).pack()
    )
    builder.adjust(1)
    return builder.as_markup()


def get_refund_confirm_kb(tx_id: int, confirm_label: str | None = None,
                          reason_label: str | None = None,
                          cancel_label: str | None = None) -> InlineKeyboardMarkup:
    """تاییدیه «آیا مطمئن هستید؟» برای بازگشت وجه به کیف پول"""
    builder = InlineKeyboardBuilder()
    builder.button(
        text=confirm_label or "✅ تایید و بازگشت وجه به کیف پول",
        callback_data=RefundDecisionCallback(action="confirm", tx_id=tx_id).pack(),
    )
    builder.button(
        text=reason_label or "📝 تایید با ذکر دلیل",
        callback_data=RefundDecisionCallback(action="reason", tx_id=tx_id).pack(),
    )
    builder.button(
        text=cancel_label or "❌ انصراف",
        callback_data=RefundDecisionCallback(action="cancel", tx_id=tx_id).pack(),
    )
    builder.adjust(1)
    return builder.as_markup()


def get_refund_cancel_kb(tx_id: int, cancel_label: str | None = None) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(
        text=cancel_label or "❌ انصراف",
        callback_data=RefundDecisionCallback(action="cancel", tx_id=tx_id).pack(),
    )
    return builder.as_markup()


def get_wallet_manage_action_kb() -> InlineKeyboardMarkup:
    """انتخاب افزایش یا کاهش موجودی"""
    builder = InlineKeyboardBuilder()
    builder.button(text="➕ افزایش موجودی", callback_data=AdminWalletActionCallback(action="add").pack())
    builder.button(text="➖ کاهش موجودی", callback_data=AdminWalletActionCallback(action="deduct").pack())
    builder.adjust(2)
    return builder.as_markup()


def get_referral_send_config_kb(user_id: int, invitee_id: int) -> InlineKeyboardMarkup:
    """دکمه ارسال جایزه دعوت (کانفیگ رایگان) به کاربر خاص"""
    builder = InlineKeyboardBuilder()
    builder.button(
        text="🎁 ارسال کانفیگ جایزه",
        callback_data=ReferralSendConfigCallback(user_id=user_id, invitee_id=invitee_id).pack()
    )
    return builder.as_markup()

# -*- coding: utf-8 -*-
"""
تعریف CallbackData factory ها برای دکمه‌های اینلاین
استفاده از CallbackData باعث می‌شود دیتای دکمه‌ها ساخت‌یافته و امن باشد.
"""
from aiogram.filters.callback_data import CallbackData


class PlanCallback(CallbackData, prefix="plan"):
    """انتخاب یک پلن از لیست پلن‌ها"""
    key: str


class ConfirmPurchaseCallback(CallbackData, prefix="confirm_buy"):
    """تایید نهایی خرید یک پلن"""
    key: str


class ChargeDecisionCallback(CallbackData, prefix="charge"):
    """تصمیم ادمین روی فیش واریزی: تایید یا رد"""
    action: str      # "approve" یا "reject"
    tx_id: int


class SendConfigCallback(CallbackData, prefix="cfg"):
    """دکمه ارسال کانفیگ توسط ادمین برای یک تراکنش خرید مشخص"""
    tx_id: int


class AdminWalletActionCallback(CallbackData, prefix="wmanage"):
    """افزایش یا کاهش دستی موجودی توسط ادمین"""
    action: str      # "add" یا "deduct"


class ReferralSendConfigCallback(CallbackData, prefix="refcfg"):
    """ارسال جایزه دعوت به کاربر خاص"""
    user_id: int


class MyServiceRenewCallback(CallbackData, prefix="renew"):
    """تمدید یک سرویس مشخص از روی تراکنش قبلی"""
    tx_id: int


class ServiceCategoryCallback(CallbackData, prefix="service_cat"):
    """انتخاب دسته‌بندی سرویس در منوی خرید"""
    category: str

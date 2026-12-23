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
    """شناسه یک‌بارمصرف تأیید مبلغ خرید یا تمدید، نه کلید پلن"""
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
    invitee_id: int


class MyServiceRenewCallback(CallbackData, prefix="renew"):
    """تمدید یک سرویس مشخص از روی تراکنش قبلی"""
    tx_id: int


class EndedServiceCallback(CallbackData, prefix="endrev"):
    """دکمه «تمدید سرویس» در اعلان پایان سرویس (پولی یا تست)"""
    kind: str
    service_id: int


class ServiceCategoryCallback(CallbackData, prefix="service_cat"):
    """انتخاب دسته‌بندی سرویس در منوی خرید"""
    category: str


class DynamicMenuCallback(CallbackData, prefix="dm"):
    """کلیک روی گزینه داینامیک منو (متن پاسخ یا زیرمنو) از جدول menu_items"""
    id: int


class DynamicBackCallback(CallbackData, prefix="db"):
    """بازگشت از زیرمنو/صفحه متن به منوی والد (target_id=0 یعنی منوی اصلی)"""
    target_id: int


class ApprovePurchaseCallback(CallbackData, prefix="approve_buy"):
    """تایید سفارش خرید و ساخت خودکار کانفیگ در پنل PasarGuard (فقط ادمین)"""
    tx_id: int


class RetryProvisioningCallback(CallbackData, prefix="retry_buy"):
    """تلاش مجدد برای ساخت خودکار کانفیگ سفارش ناموفق (فقط ادمین)"""
    tx_id: int


class RefundPurchaseCallback(CallbackData, prefix="refund_buy"):
    """باز کردن تاییدیه «عدم ارسال و بازگشت وجه به کیف پول» (فقط ادمین)"""
    tx_id: int


class RefundDecisionCallback(CallbackData, prefix="refund_dec"):
    """تصمیم ادمین در تاییدیه بازگشت وجه: confirm | reason | cancel"""
    action: str
    tx_id: int


class DiscountApplyCallback(CallbackData, prefix="disc_apply"):
    """درخواست ورود/اعمال کد تخفیف در صفحه تأیید خرید"""
    plan_key: str


class DiscountRemoveCallback(CallbackData, prefix="disc_remove"):
    """حذف کد تخفیف اعمال‌شده پیش از پرداخت"""
    plan_key: str


class DiscountBackCallback(CallbackData, prefix="disc_back"):
    """بازگشت از مرحله ورود کد تخفیف به صفحه تأیید خرید"""
    plan_key: str


class PurchaseTopupCallback(CallbackData, prefix="topup_buy"):
    """شروع شارژ کیف پول از صفحه کمبود موجودی با حفظ خرید معلق"""
    pending_id: int


class PurchaseCancelCallback(CallbackData, prefix="cancel_buy"):
    """انصراف از صفحه تأیید خرید/کمبود موجودی و پاک‌کردن خرید معلق"""
    target_id: int


class ResumePurchaseCallback(CallbackData, prefix="resume_buy"):
    """ادامه خرید معلق پس از تایید شارژ کیف پول"""
    pending_id: int


class BroadcastAudienceCallback(CallbackData, prefix="bc_aud"):
    """انتخاب دسته گیرندگان پیام همگانی در ربات (فقط ادمین)"""
    audience: str


class BroadcastConfirmCallback(CallbackData, prefix="bc_ok"):
    """تأیید یا انصراف از ارسال پیام همگانی در ربات (فقط ادمین)"""
    action: str
    preview: str

# -*- coding: utf-8 -*-
"""
تعریف تمام State Group های FSM (Finite State Machine)
"""
from aiogram.fsm.state import State, StatesGroup


class WalletStates(StatesGroup):
    """جریان شارژ کیف پول توسط کاربر"""
    waiting_receipt = State()   # منتظر عکس فیش واریزی


class AdminApproveStates(StatesGroup):
    """جریان تایید شارژ توسط ادمین"""
    waiting_amount = State()    # ادمین باید مبلغ فیش را وارد کند


class AdminRejectStates(StatesGroup):
    """جریان رد شارژ توسط ادمین (دلیل اختیاری)"""
    waiting_reason = State()    # ادمین می‌تواند دلیل رد را وارد کند یا بدون دلیل رد کند


class AdminConfigStates(StatesGroup):
    """جریان ارسال کانفیگ توسط ادمین پس از خرید کاربر"""
    waiting_config_text = State()   # ادمین متن کانفیگ را وارد می‌کند


class AdminRefundStates(StatesGroup):
    """جریان «عدم ارسال و بازگشت وجه به کیف پول» توسط ادمین"""
    waiting_reason = State()        # ادمین دلیل اختیاری بازگشت وجه را می‌نویسد


class AdminWalletManageStates(StatesGroup):
    """جریان افزایش/کاهش دستی موجودی کیف پول توسط ادمین"""
    waiting_user_id = State()
    waiting_amount = State()


class PurchaseStates(StatesGroup):
    """جریان خرید: صفحه تأیید، ورود کد تخفیف و ورود حجم دلخواه"""
    confirm = State()               # روی صفحه تأیید خرید؛ پذیرش متن به‌عنوان کد تخفیف
    waiting_discount_code = State() # پس از زدن دکمه کد تخفیف، منتظر متن کد
    renew = State()                 # تأیید قیمت تمدید
    custom_volume = State()         # منتظر ورود عدد حجم دلخواه (گیگابایت)


class BroadcastStates(StatesGroup):
    """جریان ارسال پیام همگانی (فقط ادمین)"""
    waiting_content = State()    # دریافت متن یا عکس پیام
    waiting_confirm = State()    # پیش‌نمایش نمایش داده شده، منتظر تأیید/انصراف


class AdminBanStates(StatesGroup):
    """جریان بن / آنبن کاربر توسط ادمین"""
    waiting_user_id_ban = State()
    waiting_user_id_unban = State()


class ReferralConfigStates(StatesGroup):
    """جریان ارسال جایزه دعوت (کانفیگ رایگان) توسط ادمین"""
    waiting_config_text = State()

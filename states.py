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


class AdminConfigStates(StatesGroup):
    """جریان ارسال کانفیگ توسط ادمین پس از خرید کاربر"""
    waiting_config_text = State()   # ادمین متن کانفیگ را وارد می‌کند


class AdminWalletManageStates(StatesGroup):
    """جریان افزایش/کاهش دستی موجودی کیف پول توسط ادمین"""
    waiting_user_id = State()
    waiting_amount = State()


class BroadcastStates(StatesGroup):
    """جریان ارسال پیام همگانی"""
    waiting_content = State()   # متن یا عکس برای ارسال به همه کاربران


class AdminBanStates(StatesGroup):
    """جریان بن / آنبن کاربر توسط ادمین"""
    waiting_user_id_ban = State()
    waiting_user_id_unban = State()


class ReferralConfigStates(StatesGroup):
    """جریان ارسال جایزه دعوت (کانفیگ رایگان) توسط ادمین"""
    waiting_config_text = State()

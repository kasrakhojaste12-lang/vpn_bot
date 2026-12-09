# -*- coding: utf-8 -*-
"""
منوی اصلی ربات (کیبورد اینلاین) + متن هدر داینامیک
"""
from datetime import datetime
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo
from aiogram.utils.keyboard import InlineKeyboardBuilder

import config
from config import SUPPORT_USERNAME, CHANNEL_LINK

# اگر config.py قدیمی باشد و WEBAPP_URL نداشته باشد، Mini App فقط غیرفعال می‌شود
WEBAPP_URL = getattr(config, "WEBAPP_URL", "")


def get_main_menu_text(first_name: str = "") -> str:
    """متن هدر منوی اصلی - شامل تاریخ، ساعت و لینک‌های مهم"""
    now = datetime.now()
    date_str = now.strftime("%Y/%m/%d")
    time_str = now.strftime("%H:%M")

    text = (
        f"👋 سلام {first_name} عزیز، به ربات فروش VPN خوش آمدید!\n\n"
        f"📅 تاریخ: {date_str}   ⏰ ساعت: {time_str}\n"
        f"📢 کانال: {CHANNEL_LINK}\n"
        f"🆘 پشتیبانی: {SUPPORT_USERNAME}\n\n"
        f"لطفاً یکی از گزینه‌های زیر را انتخاب کنید 👇"
    )
    return text


def get_main_menu_kb() -> InlineKeyboardMarkup:
    """کیبورد اینلاین منوی اصلی"""
    builder = InlineKeyboardBuilder()

    builder.row(
        InlineKeyboardButton(text="🛒 خرید سرویس", callback_data="menu_buy"),
    )
    builder.row(
        InlineKeyboardButton(text="📦 سرویس‌های من", callback_data="menu_my_services"),
        InlineKeyboardButton(text="♻️ تمدید سرویس", callback_data="menu_renew"),
    )
    builder.row(
        InlineKeyboardButton(text="💰 کیف پول + شارژ", callback_data="menu_wallet"),
    )
    builder.row(
        InlineKeyboardButton(text="🎓 آموزش اتصال", callback_data="menu_tutorial"),
        InlineKeyboardButton(text="🆘 پشتیبانی", callback_data="menu_support"),
    )
    builder.row(
        InlineKeyboardButton(text="🎁 دعوت دوستان (بونوس)", callback_data="menu_invite"),
    )
    if WEBAPP_URL:
        builder.row(
            InlineKeyboardButton(text="🛍 باز کردن فروشگاه (Mini App)", web_app=WebAppInfo(url=WEBAPP_URL)),
        )
    return builder.as_markup()


def get_back_to_menu_kb() -> InlineKeyboardMarkup:
    """دکمه بازگشت به منوی اصلی - در بسیاری از صفحات استفاده می‌شود"""
    builder = InlineKeyboardBuilder()
    builder.button(text="🔙 بازگشت به منوی اصلی", callback_data="back_to_main")
    return builder.as_markup()

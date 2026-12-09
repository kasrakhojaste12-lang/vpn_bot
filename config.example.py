# -*- coding: utf-8 -*-
"""
تنظیمات اصلی ربات (نمونه)
این فایل را به config.py کپی کنید و مقادیر واقعی خود را جایگزین کنید.
مقادیر حساس (توکن، آیدی ادمین) بهتر است از متغیرهای محیطی (Environment Variables) خوانده شوند.
"""
import os

# ===================== تنظیمات پایه ربات =====================
# توکن ربات را از @BotFather دریافت کنید
BOT_TOKEN = os.getenv("BOT_TOKEN", "PUT_YOUR_BOT_TOKEN_HERE")

# لیست آیدی عددی ادمین‌ها (می‌توانید چند ادمین با کاما جدا کنید)
ADMIN_IDS = [int(x) for x in os.getenv("ADMIN_IDS", "000000000").split(",") if x.strip()]

DB_NAME = os.getenv("DB_NAME", "vpnbot.db")

# ===================== اطلاعات کارت بانکی =====================
CARD_NUMBER = "0000-0000-0000-0000"
CARD_HOLDER_NAME = "نام صاحب کارت"

# ===================== لینک‌های پشتیبانی/کانال =====================
SUPPORT_USERNAME = "@YourSupportUsername"
CHANNEL_LINK = "@YourChannel"
TUTORIAL_LINK = "https://t.me/YourChannel/2"  # لینک پست آموزش نصب

# ===================== Mini App (وب‌اپلیکیشن تلگرام) =====================
# آدرس HTTPS که به پورت WEBAPP_PORT این سرور وصل است (مثلاً از طریق Nginx/Caddy یا Cloudflare Tunnel).
# تلگرام فقط آدرس HTTPS قبول می‌کند. اگر خالی باشد، دکمه‌های Mini App نمایش داده نمی‌شوند.
WEBAPP_URL = os.getenv("WEBAPP_URL", "")          # مثال: https://vpn.example.com/
WEBAPP_HOST = os.getenv("WEBAPP_HOST", "127.0.0.1")
WEBAPP_PORT = int(os.getenv("WEBAPP_PORT", "8080"))

# ===================== تنظیمات سیستم دعوت =====================
REFERRAL_BONUS_COUNT = 5          # تعداد دعوت لازم برای دریافت جایزه
REFERRAL_BONUS_DESCRIPTION = "۱ هفته کانفیگ رایگان"

# ===================== پلن‌های فروش =====================
# type: "volume" یا "unlimited"
PLANS = {
    "vol_30":  {"title": "۳۰ گیگابایت",        "price": 90000,  "type": "volume",    "volume_gb": 30},
    "vol_40":  {"title": "۴۰ گیگابایت",        "price": 120000, "type": "volume",    "volume_gb": 40},
    "vol_50":  {"title": "۵۰ گیگابایت",        "price": 150000, "type": "volume",    "volume_gb": 50},
    "vol_100": {"title": "۱۰۰ گیگابایت",       "price": 300000, "type": "volume",    "volume_gb": 100},
    "unl_1u":  {"title": "نامحدود (۱ کاربره)", "price": 140000, "type": "unlimited", "users": 1},
    "unl_2u":  {"title": "نامحدود (۲ کاربره)", "price": 190000, "type": "unlimited", "users": 2},
}


def format_toman(amount: int) -> str:
    """فرمت زیبای عدد به تومان با جداکننده هزارگان"""
    return f"{amount:,} تومان".replace(",", "٬")

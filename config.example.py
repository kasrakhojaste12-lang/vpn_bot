# -*- coding: utf-8 -*-
"""
تنظیمات اصلی ربات (نمونه)
این فایل را به config.py کپی کنید (یا فقط .env.example را به .env کپی و ویرایش کنید).
مقادیر حساس باید در فایل `.env` یا متغیرهای محیطی تنظیم شوند و نباید در گیت ثبت شوند.
"""
import os

# ===================== تنظیمات پایه ربات =====================
# توکن ربات را از @BotFather دریافت کنید
BOT_TOKEN = os.getenv("BOT_TOKEN", "PUT_YOUR_BOT_TOKEN_HERE")

# لیست آیدی عددی ادمین‌ها (می‌توانید چند ادمین با کاما جدا کنید)
ADMIN_IDS = [int(x) for x in os.getenv("ADMIN_IDS", "000000000").split(",") if x.strip()]

DB_NAME = os.getenv("DB_NAME", "vpnbot.db")

# ===================== اطلاعات کارت بانکی =====================
CARD_NUMBER = os.getenv("CARD_NUMBER", "0000-0000-0000-0000")
CARD_HOLDER_NAME = os.getenv("CARD_HOLDER_NAME", "نام صاحب کارت")

# ===================== لینک‌های پشتیبانی/کانال =====================
SUPPORT_USERNAME = os.getenv("SUPPORT_USERNAME", "@YourSupportUsername")
CHANNEL_LINK = os.getenv("CHANNEL_LINK", "@YourChannel")
TUTORIAL_LINK = os.getenv("TUTORIAL_LINK", "https://t.me/YourChannel/2")  # لینک پست آموزش نصب

# ===================== Mini App (وب‌اپلیکیشن تلگرام) =====================
# آدرس HTTPS که به پورت WEBAPP_PORT این سرور وصل است (مثلاً از طریق Nginx/Caddy یا Cloudflare Tunnel).
# تلگرام فقط آدرس HTTPS قبول می‌کند. اگر خالی باشد، دکمه‌های Mini App نمایش داده نمی‌شوند.
WEBAPP_URL = os.getenv("WEBAPP_URL", "")          # مثال: https://vpn.example.com/
WEBAPP_HOST = os.getenv("WEBAPP_HOST", "127.0.0.1")
WEBAPP_PORT = int(os.getenv("WEBAPP_PORT", "8080"))

# ===================== پنل مدیریت وب =====================
ADMIN_PANEL_ENABLED = True
ADMIN_PANEL_USERNAME = os.getenv("ADMIN_PANEL_USERNAME", "")
ADMIN_PANEL_PASSWORD = os.getenv("ADMIN_PANEL_PASSWORD", "")
ADMIN_PANEL_PASSWORD_HASH = os.getenv("ADMIN_PANEL_PASSWORD_HASH", "")
ADMIN_SETUP_TOKEN = os.getenv("ADMIN_SETUP_TOKEN", "")
ADMIN_SESSION_HOURS = 12
ADMIN_COOKIE_SECURE = os.getenv("ADMIN_COOKIE_SECURE", "auto")
USE_NATIVE_BUTTON_STYLE = True

# ===================== PasarGuard Panel Integration =====================
PANEL_URL = os.getenv("PANEL_URL", "")                 # مثال: https://panel.example.com
PANEL_USERNAME = os.getenv("PANEL_USERNAME", "")
PANEL_PASSWORD = os.getenv("PANEL_PASSWORD", "")
PANEL_API_KEY = os.getenv("PANEL_API_KEY", "")         # فرمت pg_key_...
PANEL_AUTH_MODE = os.getenv("PANEL_AUTH_MODE", "auto") # auto | api_key | password
PANEL_GROUP_IDS = [int(x) for x in os.getenv("PANEL_GROUP_IDS", "").replace(" ", "").split(",") if x.isdigit()]
PANEL_TIMEOUT_SECONDS = int(os.getenv("PANEL_TIMEOUT_SECONDS", "15"))
PANEL_HTTP_BACKOFF_SECONDS = float(os.getenv("PANEL_HTTP_BACKOFF_SECONDS", "0.5"))
PANEL_RETRY_INTERVAL_SECONDS = int(os.getenv("PANEL_RETRY_INTERVAL_SECONDS", "60"))
PANEL_RETRY_BASE_SECONDS = int(os.getenv("PANEL_RETRY_BASE_SECONDS", "60"))
PANEL_MAX_AUTO_ATTEMPTS = int(os.getenv("PANEL_MAX_AUTO_ATTEMPTS", "8"))

# ===================== پیام همگانی (Broadcast) =====================
BROADCAST_MESSAGES_PER_SECOND = int(os.getenv("BROADCAST_MESSAGES_PER_SECOND", "20"))
BROADCAST_EXPIRY_SOON_DAYS = int(os.getenv("BROADCAST_EXPIRY_SOON_DAYS", "3"))

# ===================== اعلان‌های کمبود حجم / نزدیک انقضا =====================
# بازه اجرای حلقه پس‌زمینه (دقیقه؛ 0 = غیرفعال). پیش‌فرض 5 برای اعلان سریع پایان سرویس تست
SERVICE_NOTIFY_INTERVAL_MINUTES = float(os.getenv("SERVICE_NOTIFY_INTERVAL_MINUTES", "5"))
# اندازه صفحه در دریافت گروهی کاربران پنل (GET /api/users?offset=&limit=)
SERVICE_NOTIFY_BATCH_SIZE = int(os.getenv("SERVICE_NOTIFY_BATCH_SIZE", "100"))
# تأخیر بین صفحات دریافت کاربران از پنل (ثانیه - محدودیت نرخ)
SERVICE_NOTIFY_BATCH_DELAY_SECONDS = float(os.getenv("SERVICE_NOTIFY_BATCH_DELAY_SECONDS", "0.2"))
# تأخیر بین ارسال پیام‌های اعلان به کاربران (ثانیه - محدودیت نرخ)
SERVICE_NOTIFY_SEND_DELAY_SECONDS = float(os.getenv("SERVICE_NOTIFY_SEND_DELAY_SECONDS", "0.05"))

# ===================== تنظیمات سیستم دعوت =====================
REFERRAL_BONUS_COUNT = 5          # تعداد دعوت لازم برای دریافت جایزه
REFERRAL_BONUS_DESCRIPTION = "۱ هفته کانفیگ رایگان"

# ===================== پلن‌های فروش (فقط Seed اولیه) =====================
# type: "volume" یا "unlimited"
PLANS = {
    "vol_30":  {"title": "۳۰ گیگابایت",        "price": 90000,  "type": "volume",    "volume_gb": 30,  "duration_days": 30},
    "vol_40":  {"title": "۴۰ گیگابایت",        "price": 120000, "type": "volume",    "volume_gb": 40,  "duration_days": 30},
    "vol_50":  {"title": "۵۰ گیگابایت",        "price": 150000, "type": "volume",    "volume_gb": 50,  "duration_days": 30},
    "vol_100": {"title": "۱۰۰ گیگابایت",       "price": 300000, "type": "volume",    "volume_gb": 100, "duration_days": 30},
    "unl_1u":  {"title": "نامحدود (۱ کاربره)", "price": 140000, "type": "unlimited", "users": 1,       "duration_days": 30},
    "unl_2u":  {"title": "نامحدود (۲ کاربره)", "price": 190000, "type": "unlimited", "users": 2,       "duration_days": 30},
}


def format_toman(amount: int) -> str:
    """فرمت زیبای عدد به تومان با جداکننده هزارگان"""
    return f"{amount:,} تومان".replace(",", "٬")

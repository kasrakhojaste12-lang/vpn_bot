# -*- coding: utf-8 -*-
"""
تنظیمات اصلی ربات

همه مقادیر حساس (توکن ربات، آیدی ادمین‌ها، اطلاعات کارت، اعتبارنامه‌های پنل مدیریت)
از فایل `.env` (کنار همین فایل) یا متغیرهای محیطی خوانده می‌شوند.
نمونه کامل مقادیر در فایل `.env.example` قرار دارد.

هیچ مقدار حساسی در این فایل هاردکد نشده است.
"""
import math
import os
from pathlib import Path


def _load_env_file(path: Path) -> None:
    """بارگذاری ساده فایل .env (بدون وابستگی خارجی).

    متغیرهایی که از قبل در محیط تنظیم شده‌اند بازنویسی نمی‌شوند.
    پشتیبانی از خطوط `KEY=VALUE`، مقادیر داخل کوتیشن و کامنت‌های `#`.
    """
    if not path.is_file():
        return
    try:
        content = path.read_text(encoding="utf-8")
    except OSError:
        return
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not key:
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].rstrip()
        if key not in os.environ:
            os.environ[key] = value


_load_env_file(Path(__file__).resolve().parent / ".env")


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on", "y")


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw.strip())
    except ValueError:
        return default


def _env_nonnegative_float(name: str, default: float) -> float:
    try:
        value = float(os.getenv(name, ""))
    except ValueError:
        return default
    return value if math.isfinite(value) and value >= 0 else default


# ===================== تنظیمات پایه ربات =====================
# توکن ربات را از @BotFather دریافت کنید و در .env قرار دهید
BOT_TOKEN = os.getenv("BOT_TOKEN", "")

# لیست آیدی عددی ادمین‌ها (چند ادمین را با کاما جدا کنید)
ADMIN_IDS = [int(x) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip().lstrip("-").isdigit()]

DB_NAME = os.getenv("DB_NAME", "vpnbot.db")

# ===================== اطلاعات کارت بانکی =====================
CARD_NUMBER = os.getenv("CARD_NUMBER", "0000-0000-0000-0000")
CARD_HOLDER_NAME = os.getenv("CARD_HOLDER_NAME", "نام صاحب کارت")

# ===================== لینک‌های پشتیبانی/کانال =====================
SUPPORT_USERNAME = os.getenv("SUPPORT_USERNAME", "@YourSupportUsername")
CHANNEL_LINK = os.getenv("CHANNEL_LINK", "@YourChannel")
TUTORIAL_LINK = os.getenv("TUTORIAL_LINK", "")  # لینک پست آموزش نصب

# ===================== Mini App (وب‌اپلیکیشن تلگرام) =====================
# آدرس HTTPS که به پورت WEBAPP_PORT این سرور وصل است (مثلاً از طریق Nginx/Caddy یا Cloudflare Tunnel).
# تلگرام فقط آدرس HTTPS قبول می‌کند. اگر خالی باشد، دکمه‌های Mini App نمایش داده نمی‌شوند.
WEBAPP_URL = os.getenv("WEBAPP_URL", "")          # مثال: https://vpn.example.com/
WEBAPP_HOST = os.getenv("WEBAPP_HOST", "127.0.0.1")
WEBAPP_PORT = _env_int("WEBAPP_PORT", 8080)

# ===================== پنل مدیریت وب =====================
# پنل روی همان سرور aiohttp (WEBAPP_HOST:WEBAPP_PORT) و در مسیر /admin سرو می‌شود.
ADMIN_PANEL_ENABLED = _env_bool("ADMIN_PANEL_ENABLED", True)
# اعتبارنامه‌های ادمین پنل (اختیاری): اگر تنظیم شوند، هنگام استارت در دیتابیس همگام می‌شوند.
ADMIN_PANEL_USERNAME = os.getenv("ADMIN_PANEL_USERNAME", "")
ADMIN_PANEL_PASSWORD = os.getenv("ADMIN_PANEL_PASSWORD", "")            # رمز خام (فقط برای راه‌اندازی اولیه)
ADMIN_PANEL_PASSWORD_HASH = os.getenv("ADMIN_PANEL_PASSWORD_HASH", "")  # خروجی: python -m admin_panel.manage hash
# اگر هنگام اولین راه‌اندازی (قبل از ساخت ادمین) مقدار داشته باشد، در فرم راه‌اندازی اولیه پرسیده می‌شود.
ADMIN_SETUP_TOKEN = os.getenv("ADMIN_SETUP_TOKEN", "")
ADMIN_SESSION_HOURS = _env_int("ADMIN_SESSION_HOURS", 12)
# auto | 1 | 0  (در حالت auto بر اساس HTTPS بودن درخواست/پروکسی تعیین می‌شود)
ADMIN_COOKIE_SECURE = os.getenv("ADMIN_COOKIE_SECURE", "auto").strip().lower()

# استایل بومی دکمه‌ها (Bot API 9.4+: primary/success/danger). در صورت پشتیبانی کتابخانه استفاده می‌شود.
USE_NATIVE_BUTTON_STYLE = _env_bool("USE_NATIVE_BUTTON_STYLE", True)

# ===================== PasarGuard Panel Integration =====================
# پنل PasarGuard برای ساخت خودکار کانفیگ پس از تایید سفارش.
# همه مقادیر از .env خوانده می‌شوند؛ در پنل وب (تب «پنل PasarGuard») هم می‌توان
# مقادیر را بازنویسی کرد (مقادیر ذخیره‌شده در دیتابیس بر .env اولویت دارند).
PANEL_URL = os.getenv("PANEL_URL", "").strip().rstrip("/")
PANEL_USERNAME = os.getenv("PANEL_USERNAME", "")
PANEL_PASSWORD = os.getenv("PANEL_PASSWORD", "")
# کلید API پنل (فرمت pg_key_...)؛ در صورت وجود به‌جای نام کاربری/رمز استفاده می‌شود
PANEL_API_KEY = os.getenv("PANEL_API_KEY", "").strip()
# auto | api_key | password  (auto: اگر کلید API باشد api_key، وگرنه password)
PANEL_AUTH_MODE = (os.getenv("PANEL_AUTH_MODE", "auto") or "auto").strip().lower()
# شناسه گروه‌های پیش‌فرض پنل (با کاما جدا شوند) - تعیین‌کننده اینباندهای کاربر
PANEL_GROUP_IDS = [int(x) for x in os.getenv("PANEL_GROUP_IDS", "").replace(" ", "").split(",") if x.isdigit()]
PANEL_TIMEOUT_SECONDS = _env_int("PANEL_TIMEOUT_SECONDS", 15)
# پایه backoff برای تلاش مجدد HTTP کلاینت پنل روی خطای شبکه/5xx (ثانیه)
PANEL_HTTP_BACKOFF_SECONDS = _env_nonnegative_float("PANEL_HTTP_BACKOFF_SECONDS", 0.5)
# فاصله اجرای حلقه تلاش مجدد خودکار (ثانیه)؛ 0 = غیرفعال
PANEL_RETRY_INTERVAL_SECONDS = _env_int("PANEL_RETRY_INTERVAL_SECONDS", 60)
# پایه backoff برای تلاش مجدد خودکار (ثانیه)
PANEL_RETRY_BASE_SECONDS = _env_int("PANEL_RETRY_BASE_SECONDS", 60)
# حداکثر تلاش خودکار برای هر سفارش ناموفق (تلاش دستی محدودیتی ندارد)
PANEL_MAX_AUTO_ATTEMPTS = _env_int("PANEL_MAX_AUTO_ATTEMPTS", 8)
# مدت اعتبار «خرید معلق» پس از کمبود موجودی و شروع شارژ کیف پول (ساعت)
PENDING_PURCHASE_TTL_HOURS = max(1, _env_int("PENDING_PURCHASE_TTL_HOURS", 24))

SERVICE_NOTIFY_INTERVAL_MINUTES = _env_nonnegative_float("SERVICE_NOTIFY_INTERVAL_MINUTES", 5.0)
SERVICE_NOTIFY_BATCH_SIZE = max(1, _env_int("SERVICE_NOTIFY_BATCH_SIZE", 100))
SERVICE_NOTIFY_BATCH_DELAY_SECONDS = _env_nonnegative_float("SERVICE_NOTIFY_BATCH_DELAY_SECONDS", 0.2)
SERVICE_NOTIFY_SEND_DELAY_SECONDS = _env_nonnegative_float("SERVICE_NOTIFY_SEND_DELAY_SECONDS", 0.05)

# ===================== پیام همگانی (Broadcast) =====================
# حداکثر سرعت ارسال پیام همگانی (پیام در ثانیه). برای رعایت محدودیت تلگرام بین ۱ تا ۲۵ نگه داشته می‌شود.
BROADCAST_MESSAGES_PER_SECOND = _env_int("BROADCAST_MESSAGES_PER_SECOND", 20)
# پنجره «نزدیک انقضا» برای دسته گیرندگان expired/near-expiry (روز)
BROADCAST_EXPIRY_SOON_DAYS = _env_int("BROADCAST_EXPIRY_SOON_DAYS", 3)

# ===================== تنظیمات سیستم دعوت =====================
REFERRAL_BONUS_COUNT = _env_int("REFERRAL_BONUS_COUNT", 5)          # تعداد دعوت لازم برای دریافت جایزه
REFERRAL_BONUS_DESCRIPTION = os.getenv("REFERRAL_BONUS_DESCRIPTION", "۱ هفته کانفیگ رایگان")

# ===================== پلن‌های فروش (فقط برای Seed اولیه دیتابیس) =====================
# پس از اولین اجرا، پلن‌ها از دیتابیس خوانده می‌شوند و از پنل مدیریت قابل ویرایش هستند.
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

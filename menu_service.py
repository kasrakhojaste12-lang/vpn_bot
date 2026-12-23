# -*- coding: utf-8 -*-
"""
سرویس منوی داینامیک و متن‌های ربات

منوها و متن‌ها در هر تعامل از دیتابیس خوانده می‌شوند؛ بنابراین هر تغییری در
پنل مدیریت بلافاصله (بدون ری‌استارت) در ربات اعمال می‌شود.

انواع اکشن گزینه‌ها:
  text              نمایش متن پاسخ (response_text)
  submenu           نمایش دکمه‌های فرزند + دکمه بازگشت خودکار به والد
  builtin           اکشن داخلی ربات (سرویس‌های من، تمدید، شروع شارژ)
  plan_list         لیست پلن‌های یک دسته از جدول plans (مدیریت پلن‌ها در تب «پلن‌ها»)
  goto              پرش به منوی دیگر (مقصد در action_key؛ 0 = منوی اصلی)
  url / webapp      لینک / وب‌اپ
  confirm_purchase  دکمه «تأیید خرید» در صفحه تأیید خرید (شروع فرایند خرید از کیف پول)
  purchase_confirm  گروه سیستمی «صفحه تأیید خرید»: در منو دکمه نیست؛ فرزندانش
                    (تأیید/انصراف/...) در صفحه خلاصه پلن نمایش داده می‌شوند.

رنگ دکمه‌ها:
  - Bot API 9.4+ فیلد `style` روی دکمه‌های اینلاین دارد (primary/success/danger).
  - اگر نسخه کتابخانه aiogram نصب‌شده این فیلد را داشته باشد و
    USE_NATIVE_BUTTON_STYLE فعال باشد، از همان استفاده می‌شود.
  - در غیر این صورت (یا برای رنگ‌های دیگر) از پیشوند ایموجی رنگی
    (🟢🔴🔵🟡⚪) استفاده می‌شود.
"""
from __future__ import annotations

import html
import logging
import re
from datetime import datetime

import config
import custom_volume
import database as db
from callback_data import (
    ConfirmPurchaseCallback,
    DiscountApplyCallback,
    DiscountRemoveCallback,
    DynamicBackCallback,
    DynamicMenuCallback,
    PlanCallback,
    PurchaseCancelCallback,
    PurchaseTopupCallback,
)
import defaults as default_values
from config import format_toman
from defaults import STANDARD_VARIABLES, get_default_texts

try:
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo
except Exception:  # pragma: no cover - فقط برای واردکردن در محیط‌های خاص
    InlineKeyboardButton = None  # type: ignore
    InlineKeyboardMarkup = None  # type: ignore
    WebAppInfo = None  # type: ignore

logger = logging.getLogger(__name__)


# ===================== تعریف رنگ‌ها و اکشن‌ها =====================

COLORS: dict[str, dict] = {
    "default": {"label": "پیش‌فرض (بدون رنگ)", "kind": "default"},
    "primary": {"label": "آبی — Primary (استایل تلگرام)", "kind": "native", "style": "primary", "emoji": "🔵"},
    "success": {"label": "سبز — Success (استایل تلگرام)", "kind": "native", "style": "success", "emoji": "🟢"},
    "danger": {"label": "قرمز — Danger (استایل تلگرام)", "kind": "native", "style": "danger", "emoji": "🔴"},
    "emoji_green": {"label": "سبز 🟢 (ایموجی)", "kind": "emoji", "emoji": "🟢"},
    "emoji_red": {"label": "قرمز 🔴 (ایموجی)", "kind": "emoji", "emoji": "🔴"},
    "emoji_blue": {"label": "آبی 🔵 (ایموجی)", "kind": "emoji", "emoji": "🔵"},
    "emoji_yellow": {"label": "زرد 🟡 (ایموجی)", "kind": "emoji", "emoji": "🟡"},
    "emoji_white": {"label": "سفید ⚪ (ایموجی)", "kind": "emoji", "emoji": "⚪"},
}

# ویژگی‌های هر نوع اکشن برای اعتبارسنجی و نمایش در پنل
ACTION_TYPES: dict[str, dict] = {
    "text": {
        "label": "نمایش متن پاسخ",
        "creatable": True,
        "needs_response": True,
        "needs_url": False,
        "hint": "با کلیک روی دکمه، متن پاسخ نمایش داده می‌شود و دکمه بازگشت به منوی والد اضافه می‌شود.",
    },
    "submenu": {
        "label": "باز کردن زیرمنو (نمایش دکمه‌های فرزند)",
        "creatable": True,
        "needs_response": False,
        "needs_url": False,
        "hint": "با کلیک روی دکمه، دکمه‌های فرزند این گزینه نمایش داده می‌شوند. متن سرصفحه اختیاری است.",
    },
    "builtin": {
        "label": "اکشن داخلی ربات",
        "creatable": True,
        "needs_response": False,
        "needs_url": False,
        "hint": "فرایند داخلی ربات را اجرا می‌کند؛ متن دکمه، رنگ و جای آن قابل تغییر است اما منطق آن ثابت است.",
    },
    "plan_list": {
        "label": "لیست پلن‌های یک دسته (خرید)",
        "creatable": True,
        "needs_response": False,
        "needs_url": False,
        "hint": "پلن‌های این دسته به‌صورت خودکار از بخش «پلن‌ها» ساخته می‌شوند و با تغییر قیمت/عنوان/نوع پلن بلافاصله به‌روز می‌شوند.",
    },
    "goto": {
        "label": "پرش به منوی دیگر",
        "creatable": True,
        "needs_response": False,
        "needs_url": False,
        "hint": "با کلیک، منوی مقصد (زیرمنو، متن یا لیست پلن) نمایش داده می‌شود.",
    },
    "url": {
        "label": "باز کردن لینک (URL)",
        "creatable": True,
        "needs_response": False,
        "needs_url": True,
        "hint": "لینک باید با http:// یا https:// یا tg:// شروع شود.",
    },
    "webapp": {
        "label": "وب‌اپ / Mini App",
        "creatable": True,
        "needs_response": False,
        "needs_url": True,
        "hint": "برای وب‌اپ باید لینک با https:// شروع شود. اگر خالی بگذارید از WEBAPP_URL محیط استفاده می‌شود.",
    },
    "confirm_purchase": {
        "label": "تأیید خرید از کیف پول (شروع فرایند خرید)",
        "creatable": True,
        "needs_response": False,
        "needs_url": False,
        "allowed_parent_types": ["purchase_confirm"],
        "hint": "این دکمه فقط داخل «صفحه تأیید خرید» قرار می‌گیرد و با کلیک روی آن خرید از کیف پول انجام می‌شود. متن، رنگ و ترتیب آن قابل تغییر است.",
    },
    "discount_code": {
        "label": "کد تخفیف (اعمال/حذف کد تخفیف)",
        "creatable": True,
        "needs_response": False,
        "needs_url": False,
        "allowed_parent_types": ["purchase_confirm"],
        "hint": "این دکمه در صفحه تأیید خرید (و حالت کمبود موجودی) نمایش داده می‌شود. «متن دکمه» برچسب حالت اعمال کد و فیلد «متن پاسخ» برچسب حالت حذف کد اعمال‌شده است. متن، رنگ، ترتیب و فعال/غیرفعال بودن آن قابل تغییر است.",
    },
    "wallet_topup": {
        "label": "شارژ کیف پول (فقط در حالت کمبود موجودی)",
        "creatable": True,
        "needs_response": False,
        "needs_url": False,
        "allowed_parent_types": ["purchase_confirm"],
        "hint": "فقط وقتی موجودی کیف پول برای پرداخت کافی نیست، جای دکمه «تأیید و پرداخت» را می‌گیرد و جریان شارژ کیف پول را با حفظ خرید معلق شروع می‌کند. متن، رنگ، ترتیب و فعال/غیرفعال بودن آن قابل تغییر است.",
    },
    "custom_volume": {
        "label": "حجم دلخواه (فقط داخل لیست پلن‌های حجمی)",
        "creatable": True,
        "needs_response": False,
        "needs_url": False,
        "allowed_parent_types": ["plan_list"],
        "hint": "گزینه «حجم دلخواه» در لیست پلن‌های حجمی نمایش داده می‌شود و با کلیک روی آن کاربر حجم را وارد می‌کند. متن دکمه، رنگ، ترتیب و فعال/غیرفعال بودن آن قابل تغییر است؛ حداقل/حداکثر حجم، قیمت هر گیگابایت و مدت اعتبار از بخش «حجم دلخواه» در تب پلن‌ها تنظیم می‌شوند.",
    },
    "purchase_confirm": {
        "label": "صفحه تأیید خرید (گروه سیستمی دکمه‌ها)",
        "creatable": False,
        "needs_response": False,
        "needs_url": False,
        "hint": "این گروه در منوی ربات دکمه نیست؛ دکمه‌های فرزند آن پس از انتخاب پلن در «صفحه تأیید خرید» نمایش داده می‌شوند. متن این گروه، متن خلاصه پلن است.",
    },
}

# فقط یک گروه «صفحه تأیید خرید» در کل منو مجاز است و قابل حذف نیست
SYSTEM_CONTAINER_TYPES = ("purchase_confirm",)
# گزینه‌هایی که می‌توانند فرزند داشته باشند (plan_list فقط برای گزینه حجم دلخواه)
PARENT_CAPABLE_TYPES = ("submenu", "purchase_confirm", "plan_list")
# مقصدهای مجاز برای اکشن goto
GOTO_TARGET_TYPES = ("submenu", "text", "plan_list")

PLAN_CATEGORIES: dict[str, str] = {
    "unlimited": "نامگذاری / پلن‌های نامحدود",
    "volume": "حجمی / پلن‌های حجمی",
    "special": "پیشنهاد ویژه (نمایش همه پلن‌ها)",
}

BUILTIN_ACTIONS: dict[str, str] = {
    "menu_my_services": "📦 سرویس‌های من (لیست خریدهای کاربر)",
    "menu_renew": "♻️ تمدید سرویس (لیست سرویس‌های قابل تمدید کاربر)",
    "start_charge": "💳 شروع شارژ کیف پول (نمایش اطلاعات کارت و دریافت فیش)",
    "get_trial": "🎁 دریافت تست رایگان (ساخت کاربر تست در پنل PasarGuard)",
}

_PLACEHOLDER_RE = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}")


# ===================== تشخیص پشتیبانی استایل بومی =====================

def native_style_supported() -> bool:
    """آیا InlineKeyboardButton کتابخانه aiogram فیلد style (Bot API 9.4+) را دارد؟"""
    if InlineKeyboardButton is None:
        return False
    fields = getattr(InlineKeyboardButton, "model_fields", {})
    return "style" in fields


def native_style_enabled() -> bool:
    return bool(getattr(config, "USE_NATIVE_BUTTON_STYLE", True)) and native_style_supported()


def color_render_mode(color: str) -> tuple[str | None, str]:
    """(مقدار style بومی یا None، پیشوند ایموجی یا رشته خالی) برای یک رنگ"""
    info = COLORS.get(color or "default", COLORS["default"])
    kind = info.get("kind")
    if kind == "native":
        if native_style_enabled():
            return info["style"], ""
        return None, info["emoji"]
    if kind == "emoji":
        return None, info["emoji"]
    return None, ""


def decorate_label(label: str, color: str) -> str:
    """برچسب نهایی دکمه (با پیشوند ایموجی در صورت نیاز)"""
    _style, emoji = color_render_mode(color)
    label = (label or "").strip()
    if emoji:
        return f"{emoji} {label}".strip()
    return label


# ===================== ساخت دکمه‌ها =====================

def _webapp_url(item: dict) -> str:
    url = (item.get("url") or "").strip() or getattr(config, "WEBAPP_URL", "")
    return url if url.startswith("https://") else ""


def _goto_target(item: dict) -> int:
    try:
        return max(0, int(str(item.get("action_key") or "0").strip()))
    except (TypeError, ValueError):
        return 0


def build_button(item: dict, quote_token: str | None = None, flow_context: dict | None = None):
    """ساخت InlineKeyboardButton از یک ردیف menu_items. در صورت غیرقابل‌نمایش None.

    quote_token و flow_context فقط برای دکمه‌های داخل «صفحه تأیید خرید» لازم است.
    """
    if InlineKeyboardButton is None:
        return None
    action_type = item.get("action_type")
    if action_type == "purchase_confirm":
        return None  # گروه سیستمی، خودش دکمه نیست

    raw_label = item.get("label", "")
    if action_type == "discount_code":
        if flow_context is None:
            return None
        if flow_context.get("discount_applied"):
            raw_label = (item.get("response_text") or "").strip() or "❌ حذف کد تخفیف"
    label = decorate_label(raw_label, item.get("color", "default"))
    if not label:
        return None

    kwargs: dict = {"text": label}

    if action_type == "builtin":
        action_key = item.get("action_key")
        if action_key not in BUILTIN_ACTIONS:
            return None
        kwargs["callback_data"] = action_key
    elif action_type in ("text", "submenu", "plan_list", "custom_volume"):
        kwargs["callback_data"] = DynamicMenuCallback(id=int(item["id"])).pack()
    elif action_type == "goto":
        target = _goto_target(item)
        if flow_context is not None:
            # داخل صفحه تأیید خرید/کمبود موجودی، دکمه پرش همان «انصراف» است
            kwargs["callback_data"] = PurchaseCancelCallback(target_id=target).pack()
        elif target > 0:
            kwargs["callback_data"] = DynamicMenuCallback(id=target).pack()
        else:
            kwargs["callback_data"] = DynamicBackCallback(target_id=0).pack()
    elif action_type == "confirm_purchase":
        if not quote_token or flow_context is None or flow_context.get("mode") != "normal":
            return None
        kwargs["callback_data"] = ConfirmPurchaseCallback(key=quote_token).pack()
    elif action_type == "discount_code":
        plan_key = str((flow_context or {}).get("plan_key") or "")
        if (flow_context or {}).get("discount_applied"):
            kwargs["callback_data"] = DiscountRemoveCallback(plan_key=plan_key).pack()
        else:
            kwargs["callback_data"] = DiscountApplyCallback(plan_key=plan_key).pack()
    elif action_type == "wallet_topup":
        if flow_context is None or flow_context.get("mode") != "shortage":
            return None
        pending_id = int((flow_context or {}).get("pending_id") or 0)
        if pending_id <= 0:
            return None
        kwargs["callback_data"] = PurchaseTopupCallback(pending_id=pending_id).pack()
    elif action_type == "url":
        url = (item.get("url") or "").strip()
        if not url:
            return None
        kwargs["url"] = url
    elif action_type == "webapp":
        url = _webapp_url(item)
        if not url or WebAppInfo is None:
            return None
        kwargs["web_app"] = WebAppInfo(url=url)
    else:
        return None

    style, _emoji = color_render_mode(item.get("color", "default"))
    if style and native_style_supported():
        kwargs["style"] = style
    return InlineKeyboardButton(**kwargs)


def _rows_from_items(items: list[dict], quote_token: str | None = None,
                     flow_context: dict | None = None) -> list[list]:
    """تبدیل لیست گزینه‌ها به ردیف‌های کیبورد بر اساس new_row"""
    rows: list[list] = []
    for item in items:
        button = build_button(item, quote_token=quote_token, flow_context=flow_context)
        if button is None:
            continue
        if not rows or int(item.get("new_row", 1)) == 1:
            rows.append([button])
        else:
            rows[-1].append(button)
    return rows


def _markup(rows: list[list]):
    if InlineKeyboardMarkup is None:
        return None
    return InlineKeyboardMarkup(inline_keyboard=rows)


# ===================== متن‌ها =====================

# متن‌های مسیرهای قدیمی (دکمه‌های پیام‌های قبلی) که متن اصلی‌شان اکنون در پاسخ گزینه منو است
_LEGACY_TEXT_DEFAULTS = {
    "tutorial_text": default_values.default_tutorial_text,
    "support_text": default_values.default_support_text,
    "buy_categories_text": default_values.default_buy_categories_text,
    "buy_category_header": default_values.default_category_header_text,
    "plan_summary_text": default_values.default_plan_summary_text,
    "wallet_balance_text": default_values.default_wallet_balance_text,
    "invite_text": default_values.default_invite_text,
    "btn_charge_wallet": lambda: "💳 شارژ کیف پول",
}


def default_text(key: str) -> str:
    defaults = get_default_texts()
    if key in defaults:
        return defaults[key][0]
    factory = _LEGACY_TEXT_DEFAULTS.get(key)
    return factory() if factory else ""


async def get_template(key: str) -> str:
    value = await db.get_text(key)
    if value is None:
        return default_text(key)
    return value


def base_context() -> dict[str, str]:
    now = datetime.now()
    return {
        "date": now.strftime("%Y/%m/%d"),
        "time": now.strftime("%H:%M"),
        "channel": str(getattr(config, "CHANNEL_LINK", "")),
        "support": str(getattr(config, "SUPPORT_USERNAME", "")),
        "card_number": str(getattr(config, "CARD_NUMBER", "")),
        "card_holder": str(getattr(config, "CARD_HOLDER_NAME", "")),
        "tutorial_link": str(getattr(config, "TUTORIAL_LINK", "")),
        "referral_target": str(getattr(config, "REFERRAL_BONUS_COUNT", "")),
        "referral_reward": str(getattr(config, "REFERRAL_BONUS_DESCRIPTION", "")),
    }


def render(template: str, **values) -> str:
    """جایگذاری امن {placeholder}ها. placeholderهای ناشناخته دست‌نخورده می‌مانند."""
    ctx = base_context()
    for key, value in values.items():
        if value is not None:
            ctx[key] = str(value)

    def _replace(match: re.Match) -> str:
        name = match.group(1)
        if name in ctx:
            return ctx[name]
        return match.group(0)

    return _PLACEHOLDER_RE.sub(_replace, template or "")


async def text(key: str, **values) -> str:
    """خواندن متن از دیتابیس (یا پیش‌فرض) و جایگذاری متغیرها"""
    template = await get_template(key)
    return render(template, **values)


def safe_first_name(first_name: str | None) -> str:
    """نام کاربر برای درج در پیام HTML (جلوگیری از تزریق تگ)"""
    return html.escape(first_name or "")


# ===================== اطلاعات کاربر برای متغیرهای پویا =====================

_bot_username_cache: str | None = None


def reset_bot_username_cache() -> None:
    """برای تست‌ها: پاک‌کردن کش نام کاربری ربات"""
    global _bot_username_cache
    _bot_username_cache = None


async def get_bot_username(bot=None) -> str:
    global _bot_username_cache
    if _bot_username_cache:
        return _bot_username_cache
    if bot is None:
        return ""
    try:
        me = await bot.get_me()
        username = getattr(me, "username", None)
        if username:
            _bot_username_cache = str(username)
            return _bot_username_cache
    except Exception:
        logger.debug("get_me failed", exc_info=True)
    return ""


async def user_context(telegram_id: int | None, bot=None) -> dict:
    """متغیرهای وابسته به کاربر برای متن‌های منو: {balance}، {invite_link}، {invite_count}، {remaining}"""
    if not telegram_id:
        return {}
    user = await db.get_user(int(telegram_id))
    wallet = await db.get_wallet_summary(telegram_id)
    balance = format_toman(wallet["available"])
    if wallet["held"]:
        balance += f" (قابل‌استفاده)\n🔒 رزرو شده: {format_toman(wallet['held'])}"
    invite_count = int(user["invite_count"]) if user else 0
    try:
        target = int(getattr(config, "REFERRAL_BONUS_COUNT", 0) or 0)
    except (TypeError, ValueError):
        target = 0
    remaining = max(target - invite_count, 0)
    username = await get_bot_username(bot)
    link_user = username or "bot"
    invite_link = f"https://t.me/{link_user}?start=ref_{int(telegram_id)}"
    return {
        "balance": balance,
        "invite_count": str(invite_count),
        "remaining": str(remaining),
        "invite_link": invite_link,
        "user_id": str(int(telegram_id)),
        "username": (user or {}).get("username") or "",
    }


# ===================== ناوبری و بازگشت =====================

def _back_row(target_id: int, label: str):
    button = InlineKeyboardButton(
        text=label,
        callback_data=DynamicBackCallback(target_id=target_id).pack(),
    )
    return [button]


async def effective_back_target(parent_id: int | None) -> int:
    """مقصد بازگشت برای صفحه‌های داخل یک والد.

    اگر والد، گروه سیستمی «صفحه تأیید خرید» باشد، بازگشت به والدِ آن گروه
    (مثلاً زیرمنوی خرید) یا منوی اصلی انجام می‌شود.
    """
    if parent_id is None:
        return 0
    parent = await db.get_menu_item(int(parent_id))
    if parent and parent.get("action_type") == "purchase_confirm":
        return int(parent["parent_id"]) if parent.get("parent_id") is not None else 0
    return int(parent_id)


async def build_main_menu_markup():
    items = await db.get_menu_children(None, only_active=True)
    return _markup(_rows_from_items(items))


async def build_submenu_markup(item: dict):
    """کیبورد یک زیرمنو: گزینه‌های فعال فرزند + دکمه بازگشت خودکار به والد"""
    children = await db.get_menu_children(int(item["id"]), only_active=True)
    rows = _rows_from_items(children)
    back_label = await get_template("btn_back")
    target = await effective_back_target(item.get("parent_id"))
    rows.append(_back_row(target, back_label))
    return _markup(rows)


async def build_back_markup(parent_id: int | None):
    """دکمه بازگشت برای صفحه‌های متنی/لیست پلن: به منوی اصلی یا منوی والد"""
    target = await effective_back_target(parent_id)
    if target <= 0:
        label = await get_template("btn_back_main")
        target = 0
    else:
        label = await get_template("btn_back")
    return _markup([_back_row(target, label)])


async def back_to_main_markup():
    """دکمه «بازگشت به منوی اصلی» با برچسب قابل ویرایش از جدول متن‌ها"""
    label = await get_template("btn_back_main")
    return _markup([_back_row(0, label)])


# ===================== نماهای منو =====================

async def main_menu_view(first_name: str | None = "", extra: dict | None = None) -> tuple[str, object]:
    """(متن خوش‌آمدگویی، کیبورد منوی اصلی) - هر دو از دیتابیس"""
    message = await text("welcome", first_name=safe_first_name(first_name), **(extra or {}))
    markup = await build_main_menu_markup()
    return message, markup


async def submenu_view(item: dict, first_name: str | None = "", extra: dict | None = None) -> tuple[str, object]:
    template = item.get("response_text") or item.get("label") or ""
    message = render(template, first_name=safe_first_name(first_name), **(extra or {}))
    markup = await build_submenu_markup(item)
    return message, markup


async def text_item_view(item: dict, first_name: str | None = "", extra: dict | None = None) -> tuple[str, object]:
    template = item.get("response_text") or ""
    message = render(template, first_name=safe_first_name(first_name), **(extra or {}))
    markup = await build_back_markup(item.get("parent_id"))
    return message, markup


def plan_duration_days_value(plan: dict) -> int:
    """تعداد روزهای اعتبار پلن؛ 0 یعنی بدون انقضا."""
    try:
        return max(0, int(plan.get("duration_days") or 0))
    except (TypeError, ValueError):
        return 0


async def plan_duration_text(plan: dict, duration_template: str | None = None,
                             no_expiry_template: str | None = None) -> str:
    """برچسب قابل ویرایش مدت اعتبار پلن (مثل «30 روزه» یا «بدون انقضا»)."""
    days = plan_duration_days_value(plan)
    if days > 0:
        tpl = duration_template if duration_template is not None else await get_template("plan_duration_label")
        return render(tpl, days=str(days))
    tpl = no_expiry_template if no_expiry_template is not None else await get_template("plan_no_expiry_label")
    return tpl


async def plan_list_view(item: dict, extra: dict | None = None) -> tuple[str, object]:
    """نمای یک دسته از پلن‌ها: متن سرصفحه + دکمه هر پلن از جدول plans + بازگشت به والد"""
    category = item.get("action_key") or "volume"
    template = item.get("response_text") or default_values.default_category_header_text()
    category_title = html.escape(str(item.get("label") or ""))
    message = render(template, category_title=category_title, **(extra or {}))

    rows: list[list] = []
    if InlineKeyboardButton is not None:
        plans = await db.list_plans()
        duration_tpl = await get_template("plan_duration_label")
        no_expiry_tpl = await get_template("plan_no_expiry_label")
        for plan in plans:
            if category == "special" or plan.get("type") == category:
                duration_label = await plan_duration_text(
                    plan, duration_template=duration_tpl,
                    no_expiry_template=no_expiry_tpl,
                )
                label = (
                    f"{plan['title']} - {duration_label} - "
                    f"{format_toman(int(plan['price']))}"
                )
                rows.append([
                    InlineKeyboardButton(
                        text=label,
                        callback_data=PlanCallback(key=str(plan["plan_key"])).pack(),
                    )
                ])
        # گزینه داینامیک «حجم دلخواه» (برچسب/رنگ/ترتیب از menu_items) فقط در دسته حجمی
        if category == "volume":
            settings = await custom_volume.get_settings()
            if settings.get("enabled"):
                children = await db.get_menu_children(int(item["id"]), only_active=True)
                for child in children:
                    if child.get("action_type") != "custom_volume":
                        continue
                    button = build_button(child)
                    if button is None:
                        continue
                    if int(child.get("new_row", 1)) == 0 and rows:
                        rows[-1].append(button)
                    else:
                        rows.append([button])
    back_label = await get_template("btn_back")
    target = await effective_back_target(item.get("parent_id"))
    rows.append(_back_row(target, back_label))
    return message, _markup(rows)


async def confirm_purchase_view(plan: dict, balance: int, quote_token: str,
                                discount: dict | None = None,
                                *, shortage: int | None = None,
                                pending_id: int | None = None) -> tuple[str, object]:
    """صفحه خلاصه پلن / کمبود موجودی: متن و دکمه‌ها کاملاً از دیتابیس.

    - حالت عادی (`shortage is None`): متن از گروه purchase_confirm (یا
      discount_applied_text در صورت کد تخفیف) و دکمه‌ها از فرزندان فعال آن؛
      دکمه مخصوص کمبود (`wallet_topup`) در این حالت پنهان است.
    - حالت کمبود (`shortage` عدد): متن از `purchase_shortage_text` و دکمه‌ها از
      همان فرزندان فعال، با جایگزینی دکمه تأیید با دکمه شارژ (`wallet_topup`).
    ترتیب/برچسب/رنگ/فعال‌بودن همه دکمه‌ها از همان ردیف‌های menu_items می‌آید تا
    ربات و پیش‌نمایش پنل هیچ‌گاه از هم جدا نشوند.
    """
    plan_key = str(plan.get("plan_key") or "")
    price_int = int(plan.get("price") or 0)
    plan_duration = await plan_duration_text(plan)
    flow = await db.get_active_flow_item()

    percent = 0
    discount_amount = 0
    final_price = price_int
    if discount:
        percent = max(0, min(100, int(discount.get("percent") or 0)))
        discount_amount = (price_int * percent) // 100
        final_price = max(0, price_int - discount_amount)

    plan_title = html.escape(str(plan.get("title") or ""))
    if shortage is not None:
        shortage_int = max(0, int(shortage or 0))
        template = await get_template("purchase_shortage_text")
        message = render(
            template,
            plan_title=plan_title,
            price=format_toman(final_price),
            plan_price=format_toman(final_price),
            final_price=format_toman(final_price),
            original_price=format_toman(price_int),
            balance=format_toman(int(balance or 0)),
            shortage=format_toman(shortage_int),
            plan_duration=plan_duration,
            discount_code=html.escape(str((discount or {}).get("code") or "")),
            discount_percent=str(percent),
            discount_amount=format_toman(discount_amount),
        )
    elif discount:
        template = await get_template("discount_applied_text")
        message = render(
            template,
            plan_title=plan_title,
            plan_duration=plan_duration,
            plan_price=format_toman(price_int),
            original_price=format_toman(price_int),
            discount_code=html.escape(str(discount.get("code") or "")),
            discount_percent=str(percent),
            discount_amount=format_toman(discount_amount),
            final_price=format_toman(final_price),
            balance=format_toman(int(balance or 0)),
        )
    else:
        template = (flow or {}).get("response_text") or default_values.default_plan_summary_text()
        message = render(
            template,
            plan_title=plan_title,
            plan_price=format_toman(price_int),
            balance=format_toman(int(balance or 0)),
            plan_duration=plan_duration,
        )

    mode = "shortage" if shortage is not None else "normal"
    flow_context = {
        "mode": mode,
        "plan_key": plan_key,
        "pending_id": int(pending_id or 0),
        "discount_applied": bool(discount),
    }
    rows: list[list] = []
    children: list[dict] = []
    if flow:
        children = await db.get_menu_children(int(flow["id"]), only_active=True)
        rows = _rows_from_items(children, quote_token=quote_token, flow_context=flow_context)

    if not children and InlineKeyboardButton is not None:
        # fallback فقط وقتی گروه سیستمی وجود ندارد (دیتابیس‌های بسیار قدیمی)
        apply_label = await get_template("btn_apply_discount")
        remove_label = await get_template("btn_remove_discount")
        buy = await db.get_menu_item_by_legacy_key("menu_buy")
        cancel_target = int(buy["id"]) if buy and buy.get("is_active") else 0
        fallback_items = []
        if shortage is None:
            fallback_items.append({
                "action_type": "confirm_purchase", "color": "default",
                "label": "✅ تایید و پرداخت از کیف پول",
            })
        else:
            fallback_items.append({
                "action_type": "wallet_topup", "color": "default",
                "label": "💳 شارژ کیف پول",
            })
        fallback_items.append({
            "action_type": "discount_code", "color": "default",
            "label": apply_label, "response_text": remove_label,
        })
        fallback_items.append({
            "action_type": "goto", "color": "default",
            "label": await get_template("btn_back"), "action_key": str(cancel_target),
        })
        rows = _rows_from_items(
            fallback_items, quote_token=quote_token, flow_context=flow_context
        )
    return message, _markup(rows)


async def purchase_shortage_view(plan: dict, balance: int, quote_token: str,
                                 shortage: int, discount: dict | None = None,
                                 pending_id: int | None = None) -> tuple[str, object]:
    """نمای حالت کمبود موجودی (wrapper خوانا برای confirm_purchase_view)."""
    return await confirm_purchase_view(
        plan, balance, quote_token, discount=discount,
        shortage=shortage, pending_id=pending_id,
    )


# ===================== اطلاعات متا برای پنل مدیریت =====================

def panel_meta() -> dict:
    return {
        "colors": [
            {
                "key": key,
                "label": info["label"],
                "kind": info["kind"],
                "native": info.get("style"),
                "emoji": info.get("emoji"),
            }
            for key, info in COLORS.items()
        ],
        "action_types": [
            {
                "key": key,
                "label": info["label"],
                "creatable": bool(info.get("creatable", True)),
                "allowed_parent_types": info.get("allowed_parent_types"),
                "hint": info.get("hint", ""),
            }
            for key, info in ACTION_TYPES.items()
        ],
        "builtin_actions": [
            {"key": key, "label": label} for key, label in BUILTIN_ACTIONS.items()
        ],
        "plan_categories": [
            {"key": key, "label": label} for key, label in PLAN_CATEGORIES.items()
        ],
        "goto_target_types": list(GOTO_TARGET_TYPES),
        "parent_capable_types": list(PARENT_CAPABLE_TYPES),
        "system_container_types": list(SYSTEM_CONTAINER_TYPES),
        "variables": STANDARD_VARIABLES,
        "native_style_supported": native_style_supported(),
        "native_style_enabled": native_style_enabled(),
        "webapp_configured": bool(getattr(config, "WEBAPP_URL", "")),
        "preview_context": base_context(),
        "default_plan_summary": default_values.default_plan_summary_text(),
        "default_category_header": default_values.default_category_header_text(),
    }

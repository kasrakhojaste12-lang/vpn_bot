# -*- coding: utf-8 -*-
"""تنظیمات، اعتبارسنجی و ساخت پلن پویا برای گزینه «حجم دلخواه».

حجم و قیمت هرگز از callback یا سمت کاربر خوانده نمی‌شوند؛ ورودی متنی در سرور
اعتبارسنجی می‌شود و قیمت/عنوان/مدت از تنظیمات ذخیره‌شده در دیتابیس ساخته می‌شوند.
طرح (plan) ساخته‌شده در plan_snapshot سفارش ذخیره می‌شود تا تاریخچه با تغییر
تنظیمات بعدی تغییر نکند.
"""
from __future__ import annotations

import re

import database as db
import defaults

CUSTOM_PLAN_KEY = "custom_volume"
PLAN_TYPE = "custom_volume"

SETTING_ENABLED = "custom_volume_enabled"
SETTING_MIN_GB = "custom_volume_min_gb"
SETTING_MAX_GB = "custom_volume_max_gb"
SETTING_PRICE_PER_GB = "custom_volume_price_per_gb"
SETTING_DURATION_DAYS = "custom_volume_duration_days"

DEFAULT_ENABLED = True
DEFAULT_MIN_GB = 10
DEFAULT_MAX_GB = 500
DEFAULT_PRICE_PER_GB = 3500
DEFAULT_DURATION_DAYS = 30

MIN_GB_LIMIT = 1
MAX_GB_LIMIT = 1_000_000
PRICE_PER_GB_LIMIT = 1_000_000_000
DURATION_DAYS_LIMIT = 3650

TEXT_PROMPT = "custom_volume_prompt_text"
TEXT_INVALID = "custom_volume_invalid_text"
TEXT_OUT_OF_RANGE = "custom_volume_out_of_range_text"
TEXT_TITLE_FORMAT = "custom_volume_title_format"
TEXT_CANCEL_LABEL = "custom_volume_cancel_label"
TEXT_DISABLED = "custom_volume_disabled_text"
TEXT_PRICE_CHANGED = "custom_volume_price_changed_text"

EDITABLE_TEXT_KEYS = (
    TEXT_PROMPT,
    TEXT_INVALID,
    TEXT_OUT_OF_RANGE,
    TEXT_TITLE_FORMAT,
    TEXT_CANCEL_LABEL,
    TEXT_DISABLED,
    TEXT_PRICE_CHANGED,
)

_DIGIT_TRANS = str.maketrans(
    "۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩",
    "01234567890123456789",
)
_NUMBER_RE = re.compile(r"^[0-9]+$")


def _default_text(key: str) -> str:
    defaults_map = defaults.get_default_texts()
    return defaults_map.get(key, ("", ""))[0]


def _parse_bool(raw, default: bool) -> bool:
    if raw is None:
        return bool(default)
    if isinstance(raw, bool):
        return raw
    text = str(raw).strip().lower()
    if text in ("1", "true", "yes", "on"):
        return True
    if text in ("0", "false", "no", "off"):
        return False
    return bool(default)


def _parse_int(raw, default: int, min_value: int, max_value: int) -> int:
    try:
        value = int(str(raw).strip()) if raw is not None else int(default)
    except (TypeError, ValueError):
        value = int(default)
    return max(min_value, min(max_value, value))


def settings_from_raw(raw: dict) -> dict:
    """ساخت تنظیمات نرمال از مقادیر خام app_settings (هم برای ربات هم اسنپ‌شات DB)."""
    raw = raw or {}
    return {
        "enabled": _parse_bool(raw.get(SETTING_ENABLED), DEFAULT_ENABLED),
        "min_gb": _parse_int(raw.get(SETTING_MIN_GB), DEFAULT_MIN_GB, MIN_GB_LIMIT, MAX_GB_LIMIT),
        "max_gb": _parse_int(raw.get(SETTING_MAX_GB), DEFAULT_MAX_GB, MIN_GB_LIMIT, MAX_GB_LIMIT),
        "price_per_gb": _parse_int(
            raw.get(SETTING_PRICE_PER_GB), DEFAULT_PRICE_PER_GB, 1, PRICE_PER_GB_LIMIT
        ),
        "duration_days": _parse_int(
            raw.get(SETTING_DURATION_DAYS), DEFAULT_DURATION_DAYS, 1, DURATION_DAYS_LIMIT
        ),
    }


def settings_to_raw(settings: dict) -> dict:
    return {
        SETTING_ENABLED: "1" if settings["enabled"] else "0",
        SETTING_MIN_GB: str(settings["min_gb"]),
        SETTING_MAX_GB: str(settings["max_gb"]),
        SETTING_PRICE_PER_GB: str(settings["price_per_gb"]),
        SETTING_DURATION_DAYS: str(settings["duration_days"]),
    }


async def get_settings() -> dict:
    all_settings = await db.get_all_settings()
    return settings_from_raw(all_settings)


async def save_settings(values: dict) -> dict:
    current = await get_settings()
    merged = dict(current)
    for key in ("enabled", "min_gb", "max_gb", "price_per_gb", "duration_days"):
        if values.get(key) is not None:
            merged[key] = values[key]
    for key, raw in settings_to_raw(merged).items():
        await db.set_setting(key, raw)
    return await get_settings()


async def get_text(key: str) -> str:
    raw = await db.get_text(key)
    if raw is None or not str(raw).strip():
        return _default_text(key)
    return str(raw)


async def get_title_template() -> str:
    return await get_text(TEXT_TITLE_FORMAT)


async def get_admin_payload() -> dict:
    settings = await get_settings()
    texts = {}
    for key in EDITABLE_TEXT_KEYS:
        texts[key] = await get_text(key)
    sample_volume = sample_volume_for(settings)
    sample_plan = plan_from_settings(sample_volume, settings, texts[TEXT_TITLE_FORMAT])
    return {
        "settings": settings,
        "texts": texts,
        "limits": {
            "min_gb": MIN_GB_LIMIT,
            "max_gb": MAX_GB_LIMIT,
            "price_per_gb": PRICE_PER_GB_LIMIT,
            "duration_days": DURATION_DAYS_LIMIT,
        },
        "defaults": {
            "enabled": DEFAULT_ENABLED,
            "min_gb": DEFAULT_MIN_GB,
            "max_gb": DEFAULT_MAX_GB,
            "price_per_gb": DEFAULT_PRICE_PER_GB,
            "duration_days": DEFAULT_DURATION_DAYS,
        },
        "sample_volume": sample_volume,
        "sample_plan": sample_plan,
        "text_keys": {
            "prompt": TEXT_PROMPT,
            "invalid": TEXT_INVALID,
            "out_of_range": TEXT_OUT_OF_RANGE,
            "title_format": TEXT_TITLE_FORMAT,
            "cancel_label": TEXT_CANCEL_LABEL,
            "disabled": TEXT_DISABLED,
            "price_changed": TEXT_PRICE_CHANGED,
        },
    }


def sample_volume_for(settings: dict) -> int:
    low = int(settings.get("min_gb") or DEFAULT_MIN_GB)
    high = int(settings.get("max_gb") or DEFAULT_MAX_GB)
    if high < low:
        high = low
    return max(low, min(50, high))


def is_custom_plan(plan: dict | None) -> bool:
    if not isinstance(plan, dict):
        return False
    return (
        str(plan.get("plan_key") or "") == CUSTOM_PLAN_KEY
        or str(plan.get("type") or "") == PLAN_TYPE
    )


def normalize_digits(raw: str) -> str:
    return str(raw or "").translate(_DIGIT_TRANS).strip()


def validate_volume_input(raw: str, settings: dict) -> tuple[int | None, str | None]:
    """اعتبارسنجی ورودی حجم؛ خروجی (volume, error) با error = invalid|out_of_range."""
    ascii_text = normalize_digits(raw)
    if not ascii_text or not _NUMBER_RE.fullmatch(ascii_text):
        return None, "invalid"
    if len(ascii_text) > 18:
        return None, "out_of_range"
    try:
        volume = int(ascii_text)
    except (TypeError, ValueError):
        return None, "invalid"
    if volume <= 0:
        return None, "out_of_range" if ascii_text == "0" else "invalid"
    low = int(settings.get("min_gb") or DEFAULT_MIN_GB)
    high = int(settings.get("max_gb") or DEFAULT_MAX_GB)
    if volume < low or volume > high:
        return None, "out_of_range"
    return volume, None


def duration_label(days: int) -> str:
    days = int(days or 0)
    if days <= 0:
        return "بدون انقضا"
    if days % 30 == 0:
        return f"{days // 30} ماهه"
    return f"{days} روزه"


def render_title(template: str, volume_gb: int, duration_days: int) -> str:
    values = {
        "volume": str(int(volume_gb)),
        "days": str(int(duration_days)),
        "duration": duration_label(duration_days),
    }
    text = template or _default_text(TEXT_TITLE_FORMAT)
    for key, value in values.items():
        text = text.replace("{" + key + "}", value)
    return text.strip()


def canonical_plan(volume_gb: int, price_per_gb: int, duration_days: int, title: str) -> dict:
    volume = int(volume_gb)
    ppg = int(price_per_gb)
    days = int(duration_days)
    return {
        "plan_key": CUSTOM_PLAN_KEY,
        "price": volume * ppg,
        "title": str(title),
        "type": PLAN_TYPE,
        "volume_gb": volume,
        "users": None,
        "duration_days": days,
        "price_per_gb": ppg,
        "custom_volume": True,
    }


def plan_from_settings(volume_gb: int, settings: dict, title_template: str) -> dict:
    volume = int(volume_gb)
    ppg = int(settings["price_per_gb"])
    days = int(settings["duration_days"])
    title = render_title(title_template, volume, days)
    return canonical_plan(volume, ppg, days, title)


async def plan_for_volume(volume_gb: int, settings: dict | None = None) -> dict | None:
    """پلن فعلی برای حجم دلخواه (فقط اگر فعال و در بازه مجاز باشد)."""
    settings = settings or await get_settings()
    if not settings.get("enabled"):
        return None
    try:
        volume = int(volume_gb)
    except (TypeError, ValueError):
        return None
    if volume < int(settings["min_gb"]) or volume > int(settings["max_gb"]):
        return None
    return plan_from_settings(volume, settings, await get_title_template())


async def plan_is_current(plan: dict | None) -> bool:
    if not is_custom_plan(plan):
        return False
    try:
        volume = int((plan or {}).get("volume_gb") or 0)
    except (TypeError, ValueError):
        return False
    if volume <= 0:
        return False
    current = await plan_for_volume(volume)
    return bool(current) and current == plan


async def renewal_plan_for_tx(tx: dict | None) -> dict | None:
    """پلن پویا برای تمدید سفارش حجم دلخواه (حجم ذخیره‌شده، قیمت/مدت فعلی)."""
    if not isinstance(tx, dict) or str(tx.get("plan_key") or "") != CUSTOM_PLAN_KEY:
        return None
    settings = await get_settings()
    if not settings.get("enabled"):
        return None
    volume = tx.get("volume_gb")
    snapshot = None
    if tx.get("plan_snapshot"):
        try:
            import json

            snapshot = json.loads(tx["plan_snapshot"])
        except (TypeError, ValueError):
            snapshot = None
    if isinstance(snapshot, dict):
        volume = snapshot.get("volume_gb", volume)
    try:
        volume = int(volume)
    except (TypeError, ValueError):
        return None
    if volume < 1 or volume > MAX_GB_LIMIT:
        return None
    return plan_from_settings(volume, settings, await get_title_template())


async def pending_volume(pending: dict | None) -> int | None:
    if not isinstance(pending, dict):
        return None
    try:
        volume = int(pending.get("custom_volume_gb") or 0)
    except (TypeError, ValueError):
        return None
    return volume if volume > 0 else None


async def pending_title(pending: dict) -> str:
    volume = await pending_volume(pending)
    if volume is None:
        return str((pending or {}).get("plan_key") or "")
    settings = await get_settings()
    return render_title(await get_title_template(), volume, int(settings["duration_days"]))


async def prompt_text(settings: dict | None = None) -> str:
    settings = settings or await get_settings()
    template = await get_text(TEXT_PROMPT)
    return template.replace("{min}", str(settings["min_gb"])).replace("{max}", str(settings["max_gb"]))


async def invalid_input_text(settings: dict | None = None) -> str:
    settings = settings or await get_settings()
    template = await get_text(TEXT_INVALID)
    return template.replace("{min}", str(settings["min_gb"])).replace("{max}", str(settings["max_gb"]))


async def out_of_range_text(settings: dict | None = None) -> str:
    settings = settings or await get_settings()
    template = await get_text(TEXT_OUT_OF_RANGE)
    return template.replace("{min}", str(settings["min_gb"])).replace("{max}", str(settings["max_gb"]))


async def disabled_text() -> str:
    return await get_text(TEXT_DISABLED)


async def cancel_label() -> str:
    return await get_text(TEXT_CANCEL_LABEL)


async def price_changed_text(plan: dict, old_price: int | None = None) -> str:
    from config import format_toman

    template = await get_text(TEXT_PRICE_CHANGED)
    values = {
        "volume": str(int(plan.get("volume_gb") or 0)),
        "price": format_toman(int(plan.get("price") or 0)),
        "price_per_gb": format_toman(int(plan.get("price_per_gb") or 0)),
        "old_price": format_toman(int(old_price or 0)),
    }
    for key, value in values.items():
        template = template.replace("{" + key + "}", value)
    return template

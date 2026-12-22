# -*- coding: utf-8 -*-
"""
جریان ساخت خودکار کانفیگ در پنل PasarGuard پس از تایید سفارش

وضعیت سفارش‌های خرید (transactions.status):
  awaiting_delivery  در انتظار تایید ادمین (pending)
  approved           در حال ساخت/تمدید در پنل (lock)
  provisioned        کانفیگ ساخته و به کاربر تحویل داده شد
  failed             ساخت/تحویل ناموفق؛ در صف تلاش مجدد خودکار/دستی
  delivered          (مسیر قدیمی تحویل دستی کانفیگ - همچنان پشتیبانی می‌شود)

Idempotency:
  - تغییر وضعیت با claim_transaction (atomic) انجام می‌شود؛ دو بار تایید همزمان
    فقط یک بار موفق می‌شود.
  - provisioned_services.transaction_id UNIQUE است؛ برای هر سفارش یک رکورد.
  - نام کاربری پنل برای سفارش جدید قطعی است: tg<telegram_id>_<order_id>
  - قبل از ساخت، وجود کاربر در پنل بررسی می‌شود؛ در صورت وجود دوباره ساخته نمی‌شود.
  - ستون applied نشان می‌دهد create/modify در پنل انجام شده؛ تلاش مجدد پس از آن
    دیگر حجم/زمان را دوباره اضافه نمی‌کند و فقط لینک را می‌گیرد و پیام را می‌فرستد.

قانون تمدید/افزایش حجم:
  اگر کاربر از قبل یک سرویس ساخته‌شده در پنل با وضعیت active یا expired داشته باشد
  (آخرین رکورد provisioned)، خرید جدید به‌جای ساخت کاربر جدید، همان کاربر پنل را ویرایش می‌کند:
    data_limit = data_limit فعلی + حجم پلن جدید  (اگر هر کدام 0=نامحدود باشد → 0)
    expire     = max(expire فعلی, اکنون) + مدت پلن جدید (اگر پلن مدت داشته باشد)
                 → سرویس فعال: مدت جدید روی زمان باقی‌مانده اضافه می‌شود
                 → سرویس منقضی: از همین حالا (اکنون + مدت جدید) شروع می‌شود
                 (اگر expire فعلی 0=بدون انقضا باشد → 0؛ اگر پلن مدت نداشته باشد → بدون تغییر)
  در غیر این صورت (کاربر پنلی قابل تمدید ندارد یا وضعیت آن disabled/on_hold/limited است)
  کاربر جدید tg<telegram_id>_<order_id> ساخته می‌شود.
"""
from __future__ import annotations

import asyncio
import html
import io
import json
import logging
import re
import time
from datetime import datetime

import config
import database as db
import instant_delivery
import menu_service
from pasarguard import (
    PanelConfig,
    PasarGuardAuthError,
    PasarGuardClient,
    PasarGuardConfigError,
    PasarGuardError,
    PasarGuardNotFound,
    PasarGuardUnavailable,
    get_panel_config,
)

logger = logging.getLogger(__name__)

GB = 1024 ** 3
MB = 1024 ** 2

STALE_APPROVED_SECONDS = 180

PANEL_STATUS_LABELS = {
    "active": "فعال",
    "disabled": "غیرفعال",
    "expired": "منقضی شده",
    "limited": "پایان حجم",
    "on_hold": "در انتظار شروع",
}


class ProvisioningError(Exception):
    """خطای اعتبارسنجی/وضعیت که مستقیماً به ادمین نمایش داده می‌شود"""

    def __init__(self, message: str = "", code: str | None = None):
        super().__init__(message)
        self.code = code


# ===================== ابزارها =====================

def plan_volume_bytes(plan: dict) -> int:
    """حجم پلن به بایت (0 = نامحدود در پنل PasarGuard)"""
    try:
        gb = plan.get("volume_gb")
        if gb is None:
            return 0
        gb = int(gb)
        return gb * GB if gb > 0 else 0
    except (TypeError, ValueError):
        return 0


def plan_duration_days(plan: dict) -> int:
    try:
        days = plan.get("duration_days")
        if days is None:
            return 0
        days = int(days)
        return days if days > 0 else 0
    except (TypeError, ValueError):
        return 0


def plan_expire_timestamp(plan: dict, now: int | None = None) -> int:
    days = plan_duration_days(plan)
    if days <= 0:
        return 0
    now = int(now if now is not None else time.time())
    return now + days * 86400


def build_panel_username(user_id: int, transaction_id: int) -> str:
    return f"tg{int(user_id)}_{int(transaction_id)}"


def format_traffic(num_bytes: int | None) -> str:
    try:
        value = int(num_bytes or 0)
    except (TypeError, ValueError):
        value = 0
    if value <= 0:
        return "0"
    if value >= GB:
        gb = value / GB
        return (f"{gb:.2f}".rstrip("0").rstrip(".")) + " گیگابایت"
    if value >= MB:
        mb = value / MB
        return (f"{mb:.1f}".rstrip("0").rstrip(".")) + " مگابایت"
    return f"{value} بایت"


def format_expiry(expire_ts: int | None) -> str:
    try:
        ts = int(expire_ts or 0)
    except (TypeError, ValueError):
        ts = 0
    if ts <= 0:
        return "بدون انقضا"
    try:
        return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")
    except (OverflowError, OSError, ValueError):
        return "بدون انقضا"


def parse_panel_expire(value) -> int:
    """تبدیل expire پاسخ پنل (ISO datetime یا timestamp) به unix seconds (0=بدون انقضا)"""
    if value is None or value == "" or value == 0:
        return 0
    if isinstance(value, (int, float)):
        ts = int(value)
        if ts > 10 ** 12:  # میلی‌ثانیه
            ts //= 1000
        return max(0, ts)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return 0
        try:
            return parse_panel_expire(int(text))
        except ValueError:
            pass
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
            return max(0, int(parsed.timestamp()))
        except ValueError:
            return 0
    return 0


def panel_status_label(status) -> str:
    key = str(status or "").lower()
    return PANEL_STATUS_LABELS.get(key, key or "نامشخص")


def plan_volume_label(plan: dict) -> str:
    if plan_volume_bytes(plan) <= 0:
        return "نامحدود"
    return f"{int(plan.get('volume_gb') or 0)} گیگابایت"


def make_qr_png(data: str) -> bytes:
    """ساخت تصویر QR به صورت PNG (bytes) برای ارسال در تلگرام"""
    import qrcode

    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=8, border=2)
    qr.add_data(data)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


async def get_client(cfg_override: PanelConfig | None = None) -> PasarGuardClient:
    cfg = cfg_override or await get_panel_config()
    if not cfg.configured:
        missing = []
        if not cfg.url:
            missing.append("آدرس پنل (PANEL_URL)")
        if cfg.effective_auth_mode == "api_key":
            if not cfg.api_key:
                missing.append("کلید API (PANEL_API_KEY)")
        elif not cfg.username or not cfg.password:
            missing.append("نام کاربری/رمز ادمین (PANEL_USERNAME / PANEL_PASSWORD)")
        detail = "، ".join(missing) if missing else "آدرس پنل و احراز هویت"
        raise PasarGuardConfigError(
            f"تنظیمات پنل PasarGuard کامل نیست: {detail} تنظیم نشده است. "
            "آن را در .env یا تب «پنل PasarGuard» پنل وب وارد کنید."
        )
    return PasarGuardClient(
        cfg,
        backoff_base=float(getattr(config, "PANEL_HTTP_BACKOFF_SECONDS", 0.5) or 0.0),
    )


# ===================== تنظیمات عمومی برای پنل وب =====================

async def get_settings_public() -> dict:
    cfg = await get_panel_config()
    row = await db.get_panel_settings_row() or {}
    return {
        "url": cfg.url,
        "username": cfg.username,
        "auth_mode": cfg.auth_mode,
        "effective_auth_mode": cfg.effective_auth_mode,
        "group_ids": cfg.group_ids,
        "has_password": bool(cfg.password),
        "has_api_key": bool(cfg.api_key),
        "configured": cfg.configured,
        "timeout": cfg.timeout,
        "overridden": {
            key: row.get(key) is not None
            for key in ("url", "username", "password", "api_key", "auth_mode", "group_ids")
        },
    }


async def test_panel_connection() -> dict:
    """تست اتصال با تنظیمات ذخیره‌شده؛ خطاها به‌صورت dict برگردانده می‌شوند."""
    try:
        client = await get_client()
        return await client.test_connection()
    except PasarGuardError as exc:
        return {"ok": False, "error": exc.message, "status": exc.status}


# ===================== اعلان‌ها =====================

async def _notify_admins(bot, text: str, reply_markup=None, *,
                         tx_id: int | None = None, kind: str = "new_purchase") -> None:
    if bot is None:
        return
    for admin_id in getattr(config, "ADMIN_IDS", []) or []:
        try:
            sent = await bot.send_message(admin_id, text, reply_markup=reply_markup)
            if tx_id is not None and sent is not None:
                message_id = getattr(sent, "message_id", None)
                if message_id:
                    try:
                        await db.record_admin_order_message(int(tx_id), int(admin_id),
                                                            int(message_id), kind)
                    except Exception:
                        logger.debug("ثبت شناسه پیام ادمین برای سفارش #%s ناموفق بود", tx_id)
        except Exception:
            pass


async def edit_admin_order_messages(bot, tx_id: int, text: str,
                                    reply_markup=None) -> int:
    """ویرایش تلاش‌شده پیام‌های اعلان ثبت‌شده ادمین‌ها برای یک سفارش (برای حذف دکمه‌ها)."""
    if bot is None:
        return 0
    try:
        rows = await db.get_admin_order_messages(int(tx_id))
    except Exception:
        return 0
    edited = 0
    for row in rows:
        try:
            await bot.edit_message_text(
                chat_id=int(row["admin_id"]),
                message_id=int(row["message_id"]),
                text=text,
                reply_markup=reply_markup,
            )
            edited += 1
        except Exception:
            continue
    return edited


async def _retry_kb(tx_id: int):
    try:
        from keyboards.admin_kb import get_retry_provisioning_kb
        refund_label = await menu_service.get_template("btn_refund_action")
        return get_retry_provisioning_kb(tx_id, refund_label=refund_label)
    except Exception:
        return None


async def _notify_customer_pending(bot, tx: dict, record: dict) -> None:
    if bot is None or int(record.get("customer_notified") or 0) == 1:
        return
    try:
        text = await menu_service.text("provisioning_pending_text")
        await bot.send_message(tx["user_id"], text)
    except Exception:
        pass
    try:
        await db.update_service_record(tx["id"], customer_notified=1)
    except Exception:
        pass


# ===================== تحویل به مشتری (مشترک بین کانفیگ پولی و تست) =====================

TELEGRAM_CAPTION_LIMIT = 1024
TELEGRAM_MESSAGE_LIMIT = 4096
SAFE_CAPTION_LIMIT = 1000
SAFE_MESSAGE_LIMIT = 3900
MAX_CONFIG_LINKS_CHARS = 1500
MAX_CONFIG_LINKS_COUNT = 15

_HTML_TAG_RE = re.compile(r"<[^>]+>")


def visible_text_length(html_text: str) -> int:
    """تخمین تعداد نویسه‌های قابل‌مشاهده پس از پارس HTML (ملاک محدودیت تلگرام)."""
    return len(html.unescape(_HTML_TAG_RE.sub("", html_text or "")))


def subscription_link_html(sub_url: str) -> str:
    """لینک اشتراک داخل <code> برای کپی تک‌لمسی در تلگرام."""
    return f"<code>{html.escape(str(sub_url or '').strip())}</code>"


def escape_config_links(raw_links: list | None) -> str:
    """لیست لینک‌های کانفیگ را برای درج در پیام محدود/escape می‌کند.

    لینک اشتراک اصلی است؛ لینک‌های خام ممکن است در پنل‌های واقعی بسیار بلند یا زیاد
    باشند و پیام تلگرام را از سقف ۴۰۹۶ نویسه عبور دهند.
    """
    lines = [str(x).strip() for x in (raw_links or []) if str(x).strip()]
    kept: list[str] = []
    total = 0
    truncated = False
    for line in lines:
        if len(kept) >= MAX_CONFIG_LINKS_COUNT:
            truncated = True
            break
        if total + len(line) + (1 if kept else 0) > MAX_CONFIG_LINKS_CHARS:
            if not kept:
                kept.append(line[:MAX_CONFIG_LINKS_CHARS] + "…")
            truncated = True
            break
        kept.append(line)
        total += len(line) + (1 if kept else 0)
    if truncated:
        kept.append("…")
    return html.escape("\n".join(kept)) or "—"


def ensure_subscription_link(message: str, sub_url: str) -> str:
    """اطمینان از اینکه لینک اشتراک (در code block) در متن تحویل وجود دارد."""
    sub_url = str(sub_url or "").strip()
    message = message or ""
    if not sub_url:
        return message
    # اگر لینک به هر شکل (با HTML escape) در متن هست، دست نمی‌زنیم
    plain = html.unescape(_HTML_TAG_RE.sub("", message))
    if sub_url in plain:
        return message
    link_line = f"🔗 لینک اشتراک:\n{subscription_link_html(sub_url)}"
    return f"{message.rstrip()}\n\n{link_line}" if message.strip() else link_line


def _fit_message_for_telegram(message: str, sub_url: str) -> str:
    """اگر متن از سقف پیام تلگرام بلندتر شد، نسخه امن با حفظ لینک اشتراک می‌سازد."""
    if visible_text_length(message) <= SAFE_MESSAGE_LIMIT:
        return message
    sub_url = str(sub_url or "").strip()
    escaped_url = html.escape(sub_url)
    plain = html.unescape(_HTML_TAG_RE.sub("", message or ""))
    # لینک را یک بار و به‌صورت code block در انتها می‌گذاریم
    plain_without_url = plain.replace(sub_url, "").replace(escaped_url, "")
    reserve = len(sub_url) + 80
    budget = max(200, SAFE_MESSAGE_LIMIT - reserve)
    prefix = plain_without_url[:budget].rstrip()
    tail = f"\n…\n\n🔗 لینک اشتراک:\n{subscription_link_html(sub_url)}"
    return html.escape(prefix) + tail


def _is_html_parse_error(exc: Exception) -> bool:
    text = str(exc).lower()
    return any(marker in text for marker in (
        "can't parse entities", "can't find end tag", "unsupported start tag",
        "entity name", "parse entities",
    ))


def _is_caption_fallback_error(exc: Exception) -> bool:
    text = str(exc).lower()
    if _is_html_parse_error(exc):
        return True
    return any(marker in text for marker in (
        "caption", "too long", "message_too_long", "message is too long",
    ))


def _plain_text_from_html(message: str) -> str:
    return html.unescape(_HTML_TAG_RE.sub("", message or ""))


async def _send_message_text(bot, chat_id: int, message: str) -> None:
    """ارسال متن؛ در صورت خطای HTML، نسخه ساده را بدون parse_mode می‌فرستد."""
    try:
        await bot.send_message(chat_id, message)
    except Exception as exc:
        if not _is_html_parse_error(exc):
            raise
        logger.warning("ارسال متن تحویل با HTML ناموفق بود؛ ارسال نسخه ساده")
        await bot.send_message(chat_id, _plain_text_from_html(message), parse_mode=None)


async def deliver_config_message(bot, chat_id: int, message: str, sub_url: str, *,
                                 qr_filename: str = "config_qr.png",
                                 fallback_caption: str = "QR") -> None:
    """تحویل مشترک کانفیگ پولی/تست: QR + متن حاوی لینک اشتراک قابل کپی.

    - لینک اشتراک باید داخل <code>...</code> باشد تا با یک لمس کپی شود.
    - اگر متن در سقف کپشن (۱۰۲۴ نویسه) جا شود، همان کپشن عکس QR ارسال می‌شود.
    - در غیر این صورت عکس QR اول ارسال و متن کامل بلافاصله بعد از آن به‌صورت
      پیام جداگانه ارسال می‌شود (با محدودسازی طول برای سقف ۴۰۹۶ تلگرام).
    - اگر ارسال کپشن به هر دلیل (طول/پارس HTML) رد شود، به همان مسیر دو پیامی
      برمی‌گردد؛ خطای بلاک‌بودن یا قطعی بدون fallback بالا می‌رود.
    """
    if bot is None:
        raise ProvisioningError("ربات تلگرام در دسترس نیست؛ ارسال پیام به کاربر ممکن نیست.")
    sub_url = str(sub_url or "").strip()
    if not sub_url:
        raise ProvisioningError("لینک اشتراک از پنل دریافت نشد.")

    message = ensure_subscription_link(message or "", sub_url)
    message = _fit_message_for_telegram(message, sub_url)
    chat_id = int(chat_id)

    qr_bytes = make_qr_png(sub_url)
    from aiogram.types import BufferedInputFile

    photo = BufferedInputFile(qr_bytes, filename=qr_filename)
    has_photo = hasattr(bot, "send_photo")

    if has_photo and visible_text_length(message) <= SAFE_CAPTION_LIMIT:
        try:
            await bot.send_photo(chat_id, photo=photo, caption=message)
            return
        except Exception as exc:
            if not _is_caption_fallback_error(exc):
                raise
            logger.info("کپشن QR ارسال نشد (%s)؛ ارسال عکس و سپس متن جداگانه", type(exc).__name__)

    if has_photo:
        await bot.send_photo(chat_id, photo=photo, caption=fallback_caption)
    await _send_message_text(bot, chat_id, message)


async def deliver_service_message(bot, tx: dict, plan: dict, record: dict) -> None:
    """ارسال پیام تحویل (لینک اشتراک + QR + حجم/انقضا + راهنما) به کاربر"""
    if bot is None:
        raise ProvisioningError("ربات تلگرام در دسترس نیست؛ ارسال پیام به کاربر ممکن نیست.")

    sub_url = str(record.get("subscription_url") or "").strip()
    if not sub_url:
        raise ProvisioningError("لینک اشتراک از پنل دریافت نشد.")

    try:
        raw_links = json.loads(record.get("config_links") or "[]")
        if not isinstance(raw_links, list):
            raw_links = []
    except (TypeError, ValueError):
        raw_links = []

    user = await db.get_user(tx["user_id"])
    first_name = menu_service.safe_first_name((user or {}).get("first_name") or "")
    template = await menu_service.get_template("config_delivery_text")
    message = menu_service.render(
        template,
        first_name=first_name,
        plan_title=html.escape(str(plan.get("title") or "")),
        volume=plan_volume_label(plan),
        expiry=format_expiry(record.get("expire_at")),
        subscription_link=subscription_link_html(sub_url),
        config_links=escape_config_links(raw_links),
        order_id=str(tx["id"]),
        panel_username=html.escape(str(record.get("panel_username") or "")),
    )

    try:
        await deliver_config_message(
            bot, tx["user_id"], message, sub_url, qr_filename="config_qr.png",
        )
    except ProvisioningError:
        raise
    except Exception as exc:
        raise ProvisioningError(f"ارسال پیام به کاربر ناموفق بود: {type(exc).__name__}") from exc


# ===================== تایید / تلاش مجدد =====================

async def approve_purchase(bot, tx_id: int, *, auto: bool = False,
                           instant: bool = False,
                           actor_username: str | None = None,
                           daily_limit: int = 0,
                           day_start_ts: int | None = None,
                           now_ts: int | None = None,
                           actor_id: int | None = None) -> dict:
    """تایید سفارش خرید و ساخت/تمدید خودکار کاربر در پنل PasarGuard.

    auto=True مسیر حالت تایید خودکار است؛ claim اتمیک وضعیت + سهمیه روزانه +
    ثبت رویداد auto در تاریخچه سفارش را انجام می‌دهد.
    instant=True مسیر «ارسال فوری از کیف پول» است (جدا از auto؛ با نشانه
    instant/wallet در تاریخچه ثبت می‌شود).
    """
    tx = await db.get_transaction(tx_id)
    if not tx or tx["type"] != "purchase":
        raise ProvisioningError("سفارش خرید یافت نشد.", code="not_found")
    plan = await db.get_plan(tx["plan_key"]) if tx.get("plan_key") else None
    if not plan:
        raise ProvisioningError("پلن این سفارش یافت نشد.", code="plan_not_found")

    # اطمینان از وجود هولد فعال مبلغ (سفارش‌های جدید هنگام ثبت هولد دارند؛
    # سفارش‌های legacy قبلاً کسر شده‌اند و هولد جدیدی ساخته نمی‌شود)
    hold_res = await db.acquire_order_hold(tx_id)
    if not hold_res.get("ok"):
        if hold_res.get("error") == "insufficient_balance":
            raise ProvisioningError(
                "موجودی قابل‌استفاده کیف پول کاربر برای این سفارش کافی نیست.",
                code="insufficient_balance",
            )
        if hold_res.get("error") == "order_cancelled":
            raise ProvisioningError("این سفارش لغو/بازپرداخت شده است.", code="order_cancelled")
        raise ProvisioningError("امکان رزرو مبلغ سفارش وجود ندارد.", code="hold_failed")

    claim = await db.claim_purchase_for_approval(
        tx_id, auto=bool(auto), instant=bool(instant),
        actor_username=actor_username,
        actor_id=actor_id, daily_limit=daily_limit,
        day_start_ts=day_start_ts, now_ts=now_ts,
    )
    if not claim.get("ok"):
        err = claim.get("error")
        if err == "daily_limit":
            raise ProvisioningError(
                "سهمیه روزانه تایید خودکار این کاربر تکمیل شده است.",
                code="daily_limit",
            )
        if err == "in_progress":
            raise ProvisioningError("این سفارش در حال پردازش است.", code="in_progress")
        if err == "already_done":
            raise ProvisioningError(
                "این سفارش قبلاً تایید و تحویل داده شده است.", code="already_done"
            )
        if err == "failed_use_retry":
            raise ProvisioningError(
                "این سفارش قبلاً ناموفق بوده است؛ از دکمه «تلاش مجدد» استفاده کنید.",
                code="failed_use_retry",
            )
        if err == "order_cancelled":
            raise ProvisioningError("این سفارش لغو/بازپرداخت شده است.", code="order_cancelled")
        if err == "not_found":
            raise ProvisioningError("سفارش خرید یافت نشد.", code="not_found")
        raise ProvisioningError("وضعیت این سفارش برای تایید مناسب نیست.", code="invalid_status")

    default_username = build_panel_username(tx["user_id"], tx_id)
    await db.get_or_create_service_record(tx_id, tx["user_id"], default_username)
    await db.update_service_record(tx_id, last_error=None, next_retry_at=None)
    fresh_tx = await db.get_transaction(tx_id)
    record = await db.get_service_by_transaction(tx_id)
    await _notify_customer_pending(bot, fresh_tx, record)
    return await _provision_claimed(bot, fresh_tx, plan, record)


async def retry_purchase(bot, tx_id: int) -> dict:
    """تلاش مجدد دستی برای سفارش ناموفق (یک کلیک از پنل وب یا ربات)"""
    tx = await db.get_transaction(tx_id)
    if not tx or tx["type"] != "purchase":
        raise ProvisioningError("سفارش خرید یافت نشد.")
    plan = await db.get_plan(tx["plan_key"]) if tx.get("plan_key") else None
    if not plan:
        raise ProvisioningError("پلن این سفارش یافت نشد.")

    if tx["status"] == "approved":
        raise ProvisioningError("این سفارش در حال پردازش است.")
    if tx["status"] in ("provisioned", "delivered"):
        raise ProvisioningError("این سفارش قبلاً تحویل داده شده است.")
    if tx["status"] != "failed":
        raise ProvisioningError("فقط سفارش‌های ناموفق قابل تلاش مجدد هستند.")

    # هولد سفارش ناموفق آزاد شده؛ قبل از تلاش مجدد باید دوباره رزرو شود
    hold_res = await db.acquire_order_hold(tx_id)
    if not hold_res.get("ok"):
        if hold_res.get("error") == "insufficient_balance":
            raise ProvisioningError(
                "موجودی قابل‌استفاده کیف پول کاربر برای تلاش مجدد کافی نیست."
            )
        if hold_res.get("error") == "order_cancelled":
            raise ProvisioningError("این سفارش لغو/بازپرداخت شده است.")
        raise ProvisioningError("امکان رزرو مجدد مبلغ سفارش وجود ندارد.")

    claimed = await db.claim_transaction(tx_id, "purchase", "failed", "approved")
    if not claimed:
        if hold_res.get("hold_id") and not hold_res.get("reused") and not hold_res.get("already_paid"):
            await db.release_order_hold(tx_id, reason="تلاش مجدد همزمان؛ آزادسازی رزرو")
        raise ProvisioningError("این سفارش در حال پردازش است یا وضعیت آن تغییر کرده است.")

    default_username = build_panel_username(tx["user_id"], tx_id)
    record = await db.get_service_by_transaction(tx_id)
    if not record:
        record = await db.get_or_create_service_record(tx_id, tx["user_id"], default_username)
    await db.update_service_record(tx_id, next_retry_at=None)
    try:
        await db.add_order_history(tx_id, "retry_started", "admin", detail="manual_retry")
    except Exception:
        logger.debug("ثبت تاریخچه retry سفارش #%s ناموفق بود", tx_id)
    fresh_tx = await db.get_transaction(tx_id)
    record = await db.get_service_by_transaction(tx_id)
    await _notify_customer_pending(bot, fresh_tx, record)
    return await _provision_claimed(bot, fresh_tx, plan, record)


def _retry_delay(attempts: int) -> int:
    base = int(getattr(config, "PANEL_RETRY_BASE_SECONDS", 60) or 0)
    if base <= 0:
        return 0
    delay = base * (2 ** max(0, attempts - 1))
    return int(min(delay, 3600))


# ===================== هسته ساخت/تمدید =====================

def _discount_line_for_admin(tx: dict) -> str:
    """خطوط تخفیف برای اعلان ادمین (در صورت وجود کد تخفیف)."""
    code = str(tx.get("discount_code") or "").strip()
    if not code:
        return ""
    amount = int(tx.get("amount") or 0)
    original = int(tx.get("original_amount") or amount)
    discount_amount = int(tx.get("discount_amount") or max(0, original - amount))
    percent = int(round(discount_amount * 100 / original)) if original > 0 else 0
    return (
        f"🏷 کد تخفیف: {html.escape(code)} ({percent}٪)\n"
        f"🎁 مبلغ تخفیف: {html.escape(config.format_toman(discount_amount))}\n"
    )


async def _provision_claimed(bot, tx: dict, plan: dict, record: dict) -> dict:
    """سفارش در وضعیت approved است؛ کاربر پنل را می‌سازد/تمدید می‌کند و پیام را می‌فرستد."""
    tx_id = int(tx["id"])
    user_id = int(tx["user_id"])
    default_username = build_panel_username(user_id, tx_id)

    # ---------- مرحله ۱: ساخت/ویرایش در پنل ----------
    try:
        client = await get_client()
        username = str(record.get("panel_username") or default_username)
        action = str(record.get("action") or "create")
        account = None

        if int(record.get("applied") or 0) == 1:
            # create/modify قبلاً با موفقیت انجام شده؛ فقط اطلاعات کاربر را می‌گیریم
            account = await client.get_user(username)
        else:
            # قانون تمدید: آخرین سرویس ساخته‌شده کاربر اگر در پنل active یا expired باشد ویرایش می‌شود
            existing = await db.get_latest_provisioned_service(user_id, exclude_transaction_id=tx_id)
            if existing and existing.get("panel_username"):
                ext_username = existing["panel_username"]
                ext_user = None
                try:
                    ext_user = await client.get_user(ext_username)
                except PasarGuardNotFound:
                    ext_user = None
                ext_status = str((ext_user or {}).get("status") or "active").lower()
                if ext_user and ext_status in ("active", "expired"):
                    days = plan_duration_days(plan)
                    old_expire = parse_panel_expire(ext_user.get("expire"))
                    # اگر تلاش قبلی پس از اعمال modify اما پیش از ثبت applied قطع شده باشد،
                    # مقایسه با مقادیر هدف ذخیره‌شده از اعمال دوباره حجم/زمان جلوگیری می‌کند.
                    stored_limit = record.get("data_limit_bytes")
                    stored_expire = record.get("expire_at")
                    already_applied = (
                        str(record.get("action") or "") == "extend"
                        and record.get("panel_username") == ext_username
                        and stored_limit is not None and stored_expire is not None
                        and int(ext_user.get("data_limit") or 0) == int(stored_limit)
                        and old_expire == int(stored_expire)
                    )
                    username = ext_username
                    action = "extend"
                    if already_applied:
                        account = ext_user
                        await db.update_service_record(
                            tx_id,
                            applied=1,
                            action="extend",
                            panel_username=ext_username,
                            panel_user_id=account.get("id"),
                        )
                    else:
                        add_bytes = plan_volume_bytes(plan)
                        old_limit = int(ext_user.get("data_limit") or 0)
                        if old_limit == 0 or add_bytes == 0:
                            target_limit = 0
                        else:
                            target_limit = old_limit + add_bytes
                        if old_expire == 0:
                            target_expire = 0
                        elif days > 0:
                            target_expire = max(old_expire, int(time.time())) + days * 86400
                        else:
                            target_expire = old_expire

                        # مقادیر هدف پیش از فراخوانی پنل ذخیره می‌شوند (برای تشخیص اعمال جزئی/قطعی)
                        await db.update_service_record(
                            tx_id,
                            action="extend",
                            panel_username=ext_username,
                            data_limit_bytes=target_limit,
                            expire_at=target_expire,
                        )
                        modified = await client.modify_user(
                            ext_username, data_limit=target_limit, expire=target_expire
                        )
                        account = modified if modified else await client.get_user(ext_username)
                        await db.update_service_record(
                            tx_id,
                            applied=1,
                            panel_username=ext_username,
                            action="extend",
                            data_limit_bytes=int(account.get("data_limit", target_limit) or 0),
                            expire_at=parse_panel_expire(account.get("expire", target_expire)),
                            panel_user_id=account.get("id"),
                        )

            if account is None:
                # ساخت کاربر جدید با نام قطعی tg<uid>_<order_id>
                username = default_username
                action = "create"
                target_limit = plan_volume_bytes(plan)
                target_expire = plan_expire_timestamp(plan)
                await db.update_service_record(tx_id, panel_username=username, action="create")
                existing_panel_user = None
                try:
                    existing_panel_user = await client.get_user(username)
                except PasarGuardNotFound:
                    existing_panel_user = None
                if existing_panel_user:
                    # کاربر از تلاش قبلی (مثلاً کرش بعد از ساخت) وجود دارد؛ دوباره ساخته نمی‌شود
                    account = existing_panel_user
                else:
                    try:
                        account = await client.create_user(
                            username,
                            data_limit=target_limit,
                            expire=target_expire,
                            note=f"order #{tx_id} tg {user_id}",
                        )
                    except PasarGuardError as exc:
                        if exc.status == 409:
                            account = await client.get_user(username)
                        else:
                            raise
                if not account:
                    account = await client.get_user(username)
                await db.update_service_record(
                    tx_id,
                    applied=1,
                    panel_username=username,
                    action="create",
                    data_limit_bytes=int(account.get("data_limit", target_limit) or 0),
                    expire_at=parse_panel_expire(account.get("expire", target_expire)),
                    panel_user_id=account.get("id"),
                )

        # ---------- مرحله ۲: لینک اشتراک و کانفیگ‌ها ----------
        sub_url = client._absolute_url(str(account.get("subscription_url") or ""))
        if not sub_url:
            account = await client.get_user(username)
            sub_url = client._absolute_url(str(account.get("subscription_url") or ""))
        if not sub_url:
            raise PasarGuardError("پنل لینک اشتراک را برای این کاربر برنگرداند.")
        raw_links = await client.fetch_raw_links(sub_url)
        try:
            expire_at = parse_panel_expire(account.get("expire"))
            limit_bytes = int(account.get("data_limit") or 0)
        except (TypeError, ValueError):
            expire_at, limit_bytes = 0, 0
        await db.update_service_record(
            tx_id,
            status="provisioned",
            applied=1,
            panel_username=username,
            action=action,
            subscription_url=sub_url,
            config_links=json.dumps(raw_links, ensure_ascii=False),
            data_limit_bytes=limit_bytes,
            expire_at=expire_at,
            last_error=None,
            mark_provisioned=True,
        )
    except (PasarGuardError, ProvisioningError) as exc:
        message = exc.message if isinstance(exc, PasarGuardError) else str(exc)
        return await _fail_provisioning(bot, tx, plan, message, panel_ok=False)
    except Exception as exc:  # pragma: no cover - خطای غیرمنتظره
        logger.exception("Provisioning panel stage failed for tx #%s", tx_id)
        return await _fail_provisioning(
            bot, tx, plan, f"خطای داخلی در ساخت کانفیگ ({type(exc).__name__})", panel_ok=False
        )

    # ---------- مرحله ۳: ارسال به مشتری ----------
    record = await db.get_service_by_transaction(tx_id)
    try:
        await deliver_service_message(bot, tx, plan, record)
    except ProvisioningError as exc:
        return await _fail_provisioning(bot, tx, plan, str(exc), panel_ok=True)
    except Exception as exc:  # pragma: no cover
        logger.exception("Provisioning delivery failed for tx #%s", tx_id)
        return await _fail_provisioning(
            bot, tx, plan, f"خطای داخلی در ارسال پیام ({type(exc).__name__})", panel_ok=True
        )

    finalized = await db.finalize_order_payment(
        tx_id, expected_status="approved", new_status="provisioned"
    )
    if not finalized.get("ok"):
        err = finalized.get("error") or "payment_finalize_failed"
        logger.error("نهایی‌سازی پرداخت سفارش #%s پس از تحویل ناموفق بود: %s", tx_id, err)
        return await _fail_provisioning(
            bot, tx, plan, f"خطا در نهایی‌سازی پرداخت سفارش ({err})", panel_ok=True
        )
    # تمدید/افزایش حجم/سرویس جدید: پرچم‌های اعلان این سرویس ریست می‌شوند تا
    # در دوره بعدی دوباره و به‌درستی هشدار داده شود.
    try:
        await db.reset_service_notifications(str(record.get("panel_username") or username))
    except Exception:
        logger.exception("ریست پرچم‌های اعلان سرویس %s ناموفق بود", record.get("panel_username") or username)
    approval_mode = str(tx.get("approval_mode") or "").lower()
    is_auto = approval_mode == "auto"
    is_instant = approval_mode == instant_delivery.APPROVAL_MODE
    try:
        await db.add_order_history(
            tx_id, "provisioned", "system",
            detail=f"panel_username={record.get('panel_username') or username} action={record.get('action')}",
        )
    except Exception:
        logger.debug("ثبت تاریخچه provisioned سفارش #%s ناموفق بود", tx_id)
    user = await db.get_user(user_id) or {}
    tg_username = f"@{user.get('username')}" if user.get("username") else "ندارد"
    if is_instant:
        balance_after = finalized.get("balance")
        if balance_after is None:
            balance_after = user.get("wallet_balance") or 0
        instant_success_text = await menu_service.text(
            "admin_instant_delivery_success_text",
            tx_id=str(tx_id),
            user_id=str(user_id),
            username=html.escape(tg_username),
            plan_title=html.escape(str(plan.get("title") or "")),
            amount=html.escape(config.format_toman(int(tx.get("amount") or 0))),
            discount_line=_discount_line_for_admin(tx),
            wallet_balance=html.escape(config.format_toman(int(balance_after or 0))),
            panel_username=html.escape(str(record.get("panel_username") or "")),
        )
        # اعلان اطلاعاتی بدون دکمه برای خرید فوری از کیف پول
        await _notify_admins(bot, instant_success_text)
    elif is_auto:
        auto_success_text = await menu_service.text(
            "admin_auto_approved_success_text",
            tx_id=str(tx_id),
            user_id=str(user_id),
            username=html.escape(tg_username),
            plan_title=html.escape(str(plan.get("title") or "")),
            amount=html.escape(config.format_toman(int(tx.get("amount") or 0))),
            panel_username=html.escape(str(record.get("panel_username") or "")),
        )
        await _notify_admins(bot, auto_success_text)
    else:
        success_text = await menu_service.text(
            "admin_provisioning_success_text",
            tx_id=str(tx_id),
            user_id=str(user_id),
            plan_title=html.escape(str(plan.get("title") or "")),
            panel_username=html.escape(str(record.get("panel_username") or "")),
            action_text=("تمدید/افزایش حجم سرویس قبلی" if record.get("action") == "extend"
                         else "ساخت سرویس جدید"),
            charged=html.escape(config.format_toman(int(finalized.get("charged") or 0))),
            subscription_url=html.escape(str(record.get("subscription_url") or "")),
        )
        await _notify_admins(bot, success_text)
    logger.info("سفارش #%s با موفقیت provision شد (panel user=%s, action=%s)", tx_id, record.get("panel_username"), record.get("action"))
    return {
        "ok": True,
        "status": "provisioned",
        "message": "کانفیگ با موفقیت ساخته و برای کاربر ارسال شد.",
        "panel_username": record.get("panel_username"),
        "subscription_url": record.get("subscription_url"),
        "action": record.get("action"),
    }


async def _fail_provisioning(bot, tx: dict, plan: dict, error: str, *, panel_ok: bool) -> dict:
    """ثبت خطا، برگرداندن سفارش به failed، اطلاع به ادمین و پیام «در حال آماده‌سازی» به کاربر"""
    tx_id = int(tx["id"])
    record = await db.get_service_by_transaction(tx_id) or {}
    attempts = int(record.get("attempts") or 0) + 1
    next_retry_at = int(time.time()) + _retry_delay(attempts)
    error = (error or "خطای نامشخص")[:500]
    await db.update_service_record(
        tx_id,
        status="provisioned" if panel_ok else "failed",
        attempts=attempts,
        last_error=error,
        next_retry_at=next_retry_at,
    )
    moved = await db.claim_transaction(tx_id, "purchase", "approved", "failed")
    if moved:
        # شکست در ساخت/تحویل: هولد آزاد می‌شود تا موجودی کیف پول دست‌نخورده بماند
        await db.release_order_hold(
            tx_id, reason=f"ساخت/تحویل ناموفق سفارش #{tx_id}: {error[:100]}"
        )
    try:
        await db.add_order_history(
            tx_id, "provisioning_failed", "system", detail=error,
        )
    except Exception:
        logger.debug("ثبت تاریخچه failed سفارش #%s ناموفق بود", tx_id)
    await _notify_customer_pending(bot, tx, await db.get_service_by_transaction(tx_id) or record)
    approval_mode = str(tx.get("approval_mode") or "").lower()
    is_auto = approval_mode == "auto"
    is_instant = approval_mode == instant_delivery.APPROVAL_MODE
    if is_instant:
        user = await db.get_user(int(tx["user_id"])) or {}
        tg_username = f"@{user.get('username')}" if user.get("username") else "ندارد"
        fail_text = await menu_service.text(
            "admin_instant_delivery_failed_text",
            tx_id=str(tx_id),
            user_id=str(tx["user_id"]),
            username=html.escape(tg_username),
            plan_title=html.escape(str(plan.get("title") or "")),
            amount=html.escape(config.format_toman(int(tx.get("amount") or 0))),
            discount_line=_discount_line_for_admin(tx),
            wallet_balance=html.escape(config.format_toman(int(user.get("wallet_balance") or 0))),
            panel_username=html.escape(str(record.get("panel_username") or "")),
            error=html.escape(error),
        )
    elif is_auto:
        user = await db.get_user(int(tx["user_id"])) or {}
        tg_username = f"@{user.get('username')}" if user.get("username") else "ندارد"
        fail_text = await menu_service.text(
            "admin_auto_approved_failed_text",
            tx_id=str(tx_id),
            user_id=str(tx["user_id"]),
            username=html.escape(tg_username),
            plan_title=html.escape(str(plan.get("title") or "")),
            amount=html.escape(config.format_toman(int(tx.get("amount") or 0))),
            panel_username=html.escape(str(record.get("panel_username") or "")),
            error=html.escape(error),
        )
    else:
        fail_text = await menu_service.text(
            "admin_provisioning_failed_text",
            tx_id=str(tx_id),
            user_id=str(tx["user_id"]),
            plan_title=html.escape(str(plan.get("title") or "")),
            panel_username=html.escape(str(record.get("panel_username") or "")),
            error=html.escape(error),
        )
    await _notify_admins(
        bot,
        fail_text,
        reply_markup=await _retry_kb(tx_id),
        tx_id=tx_id,
        kind="failed",
    )
    logger.warning("سفارش #%s در provision ناموفق شد: %s", tx_id, error)
    return {
        "ok": False,
        "status": "failed",
        "message": f"ساخت کانفیگ ناموفق بود: {error}",
        "error": error,
        "panel_username": record.get("panel_username"),
    }


# ===================== تلاش مجدد خودکار =====================

async def auto_retry_failed(bot, now: int | None = None, limit: int = 5) -> dict:
    """یک دور تلاش مجدد خودکار برای سفارش‌های ناموفقِ سررسیدشده"""
    now_ts = int(now if now is not None else time.time())
    recovered = await db.requeue_stale_approved_purchases(STALE_APPROVED_SECONDS, now_ts)
    max_attempts = int(getattr(config, "PANEL_MAX_AUTO_ATTEMPTS", 8) or 8)
    due = await db.get_failed_purchases_due(now_ts, max_attempts, limit)
    results = []
    for tx in due:
        plan = await db.get_plan(tx["plan_key"]) if tx.get("plan_key") else None
        if not plan:
            continue
        # ابتدا هولد مبلغ را بازگردان؛ اگر موجودی قابل‌استفاده کافی نباشد، بدون تماس با پنل رد شو
        hold_res = await db.acquire_order_hold(int(tx["id"]))
        if not hold_res.get("ok"):
            err = hold_res.get("error")
            if err == "insufficient_balance":
                record = await db.get_service_by_transaction(int(tx["id"]))
                attempts = int((record or {}).get("attempts") or 0)
                delay = max(_retry_delay(attempts + 1), 300)
                await db.update_service_record(
                    int(tx["id"]),
                    last_error="موجودی قابل‌استفاده کیف پول کاربر برای تلاش مجدد کافی نیست.",
                    next_retry_at=now_ts + delay,
                )
                logger.warning(
                    "تلاش مجدد خودکار سفارش #%s به دلیل کمبود موجودی انجام نشد", tx["id"]
                )
            continue
        if not await db.claim_transaction(int(tx["id"]), "purchase", "failed", "approved"):
            if hold_res.get("hold_id") and not hold_res.get("reused") and not hold_res.get("already_paid"):
                await db.release_order_hold(int(tx["id"]), reason="رزرو همزمان؛ آزادسازی")
            continue
        await db.update_service_record(int(tx["id"]), next_retry_at=None)
        fresh_tx = await db.get_transaction(int(tx["id"]))
        record = await db.get_service_by_transaction(int(tx["id"]))
        if not record:
            record = await db.get_or_create_service_record(
                int(tx["id"]), int(tx["user_id"]), build_panel_username(int(tx["user_id"]), int(tx["id"]))
            )
        try:
            res = await _provision_claimed(bot, fresh_tx, plan, record)
        except Exception as exc:  # pragma: no cover
            logger.exception("auto retry crashed for tx #%s", tx["id"])
            res = await _fail_provisioning(bot, fresh_tx, plan, f"خطای داخلی: {type(exc).__name__}", panel_ok=False)
        results.append(res)
    return {
        "recovered": recovered,
        "attempted": len(results),
        "succeeded": sum(1 for r in results if r.get("ok")),
        "results": results,
    }


async def retry_loop(bot) -> None:
    """حلقه پس‌زمینه تلاش مجدد خودکار (از main.py اجرا می‌شود)"""
    interval = int(getattr(config, "PANEL_RETRY_INTERVAL_SECONDS", 60) or 0)
    if interval <= 0:
        logger.info("حلقه تلاش مجدد خودکار پنل غیرفعال است (PANEL_RETRY_INTERVAL_SECONDS=0)")
        return
    logger.info("حلقه تلاش مجدد خودکار پنل PasarGuard هر %s ثانیه اجرا می‌شود", interval)
    while True:
        try:
            await asyncio.sleep(interval)
            await auto_retry_failed(bot)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("خطا در حلقه تلاش مجدد خودکار پنل PasarGuard")


async def build_trial_service_block(user_id: int) -> str | None:
    """بلوک سرویس تست رایگان کاربر برای «سرویس‌های من» (در صورت وجود تست فعال/ساخته‌شده)."""
    try:
        record = await db.get_trial(user_id)
    except Exception:
        return None
    if not record or not record.get("subscription_url"):
        return None
    if str(record.get("status") or "") != "active":
        return None
    username = str(record.get("panel_username") or "")
    sub_url = str(record.get("subscription_url") or "")
    expire_ts = int(record.get("expire_at") or 0)
    total_bytes = int(record.get("data_limit_bytes") or 0)
    used_bytes = 0
    status_text = "فعال"
    client = None
    try:
        client = await get_client()
    except PasarGuardError:
        client = None
    if client is not None and username:
        try:
            panel_user = await client.get_user(username)
            total_bytes = int(panel_user.get("data_limit") or total_bytes)
            used_bytes = int(panel_user.get("used_traffic") or 0)
            expire_ts = parse_panel_expire(panel_user.get("expire")) or expire_ts
            sub_url = client._absolute_url(str(panel_user.get("subscription_url") or "")) or sub_url
            status_text = panel_status_label(panel_user.get("status"))
        except PasarGuardNotFound:
            status_text = "حذف‌شده در پنل"
        except PasarGuardError:
            pass
    if total_bytes <= 0:
        total_text = "نامحدود"
        remaining_text = "نامحدود"
    else:
        total_text = format_traffic(total_bytes)
        remaining_text = format_traffic(max(total_bytes - used_bytes, 0))
    template = await menu_service.get_template("my_services_item_text")
    return menu_service.render(
        template,
        plan_title="🎁 تست رایگان",
        status=status_text,
        volume_remaining=remaining_text,
        volume_total=total_text,
        expiry=format_expiry(expire_ts),
        subscription_link=html.escape(sub_url) or "—",
        panel_username=html.escape(username),
    )


# ===================== «سرویس‌های من» با API پنل =====================

async def build_my_services_text(user_id: int) -> str:
    """متن «سرویس‌های من» با اطلاعات زنده پنل (حجم باقی‌مانده، انقضا، لینک اشتراک)"""
    trial_block = await build_trial_service_block(user_id)
    records = await db.list_provisioned_services(user_id)
    # برای هر نام کاربری پنل، جدیدترین سفارش
    latest_by_username: dict[str, dict] = {}
    for rec in records:
        username = rec.get("panel_username")
        if username and username not in latest_by_username:
            latest_by_username[username] = rec

    if not latest_by_username:
        # سازگاری با خریدهای قدیمی که به‌صورت دستی تحویل داده شده‌اند
        legacy = await db.get_user_purchases(user_id)
        if not legacy:
            if trial_block:
                return await menu_service.text("my_services_header") + trial_block
            return await menu_service.text("my_services_empty_text")
        lines = [await menu_service.text("my_services_header")]
        for p in legacy:
            plan = await db.get_plan(p["plan_key"]) if p.get("plan_key") else None
            title = plan.get("title", p["plan_key"]) if plan else (p["plan_key"] or "")
            lines.append(f"• {title} - {config.format_toman(p['amount'])} - تاریخ: {p['created_at'][:10]}")
        if trial_block:
            lines.append(trial_block)
        return "\n".join(lines)

    client = None
    client_error = None
    try:
        client = await get_client()
    except PasarGuardError as exc:
        client_error = exc.message

    item_template = await menu_service.get_template("my_services_item_text")
    unavailable_template = await menu_service.get_template("my_services_panel_unavailable_text")
    blocks: list[str] = []
    for username, rec in latest_by_username.items():
        plan_title = rec.get("plan_title") or rec.get("plan_key") or ""
        stored_sub = str(rec.get("subscription_url") or "")
        stored_expire = int(rec.get("expire_at") or 0)
        stored_limit = int(rec.get("data_limit_bytes") or 0)
        if client is not None:
            fetch_failed = False
            try:
                panel_user = await client.get_user(username)
            except PasarGuardNotFound:
                panel_user = None
            except PasarGuardError as exc:
                panel_user = None
                fetch_failed = True
                client_error = exc.message
                # خطای دسترسی/شبکه: برای سرویس‌های بعدی هم دوباره تلاش نکن
                if isinstance(exc, (PasarGuardUnavailable, PasarGuardAuthError)) or exc.status in (None, 401, 403, 429):
                    client = None
            if panel_user is not None:
                total_bytes = int(panel_user.get("data_limit") or 0)
                used_bytes = int(panel_user.get("used_traffic") or 0)
                if total_bytes <= 0:
                    total_text = "نامحدود"
                    remaining_text = "نامحدود"
                else:
                    total_text = format_traffic(total_bytes)
                    remaining_text = format_traffic(max(total_bytes - used_bytes, 0))
                item = menu_service.render(
                    item_template,
                    plan_title=html.escape(str(plan_title)),
                    status=panel_status_label(panel_user.get("status")),
                    volume_remaining=remaining_text,
                    volume_total=total_text,
                    expiry=format_expiry(parse_panel_expire(panel_user.get("expire"))),
                    subscription_link=html.escape(client._absolute_url(str(panel_user.get("subscription_url") or "")) or stored_sub),
                    panel_username=html.escape(username),
                )
                blocks.append(item)
                continue
            if not fetch_failed:
                # کاربر در پنل حذف شده است
                blocks.append(menu_service.render(
                    item_template,
                    plan_title=html.escape(str(plan_title)),
                    status="حذف‌شده در پنل",
                    volume_remaining="—",
                    volume_total="—",
                    expiry=format_expiry(stored_expire),
                    subscription_link=html.escape(stored_sub) or "—",
                    panel_username=html.escape(username),
                ))
                continue
        # پنل در دسترس نیست: نمایش اطلاعات ذخیره‌شده
        blocks.append(menu_service.render(
            unavailable_template,
            plan_title=html.escape(str(plan_title)),
            subscription_link=html.escape(stored_sub) or "—",
            panel_username=html.escape(username),
        ))

    header = await menu_service.text("my_services_header")
    if trial_block:
        blocks.append(trial_block)
    return header + "\n\n".join(blocks)

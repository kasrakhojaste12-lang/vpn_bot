# -*- coding: utf-8 -*-
"""
مسیرها و API پنل مدیریت وب (aiohttp)

همه مسیرهای زیر با پیشوند `/admin` روی همان سرور aiohttp ربات (WEBAPP_HOST:WEBAPP_PORT)
سرو می‌شوند:
    /admin/                 رابط کاربری (SPA فارسی RTL)
    /admin/static/...       فایل‌های CSS/JS
    /admin/api/...          API محافظت‌شده

امنیت:
    - همه APIها (به‌جز status/login/setup/logout) نیازمند نشست معتبر هستند.
    - درخواست‌های تغییردهنده نیازمند هدر X-CSRF-Token (متصل به نشست/کوکی) هستند.
    - محدودیت نرخ برای تلاش‌های ناموفق ورود.
    - اعتبارسنجی کامل ورودی‌ها و خروجی JSON با هدرهای امنیتی.
"""
from __future__ import annotations

import asyncio
import hmac
import html
import json
import logging
import re
import secrets
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

from aiohttp import web

import auto_approval
import broadcast
import config
import custom_volume
import database as db
import discounts
import instant_delivery
import membership
import menu_service
import pasarguard
from pasarguard import PasarGuardError
import provisioning
import service_notifications
import services
import trial
from config import format_toman
from defaults import (
    NEW_USER_NOTIFY_SETTING_KEY, STANDARD_VARIABLES, get_default_texts,
)

from . import auth

logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).parent / "static"

COOKIE_SESSION = "vpn_admin_session"
COOKIE_CSRF = "vpn_admin_csrf"
SESSION_COOKIE_PATH = "/admin"

MAX_JSON_BYTES = 64 * 1024
MAX_TEXT_LEN = 4096
MAX_LABEL_LEN = 64

PUBLIC_API_PATHS = {
    "/admin/api/auth/status",
    "/admin/api/auth/login",
    "/admin/api/auth/setup",
    "/admin/api/auth/logout",
}

# محدودیت تلاش‌های ناموفق ورود: حداکثر ۸ تلاش در ۱۰ دقیقه به ازای هر IP
LOGIN_FAIL_WINDOW = 600
LOGIN_FAIL_LIMIT = 8
_failed_logins: dict[str, list[float]] = {}

PLAN_KEY_RE = re.compile(r"^[a-zA-Z0-9_-]{1,32}$")
PLACEHOLDER_RE = re.compile(r"\{[a-zA-Z_][a-zA-Z0-9_]*\}")
VALID_TX_TYPES = {"charge", "purchase"}
VALID_TX_STATUSES = {
    "pending", "approved", "rejected", "awaiting_delivery", "delivered",
    "provisioned", "failed", "cancelled", "delivering", "delivery_uncertain", "refund_pending",
}
_CATALOG_LOCK = web.AppKey("catalog_lock", asyncio.Lock)

CSP_HEADER = (
    "default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; "
    "script-src 'self'; connect-src 'self'; font-src 'self'; object-src 'none'; "
    "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)


class ApiError(Exception):
    def __init__(self, message: str, status: int = 400, fields: dict | None = None):
        super().__init__(message)
        self.message = message
        self.status = status
        self.fields = fields


def _api_error_response(message: str, status: int = 400, fields: dict | None = None) -> web.Response:
    payload: dict = {"error": message}
    if fields:
        payload["fields"] = fields
    return web.json_response(payload, status=status)


# ===================== ابزارهای امنیتی =====================

def _client_ip(request: web.Request) -> str:
    forwarded = (request.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
    return forwarded or request.remote or "unknown"


def _is_rate_limited(ip: str) -> bool:
    now = time.time()
    attempts = [t for t in _failed_logins.get(ip, []) if now - t < LOGIN_FAIL_WINDOW]
    _failed_logins[ip] = attempts
    if len(_failed_logins) > 5000:  # جلوگیری از رشد نامحدود حافظه
        for key in list(_failed_logins.keys())[:1000]:
            _failed_logins.pop(key, None)
    return len(attempts) >= LOGIN_FAIL_LIMIT


def _record_login_failure(ip: str) -> None:
    _failed_logins.setdefault(ip, []).append(time.time())


def _clear_login_failures(ip: str) -> None:
    _failed_logins.pop(ip, None)


def _is_https(request: web.Request) -> bool:
    mode = str(getattr(config, "ADMIN_COOKIE_SECURE", "auto")).lower()
    if mode in ("1", "true", "yes", "on"):
        return True
    if mode in ("0", "false", "no", "off"):
        return False
    if request.scheme == "https":
        return True
    xfp = (request.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
    return xfp == "https"


def _set_session_cookie(request: web.Request, response: web.StreamResponse, token: str, max_age: int) -> None:
    response.set_cookie(
        COOKIE_SESSION, token, max_age=max_age, path=SESSION_COOKIE_PATH,
        httponly=True, samesite="Strict", secure=_is_https(request),
    )


def _set_csrf_cookie(request: web.Request, response: web.StreamResponse, token: str) -> None:
    response.set_cookie(
        COOKIE_CSRF, token, max_age=24 * 3600, path=SESSION_COOKIE_PATH,
        httponly=True, samesite="Strict", secure=_is_https(request),
    )


async def _load_session(request: web.Request) -> dict | None:
    token = request.cookies.get(COOKIE_SESSION, "")
    if not token or len(token) > 128:
        return None
    try:
        session = await db.get_admin_session(auth.hash_token(token))
    except Exception:
        logger.exception("خطا در خواندن نشست")
        return None
    if not session:
        return None
    if int(session["expires_at"]) < int(time.time()):
        await db.delete_admin_session(session["token_hash"])
        return None
    return session


def _same_origin(request: web.Request) -> bool:
    origin = request.headers.get("Origin")
    if not origin:
        return True
    try:
        parsed = urlparse(origin)
    except ValueError:
        return False
    return parsed.netloc.lower() == (request.host or "").lower()


@web.middleware
async def admin_middleware(request: web.Request, handler):
    """میان‌افزار پنل: احراز هویت، CSRF، هدرهای امنیتی و مدیریت خطا"""
    path = request.path
    if not (path == "/admin" or path.startswith("/admin/")):
        return await handler(request)

    is_api = path.startswith("/admin/api/")
    try:
        blocked: web.Response | None = None
        if is_api:
            session = await _load_session(request)
            if session:
                request["admin_session"] = session
                request["admin_user"] = {"id": session["user_id"], "username": session["username"]}

            if path not in PUBLIC_API_PATHS and session is None:
                blocked = _api_error_response("برای دسترسی ابتدا وارد شوید.", 401)
            elif request.method in ("POST", "PUT", "PATCH", "DELETE"):
                provided = request.headers.get("X-CSRF-Token", "")
                if session is not None:
                    expected = session["csrf_token"]
                else:
                    expected = request.cookies.get(COOKIE_CSRF, "")
                if not provided or not expected or not hmac.compare_digest(provided, expected):
                    blocked = _api_error_response("توکن CSRF نامعتبر است. صفحه را دوباره بارگذاری کنید.", 403)
                elif not _same_origin(request):
                    blocked = _api_error_response("درخواست از مبدأ نامعتبر است.", 403)

        if blocked is not None:
            response = blocked
        elif request.method in ('POST', 'PUT', 'DELETE') and path.startswith(
            ('/admin/api/menu', '/admin/api/plans', '/admin/api/discounts')
        ):
            # Never keep other admins waiting for this request to finish uploading.
            if request.method != 'DELETE':
                request['catalog_payload'] = await read_json(request)
            # Keep link validation and the corresponding edit together across admin sessions.
            async with request.app[_CATALOG_LOCK]:
                response = await handler(request)
        else:
            response = await handler(request)
    except ApiError as e:
        response = _api_error_response(e.message, e.status, e.fields)
    except web.HTTPException as e:
        if not is_api:
            raise
        message = e.reason or "خطا در پردازش درخواست"
        response = _api_error_response(message, e.status)
    except Exception:
        logger.exception("خطای پیش‌بینی‌نشده در پنل مدیریت (%s %s)", request.method, path)
        if is_api:
            response = _api_error_response("خطای داخلی سرور", 500)
        else:
            response = web.Response(text="Internal Server Error", status=500)

    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("Content-Security-Policy", CSP_HEADER)
    if is_api or path == "/admin/" or path == "/admin":
        response.headers.setdefault("Cache-Control", "no-store")
    return response


# ===================== ابزارهای ورودی =====================

def _sanitize_text(value: str) -> str:
    """حذف کاراکترهای کنترلی خطرناک (newline و tab مجاز هستند)"""
    return "".join(ch for ch in value if ch in ("\n", "\t") or ord(ch) >= 32)


def _as_bool(value, default: bool = False) -> int:
    if isinstance(value, bool):
        return 1 if value else 0
    if isinstance(value, (int, float)):
        return 1 if value else 0
    if isinstance(value, str):
        return 1 if value.strip().lower() in ("1", "true", "yes", "on") else 0
    return 1 if default else 0


async def read_json(request: web.Request) -> dict:
    if 'catalog_payload' in request:
        return request['catalog_payload']
    ctype = (request.content_type or "").lower()
    if ctype != "application/json":
        raise ApiError("نوع محتوای درخواست باید application/json باشد.", 415)
    if request.content_length is not None and request.content_length > MAX_JSON_BYTES:
        raise ApiError("حجم درخواست بیش از حد مجاز است.", 413)
    raw = bytearray()
    async for chunk in request.content.iter_chunked(8192):
        if len(raw) + len(chunk) > MAX_JSON_BYTES:
            raise ApiError("حجم درخواست بیش از حد مجاز است.", 413)
        raw.extend(chunk)
    try:
        data = json.loads(raw.decode("utf-8")) if raw else {}
    except (ValueError, UnicodeDecodeError):
        raise ApiError("JSON نامعتبر است.", 400)
    if not isinstance(data, dict):
        raise ApiError("ساختار JSON باید یک شیء باشد.", 400)
    return data


def _int_param(request: web.Request, name: str) -> int:
    raw = request.match_info.get(name, "")
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise ApiError("شناسه نامعتبر است.", 400)
    if value <= 0 or value > 10**15:
        raise ApiError("شناسه نامعتبر است.", 400)
    return value


def _page_params(request: web.Request, default_per_page: int = 20) -> tuple[int, int]:
    def _read(name: str, default: int) -> int:
        raw = request.query.get(name)
        if raw is None or raw == "":
            return default
        try:
            return int(raw)
        except ValueError:
            raise ApiError("پارامتر صفحه‌بندی نامعتبر است.", 400)

    page = max(1, _read("page", 1))
    per_page = min(100, max(1, _read("per_page", default_per_page)))
    return page, per_page


def _validate_url(url: str, require_https: bool = False) -> tuple[bool, str]:
    if not url or len(url) > 2048:
        return False, "لینک باید بین ۱ تا ۲۰۴۸ نویسه باشد."
    if any(ch.isspace() or ord(ch) < 32 for ch in url):
        return False, "لینک شامل کاراکتر غیرمجاز است."
    try:
        parsed = urlparse(url)
    except ValueError:
        return False, "لینک نامعتبر است."
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https", "tg"):
        return False, "لینک باید با http:// یا https:// یا tg:// شروع شود."
    if scheme in ("http", "https"):
        if not parsed.netloc or "." not in parsed.netloc and parsed.netloc != "localhost":
            return False, "دامنه لینک نامعتبر است."
        if require_https and scheme != "https":
            return False, "آدرس وب‌اپ باید با https:// شروع شود."
    elif len(url) <= len("tg://"):
        return False, "لینک تلگرام نامعتبر است."
    return True, ""


# ===================== احراز هویت =====================

async def api_auth_status(request: web.Request) -> web.Response:
    session = request.get("admin_session")
    setup_required = (await db.admin_count()) == 0
    if session:
        csrf_token = session["csrf_token"]
    else:
        csrf_token = request.cookies.get(COOKIE_CSRF, "")
        if not csrf_token or len(csrf_token) < 20:
            csrf_token = auth.new_csrf_token()
    response = web.json_response({
        "authenticated": bool(session),
        "username": session["username"] if session else None,
        "setup_required": setup_required,
        "setup_token_required": bool(getattr(config, "ADMIN_SETUP_TOKEN", "")),
        "csrf_token": csrf_token,
    })
    if not session:
        _set_csrf_cookie(request, response, csrf_token)
    return response


async def api_login(request: web.Request) -> web.Response:
    ip = _client_ip(request)
    if _is_rate_limited(ip):
        raise ApiError("تلاش‌های ناموفق زیاد بود؛ چند دقیقه بعد دوباره امتحان کنید.", 429)
    data = await read_json(request)
    username = str(data.get("username", "")).strip()
    password = data.get("password", "")
    if not isinstance(password, str):
        password = ""
    if not username or not password or len(username) > 64 or len(password) > 256:
        raise ApiError("نام کاربری و رمز عبور را وارد کنید.", 400)

    admin = await db.get_admin_by_username(username)
    if admin is None:
        auth._burn_time(password)
        _record_login_failure(ip)
        raise ApiError("نام کاربری یا رمز عبور نادرست است.", 401)
    if not auth.verify_password(password, admin["password_hash"]):
        _record_login_failure(ip)
        raise ApiError("نام کاربری یا رمز عبور نادرست است.", 401)

    _clear_login_failures(ip)
    token, csrf, _expires = await auth.create_session(
        admin["id"], ip, request.headers.get("User-Agent")
    )
    response = web.json_response({
        "ok": True,
        "username": admin["username"],
        "csrf_token": csrf,
    })
    _set_session_cookie(request, response, token, auth.session_ttl_seconds())
    logger.info("ورود موفق به پنل مدیریت: %s (%s)", admin["username"], ip)
    return response


async def api_setup(request: web.Request) -> web.Response:
    if await db.admin_count() > 0:
        raise ApiError("راه‌اندازی اولیه قبلاً انجام شده است.", 403)
    ip = _client_ip(request)
    if _is_rate_limited(ip):
        raise ApiError("تلاش‌های ناموفق زیاد بود؛ چند دقیقه بعد دوباره امتحان کنید.", 429)

    data = await read_json(request)
    username = str(data.get("username", "")).strip()
    password = data.get("password", "")
    if not isinstance(password, str):
        password = ""
    error = auth.validate_username(username)
    if error:
        raise ApiError(error, 400, {"username": error})
    error = auth.validate_password_strength(password)
    if error:
        raise ApiError(error, 400, {"password": error})

    setup_token = getattr(config, "ADMIN_SETUP_TOKEN", "") or ""
    if setup_token:
        provided = str(data.get("setup_token", ""))
        if not hmac.compare_digest(provided, setup_token):
            _record_login_failure(ip)
            raise ApiError("کد راه‌اندازی نادرست است.", 403, {"setup_token": "کد راه‌اندازی نادرست است."})

    admin_id = await db.create_first_admin(username, auth.hash_password(password))
    if admin_id is None:
        raise ApiError("راه‌اندازی اولیه قبلاً انجام شده است.", 403)

    token, csrf, _expires = await auth.create_session(
        admin_id, ip, request.headers.get("User-Agent")
    )
    _clear_login_failures(ip)
    response = web.json_response({"ok": True, "username": username, "csrf_token": csrf})
    _set_session_cookie(request, response, token, auth.session_ttl_seconds())
    logger.info("اولین ادمین پنل مدیریت ساخته شد: %s", username)
    return response


async def api_logout(request: web.Request) -> web.Response:
    session = request.get("admin_session")
    if session:
        await db.delete_admin_session(session["token_hash"])
    response = web.json_response({"ok": True})
    response.del_cookie(COOKIE_SESSION, path=SESSION_COOKIE_PATH)
    return response


async def api_change_password(request: web.Request) -> web.Response:
    session = request["admin_session"]
    data = await read_json(request)
    current = data.get("current_password", "")
    new = data.get("new_password", "")
    if not isinstance(current, str) or not isinstance(new, str):
        raise ApiError("رمز عبور نامعتبر است.", 400)
    admin = await db.get_admin_by_id(session["user_id"])
    if not admin or not auth.verify_password(current, admin["password_hash"]):
        raise ApiError("رمز عبور فعلی نادرست است.", 400, {"current_password": "رمز عبور فعلی نادرست است."})
    error = auth.validate_password_strength(new)
    if error:
        raise ApiError(error, 400, {"new_password": error})
    if current == new:
        raise ApiError("رمز جدید باید با رمز فعلی متفاوت باشد.", 400, {"new_password": "رمز جدید تکراری است."})
    await db.update_admin_password(admin["id"], auth.hash_password(new))
    await db.delete_admin_sessions_for_user(admin["id"])
    logger.info("رمز عبور ادمین پنل «%s» تغییر کرد.", admin["username"])
    response = web.json_response({"ok": True, "message": "رمز عبور تغییر کرد. لطفاً دوباره وارد شوید."})
    response.del_cookie(COOKIE_SESSION, path=SESSION_COOKIE_PATH)
    return response


async def api_meta(request: web.Request) -> web.Response:
    meta = menu_service.panel_meta()
    meta["preview_welcome"] = await menu_service.get_template("welcome")
    meta["preview_btn_back"] = await menu_service.get_template("btn_back")
    meta["preview_btn_back_main"] = await menu_service.get_template("btn_back_main")
    meta["preview_btn_apply_discount"] = await menu_service.get_template("btn_apply_discount")
    meta["preview_btn_remove_discount"] = await menu_service.get_template("btn_remove_discount")
    meta["preview_shortage_text"] = await menu_service.get_template("purchase_shortage_text")
    meta["custom_volume"] = await custom_volume.get_admin_payload()
    return web.json_response(meta)


# ===================== مدیریت منو =====================

async def api_menu_list(request: web.Request) -> web.Response:
    items = await db.get_all_menu_items()
    counts: dict[int, int] = {}
    for item in items:
        pid = item["parent_id"]
        if pid is not None:
            counts[int(pid)] = counts.get(int(pid), 0) + 1
    for item in items:
        item["children_count"] = counts.get(int(item["id"]), 0)
    return web.json_response({"items": items})


async def _validate_menu_payload(data: dict, item_id: int | None = None,
                                 existing: dict | None = None) -> dict:
    errors: dict[str, str] = {}

    raw_label = data.get("label")
    if not isinstance(raw_label, str):
        raw_label = ""
    label = _sanitize_text(raw_label).strip()
    if not label or len(label) > MAX_LABEL_LEN:
        errors["label"] = f"متن دکمه باید بین ۱ تا {MAX_LABEL_LEN} نویسه باشد."

    color = data.get("color", "default")
    if not isinstance(color, str) or color not in menu_service.COLORS:
        errors["color"] = "رنگ انتخاب‌شده نامعتبر است."

    action_type = data.get("action_type")
    if not isinstance(action_type, str) or action_type not in menu_service.ACTION_TYPES:
        errors["action_type"] = "نوع اکشن نامعتبر است."
        action_type = "text"

    # گروه سیستمی «صفحه تأیید خرید» فقط یک نمونه دارد و از پنل ساخته/تبدیل نمی‌شود
    if action_type == "purchase_confirm" and (
        existing is None or existing.get("action_type") != "purchase_confirm"
    ):
        errors["action_type"] = "نوع اکشن «صفحه تأیید خرید» سیستمی است و به‌صورت خودکار ساخته می‌شود."

    raw_response = data.get("response_text", "")
    if raw_response is None:
        raw_response = ""
    if not isinstance(raw_response, str):
        errors["response_text"] = "متن پاسخ نامعتبر است."
        raw_response = ""
    response_text = _sanitize_text(raw_response).strip()
    if len(response_text) > MAX_TEXT_LEN:
        errors["response_text"] = f"متن پاسخ حداکثر {MAX_TEXT_LEN} نویسه است."

    action_key: str | None = None
    url = ""
    if action_type == "builtin":
        action_key = str(data.get("action_key") or "")
        if action_key not in menu_service.BUILTIN_ACTIONS:
            errors["action_key"] = "اکشن داخلی انتخاب‌شده نامعتبر است."
        response_text = ""
    elif action_type == "text":
        if not response_text:
            errors["response_text"] = "برای گزینه «نمایش متن پاسخ»، متن پاسخ الزامی است."
    elif action_type == "submenu":
        pass  # متن سرصفحه اختیاری است
    elif action_type == "plan_list":
        action_key = str(data.get("action_key") or "")
        if action_key not in menu_service.PLAN_CATEGORIES:
            errors["action_key"] = "دسته پلن انتخاب‌شده نامعتبر است."
        # متن سرصفحه اختیاری است (در صورت خالی بودن، متن پیش‌فرض استفاده می‌شود)
    elif action_type == "goto":
        raw_target = data.get("action_key")
        try:
            target = int(str(raw_target).strip()) if raw_target not in (None, "") else 0
        except (TypeError, ValueError):
            target = -1
        if target < 0:
            errors["action_key"] = "منوی مقصد نامعتبر است."
        elif target == 0:
            action_key = "0"
        else:
            target_item = await db.get_menu_item(target)
            if not target_item:
                errors["action_key"] = "منوی مقصد یافت نشد."
            elif not target_item["is_active"]:
                errors["action_key"] = "منوی مقصد غیرفعال است."
            elif target_item["action_type"] not in menu_service.GOTO_TARGET_TYPES:
                errors["action_key"] = "مقصد پرش باید یک زیرمنو، گزینه متنی یا لیست پلن باشد."
            elif item_id is not None and target == item_id:
                errors["action_key"] = "مقصد پرش نمی‌تواند خود این گزینه باشد."
            else:
                action_key = str(target)
        response_text = ""
    elif action_type == "url":
        url = str(data.get("url") or "").strip()
        ok, message = _validate_url(url)
        if not ok:
            errors["url"] = message
        response_text = ""
    elif action_type == "webapp":
        url = str(data.get("url") or "").strip()
        if url:
            ok, message = _validate_url(url, require_https=True)
            if not ok:
                errors["url"] = message
        response_text = ""
    elif action_type == "confirm_purchase":
        response_text = ""
    elif action_type == "discount_code":
        # متن پاسخ = برچسب جایگزین وقتی کد تخفیف اعمال شده (حذف کد)
        if len(response_text) > MAX_LABEL_LEN:
            errors["response_text"] = f"برچسب حالت حذف کد حداکثر {MAX_LABEL_LEN} نویسه است."
    elif action_type == "wallet_topup":
        response_text = ""
    elif action_type == "custom_volume":
        response_text = ""
        action_key = None
        url = ""

    raw_parent = data.get("parent_id")
    parent_id: int | None
    parent_item: dict | None = None
    if raw_parent in (None, "", 0, "0"):
        parent_id = None
    else:
        try:
            parent_id = int(raw_parent)
        except (TypeError, ValueError):
            errors["parent_id"] = "منوی والد نامعتبر است."
            parent_id = None
        else:
            if parent_id <= 0:
                errors["parent_id"] = "منوی والد نامعتبر است."
                parent_id = None
            else:
                parent_item = await db.get_menu_item(parent_id)
                if not parent_item:
                    errors["parent_id"] = "منوی والد یافت نشد."
                elif parent_item["action_type"] not in menu_service.PARENT_CAPABLE_TYPES:
                    errors["parent_id"] = "فقط گزینه‌های «زیرمنو»، «صفحه تأیید خرید» یا «لیست پلن‌ها» می‌توانند والد باشند."
                elif item_id is not None:
                    if parent_id == item_id:
                        errors["parent_id"] = "یک گزینه نمی‌تواند والد خودش باشد."
                    else:
                        descendants = await db.get_menu_descendant_ids(item_id)
                        if parent_id in descendants:
                            errors["parent_id"] = "نمی‌توان زیرمنوی خودِ گزینه را والد آن قرار داد."

    if action_type in ("confirm_purchase", "discount_code", "wallet_topup"):
        if not parent_item or parent_item["action_type"] != "purchase_confirm":
            messages = {
                "confirm_purchase": "دکمه «تأیید خرید» فقط داخل «صفحه تأیید خرید» قابل تعریف است.",
                "discount_code": "دکمه «کد تخفیف» فقط داخل «صفحه تأیید خرید» قابل تعریف است.",
                "wallet_topup": "دکمه «شارژ کیف پول (کمبود موجودی)» فقط داخل «صفحه تأیید خرید» قابل تعریف است.",
            }
            errors["parent_id"] = messages[action_type]
    elif action_type == "purchase_confirm" and parent_item is not None:
        if parent_item["action_type"] != "submenu":
            errors["parent_id"] = "گروه «صفحه تأیید خرید» باید در منوی اصلی یا یک زیرمنو قرار گیرد."

    if parent_item is not None and parent_item["action_type"] == "plan_list" and action_type != "custom_volume":
        errors["parent_id"] = "داخل دسته پلن‌ها فقط گزینه «حجم دلخواه» قابل تعریف است."
    elif action_type == "custom_volume":
        if (not parent_item or parent_item["action_type"] != "plan_list"
                or str(parent_item.get("action_key") or "") != "volume"):
            errors["parent_id"] = "گزینه «حجم دلخواه» فقط داخل لیست پلن‌های حجمی قابل تعریف است."

    new_row = _as_bool(data.get("new_row", True), default=True)
    is_active = _as_bool(data.get("is_active", True), default=True)

    if errors:
        raise ApiError("اطلاعات واردشده نامعتبر است.", 400, errors)

    return {
        "parent_id": parent_id,
        "label": label,
        "color": color,
        "action_type": action_type,
        "response_text": response_text,
        "action_key": action_key,
        "url": url,
        "new_row": new_row,
        "is_active": is_active,
    }


async def _count_other_active_confirms(parent_id: int | None, exclude_id: int | None) -> int:
    siblings = await db.get_menu_children(parent_id)
    return sum(
        1 for s in siblings
        if s["action_type"] == "confirm_purchase" and s["is_active"] and s["id"] != exclude_id
    )


async def api_menu_create(request: web.Request) -> web.Response:
    data = await read_json(request)
    cleaned = await _validate_menu_payload(data)
    item_id = await db.create_menu_item(**cleaned)
    item = await db.get_menu_item(item_id)
    logger.info("گزینه منو ساخته شد: #%s (%s)", item_id, cleaned["label"])
    return web.json_response({"ok": True, "item": item}, status=201)


async def _protect_link_targets(target_ids: set[int]) -> None:
    keys = {str(item_id) for item_id in target_ids}
    for item in await db.get_all_menu_items():
        if (item['action_type'] == 'goto' and item['action_key'] in keys
                and item['id'] not in target_ids):
            raise ApiError(f"ابتدا مقصد دکمه پرش «{item['label']}» را تغییر دهید.", 409)


async def api_menu_update(request: web.Request) -> web.Response:
    item_id = _int_param(request, "id")
    existing = await db.get_menu_item(item_id)
    if not existing:
        raise ApiError("گزینه یافت نشد.", 404)
    data = await read_json(request)
    cleaned = await _validate_menu_payload(data, item_id=item_id, existing=existing)

    if existing["action_type"] in menu_service.SYSTEM_CONTAINER_TYPES and cleaned["action_type"] != existing["action_type"]:
        message = "گروه «صفحه تأیید خرید» سیستمی است و نوع آن قابل تغییر نیست."
        raise ApiError(message, 400, {"action_type": message})

    if cleaned["action_type"] not in menu_service.PARENT_CAPABLE_TYPES and await db.count_menu_children(item_id) > 0:
        message = "این گزینه دارای زیرمنو است؛ برای تغییر نوع، ابتدا زیرمنوها را حذف یا منتقل کنید."
        raise ApiError(message, 400, {"action_type": message})

    # محافظت از فرایند خرید: حداقل یک دکمه «تأیید خرید» فعال باید باقی بماند
    if existing["action_type"] == "confirm_purchase":
        stays_active_confirm = (
            cleaned["action_type"] == "confirm_purchase" and bool(cleaned["is_active"])
        )
        if not stays_active_confirm and bool(existing["is_active"]):
            remaining = await _count_other_active_confirms(existing["parent_id"], item_id)
            if remaining == 0:
                message = "حداقل یک دکمه «تأیید خرید» فعال باید در صفحه تأیید خرید باقی بماند."
                field = "is_active" if cleaned["action_type"] == "confirm_purchase" else "action_type"
                raise ApiError(message, 400, {field: message})

    if not cleaned['is_active'] or cleaned['action_type'] not in menu_service.GOTO_TARGET_TYPES:
        await _protect_link_targets({item_id})

    if cleaned["parent_id"] != existing["parent_id"]:
        siblings = await db.get_menu_children(cleaned["parent_id"])
        cleaned["sort_order"] = max((int(s["sort_order"]) for s in siblings), default=-1) + 1

    await db.update_menu_item(item_id, cleaned)
    return web.json_response({"ok": True, "item": await db.get_menu_item(item_id)})


async def api_menu_delete(request: web.Request) -> web.Response:
    item_id = _int_param(request, "id")
    existing = await db.get_menu_item(item_id)
    if not existing:
        raise ApiError("گزینه یافت نشد.", 404)

    if existing["action_type"] in menu_service.SYSTEM_CONTAINER_TYPES:
        raise ApiError("گروه سیستمی «صفحه تأیید خرید» قابل حذف نیست؛ فقط دکمه‌های داخل آن قابل مدیریت هستند.", 400)

    if existing["action_type"] == "confirm_purchase":
        remaining = await _count_other_active_confirms(existing["parent_id"], item_id)
        if remaining == 0 and bool(existing["is_active"]):
            raise ApiError("حداقل یک دکمه «تأیید خرید» فعال باید باقی بماند و قابل حذف نیست.", 400)

    descendants = await db.get_menu_descendant_ids(item_id)
    for desc_id in descendants:
        desc = await db.get_menu_item(desc_id)
        if desc and desc["action_type"] in menu_service.SYSTEM_CONTAINER_TYPES:
            raise ApiError(
                "این گزینه شامل گروه سیستمی «صفحه تأیید خرید» است؛ ابتدا آن را از این زیرمنو خارج (منتقل) کنید.",
                400,
            )

    await _protect_link_targets({item_id, *descendants})
    deleted = await db.delete_menu_item(item_id)
    logger.info("گزینه منو حذف شد: #%s (تعداد حذف‌شده: %s)", item_id, deleted)
    return web.json_response({"ok": True, "deleted": deleted})


async def api_menu_move(request: web.Request) -> web.Response:
    item_id = _int_param(request, "id")
    item = await db.get_menu_item(item_id)
    if not item:
        raise ApiError("گزینه یافت نشد.", 404)
    data = await read_json(request)
    direction = data.get("direction")
    if direction not in ("up", "down"):
        raise ApiError("جهت حرکت باید up یا down باشد.", 400)

    siblings = await db.get_menu_children(item["parent_id"])
    ids = [int(s["id"]) for s in siblings]
    index = ids.index(item_id)
    target = index - 1 if direction == "up" else index + 1
    if 0 <= target < len(ids):
        ids[index], ids[target] = ids[target], ids[index]
        await db.set_menu_order(item["parent_id"], ids)
    return web.json_response({"ok": True, "ids": ids})


async def api_menu_reorder(request: web.Request) -> web.Response:
    data = await read_json(request)
    raw_parent = data.get("parent_id")
    if raw_parent in (None, "", 0, "0"):
        parent_id = None
    else:
        try:
            parent_id = int(raw_parent)
        except (TypeError, ValueError):
            raise ApiError("منوی والد نامعتبر است.", 400)
        if parent_id <= 0:
            raise ApiError("منوی والد نامعتبر است.", 400)
        if not await db.get_menu_item(parent_id):
            raise ApiError("منوی والد یافت نشد.", 404)

    ids = data.get("ids")
    if (
        not isinstance(ids, list)
        or not ids
        or not all(isinstance(i, int) and not isinstance(i, bool) for i in ids)
        or len(ids) != len(set(ids))
    ):
        raise ApiError("لیست شناسه‌ها نامعتبر است.", 400)

    siblings = await db.get_menu_children(parent_id)
    if set(ids) != {int(s["id"]) for s in siblings}:
        raise ApiError("ترتیب ارسال‌شده با گزینه‌های این منو مطابقت ندارد.", 400)

    await db.set_menu_order(parent_id, ids)
    return web.json_response({"ok": True})


# ===================== متن‌های ربات =====================

async def api_texts_list(request: web.Request) -> web.Response:
    rows = await db.get_all_texts()
    defaults = get_default_texts()
    texts = []
    for row in rows:
        value = row.get("value") or ""
        texts.append({
            "key": row["key"],
            "value": value,
            "description": row.get("description") or (defaults[row["key"]][1] if row["key"] in defaults else ""),
            "variables": sorted(set(PLACEHOLDER_RE.findall(value))),
            "updated_at": row.get("updated_at"),
        })
    return web.json_response({"texts": texts, "variables": STANDARD_VARIABLES})


async def api_text_update(request: web.Request) -> web.Response:
    key = request.match_info.get("key", "")
    defaults = get_default_texts()
    existing = await db.get_text(key)
    if existing is None and key not in defaults:
        raise ApiError("کلید متن یافت نشد.", 404)
    if not re.match(r"^[a-z0-9_]{1,64}$", key):
        raise ApiError("کلید متن نامعتبر است.", 400)

    data = await read_json(request)
    value = data.get("value")
    if not isinstance(value, str):
        raise ApiError("مقدار متن نامعتبر است.", 400, {"value": "مقدار متن نامعتبر است."})
    value = _sanitize_text(value).strip()
    if not value:
        raise ApiError("متن نمی‌تواند خالی باشد.", 400, {"value": "متن نمی‌تواند خالی باشد."})
    if len(value) > MAX_TEXT_LEN:
        raise ApiError(f"متن حداکثر {MAX_TEXT_LEN} نویسه است.", 400, {"value": "متن طولانی است."})

    description = defaults[key][1] if key in defaults else None
    await db.set_text(key, value, description)
    logger.info("متن ربات ویرایش شد: %s", key)
    return web.json_response({"ok": True, "key": key, "value": value})


# ===================== تنظیمات اعلان‌ها =====================

async def _settings_payload() -> dict:
    text_key = "admin_new_user_notify_text"
    sn_settings = await service_notifications.get_settings()
    sn_texts = {}
    for key in service_notifications.NOTIFY_TEXT_KEYS:
        if key.startswith("service_notify_"):
            sn_texts[key] = await menu_service.get_template(key)
    return {
        "new_user_notify": await db.get_bool_setting(NEW_USER_NOTIFY_SETTING_KEY, True),
        "new_user_notify_text": await menu_service.get_template(text_key),
        "new_user_notify_text_key": text_key,
        "new_user_notify_variables": sorted(
            PLACEHOLDER_RE.findall(await menu_service.get_template(text_key))
        ),
        "service_notify": sn_settings,
        "service_notify_text_keys": list(service_notifications.NOTIFY_TEXT_KEYS),
        "service_notify_texts": sn_texts,
        "service_notify_interval_minutes": getattr(config, "SERVICE_NOTIFY_INTERVAL_MINUTES", 5),
        "auto_approve": await auto_approval.get_settings(),
        "auto_approve_scopes": list(auto_approval.SCOPE_OPTIONS),
        "instant_delivery": await instant_delivery.get_settings(),
        "trial": await trial.get_settings(),
        "trial_text_keys": sorted(
            k for k in get_default_texts().keys() if k.startswith("trial_")
        ),
        "membership": {
            **(await membership.get_settings()),
            "verified_count": await db.get_membership_verified_count(),
            "cache_ttl_seconds": int(membership.CACHE_TTL_SECONDS),
            "max_channels": membership.MAX_CHANNELS,
            "text_keys": list(membership.TEXT_KEYS),
        },
    }


def _coerce_bool_value(value) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ("1", "true", "yes", "on"):
            return True
        if low in ("0", "false", "no", "off"):
            return False
    raise ValueError("invalid_bool")


def _coerce_int_value(value, min_value: int, max_value: int) -> int:
    if isinstance(value, bool) or value is None:
        raise ValueError("invalid_int")
    try:
        if isinstance(value, float) and not value.is_integer():
            raise ValueError
        num = int(str(value).strip())
    except (TypeError, ValueError):
        raise ValueError("invalid_int")
    if num < min_value or num > max_value:
        raise ValueError("out_of_range")
    return num


def _coerce_float_value(value, min_value: float, max_value: float) -> float:
    if isinstance(value, bool) or value is None:
        raise ValueError("invalid_number")
    try:
        num = float(str(value).strip())
    except (TypeError, ValueError):
        raise ValueError("invalid_number")
    if num != num or num in (float("inf"), float("-inf")):
        raise ValueError("invalid_number")
    if num < min_value or num > max_value:
        raise ValueError("out_of_range")
    return num


def _validate_membership_channels(raw_channels) -> tuple[list[dict], list[str]]:
    """اعتبارسنجی لیست کانال‌های عضویت اجباری (ورودی پنل)."""
    errors: list[str] = []
    channels: list[dict] = []
    if not isinstance(raw_channels, list):
        return [], ["ساختار لیست کانال‌ها نامعتبر است."]
    if len(raw_channels) > membership.MAX_CHANNELS:
        errors.append(f"حداکثر {membership.MAX_CHANNELS} کانال قابل تنظیم است.")
    seen: set[str] = set()
    for idx, item in enumerate(raw_channels, start=1):
        if not isinstance(item, dict):
            errors.append(f"کانال {idx}: ساختار نامعتبر است.")
            continue
        raw_chat = item.get("chat_id") if item.get("chat_id") is not None else item.get("channel_id", "")
        raw_url = (
            item.get("join_url") if item.get("join_url") is not None
            else (item.get("url") if item.get("url") is not None else item.get("link", ""))
        )
        raw_label = item.get("label")
        chat_id = _sanitize_text(str(raw_chat or "")).strip()
        join_url = _sanitize_text(str(raw_url or "")).strip()
        label = _sanitize_text(str(raw_label or "")).replace("\n", " ").replace("\t", " ").strip()
        if not chat_id and not join_url and not label:
            continue  # ردیف خالی
        if not chat_id:
            errors.append(f"کانال {idx}: شناسه کانال را وارد کنید.")
        elif not membership.is_valid_channel_id(chat_id):
            errors.append(f"کانال {idx}: شناسه باید عددی (مثل -1001234567890) یا @username باشد.")
        if not join_url:
            errors.append(f"کانال {idx}: لینک عضویت را وارد کنید.")
        elif not membership.is_valid_join_url(join_url):
            errors.append(f"کانال {idx}: لینک عضویت باید با http:// یا https:// شروع شود و فاصله نداشته باشد.")
        if len(label) > membership.LABEL_MAX_LEN:
            errors.append(f"کانال {idx}: برچسب دکمه حداکثر {membership.LABEL_MAX_LEN} نویسه است.")
        key = chat_id.lower()
        if chat_id and key in seen:
            errors.append(f"کانال {idx}: شناسه کانال تکراری است.")
        if chat_id:
            seen.add(key)
        if chat_id and join_url:
            channels.append({"chat_id": chat_id, "join_url": join_url, "label": label[:membership.LABEL_MAX_LEN]})
    return channels, errors


async def api_settings_get(request: web.Request) -> web.Response:
    return web.json_response(await _settings_payload())


async def api_settings_update(request: web.Request) -> web.Response:
    data = await read_json(request)
    errors: dict[str, str] = {}
    new_enabled = None
    new_text = None
    service_updates: dict = {}
    trial_updates: dict = {}
    auto_approve_updates: dict = {}
    instant_delivery_updates: dict = {}
    membership_updates: dict = {}
    if "new_user_notify" in data:
        try:
            new_enabled = _coerce_bool_value(data["new_user_notify"])
        except ValueError:
            errors["new_user_notify"] = "مقدار روشن/خاموش نامعتبر است."
    if "new_user_notify_text" in data:
        raw = data["new_user_notify_text"]
        if not isinstance(raw, str):
            errors["new_user_notify_text"] = "متن اعلان نامعتبر است."
        else:
            value = _sanitize_text(raw).strip()
            if not value:
                errors["new_user_notify_text"] = "متن اعلان نمی‌تواند خالی باشد."
            elif len(value) > MAX_TEXT_LEN:
                errors["new_user_notify_text"] = f"متن اعلان حداکثر {MAX_TEXT_LEN} نویسه است."
            else:
                new_text = value

    if "service_notify" in data:
        raw_sn = data["service_notify"]
        if not isinstance(raw_sn, dict):
            errors["service_notify"] = "ساختار تنظیمات اعلان سرویس نامعتبر است."
        else:
            for field in ("enabled", "volume_enabled", "expiry_enabled", "ended_enabled", "expired_enabled"):
                if field in raw_sn:
                    try:
                        service_updates[field] = _coerce_bool_value(raw_sn[field])
                    except ValueError:
                        errors[f"service_notify.{field}"] = "مقدار روشن/خاموش نامعتبر است."
            ranges = {
                "low_volume_percent": (1, 99),
                "critical_volume_percent": (1, 99),
                "expiry_days": (1, 365),
                "critical_expiry_days": (1, 365),
            }
            for field, (lo, hi) in ranges.items():
                if field in raw_sn:
                    try:
                        service_updates[field] = _coerce_int_value(raw_sn[field], lo, hi)
                    except ValueError:
                        errors[f"service_notify.{field}"] = f"عدد باید بین {lo} و {hi} باشد."
            if not any(k.startswith("service_notify.") for k in errors):
                current = await service_notifications.get_settings()
                effective = {**current, **{k: v for k, v in service_updates.items()}}
                if int(effective["critical_volume_percent"]) > int(effective["low_volume_percent"]):
                    errors["service_notify.critical_volume_percent"] = (
                        "آستانه هشدار شدید حجم نمی‌تواند بیشتر از آستانه عادی باشد."
                    )
                if int(effective["critical_expiry_days"]) > int(effective["expiry_days"]):
                    errors["service_notify.critical_expiry_days"] = (
                        "آستانه هشدار شدید انقضا نمی‌تواند بیشتر از آستانه عادی باشد."
                    )

    if "auto_approve" in data:
        raw_aa = data["auto_approve"]
        if not isinstance(raw_aa, dict):
            errors["auto_approve"] = "ساختار تنظیمات حالت تایید خودکار نامعتبر است."
        else:
            if "enabled" in raw_aa:
                try:
                    auto_approve_updates["enabled"] = _coerce_bool_value(raw_aa["enabled"])
                except ValueError:
                    errors["auto_approve.enabled"] = "مقدار روشن/خاموش نامعتبر است."
            if "scope" in raw_aa:
                scope = str(raw_aa["scope"] or "").strip().lower()
                if scope not in auto_approval.VALID_SCOPES:
                    errors["auto_approve.scope"] = "دامنه باید wallet، wallet_receipt یا all باشد."
                else:
                    auto_approve_updates["scope"] = scope
            if "max_amount" in raw_aa:
                try:
                    auto_approve_updates["max_amount"] = _coerce_int_value(
                        raw_aa["max_amount"], 0, auto_approval.MAX_AMOUNT_LIMIT
                    )
                except ValueError:
                    errors["auto_approve.max_amount"] = "سقف مبلغ باید عدد صحیح نامنفی باشد (۰ = بدون محدودیت)."
            daily_raw = raw_aa.get("daily_limit_per_user")
            if daily_raw is None and "daily_limit" in raw_aa:
                daily_raw = raw_aa.get("daily_limit")
            if daily_raw is not None or "daily_limit_per_user" in raw_aa or "daily_limit" in raw_aa:
                try:
                    auto_approve_updates["daily_limit_per_user"] = _coerce_int_value(
                        daily_raw, 0, auto_approval.MAX_DAILY_LIMIT
                    )
                except ValueError:
                    errors["auto_approve.daily_limit_per_user"] = (
                        "سقف روزانه باید عدد صحیح بین ۰ تا ۱۰۰۰ باشد (۰ = بدون محدودیت)."
                    )

    if "instant_delivery" in data:
        raw_id = data["instant_delivery"]
        if not isinstance(raw_id, dict):
            errors["instant_delivery"] = "ساختار تنظیمات ارسال فوری کانفیگ نامعتبر است."
        else:
            if "enabled" in raw_id:
                try:
                    instant_delivery_updates["enabled"] = _coerce_bool_value(raw_id["enabled"])
                except ValueError:
                    errors["instant_delivery.enabled"] = "مقدار روشن/خاموش نامعتبر است."
            if "max_amount" in raw_id:
                raw_max = raw_id["max_amount"]
                if raw_max is None or (isinstance(raw_max, str) and not raw_max.strip()):
                    instant_delivery_updates["max_amount"] = 0
                else:
                    try:
                        instant_delivery_updates["max_amount"] = _coerce_int_value(
                            raw_max, 0, instant_delivery.MAX_AMOUNT_LIMIT
                        )
                    except ValueError:
                        errors["instant_delivery.max_amount"] = (
                            "سقف مبلغ باید عدد صحیح نامنفی باشد (خالی یا ۰ = بدون محدودیت)."
                        )

    if "trial" in data:
        raw_trial = data["trial"]
        if not isinstance(raw_trial, dict):
            errors["trial"] = "ساختار تنظیمات تست رایگان نامعتبر است."
        else:
            if "enabled" in raw_trial:
                try:
                    trial_updates["enabled"] = _coerce_bool_value(raw_trial["enabled"])
                except ValueError:
                    errors["trial.enabled"] = "مقدار روشن/خاموش نامعتبر است."
            if "data_gb" in raw_trial:
                try:
                    trial_updates["data_gb"] = round(
                        _coerce_float_value(raw_trial["data_gb"], 0.01, 1000), 3
                    )
                except ValueError:
                    errors["trial.data_gb"] = "حجم باید عددی بین ۰.۰۱ تا ۱۰۰۰ گیگابایت باشد."
            if "duration_hours" in raw_trial:
                try:
                    trial_updates["duration_hours"] = _coerce_int_value(
                        raw_trial["duration_hours"], 1, 720
                    )
                except ValueError:
                    errors["trial.duration_hours"] = "مدت باید عدد صحیح بین ۱ تا ۷۲۰ ساعت باشد."
            if "connection_limit" in raw_trial:
                try:
                    trial_updates["connection_limit"] = _coerce_int_value(
                        raw_trial["connection_limit"], 0, 100
                    )
                except ValueError:
                    errors["trial.connection_limit"] = "محدودیت دستگاه باید عدد صحیح بین ۰ تا ۱۰۰ باشد (۰ = نامحدود)."

    if "membership" in data:
        raw_ms = data["membership"]
        if not isinstance(raw_ms, dict):
            errors["membership"] = "ساختار تنظیمات عضویت اجباری نامعتبر است."
        else:
            if "enabled" in raw_ms:
                try:
                    membership_updates["enabled"] = _coerce_bool_value(raw_ms["enabled"])
                except ValueError:
                    errors["membership.enabled"] = "مقدار روشن/خاموش نامعتبر است."
            if "allow_on_error" in raw_ms:
                try:
                    membership_updates["allow_on_error"] = _coerce_bool_value(raw_ms["allow_on_error"])
                except ValueError:
                    errors["membership.allow_on_error"] = "مقدار روشن/خاموش نامعتبر است."
            if "channels" in raw_ms:
                channels, channel_errors = _validate_membership_channels(raw_ms["channels"])
                if channel_errors:
                    errors["membership.channels"] = " ".join(channel_errors)
                else:
                    membership_updates["channels"] = channels
            if not any(k.startswith("membership.") for k in errors):
                current_ms = await membership.get_settings()
                effective_enabled = membership_updates.get("enabled", current_ms["enabled"])
                effective_channels = membership_updates.get("channels", current_ms["channels"])
                if effective_enabled and not effective_channels:
                    errors["membership.channels"] = (
                        "برای فعال‌سازی عضویت اجباری، حداقل یک کانال معتبر با شناسه و لینک عضویت تنظیم کنید."
                    )

    if errors:
        raise ApiError("ورودی نامعتبر است.", 400, errors)

    if new_enabled is not None:
        await db.set_setting(NEW_USER_NOTIFY_SETTING_KEY, "1" if new_enabled else "0")
    if new_text is not None:
        text_key = "admin_new_user_notify_text"
        defaults = get_default_texts()
        description = defaults[text_key][1] if text_key in defaults else None
        await db.set_text(text_key, new_text, description)
    if service_updates:
        await service_notifications.save_settings(service_updates)
    if trial_updates:
        await trial.save_settings(trial_updates)
    if auto_approve_updates:
        await auto_approval.save_settings(auto_approve_updates)
    if instant_delivery_updates:
        await instant_delivery.save_settings(instant_delivery_updates)
    if membership_updates:
        await membership.save_settings(membership_updates)
    logger.info(
        "تنظیمات اعلان‌ها ذخیره شد (new_user=%s, text_changed=%s, service_fields=%s, "
        "trial_fields=%s, auto_approve_fields=%s, instant_delivery_fields=%s, membership_fields=%s)",
        new_enabled, new_text is not None, sorted(service_updates.keys()),
        sorted(trial_updates.keys()), sorted(auto_approve_updates.keys()),
        sorted(instant_delivery_updates.keys()), sorted(membership_updates.keys()),
    )
    return web.json_response({"ok": True, **(await _settings_payload())})


async def api_membership_test(request: web.Request) -> web.Response:
    """تست وضعیت ربات در کانال‌ها (ادمین بودن و امکان خواندن اعضا)."""
    data = await read_json(request)
    channels: list[str] = []
    if "channels" in data and data.get("channels") is not None:
        raw_channels = data.get("channels")
        if not isinstance(raw_channels, list):
            raise ApiError("لیست کانال‌ها نامعتبر است.", 400, {"channels": "لیست کانال‌ها نامعتبر است."})
        for item in raw_channels:
            if isinstance(item, dict):
                raw_chat = item.get("chat_id") if item.get("chat_id") is not None else item.get("channel_id", "")
            else:
                raw_chat = item
            chat_id = _sanitize_text(str(raw_chat or "")).strip()
            if chat_id:
                channels.append(chat_id)
    else:
        saved = await membership.get_settings()
        channels = [ch["chat_id"] for ch in saved["channels"]]
    if not channels:
        raise ApiError("هیچ کانالی برای تست وجود ندارد. ابتدا شناسه کانال را وارد کنید.", 400)
    if len(channels) > membership.MAX_CHANNELS:
        raise ApiError(f"حداکثر {membership.MAX_CHANNELS} کانال قابل تست است.", 400)
    bot = request.app.get("bot")
    results = []
    for chat_id in channels:
        results.append(await membership.test_channel_status(bot, chat_id))
    return web.json_response({"ok": all(r.get("ok") for r in results), "results": results})


async def api_trials_list(request: web.Request) -> web.Response:
    query = (request.query.get("q") or "").strip()[:80]
    page, per_page = _page_params(request)
    rows, total = await db.list_trials(per_page, (page - 1) * per_page, query or None)
    status_labels = {
        "processing": "در حال پردازش",
        "active": "فعال",
        "failed": "ناموفق",
    }
    trials = []
    for row in rows:
        item = dict(row)
        item["status_label"] = status_labels.get(str(row.get("status") or ""), str(row.get("status") or ""))
        item["delivered"] = bool(row.get("delivered"))
        item["volume_text"] = provisioning.format_traffic(int(row.get("data_limit_bytes") or 0))
        item["expire_text"] = provisioning.format_expiry(row.get("expire_at"))
        item["duration_hours"] = int(row.get("duration_hours") or 0)
        item["connection_limit"] = int(row.get("connection_limit") or 0)
        item["connection_limit_text"] = (
            "نامحدود" if item["connection_limit"] <= 0 else f"{item['connection_limit']} دستگاه"
        )
        full_name = " ".join(
            p for p in (str(row.get("tg_first_name") or "").strip(),) if p
        ).strip()
        item["display_name"] = full_name
        item.pop("config_links", None)
        item.pop("subscription_url", None)
        trials.append(item)
    return web.json_response({"trials": trials, "total": total, "page": page, "per_page": per_page})


# ===================== نمای کلی / کاربران / تراکنش‌ها / پلن‌ها =====================

async def api_overview(request: web.Request) -> web.Response:
    stats = await db.get_bot_stats()
    stats["total_wallet_sum_text"] = format_toman(int(stats["total_wallet_sum"]))
    pending_charges = await db.get_transactions_by_status("charge", "pending")
    pending_purchases = await db.get_transactions_by_status("purchase", "awaiting_delivery")
    failed_purchases = await db.get_transactions_by_status("purchase", "failed")
    stats["pending_charges"] = len(pending_charges)
    stats["pending_purchases"] = len(pending_purchases)
    stats["failed_purchases"] = len(failed_purchases)
    return web.json_response(stats)


async def api_users_list(request: web.Request) -> web.Response:
    query = (request.query.get("q") or "").strip()[:80]
    page, per_page = _page_params(request)
    rows, total = await db.list_users(query or None, per_page, (page - 1) * per_page)
    for row in rows:
        row["is_banned"] = bool(row["is_banned"])
        row["balance_text"] = format_toman(int(row["wallet_balance"] or 0))
    return web.json_response({"users": rows, "total": total, "page": page, "per_page": per_page})


async def api_user_detail(request: web.Request) -> web.Response:
    tg_id = _int_param(request, "tg_id")
    user = await db.get_user(tg_id)
    if not user:
        raise ApiError("کاربر یافت نشد.", 404)
    user["is_banned"] = bool(user["is_banned"])
    wallet = await db.get_wallet_summary(tg_id)
    user["balance_text"] = format_toman(wallet["balance"])
    user["held_text"] = format_toman(wallet["held"])
    user["available_text"] = format_toman(wallet["available"])
    txs = await db.get_user_transactions(tg_id, limit=100)
    history_map = await db.get_order_history_map([int(t["id"]) for t in txs])
    for tx in txs:
        tx["amount_text"] = format_toman(tx["amount"]) if tx["type"] == "purchase" or tx["amount"] else "—"
        if tx.get("plan_snapshot"):
            plan_terms = (await db.get_order_plan(tx)) or {}
            tx["plan_title"] = plan_terms.get("title")
            for field in ("plan_type", "volume_gb", "price_per_gb"):
                if tx.get(field) is None:
                    tx[field] = plan_terms.get(field if field != "plan_type" else "type")
        tx.pop("plan_snapshot", None)
        tx["has_receipt"] = bool(tx.get("receipt_photo_id"))
        tx.pop("receipt_photo_id", None)
        tx["auto_approved"] = (str(tx.get("approval_mode") or "").lower() == "auto")
        tx["instant_delivery"] = (str(tx.get("approval_mode") or "").lower() == "instant")
        tx["history"] = history_map.get(int(tx["id"]), [])
    return web.json_response({"user": user, "transactions": txs})


async def api_user_ban(request: web.Request) -> web.Response:
    tg_id = _int_param(request, "tg_id")
    user = await db.get_user(tg_id)
    if not user:
        raise ApiError("کاربر یافت نشد.", 404)
    data = await read_json(request)
    if "banned" not in data:
        raise ApiError("وضعیت مسدودسازی مشخص نشده است.", 400)
    banned = bool(_as_bool(data.get("banned")))
    await db.set_ban_status(tg_id, banned)

    bot = request.app.get("bot")
    if bot is not None:
        try:
            message = await menu_service.text(
                "error_banned_text" if banned else "unban_text"
            )
            await bot.send_message(tg_id, message)
        except Exception:
            pass  # کاربر ممکن است ربات را بلاک کرده باشد
    logger.info("وضعیت مسدودسازی کاربر %s توسط پنل تغییر کرد: %s", tg_id, banned)
    return web.json_response({"ok": True, "banned": banned})


async def api_transactions_list(request: web.Request) -> web.Response:
    tx_type = request.query.get("type") or None
    status = request.query.get("status") or None
    if tx_type is not None and tx_type not in VALID_TX_TYPES:
        raise ApiError("نوع تراکنش نامعتبر است.", 400)
    if status is not None and status not in VALID_TX_STATUSES:
        raise ApiError("وضعیت تراکنش نامعتبر است.", 400)
    page, per_page = _page_params(request)
    rows, total = await db.list_transactions(tx_type, status, per_page, (page - 1) * per_page)
    history_map = await db.get_order_history_map([int(r["id"]) for r in rows])
    for row in rows:
        row["amount_text"] = format_toman(row["amount"]) if row["type"] == "purchase" or row["amount"] else "—"
        row["has_receipt"] = bool(row.get("receipt_photo_id"))
        row.pop("receipt_photo_id", None)
        row["refunded_amount_text"] = (
            format_toman(int(row["refund_amount"] or 0)) if row.get("refund_amount") else None
        )
        row["auto_approved"] = (str(row.get("approval_mode") or "").lower() == "auto")
        row["instant_delivery"] = (str(row.get("approval_mode") or "").lower() == "instant")
        row["is_custom_volume"] = (
            row.get("plan_type") == custom_volume.PLAN_TYPE
            or row.get("plan_key") == custom_volume.CUSTOM_PLAN_KEY
        )
        row["history"] = history_map.get(int(row["id"]), [])
    return web.json_response({"transactions": rows, "total": total, "page": page, "per_page": per_page})


async def api_wallet_ledger(request: web.Request) -> web.Response:
    user_id_raw = (request.query.get("user_id") or "").strip()
    user_id = None
    if user_id_raw:
        try:
            user_id = int(user_id_raw)
        except ValueError:
            raise ApiError("شناسه کاربر نامعتبر است.", 400)
    page, per_page = _page_params(request)
    rows, total = await db.list_wallet_ledger(user_id, per_page, (page - 1) * per_page)
    TYPE_LABELS = {
        "topup": "شارژ کیف پول",
        "purchase_hold": "رزرو خرید",
        "purchase_charge": "پرداخت خرید",
        "purchase_release": "آزادسازی رزرو",
        "refund": "بازپرداخت",
        "manual_add": "افزایش دستی",
        "manual_deduct": "کاهش دستی",
    }
    for row in rows:
        row["type_label"] = TYPE_LABELS.get(row["type"], row["type"])
        row["amount_text"] = format_toman(abs(int(row["amount"] or 0)))
        row["hold_amount_text"] = format_toman(abs(int(row["hold_amount"] or 0)))
        row["balance_text"] = format_toman(int(row["balance_after"] or 0))
        row["available_text"] = format_toman(int(row["available_after"] or 0))
        row["is_credit"] = int(row["amount"] or 0) > 0
    summary = None
    if user_id is not None:
        summary = await db.get_wallet_summary(user_id)
        summary["balance_text"] = format_toman(int(summary["balance"]))
        summary["held_text"] = format_toman(int(summary["held"]))
        summary["available_text"] = format_toman(int(summary["available"]))
    return web.json_response({
        "entries": rows, "total": total, "page": page, "per_page": per_page,
        "summary": summary,
    })


async def api_wallet_refund_candidates(request: web.Request) -> web.Response:
    candidates = await db.find_refund_candidates()
    for row in candidates:
        row["amount_text"] = format_toman(int(row["amount"] or 0))
        row["refundable"] = True
    return web.json_response({"candidates": candidates, "total": len(candidates)})


def _parse_int_strict(value, name: str, min_value: int, max_value: int, errors: dict) -> int | None:
    if isinstance(value, bool):
        errors[name] = "عدد نامعتبر است."
        return None
    try:
        if isinstance(value, float) and not value.is_integer():
            raise ValueError
        number = int(str(value).strip())
    except (TypeError, ValueError):
        errors[name] = "عدد نامعتبر است."
        return None
    if number < min_value or number > max_value:
        errors[name] = f"عدد باید بین {min_value} و {max_value} باشد."
        return None
    return number


def _validate_plan_payload(data: dict) -> dict:
    errors: dict[str, str] = {}
    raw_title = data.get("title")
    title = _sanitize_text(raw_title).strip() if isinstance(raw_title, str) else ""
    if not title or len(title) > 100:
        errors["title"] = "عنوان پلن باید بین ۱ تا ۱۰۰ نویسه باشد."

    price = _parse_int_strict(data.get("price"), "price", 0, 10**12, errors)
    plan_type = data.get("type")
    if plan_type not in ("volume", "unlimited"):
        errors["type"] = "نوع پلن باید volume یا unlimited باشد."
        plan_type = "volume"

    volume_gb = None
    users = None
    duration_days = None
    if plan_type == "volume":
        volume_gb = _parse_int_strict(data.get("volume_gb"), "volume_gb", 1, 1_000_000, errors)
    else:
        users = _parse_int_strict(data.get("users"), "users", 1, 10_000, errors)
    raw_duration = data.get("duration_days")
    if raw_duration not in (None, ""):
        duration_days = _parse_int_strict(raw_duration, "duration_days", 0, 36500, errors)
        if duration_days == 0:
            duration_days = None

    if errors:
        raise ApiError("اطلاعات پلن نامعتبر است.", 400, errors)
    return {
        "title": title, "price": price, "type": plan_type,
        "volume_gb": volume_gb, "users": users, "duration_days": duration_days,
    }


async def api_plans_list(request: web.Request) -> web.Response:
    plans = await db.list_plans()
    duration = await menu_service.get_template("plan_duration_label")
    no_expiry = await menu_service.get_template("plan_no_expiry_label")
    for plan in plans:
        plan["duration_text"] = await menu_service.plan_duration_text(plan, duration, no_expiry)
        plan["price_text"] = format_toman(int(plan["price"]))
    return web.json_response({"plans": plans})


async def api_plan_create(request: web.Request) -> web.Response:
    data = await read_json(request)
    errors: dict[str, str] = {}
    key = data.get("plan_key")
    if not isinstance(key, str) or not PLAN_KEY_RE.match(key):
        errors["plan_key"] = "کلید پلن باید ۱ تا ۳۲ نویسه شامل حروف انگلیسی، عدد، _ یا - باشد."
    elif key == custom_volume.CUSTOM_PLAN_KEY:
        errors["plan_key"] = "این کلید برای گزینه «حجم دلخواه» رزرو شده است."
    cleaned = _validate_plan_payload(data)
    if errors:
        raise ApiError("اطلاعات پلن نامعتبر است.", 400, errors)
    created = await db.create_plan(key, cleaned["title"], cleaned["price"], cleaned["type"],
                                   cleaned["volume_gb"], cleaned["users"], cleaned["duration_days"])
    if not created:
        raise ApiError("پلنی با این کلید از قبل وجود دارد.", 409, {"plan_key": "کلید تکراری است."})
    logger.info("پلن جدید ساخته شد: %s", key)
    return web.json_response({"ok": True, "plan_key": key}, status=201)


async def api_plan_update(request: web.Request) -> web.Response:
    key = request.match_info.get("key", "")
    if not PLAN_KEY_RE.match(key):
        raise ApiError("کلید پلن نامعتبر است.", 400)
    existing = await db.get_plan(key)
    if not existing:
        raise ApiError("پلن یافت نشد.", 404)
    data = await read_json(request)
    cleaned = _validate_plan_payload(data)
    await db.update_plan_full(key, cleaned["title"], cleaned["price"], cleaned["type"],
                              cleaned["volume_gb"], cleaned["users"], cleaned["duration_days"])
    logger.info("پلن ویرایش شد: %s", key)
    return web.json_response({"ok": True, "plan_key": key})


async def api_plan_delete(request: web.Request) -> web.Response:
    key = request.match_info.get("key", "")
    if not PLAN_KEY_RE.match(key):
        raise ApiError("کلید پلن نامعتبر است.", 400)
    try:
        deleted = await db.delete_plan(key)
    except ValueError as exc:
        raise ApiError(str(exc), 409) from exc
    if not deleted:
        raise ApiError("پلن یافت نشد.", 404)
    logger.info("پلن حذف شد: %s", key)
    return web.json_response({"ok": True})


# ===================== تنظیمات حجم دلخواه =====================

async def api_custom_volume_get(request: web.Request) -> web.Response:
    return web.json_response(await custom_volume.get_admin_payload())


async def api_custom_volume_update(request: web.Request) -> web.Response:
    data = await read_json(request)
    errors: dict[str, str] = {}
    updates: dict = {}
    if "enabled" in data:
        try:
            updates["enabled"] = _coerce_bool_value(data["enabled"])
        except ValueError:
            errors["enabled"] = "مقدار روشن/خاموش نامعتبر است."
    ranges = {
        "min_gb": (custom_volume.MIN_GB_LIMIT, custom_volume.MAX_GB_LIMIT),
        "max_gb": (custom_volume.MIN_GB_LIMIT, custom_volume.MAX_GB_LIMIT),
        "price_per_gb": (1, custom_volume.PRICE_PER_GB_LIMIT),
        "duration_days": (1, custom_volume.DURATION_DAYS_LIMIT),
    }
    labels = {
        "min_gb": "حداقل حجم",
        "max_gb": "حداکثر حجم",
        "price_per_gb": "قیمت هر گیگابایت",
        "duration_days": "مدت اعتبار",
    }
    for field, (lo, hi) in ranges.items():
        if field in data:
            try:
                updates[field] = _coerce_int_value(data[field], lo, hi)
            except ValueError:
                errors[field] = f"{labels[field]} باید عدد صحیح بین {lo} و {hi} باشد."
    if not errors:
        current = await custom_volume.get_settings()
        effective = {**current, **updates}
        if int(effective["min_gb"]) > int(effective["max_gb"]):
            errors["min_gb"] = "حداقل حجم نمی‌تواند بیشتر از حداکثر حجم باشد."
    if errors:
        raise ApiError("تنظیمات حجم دلخواه نامعتبر است.", 400, errors)
    await custom_volume.save_settings(updates)
    logger.info("تنظیمات حجم دلخواه از پنل وب به‌روزرسانی شد: %s", ", ".join(sorted(updates.keys())))
    payload = await custom_volume.get_admin_payload()
    return web.json_response({"ok": True, **payload})


# ===================== پنل PasarGuard =====================

VALID_PANEL_AUTH_MODES = {"auto", "api_key", "password"}
PANEL_API_KEY_RE = re.compile(r"^pg_key_[A-Za-z0-9_-]{8,200}$")
PANEL_NETLOC_RE = re.compile(r"^[A-Za-z0-9.\-:\[\]_]+$")


def _validate_panel_url(raw: str) -> str | None:
    """برگرداندن پیام خطا یا None در صورت معتبر بودن آدرس پنل"""
    if len(raw) > 300:
        return "آدرس پنل حداکثر ۳۰۰ نویسه است."
    if any(ch.isspace() or ord(ch) < 32 for ch in raw):
        return "آدرس پنل نباید فاصله یا کاراکتر کنترلی داشته باشد."
    parsed = urlparse(raw)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return "آدرس پنل باید با http:// یا https:// شروع شود."
    if parsed.username or parsed.password:
        return "نام کاربری/رمز را در آدرس پنل قرار ندهید؛ از فیلدهای جداگانه استفاده کنید."
    if not PANEL_NETLOC_RE.match(parsed.netloc):
        return "آدرس میزبان/پورت پنل نامعتبر است."
    try:
        parsed.port
    except ValueError:
        return "پورت آدرس پنل نامعتبر است."
    if parsed.query or parsed.fragment:
        return "آدرس پنل نباید query یا fragment داشته باشد."
    return None


def _parse_panel_group_ids(value) -> list[int]:
    """تبدیل ورودی group_ids (لیست یا رشته با کاما) به لیست شناسه‌های مثبت"""
    if isinstance(value, bool):
        raise ValueError
    if isinstance(value, str):
        items = [p.strip() for p in value.replace("،", ",").split(",") if p.strip()]
    elif isinstance(value, (list, tuple)):
        items = list(value)
    else:
        raise ValueError
    result: list[int] = []
    for item in items:
        if isinstance(item, bool):
            raise ValueError
        if isinstance(item, float) and not item.is_integer():
            raise ValueError
        try:
            number = int(str(item).strip())
        except (TypeError, ValueError):
            raise ValueError
        if number < 1 or number > 1_000_000_000:
            raise ValueError
        if number not in result:
            result.append(number)
    if len(result) > 50:
        raise ValueError
    return result


async def api_panel_settings_get(request: web.Request) -> web.Response:
    return web.json_response(await provisioning.get_settings_public())


async def api_panel_settings_put(request: web.Request) -> web.Response:
    data = await read_json(request)
    errors: dict[str, str] = {}
    updates: dict = {}

    if _as_bool(data.get("reset_to_env")) and "reset_to_env" in data:
        updates = {k: None for k in ("url", "username", "password", "api_key", "auth_mode", "group_ids")}
        await db.save_panel_settings(updates)
        pasarguard.reset_token_cache()
        logger.info("تنظیمات پنل PasarGuard به مقادیر .env بازنشانی شد")
        return web.json_response({"ok": True, "settings": await provisioning.get_settings_public()})

    if "url" in data:
        raw_url = data.get("url")
        if raw_url is None:
            updates["url"] = None
        elif not isinstance(raw_url, str):
            errors["url"] = "آدرس پنل نامعتبر است."
        else:
            url = _sanitize_text(raw_url).strip().rstrip("/")
            if not url:
                updates["url"] = None
            else:
                url_error = _validate_panel_url(url)
                if url_error:
                    errors["url"] = url_error
                else:
                    updates["url"] = url

    if "username" in data:
        raw_username = data.get("username")
        if raw_username is None:
            updates["username"] = None
        elif not isinstance(raw_username, str):
            errors["username"] = "نام کاربری نامعتبر است."
        else:
            username = _sanitize_text(raw_username).strip()
            if not username:
                updates["username"] = None
            elif len(username) > 128 or any(ord(ch) < 32 for ch in username):
                errors["username"] = "نام کاربری حداکثر ۱۲۸ نویسه و بدون کاراکتر کنترلی است."
            else:
                updates["username"] = username

    if data.get("clear_password") is True:
        updates["password"] = None
    elif "password" in data:
        raw_password = data.get("password")
        if raw_password is None:
            updates["password"] = None
        elif not isinstance(raw_password, str):
            errors["password"] = "رمز عبور نامعتبر است."
        elif raw_password != "":
            if len(raw_password) > 256 or "\x00" in raw_password:
                errors["password"] = "رمز عبور حداکثر ۲۵۶ نویسه است."
            else:
                updates["password"] = raw_password
        # رشته خالی یعنی «بدون تغییر» تا رمز ذخیره‌شده پاک نشود

    if data.get("clear_api_key") is True:
        updates["api_key"] = None
    elif "api_key" in data:
        raw_key = data.get("api_key")
        if raw_key is None:
            updates["api_key"] = None
        elif not isinstance(raw_key, str):
            errors["api_key"] = "کلید API نامعتبر است."
        elif raw_key.strip() != "":
            api_key = raw_key.strip()
            if not PANEL_API_KEY_RE.match(api_key):
                errors["api_key"] = "کلید API باید با pg_key_ شروع شود و فقط شامل حروف، عدد، _ یا - باشد."
            else:
                updates["api_key"] = api_key

    if "auth_mode" in data:
        raw_mode = data.get("auth_mode")
        if raw_mode is None or raw_mode == "":
            updates["auth_mode"] = None
        elif raw_mode not in VALID_PANEL_AUTH_MODES:
            errors["auth_mode"] = "روش احراز هویت باید auto، api_key یا password باشد."
        else:
            updates["auth_mode"] = raw_mode

    if "group_ids" in data:
        raw_groups = data.get("group_ids")
        if raw_groups is None:
            updates["group_ids"] = None
        else:
            try:
                groups = _parse_panel_group_ids(raw_groups)
            except ValueError:
                errors["group_ids"] = "شناسه گروه‌ها نامعتبر است."
            else:
                # لیست خالی یعنی override صریح با «بدون گروه» (تشخیص خودکار/تک‌گروهی)
                updates["group_ids"] = ",".join(str(g) for g in groups) if groups else ""

    if errors:
        raise ApiError("تنظیمات پنل نامعتبر است.", 400, errors)
    if updates:
        await db.save_panel_settings(updates)
        pasarguard.reset_token_cache()
        logger.info("تنظیمات پنل PasarGuard از پنل وب به‌روزرسانی شد: %s", ", ".join(sorted(updates.keys())))
    return web.json_response({"ok": True, "settings": await provisioning.get_settings_public()})


async def api_panel_test(request: web.Request) -> web.Response:
    result = await provisioning.test_panel_connection()
    return web.json_response(result)


async def api_panel_groups(request: web.Request) -> web.Response:
    try:
        client = await provisioning.get_client()
        groups = await client.list_groups()
    except PasarGuardError as exc:
        raise ApiError(exc.message, 502)
    configured = (await pasarguard.get_panel_config()).group_ids
    return web.json_response({"groups": groups, "configured_group_ids": configured})


# ===================== تایید/تلاش مجدد سفارش (ساخت خودکار کانفیگ) =====================

async def _close_admin_order_messages(bot, tx_id: int, username: str | None, result: dict) -> None:
    # Failed attempts already sent a fresh Retry/Refund keyboard. Only clear it on success.
    try:
        text = await menu_service.text(
            "admin_order_approved_text", tx_id=str(tx_id),
            admin=html.escape(username or "پنل وب"), result="✅ " + html.escape(result.get("message") or ""),
        )
        await provisioning.edit_admin_order_messages(bot, tx_id, text, reply_markup=None)
    except Exception:
        logger.exception("خطا در ویرایش پیام سفارش #%s", tx_id)


async def api_order_approve(request: web.Request) -> web.Response:
    tx_id = _int_param(request, "id")
    bot = request.app.get("bot")
    admin_user = request.get("admin_user") or {}
    admin_username = admin_user.get("username") if isinstance(admin_user, dict) else None
    try:
        result = await provisioning.approve_purchase(
            bot, tx_id, auto=False, actor_username=admin_username,
        )
    except provisioning.ProvisioningError as exc:
        raise ApiError(str(exc), 409)
    tx = await db.get_transaction(tx_id)
    if result.get('ok'):
        await _close_admin_order_messages(bot, tx_id, admin_username, result)
    logger.info("سفارش %s از پنل وب تایید شد: %s", tx_id, result.get("status"))
    return web.json_response({
        "ok": bool(result.get("ok")),
        "message": result.get("message"),
        "result": result,
        "transaction": tx,
    })


async def api_order_retry(request: web.Request) -> web.Response:
    tx_id = _int_param(request, "id")
    bot = request.app.get("bot")
    admin_user = request.get("admin_user") or {}
    admin_username = admin_user.get("username") if isinstance(admin_user, dict) else None
    try:
        result = await provisioning.retry_purchase(bot, tx_id)
    except provisioning.ProvisioningError as exc:
        raise ApiError(str(exc), 409)
    tx = await db.get_transaction(tx_id)
    if result.get('ok'):
        await _close_admin_order_messages(bot, tx_id, admin_username, result)
    logger.info("تلاش مجدد سفارش %s از پنل وب: %s", tx_id, result.get("status"))
    return web.json_response({
        "ok": bool(result.get("ok")),
        "message": result.get("message"),
        "result": result,
        "transaction": tx,
    })


async def api_charge_approve(request: web.Request) -> web.Response:
    """تایید فیش شارژ از پنل وب (مبلغ توسط ادمین وارد می‌شود) + پیام قابل ویرایش به کاربر."""
    tx_id = _int_param(request, "id")
    data = await read_json(request)
    raw_amount = data.get("amount")
    errors: dict[str, str] = {}
    amount = None
    if isinstance(raw_amount, bool) or raw_amount is None:
        errors["amount"] = "مبلغ نامعتبر است."
    else:
        try:
            if isinstance(raw_amount, float) and not raw_amount.is_integer():
                raise ValueError
            amount = int(str(raw_amount).strip())
        except (TypeError, ValueError):
            errors["amount"] = "مبلغ نامعتبر است."
        else:
            if amount <= 0 or amount > 10**12:
                errors["amount"] = "مبلغ باید بزرگ‌تر از صفر و معتبر باشد."
    if errors:
        raise ApiError("ورودی نامعتبر است.", 400, errors)

    bot = request.app.get("bot")
    try:
        new_balance = await services.approve_charge(bot, tx_id, amount)
    except services.ServiceError as exc:
        raise ApiError(str(exc), 409)
    tx = await db.get_transaction(tx_id)
    logger.info("شارژ تراکنش %s از پنل وب تایید شد (مبلغ=%s)", tx_id, amount)
    return web.json_response({
        "ok": True,
        "message": f"✅ شارژ {format_toman(amount)} تایید شد و پیام تایید برای کاربر ارسال شد.",
        "new_balance": new_balance,
        "new_balance_text": format_toman(new_balance),
        "transaction": tx,
    })


async def api_charge_reject(request: web.Request) -> web.Response:
    """رد فیش شارژ از پنل وب با دلیل اختیاری + اطلاع به کاربر."""
    tx_id = _int_param(request, "id")
    data = await read_json(request) if (request.content_type or "").lower() == "application/json" else {}
    reason_raw = data.get("reason")
    reason = str(reason_raw).strip()[:300] if isinstance(reason_raw, str) and reason_raw.strip() else None
    bot = request.app.get("bot")
    try:
        await services.reject_charge(bot, tx_id, reason=reason)
    except services.ServiceError as exc:
        raise ApiError(str(exc), 409)
    tx = await db.get_transaction(tx_id)
    logger.info("فیش شارژ %s از پنل وب رد شد (با دلیل=%s)", tx_id, bool(reason))
    return web.json_response({
        "ok": True,
        "message": "❌ فیش رد شد و به کاربر اطلاع داده شد.",
        "transaction": tx,
    })


async def api_charge_receipt(request: web.Request) -> web.Response:
    """دریافت تصویر فیش واریزی برای نمایش در پنل مدیریت."""
    tx_id = _int_param(request, "id")
    tx = await db.get_transaction(tx_id)
    if not tx or not tx.get("receipt_photo_id"):
        raise ApiError("فیشی برای این تراکنش ثبت نشده است.", 404)
    bot = request.app.get("bot")
    if bot is None or not hasattr(bot, "get_file"):
        raise ApiError("ربات تلگرام در دسترس نیست.", 503)
    try:
        tg_file = await bot.get_file(tx["receipt_photo_id"])
        buf = await bot.download_file(tg_file.file_path)
        body = buf.getvalue() if hasattr(buf, "getvalue") else bytes(buf)
    except Exception as exc:
        logger.warning("دریافت فیش تراکنش %s ناموفق بود: %s", tx_id, type(exc).__name__)
        raise ApiError("دریافت فیش از تلگرام ناموفق بود.", 502)
    return web.Response(body=body, content_type="image/jpeg")


async def api_order_refund(request: web.Request) -> web.Response:
    """«عدم ارسال و بازگشت وجه به کیف پول» برای سفارش تحویل‌نشده (با تایید صریح ادمین)."""
    tx_id = _int_param(request, "id")
    data = await read_json(request) if (request.content_type or "").lower() == "application/json" else {}
    reason_raw = data.get("reason")
    reason = str(reason_raw).strip()[:300] if isinstance(reason_raw, str) and reason_raw.strip() else None
    admin_user = request.get("admin_user") or {}
    admin_username = admin_user.get("username") if isinstance(admin_user, dict) else None
    bot = request.app.get("bot")
    try:
        result = await services.refund_order_to_wallet(
            bot, tx_id, admin_username=admin_username, reason=reason,
        )
    except services.RefundError as exc:
        code = exc.code or ""
        if code in ("not_found",):
            raise ApiError(str(exc), 404)
        if code in ("already_delivered", "already_refunded", "in_progress", "reconciliation_required"):
            raise ApiError(str(exc), 409)
        if code == "panel_cleanup_failed":
            raise ApiError(str(exc), 502)
        raise ApiError(str(exc), 400)
    credited = int(result.get("credited") or 0)
    released = int(result.get('released_amount') or 0)
    if released:
        message = (
            f"✅ رزرو مبلغ {format_toman(released)} آزاد شد و به "
            "موجودی قابل‌استفاده کیف پول کاربر برگشت؛ سفارش لغو شد."
        )
    elif credited:
        message = f"✅ مبلغ {format_toman(credited)} به کیف پول کاربر بازگردانده شد و سفارش لغو شد."
    else:
        message = "✅ سفارش لغو شد؛ مبلغی از کیف پول کسر نشده بود."
    if not result.get("customer_notified"):
        message += " ارسال پیام به کاربر ناموفق بود."
    logger.info("سفارش %s توسط پنل بازگشت وجه/لغو شد: %s", tx_id, result.get("action"))
    tx = await db.get_transaction(tx_id)
    return web.json_response({
        "ok": True,
        "message": message,
        "result": {k: v for k, v in result.items() if k != "admin_text"},
        "transaction": tx,
    })


# ===================== کدهای تخفیف (CRUD + آمار) =====================

DISCOUNT_CODE_RE = re.compile(r"^[A-Z0-9_-]{2,32}$")
DISCOUNT_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def _format_ts_local(ts: int | None) -> str | None:
    if not ts:
        return None
    try:
        return datetime.fromtimestamp(int(ts)).strftime("%Y-%m-%dT%H:%M")
    except (OverflowError, OSError, ValueError):
        return None


def _parse_expires_at(value) -> int | None:
    if value in (None, ""):
        return None
    if isinstance(value, bool):
        raise ValueError
    if isinstance(value, (int, float)):
        ts = int(value)
    else:
        text = str(value).strip()
        if not text:
            return None
        if text.isdigit():
            ts = int(text)
        else:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                ts = int(dt.timestamp())
            else:
                ts = int(dt.timestamp())
    if ts < 946684800 or ts > 4102444800:  # 2000-01-01 .. 2100-01-01
        raise ValueError
    return ts


def _serialize_discount(row: dict) -> dict:
    now = int(time.time())
    return {
        "id": row.get("id"),
        "code": row.get("code"),
        "percent": int(row.get("percent") or 0),
        "max_uses": row.get("max_uses"),
        "per_user_limit": int(row.get("per_user_limit") or 1),
        "expires_at": row.get("expires_at"),
        "expires_at_local": _format_ts_local(row.get("expires_at")),
        "allowed_plans": row.get("allowed_plans") or [],
        "is_active": bool(row.get("is_active")),
        "is_expired": bool(row.get("expires_at") and int(row["expires_at"]) <= now),
        "used_count": int(row.get("used_count") or 0),
        "reserved_count": int(row.get("reserved_count") or 0),
        "released_count": int(row.get("released_count") or 0),
        "remaining_uses": row.get("remaining_uses"),
        "total_discount": int(row.get("total_discount") or 0),
        "total_discount_text": format_toman(int(row.get("total_discount") or 0)),
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
    }


async def _generate_discount_code() -> str:
    for _attempt in range(30):
        candidate = "".join(secrets.choice(DISCOUNT_ALPHABET) for _ in range(8))
        if not await db.get_discount_code_by_norm(candidate):
            return candidate
    raise ApiError("ساخت کد یکتا ناموفق بود؛ دوباره تلاش کنید.", 500)


async def _validate_discount_payload(data: dict, existing: dict | None = None) -> dict:
    """اعتبارسنجی کامل کد تخفیف؛ در ویرایش، فیلدهای ارسال‌نشده از رکورد قبلی می‌آیند."""
    errors: dict[str, str] = {}
    is_create = existing is None
    base = existing or {}

    # code
    if "code" in data or is_create:
        raw_code = data.get("code")
        if raw_code in (None, "") and is_create:
            code_display = await _generate_discount_code()
            code_norm = code_display
        else:
            if not isinstance(raw_code, str):
                errors["code"] = "کد تخفیف نامعتبر است."
                code_display, code_norm = "", ""
            else:
                code_display = raw_code.strip()
                code_norm = discounts.normalize_code(code_display)
                if not DISCOUNT_CODE_RE.match(code_norm):
                    errors["code"] = "کد تخفیف باید ۲ تا ۳۲ نویسه شامل حروف انگلیسی، عدد، _ یا - باشد."
    else:
        code_display = base.get("code", "")
        code_norm = discounts.normalize_code(code_display)

    # percent
    if "percent" in data or is_create:
        percent = _parse_int_strict(data.get("percent"), "percent", 1, 100, errors)
    else:
        percent = int(base.get("percent") or 0)

    # max_uses
    if "max_uses" in data or is_create:
        raw_max = data.get("max_uses")
        if raw_max in (None, ""):
            max_uses = None
        else:
            max_uses = _parse_int_strict(raw_max, "max_uses", 1, 10_000_000, errors)
    else:
        max_uses = base.get("max_uses")

    # per_user_limit
    if "per_user_limit" in data or is_create:
        raw_per_user = data.get("per_user_limit")
        if raw_per_user in (None, "") and is_create:
            per_user_limit = 1
        elif raw_per_user in (None, ""):
            per_user_limit = 1
        else:
            per_user_limit = _parse_int_strict(raw_per_user, "per_user_limit", 1, 1000, errors)
    else:
        per_user_limit = int(base.get("per_user_limit") or 1)

    # expires_at
    if "expires_at" in data or is_create:
        try:
            expires_at = _parse_expires_at(data.get("expires_at"))
        except (ValueError, TypeError, OverflowError):
            errors["expires_at"] = "تاریخ انقضا نامعتبر است."
            expires_at = None
    else:
        expires_at = base.get("expires_at")

    # allowed_plans
    if "allowed_plans" in data or is_create:
        raw_plans = data.get("allowed_plans")
        if raw_plans in (None, ""):
            raw_list = []
        elif isinstance(raw_plans, str):
            raw_list = [x.strip() for x in raw_plans.split(",") if x.strip()]
        elif isinstance(raw_plans, (list, tuple)):
            raw_list = [str(x).strip() for x in raw_plans if str(x).strip()]
        else:
            errors["allowed_plans"] = "لیست پلن‌های مجاز نامعتبر است."
            raw_list = []
        allowed_plans: list[str] = []
        for key in raw_list:
            if key in allowed_plans:
                continue
            if not PLAN_KEY_RE.match(key):
                errors["allowed_plans"] = "کلید پلن در محدودیت کد تخفیف نامعتبر است."
                break
            if key != custom_volume.CUSTOM_PLAN_KEY and not await db.get_plan(key):
                errors["allowed_plans"] = f"پلن «{key}» یافت نشد."
                break
            allowed_plans.append(key)
    else:
        allowed_plans = list(base.get("allowed_plans") or [])

    # is_active
    if "is_active" in data or is_create:
        is_active = bool(_as_bool(data.get("is_active", True), True))
    else:
        is_active = bool(base.get("is_active", True))

    if errors:
        raise ApiError("اطلاعات کد تخفیف نامعتبر است.", 400, errors)

    if "code" not in errors:
        duplicate = await db.get_discount_code_by_norm(code_norm)
        if duplicate and (is_create or int(duplicate["id"]) != int(base.get("id") or 0)):
            raise ApiError("کدی با این مقدار از قبل وجود دارد.", 409,
                           {"code": "کد تخفیف تکراری است (بدون حساسیت به بزرگی/کوچکی حروف)."})

    return {
        "code": code_display,
        "code_norm": code_norm,
        "percent": percent,
        "max_uses": max_uses,
        "per_user_limit": per_user_limit,
        "expires_at": expires_at,
        "allowed_plans": allowed_plans,
        "is_active": is_active,
    }


async def api_discounts_list(request: web.Request) -> web.Response:
    rows = await db.list_discount_codes_with_stats()
    return web.json_response({
        "discounts": [_serialize_discount(r) for r in rows]
    })


async def api_discount_create(request: web.Request) -> web.Response:
    data = await read_json(request)
    cleaned = await _validate_discount_payload(data)
    try:
        code_id = await db.create_discount_code(
            code=cleaned["code"], code_norm=cleaned["code_norm"],
            percent=cleaned["percent"], max_uses=cleaned["max_uses"],
            per_user_limit=cleaned["per_user_limit"], expires_at=cleaned["expires_at"],
            allowed_plans=cleaned["allowed_plans"], is_active=cleaned["is_active"],
        )
    except Exception as exc:
        if "unique" in str(exc).lower():
            raise ApiError("کدی با این مقدار از قبل وجود دارد.", 409, {"code": "کد تخفیف تکراری است."})
        raise
    logger.info("کد تخفیف ساخته شد: %s (id=%s)", cleaned["code_norm"], code_id)
    row = await db.get_discount_code(code_id)
    return web.json_response({"ok": True, "discount": _serialize_discount(row or {})}, status=201)


async def api_discount_update(request: web.Request) -> web.Response:
    code_id = _int_param(request, "id")
    existing = await db.get_discount_code(code_id)
    if not existing:
        raise ApiError("کد تخفیف یافت نشد.", 404)
    data = await read_json(request)
    cleaned = await _validate_discount_payload(data, existing=existing)
    try:
        await db.update_discount_code(code_id, cleaned)
    except Exception as exc:
        if "unique" in str(exc).lower():
            raise ApiError("کدی با این مقدار از قبل وجود دارد.", 409, {"code": "کد تخفیف تکراری است."})
        raise
    logger.info("کد تخفیف ویرایش شد: id=%s", code_id)
    row = await db.get_discount_code(code_id)
    return web.json_response({"ok": True, "discount": _serialize_discount(row or {})})


async def api_discount_delete(request: web.Request) -> web.Response:
    code_id = _int_param(request, "id")
    existing = await db.get_discount_code(code_id)
    if not existing:
        raise ApiError("کد تخفیف یافت نشد.", 404)
    await db.delete_discount_code(code_id)
    logger.info("کد تخفیف حذف شد: id=%s", code_id)
    return web.json_response({"ok": True})


async def api_discount_usages(request: web.Request) -> web.Response:
    code_id = _int_param(request, "id")
    existing = await db.get_discount_code(code_id)
    if not existing:
        raise ApiError("کد تخفیف یافت نشد.", 404)
    rows = await db.list_discount_redemptions(code_id, limit=500)
    usages = []
    for r in rows:
        usages.append({
            "id": r["id"],
            "user_id": r["user_id"],
            "username": r.get("username"),
            "first_name": r.get("first_name"),
            "transaction_id": r.get("transaction_id"),
            "plan_key": r.get("plan_key"),
            "status": r.get("status"),
            "original_amount": r.get("original_amount"),
            "discount_amount": r.get("discount_amount"),
            "final_amount": r.get("final_amount"),
            "discount_amount_text": format_toman(int(r.get("discount_amount") or 0)),
            "final_amount_text": format_toman(int(r.get("final_amount") or 0)),
            "created_at": r.get("created_at"),
            "used_at": r.get("used_at"),
        })
    # آمار کامل با شمارش‌ها
    all_rows = await db.list_discount_codes_with_stats()
    stat_row = next((x for x in all_rows if int(x["id"]) == code_id), existing)
    stat_row = dict(stat_row)
    stat_row.setdefault("used_count", sum(1 for r in rows if r.get("status") == "used"))
    stat_row.setdefault("reserved_count", sum(1 for r in rows if r.get("status") == "reserved"))
    stat_row.setdefault("total_discount", sum(int(r.get("discount_amount") or 0)
                                              for r in rows if r.get("status") == "used"))
    if stat_row.get("remaining_uses") is None and stat_row.get("max_uses") is not None:
        stat_row["remaining_uses"] = max(
            0, int(stat_row["max_uses"]) - int(stat_row.get("used_count") or 0)
            - int(stat_row.get("reserved_count") or 0)
        )
    return web.json_response({
        "discount": _serialize_discount(stat_row),
        "usages": usages,
    })


# ===================== پیام همگانی (Broadcast) =====================

def _request_bot(request: web.Request):
    bot = request.app.get("bot")
    if bot is None:
        raise ApiError("ربات در دسترس نیست.", 503)
    return bot


def _request_admin_username(request: web.Request) -> str | None:
    session = request.get("admin_session") or {}
    return session.get("username")


async def api_broadcasts_list(request: web.Request) -> web.Response:
    rows = await db.list_broadcasts(limit=100)
    items = []
    for row in rows:
        item = dict(row)
        text = str(item.get("text") or "")
        item["text_preview"] = text[:160] + ("…" if len(text) > 160 else "")
        item["processed_count"] = (
            int(item.get("sent_count") or 0) + int(item.get("failed_count") or 0)
            + int(item.get("blocked_count") or 0)
        )
        items.append(item)
    return web.json_response({"broadcasts": items})


async def api_broadcast_preview(request: web.Request) -> web.Response:
    data = await read_json(request)
    normalized, errors = broadcast.validate_broadcast_payload(data)
    if errors:
        raise ApiError("اطلاعات پیام همگانی نامعتبر است.", 400, errors)
    count = await broadcast.count_recipients(normalized["audience"])
    return web.json_response({
        "ok": True,
        "count": count,
        "payload": normalized,
    })


async def api_broadcast_create(request: web.Request) -> web.Response:
    bot = _request_bot(request)
    data = await read_json(request)
    normalized, errors = broadcast.validate_broadcast_payload(data)
    if errors:
        raise ApiError("اطلاعات پیام همگانی نامعتبر است.", 400, errors)
    admin_ids = list(getattr(config, "ADMIN_IDS", []) or [])
    admin_id = int(admin_ids[0]) if admin_ids else None
    try:
        broadcast_id, count, payload = await broadcast.create_and_enqueue(
            bot, admin_id=admin_id,
            admin_username=_request_admin_username(request),
            data=normalized,
        )
    except ValueError as exc:
        raise ApiError(str(exc), 400)
    except RuntimeError as exc:
        raise ApiError(str(exc), 503)
    logger.info(
        "پیام همگانی #%s از پنل وب برای %s گیرنده در صف قرار گرفت (audience=%s)",
        broadcast_id, count, payload["audience"],
    )
    row = await db.get_broadcast(broadcast_id)
    return web.json_response({
        "ok": True,
        "broadcast_id": broadcast_id,
        "target_count": count,
        "broadcast": row,
    }, status=201)


async def api_broadcast_detail(request: web.Request) -> web.Response:
    broadcast_id = _int_param(request, "id")
    row = await db.get_broadcast(broadcast_id)
    if not row:
        raise ApiError("پیام همگانی یافت نشد.", 404)
    item = dict(row)
    item["processed_count"] = (
        int(item.get("sent_count") or 0) + int(item.get("failed_count") or 0)
        + int(item.get("blocked_count") or 0)
    )
    return web.json_response({"broadcast": item})


async def api_broadcast_upload_photo(request: web.Request) -> web.Response:
    """آپلود تصویر پیام همگانی؛ با ارسال به ادمین، file_id تلگرام دریافت و برگردانده می‌شود."""
    bot = _request_bot(request)
    if request.content_length is not None and request.content_length > 6 * 1024 * 1024:
        raise ApiError("حجم تصویر بیش از حد مجاز است (حداکثر ۵ مگابایت).", 413)
    if (request.content_type or "").lower() != "multipart/form-data":
        raise ApiError("درخواست آپلود باید multipart/form-data باشد.", 415)
    admin_ids = list(getattr(config, "ADMIN_IDS", []) or [])
    if not admin_ids:
        raise ApiError("برای آپلود تصویر، ADMIN_IDS را در .env تنظیم کنید.", 400)

    allowed_types = {"image/jpeg", "image/png", "image/webp"}
    file_bytes: bytes | None = None
    filename = "broadcast.jpg"
    file_ctype = ""
    try:
        reader = await request.multipart()
        while True:
            part = await reader.next()
            if part is None:
                break
            if part.name != "photo":
                continue
            file_ctype = (part.headers.get("Content-Type") or "").lower()
            filename = Path(part.filename or "broadcast.jpg").name or "broadcast.jpg"
            chunks = []
            total = 0
            while True:
                chunk = await part.read_chunk(64 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > 5 * 1024 * 1024:
                    raise ApiError("حجم تصویر بیش از حد مجاز است (حداکثر ۵ مگابایت).", 413)
                chunks.append(chunk)
            file_bytes = b"".join(chunks)
            break
    except ApiError:
        raise
    except Exception:
        raise ApiError("خواندن فایل آپلودی ناموفق بود.", 400)

    if not file_bytes:
        raise ApiError("فایل تصویر ارسال نشد.", 400)
    if file_ctype not in allowed_types:
        raise ApiError("فرمت تصویر باید JPEG، PNG یا WEBP باشد.", 415)

    from aiogram.types import BufferedInputFile
    try:
        message = await bot.send_photo(
            chat_id=int(admin_ids[0]),
            photo=BufferedInputFile(file_bytes, filename=filename),
            caption="📷 تصویر پیام همگانی",
        )
    except Exception as exc:
        logger.warning("broadcast photo upload failed: %s", exc)
        raise ApiError("ارسال تصویر به تلگرام ناموفق بود.", 502)
    photo = getattr(message, "photo", None) if message is not None else None
    if not photo:
        raise ApiError("دریافت شناسه تصویر از تلگرام ناموفق بود.", 502)
    return web.json_response({"ok": True, "photo_file_id": photo[-1].file_id})


# ===================== صفحات استاتیک =====================

async def admin_index(request: web.Request) -> web.StreamResponse:
    index_file = STATIC_DIR / "index.html"
    if not index_file.is_file():
        raise web.HTTPServiceUnavailable(text="Admin panel UI files are missing.")
    return web.FileResponse(index_file, headers={"Cache-Control": "no-store"})


async def admin_redirect(request: web.Request) -> web.StreamResponse:
    raise web.HTTPFound("/admin/")


async def _on_startup(app: web.Application) -> None:
    try:
        await auth.sync_env_admin()
    except Exception:
        logger.exception("خطا در همگام‌سازی ادمین محیطی")


def register_admin_routes(app: web.Application) -> None:
    """ثبت همه مسیرهای پنل مدیریت روی اپلیکیشن اصلی aiohttp"""
    app[_CATALOG_LOCK] = asyncio.Lock()
    router = app.router

    router.add_get("/admin", admin_redirect)
    router.add_get("/admin/", admin_index)
    router.add_static("/admin/static/", STATIC_DIR, show_index=False)

    # Auth
    router.add_get("/admin/api/auth/status", api_auth_status)
    router.add_post("/admin/api/auth/login", api_login)
    router.add_post("/admin/api/auth/setup", api_setup)
    router.add_post("/admin/api/auth/logout", api_logout)
    router.add_post("/admin/api/auth/change-password", api_change_password)

    # Meta & overview
    router.add_get("/admin/api/meta", api_meta)
    router.add_get("/admin/api/overview", api_overview)

    # Menu CRUD
    router.add_get("/admin/api/menu", api_menu_list)
    router.add_post("/admin/api/menu", api_menu_create)
    router.add_post("/admin/api/menu/reorder", api_menu_reorder)
    router.add_put("/admin/api/menu/{id}", api_menu_update)
    router.add_delete("/admin/api/menu/{id}", api_menu_delete)
    router.add_post("/admin/api/menu/{id}/move", api_menu_move)

    # Texts
    router.add_get("/admin/api/texts", api_texts_list)
    router.add_put("/admin/api/texts/{key}", api_text_update)

    # Settings
    router.add_get("/admin/api/settings", api_settings_get)
    router.add_put("/admin/api/settings", api_settings_update)
    router.add_post("/admin/api/membership/test", api_membership_test)
    router.add_get("/admin/api/trials", api_trials_list)

    # Users
    router.add_get("/admin/api/users", api_users_list)
    router.add_get("/admin/api/users/{tg_id}", api_user_detail)
    router.add_post("/admin/api/users/{tg_id}/ban", api_user_ban)

    # Transactions / orders
    router.add_get("/admin/api/transactions", api_transactions_list)
    router.add_post("/admin/api/orders/{id}/approve", api_order_approve)
    router.add_post("/admin/api/orders/{id}/retry", api_order_retry)
    router.add_post("/admin/api/orders/{id}/refund", api_order_refund)
    router.add_post("/admin/api/orders/{id}/approve-charge", api_charge_approve)
    router.add_post("/admin/api/orders/{id}/reject-charge", api_charge_reject)
    router.add_get("/admin/api/orders/{id}/receipt", api_charge_receipt)
    router.add_get("/admin/api/wallet/ledger", api_wallet_ledger)
    router.add_get("/admin/api/wallet/refund-candidates", api_wallet_refund_candidates)

    # PasarGuard panel
    router.add_get("/admin/api/panel/settings", api_panel_settings_get)
    router.add_put("/admin/api/panel/settings", api_panel_settings_put)
    router.add_post("/admin/api/panel/test", api_panel_test)
    router.add_get("/admin/api/panel/groups", api_panel_groups)

    # Plans
    router.add_get("/admin/api/plans", api_plans_list)
    router.add_post("/admin/api/plans", api_plan_create)
    router.add_put("/admin/api/plans/{key}", api_plan_update)
    router.add_delete("/admin/api/plans/{key}", api_plan_delete)
    router.add_get("/admin/api/custom-volume", api_custom_volume_get)
    router.add_put("/admin/api/custom-volume", api_custom_volume_update)

    # Discount codes
    router.add_get("/admin/api/discounts", api_discounts_list)
    router.add_post("/admin/api/discounts", api_discount_create)
    router.add_put("/admin/api/discounts/{id}", api_discount_update)
    router.add_delete("/admin/api/discounts/{id}", api_discount_delete)
    router.add_get("/admin/api/discounts/{id}/usages", api_discount_usages)

    # Broadcasts
    router.add_get("/admin/api/broadcasts", api_broadcasts_list)
    router.add_post("/admin/api/broadcasts/preview", api_broadcast_preview)
    router.add_post("/admin/api/broadcasts/photo", api_broadcast_upload_photo)
    router.add_post("/admin/api/broadcasts", api_broadcast_create)
    router.add_get("/admin/api/broadcasts/{id}", api_broadcast_detail)

    app.on_startup.append(_on_startup)

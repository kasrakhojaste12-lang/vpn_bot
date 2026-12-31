# -*- coding: utf-8 -*-
"""
سرور Mini App (aiohttp) که کنار ربات در همان پروسس اجرا می‌شود.

- فایل‌های رابط کاربری از پوشه webapp/ سرو می‌شوند (index.html)
- همه درخواست‌های /api/ با initData امضاشدهٔ تلگرام احراز هویت می‌شوند
  (هیچ کاربری نمی‌تواند با تغییر user_id در درخواست، جای دیگری را بگیرد)
- منطق مالی از services.py استفاده می‌کند تا با ربات یکسان باشد
"""
import asyncio
import base64
import hashlib
import hmac
import json
import logging
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qsl, unquote

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiohttp import ClientError, ClientSession, ClientTimeout, web

import client_apps
import config
import custom_volume
import database as db
import discounts
import instant_delivery
import membership
import provisioning
import services
import trial
from pasarguard import PasarGuardError, PasarGuardNotFound
from service_notifications import _evaluate_service_state
from admin_panel.routes import admin_middleware, register_admin_routes
from config import (
    ADMIN_IDS, BOT_TOKEN,
    REFERRAL_BONUS_COUNT, REFERRAL_BONUS_DESCRIPTION,
    CARD_NUMBER, CARD_HOLDER_NAME, SUPPORT_USERNAME, CHANNEL_LINK, TUTORIAL_LINK,
    format_toman,
)

STATIC_DIR = Path(__file__).parent / "webapp"
MAX_INIT_DATA_AGE = 24 * 3600          # initData بیشتر از ۲۴ ساعت معتبر نیست
MAX_RECEIPT_BYTES = 8 * 1024 * 1024    # حداکثر حجم فیش
# سفارش‌های پرداخت‌شده‌ای که هنوز تحویل نشده‌اند
TEHRAN = timezone(timedelta(hours=3, minutes=30))
MAX_SERVICE_NAME = 30
PHOTO_ORIGIN = "https://t.me/"
PREPARING = ("awaiting_delivery", "approved", "failed", "delivering", "delivery_uncertain")


# ===================== احراز هویت تلگرام =====================

def validate_init_data(init_data: str) -> dict | None:
    """
    بررسی امضای initData طبق مستندات تلگرام:
    secret = HMAC_SHA256("WebAppData", bot_token)
    hash   = HMAC_SHA256(secret, data_check_string)
    برمی‌گرداند dict کاربر تلگرام یا None در صورت نامعتبر بودن.
    """
    if not init_data:
        return None
    pairs = dict(parse_qsl(init_data, keep_blank_values=True))
    received_hash = pairs.pop("hash", None)
    if not received_hash:
        return None

    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret_key = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
    expected = hmac.new(secret_key, data_check_string.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, received_hash):
        return None

    try:
        auth_date = int(pairs.get("auth_date", "0"))
        user = json.loads(pairs.get("user", ""))
    except (ValueError, json.JSONDecodeError):
        return None
    if time.time() - auth_date > MAX_INIT_DATA_AGE:
        return None
    if "id" not in user:
        return None
    return user


@web.middleware
async def auth_middleware(request: web.Request, handler):
    if not request.path.startswith("/api/"):
        return await handler(request)

    user = validate_init_data(request.headers.get("X-Telegram-Init-Data", ""))
    if not user:
        return web.json_response({"error": "unauthorized"}, status=401)

    tg_id = int(user["id"])
    is_admin = tg_id in ADMIN_IDS
    request["tg_id"] = tg_id
    request["tg_user"] = user
    request["is_admin"] = is_admin

    # کاربر باید قبلاً /start زده باشد (تا لینک دعوت ثبت شود)
    db_user = await db.get_user(tg_id)
    if db_user is None:
        return web.json_response({"error": "not_registered"}, status=403)
    latest_username = user.get("username") or None
    if (db_user.get("username") or None) != latest_username:
        await db.update_user_profile(tg_id, username=latest_username)
        db_user["username"] = latest_username
    if db_user["is_banned"] and not is_admin:
        return web.json_response({"error": "banned"}, status=403)

    # عضویت اجباری کانال: کاربر غیرعضو (غیرادمین) به APIهای فروشگاه دسترسی ندارد
    if not is_admin:
        try:
            result = await membership.is_allowed(request.app.get("bot"), tg_id)
        except Exception:
            result = None  # خطای غیرمنتظره: طبق سیاست پیش‌فرض اجازه عبور
        if result is not None and not result.allowed:
            message = await membership.blocked_text(user.get("first_name", ""))
            return web.json_response(
                {"error": "membership_required", "message": message}, status=403
            )

    return await handler(request)


def require_admin(request: web.Request):
    if not request["is_admin"]:
        raise web.HTTPForbidden(text=json.dumps({"error": "forbidden"}), content_type="application/json")


def service_error(e: services.ServiceError, status: int = 400) -> web.Response:
    return web.json_response({"error": str(e)}, status=status)


async def read_json(request: web.Request) -> dict:
    try:
        body = await request.json()
    except json.JSONDecodeError:
        raise web.HTTPBadRequest(text=json.dumps({"error": "invalid_json"}), content_type="application/json")
    return body if isinstance(body, dict) else {}


# ===================== صفحه اصلی =====================

async def index(request: web.Request):
    # no-cache: نسخهٔ تازه بلافاصله دیده شود، نه نسخه‌ای که گوشی نگه داشته است
    return web.FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})


# ===================== API کاربر =====================

async def api_me(request: web.Request):
    tg_id = request["tg_id"]
    user = await db.get_user(tg_id)
    wallet = await db.get_wallet_summary(tg_id)
    return web.json_response({
        "id": tg_id,
        "first_name": request["tg_user"].get("first_name", ""),
        "balance": wallet["available"],
        "balance_text": format_toman(wallet["available"]),
        "held": wallet["held"],
        "held_text": format_toman(wallet["held"]),
        "total_balance": wallet["balance"],
        "invite_count": user["invite_count"],
        "referral_target": REFERRAL_BONUS_COUNT,
        "referral_reward": REFERRAL_BONUS_DESCRIPTION,
        "is_admin": request["is_admin"],
    })


async def api_account(request: web.Request):
    uid, tg_user = request["tg_id"], request["tg_user"]
    user = await db.get_user(uid)
    orders, spent = await db.get_purchase_totals(uid)
    return web.json_response({
        "id": uid,
        "name": f"{tg_user.get('first_name', '')} {tg_user.get('last_name', '')}".strip(),
        "username": tg_user.get("username", ""),
        "joined": user["created_at"][:16],
        "orders": orders,
        "spent": spent,
        "invite_count": user["invite_count"],
        "referral_target": REFERRAL_BONUS_COUNT,
    })


async def api_avatar(request: web.Request):
    """عکس پروفایل. حریم خصوصی کاربر شاید آن را از ربات پنهان کند؛ آن وقت از آدرسی خوانده می‌شود
    که تلگرام به خود مینی‌اپ می‌دهد. سرور آن را می‌گیرد، چون t.me بدون VPN باز نمی‌شود."""
    bot: Bot = request.app["bot"]
    headers = {"Cache-Control": "private, max-age=3600"}
    try:
        photo = (await bot.get_chat(request["tg_id"])).photo
        if photo:
            data = await bot.download_file((await bot.get_file(photo.big_file_id)).file_path)
            return web.Response(body=data.getvalue(), content_type="image/jpeg", headers=headers)
    except TelegramAPIError as error:
        logging.warning("Profile photo was not read through the bot: %s", type(error).__name__)
    url = str(request["tg_user"].get("photo_url") or "")
    if url.startswith(PHOTO_ORIGIN):
        try:
            async with ClientSession(timeout=ClientTimeout(total=10)) as session, session.get(url) as response:
                if response.status == 200 and response.content_type.startswith("image/"):
                    return web.Response(body=await response.read(), content_type=response.content_type, headers=headers)
        except (ClientError, asyncio.TimeoutError):
            pass
    logging.info("No profile photo to show (Telegram sent an address: %s)", bool(url))
    return web.json_response({"error": "not_found"}, status=404)


async def api_plans(request: web.Request):
    plans = await db.get_all_plans()
    items = [
        {"key": k, **v, "price_text": format_toman(v["price"])}
        for k, v in plans.items()
    ]
    custom = await custom_volume.get_settings()
    return web.json_response({"plans": items, "custom": custom if custom["enabled"] else None})


async def api_services(request: web.Request):
    uid = request["tg_id"]
    catalog = await db.get_all_plans()
    custom_settings = await custom_volume.get_settings()
    custom_enabled = bool(custom_settings.get("enabled"))

    def is_renewable(plan_key) -> bool:
        if plan_key in catalog:
            return True
        return plan_key == custom_volume.CUSTOM_PLAN_KEY and custom_enabled

    items = []
    seen = set()
    for row in await db.list_provisioned_services(uid):
        username = row["panel_username"]
        if row["tx_status"] != "provisioned" or username in seen:
            continue
        seen.add(username)
        items.append({
            "id": row["transaction_id"], "kind": "paid", "username": username,
            "title": row["plan_title"] or row["plan_key"], "expires": row["expire_at"],
            "renewable": is_renewable(row["plan_key"]), "url": row["subscription_url"] or "",
        })
    trial_row = await db.get_trial(uid)
    if trial_row and trial_row["status"] == "active" and trial_row["delivered"]:
        items.append({
            "id": None, "kind": "trial", "username": trial_row["panel_username"],
            "title": "🎁 تست رایگان", "expires": trial_row["expire_at"], "renewable": False,
            "url": trial_row["subscription_url"] or "",
        })
    names = await db.get_service_names([item["username"] for item in items])
    client = None
    if items:
        try:
            client = await provisioning.get_client()
        except PasarGuardError:
            pass
    now = int(time.time())
    for item in items:
        item["name"] = names.get(item["username"], "")
        status = "expired" if 0 < (item["expires"] or 0) <= now else "unknown"
        if client:
            try:
                account = await client.get_user(item["username"])
                snap = _evaluate_service_state(account, now)
                status = snap["status"]
                if status not in ("disabled", "on_hold"):
                    if snap["is_expired"]:
                        status = "expired"
                    elif snap["is_exhausted"]:
                        status = "limited"
                item.update(expires=snap["expire"], used=snap["used"], total=snap["total"],
                            online=provisioning.parse_panel_expire(account.get("online_at")))
                item["url"] = client._absolute_url(str(account.get("subscription_url") or "")) or item["url"]
            except PasarGuardNotFound:
                status = "deleted"
                item["url"] = ""
            except PasarGuardError:
                client = None  # avoid another timeout for every service during an outage
        item["status"] = status
        item["status_text"] = {"deleted": "حذف شده", "unknown": "وضعیت نامشخص"}.get(
            status, provisioning.panel_status_label(status))
        item["expiry_text"] = provisioning.format_expiry(item["expires"])
        if status in ("disabled", "deleted", "on_hold"):
            item["renewable"] = False
        # پنل فقط روی سرویس فعال یا منقضی حجم و زمان اضافه می‌کند (provisioning._extend_account)
        item["extendable"] = item["kind"] == "paid" and status in ("active", "expired")
    for tx in await db.get_user_purchases(uid):
        if tx["status"] == "delivered":
            plan = await db.get_order_plan(tx) or {}
            items.append({
                "id": tx["id"], "kind": "manual", "title": plan.get("title") or tx["plan_key"],
                "status": "delivered", "status_text": "تحویل دستی",
                "renewable": is_renewable(tx["plan_key"]),
            })
    offer = await trial.get_settings()
    if not offer["enabled"] or (trial_row and trial_row["delivered"]):
        offer = None
    return web.json_response({
        "services": items,
        "preparing": sum(tx["type"] == "purchase" and tx["status"] in PREPARING
                         for tx in await db.get_user_transactions(uid)),
        "trial": offer and {"bytes": offer["data_limit_bytes"], "hours": offer["duration_hours"]},
    })


async def _paid_usernames(uid: int) -> set[str]:
    return {row["panel_username"] for row in await db.list_provisioned_services(uid)}


async def _own_service(request: web.Request) -> tuple[str, dict]:
    """نام سرویس در پنل، فقط اگر مال همین کاربر باشد"""
    body = await read_json(request)
    username = body.get("username")
    owned = await _paid_usernames(request["tg_id"])
    trial_row = await db.get_trial(request["tg_id"])
    if trial_row and trial_row["status"] == "active" and trial_row["delivered"]:
        owned.add(trial_row["panel_username"])
    if not isinstance(username, str) or username not in owned:
        raise web.HTTPNotFound(text=json.dumps({"error": "service_not_found"}), content_type="application/json")
    return username, body


def _panel_error():
    return web.json_response({"error": "panel_unavailable"}, status=502)


async def api_service_name(request: web.Request):
    username, body = await _own_service(request)
    name = " ".join(str(body.get("name") or "").split())
    if len(name) > MAX_SERVICE_NAME:
        return web.json_response({"error": "name_too_long"}, status=400)
    await db.set_service_name(username, name)
    return web.json_response({"ok": True})


async def api_service_usage(request: web.Request):
    username, _ = await _own_service(request)
    now = datetime.now(TEHRAN)
    start = (now - timedelta(days=6)).replace(hour=0, minute=0, second=0, microsecond=0)
    try:
        used = await (await provisioning.get_client()).get_daily_usage(username, start, now)
    except PasarGuardError:
        return _panel_error()
    days = [(start + timedelta(days=i)).date().isoformat() for i in range(7)]
    return web.json_response({"days": [{"date": day, "bytes": used.get(day, 0)} for day in days]})


def _config_name(link: str) -> str:
    if link.startswith("vmess://"):
        try:
            return str(json.loads(base64.b64decode(link[8:] + "=" * (-len(link[8:]) % 4)))["ps"])
        except (ValueError, KeyError, TypeError):
            return ""
    return unquote(link.partition("#")[2])


async def api_service_configs(request: web.Request):
    username, _ = await _own_service(request)
    try:
        links = (await (await provisioning.get_client()).get_subscription_links(username))["config_links"]
    except PasarGuardError:
        return _panel_error()
    return web.json_response({"configs": [{"name": _config_name(link), "link": link} for link in links]})


async def api_service_new_link(request: web.Request):
    """وقتی لینک دست کس دیگری افتاده است: لینک تازه می‌سازد و لینک قبلی از کار می‌افتد."""
    username, _ = await _own_service(request)
    async with provisioning.user_lock(request["tg_id"]):  # هم‌زمان با تمدید همین سرویس نباشد
        try:
            client = await provisioning.get_client()
            account = await client.revoke_subscription(username)
        except PasarGuardError:
            return _panel_error()
        await db.replace_subscription_url(
            username, client._absolute_url(str(account.get("subscription_url") or "")))
    return web.json_response({"ok": True})


async def api_trial(request: web.Request):
    result = await trial.request_trial(
        request.app["bot"], request["tg_id"], request["tg_user"].get("first_name", ""))
    if result["status"] != "success":
        return web.json_response({"error": "trial_" + result["status"]}, status=409)
    return web.json_response({"ok": True})


async def api_transactions(request: web.Request):
    txs = await db.get_user_transactions(request["tg_id"])
    items = []
    for t in txs:
        plan = await db.get_order_plan(t) if t.get("plan_key") else None
        items.append({
            "id": t["id"],
            "type": t["type"],
            "status": t["status"],
            "amount_text": format_toman(t["amount"]) if t["type"] == "purchase" or t["amount"] else "—",
            "title": plan.get("title", "") if plan else "",
            "discount_text": format_toman(t["discount_amount"]) if t["discount_amount"] else "",
            "created_at": t["created_at"][:16],
        })
    return web.json_response({"transactions": items})


def _web_purchase_payload(tx: dict, *, duplicate: bool = False) -> dict:
    tx_id = int(tx["id"])
    amount = int(tx.get("amount") or 0)
    return {
        "ok": True,
        "tx_id": tx_id,
        "idempotency_key": tx["idempotency_key"],
        "uid": tx["user_id"],
        "amount": amount,
        "amount_text": format_toman(amount),
        "status": tx.get("status"),
        "instant": str(tx.get("approval_mode") or "") == instant_delivery.APPROVAL_MODE,
        "duplicate": bool(duplicate),
    }


async def _checkout_plan(uid: int, body: dict, renew: bool) -> dict:
    key = body.get("plan_key")
    if renew:
        tx_id = body.get("tx_id")
        if type(tx_id) is not int or not 0 < tx_id < 2**63 or body.get("discount_code"):
            raise services.ServiceError("درخواست تمدید نامعتبر است.")
        tx = await db.get_transaction(tx_id)
        if (not tx or tx["type"] != "purchase" or tx["user_id"] != uid
                or tx["status"] not in ("provisioned", "delivered")):
            raise services.ServiceError("سرویس یافت نشد.")
        key = tx["plan_key"]
        if key == custom_volume.CUSTOM_PLAN_KEY:
            plan = await custom_volume.renewal_plan_for_tx(tx)
            if not plan:
                raise services.ServiceError("پلن یافت نشد.")
            return plan
    if key == custom_volume.CUSTOM_PLAN_KEY:
        settings = await custom_volume.get_settings()
        if not settings["enabled"]:
            raise services.ServiceError(await custom_volume.disabled_text())
        volume = body.get("volume_gb")
        plan = await custom_volume.plan_for_volume(volume, settings) if type(volume) is int else None
        if not plan:
            raise services.ServiceError(await custom_volume.out_of_range_text(settings))
        return plan
    plan = await db.get_plan(key) if isinstance(key, str) else None
    if not plan:
        raise services.ServiceError("پلن یافت نشد.")
    return plan


async def _discount_error(code: str):
    return web.json_response({"error": await discounts.error_message(code), "code": code}, status=400)


async def api_quote(request: web.Request):
    """Show exact terms before payment without reserving a discount slot."""
    body = await read_json(request)
    uid = request["tg_id"]
    try:
        plan = await _checkout_plan(uid, body, "tx_id" in body)
    except services.ServiceError as exc:
        return service_error(exc)
    amount = plan["price"]
    code = discounts.normalize_code(str(body.get("discount_code") or ""))
    if code:
        if len(code) > discounts.MAX_CODE_LENGTH:
            return await _discount_error("not_found")
        preview = await db.preview_discount(code, uid, plan["plan_key"], int(time.time()))
        if not preview["ok"]:
            return await _discount_error(preview["error"])
        amount -= amount * preview["percent"] // 100
    return web.json_response({"expected_plan": plan, "expected_amount": amount,
                              "amount_text": format_toman(amount)})


def _checkout_response(tx: dict, body: dict, path: str, *, duplicate: bool = True):
    # The same check applies to early retries, a competing checkout that won the
    # SQLite write lock, and the fallback after a one-use code was consumed.
    if duplicate and path in ("/api/renew", "/api/buy"):
        code = discounts.normalize_code(str(body.get("discount_code") or ""))
        if path == "/api/renew":
            source = body.get("tx_id")
            matches = type(source) is int and source == tx.get("renewal_source_id") and not code
        else:
            matches = (tx.get("renewal_source_id") is None and tx.get("renewal_username") == body.get("target")
                       and tx["plan_key"] == body.get("plan_key")
                       and (tx["plan_key"] != custom_volume.CUSTOM_PLAN_KEY
                            or tx["volume_gb"] == body.get("volume_gb"))
                       and discounts.normalize_code(tx.get("discount_code")) == code)
        if not matches:
            return web.json_response({"error": "invalid_intent"}, status=409)
    return web.json_response(_web_purchase_payload(tx, duplicate=duplicate))


async def api_checkout(request: web.Request):
    body = await read_json(request)
    uid = request["tg_id"]
    key = body.get("idempotency_key")
    if not isinstance(key, str) or not key.strip() or len(key) > 128:
        return web.json_response({"error": "invalid_intent"}, status=400)
    key = key.strip()
    # Replaying a committed order must work after a plan change or a spent coupon.
    if request.path == "/api/abandon-order":
        existing = await db.abandon_checkout(uid, key)
        if not existing:
            return web.json_response({"ok": False, "abandoned": True})
    else:
        existing = await db.get_transaction_by_idempotency_key(uid, key)
    if existing:
        return _checkout_response(existing, body, request.path)
    if request.path == "/api/order-status":
        return web.json_response({"ok": False})
    renew = request.path == "/api/renew"
    discount = None
    try:
        plan = await _checkout_plan(uid, body, renew)
        amount = body.get("expected_amount")
        if type(amount) is not int or amount < 0 or body.get("expected_plan") != plan:
            return web.json_response({"error": "quote_changed"}, status=409)
        args = dict(bot=request.app["bot"], telegram_id=uid, username=request["tg_user"].get("username"),
                    idempotency_key=key, expected_amount=amount, expected_plan=plan)
        if renew:
            result = await services.renew_plan_detailed(old_tx_id=body["tx_id"], **args)
        else:
            # target: نام سرویسی که حجم و زمان به آن اضافه شود، "" یعنی سرویس جدا، نبودنش یعنی قانون خود ربات
            target = body.get("target")
            if target is not None and target != "" and (
                    not isinstance(target, str) or target not in await _paid_usernames(uid)):
                raise services.ServiceError("سرویس یافت نشد.")
            raw_code = str(body.get("discount_code") or "").strip()
            if raw_code:
                applied = await discounts.apply_discount(uid, raw_code, plan)
                if not applied["ok"]:
                    raise services.DiscountError(applied["error"])
                discount = applied["discount"]
            result = await services.buy_plan_detailed(
                plan_key=plan["plan_key"], discount=discount, custom_volume_gb=plan.get("volume_gb"),
                renewal_username=target, **args)
    except services.InsufficientBalance as exc:
        return web.json_response(
            {"error": "insufficient_balance", "balance_text": format_toman(exc.balance)}, status=402
        )
    except services.DiscountError as exc:
        existing = await db.get_transaction_by_idempotency_key(uid, key)
        if existing:
            return _checkout_response(existing, body, request.path)
        return await _discount_error(exc.error_code)
    except services.ServiceError as exc:
        return service_error(exc)
    finally:
        # A committed redemption is already 'used'; only release an unused reservation.
        if discount:
            await db.release_discount_redemption(discount["redemption_id"], uid)
    tx = await db.get_transaction(result["tx_id"])
    return _checkout_response(tx, body, request.path, duplicate=result["duplicate"])


async def api_payment_info(request: web.Request):
    return web.json_response({
        "card_number": CARD_NUMBER,
        "card_holder": CARD_HOLDER_NAME,
    })


async def api_charge(request: web.Request):
    """ارسال فیش واریزی (multipart/form-data با فیلد receipt)"""
    reader = await request.multipart()
    field = await reader.next()
    if field is None or field.name != "receipt":
        return web.json_response({"error": "receipt_missing"}, status=400)

    data = bytearray()
    while True:
        chunk = await field.read_chunk()
        if not chunk:
            break
        data.extend(chunk)
        if len(data) > MAX_RECEIPT_BYTES:
            return web.json_response({"error": "file_too_large"}, status=413)
    if not data:
        return web.json_response({"error": "receipt_missing"}, status=400)

    try:
        tx_id = await services.create_charge_request(
            request.app["bot"], request["tg_id"], bytes(data),
            request["tg_user"].get("username"),
        )
    except services.ServiceError as exc:
        return service_error(exc, 503)
    return web.json_response({"ok": True, "tx_id": tx_id})


async def api_referral(request: web.Request):
    tg_id = request["tg_id"]
    user = await db.get_user(tg_id)
    bot_info = await request.app["bot"].get_me()
    return web.json_response({
        "link": f"https://t.me/{bot_info.username}?start=ref_{tg_id}",
        "invite_count": user["invite_count"],
        "target": REFERRAL_BONUS_COUNT,
        "reward": REFERRAL_BONUS_DESCRIPTION,
    })


async def api_apps(request: web.Request):
    return web.json_response({"apps": await client_apps.list_apps()})


async def api_qr(request: web.Request):
    """کد QR لینک اتصال؛ لینک در بدنه می‌آید تا در لاگ آدرس‌ها ثبت نشود."""
    try:
        url = (await request.json()).get("url")
    except (ValueError, AttributeError):
        url = None
    if not isinstance(url, str) or len(url) > 1000 or not url.startswith(("https://", "http://")):
        return web.json_response({"error": "bad_link"}, status=400)
    return web.Response(body=await asyncio.to_thread(provisioning.make_qr_png, url), content_type="image/png",
                        headers={"Cache-Control": "no-store"})


async def api_support(request: web.Request):
    return web.json_response({
        "support": SUPPORT_USERNAME,
        "channel": "" if CHANNEL_LINK == "@YourChannel" else CHANNEL_LINK,  # مقدار نمونهٔ config
        "tutorial": TUTORIAL_LINK,
    })


# ===================== API ادمین =====================

async def api_admin_pending(request: web.Request):
    require_admin(request)
    charges = await db.get_transactions_by_status("charge", "pending")
    purchases = await db.get_transactions_by_status("purchase", "awaiting_delivery")

    items = []
    for c in charges:
        items.append({
            "id": c["id"], "kind": "charge", "user_id": c["user_id"],
            "title": "شارژ کیف پول", "created_at": c["created_at"][:16],
            "has_receipt": bool(c["receipt_photo_id"]),
        })
    for p in purchases:
        plan = await db.get_order_plan(p)
        items.append({
            "id": p["id"], "kind": "purchase", "user_id": p["user_id"],
            "title": plan.get("title", p["plan_key"]) if plan else (p["plan_key"] or ""),
            "amount_text": format_toman(p["amount"]),
            "created_at": p["created_at"][:16],
        })
    return web.json_response({"items": items})


async def api_admin_receipt(request: web.Request):
    """دانلود تصویر فیش برای بررسی توسط ادمین"""
    require_admin(request)
    tx_id = int(request.match_info["tx_id"])
    tx = await db.get_transaction(tx_id)
    if not tx or not tx["receipt_photo_id"]:
        return web.json_response({"error": "not_found"}, status=404)

    bot: Bot = request.app["bot"]
    tg_file = await bot.get_file(tx["receipt_photo_id"])
    buf = await bot.download_file(tg_file.file_path)
    return web.Response(body=buf.getvalue(), content_type="image/jpeg")


async def api_admin_approve(request: web.Request):
    require_admin(request)
    body = await read_json(request)
    try:
        amount = body.get("amount")
        tx_id = body.get("tx_id")
        if type(amount) is not int or not 0 < amount <= 10**12:
            raise ValueError
        if type(tx_id) is not int or not 0 < tx_id < 2**63:
            return web.json_response({"error": "invalid_transaction"}, status=400)
        new_balance = await services.approve_charge(request.app["bot"], tx_id, amount)
    except (TypeError, ValueError):
        return web.json_response({"error": "invalid_amount"}, status=400)
    except services.ServiceError as e:
        return service_error(e)
    return web.json_response({"ok": True, "new_balance_text": format_toman(new_balance)})


async def api_admin_reject(request: web.Request):
    require_admin(request)
    body = await read_json(request)
    reason_raw = body.get("reason")
    reason = str(reason_raw).strip()[:300] if isinstance(reason_raw, str) and reason_raw.strip() else None
    try:
        await services.reject_charge(request.app["bot"], int(body.get("tx_id", 0)), reason=reason)
    except services.ServiceError as e:
        return service_error(e)
    return web.json_response({"ok": True})


async def api_admin_deliver(request: web.Request):
    require_admin(request)
    body = await read_json(request)
    try:
        await services.deliver_config(
            request.app["bot"], int(body.get("tx_id", 0)), str(body.get("config", ""))
        )
    except services.ServiceError as e:
        return service_error(e)
    return web.json_response({"ok": True})


async def api_admin_stats(request: web.Request):
    require_admin(request)
    stats = await db.get_bot_stats()
    stats["total_wallet_sum_text"] = format_toman(int(stats["total_wallet_sum"]))
    return web.json_response(stats)


# ===================== راه‌اندازی =====================

def create_app(bot: Bot) -> web.Application:
    admin_enabled = bool(getattr(config, "ADMIN_PANEL_ENABLED", True))
    middlewares = [auth_middleware]
    if admin_enabled:
        middlewares.append(admin_middleware)
    app = web.Application(
        middlewares=middlewares,
        client_max_size=MAX_RECEIPT_BYTES + 1024 * 1024,
    )
    app["bot"] = bot

    app.router.add_get("/", index)
    app.router.add_get("/api/me", api_me)
    app.router.add_get("/api/plans", api_plans)
    app.router.add_get("/api/services", api_services)
    app.router.add_get("/api/account", api_account)
    app.router.add_get("/api/avatar", api_avatar)
    app.router.add_post("/api/service/name", api_service_name)
    app.router.add_post("/api/service/usage", api_service_usage)
    app.router.add_post("/api/service/configs", api_service_configs)
    app.router.add_post("/api/service/new-link", api_service_new_link)
    app.router.add_post("/api/trial", api_trial)
    app.router.add_get("/api/apps", api_apps)
    app.router.add_post("/api/qr", api_qr)
    app.router.add_get("/api/transactions", api_transactions)
    app.router.add_post("/api/quote", api_quote)
    app.router.add_post("/api/order-status", api_checkout)
    app.router.add_post("/api/abandon-order", api_checkout)
    app.router.add_post("/api/buy", api_checkout)
    app.router.add_post("/api/renew", api_checkout)
    app.router.add_get("/api/payment-info", api_payment_info)
    app.router.add_post("/api/charge", api_charge)
    app.router.add_get("/api/referral", api_referral)
    app.router.add_get("/api/support", api_support)

    app.router.add_get("/api/admin/pending", api_admin_pending)
    app.router.add_get("/api/admin/receipt/{tx_id}", api_admin_receipt)
    app.router.add_post("/api/admin/approve", api_admin_approve)
    app.router.add_post("/api/admin/reject", api_admin_reject)
    app.router.add_post("/api/admin/deliver", api_admin_deliver)
    app.router.add_get("/api/admin/stats", api_admin_stats)

    app.router.add_static("/static/", STATIC_DIR, show_index=False)

    # پنل مدیریت وب (روی همین سرور، مسیر /admin)
    if admin_enabled:
        register_admin_routes(app)
    return app


async def start_webapp(bot: Bot, host: str, port: int) -> web.AppRunner:
    """سرور را روی host:port بالا می‌آورد. runner را برمی‌گرداند تا در خاموشی cleanup شود."""
    runner = web.AppRunner(create_app(bot))
    await runner.setup()
    site = web.TCPSite(runner, host, port)
    await site.start()
    logging.info("🌐 سرور وب روی http://%s:%s در حال اجراست", host, port)
    logging.info("🛠 پنل مدیریت: http://%s:%s/admin/", host, port)
    return runner

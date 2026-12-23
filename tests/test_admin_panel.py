# -*- coding: utf-8 -*-
"""
تست‌های end-to-end پنل مدیریت و منوی داینامیک ربات

اجرا:
    python -m unittest discover -s tests -v

این تست‌ها نه به تلگرام واقعی و نه به دیتابیس اصلی دسترسی ندارند:
- یک دیتابیس SQLite موقت برای هر تست ساخته می‌شود.
- سرور aiohttp واقعی (پنل مدیریت) با TestClient صدا زده می‌شود.
- به‌جای Telegram Bot API یک Session جعلی در aiogram ثبت می‌شود که درخواست‌های
  خروجی ربات (SendMessage / EditMessageText / AnswerCallbackQuery) را ضبط می‌کند.
"""
from __future__ import annotations

import asyncio
import json
import os
import tempfile
import unittest
from datetime import datetime
from types import SimpleNamespace

import aiosqlite
from aiohttp.test_utils import TestClient, TestServer

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.base import BaseSession
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage, SimpleEventIsolation
from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendMessage
from aiogram.types import CallbackQuery, Chat, Message, MessageEntity, Update, User

import config
import database as db
import menu_service
from admin_panel import routes as admin_routes
from handlers import dynamic_handlers, purchase_handlers, trial_handlers, user_handlers, wallet_handlers


ADMIN_USER = "admin"
ADMIN_PASS = "SuperSecret123!"


class FakeBot:
    """جایگزین Bot برای webapp.py (send_message و send_photo)"""

    def __init__(self):
        self.sent = []
        self.photos = []

    async def send_message(self, chat_id, text, **kwargs):
        self.sent.append({"chat_id": chat_id, "text": text, "kwargs": kwargs})
        return None

    async def send_photo(self, chat_id, photo, caption=None, **kwargs):
        data = getattr(photo, "data", b"")
        if isinstance(data, str):
            data = data.encode("utf-8")
        self.photos.append({
            "chat_id": chat_id,
            "caption": caption,
            "data": bytes(data or b""),
            "filename": getattr(photo, "filename", None),
            "kwargs": kwargs,
        })
        return None


class CaptureSession(BaseSession):
    """Session جعلی aiogram: درخواست‌های ارسالی ربات را ضبط و True برمی‌گرداند"""

    def __init__(self):
        super().__init__()
        self.methods = []

    async def close(self):
        return None

    async def make_request(self, bot, method, timeout=None):
        name = type(method).__name__
        # dump تلگرامی (همان چیزی که به Bot API فرستاده می‌شود) را هم ذخیره می‌کنیم
        try:
            payload = method.model_dump(by_alias=True, exclude_none=True, warnings=False)
        except Exception:
            payload = {}
        self.methods.append({"name": name, "method": method, "payload": payload})
        if name == "GetMe":
            return SimpleNamespace(id=123456, is_bot=True, first_name="VPN Bot", username="vpn_test_bot")
        return True

    async def stream_content(self, *args, **kwargs):
        yield b""


class BasePanelTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self._old_db_name = db.DB_NAME
        db.DB_NAME = os.path.join(self.tmpdir.name, "test.db")

        self._old_config = {
            "ADMIN_PANEL_USERNAME": config.ADMIN_PANEL_USERNAME,
            "ADMIN_PANEL_PASSWORD": config.ADMIN_PANEL_PASSWORD,
            "ADMIN_PANEL_PASSWORD_HASH": config.ADMIN_PANEL_PASSWORD_HASH,
            "ADMIN_SETUP_TOKEN": config.ADMIN_SETUP_TOKEN,
            "WEBAPP_URL": config.WEBAPP_URL,
            "USE_NATIVE_BUTTON_STYLE": config.USE_NATIVE_BUTTON_STYLE,
            "PANEL_URL": config.PANEL_URL,
            "PANEL_USERNAME": config.PANEL_USERNAME,
            "PANEL_PASSWORD": config.PANEL_PASSWORD,
            "PANEL_API_KEY": config.PANEL_API_KEY,
            "PANEL_AUTH_MODE": config.PANEL_AUTH_MODE,
            "PANEL_GROUP_IDS": config.PANEL_GROUP_IDS,
            "PANEL_TIMEOUT_SECONDS": config.PANEL_TIMEOUT_SECONDS,
            "PANEL_HTTP_BACKOFF_SECONDS": config.PANEL_HTTP_BACKOFF_SECONDS,
            "PANEL_RETRY_BASE_SECONDS": config.PANEL_RETRY_BASE_SECONDS,
            "PANEL_MAX_AUTO_ATTEMPTS": config.PANEL_MAX_AUTO_ATTEMPTS,
            "PANEL_RETRY_INTERVAL_SECONDS": config.PANEL_RETRY_INTERVAL_SECONDS,
        }
        config.ADMIN_PANEL_USERNAME = ""
        config.ADMIN_PANEL_PASSWORD = ""
        config.ADMIN_PANEL_PASSWORD_HASH = ""
        config.ADMIN_SETUP_TOKEN = ""
        config.WEBAPP_URL = ""
        config.USE_NATIVE_BUTTON_STYLE = True
        # تست‌ها هرگز نباید به پنل واقعی (از .env) متصل شوند
        config.PANEL_URL = ""
        config.PANEL_USERNAME = ""
        config.PANEL_PASSWORD = ""
        config.PANEL_API_KEY = ""
        config.PANEL_AUTH_MODE = "auto"
        config.PANEL_GROUP_IDS = []
        config.PANEL_TIMEOUT_SECONDS = 15
        config.PANEL_HTTP_BACKOFF_SECONDS = 0.0
        config.PANEL_RETRY_BASE_SECONDS = 60
        config.PANEL_MAX_AUTO_ATTEMPTS = 8
        config.PANEL_RETRY_INTERVAL_SECONDS = 0
        admin_routes._failed_logins.clear()
        menu_service.reset_bot_username_cache()

        await db.init_db()

        self.fake_bot = FakeBot()
        from webapp import create_app

        self.app = create_app(self.fake_bot)
        self.server = TestServer(self.app)
        self.client = TestClient(self.server)
        await self.client.start_server()
        self.csrf = ""

    async def asyncTearDown(self):
        await self.client.close()
        admin_routes._failed_logins.clear()
        menu_service.reset_bot_username_cache()
        import pasarguard
        pasarguard.reset_token_cache()
        db.DB_NAME = self._old_db_name
        for key, value in self._old_config.items():
            setattr(config, key, value)
        self.tmpdir.cleanup()

    # ---------- helpers ----------
    async def auth_status(self):
        res = await self.client.get("/admin/api/auth/status")
        return res.status, await res.json()

    async def setup_admin(self, username=ADMIN_USER, password=ADMIN_PASS, setup_token=None):
        status, data = await self.auth_status()
        self.assertEqual(status, 200)
        self.assertTrue(data["setup_required"])
        body = {"username": username, "password": password}
        if setup_token is not None:
            body["setup_token"] = setup_token
        res = await self.client.post(
            "/admin/api/auth/setup", json=body, headers={"X-CSRF-Token": data["csrf_token"]}
        )
        self.assertEqual(res.status, 200, await res.text())
        payload = await res.json()
        self.csrf = payload["csrf_token"]
        return payload

    async def login(self, username=ADMIN_USER, password=ADMIN_PASS):
        status, data = await self.auth_status()
        res = await self.client.post(
            "/admin/api/auth/login",
            json={"username": username, "password": password},
            headers={"X-CSRF-Token": data["csrf_token"]},
        )
        if res.status == 200:
            payload = await res.json()
            self.csrf = payload["csrf_token"]
            return payload
        return None

    async def req(self, method, path, body=None, csrf="auto"):
        headers = {}
        if method.upper() != "GET":
            if csrf == "auto":
                headers["X-CSRF-Token"] = self.csrf
            elif csrf is not None:
                headers["X-CSRF-Token"] = csrf
        kwargs = {"headers": headers}
        if body is not None:
            kwargs["json"] = body
        return await getattr(self.client, method.lower())("/admin/api" + path, **kwargs)


# ============================================================================
#                            تست‌های API پنل
# ============================================================================

class ApiSecurityTests(BasePanelTest):
    async def test_unauthenticated_access_is_blocked(self):
        for path in [
            "/admin/api/overview", "/admin/api/meta", "/admin/api/menu", "/admin/api/texts",
            "/admin/api/users", "/admin/api/transactions", "/admin/api/plans",
        ]:
            res = await self.client.get(path)
            self.assertEqual(res.status, 401, path)
        res = await self.client.post("/admin/api/menu", json={"label": "x"})
        self.assertEqual(res.status, 401)
        res = await self.client.delete("/admin/api/menu/1")
        self.assertEqual(res.status, 401)

        # پوسته HTML و فایل‌های استاتیک فقط برای نمایش فرم ورود عمومی هستند
        res = await self.client.get("/admin/")
        self.assertEqual(res.status, 200)
        self.assertIn("text/html", res.headers["Content-Type"])
        self.assertEqual(res.headers.get("X-Frame-Options"), "DENY")
        self.assertIn("default-src 'self'", res.headers.get("Content-Security-Policy", ""))
        res = await self.client.get("/admin/static/admin.js")
        self.assertEqual(res.status, 200)
        res = await self.client.get("/admin", allow_redirects=False)
        self.assertEqual(res.status, 302)

    async def test_setup_csrf_and_login_flow(self):
        status, data = await self.auth_status()
        self.assertTrue(data["setup_required"])
        self.assertFalse(data["authenticated"])
        csrf = data["csrf_token"]

        # بدون توکن CSRF
        res = await self.client.post("/admin/api/auth/setup", json={"username": ADMIN_USER, "password": ADMIN_PASS})
        self.assertEqual(res.status, 403)
        # رمز ضعیف
        res = await self.client.post(
            "/admin/api/auth/setup", json={"username": ADMIN_USER, "password": "short"},
            headers={"X-CSRF-Token": csrf},
        )
        self.assertEqual(res.status, 400)
        # نام کاربری نامعتبر / تزریق
        res = await self.client.post(
            "/admin/api/auth/setup", json={"username": "a' OR 1=1--", "password": ADMIN_PASS},
            headers={"X-CSRF-Token": csrf},
        )
        self.assertEqual(res.status, 400)
        # Content-Type غیر JSON
        res = await self.client.post(
            "/admin/api/auth/setup", data="username=admin&password=x", headers={"X-CSRF-Token": csrf}
        )
        self.assertEqual(res.status, 415)

        await self.setup_admin()
        status, data = await self.auth_status()
        self.assertTrue(data["authenticated"])
        self.assertFalse(data["setup_required"])
        self.assertEqual(data["username"], ADMIN_USER)

        # راه‌اندازی دوم مجاز نیست
        res = await self.client.post(
            "/admin/api/auth/setup", json={"username": "hacker", "password": "AnotherPass123"},
            headers={"X-CSRF-Token": self.csrf},
        )
        self.assertEqual(res.status, 403)

        # CSRF اشتباه / بدون هدر برای مسیر محافظت‌شده
        res = await self.req("POST", "/menu", {"label": "x", "action_type": "text", "response_text": "y"}, csrf=None)
        self.assertEqual(res.status, 403)
        res = await self.req("POST", "/menu", {"label": "x", "action_type": "text", "response_text": "y"}, csrf="wrong")
        self.assertEqual(res.status, 403)
        # CSRF جلسه قبلی (کوکی) دیگر معتبر نیست
        res = await self.req("POST", "/menu", {"label": "x", "action_type": "text", "response_text": "y"}, csrf=csrf)
        self.assertEqual(res.status, 403)

        # خروج
        res = await self.req("POST", "/auth/logout", {})
        self.assertEqual(res.status, 200)
        res = await self.client.get("/admin/api/overview")
        self.assertEqual(res.status, 401)

        # ورود با رمز اشتباه
        self.assertIsNone(await self.login(password="WrongPassword1"))
        # ورود صحیح
        payload = await self.login()
        self.assertIsNotNone(payload)
        res = await self.client.get("/admin/api/overview")
        self.assertEqual(res.status, 200)

    async def test_login_rate_limit(self):
        await self.setup_admin()
        await self.req("POST", "/auth/logout", {})
        for _ in range(admin_routes.LOGIN_FAIL_LIMIT):
            self.assertIsNone(await self.login(password="WrongPassword1"))
        # حتی با رمز صحیح، پس از محدودیت باید 429 بگیرد
        status, data = await self.auth_status()
        res = await self.client.post(
            "/admin/api/auth/login",
            json={"username": ADMIN_USER, "password": ADMIN_PASS},
            headers={"X-CSRF-Token": data["csrf_token"]},
        )
        self.assertEqual(res.status, 429)

    async def test_change_password_invalidates_old_sessions(self):
        await self.setup_admin()
        res = await self.req("POST", "/auth/change-password", {"current_password": "wrong", "new_password": "NewPassword456!"})
        self.assertEqual(res.status, 400)
        res = await self.req("POST", "/auth/change-password", {"current_password": ADMIN_PASS, "new_password": "short"})
        self.assertEqual(res.status, 400)
        res = await self.req("POST", "/auth/change-password", {"current_password": ADMIN_PASS, "new_password": "NewPassword456!"})
        self.assertEqual(res.status, 200, await res.text())
        # نشست فعلی باطل شده است
        res = await self.client.get("/admin/api/overview")
        self.assertEqual(res.status, 401)
        # رمز قدیمی کار نمی‌کند، رمز جدید کار می‌کند
        self.assertIsNone(await self.login(password=ADMIN_PASS))
        payload = await self.login(password="NewPassword456!")
        self.assertIsNotNone(payload)
        res = await self.client.get("/admin/api/overview")
        self.assertEqual(res.status, 200)

    async def test_setup_token_required_when_configured(self):
        config.ADMIN_SETUP_TOKEN = "setup-secret-123"
        status, data = await self.auth_status()
        self.assertTrue(data["setup_token_required"])
        res = await self.client.post(
            "/admin/api/auth/setup",
            json={"username": ADMIN_USER, "password": ADMIN_PASS},
            headers={"X-CSRF-Token": data["csrf_token"]},
        )
        self.assertEqual(res.status, 403)
        payload = await self.setup_admin(setup_token="setup-secret-123")
        self.assertEqual(payload["username"], ADMIN_USER)

    async def test_env_admin_sync(self):
        # با تنظیم متغیرهای محیطی، ادمین بدون فرم راه‌اندازی ساخته می‌شود
        config.ADMIN_PANEL_USERNAME = "envadmin"
        config.ADMIN_PANEL_PASSWORD = "EnvPassword123"
        from admin_panel import auth
        await auth.sync_env_admin()
        admin = await db.get_admin_by_username("envadmin")
        self.assertIsNotNone(admin)
        self.assertNotIn("EnvPassword123", admin["password_hash"])
        self.assertTrue(admin["password_hash"].startswith("pbkdf2_sha256$"))
        status, data = await self.auth_status()
        self.assertFalse(data["setup_required"])


class ApiMenuTests(BasePanelTest):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.setup_admin()

    def base_item(self, **overrides):
        item = {
            "parent_id": None,
            "label": "🧪 گزینه تست",
            "color": "default",
            "action_type": "text",
            "action_key": None,
            "response_text": "سلام {first_name} از پنل!",
            "url": "",
            "new_row": True,
            "is_active": True,
        }
        item.update(overrides)
        return item

    async def get_items(self):
        res = await self.req("GET", "/menu")
        self.assertEqual(res.status, 200)
        return (await res.json())["items"]

    async def find_item(self, label):
        for item in await self.get_items():
            if item["label"] == label:
                return item
        self.fail(f"menu item not found: {label}")

    async def test_default_menu_migrated(self):
        items = await self.get_items()
        self.assertEqual(len(items), 19)
        root = sorted([i for i in items if i["parent_id"] is None], key=lambda i: (i["sort_order"], i["id"]))
        self.assertEqual([i["label"] for i in root], [
            "🛒 خرید سرویس", "📦 سرویس‌های من", "♻️ تمدید سرویس", "💰 کیف پول + شارژ",
            "🎓 آموزش اتصال", "🆘 پشتیبانی", "🎁 دعوت دوستان (بونوس)", "🛍 باز کردن فروشگاه (Mini App)",
            "🎁 دریافت تست",
        ])
        self.assertEqual([i["action_type"] for i in root], [
            "submenu", "builtin", "builtin", "submenu", "text", "text", "text", "webapp",
            "builtin",
        ])
        self.assertEqual(root[0]["legacy_key"], "menu_buy")
        self.assertEqual(root[1]["action_key"], "menu_my_services")
        self.assertEqual(root[2]["action_key"], "menu_renew")
        self.assertEqual(root[3]["legacy_key"], "menu_wallet")
        self.assertEqual(root[6]["legacy_key"], "menu_invite")
        self.assertEqual(root[8]["action_key"], "get_trial")
        self.assertEqual([i["new_row"] for i in root], [1, 1, 0, 1, 1, 0, 1, 1, 1])

        buy = root[0]
        buy_children = sorted([i for i in items if i["parent_id"] == buy["id"]], key=lambda i: i["sort_order"])
        self.assertEqual([i["label"] for i in buy_children], ["نامگذاری", "حجمی", "پیشنهاد ویژه", "🧾 صفحه تأیید خرید"])
        self.assertEqual([i["action_type"] for i in buy_children], ["plan_list", "plan_list", "plan_list", "purchase_confirm"])
        self.assertEqual([i["action_key"] for i in buy_children[:3]], ["unlimited", "volume", "special"])
        flow = buy_children[3]
        flow_children = sorted([i for i in items if i["parent_id"] == flow["id"]], key=lambda i: i["sort_order"])
        self.assertEqual([i["action_type"] for i in flow_children],
                         ["confirm_purchase", "wallet_topup", "discount_code", "goto"])
        self.assertEqual([i["label"] for i in flow_children],
                         ["✅ تایید و پرداخت از کیف پول", "💳 شارژ کیف پول", "🏷 کد تخفیف", "🔙 انصراف"])
        self.assertEqual(flow_children[2]["response_text"], "❌ حذف کد تخفیف")
        self.assertEqual(flow_children[3]["action_key"], str(buy["id"]))
        self.assertTrue(all(i["parent_id"] is None for i in items if i["id"] in [r["id"] for r in root]))
        # والدهای دارای فرزند فقط از نوع‌های parent_capable هستند
        child_parents = {i["parent_id"] for i in items if i["parent_id"] is not None}
        volume_cat = buy_children[1]
        self.assertEqual(child_parents, {buy["id"], flow["id"], root[3]["id"], volume_cat["id"]})
        wallet_child = next(i for i in items if i["parent_id"] == root[3]["id"])
        self.assertEqual((wallet_child["label"], wallet_child["action_type"], wallet_child["action_key"]),
                         ("💳 شارژ کیف پول", "builtin", "start_charge"))
        cv_child = next(i for i in items if i["parent_id"] == volume_cat["id"])
        self.assertEqual((cv_child["label"], cv_child["action_type"], cv_child["color"], cv_child["is_active"]),
                         ("📏 حجم دلخواه", "custom_volume", "default", 1))

    async def test_meta_contains_tree_metadata(self):
        res = await self.req("GET", "/meta")
        self.assertEqual(res.status, 200)
        meta = await res.json()
        type_keys = [t["key"] for t in meta["action_types"]]
        for key in ["text", "submenu", "builtin", "plan_list", "goto", "url", "webapp",
                    "confirm_purchase", "purchase_confirm", "custom_volume"]:
            self.assertIn(key, type_keys)
        self.assertIn("purchase_confirm", meta["system_container_types"])
        self.assertEqual(meta["parent_capable_types"], ["submenu", "purchase_confirm", "plan_list"])
        self.assertEqual(meta["goto_target_types"], ["submenu", "text", "plan_list"])
        self.assertEqual([c["key"] for c in meta["plan_categories"]], ["unlimited", "volume", "special"])
        self.assertIn("preview_welcome", meta)
        self.assertIn("preview_btn_back", meta)
        self.assertIn("preview_btn_back_main", meta)
        self.assertTrue(meta["default_plan_summary"])
        self.assertIn("{category_title}", meta["default_category_header"])

    async def test_menu_crud_color_reorder_delete(self):
        # ساخت
        res = await self.req("POST", "/menu", self.base_item(color="success"))
        self.assertEqual(res.status, 201, await res.text())
        created = (await res.json())["item"]
        item_id = created["id"]
        self.assertEqual(created["color"], "success")
        self.assertIsNone(created["parent_id"])

        # ویرایش متن و رنگ
        res = await self.req("PUT", f"/menu/{item_id}", self.base_item(
            label="🧪 گزینه ویرایش‌شده", color="emoji_yellow", response_text="متن جدید <b>تست</b>"
        ))
        self.assertEqual(res.status, 200, await res.text())
        updated = (await res.json())["item"]
        self.assertEqual(updated["label"], "🧪 گزینه ویرایش‌شده")
        self.assertEqual(updated["color"], "emoji_yellow")
        self.assertEqual(updated["response_text"], "متن جدید <b>تست</b>")

        # اعتبارسنجی
        res = await self.req("POST", "/menu", self.base_item(label=""))
        self.assertEqual(res.status, 400)
        self.assertIn("label", (await res.json())["fields"])
        res = await self.req("POST", "/menu", self.base_item(label="x" * 65))
        self.assertEqual(res.status, 400)
        res = await self.req("POST", "/menu", self.base_item(action_type="text", response_text=""))
        self.assertEqual(res.status, 400)
        res = await self.req("POST", "/menu", self.base_item(action_type="builtin", action_key="rm -rf"))
        self.assertEqual(res.status, 400)
        res = await self.req("POST", "/menu", self.base_item(action_type="url", url="javascript:alert(1)"))
        self.assertEqual(res.status, 400)
        res = await self.req("POST", "/menu", self.base_item(action_type="url", url="https://example.com"))
        self.assertEqual(res.status, 201)
        url_item_id = (await res.json())["item"]["id"]
        res = await self.req("POST", "/menu", self.base_item(color="rainbow"))
        self.assertEqual(res.status, 400)
        res = await self.req("POST", "/menu", self.base_item(parent_id=999999))
        self.assertEqual(res.status, 400)
        res = await self.req("POST", "/menu", self.base_item(parent_id=item_id))
        self.assertEqual(res.status, 400)  # والد باید از نوع زیرمنو باشد
        res = await self.req("PUT", "/menu/999999", self.base_item())
        self.assertEqual(res.status, 404)
        res = await self.req("DELETE", "/menu/999999")
        self.assertEqual(res.status, 404)

        # مرتب‌سازی: انتقال به بالا با endpoint move
        res = await self.req("GET", "/menu")
        items = (await res.json())["items"]
        root_ids = [i["id"] for i in sorted(items, key=lambda i: i["sort_order"]) if i["parent_id"] is None]
        last_id = root_ids[-1]
        res = await self.req("POST", f"/menu/{last_id}/move", {"direction": "up"})
        self.assertEqual(res.status, 200)
        new_ids = (await res.json())["ids"]
        self.assertEqual(new_ids.index(last_id), len(root_ids) - 2)

        # مرتب‌سازی کامل با reorder (Drag & Drop)
        res = await self.req("GET", "/menu")
        items = (await res.json())["items"]
        root_ids = [i["id"] for i in sorted(items, key=lambda i: i["sort_order"]) if i["parent_id"] is None]
        reversed_ids = list(reversed(root_ids))
        res = await self.req("POST", "/menu/reorder", {"parent_id": None, "ids": reversed_ids})
        self.assertEqual(res.status, 200)
        res = await self.req("GET", "/menu")
        items = (await res.json())["items"]
        after = [i["id"] for i in sorted(items, key=lambda i: i["sort_order"]) if i["parent_id"] is None]
        self.assertEqual(after, reversed_ids)
        # لیست ناقص رد می‌شود
        res = await self.req("POST", "/menu/reorder", {"parent_id": None, "ids": reversed_ids[:-1]})
        self.assertEqual(res.status, 400)
        res = await self.req("POST", "/menu/reorder", {"parent_id": None, "ids": ["a", "b"]})
        self.assertEqual(res.status, 400)

        # حذف (گزینه ساخته‌شده) و اطمینان از حذف آن
        res = await self.req("DELETE", f"/menu/{url_item_id}")
        self.assertEqual(res.status, 200)
        res = await self.req("GET", "/menu")
        ids = [i["id"] for i in (await res.json())["items"]]
        self.assertNotIn(url_item_id, ids)
        res = await self.req("DELETE", f"/menu/{item_id}")
        self.assertEqual(res.status, 200)
        res = await self.req("GET", "/menu")
        self.assertNotIn(item_id, [i["id"] for i in (await res.json())["items"]])

    async def test_submenu_cycles_and_cascade_delete(self):
        res = await self.req("POST", "/menu", self.base_item(
            label="📂 زیرمنو", action_type="submenu", response_text="لطفاً انتخاب کنید:"
        ))
        self.assertEqual(res.status, 201, await res.text())
        sub_id = (await res.json())["item"]["id"]

        res = await self.req("POST", "/menu", self.base_item(label="فرزند", parent_id=sub_id))
        self.assertEqual(res.status, 201, await res.text())
        child_id = (await res.json())["item"]["id"]

        # فرزند (نوع متن) نمی‌تواند والد باشد
        res = await self.req("POST", "/menu", self.base_item(label="نوه", parent_id=child_id))
        self.assertEqual(res.status, 400)

        # خودارجاعی / حلقه
        res = await self.req("PUT", f"/menu/{sub_id}", self.base_item(
            label="📂 زیرمنو", action_type="submenu", parent_id=sub_id))
        self.assertEqual(res.status, 400)

        # زیرمنوی تو در تو
        res = await self.req("POST", "/menu", self.base_item(
            label="زیرزیرمنو", action_type="submenu", parent_id=sub_id))
        self.assertEqual(res.status, 201)
        nested_id = (await res.json())["item"]["id"]
        # انتقال والد به زیرمجموعه خودش (حلقه)
        res = await self.req("PUT", f"/menu/{sub_id}", self.base_item(
            label="📂 زیرمنو", action_type="submenu", parent_id=nested_id))
        self.assertEqual(res.status, 400)

        # تغییر نوع زیرمنو در حالی که فرزند دارد مجاز نیست
        res = await self.req("PUT", f"/menu/{sub_id}", self.base_item(
            label="📂 زیرمنو", action_type="text", response_text="x"))
        self.assertEqual(res.status, 400)

        # حذف آبشاری: زیرمنو + فرزند + نوه
        res = await self.req("DELETE", f"/menu/{sub_id}")
        self.assertEqual(res.status, 200)
        self.assertEqual((await res.json())["deleted"], 3)
        res = await self.req("GET", "/menu")
        ids = [i["id"] for i in (await res.json())["items"]]
        for gone in (sub_id, child_id, nested_id):
            self.assertNotIn(gone, ids)

    async def test_action_type_validation(self):
        # goto: مقصد معتبر، خودارجاع، مقصد نامعتبر
        text_item = await self.find_item("🎓 آموزش اتصال")
        res = await self.req("POST", "/menu", self.base_item(
            label="↩️ برو آموزش", action_type="goto", action_key=str(text_item["id"]), response_text=""))
        self.assertEqual(res.status, 201, await res.text())
        goto_id = (await res.json())["item"]["id"]
        res = await self.req("POST", "/menu", self.base_item(
            label="↩️ منوی اصلی", action_type="goto", action_key="0", response_text=""))
        self.assertEqual(res.status, 201, await res.text())
        res = await self.req("POST", "/menu", self.base_item(
            label="↩️ بد", action_type="goto", action_key="999999", response_text=""))
        self.assertEqual(res.status, 400)
        self.assertIn("action_key", (await res.json())["fields"])
        # مقصد نمی‌تواند از نوع builtin/url/webapp باشد
        webapp_item = await self.find_item("🛍 باز کردن فروشگاه (Mini App)")
        res = await self.req("POST", "/menu", self.base_item(
            label="↩️ بد۲", action_type="goto", action_key=str(webapp_item["id"]), response_text=""))
        self.assertEqual(res.status, 400)
        # ویرایش goto روی خودش رد می‌شود
        res = await self.req("PUT", f"/menu/{goto_id}", self.base_item(
            label="↩️ برو آموزش", action_type="goto", action_key=str(text_item["id"])))
        self.assertEqual(res.status, 200)
        res = await self.req("PUT", f"/menu/{text_item['id']}", self.base_item(
            label="🎓 آموزش اتصال", action_type="goto", action_key=str(text_item["id"])))
        self.assertEqual(res.status, 400)

        # plan_list: دسته معتبر/نامعتبر
        res = await self.req("POST", "/menu", self.base_item(
            label="📦 پلن‌ها", action_type="plan_list", action_key="volume", response_text=""))
        self.assertEqual(res.status, 201, await res.text())
        res = await self.req("POST", "/menu", self.base_item(
            label="📦 بد", action_type="plan_list", action_key="hacked", response_text=""))
        self.assertEqual(res.status, 400)

        # builtin: فقط اکشن‌های داخلی مجاز
        res = await self.req("POST", "/menu", self.base_item(
            label="📦 سرویس‌ها", action_type="builtin", action_key="menu_my_services", response_text=""))
        self.assertEqual(res.status, 201)
        res = await self.req("POST", "/menu", self.base_item(
            label="📦 بد", action_type="builtin", action_key="menu_buy", response_text=""))
        self.assertEqual(res.status, 400)

        # خرید: دکمه confirm_purchase فقط داخل گروه purchase_confirm
        res = await self.req("POST", "/menu", self.base_item(
            label="✅ تایید", action_type="confirm_purchase", response_text=""))
        self.assertEqual(res.status, 400)
        self.assertIn("parent_id", (await res.json())["fields"])
        # ساخت گروه سیستمی purchase_confirm از پنل مجاز نیست
        res = await self.req("POST", "/menu", self.base_item(
            label="🧾 گروه", action_type="purchase_confirm", response_text=""))
        self.assertEqual(res.status, 400)
        self.assertIn("action_type", (await res.json())["fields"])

        items = await self.get_items()
        flow = next(i for i in items if i["action_type"] == "purchase_confirm")
        # افزودن دکمه دلخواه به صفحه تأیید خرید مجاز است
        res = await self.req("POST", "/menu", self.base_item(
            label="❓ سوالات متداول", action_type="text", response_text="پاسخ",
            parent_id=flow["id"]))
        self.assertEqual(res.status, 201, await res.text())
        # پرش به منوی دیگر هم داخل صفحه تأیید خرید مجاز است
        res = await self.req("POST", "/menu", self.base_item(
            label="📚 راهنما", action_type="submenu", response_text="", parent_id=flow["id"]))
        self.assertEqual(res.status, 201, await res.text())

    async def test_purchase_flow_protections_and_move(self):
        items = await self.get_items()
        buy = next(i for i in items if i["legacy_key"] == "menu_buy")
        flow = next(i for i in items if i["action_type"] == "purchase_confirm")
        confirm = next(i for i in items if i["action_type"] == "confirm_purchase")

        # گروه سیستمی قابل حذف نیست
        res = await self.req("DELETE", f"/menu/{flow['id']}")
        self.assertEqual(res.status, 400)
        # حذف زیرمنوی خرید که شامل گروه سیستمی است مسدود است
        res = await self.req("DELETE", f"/menu/{buy['id']}")
        self.assertEqual(res.status, 400)
        # نوع گروه سیستمی قابل تغییر نیست
        res = await self.req("PUT", f"/menu/{flow['id']}", self.base_item(
            label=flow["label"], action_type="submenu", response_text="x", parent_id=flow["parent_id"]))
        self.assertEqual(res.status, 400)
        # تنها دکمه تأیید فعال قابل غیرفعال‌سازی/تغییر نوع/حذف نیست
        confirm_payload = {
            "parent_id": flow["id"], "label": confirm["label"], "color": "default",
            "action_type": "confirm_purchase", "response_text": "", "action_key": None,
            "url": "", "new_row": True, "is_active": False,
        }
        res = await self.req("PUT", f"/menu/{confirm['id']}", confirm_payload)
        self.assertEqual(res.status, 400)
        confirm_payload["is_active"] = True
        confirm_payload["action_type"] = "text"
        confirm_payload["response_text"] = "x"
        res = await self.req("PUT", f"/menu/{confirm['id']}", confirm_payload)
        self.assertEqual(res.status, 400)
        res = await self.req("DELETE", f"/menu/{confirm['id']}")
        self.assertEqual(res.status, 400)

        # تغییر متن/رنگ دکمه تأیید مجاز است
        confirm_payload["action_type"] = "confirm_purchase"
        confirm_payload["response_text"] = ""
        confirm_payload["label"] = "✅ پرداخت"
        confirm_payload["color"] = "success"
        res = await self.req("PUT", f"/menu/{confirm['id']}", confirm_payload)
        self.assertEqual(res.status, 200, await res.text())

        # با افزودن دکمه تأیید دوم، غیرفعال‌کردن اولی مجاز می‌شود
        res = await self.req("POST", "/menu", self.base_item(
            label="✅ پرداخت دوم", action_type="confirm_purchase", parent_id=flow["id"]))
        self.assertEqual(res.status, 201, await res.text())
        second_id = (await res.json())["item"]["id"]
        confirm_payload["is_active"] = False
        res = await self.req("PUT", f"/menu/{confirm['id']}", confirm_payload)
        self.assertEqual(res.status, 200, await res.text())
        confirm_payload["is_active"] = True
        confirm_payload["label"] = confirm["label"]
        confirm_payload["color"] = "default"
        res = await self.req("PUT", f"/menu/{confirm['id']}", confirm_payload)
        self.assertEqual(res.status, 200)
        res = await self.req("DELETE", f"/menu/{second_id}")
        self.assertEqual(res.status, 200)

        # جابه‌جایی یک فرزند بین والدها (move to another parent)
        res = await self.req("POST", "/menu", self.base_item(
            label="📂 منوی الف", action_type="submenu", response_text=""))
        self.assertEqual(res.status, 201)
        parent_a = (await res.json())["item"]["id"]
        res = await self.req("POST", "/menu", self.base_item(
            label="📂 منوی ب", action_type="submenu", response_text=""))
        self.assertEqual(res.status, 201)
        parent_b = (await res.json())["item"]["id"]
        res = await self.req("POST", "/menu", self.base_item(
            label="📄 فرزند متحرک", parent_id=parent_a))
        self.assertEqual(res.status, 201)
        child_id = (await res.json())["item"]["id"]
        res = await self.req("PUT", f"/menu/{child_id}", self.base_item(
            label="📄 فرزند متحرک", parent_id=parent_b))
        self.assertEqual(res.status, 200, await res.text())
        moved = (await res.json())["item"]
        self.assertEqual(moved["parent_id"], parent_b)
        self.assertEqual(moved["sort_order"], 0)
        # والد نمی‌تواند از نوع غیرقابل‌فرزند باشد
        text_item = await self.find_item("🆘 پشتیبانی")
        res = await self.req("PUT", f"/menu/{child_id}", self.base_item(
            label="📄 فرزند متحرک", parent_id=text_item["id"]))
        self.assertEqual(res.status, 400)

        # ترتیب فرزندان یک زیرمنو از طریق reorder و move
        kids_before = [i["id"] for i in items if i["parent_id"] == buy["id"]]
        kids_before = [i["id"] for i in sorted(items, key=lambda x: x["sort_order"]) if i["parent_id"] == buy["id"]]
        self.assertEqual(len(kids_before), 4)
        reversed_kids = list(reversed(kids_before))
        res = await self.req("POST", "/menu/reorder", {"parent_id": buy["id"], "ids": reversed_kids})
        self.assertEqual(res.status, 200, await res.text())
        after = [i["id"] for i in sorted(await self.get_items(), key=lambda x: x["sort_order"]) if i["parent_id"] == buy["id"]]
        self.assertEqual(after, reversed_kids)
        res = await self.req("POST", f"/menu/{reversed_kids[-1]}/move", {"direction": "up"})
        self.assertEqual(res.status, 200)
        ids = (await res.json())["ids"]
        self.assertEqual(ids.index(reversed_kids[-1]), 2)
        # ترتیب فرزندان گروه purchase_confirm هم قابل تغییر است
        flow_kids = [i["id"] for i in sorted(await self.get_items(), key=lambda x: x["sort_order"]) if i["parent_id"] == flow["id"]]
        res = await self.req("POST", "/menu/reorder", {"parent_id": flow["id"], "ids": list(reversed(flow_kids))})
        self.assertEqual(res.status, 200, await res.text())


    async def test_shortage_discount_menu_validation_and_new_texts_api(self):
        items = await self.get_items()
        flow = next(i for i in items if i["action_type"] == "purchase_confirm")
        # دکمه‌های ویژه صفحه تأیید خرید فقط داخل همان گروه مجازند
        for action_type, message_part in (
            ("discount_code", "کد تخفیف"),
            ("wallet_topup", "شارژ کیف پول"),
            ("confirm_purchase", "تأیید خرید"),
        ):
            res = await self.req("POST", "/menu", self.base_item(
                label="تست", action_type=action_type, response_text="", parent_id=None,
            ))
            self.assertEqual(res.status, 400, action_type)
            fields = (await res.json())["fields"]
            self.assertIn("parent_id", fields)
            self.assertIn(message_part, fields["parent_id"])
        # افزودن دکمه کد تخفیف و شارژ کمبود داخل گروه مجاز است
        res = await self.req("POST", "/menu", self.base_item(
            label="🎟 کد دوم", action_type="discount_code",
            response_text="🚫 حذف دوم", parent_id=flow["id"],
        ))
        self.assertEqual(res.status, 201, await res.text())
        created_discount = (await res.json())["item"]
        self.assertEqual(created_discount["response_text"], "🚫 حذف دوم")
        res = await self.req("POST", "/menu", self.base_item(
            label="➕ شارژ دوم", action_type="wallet_topup", response_text="بی‌اثر",
            parent_id=flow["id"],
        ))
        self.assertEqual(res.status, 201, await res.text())
        created_topup = (await res.json())["item"]
        self.assertEqual(created_topup["response_text"], "")

        # همه متن‌های جدید در API متن‌ها هستند و از پنل قابل ویرایش‌اند
        res = await self.req("GET", "/texts")
        self.assertEqual(res.status, 200)
        data = await res.json()
        keys = {t["key"] for t in data["texts"]}
        for key in (
            "charge_approved_pending_text", "btn_continue_purchase",
            "charge_pending_suggestion_text", "purchase_shortage_text",
            "pending_purchase_expired_text", "pending_plan_unavailable_text",
        ):
            self.assertIn(key, keys)
        for var in ("{price}", "{shortage}", "{suggested_amount}"):
            self.assertIn(var, data["variables"])
        updates = {
            "purchase_shortage_text": "کمبود {shortage} / قیمت {price} / موجودی {balance}",
            "charge_approved_pending_text": "تایید شد {balance}",
            "btn_continue_purchase": "ادامه خرید",
            "charge_pending_suggestion_text": "پیشنهاد {suggested_amount}",
            "pending_purchase_expired_text": "منقضی شد",
            "pending_plan_unavailable_text": "پلن حذف شد",
        }
        for key, value in updates.items():
            res = await self.req("PUT", f"/texts/{key}", {"value": value})
            self.assertEqual(res.status, 200, (key, await res.text()))
            self.assertEqual(await db.get_text(key), value)


class MenuMigrationTests(unittest.IsolatedAsyncioTestCase):
    """ارتقای دیتابیس نسخه اول (منوی مسطح ۸ گزینه‌ای) به درخت کامل بدون از دست رفتن تغییرات کاربر"""


    async def asyncSetUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self._old_db_name = db.DB_NAME
        db.DB_NAME = os.path.join(self.tmpdir.name, "migrate.db")

    async def asyncTearDown(self):
        db.DB_NAME = self._old_db_name
        self.tmpdir.cleanup()

    async def test_live_legacy_flow_buttons_migrate_preserving_customizations(self):
        await db.init_db()
        old_sentence = "اگر موجودی کیف پول کافی نیست از قسمت شارژ کیف پول، حساب خودتو شارژ کن!"
        custom_text = (
            "📦 پلن انتخابی: {plan_title}\n"
            "💵 قیمت: {plan_price}\n"
            "💰 موجودی فعلی کیف پول شما: {balance}\n\n"
            "در صورت تایید، مبلغ فوق از کیف پول شما کسر می‌شود.\n"
            + old_sentence
        )
        async with aiosqlite.connect(db.DB_NAME) as conn:
            conn.row_factory = aiosqlite.Row
            cur = await conn.execute("SELECT * FROM menu_items WHERE action_type = 'purchase_confirm'")
            flow = dict(await cur.fetchone())
            cur = await conn.execute(
                "SELECT * FROM menu_items WHERE parent_id = ? ORDER BY sort_order, id", (flow["id"],)
            )
            kids = [dict(r) for r in await cur.fetchall()]
            confirm = next(k for k in kids if k["action_type"] == "confirm_purchase")
            cancel = next(k for k in kids if k["action_type"] == "goto")
            buy = None
            cur = await conn.execute("SELECT * FROM menu_items WHERE legacy_key = 'menu_buy'")
            buy = dict(await cur.fetchone())
            # شبیه‌سازی دیتابیس زنده: تأیید/انصراف سفارشی + دکمه قدیمی builtin/start_charge + جمله قدیمی
            await conn.execute(
                "UPDATE menu_items SET label = ?, color = ?, response_text = ? WHERE id = ?",
                ("🧾 صفحه سفارشی", "primary", custom_text, flow["id"]),
            )
            await conn.execute(
                "UPDATE menu_items SET label = ?, color = ? WHERE id = ?",
                ("✅ پرداخت سفارشی", "success", confirm["id"]),
            )
            await conn.execute(
                "UPDATE menu_items SET label = ?, color = ? WHERE id = ?",
                ("🚪 خروج سفارشی", "emoji_red", cancel["id"]),
            )
            await conn.execute(
                "DELETE FROM menu_items WHERE parent_id = ? AND action_type IN ('wallet_topup', 'discount_code')",
                (flow["id"],),
            )
            await conn.execute("UPDATE menu_items SET sort_order = 0 WHERE id = ?", (confirm["id"],))
            await conn.execute("UPDATE menu_items SET sort_order = 2 WHERE id = ?", (cancel["id"],))
            await conn.execute(
                """INSERT INTO menu_items
                   (parent_id, label, color, action_type, response_text, action_key, url,
                    new_row, sort_order, is_active)
                   VALUES (?, 'شارژ کیف پول', 'danger', 'builtin', '', 'start_charge', '', 1, 1, 1)""",
                (flow["id"],),
            )
            await conn.execute(
                "UPDATE bot_texts SET value = 'APPLY-CUSTOM' WHERE key = 'btn_apply_discount'"
            )
            await conn.execute(
                "UPDATE bot_texts SET value = 'REMOVE-CUSTOM' WHERE key = 'btn_remove_discount'"
            )
            await conn.execute("DELETE FROM app_settings WHERE key = 'migration_flow_buttons_v1'")
            await conn.commit()

        await db.init_db()
        await db.init_db()  # idempotent

        items = await db.get_all_menu_items()
        flow = next(i for i in items if i["id"] == flow["id"])
        self.assertEqual(flow["label"], "🧾 صفحه سفارشی")
        self.assertEqual(flow["color"], "primary")
        self.assertNotIn(old_sentence, flow["response_text"])
        self.assertIn("در صورت تایید، مبلغ فوق از کیف پول شما کسر می‌شود.", flow["response_text"])
        self.assertEqual(flow["response_text"], flow["response_text"].strip())

        kids = sorted(
            [i for i in items if i["parent_id"] == flow["id"]],
            key=lambda i: (i["sort_order"], i["id"]),
        )
        self.assertEqual([k["action_type"] for k in kids],
                         ["confirm_purchase", "wallet_topup", "discount_code", "goto"])
        self.assertEqual([k["label"] for k in kids],
                         ["✅ پرداخت سفارشی", "💳 شارژ کیف پول", "APPLY-CUSTOM", "🚪 خروج سفارشی"])
        self.assertEqual([k["color"] for k in kids], ["success", "danger", "default", "emoji_red"])
        self.assertEqual(kids[1]["action_key"], None)
        self.assertFalse(any(i["action_type"] == "builtin" and i["action_key"] == "start_charge"
                             for i in items if i["parent_id"] == flow["id"]))
        self.assertEqual(kids[2]["response_text"], "REMOVE-CUSTOM")
        self.assertEqual(kids[3]["action_key"], str(buy["id"]))
        self.assertEqual([k["sort_order"] for k in kids], [0, 1, 2, 3])

    async def test_v1_database_upgrades_preserving_customizations(self):
        async with aiosqlite.connect(db.DB_NAME) as conn:
            await conn.execute("""
                CREATE TABLE menu_items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    parent_id INTEGER,
                    label TEXT NOT NULL,
                    color TEXT NOT NULL DEFAULT 'default',
                    action_type TEXT NOT NULL DEFAULT 'text',
                    response_text TEXT NOT NULL DEFAULT '',
                    action_key TEXT,
                    url TEXT,
                    new_row INTEGER NOT NULL DEFAULT 1,
                    sort_order INTEGER NOT NULL DEFAULT 0,
                    is_active INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
                )
            """)
            await conn.execute("""
                CREATE TABLE bot_texts (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    description TEXT,
                    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
                )
            """)
            v1_items = [
                (None, "🛒 خرید ویژه", "success", "builtin", "", "menu_buy", "", 1, 0, 1),
                (None, "📦 سرویس‌های من", "default", "builtin", "", "menu_my_services", "", 1, 1, 1),
                (None, "♻️ تمدید سرویس", "default", "builtin", "", "menu_renew", "", 0, 2, 1),
                (None, "💰 کیف پول", "primary", "builtin", "", "menu_wallet", "", 1, 3, 1),
                (None, "🎓 آموزش اتصال", "default", "text", "متن آموزش سفارشی", None, "", 1, 4, 1),
                (None, "🆘 پشتیبانی", "default", "text", "متن پشتیبانی سفارشی", None, "", 0, 5, 1),
                (None, "🎁 دعوت دوستان (بونوس)", "default", "builtin", "", "menu_invite", "", 1, 6, 1),
                (None, "🛍 باز کردن فروشگاه (Mini App)", "default", "webapp", "", None, "", 1, 7, 1),
                (None, "🧪 گزینه دلخواه", "emoji_yellow", "text", "متن دلخواه", None, "", 1, 8, 1),
            ]
            await conn.executemany(
                """INSERT INTO menu_items
                   (parent_id, label, color, action_type, response_text, action_key, url, new_row, sort_order, is_active)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                v1_items,
            )
            old_texts = {
                "welcome": "خوش‌آمد سفارشی {first_name}",
                "buy_categories_text": "متن خرید سفارشی",
                "buy_category_header": "دسته {category}:\nانتخاب کن",
                "category_unlimited": "نامحدود ویژه",
                "category_volume": "حجمی ویژه",
                "category_special": "ویژه‌ها",
                "plan_summary_text": "خلاصه {plan_title} / {plan_price} / {balance}",
                "wallet_balance_text": "موجودی: {balance}",
                "invite_text": "دعوت {invite_link}",
                "btn_charge_wallet": "شارژ سریع",
                "btn_back": "بازگشت سفارشی",
            }
            await conn.executemany(
                "INSERT INTO bot_texts (key, value, description) VALUES (?, ?, '')",
                [(k, v) for k, v in old_texts.items()],
            )
            await conn.commit()

        await db.init_db()
        await db.init_db()  # idempotent

        items = await db.get_all_menu_items()
        self.assertEqual(len(items), 20)
        by_label = {i["label"]: i for i in items}
        buy = by_label["🛒 خرید ویژه"]
        self.assertEqual(buy["action_type"], "submenu")
        self.assertEqual(buy["legacy_key"], "menu_buy")
        self.assertEqual(buy["color"], "success")
        self.assertEqual(buy["response_text"], "متن خرید سفارشی")
        self.assertIsNone(buy["action_key"])

        buy_kids = sorted([i for i in items if i["parent_id"] == buy["id"]], key=lambda i: i["sort_order"])
        self.assertEqual([i["label"] for i in buy_kids], ["نامحدود ویژه", "حجمی ویژه", "ویژه‌ها", "🧾 صفحه تأیید خرید"])
        self.assertEqual([i["action_key"] for i in buy_kids[:3]], ["unlimited", "volume", "special"])
        for kid in buy_kids[:3]:
            self.assertEqual(kid["action_type"], "plan_list")
            self.assertEqual(kid["response_text"], "دسته {category_title}:\nانتخاب کن")
        flow = buy_kids[3]
        self.assertEqual(flow["action_type"], "purchase_confirm")
        self.assertEqual(flow["response_text"], "خلاصه {plan_title} / {plan_price} / {balance}")
        flow_kids = sorted([i for i in items if i["parent_id"] == flow["id"]], key=lambda i: i["sort_order"])
        self.assertEqual([i["action_type"] for i in flow_kids],
                         ["confirm_purchase", "wallet_topup", "discount_code", "goto"])
        self.assertEqual([i["label"] for i in flow_kids],
                         ["✅ تایید و پرداخت از کیف پول", "💳 شارژ کیف پول", "🏷 کد تخفیف", "🔙 انصراف"])
        self.assertEqual(flow_kids[3]["action_key"], str(buy["id"]))

        wallet = by_label["💰 کیف پول"]
        self.assertEqual((wallet["action_type"], wallet["legacy_key"], wallet["color"], wallet["response_text"]),
                         ("submenu", "menu_wallet", "primary", "موجودی: {balance}"))
        wallet_kids = [i for i in items if i["parent_id"] == wallet["id"]]
        self.assertEqual(len(wallet_kids), 1)
        self.assertEqual((wallet_kids[0]["label"], wallet_kids[0]["action_type"], wallet_kids[0]["action_key"]),
                         ("شارژ سریع", "builtin", "start_charge"))

        invite = by_label["🎁 دعوت دوستان (بونوس)"]
        self.assertEqual((invite["action_type"], invite["legacy_key"], invite["response_text"]),
                         ("text", "menu_invite", "دعوت {invite_link}"))

        # گزینه‌های کاربر و متن‌های سفارشی دست‌نخورده می‌مانند
        custom = by_label["🧪 گزینه دلخواه"]
        self.assertEqual((custom["color"], custom["response_text"]), ("emoji_yellow", "متن دلخواه"))
        self.assertEqual(await db.get_text("welcome"), "خوش‌آمد سفارشی {first_name}")
        self.assertEqual(await db.get_text("btn_back"), "بازگشت سفارشی")
        # کلیدهای قدیمی حذف شده‌اند
        for key in ["buy_categories_text", "buy_category_header", "category_unlimited",
                    "category_volume", "category_special", "plan_summary_text",
                    "wallet_balance_text", "invite_text", "btn_charge_wallet"]:
            self.assertIsNone(await db.get_text(key), key)
        # مسیرهای قدیمی (legacy_key) به گزینه‌های ارتقایافته اشاره می‌کنند
        self.assertEqual((await db.get_menu_item_by_legacy_key("menu_buy"))["id"], buy["id"])
        self.assertEqual((await db.get_menu_item_by_legacy_key("menu_wallet"))["id"], wallet["id"])
        self.assertEqual((await db.get_menu_item_by_type_key("plan_list", "volume"))["id"], buy_kids[1]["id"])


class ApiTextsUsersOrdersPlansTests(BasePanelTest):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.setup_admin()

    async def test_texts_crud(self):
        res = await self.req("GET", "/texts")
        self.assertEqual(res.status, 200)
        data = await res.json()
        keys = {t["key"]: t for t in data["texts"]}
        self.assertIn("welcome", keys)
        self.assertIn("{first_name}", keys["welcome"]["variables"])
        self.assertIn("{time}", keys["welcome"]["variables"])
        self.assertIn("{first_name}", data["variables"])

        new_text = "سلام {first_name} عزیز 👋\nبه فروشگاه ما خوش آمدی!"
        res = await self.req("PUT", "/texts/welcome", {"value": new_text})
        self.assertEqual(res.status, 200, await res.text())
        self.assertEqual(await db.get_text("welcome"), new_text)

        res = await self.req("PUT", "/texts/welcome", {"value": "   "})
        self.assertEqual(res.status, 400)
        res = await self.req("PUT", "/texts/welcome", {"value": "x" * 5000})
        self.assertEqual(res.status, 400)
        res = await self.req("PUT", "/texts/does_not_exist", {"value": "x"})
        self.assertEqual(res.status, 404)
        res = await self.req("PUT", "/texts/welcome", {"value": 123})
        self.assertEqual(res.status, 400)

    async def test_users_and_transactions_and_plans(self):
        await db.get_or_create_user(1001, "alice", "Alice")
        await db.get_or_create_user(1002, "bob", "Bob")
        await db.update_balance(1001, 50000)
        charge_id = await db.create_transaction(1001, 50000, "charge", "approved")
        purchase_id = await db.create_transaction(1001, 90000, "purchase", "delivered", plan_key="vol_30")

        # کاربران
        res = await self.req("GET", "/users")
        data = await res.json()
        self.assertEqual(data["total"], 2)
        res = await self.req("GET", "/users?q=alice")
        data = await res.json()
        self.assertEqual(data["total"], 1)
        self.assertEqual(data["users"][0]["telegram_id"], 1001)
        res = await self.req("GET", "/users/1001")
        data = await res.json()
        self.assertEqual(data["user"]["username"], "alice")
        self.assertEqual(len(data["transactions"]), 2)
        res = await self.req("GET", "/users/9999")
        self.assertEqual(res.status, 404)

        # مسدودسازی
        res = await self.req("POST", "/users/1001/ban", {"banned": True})
        self.assertEqual(res.status, 200)
        self.assertTrue((await db.get_user(1001))["is_banned"])
        self.assertTrue(self.fake_bot.sent and self.fake_bot.sent[-1]["chat_id"] == 1001)
        res = await self.req("POST", "/users/1001/ban", {"banned": False})
        self.assertEqual(res.status, 200)
        self.assertFalse((await db.get_user(1001))["is_banned"])
        res = await self.req("POST", "/users/1001/ban", {})
        self.assertEqual(res.status, 400)

        # تراکنش‌ها
        res = await self.req("GET", "/transactions")
        data = await res.json()
        self.assertEqual(data["total"], 2)
        res = await self.req("GET", "/transactions?type=purchase")
        data = await res.json()
        self.assertEqual(data["total"], 1)
        self.assertEqual(data["transactions"][0]["plan_title"], "۳۰ گیگابایت")
        res = await self.req("GET", "/transactions?status=approved")
        self.assertEqual((await res.json())["total"], 1)
        res = await self.req("GET", "/transactions?type=evil")
        self.assertEqual(res.status, 400)

        # پلن‌ها
        res = await self.req("GET", "/plans")
        plans = (await res.json())["plans"]
        self.assertEqual(len(plans), 6)
        res = await self.req("POST", "/plans", {
            "plan_key": "vol_60", "title": "۶۰ گیگابایت", "price": 180000,
            "type": "volume", "volume_gb": 60, "users": None,
        })
        self.assertEqual(res.status, 201, await res.text())
        self.assertIsNotNone(await db.get_plan("vol_60"))
        # کلید تکراری
        res = await self.req("POST", "/plans", {
            "plan_key": "vol_60", "title": "تکراری", "price": 1, "type": "volume", "volume_gb": 1,
        })
        self.assertEqual(res.status, 409)
        # اعتبارسنجی
        res = await self.req("POST", "/plans", {
            "plan_key": "bad key!", "title": "x", "price": 1, "type": "volume", "volume_gb": 1,
        })
        self.assertEqual(res.status, 400)
        res = await self.req("POST", "/plans", {
            "plan_key": "neg", "title": "x", "price": -5, "type": "volume", "volume_gb": 1,
        })
        self.assertEqual(res.status, 400)
        res = await self.req("POST", "/plans", {
            "plan_key": "unl_5u", "title": "نامحدود ۵ کاربره", "price": 400000, "type": "unlimited", "users": 5,
        })
        self.assertEqual(res.status, 201)
        # ویرایش
        res = await self.req("PUT", "/plans/vol_60", {
            "title": "۶۰ گیگابایت ویژه", "price": 175000, "type": "volume", "volume_gb": 65,
        })
        self.assertEqual(res.status, 200, await res.text())
        plan = await db.get_plan("vol_60")
        self.assertEqual(plan["title"], "۶۰ گیگابایت ویژه")
        self.assertEqual(plan["price"], 175000)
        self.assertEqual(plan["volume_gb"], 65)
        # حذف
        res = await self.req("DELETE", "/plans/vol_60")
        self.assertEqual(res.status, 200)
        self.assertIsNone(await db.get_plan("vol_60"))
        res = await self.req("DELETE", "/plans/vol_60")
        self.assertEqual(res.status, 404)

        # نمای کلی
        res = await self.req("GET", "/overview")
        stats = await res.json()
        self.assertEqual(stats["total_users"], 2)
        self.assertEqual(stats["successful_purchases"], 1)
        self.assertEqual(stats["successful_charges"], 1)


# ============================================================================
#        شبیه‌سازی کامل ربات: پنل → دیتابیس → منوی واقعی تلگرام (aiogram)
# ============================================================================

_SHARED_DP = None


def get_shared_dispatcher():
    """Dispatcher مشترک تست‌ها (روترها singleton هستند و فقط یک بار attach می‌شوند)"""
    global _SHARED_DP
    if _SHARED_DP is None:
        from handlers import (admin_handlers, common_handlers, custom_volume_handlers,
                              membership_handlers, referral_handlers)
        from middlewares import BanCheckMiddleware, MembershipGateMiddleware
        dp = Dispatcher(storage=MemoryStorage(), events_isolation=SimpleEventIsolation())
        # همان میان‌افزارها و ترتیب main.py
        dp.message.middleware(BanCheckMiddleware())
        dp.callback_query.middleware(BanCheckMiddleware())
        dp.message.outer_middleware(MembershipGateMiddleware())
        dp.callback_query.outer_middleware(MembershipGateMiddleware())
        dp.include_router(common_handlers.router)
        dp.include_router(membership_handlers.router)
        dp.include_router(dynamic_handlers.router)
        dp.include_router(admin_handlers.router)
        dp.include_router(referral_handlers.router)
        dp.include_router(wallet_handlers.router)
        dp.include_router(purchase_handlers.router)
        dp.include_router(custom_volume_handlers.router)
        dp.include_router(trial_handlers.router)
        dp.include_router(user_handlers.router)
        _SHARED_DP = dp
    return _SHARED_DP


class BotReflectionTests(BasePanelTest):
    _shared_dp = None  # سازگاری با کد قبلی؛ Dispatcher واقعی از get_shared_dispatcher می‌آید

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.session = CaptureSession()
        self.tg_bot = Bot(
            token="123456:TEST_TOKEN_FOR_UNIT_TESTS",
            session=self.session,
            default=DefaultBotProperties(parse_mode=ParseMode.HTML),
        )
        self.dp = get_shared_dispatcher()
        self.update_id = 100
        await self.setup_admin()

    async def asyncTearDown(self):
        await self.tg_bot.session.close()
        await super().asyncTearDown()

    # ---------- helpers ----------
    def next_update_id(self):
        self.update_id += 1
        return self.update_id

    async def feed_start(self, user_id=777, first_name="Kasra"):
        update = Update(
            update_id=self.next_update_id(),
            message=Message(
                message_id=1,
                date=datetime.now(),
                chat=Chat(id=user_id, type="private"),
                from_user=User(id=user_id, is_bot=False, first_name=first_name),
                text="/start",
                entities=[MessageEntity(type="bot_command", offset=0, length=6)],
            ),
        )
        await self.dp.feed_update(self.tg_bot, update)
        return self.last_method("SendMessage")

    async def feed_message(self, text, user_id=777, first_name="Kasra"):
        update = Update(
            update_id=self.next_update_id(),
            message=Message(
                message_id=self.next_update_id(),
                date=datetime.now(),
                chat=Chat(id=user_id, type="private"),
                from_user=User(id=user_id, is_bot=False, first_name=first_name),
                text=text,
            ),
        )
        await self.dp.feed_update(self.tg_bot, update)
        return self.last_method()

    async def feed_callback(self, data, user_id=777, first_name="Kasra", message_text="منو"):
        update = Update(
            update_id=self.next_update_id(),
            callback_query=CallbackQuery(
                id=f"cb{self.update_id}",
                from_user=User(id=user_id, is_bot=False, first_name=first_name),
                chat_instance="test-chat-instance",
                data=data,
                message=Message(
                    message_id=10,
                    date=datetime.now(),
                    chat=Chat(id=user_id, type="private"),
                    from_user=User(id=123456, is_bot=True, first_name="VPN Bot"),
                    text=message_text,
                ),
            ),
        )
        await self.dp.feed_update(self.tg_bot, update)
        return self.last_method()

    def last_method(self, name=None):
        for entry in reversed(self.session.methods):
            if name is None or entry["name"] == name:
                return entry
        return None

    def keyboard_rows(self, entry):
        """ردیف‌های کیبورد از payload تلگرامی (dict) — همان چیزی که به Bot API ارسال می‌شود"""
        markup = entry["payload"].get("reply_markup") or {}
        return markup.get("inline_keyboard") or []

    # ---------- tests ----------
    async def menu_items(self):
        res = await self.req("GET", "/menu")
        self.assertEqual(res.status, 200)
        return (await res.json())["items"]

    def flat_buttons(self, entry):
        return [b for r in self.keyboard_rows(entry) for b in r]

    async def test_default_menu_matches_original_bot(self):
        entry = await self.feed_start(first_name="Kasra")
        self.assertIsNotNone(entry)
        text = entry["payload"]["text"]
        self.assertTrue(text.startswith("👋 سلام Kasra عزیز، به ربات فروش VPN خوش آمدید!"))
        self.assertIn("📢 کانال: " + config.CHANNEL_LINK, text)
        self.assertIn("🆘 پشتیبانی: " + config.SUPPORT_USERNAME, text)

        items = await self.menu_items()
        buy = next(i for i in items if i["legacy_key"] == "menu_buy")
        wallet = next(i for i in items if i["legacy_key"] == "menu_wallet")
        tutorial = next(i for i in items if i["label"] == "🎓 آموزش اتصال")
        support = next(i for i in items if i["label"] == "🆘 پشتیبانی")
        invite = next(i for i in items if i["legacy_key"] == "menu_invite")
        vol_cat = next(i for i in items if i["action_type"] == "plan_list" and i["action_key"] == "volume")

        rows = self.keyboard_rows(entry)
        # چیدمان اصلی + دکمه «دریافت تست» (دکمه Mini App بدون WEBAPP_URL پنهان است)
        self.assertEqual([len(r) for r in rows], [1, 2, 1, 2, 1, 1])
        flat = self.flat_buttons(entry)
        self.assertEqual([b["text"] for b in flat], [
            "🛒 خرید سرویس", "📦 سرویس‌های من", "♻️ تمدید سرویس", "💰 کیف پول + شارژ",
            "🎓 آموزش اتصال", "🆘 پشتیبانی", "🎁 دعوت دوستان (بونوس)", "🎁 دریافت تست",
        ])
        self.assertEqual([b["callback_data"] for b in flat], [
            f"dm:{buy['id']}", "menu_my_services", "menu_renew", f"dm:{wallet['id']}",
            f"dm:{tutorial['id']}", f"dm:{support['id']}", f"dm:{invite['id']}", "get_trial",
        ])
        # رنگ پیش‌فرض → هیچ style اضافه‌ای ارسال نمی‌شود
        self.assertTrue(all("style" not in b for b in flat))

        # کلیک روی «آموزش اتصال» (گزینه متنی داینامیک)
        await self.feed_callback(f"dm:{tutorial['id']}")
        edit = self.last_method("EditMessageText")
        self.assertIn("🎓 آموزش نصب و اتصال", edit["payload"]["text"])
        self.assertIn(config.TUTORIAL_LINK, edit["payload"]["text"])
        back_rows = self.keyboard_rows(edit)
        self.assertEqual(len(back_rows), 1)
        self.assertEqual(back_rows[0][0]["text"], "🔙 بازگشت به منوی اصلی")
        self.assertEqual(back_rows[0][0]["callback_data"], "db:0")
        self.assertIsNotNone(self.last_method("AnswerCallbackQuery"))

        # بازگشت به منوی اصلی
        await self.feed_callback("db:0")
        edit = self.last_method("EditMessageText")
        self.assertTrue(edit["payload"]["text"].startswith("👋 سلام Kasra عزیز"))

        # «خرید سرویس» → زیرمنوی دسته‌ها
        await self.feed_callback(f"dm:{buy['id']}")
        edit = self.last_method("EditMessageText")
        self.assertEqual(edit["payload"]["text"], "دسته بندی سرویس مورد نظرت رو انتخاب کن.")
        rows = self.keyboard_rows(edit)
        self.assertEqual([b["text"] for r in rows for b in r], ["نامگذاری", "حجمی", "پیشنهاد ویژه", "🔙 بازگشت"])
        self.assertEqual([len(r) for r in rows], [1, 1, 1, 1])
        self.assertEqual(rows[-1][0]["callback_data"], "db:0")
        cat_callbacks = [r[0]["callback_data"] for r in rows[:3]]
        self.assertEqual(cat_callbacks, [f"dm:{c['id']}" for c in sorted(
            [i for i in items if i["parent_id"] == buy["id"] and i["action_type"] == "plan_list"],
            key=lambda i: i["sort_order"])])

        # دسته «حجمی» → لیست پلن‌های حجمی از جدول plans
        await self.feed_callback(f"dm:{vol_cat['id']}")
        edit = self.last_method("EditMessageText")
        self.assertEqual(edit["payload"]["text"], "دسته‌بندی: حجمی\nیک پلن را انتخاب کنید:")
        rows = self.keyboard_rows(edit)
        self.assertEqual(len(rows), 6)  # ۴ پلن حجمی + حجم دلخواه + بازگشت
        custom_btn = next(i for i in items if i["action_type"] == "custom_volume")
        self.assertEqual([r[0]["callback_data"] for r in rows[:5]],
                         ["plan:vol_30", "plan:vol_40", "plan:vol_50", "plan:vol_100",
                          f"dm:{custom_btn['id']}"])
        self.assertEqual(rows[0][0]["text"], f"۳۰ گیگابایت - 30 روزه - {config.format_toman(90000)}")
        self.assertEqual(rows[4][0]["text"], "📏 حجم دلخواه")
        self.assertEqual(rows[-1][0]["callback_data"], f"db:{buy['id']}")
        self.assertEqual(rows[-1][0]["text"], "🔙 بازگشت")

        # بازگشت از لیست پلن به زیرمنوی خرید
        await self.feed_callback(rows[-1][0]["callback_data"])
        edit = self.last_method("EditMessageText")
        self.assertEqual(edit["payload"]["text"], "دسته بندی سرویس مورد نظرت رو انتخاب کن.")

        # انتخاب پلن → صفحه تأیید خرید (گروه سیستمی) با دکمه تأیید و انصراف
        await self.feed_callback("plan:vol_30")
        edit = self.last_method("EditMessageText")
        self.assertIn("📦 پلن انتخابی: ۳۰ گیگابایت", edit["payload"]["text"])
        self.assertIn(config.format_toman(90000), edit["payload"]["text"])
        self.assertIn(config.format_toman(0), edit["payload"]["text"])
        rows = self.keyboard_rows(edit)
        self.assertEqual([r[0]["text"] for r in rows],
                         ["✅ تایید و پرداخت از کیف پول", "🏷 کد تخفیف", "🔙 انصراف"])
        self.assertRegex(rows[0][0]["callback_data"], r"^confirm_buy:[0-9a-f]{32}$")
        self.assertEqual([r[0]["callback_data"] for r in rows[1:]],
                         ["disc_apply:vol_30", f"cancel_buy:{buy['id']}"])

        # انصراف (goto به خرید) → برگشت به زیرمنوی دسته‌ها
        await self.feed_callback(rows[2][0]["callback_data"])
        edit = self.last_method("EditMessageText")
        self.assertEqual(edit["payload"]["text"], "دسته بندی سرویس مورد نظرت رو انتخاب کن.")
        self.assertEqual(self.keyboard_rows(edit)[-1][0]["callback_data"], "db:0")

        # کیف پول → زیرمنو با موجودی و دکمه شارژ (اکشن داخلی)
        await self.feed_callback(f"dm:{wallet['id']}")
        edit = self.last_method("EditMessageText")
        self.assertEqual(edit["payload"]["text"], f"💰 موجودی فعلی کیف پول شما:\n\n{config.format_toman(0)}")
        rows = self.keyboard_rows(edit)
        self.assertEqual(rows[0][0]["text"], "💳 شارژ کیف پول")
        self.assertEqual(rows[0][0]["callback_data"], "start_charge")
        self.assertEqual(rows[1][0]["callback_data"], "db:0")
        # بازگشت به منوی اصلی
        await self.feed_callback("db:0")
        edit = self.last_method("EditMessageText")
        self.assertTrue(edit["payload"]["text"].startswith("👋 سلام Kasra عزیز"))

        # دعوت دوستان → متن با متغیرهای کاربر و لینک اختصاصی
        await self.feed_callback(f"dm:{invite['id']}")
        edit = self.last_method("EditMessageText")
        self.assertIn("https://t.me/vpn_test_bot?start=ref_777", edit["payload"]["text"])
        self.assertIn("تعداد دعوت موفق شما: 0", edit["payload"]["text"])
        back = self.keyboard_rows(edit)[0][0]
        self.assertEqual((back["text"], back["callback_data"]), ("🔙 بازگشت به منوی اصلی", "db:0"))

        # مسیرهای قدیمی (دکمه‌های پیام‌های قبلی) همان نمای داینامیک را نشان می‌دهند
        await self.feed_callback("menu_buy")
        edit = self.last_method("EditMessageText")
        self.assertEqual(edit["payload"]["text"], "دسته بندی سرویس مورد نظرت رو انتخاب کن.")
        await self.feed_callback("service_cat:volume")
        edit = self.last_method("EditMessageText")
        self.assertEqual(edit["payload"]["text"], "دسته‌بندی: حجمی\nیک پلن را انتخاب کنید:")
        await self.feed_callback("menu_wallet")
        edit = self.last_method("EditMessageText")
        self.assertIn("💰 موجودی فعلی کیف پول شما:", edit["payload"]["text"])
        await self.feed_callback("menu_invite")
        edit = self.last_method("EditMessageText")
        self.assertIn("https://t.me/vpn_test_bot?start=ref_777", edit["payload"]["text"])

    async def test_panel_changes_reflected_live_in_bot_menu(self):
        # 1) افزودن گزینه جدید از پنل (رنگ بومی سبز)
        res = await self.req("POST", "/menu", {
            "parent_id": None, "label": "🚀 خرید ویژه", "color": "success",
            "action_type": "text", "response_text": "پیشنهاد ویژه {first_name}!",
            "new_row": True, "is_active": True,
        })
        self.assertEqual(res.status, 201, await res.text())
        item_id = (await res.json())["item"]["id"]

        entry = await self.feed_start()
        rows = self.keyboard_rows(entry)
        flat = [b for r in rows for b in r]
        btn = next(b for b in flat if b.get("callback_data") == f"dm:{item_id}")
        self.assertEqual(btn["text"], "🚀 خرید ویژه")
        if menu_service.native_style_supported():
            self.assertEqual(btn.get("style"), "success")
        else:
            self.assertEqual(btn["text"], "🟢 🚀 خرید ویژه")

        # 2) کلیک → متن پاسخ
        await self.feed_callback(f"dm:{item_id}", first_name="Sara")
        edit = self.last_method("EditMessageText")
        self.assertEqual(edit["payload"]["text"], "پیشنهاد ویژه Sara!")
        self.assertEqual(self.keyboard_rows(edit)[0][0]["callback_data"], "db:0")

        # 3) ویرایش متن و تغییر رنگ به ایموجی
        res = await self.req("PUT", f"/menu/{item_id}", {
            "parent_id": None, "label": "🚀 خرید ویژه", "color": "emoji_yellow",
            "action_type": "text", "response_text": "متن ویرایش‌شده برای {first_name}",
            "new_row": True, "is_active": True,
        })
        self.assertEqual(res.status, 200)
        await self.feed_callback(f"dm:{item_id}", first_name="Sara")
        edit = self.last_method("EditMessageText")
        self.assertEqual(edit["payload"]["text"], "متن ویرایش‌شده برای Sara")
        # منوی اصلی: برچسب با پیشوند ایموجی زرد و بدون style
        entry = await self.feed_start()
        flat = [b for r in self.keyboard_rows(entry) for b in r]
        btn = next(b for b in flat if b.get("callback_data") == f"dm:{item_id}")
        self.assertEqual(btn["text"], "🟡 🚀 خرید ویژه")
        self.assertNotIn("style", btn)

        # 4) تغییر رنگ به قرمز بومی (اگر پشتیبانی شود)
        res = await self.req("PUT", f"/menu/{item_id}", {
            "parent_id": None, "label": "🚀 خرید ویژه", "color": "danger",
            "action_type": "text", "response_text": "متن ویرایش‌شده",
            "new_row": True, "is_active": True,
        })
        self.assertEqual(res.status, 200)
        entry = await self.feed_start()
        flat = [b for r in self.keyboard_rows(entry) for b in r]
        btn = next(b for b in flat if b.get("callback_data") == f"dm:{item_id}")
        if menu_service.native_style_enabled():
            self.assertEqual(btn.get("style"), "danger")
            self.assertEqual(btn["text"], "🚀 خرید ویژه")
        else:
            self.assertEqual(btn["text"], "🔴 🚀 خرید ویژه")

        # با غیرفعال‌کردن استایل بومی، باید به ایموجی برگردد
        config.USE_NATIVE_BUTTON_STYLE = False
        try:
            entry = await self.feed_start()
            flat = [b for r in self.keyboard_rows(entry) for b in r]
            btn = next(b for b in flat if b.get("callback_data") == f"dm:{item_id}")
            self.assertEqual(btn["text"], "🔴 🚀 خرید ویژه")
            self.assertNotIn("style", btn)
        finally:
            config.USE_NATIVE_BUTTON_STYLE = True

        # 5) جابه‌جایی ترتیب: انتقال به بالای منو
        res = await self.req("GET", "/menu")
        items = (await res.json())["items"]
        root_ids = [i["id"] for i in sorted(items, key=lambda i: i["sort_order"]) if i["parent_id"] is None]
        new_order = [item_id] + [i for i in root_ids if i != item_id]
        res = await self.req("POST", "/menu/reorder", {"parent_id": None, "ids": new_order})
        self.assertEqual(res.status, 200)
        entry = await self.feed_start()
        rows = self.keyboard_rows(entry)
        self.assertEqual(rows[0][0]["callback_data"], f"dm:{item_id}")
        self.assertEqual(len(rows[1]), 1)  # دکمه «خرید سرویس» که حالا سطر جدیدی شروع می‌کند

        # 6) غیرفعال‌سازی → از منو حذف می‌شود و کلیک روی آن خطا می‌دهد
        res = await self.req("PUT", f"/menu/{item_id}", {
            "parent_id": None, "label": "🚀 خرید ویژه", "color": "danger",
            "action_type": "text", "response_text": "x", "new_row": True, "is_active": False,
        })
        self.assertEqual(res.status, 200)
        entry = await self.feed_start()
        flat = [b for r in self.keyboard_rows(entry) for b in r]
        self.assertFalse(any(b.get("callback_data") == f"dm:{item_id}" for b in flat))
        await self.feed_callback(f"dm:{item_id}")
        answer = self.last_method("AnswerCallbackQuery")
        self.assertTrue(answer["method"].show_alert)
        self.assertEqual(answer["method"].text, "این گزینه دیگر در دسترس نیست.")

        # 7) فعال‌سازی مجدد و حذف → دیگر در منو نیست
        res = await self.req("PUT", f"/menu/{item_id}", {
            "parent_id": None, "label": "🚀 خرید ویژه", "color": "danger",
            "action_type": "text", "response_text": "x", "new_row": True, "is_active": True,
        })
        self.assertEqual(res.status, 200)
        res = await self.req("DELETE", f"/menu/{item_id}")
        self.assertEqual(res.status, 200)
        entry = await self.feed_start()
        flat = [b for r in self.keyboard_rows(entry) for b in r]
        self.assertFalse(any(b.get("callback_data") == f"dm:{item_id}" for b in flat))

    async def test_submenu_created_in_panel_navigation_in_bot(self):
        res = await self.req("POST", "/menu", {
            "parent_id": None, "label": "📚 راهنما", "color": "primary",
            "action_type": "submenu", "response_text": "یکی از موضوعات را انتخاب کنید:",
            "new_row": True, "is_active": True,
        })
        self.assertEqual(res.status, 201, await res.text())
        sub_id = (await res.json())["item"]["id"]
        res = await self.req("POST", "/menu", {
            "parent_id": sub_id, "label": "🔧 نصب", "color": "default",
            "action_type": "text", "response_text": "راهنمای نصب {first_name}",
            "new_row": True, "is_active": True,
        })
        self.assertEqual(res.status, 201, await res.text())
        child1 = (await res.json())["item"]["id"]
        res = await self.req("POST", "/menu", {
            "parent_id": sub_id, "label": "📱 اندروید", "color": "emoji_green",
            "action_type": "text", "response_text": "راهنمای اندروید",
            "new_row": False, "is_active": True,
        })
        self.assertEqual(res.status, 201, await res.text())
        child2 = (await res.json())["item"]["id"]

        # منوی اصلی شامل دکمه زیرمنو
        entry = await self.feed_start()
        flat = [b for r in self.keyboard_rows(entry) for b in r]
        btn = next(b for b in flat if b.get("callback_data") == f"dm:{sub_id}")
        self.assertEqual(btn["text"], "📚 راهنما")

        # باز کردن زیرمنو
        await self.feed_callback(f"dm:{sub_id}")
        edit = self.last_method("EditMessageText")
        self.assertEqual(edit["payload"]["text"], "یکی از موضوعات را انتخاب کنید:")
        rows = self.keyboard_rows(edit)
        self.assertEqual(len(rows), 2)
        self.assertEqual([b["text"] for b in rows[0]], ["🔧 نصب", "🟢 📱 اندروید"])
        self.assertEqual([b["callback_data"] for b in rows[0]], [f"dm:{child1}", f"dm:{child2}"])
        self.assertEqual(rows[1][0]["text"], "🔙 بازگشت")
        self.assertEqual(rows[1][0]["callback_data"], "db:0")

        # کلیک روی فرزند → متن با دکمه بازگشت به زیرمنو
        await self.feed_callback(f"dm:{child1}", first_name="Ali")
        edit = self.last_method("EditMessageText")
        self.assertEqual(edit["payload"]["text"], "راهنمای نصب Ali")
        back = self.keyboard_rows(edit)[0][0]
        self.assertEqual(back["callback_data"], f"db:{sub_id}")

        # بازگشت به زیرمنو
        await self.feed_callback(back["callback_data"])
        edit = self.last_method("EditMessageText")
        self.assertEqual(edit["payload"]["text"], "یکی از موضوعات را انتخاب کنید:")
        self.assertEqual(self.keyboard_rows(edit)[0][0]["callback_data"], f"dm:{child1}")

    async def test_full_menu_tree_edit_reflected_in_bot(self):
        items = await self.menu_items()
        buy = next(i for i in items if i["legacy_key"] == "menu_buy")
        wallet = next(i for i in items if i["legacy_key"] == "menu_wallet")
        vol_cat = next(i for i in items if i["action_type"] == "plan_list" and i["action_key"] == "volume")
        flow = next(i for i in items if i["action_type"] == "purchase_confirm")
        confirm = next(i for i in items if i["action_type"] == "confirm_purchase")
        discount = next(i for i in items if i["parent_id"] == flow["id"] and i["action_type"] == "discount_code")
        topup = next(i for i in items if i["parent_id"] == flow["id"] and i["action_type"] == "wallet_topup")
        cancel = next(i for i in items if i["parent_id"] == flow["id"] and i["action_type"] == "goto")

        # 1) افزودن زیردکمه به «خرید سرویس» (سطح ۲)، زیرِ آن زیرمنوی دیگر (سطح ۳) و فرزند متنی (سطح ۴)
        res = await self.req("POST", "/menu", {
            "parent_id": buy["id"], "label": "🔥 پیشنهاد امروز", "color": "emoji_yellow",
            "action_type": "submenu", "response_text": "زیرمنوی ویژه",
            "new_row": True, "is_active": True,
        })
        self.assertEqual(res.status, 201, await res.text())
        sub_a = (await res.json())["item"]["id"]
        res = await self.req("POST", "/menu", {
            "parent_id": sub_a, "label": "📚 راهنمای ویژه", "color": "default",
            "action_type": "submenu", "response_text": "سطح سوم",
            "new_row": True, "is_active": True,
        })
        self.assertEqual(res.status, 201, await res.text())
        sub_b = (await res.json())["item"]["id"]
        res = await self.req("POST", "/menu", {
            "parent_id": sub_b, "label": "⭐️ پلن طلایی", "color": "default",
            "action_type": "text", "response_text": "متن سطح چهارم برای {first_name}",
            "new_row": True, "is_active": True,
        })
        self.assertEqual(res.status, 201, await res.text())
        leaf_c = (await res.json())["item"]["id"]

        # در ربات: منوی اصلی → خرید → سطح ۲ → سطح ۳ → سطح ۴ و بازگشت در هر سطح
        await self.feed_start(first_name="Kasra")
        main_flat = self.flat_buttons(self.last_method("SendMessage"))
        buy_btn = next(b for b in main_flat if b["callback_data"] == f"dm:{buy['id']}")
        await self.feed_callback(buy_btn["callback_data"])
        edit = self.last_method("EditMessageText")
        unlim = next(i for i in items if i["action_type"] == "plan_list" and i["action_key"] == "unlimited")
        spec = next(i for i in items if i["action_type"] == "plan_list" and i["action_key"] == "special")
        buy_callbacks = [r[0]["callback_data"] for r in self.keyboard_rows(edit)]
        self.assertEqual(buy_callbacks, [
            f"dm:{unlim['id']}",
            f"dm:{vol_cat['id']}",
            f"dm:{spec['id']}",
            f"dm:{sub_a}", "db:0",
        ])
        self.assertIn("🟡 🔥 پیشنهاد امروز", [r[0]["text"] for r in self.keyboard_rows(edit)])

        await self.feed_callback(f"dm:{sub_a}", first_name="Kasra")
        edit = self.last_method("EditMessageText")
        self.assertEqual(edit["payload"]["text"], "زیرمنوی ویژه")
        rows = self.keyboard_rows(edit)
        self.assertEqual(rows[0][0]["callback_data"], f"dm:{sub_b}")
        self.assertEqual((rows[1][0]["text"], rows[1][0]["callback_data"]), ("🔙 بازگشت", f"db:{buy['id']}"))

        await self.feed_callback(f"dm:{sub_b}", first_name="Kasra")
        edit = self.last_method("EditMessageText")
        self.assertEqual(edit["payload"]["text"], "سطح سوم")
        rows = self.keyboard_rows(edit)
        self.assertEqual(rows[0][0]["callback_data"], f"dm:{leaf_c}")
        self.assertEqual(rows[1][0]["callback_data"], f"db:{sub_a}")

        await self.feed_callback(f"dm:{leaf_c}", first_name="Kasra")
        edit = self.last_method("EditMessageText")
        self.assertEqual(edit["payload"]["text"], "متن سطح چهارم برای Kasra")
        back_c = self.keyboard_rows(edit)[0][0]
        self.assertEqual((back_c["text"], back_c["callback_data"]), ("🔙 بازگشت", f"db:{sub_b}"))

        # بازگشت زنجیره‌ای: سطح ۴ → ۳ → ۲ → خرید → منوی اصلی
        await self.feed_callback(f"db:{sub_b}")
        edit = self.last_method("EditMessageText")
        self.assertEqual(edit["payload"]["text"], "سطح سوم")
        self.assertEqual(self.keyboard_rows(edit)[0][0]["callback_data"], f"dm:{leaf_c}")
        await self.feed_callback(f"db:{sub_a}")
        edit = self.last_method("EditMessageText")
        self.assertEqual(edit["payload"]["text"], "زیرمنوی ویژه")
        self.assertEqual(self.keyboard_rows(edit)[0][0]["callback_data"], f"dm:{sub_b}")
        await self.feed_callback(f"db:{buy['id']}")
        edit = self.last_method("EditMessageText")
        self.assertEqual(edit["payload"]["text"], "دسته بندی سرویس مورد نظرت رو انتخاب کن.")
        self.assertIn(f"dm:{sub_a}", [r[0]["callback_data"] for r in self.keyboard_rows(edit)])
        await self.feed_callback("db:0")
        edit = self.last_method("EditMessageText")
        self.assertTrue(edit["payload"]["text"].startswith("👋 سلام Kasra عزیز"))

        # 2) تغییر نام زیرگزینه موجود «حجمی» + رنگ + متن سرصفحه
        res = await self.req("PUT", f"/menu/{vol_cat['id']}", {
            "parent_id": buy["id"], "label": "📊 حجمی ویژه", "color": "success",
            "action_type": "plan_list", "action_key": "volume",
            "response_text": "پلن‌های {category_title}:",
            "new_row": True, "is_active": True,
        })
        self.assertEqual(res.status, 200, await res.text())
        await self.feed_callback(f"dm:{buy['id']}")
        edit = self.last_method("EditMessageText")
        vol_btn = next(b for r in self.keyboard_rows(edit) for b in r if b.get("callback_data") == f"dm:{vol_cat['id']}")
        if menu_service.native_style_enabled():
            self.assertEqual((vol_btn["text"], vol_btn.get("style")), ("📊 حجمی ویژه", "success"))
        else:
            self.assertEqual(vol_btn["text"], "🟢 📊 حجمی ویژه")
        await self.feed_callback(f"dm:{vol_cat['id']}")
        edit = self.last_method("EditMessageText")
        self.assertEqual(edit["payload"]["text"], "پلن‌های 📊 حجمی ویژه:")
        self.assertEqual(self.keyboard_rows(edit)[0][0]["callback_data"], "plan:vol_30")
        self.assertEqual(self.keyboard_rows(edit)[-1][0]["callback_data"], f"db:{buy['id']}")

        # 3) جابه‌جایی ترتیب زیرگزینه‌ها (reorder) و تأثیر در ربات
        new_order = [sub_a, vol_cat["id"], unlim["id"], spec["id"], flow["id"]]
        res = await self.req("POST", "/menu/reorder", {"parent_id": buy["id"], "ids": new_order})
        self.assertEqual(res.status, 200, await res.text())
        await self.feed_callback(f"dm:{buy['id']}")
        edit = self.last_method("EditMessageText")
        self.assertEqual([r[0]["callback_data"] for r in self.keyboard_rows(edit)[:-1]],
                         [f"dm:{sub_a}", f"dm:{vol_cat['id']}", f"dm:{unlim['id']}", f"dm:{spec['id']}"])
        # برگرداندن ترتیب به حالت قبل
        res = await self.req("POST", "/menu/reorder", {"parent_id": buy["id"], "ids": [
            vol_cat["id"], unlim["id"], spec["id"], sub_a, flow["id"]]})
        self.assertEqual(res.status, 200)
        await self.feed_callback(f"dm:{buy['id']}")
        edit = self.last_method("EditMessageText")
        self.assertEqual([r[0]["callback_data"] for r in self.keyboard_rows(edit)[:-1]],
                         [f"dm:{vol_cat['id']}", f"dm:{unlim['id']}", f"dm:{spec['id']}", f"dm:{sub_a}"])

        # 4) حذف زیرمنوی جدید (آبشاری: سطح ۲ + ۳ + ۴) و ناپدید شدن آن در ربات
        res = await self.req("DELETE", f"/menu/{sub_a}")
        self.assertEqual(res.status, 200, await res.text())
        self.assertEqual((await res.json())["deleted"], 3)
        await self.feed_callback(f"dm:{buy['id']}")
        edit = self.last_method("EditMessageText")
        self.assertNotIn(f"dm:{sub_a}", [b.get("callback_data") for b in self.flat_buttons(edit)])
        self.assertEqual([r[0]["callback_data"] for r in self.keyboard_rows(edit)[:-1]],
                         [f"dm:{vol_cat['id']}", f"dm:{unlim['id']}", f"dm:{spec['id']}"])
        # کلیک روی دکمه حذف‌شده در پیام قدیمی → پیام خطای مناسب
        await self.feed_callback(f"dm:{sub_a}")
        answer = self.last_method("AnswerCallbackQuery")
        self.assertTrue(answer["method"].show_alert)
        self.assertEqual(answer["method"].text, "این گزینه دیگر در دسترس نیست.")

        # 5) جابه‌جایی یک دکمه به والد دیگر (move to another parent)
        res = await self.req("POST", "/menu", {
            "parent_id": buy["id"], "label": "📄 یادداشت خرید", "color": "default",
            "action_type": "text", "response_text": "یادداشت", "new_row": True, "is_active": True,
        })
        self.assertEqual(res.status, 201)
        note_id = (await res.json())["item"]["id"]
        res = await self.req("PUT", f"/menu/{note_id}", {
            "parent_id": wallet["id"], "label": "📄 یادداشت خرید", "color": "default",
            "action_type": "text", "response_text": "یادداشت", "new_row": True, "is_active": True,
        })
        self.assertEqual(res.status, 200, await res.text())
        await self.feed_callback(f"dm:{wallet['id']}")
        edit = self.last_method("EditMessageText")
        self.assertIn(f"dm:{note_id}", [b.get("callback_data") for b in self.flat_buttons(edit)])
        await self.feed_callback(f"dm:{buy['id']}")
        edit = self.last_method("EditMessageText")
        self.assertNotIn(f"dm:{note_id}", [b.get("callback_data") for b in self.flat_buttons(edit)])
        res = await self.req("DELETE", f"/menu/{note_id}")
        self.assertEqual(res.status, 200)

        # 6) صفحه تأیید خرید: تغییر نام/رنگ دکمه تأیید، ترتیب، دکمه اضافه و محافظت‌ها
        res = await self.req("PUT", f"/menu/{confirm['id']}", {
            "parent_id": flow["id"], "label": "✅ پرداخت نهایی", "color": "success",
            "action_type": "confirm_purchase", "response_text": "", "action_key": None,
            "url": "", "new_row": True, "is_active": True,
        })
        self.assertEqual(res.status, 200, await res.text())
        # غیرفعال‌کردن تنها دکمه تأیید فعال مجاز نیست
        res = await self.req("PUT", f"/menu/{confirm['id']}", {
            "parent_id": flow["id"], "label": "✅ پرداخت نهایی", "color": "success",
            "action_type": "confirm_purchase", "response_text": "", "action_key": None,
            "url": "", "new_row": True, "is_active": False,
        })
        self.assertEqual(res.status, 400)
        # تغییر نوع/حذف تنها دکمه تأیید و حذف گروه سیستمی/زیرمنوی خرید مسدود است
        res = await self.req("PUT", f"/menu/{confirm['id']}", {
            "parent_id": flow["id"], "label": "x", "color": "default",
            "action_type": "text", "response_text": "x", "new_row": True, "is_active": True,
        })
        self.assertEqual(res.status, 400)
        res = await self.req("DELETE", f"/menu/{confirm['id']}")
        self.assertEqual(res.status, 400)
        res = await self.req("DELETE", f"/menu/{flow['id']}")
        self.assertEqual(res.status, 400)
        res = await self.req("DELETE", f"/menu/{buy['id']}")
        self.assertEqual(res.status, 400)

        res = await self.req("PUT", f"/menu/{cancel['id']}", {
            "parent_id": flow["id"], "label": "🔙 بازگشت به خرید", "color": "danger",
            "action_type": "goto", "action_key": str(buy["id"]), "response_text": "",
            "url": "", "new_row": True, "is_active": True,
        })
        self.assertEqual(res.status, 200, await res.text())
        res = await self.req("POST", "/menu/reorder", {
            "parent_id": flow["id"],
            "ids": [cancel["id"], confirm["id"], discount["id"], topup["id"]],
        })
        self.assertEqual(res.status, 200, await res.text())
        res = await self.req("POST", "/menu", {
            "parent_id": flow["id"], "label": "📞 تماس با پشتیبانی", "color": "default",
            "action_type": "text", "response_text": "پشتیبانی: {support}", "new_row": True, "is_active": True,
        })
        self.assertEqual(res.status, 201, await res.text())
        extra_id = (await res.json())["item"]["id"]

        await self.feed_start(first_name="Kasra")
        await self.feed_callback("plan:vol_30")
        edit = self.last_method("EditMessageText")
        self.assertIn("📦 پلن انتخابی: ۳۰ گیگابایت", edit["payload"]["text"])
        rows = self.keyboard_rows(edit)
        # ترتیب ذخیره‌شده در پنل: انصراف، تأیید، کد تخفیف، دکمه اضافه (شارژ کیف پول در حالت موجودی کافی پنهان است)
        self.assertEqual(len(rows), 4)
        self.assertRegex(rows[1][0]["callback_data"], r"^confirm_buy:[0-9a-f]{32}$")
        self.assertEqual([r[0]["callback_data"] for r in rows[:1] + rows[2:]],
                         [f"cancel_buy:{buy['id']}", "disc_apply:vol_30", f"dm:{extra_id}"])
        if menu_service.native_style_enabled():
            self.assertEqual((rows[1][0]["text"], rows[1][0].get("style")), ("✅ پرداخت نهایی", "success"))
            self.assertEqual((rows[0][0]["text"], rows[0][0].get("style")), ("🔙 بازگشت به خرید", "danger"))
        else:
            self.assertEqual(rows[1][0]["text"], "🟢 ✅ پرداخت نهایی")
            self.assertEqual(rows[0][0]["text"], "🔴 🔙 بازگشت به خرید")
        # دکمه اضافه‌شده به صفحه تأیید خرید کار می‌کند و بازگشت آن به زیرمنوی خرید است
        await self.feed_callback(f"dm:{extra_id}", first_name="Kasra")
        edit = self.last_method("EditMessageText")
        self.assertEqual(edit["payload"]["text"], f"پشتیبانی: {config.SUPPORT_USERNAME}")
        back = self.keyboard_rows(edit)[0][0]
        self.assertEqual((back["text"], back["callback_data"]), ("🔙 بازگشت", f"db:{buy['id']}"))
        # انصراف (goto) به زیرمنوی خرید برمی‌گردد
        await self.feed_callback(f"dm:{buy['id']}")
        edit = self.last_method("EditMessageText")
        self.assertEqual(edit["payload"]["text"], "دسته بندی سرویس مورد نظرت رو انتخاب کن.")
        res = await self.req("DELETE", f"/menu/{extra_id}")
        self.assertEqual(res.status, 200)

    async def test_shortage_discount_buttons_custom_labels_colors_order_and_disable_in_bot(self):
        items = await self.menu_items()
        buy = next(i for i in items if i["legacy_key"] == "menu_buy")
        flow = next(i for i in items if i["action_type"] == "purchase_confirm")
        confirm = next(i for i in items if i["parent_id"] == flow["id"] and i["action_type"] == "confirm_purchase")
        topup = next(i for i in items if i["parent_id"] == flow["id"] and i["action_type"] == "wallet_topup")
        discount = next(i for i in items if i["parent_id"] == flow["id"] and i["action_type"] == "discount_code")
        cancel = next(i for i in items if i["parent_id"] == flow["id"] and i["action_type"] == "goto")

        # متای پیش‌نمایش زنده باید متن کمبود و برچسب حذف کد را از همان منبع بدهد
        res = await self.req("GET", "/meta")
        meta = await res.json()
        type_keys = {t["key"] for t in meta["action_types"]}
        self.assertIn("discount_code", type_keys)
        self.assertIn("wallet_topup", type_keys)
        self.assertEqual(meta["preview_shortage_text"],
                         await menu_service.get_template("purchase_shortage_text"))
        self.assertEqual(meta["preview_btn_remove_discount"],
                         await menu_service.get_template("btn_remove_discount"))

        await db.create_discount_code("TEST10", "TEST10", 10, 5, 1, None, None, True)

        res = await self.req("PUT", f"/menu/{discount['id']}", {
            "parent_id": flow["id"], "label": "🎟 کد ویژه", "color": "success",
            "action_type": "discount_code", "response_text": "🚫 حذف ویژه",
            "action_key": None, "url": "", "new_row": True, "is_active": True,
        })
        self.assertEqual(res.status, 200, await res.text())
        res = await self.req("PUT", f"/menu/{topup['id']}", {
            "parent_id": flow["id"], "label": "➕ افزایش موجودی", "color": "danger",
            "action_type": "wallet_topup", "response_text": "",
            "action_key": None, "url": "", "new_row": True, "is_active": True,
        })
        self.assertEqual(res.status, 200, await res.text())

        await self.feed_start(first_name="Kasra")
        await self.feed_callback("plan:vol_30")
        rows = self.keyboard_rows(self.last_method("EditMessageText"))
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0][0]["text"], "✅ تایید و پرداخت از کیف پول")
        self.assertEqual(rows[1][0]["text"], menu_service.decorate_label("🎟 کد ویژه", "success"))
        self.assertEqual(rows[1][0]["callback_data"], "disc_apply:vol_30")
        self.assertEqual(rows[2][0]["text"], "🔙 انصراف")
        self.assertEqual(rows[2][0]["callback_data"], f"cancel_buy:{buy['id']}")
        if menu_service.native_style_enabled():
            self.assertEqual(rows[1][0].get("style"), "success")
        # شارژ کمبود در حالت موجودی کافی پنهان است
        self.assertNotIn("➕ افزایش موجودی", [r[0]["text"] for r in rows])

        # اعمال کد تخفیف → برچسب حذف کد سفارشی از همان آیتم منو
        await self.feed_callback(rows[1][0]["callback_data"], first_name="Kasra")
        await self.feed_message("TEST10", first_name="Kasra")
        quote_rows = self.keyboard_rows(self.last_method("EditMessageText"))
        self.assertEqual(quote_rows[1][0]["text"],
                         menu_service.decorate_label("🚫 حذف ویژه", "success"))
        self.assertEqual(quote_rows[1][0]["callback_data"], "disc_remove:vol_30")
        await self.feed_callback(quote_rows[1][0]["callback_data"], first_name="Kasra")
        quote_rows = self.keyboard_rows(self.last_method("EditMessageText"))
        self.assertEqual(quote_rows[1][0]["callback_data"], "disc_apply:vol_30")

        # کمبود موجودی (موجودی صفر): شارژ و کد تخفیف با برچسب/رنگ/ترتیب ذخیره‌شده
        confirm_cb = next(b["callback_data"] for r in quote_rows for b in r
                          if b.get("callback_data", "").startswith("confirm_buy:"))
        await self.feed_callback(confirm_cb, first_name="Kasra")
        shortage_rows = self.keyboard_rows(self.last_method("EditMessageText"))
        self.assertEqual([r[0]["text"] for r in shortage_rows], [
            menu_service.decorate_label("➕ افزایش موجودی", "danger"),
            menu_service.decorate_label("🎟 کد ویژه", "success"),
            "🔙 انصراف",
        ])
        self.assertRegex(shortage_rows[0][0]["callback_data"], r"^topup_buy:\d+$")
        self.assertEqual(shortage_rows[1][0]["callback_data"], "disc_apply:vol_30")
        if menu_service.native_style_enabled():
            self.assertEqual(shortage_rows[0][0].get("style"), "danger")
            self.assertEqual(shortage_rows[1][0].get("style"), "success")

        # جابه‌جایی دکمه کد تخفیف با دکمه‌های up/down؛ ربات همان ترتیب را رعایت می‌کند
        res = await self.req("POST", f"/menu/{discount['id']}/move", {"direction": "up"})
        self.assertEqual(res.status, 200, await res.text())
        # ترتیب فرزندان: confirm, discount, topup, cancel → در کمبود: discount, topup, cancel
        await self.feed_callback("plan:vol_30", first_name="Kasra")
        normal_rows = self.keyboard_rows(self.last_method("EditMessageText"))
        self.assertEqual([r[0]["callback_data"] for r in normal_rows[1:]],
                         ["disc_apply:vol_30", f"cancel_buy:{buy['id']}"])
        confirm_cb = next(b["callback_data"] for r in normal_rows for b in r
                          if b.get("callback_data", "").startswith("confirm_buy:"))
        await self.feed_callback(confirm_cb, first_name="Kasra")
        shortage_rows = self.keyboard_rows(self.last_method("EditMessageText"))
        self.assertEqual([r[0]["callback_data"] for r in shortage_rows[:2]],
                         ["disc_apply:vol_30", shortage_rows[1][0]["callback_data"]])
        self.assertEqual([r[0]["text"] for r in shortage_rows], [
            menu_service.decorate_label("🎟 کد ویژه", "success"),
            menu_service.decorate_label("➕ افزایش موجودی", "danger"),
            "🔙 انصراف",
        ])
        res = await self.req("POST", f"/menu/{discount['id']}/move", {"direction": "up"})
        self.assertEqual(res.status, 200, await res.text())
        # ترتیب: discount, confirm, topup, cancel → در حالت عادی: discount, confirm, cancel
        await self.feed_callback("plan:vol_30", first_name="Kasra")
        normal_rows = self.keyboard_rows(self.last_method("EditMessageText"))
        self.assertEqual([r[0]["callback_data"] for r in normal_rows[:2]],
                         ["disc_apply:vol_30", next(b["callback_data"] for r in normal_rows for b in r
                                                    if b.get("callback_data", "").startswith("confirm_buy:"))])
        self.assertEqual(normal_rows[0][0]["text"], menu_service.decorate_label("🎟 کد ویژه", "success"))
        # بازگرداندن ترتیب پیش‌فرض با down
        for _ in range(2):
            res = await self.req("POST", f"/menu/{discount['id']}/move", {"direction": "down"})
            self.assertEqual(res.status, 200, await res.text())

        # غیرفعال‌کردن کد تخفیف → در هر دو حالت از ربات حذف می‌شود
        res = await self.req("PUT", f"/menu/{discount['id']}", {
            "parent_id": flow["id"], "label": "🎟 کد ویژه", "color": "success",
            "action_type": "discount_code", "response_text": "🚫 حذف ویژه",
            "action_key": None, "url": "", "new_row": True, "is_active": False,
        })
        self.assertEqual(res.status, 200, await res.text())
        await self.feed_callback("plan:vol_30", first_name="Kasra")
        normal_rows = self.keyboard_rows(self.last_method("EditMessageText"))
        self.assertEqual([r[0]["text"] for r in normal_rows],
                         ["✅ تایید و پرداخت از کیف پول", "🔙 انصراف"])
        self.assertNotIn("disc_apply:vol_30",
                         [b.get("callback_data") for r in normal_rows for b in r])
        confirm_cb = next(b["callback_data"] for r in normal_rows for b in r
                          if b.get("callback_data", "").startswith("confirm_buy:"))
        await self.feed_callback(confirm_cb, first_name="Kasra")
        shortage_rows = self.keyboard_rows(self.last_method("EditMessageText"))
        self.assertEqual([r[0]["text"] for r in shortage_rows],
                         [menu_service.decorate_label("➕ افزایش موجودی", "danger"), "🔙 انصراف"])

    async def test_dynamic_texts_and_plans_reflected_in_bot(self):
        # ویرایش پیام خوش‌آمد از پنل
        res = await self.req("PUT", "/texts/welcome", {"value": "سلام {first_name}! 🎉 امروز {date} است."})
        self.assertEqual(res.status, 200)
        entry = await self.feed_start(first_name="Mina")
        today = datetime.now().strftime("%Y/%m/%d")
        self.assertEqual(entry["payload"]["text"], f"سلام Mina! 🎉 امروز {today} است.")

        # متن پاسخ گزینه «پشتیبانی» از بخش منو ویرایش می‌شود و بلافاصله در ربات اعمال می‌گردد
        res = await self.req("GET", "/menu")
        items = (await res.json())["items"]
        support_item = next(i for i in items if i["label"] == "🆘 پشتیبانی")
        res = await self.req("PUT", f"/menu/{support_item['id']}", {
            "parent_id": None, "label": "🆘 پشتیبانی", "color": "default",
            "action_type": "text", "response_text": "پشتیبانی جدید: {support}",
            "new_row": False, "is_active": True,
        })
        self.assertEqual(res.status, 200, await res.text())
        await self.feed_callback(f"dm:{support_item['id']}")
        edit = self.last_method("EditMessageText")
        self.assertEqual(edit["payload"]["text"], f"پشتیبانی جدید: {config.SUPPORT_USERNAME}")

        # ویرایش پلن از پنل و کلیک روی همان پلن در ربات
        res = await self.req("PUT", "/plans/vol_30", {
            "title": "۳۰ گیگابایت طلایی", "price": 111000, "type": "volume", "volume_gb": 30,
        })
        self.assertEqual(res.status, 200)
        await self.feed_callback("plan:vol_30")
        edit = self.last_method("EditMessageText")
        self.assertIn("📦 پلن انتخابی: ۳۰ گیگابایت طلایی", edit["payload"]["text"])
        self.assertIn(config.format_toman(111000), edit["payload"]["text"])

    async def test_help_command_and_webapp_button(self):
        update = Update(
            update_id=self.next_update_id(),
            message=Message(
                message_id=2, date=datetime.now(), chat=Chat(id=777, type="private"),
                from_user=User(id=777, is_bot=False, first_name="Reza"),
                text="/help",
                entities=[MessageEntity(type="bot_command", offset=0, length=5)],
            ),
        )
        await self.dp.feed_update(self.tg_bot, update)
        entry = self.last_method("SendMessage")
        self.assertIn("🆘 راهنمای ربات", entry["payload"]["text"])

        # با تنظیم WEBAPP_URL دکمه وب‌اپ ظاهر می‌شود و نسخه داینامیک آن قابل ویرایش است
        config.WEBAPP_URL = "https://vpn.example.com/"
        entry = await self.feed_start()
        rows = self.keyboard_rows(entry)
        webapp_btn = next(
            b for r in rows for b in r if "web_app" in b
        )
        self.assertEqual(webapp_btn["text"], "🛍 باز کردن فروشگاه (Mini App)")
        self.assertEqual(webapp_btn["web_app"]["url"], "https://vpn.example.com/")

        # تغییر لینک وب‌اپ از پنل
        res = await self.req("GET", "/menu")
        webapp_item = next(i for i in (await res.json())["items"] if i["action_type"] == "webapp")
        res = await self.req("PUT", f"/menu/{webapp_item['id']}", {
            "parent_id": None, "label": "🛍 فروشگاه جدید", "color": "primary",
            "action_type": "webapp", "url": "https://shop.example.com/app",
            "new_row": True, "is_active": True,
        })
        self.assertEqual(res.status, 200, await res.text())
        entry = await self.feed_start()
        webapp_btn = next(b for r in self.keyboard_rows(entry) for b in r if "web_app" in b)
        self.assertEqual(webapp_btn["text"], "🛍 فروشگاه جدید")
        self.assertEqual(webapp_btn["web_app"]["url"], "https://shop.example.com/app")
        if menu_service.native_style_supported():
            self.assertEqual(webapp_btn.get("style"), "primary")


if __name__ == "__main__":
    unittest.main()

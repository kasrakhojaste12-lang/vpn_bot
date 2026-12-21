# -*- coding: utf-8 -*-
"""
تست‌های یکپارچه‌سازی پنل PasarGuard (کلاینت API، جریان provision خودکار،
تنظیمات پنل وب، ویرایش پلن با مدت اعتبار، و دکمه‌های ادمین در ربات)

اجرا:
    python -m unittest discover -s tests -v

برای تست‌ها یک سرور Mock محلی PasarGuard (tests/mock_pasarguard.py) اجرا می‌شود؛
هیچ اتصالی به پنل واقعی یا تلگرام واقعی انجام نمی‌شود.
"""
from __future__ import annotations

import asyncio
import json
import time
import unittest
from types import SimpleNamespace

import aiosqlite
import config
import database as db
import menu_service
import pasarguard
import provisioning
from callback_data import ApprovePurchaseCallback, RetryProvisioningCallback
from keyboards import admin_kb
from handlers import purchase_handlers
import filters
from tests.mock_pasarguard import MockPasarguardServer, MockPanelState

try:
    from .test_admin_panel import BasePanelTest
except ImportError:  # اجرا به‌صورت مستقیم
    from test_admin_panel import BasePanelTest

GB = 1024 ** 3


# ============================================================================
#                              تست‌های کلاینت API
# ============================================================================

class PasarguardClientTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = MockPasarguardServer()
        await self.server.start()
        self.state = self.server.state
        pasarguard.reset_token_cache()

    async def asyncTearDown(self):
        pasarguard.reset_token_cache()
        await self.server.stop()

    def make_cfg(self, **overrides) -> pasarguard.PanelConfig:
        values = {
            "url": self.server.url,
            "api_key": self.state.api_key,
            "auth_mode": "api_key",
            "timeout": 5,
        }
        values.update(overrides)
        return pasarguard.PanelConfig(**values)

    def make_client(self, retries=2, backoff_base=0.0, **cfg_overrides) -> pasarguard.PasarGuardClient:
        return pasarguard.PasarGuardClient(
            self.make_cfg(**cfg_overrides), backoff_base=backoff_base, retries=retries
        )

    def api_requests(self, method=None, path_prefix=None):
        result = []
        for entry in self.state.requests:
            if not entry["path"].startswith("/api/"):
                continue
            if method and entry["method"] != method:
                continue
            if path_prefix and not entry["path"].startswith(path_prefix):
                continue
            result.append(entry)
        return result

    async def test_api_key_auth_groups_and_connection(self):
        client = self.make_client()
        groups = await client.list_groups()
        self.assertEqual(len(groups), 3)
        self.assertEqual({g["id"] for g in groups}, {1, 2, 3})
        # هر سه گروه mock: دو فعال و یک غیرفعال → تشخیص خودکار باید خطا بدهد
        with self.assertRaises(pasarguard.PasarGuardConfigError):
            await client.resolve_group_ids()
        self.assertEqual(await client.resolve_group_ids([1]), [1])
        configured_client = self.make_client(group_ids=[1, 2])
        self.assertEqual(await configured_client.resolve_group_ids(), [1, 2])
        inbounds = await client.list_inbounds()
        self.assertEqual(len(inbounds), 3)

        result = await client.test_connection()
        self.assertTrue(result["ok"])
        self.assertEqual(result["admin_username"], "paneladmin")
        self.assertEqual(result["auth_mode"], "api_key")
        self.assertEqual(len(result["groups"]), 3)

        # احراز هویت فقط با X-Api-Key انجام شده، نه توکن
        self.assertEqual(self.api_requests("POST", "/api/admin/token"), [])
        admin_reqs = self.api_requests("GET", "/api/admin")
        self.assertTrue(admin_reqs)
        self.assertTrue(all(r["auth"]["api_key"] and r["auth"]["api_key_valid"] for r in admin_reqs))

    async def test_auto_group_selection_single_enabled_group(self):
        self.state.groups = [
            {"id": 7, "name": "OnlyOne", "inbound_tags": ["vless-tcp"], "is_disabled": False, "total_users": 0},
            {"id": 8, "name": "Disabled", "inbound_tags": ["vmess"], "is_disabled": True, "total_users": 0},
        ]
        client = self.make_client()
        self.assertEqual(await client.resolve_group_ids(), [7])

    async def test_password_token_auth_cache_and_refresh(self):
        cfg = self.make_cfg(
            api_key="", username=self.state.admin_username,
            password=self.state.admin_password, auth_mode="password",
        )
        client = pasarguard.PasarGuardClient(cfg, backoff_base=0.0, retries=1)
        with self.assertLogs("pasarguard", level="INFO") as logs:
            result = await client.test_connection()
        self.assertTrue(result["ok"])
        self.assertEqual(result["auth_mode"], "password")
        self.assertEqual(result["admin_username"], "paneladmin")
        logs_text = "\n".join(logs.output)
        self.assertNotIn(self.state.admin_password, logs_text)
        self.assertNotIn("mock.jwt.token", logs_text)
        token_reqs = self.api_requests("POST", "/api/admin/token")
        self.assertEqual(len(token_reqs), 1)
        admin_reqs = self.api_requests("GET", "/api/admin")
        self.assertTrue(admin_reqs[-1]["auth"]["bearer_valid"])

        # استفاده مجدد از توکن کش‌شده (بدون درخواست توکن جدید)
        await client.list_groups()
        self.assertEqual(len(self.api_requests("POST", "/api/admin/token")), 1)

        # انقضای توکن → 401 → تازه‌سازی خودکار و تکرار موفق درخواست
        self.state.expire_tokens()
        groups = await client.list_groups()
        self.assertEqual(len(groups), 3)
        self.assertEqual(len(self.api_requests("POST", "/api/admin/token")), 2)
        group_reqs = self.api_requests("GET", "/api/groups")
        self.assertEqual(group_reqs[-2]["status"], 401)
        self.assertEqual(group_reqs[-1]["status"], 200)
        self.assertTrue(group_reqs[-1]["auth"]["bearer_valid"])

    async def test_wrong_credentials_raise_auth_error_without_leaking_secrets(self):
        bad_pass = "VerySecretWrongPassword!"
        cfg = self.make_cfg(
            api_key="", username=self.state.admin_username,
            password=bad_pass, auth_mode="password",
        )
        client = pasarguard.PasarGuardClient(cfg, backoff_base=0.0, retries=0)
        with self.assertLogs("pasarguard", level="INFO") as logs:
            with self.assertRaises(pasarguard.PasarGuardAuthError):
                await client.get_current_admin()
        self.assertNotIn(bad_pass, "\n".join(logs.output))

        bad_key_client = self.make_client(api_key="pg_key_wrongwrongwrongwrong")
        with self.assertRaises(pasarguard.PasarGuardAuthError):
            await bad_key_client.get_current_admin()

    async def test_user_crud_reset_disable_and_subscription(self):
        client = self.make_client(group_ids=[1])
        now = int(time.time())
        expire = now + 30 * 86400
        created = await client.create_user(
            "tg500_1", data_limit=30 * GB, expire=expire, note="order #1 tg 500"
        )
        self.assertEqual(created["username"], "tg500_1")
        self.assertEqual(created["data_limit"], 30 * GB)
        self.assertEqual(created["status"], "active")
        self.assertEqual(created["group_ids"], [1])
        self.assertEqual(provisioning.parse_panel_expire(created["expire"]), expire)
        self.assertIn("/sub/", created["subscription_url"])

        create_req = self.api_requests("POST", "/api/user")[0]
        sent_body = json.loads(create_req["body"])
        self.assertEqual(sent_body["username"], "tg500_1")
        self.assertEqual(sent_body["data_limit"], 30 * GB)
        self.assertEqual(sent_body["expire"], expire)
        self.assertEqual(sent_body["group_ids"], [1])
        self.assertEqual(sent_body["data_limit_reset_strategy"], "no_reset")
        self.assertEqual(sent_body["status"], "active")
        self.assertTrue(create_req["auth"]["api_key_valid"])

        # نام کاربری تکراری → 409
        with self.assertRaises(pasarguard.PasarGuardError) as ctx:
            await client.create_user("tg500_1", data_limit=1, expire=0)
        self.assertEqual(ctx.exception.status, 409)

        # لینک اشتراک + لینک‌های خام
        links = await client.get_subscription_links("tg500_1")
        self.assertTrue(links["subscription_url"].startswith(self.server.url + "/sub/"))
        self.assertEqual(len(links["config_links"]), 2)
        self.assertTrue(links["config_links"][0].startswith("vless://"))
        self.assertTrue(links["config_links"][1].startswith("trojan://"))

        # ویرایش حجم/انقضا
        new_expire = now + 60 * 86400
        modified = await client.modify_user("tg500_1", data_limit=60 * GB, expire=new_expire)
        self.assertEqual(modified["data_limit"], 60 * GB)
        self.assertEqual(provisioning.parse_panel_expire(modified["expire"]), new_expire)
        # PUT بدون فیلد، مقادیر را تغییر نمی‌دهد
        unchanged = await client.modify_user("tg500_1")
        self.assertEqual(unchanged["data_limit"], 60 * GB)
        self.assertEqual(provisioning.parse_panel_expire(unchanged["expire"]), new_expire)

        # صفر کردن مصرف
        self.state.users["tg500_1"]["used_traffic"] = 1234567
        reset = await client.reset_usage("tg500_1")
        self.assertEqual(reset["used_traffic"], 0)
        self.assertEqual(self.state.users["tg500_1"]["used_traffic"], 0)

        # غیرفعال/فعال‌سازی
        disabled = await client.set_disabled("tg500_1", True)
        self.assertEqual(disabled["status"], "disabled")
        self.assertEqual((await client.get_user("tg500_1"))["status"], "disabled")
        enabled = await client.set_disabled("tg500_1", False)
        self.assertEqual(enabled["status"], "active")

        # حذف و 404
        await client.delete_user("tg500_1")
        self.assertNotIn("tg500_1", self.state.users)
        with self.assertRaises(pasarguard.PasarGuardNotFound):
            await client.get_user("tg500_1")
        with self.assertRaises(pasarguard.PasarGuardNotFound):
            await client.delete_user("tg500_1")

    async def test_relative_subscription_url_and_unlimited_fields(self):
        self.state.relative_subscription_url = True
        client = self.make_client(group_ids=[2])
        created = await client.create_user("tg500_2", data_limit=0, expire=0)
        self.assertIsNone(created["expire"])
        self.assertEqual(provisioning.parse_panel_expire(created["expire"]), 0)
        self.assertEqual(created["data_limit"], 0)
        links = await client.get_subscription_links(user=created)
        self.assertTrue(links["subscription_url"].startswith(self.server.url + "/sub/"))
        self.assertEqual(len(links["config_links"]), 2)

        # خام غیرفعال → best-effort خالی، بدون خطا
        self.state.raw_links_enabled = False
        links2 = await client.get_subscription_links("tg500_2")
        self.assertEqual(links2["config_links"], [])

    async def test_retries_on_transient_error_and_unavailable(self):
        client = self.make_client(retries=2, backoff_base=0.001)
        self.state.fail_api_requests = 1
        groups = await client.list_groups()
        self.assertEqual(len(groups), 3)
        reqs = self.api_requests("GET", "/api/groups")
        self.assertEqual([r["status"] for r in reqs], [503, 200])

        # خطای پایدار → بعد از retries+1 تلاش، PasarGuardUnavailable
        self.state.requests.clear()
        self.state.fail_api_requests = 10
        with self.assertRaises(pasarguard.PasarGuardUnavailable):
            await client.list_groups()
        self.assertEqual(len(self.api_requests("GET", "/api/groups")), 3)
        self.state.fail_api_requests = 0

        # قطعی کامل سرویس
        self.state.outage = True
        with self.assertRaises(pasarguard.PasarGuardUnavailable):
            await client.create_user("tg500_3", data_limit=1, expire=0)
        self.state.outage = False

    async def test_config_validation(self):
        self.assertFalse(pasarguard.PanelConfig().configured)
        with self.assertRaises(pasarguard.PasarGuardConfigError):
            pasarguard.PasarGuardClient(pasarguard.PanelConfig(url="", api_key="pg_key_abcdefgh"))
        with self.assertRaises(pasarguard.PasarGuardConfigError):
            pasarguard.PasarGuardClient(pasarguard.PanelConfig(url="ftp://panel", api_key="pg_key_abcdefgh"))
        with self.assertRaises(pasarguard.PasarGuardConfigError):
            pasarguard.PasarGuardClient(pasarguard.PanelConfig(url="http://panel", auth_mode="api_key"))
        with self.assertRaises(pasarguard.PasarGuardConfigError):
            pasarguard.PasarGuardClient(pasarguard.PanelConfig(url="http://panel", auth_mode="password", username="a"))
        # auto: کلید API اولویت دارد، در غیر این صورت password
        cfg = pasarguard.PanelConfig(url="http://panel", api_key="pg_key_abcdefgh", auth_mode="auto")
        self.assertEqual(cfg.effective_auth_mode, "api_key")
        self.assertTrue(cfg.configured)
        cfg2 = pasarguard.PanelConfig(url="http://panel", auth_mode="auto")
        self.assertEqual(cfg2.effective_auth_mode, "password")
        self.assertFalse(cfg2.configured)

    async def test_unreachable_server(self):
        temp = MockPasarguardServer()
        await temp.start()
        dead_url = temp.url
        await temp.stop()
        cfg = pasarguard.PanelConfig(url=dead_url, api_key=self.state.api_key, auth_mode="api_key", timeout=2)
        client = pasarguard.PasarGuardClient(cfg, backoff_base=0.0, retries=0)
        with self.assertRaises(pasarguard.PasarGuardUnavailable):
            await client.get_current_admin()


# ============================================================================
#                    تست‌های جریان Provision (پنل + پنل وب + ربات)
# ============================================================================

class PasarguardProvisioningTests(BasePanelTest):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.mock = MockPasarguardServer()
        await self.mock.start()
        self.state = self.mock.state
        self._old_admin_ids = config.ADMIN_IDS
        config.ADMIN_IDS = [900001]
        config.PANEL_URL = self.mock.url
        config.PANEL_API_KEY = self.state.api_key
        config.PANEL_AUTH_MODE = "api_key"
        config.PANEL_GROUP_IDS = [1]
        config.PANEL_HTTP_BACKOFF_SECONDS = 0.0
        config.PANEL_RETRY_BASE_SECONDS = 60
        config.PANEL_MAX_AUTO_ATTEMPTS = 8
        config.PANEL_RETRY_INTERVAL_SECONDS = 0
        pasarguard.reset_token_cache()
        await self.setup_admin()

    async def asyncTearDown(self):
        pasarguard.reset_token_cache()
        config.ADMIN_IDS = self._old_admin_ids
        await self.mock.stop()
        await super().asyncTearDown()

    # ---------- helpers ----------
    async def make_plan(self, key="pg_vol12", title="تست ۱۲ گیگ", volume_gb=12,
                        duration_days=15, price=50000, plan_type="volume", users=None):
        payload = {
            "plan_key": key, "title": title, "price": price, "type": plan_type,
            "volume_gb": volume_gb, "users": users, "duration_days": duration_days,
        }
        res = await self.req("POST", "/plans", payload)
        self.assertEqual(res.status, 201, await res.text())
        return key

    async def make_purchase(self, user_id=2001, plan_key="pg_vol12", first_name="Ali"):
        await db.get_or_create_user(user_id, f"u{user_id}", first_name)
        tx_id = await db.create_transaction(user_id, 50000, "purchase", "awaiting_delivery", plan_key=plan_key)
        return tx_id

    def panel_username(self, user_id, tx_id):
        return f"tg{user_id}_{tx_id}"

    def customer_messages(self, user_id):
        return [m for m in self.fake_bot.sent if m["chat_id"] == user_id]

    def customer_photos(self, user_id):
        return [p for p in self.fake_bot.photos if p["chat_id"] == user_id]

    def admin_messages(self):
        return [m for m in self.fake_bot.sent if m["chat_id"] == 900001]

    async def test_approve_creates_panel_user_and_delivers(self):
        await self.make_plan(key="pg_vol12", title="تست ۱۲ گیگ", volume_gb=12, duration_days=15)
        tx_id = await self.make_purchase(user_id=2001, plan_key="pg_vol12", first_name="Ali")
        username = self.panel_username(2001, tx_id)
        self.assertEqual(self.state.users, {})

        before = int(time.time())
        res = await self.req("POST", f"/orders/{tx_id}/approve", {})
        after = int(time.time())
        self.assertEqual(res.status, 200, await res.text())
        data = await res.json()
        self.assertTrue(data["ok"], data)
        self.assertEqual(data["result"]["status"], "provisioned")
        self.assertEqual(data["result"]["action"], "create")
        self.assertEqual(data["result"]["panel_username"], username)
        self.assertEqual(data["transaction"]["status"], "provisioned")

        # کاربر پنل با نام tg<uid>_<order_id>، حجم دقیق به بایت، انقضا و گروه درست
        self.assertIn(username, self.state.users)
        panel_user = self.state.users[username]
        self.assertEqual(panel_user["data_limit"], 12 * GB)
        self.assertEqual(panel_user["group_ids"], [1])
        self.assertEqual(panel_user["status"], "active")
        self.assertIsNotNone(panel_user["expire"])
        sent_expire = provisioning.parse_panel_expire(panel_user["expire"])
        self.assertGreaterEqual(sent_expire, before + 15 * 86400)
        self.assertLessEqual(sent_expire, after + 15 * 86400)

        create_reqs = [r for r in self.state.requests if r["method"] == "POST" and r["path"] == "/api/user"]
        self.assertEqual(len(create_reqs), 1)
        body = json.loads(create_reqs[0]["body"])
        self.assertEqual(body["username"], username)
        self.assertEqual(body["data_limit"], 12 * GB)
        self.assertEqual(body["group_ids"], [1])
        self.assertEqual(body["expire"], sent_expire)

        # نگاشت در دیتابیس ربات
        tx = await db.get_transaction(tx_id)
        self.assertEqual(tx["status"], "provisioned")
        record = await db.get_service_by_transaction(tx_id)
        self.assertEqual(record["status"], "provisioned")
        self.assertEqual(record["applied"], 1)
        self.assertEqual(record["panel_username"], username)
        self.assertEqual(record["user_id"], 2001)
        self.assertEqual(record["data_limit_bytes"], 12 * GB)
        self.assertEqual(record["expire_at"], sent_expire)
        sub_url = record["subscription_url"]
        self.assertTrue(sub_url.startswith(self.mock.url + "/sub/"))
        stored_links = json.loads(record["config_links"])
        self.assertEqual(len(stored_links), 2)
        self.assertTrue(stored_links[0].startswith("vless://"))

        # پیام «در حال آماده‌سازی» و سپس عکس QR با کپشن حاوی لینک اشتراک
        pending_text = await menu_service.text("provisioning_pending_text")
        customer_msgs = self.customer_messages(2001)
        self.assertIn(pending_text, [m["text"] for m in customer_msgs])
        photos = self.customer_photos(2001)
        self.assertEqual(len(photos), 1)
        self.assertTrue(photos[0]["data"].startswith(b"\x89PNG"))
        self.assertEqual(photos[0]["filename"], "config_qr.png")
        caption = photos[0]["caption"]
        self.assertIn(sub_url, caption)
        self.assertIn(f"<code>{sub_url}</code>", caption)  # لینک قابل کپی تک‌لمسی
        self.assertIn("تست ۱۲ گیگ", caption)
        self.assertIn("12 گیگابایت", caption)

        # اطلاع موفقیت به ادمین
        admin_msgs = self.admin_messages()
        self.assertTrue(any("با موفقیت" in m["text"] and username in m["text"] for m in admin_msgs))

        # نمایش در پنل وب: ستون‌های provisioning در لیست تراکنش‌ها + داشبورد
        res = await self.req("GET", "/transactions?type=purchase")
        self.assertEqual(res.status, 200)
        tx_row = next(t for t in (await res.json())["transactions"] if t["id"] == tx_id)
        self.assertEqual(tx_row["status"], "provisioned")
        self.assertEqual(tx_row["provisioning_status"], "provisioned")
        self.assertEqual(tx_row["panel_username"], username)
        self.assertTrue(tx_row["subscription_url"].startswith(self.mock.url))
        stats = await (await self.req("GET", "/overview")).json()
        self.assertEqual(stats["successful_purchases"], 1)
        self.assertEqual(stats["failed_purchases"], 0)

    async def test_double_approve_is_idempotent(self):
        await self.make_plan(key="pg_vol12", volume_gb=12, duration_days=15)
        tx_id = await self.make_purchase(user_id=2101)
        username = self.panel_username(2101, tx_id)

        r1, r2 = await asyncio.gather(
            self.req("POST", f"/orders/{tx_id}/approve", {}),
            self.req("POST", f"/orders/{tx_id}/approve", {}),
        )
        self.assertEqual(sorted([r1.status, r2.status]), [200, 409])
        ok_res = r1 if r1.status == 200 else r2
        ok_data = await ok_res.json()
        self.assertTrue(ok_data["ok"])

        # تایید مجدد بعد از موفقیت نیز رد می‌شود
        res3 = await self.req("POST", f"/orders/{tx_id}/approve", {})
        self.assertEqual(res3.status, 409)

        self.assertEqual(list(self.state.users.keys()), [username])
        create_reqs = [r for r in self.state.requests if r["method"] == "POST" and r["path"] == "/api/user"]
        self.assertEqual(len(create_reqs), 1)
        self.assertEqual(len(self.customer_photos(2101)), 1)
        self.assertEqual((await db.get_transaction(tx_id))["status"], "provisioned")

    async def test_invalid_order_actions_rejected(self):
        await self.make_plan(key="pg_vol12", volume_gb=12, duration_days=15)
        tx_id = await self.make_purchase(user_id=2102)
        # تلاش مجدد برای سفارش در انتظار تایید مجاز نیست
        res = await self.req("POST", f"/orders/{tx_id}/retry", {})
        self.assertEqual(res.status, 409)
        # سفارش ناموجود
        res = await self.req("POST", "/orders/999999/approve", {})
        self.assertEqual(res.status, 409)
        res = await self.req("POST", "/orders/999999/retry", {})
        self.assertEqual(res.status, 409)
        # تراکنش شارژ قابل provision نیست
        charge_id = await db.create_transaction(2102, 10000, "charge", "pending")
        res = await self.req("POST", f"/orders/{charge_id}/approve", {})
        self.assertEqual(res.status, 409)
        self.assertEqual(self.state.users, {})

    async def test_panel_outage_failure_pending_message_and_manual_retry(self):
        await self.make_plan(key="pg_vol12", volume_gb=12, duration_days=15)
        tx_id = await self.make_purchase(user_id=2201)
        username = self.panel_username(2201, tx_id)
        pending_text = await menu_service.text("provisioning_pending_text")
        self.state.outage = True

        res = await self.req("POST", f"/orders/{tx_id}/approve", {})
        self.assertEqual(res.status, 200, await res.text())
        data = await res.json()
        self.assertFalse(data["ok"])
        self.assertEqual(data["result"]["status"], "failed")
        self.assertIn("ناموفق", data["message"])
        self.assertEqual(data["transaction"]["status"], "failed")

        # نه کاربری ساخته شده، نه سفارش تحویل شده
        self.assertEqual(self.state.users, {})
        self.assertEqual(self.customer_photos(2201), [])

        record = await db.get_service_by_transaction(tx_id)
        self.assertEqual(record["status"], "failed")
        self.assertEqual(record["panel_username"], username)
        self.assertEqual(record["attempts"], 1)
        self.assertTrue(record["last_error"])
        self.assertGreater(record["next_retry_at"], int(time.time()))

        # مشتری فقط یک بار پیام «در حال آماده‌سازی» گرفته است
        pending_msgs = [m for m in self.customer_messages(2201) if m["text"] == pending_text]
        self.assertEqual(len(pending_msgs), 1)

        # اطلاع خطا به ادمین همراه کیبورد تلاش مجدد
        fail_msgs = [m for m in self.admin_messages() if "ناموفق" in m["text"]]
        self.assertEqual(len(fail_msgs), 1)
        markup = fail_msgs[0]["kwargs"].get("reply_markup")
        self.assertIsNotNone(markup)
        self.assertEqual(
            markup.inline_keyboard[0][0].callback_data,
            RetryProvisioningCallback(tx_id=tx_id).pack(),
        )

        # وضعیت در لیست تراکنش‌های پنل وب
        res = await self.req("GET", "/transactions?type=purchase&status=failed")
        self.assertEqual(res.status, 200)
        rows = (await res.json())["transactions"]
        row = next(t for t in rows if t["id"] == tx_id)
        self.assertEqual(row["provisioning_status"], "failed")
        self.assertEqual(row["provisioning_attempts"], 1)
        self.assertTrue(row["provisioning_error"])
        stats = await (await self.req("GET", "/overview")).json()
        self.assertEqual(stats["failed_purchases"], 1)

        # برقراری پنل و تلاش مجدد دستی (یک کلیک از پنل وب)
        self.state.outage = False
        res = await self.req("POST", f"/orders/{tx_id}/retry", {})
        self.assertEqual(res.status, 200, await res.text())
        data = await res.json()
        self.assertTrue(data["ok"], data)
        self.assertEqual(data["result"]["status"], "provisioned")
        self.assertIn(username, self.state.users)
        self.assertEqual((await db.get_transaction(tx_id))["status"], "provisioned")
        self.assertEqual(len(self.customer_photos(2201)), 1)
        # پیام «در حال آماده‌سازی» دوباره ارسال نمی‌شود
        pending_msgs = [m for m in self.customer_messages(2201) if m["text"] == pending_text]
        self.assertEqual(len(pending_msgs), 1)
        self.assertTrue(any("با موفقیت" in m["text"] for m in self.admin_messages()))

    async def test_auto_retry_recovers_failed_order(self):
        await self.make_plan(key="pg_vol12", volume_gb=12, duration_days=15)
        tx_id = await self.make_purchase(user_id=2202)
        self.state.outage = True
        res = await self.req("POST", f"/orders/{tx_id}/approve", {})
        self.assertEqual(res.status, 200)
        self.assertFalse((await res.json())["ok"])
        record = await db.get_service_by_transaction(tx_id)
        self.assertEqual(record["attempts"], 1)
        due_at = int(record["next_retry_at"])
        self.assertGreaterEqual(due_at, int(time.time()) + 55)

        # قبل از سررسید چیزی تلاش نمی‌شود
        early = await provisioning.auto_retry_failed(self.fake_bot, now=int(time.time()))
        self.assertEqual(early["attempted"], 0)

        # هنوز پنل قطع است → تلاش دوم ناموفق، بدون ارسال دوباره پیام موقت به مشتری
        pending_text = await menu_service.text("provisioning_pending_text")
        during = await provisioning.auto_retry_failed(self.fake_bot, now=due_at + 1)
        self.assertEqual(during["attempted"], 1)
        self.assertEqual(during["succeeded"], 0)
        record = await db.get_service_by_transaction(tx_id)
        self.assertEqual(record["attempts"], 2)
        self.assertGreater(record["next_retry_at"], due_at)
        pending_msgs = [m for m in self.customer_messages(2202) if m["text"] == pending_text]
        self.assertEqual(len(pending_msgs), 1)

        # پنل برمی‌گردد → دور بعدی خودکار موفق است
        self.state.outage = False
        recovered_at = int(record["next_retry_at"]) + 1
        ok = await provisioning.auto_retry_failed(self.fake_bot, now=recovered_at)
        self.assertEqual(ok["attempted"], 1)
        self.assertEqual(ok["succeeded"], 1)
        self.assertEqual((await db.get_transaction(tx_id))["status"], "provisioned")
        self.assertIn(self.panel_username(2202, tx_id), self.state.users)
        self.assertEqual(len(self.customer_photos(2202)), 1)

    async def test_max_auto_attempts_limits_auto_but_not_manual_retry(self):
        await self.make_plan(key="pg_vol12", volume_gb=12, duration_days=15)
        tx_id = await self.make_purchase(user_id=2203)
        config.PANEL_MAX_AUTO_ATTEMPTS = 1
        self.state.outage = True
        res = await self.req("POST", f"/orders/{tx_id}/approve", {})
        self.assertFalse((await res.json())["ok"])
        record = await db.get_service_by_transaction(tx_id)
        self.assertEqual(record["attempts"], 1)

        self.state.outage = False
        auto = await provisioning.auto_retry_failed(self.fake_bot, now=int(time.time()) + 100000)
        self.assertEqual(auto["attempted"], 0)
        self.assertEqual((await db.get_transaction(tx_id))["status"], "failed")

        # تلاش دستی محدودیت ندارد
        res = await self.req("POST", f"/orders/{tx_id}/retry", {})
        self.assertEqual(res.status, 200)
        self.assertTrue((await res.json())["ok"])
        self.assertEqual((await db.get_transaction(tx_id))["status"], "provisioned")

    async def test_stale_approved_lock_is_recovered_by_auto_retry(self):
        await self.make_plan(key="pg_vol12", volume_gb=12, duration_days=15)
        tx_id = await self.make_purchase(user_id=2204)
        username = self.panel_username(2204, tx_id)
        # شبیه‌سازی کرش وسط پردازش: سفارش در وضعیت approved گیر کرده و رکورد قدیمی است
        await db.claim_transaction(tx_id, "purchase", "awaiting_delivery", "approved")
        await db.get_or_create_service_record(tx_id, 2204, username)
        async with aiosqlite.connect(db.DB_NAME) as conn:
            await conn.execute(
                "UPDATE provisioned_services SET updated_at = '2000-01-01 00:00:00' WHERE transaction_id = ?",
                (tx_id,),
            )
            await conn.commit()

        res = await provisioning.auto_retry_failed(self.fake_bot, now=int(time.time()) + 1000)
        self.assertEqual(res["recovered"], 1)
        self.assertEqual(res["attempted"], 1)
        self.assertEqual(res["succeeded"], 1)
        self.assertEqual((await db.get_transaction(tx_id))["status"], "provisioned")
        self.assertIn(username, self.state.users)
        self.assertEqual(len(self.customer_photos(2204)), 1)

    async def test_extension_rule_for_active_existing_service(self):
        await self.make_plan(key="ext10", title="۱۰ گیگ ۱۰ روزه", volume_gb=10, duration_days=10)
        await self.make_plan(key="ext20", title="۲۰ گیگ ۵ روزه", volume_gb=20, duration_days=5)
        await self.make_plan(key="unl0", title="نامحدود", volume_gb=None,
                             duration_days=None, plan_type="unlimited", users=5)
        user_id = 2301
        await db.get_or_create_user(user_id, "extuser", "Ext")

        # سفارش ۱: ساخت کاربر جدید
        tx1 = await db.create_transaction(user_id, 50000, "purchase", "awaiting_delivery", plan_key="ext10")
        res = await self.req("POST", f"/orders/{tx1}/approve", {})
        self.assertEqual(res.status, 200)
        data = await res.json()
        self.assertTrue(data["ok"], data)
        self.assertEqual(data["result"]["action"], "create")
        name1 = self.panel_username(user_id, tx1)
        self.assertEqual(data["result"]["panel_username"], name1)
        u1 = self.state.users[name1]
        self.assertEqual(u1["data_limit"], 10 * GB)
        expire1 = provisioning.parse_panel_expire(u1["expire"])
        sub1 = data["result"]["subscription_url"]

        # سفارش ۲: کاربر فعال دارد → همان کاربر پنل تمدید/شارژ حجم می‌شود
        tx2 = await db.create_transaction(user_id, 80000, "purchase", "awaiting_delivery", plan_key="ext20")
        res = await self.req("POST", f"/orders/{tx2}/approve", {})
        self.assertEqual(res.status, 200, await res.text())
        data2 = await res.json()
        self.assertTrue(data2["ok"], data2)
        self.assertEqual(data2["result"]["action"], "extend")
        self.assertEqual(data2["result"]["panel_username"], name1)
        self.assertEqual(data2["result"]["subscription_url"], sub1)
        self.assertEqual(list(self.state.users.keys()), [name1])
        u2 = self.state.users[name1]
        self.assertEqual(u2["data_limit"], 30 * GB)
        expire2 = provisioning.parse_panel_expire(u2["expire"])
        self.assertEqual(expire2, expire1 + 5 * 86400)
        rec2 = await db.get_service_by_transaction(tx2)
        self.assertEqual(rec2["action"], "extend")
        self.assertEqual(rec2["panel_username"], name1)
        self.assertEqual(rec2["data_limit_bytes"], 30 * GB)
        self.assertEqual(rec2["expire_at"], expire2)
        self.assertEqual(rec2["status"], "provisioned")

        # سفارش ۳ (نامحدود و بدون مدت): حجم نامحدود می‌شود، انقضا تغییر نمی‌کند
        tx3 = await db.create_transaction(user_id, 90000, "purchase", "awaiting_delivery", plan_key="unl0")
        res = await self.req("POST", f"/orders/{tx3}/approve", {})
        data3 = await res.json()
        self.assertTrue(data3["ok"], data3)
        self.assertEqual(data3["result"]["action"], "extend")
        u3 = self.state.users[name1]
        self.assertEqual(u3["data_limit"], 0)
        self.assertEqual(provisioning.parse_panel_expire(u3["expire"]), expire2)

        # سفارش ۴: سرویس فعلی نامحدود است → حجم همچنان نامحدود، انقضا ۱۰ روز اضافه
        tx4 = await db.create_transaction(user_id, 50000, "purchase", "awaiting_delivery", plan_key="ext10")
        res = await self.req("POST", f"/orders/{tx4}/approve", {})
        data4 = await res.json()
        self.assertTrue(data4["ok"], data4)
        self.assertEqual(data4["result"]["action"], "extend")
        u4 = self.state.users[name1]
        self.assertEqual(u4["data_limit"], 0)
        expire4 = provisioning.parse_panel_expire(u4["expire"])
        self.assertEqual(expire4, expire2 + 10 * 86400)

        # سفارش ۵: سرویس قبلی غیرفعال است → کاربر جدید ساخته می‌شود
        self.state.users[name1]["status"] = "disabled"
        tx5 = await db.create_transaction(user_id, 50000, "purchase", "awaiting_delivery", plan_key="ext10")
        before5 = int(time.time())
        res = await self.req("POST", f"/orders/{tx5}/approve", {})
        data5 = await res.json()
        self.assertTrue(data5["ok"], data5)
        self.assertEqual(data5["result"]["action"], "create")
        name5 = self.panel_username(user_id, tx5)
        self.assertEqual(data5["result"]["panel_username"], name5)
        self.assertEqual(len(self.state.users), 2)
        u5 = self.state.users[name5]
        self.assertEqual(u5["data_limit"], 10 * GB)
        expire5 = provisioning.parse_panel_expire(u5["expire"])
        self.assertGreaterEqual(expire5, before5 + 10 * 86400)
        self.assertEqual(len(self.customer_photos(user_id)), 5)

    async def test_unlimited_plan_and_relative_subscription_link(self):
        self.state.relative_subscription_url = True
        await self.make_plan(key="unl3", title="نامحدود ۳ روزه", volume_gb=None,
                             duration_days=3, plan_type="unlimited", users=5)
        tx_id = await self.make_purchase(user_id=2302, plan_key="unl3")
        before = int(time.time())
        res = await self.req("POST", f"/orders/{tx_id}/approve", {})
        self.assertEqual(res.status, 200)
        data = await res.json()
        self.assertTrue(data["ok"], data)
        sub_url = data["result"]["subscription_url"]
        self.assertTrue(sub_url.startswith(self.mock.url + "/sub/"))
        username = self.panel_username(2302, tx_id)
        u = self.state.users[username]
        self.assertEqual(u["data_limit"], 0)
        expire = provisioning.parse_panel_expire(u["expire"])
        self.assertGreaterEqual(expire, before + 3 * 86400)
        record = await db.get_service_by_transaction(tx_id)
        self.assertEqual(len(json.loads(record["config_links"])), 2)
        photo = self.customer_photos(2302)[0]
        self.assertIn(sub_url, photo["caption"])
        self.assertIn("نامحدود", photo["caption"])

    async def test_my_services_live_panel_and_fallbacks(self):
        await self.make_plan(key="pg_vol12", title="تست ۱۲ گیگ", volume_gb=12, duration_days=15)
        tx_id = await self.make_purchase(user_id=2401)
        res = await self.req("POST", f"/orders/{tx_id}/approve", {})
        data = await res.json()
        self.assertTrue(data["ok"], data)
        sub_url = data["result"]["subscription_url"]
        username = self.panel_username(2401, tx_id)
        expire = provisioning.parse_panel_expire(self.state.users[username]["expire"])
        self.state.users[username]["used_traffic"] = 2 * GB

        text = await provisioning.build_my_services_text(2401)
        self.assertIn("تست ۱۲ گیگ", text)
        self.assertIn("فعال", text)
        self.assertIn("10 گیگابایت", text)
        self.assertIn("12 گیگابایت", text)
        self.assertIn(provisioning.format_expiry(expire), text)
        self.assertIn(sub_url, text)

        # پنل قطع → اطلاعات ذخیره‌شده نمایش داده می‌شود
        self.state.outage = True
        text_outage = await provisioning.build_my_services_text(2401)
        self.assertIn("ارتباط با پنل سرویس", text_outage)
        self.assertIn(sub_url, text_outage)
        self.state.outage = False

        # کاربر در پنل حذف شده → وضعیت «حذف‌شده در پنل»
        del self.state.users[username]
        text_deleted = await provisioning.build_my_services_text(2401)
        self.assertIn("حذف‌شده در پنل", text_deleted)
        self.assertIn(sub_url, text_deleted)

        # خرید قدیمی تحویل دستی → مسیر سازگاری قبلی بدون اتصال به پنل
        await db.get_or_create_user(2402, "legacyu", "Legacy")
        await db.create_transaction(2402, 90000, "purchase", "delivered", plan_key="pg_vol12")
        reqs_before = len(self.state.requests)
        text_legacy = await provisioning.build_my_services_text(2402)
        self.assertIn("تست ۱۲ گیگ", text_legacy)
        self.assertEqual(len(self.state.requests), reqs_before)

        # کاربر بدون سرویس
        await db.get_or_create_user(2403, "emptyu", "Empty")
        self.assertEqual(
            await provisioning.build_my_services_text(2403),
            await menu_service.text("my_services_empty_text"),
        )

    async def test_bot_admin_callbacks_for_approve_and_retry(self):
        await self.make_plan(key="pg_vol12", volume_gb=12, duration_days=15)
        tx_id = await self.make_purchase(user_id=2501)

        # کیبورد ادمین دکمه تایید خودکار و ارسال دستی دارد
        kb = admin_kb.get_send_config_kb(tx_id)
        callbacks = [b.callback_data for row in kb.inline_keyboard for b in row]
        self.assertIn(ApprovePurchaseCallback(tx_id=tx_id).pack(), callbacks)
        self.assertEqual(len(callbacks), 3)
        retry_kb = admin_kb.get_retry_provisioning_kb(tx_id)
        self.assertEqual(
            retry_kb.inline_keyboard[0][0].callback_data,
            RetryProvisioningCallback(tx_id=tx_id).pack(),
        )

        # فیلتر IsAdmin
        old_filter_ids = filters.ADMIN_IDS
        filters.ADMIN_IDS = [900001]
        try:
            self.assertFalse(await filters.IsAdmin()(SimpleNamespace(from_user=SimpleNamespace(id=555))))
            self.assertTrue(await filters.IsAdmin()(SimpleNamespace(from_user=SimpleNamespace(id=900001))))
        finally:
            filters.ADMIN_IDS = old_filter_ids

        class StubMessage:
            def __init__(self):
                self.answers = []

            async def answer(self, text, **kwargs):
                self.answers.append(text)

        class StubCallback:
            def __init__(self):
                self.answers = []
                self.message = StubMessage()

            async def answer(self, text=None, **kwargs):
                self.answers.append(text)

        cb = StubCallback()
        await purchase_handlers.cb_approve_purchase(
            cb, ApprovePurchaseCallback(tx_id=tx_id), self.fake_bot
        )
        self.assertTrue(cb.answers)
        self.assertEqual((await db.get_transaction(tx_id))["status"], "provisioned")
        self.assertIn(self.panel_username(2501, tx_id), self.state.users)
        self.assertTrue(any("✅" in a and self.panel_username(2501, tx_id) in a for a in cb.message.answers))

        # دوباره روی همان سفارش → خطای واضح
        cb2 = StubCallback()
        await purchase_handlers.cb_approve_purchase(
            cb2, ApprovePurchaseCallback(tx_id=tx_id), self.fake_bot
        )
        self.assertTrue(any("❌" in a for a in cb2.message.answers))

        # تلاش مجدد از دکمه ربات پس از خطای پنل
        tx_fail = await self.make_purchase(user_id=2502)
        self.state.outage = True
        res = await self.req("POST", f"/orders/{tx_fail}/approve", {})
        self.assertFalse((await res.json())["ok"])
        self.assertEqual((await db.get_transaction(tx_fail))["status"], "failed")
        self.state.outage = False
        cb3 = StubCallback()
        await purchase_handlers.cb_retry_provisioning(
            cb3, RetryProvisioningCallback(tx_id=tx_fail), self.fake_bot
        )
        self.assertEqual((await db.get_transaction(tx_fail))["status"], "provisioned")
        self.assertTrue(any("✅" in a for a in cb3.message.answers))
        self.assertIn(self.panel_username(2502, tx_fail), self.state.users)


# ============================================================================
#                 تست‌های API تنظیمات پنل و پلن‌های مدت‌دار
# ============================================================================

class PanelSettingsApiTests(BasePanelTest):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.mock = MockPasarguardServer()
        await self.mock.start()
        self.state = self.mock.state
        pasarguard.reset_token_cache()
        await self.setup_admin()

    async def asyncTearDown(self):
        pasarguard.reset_token_cache()
        await self.mock.stop()
        await super().asyncTearDown()

    async def test_security_checks(self):
        # بدون نشست → 401
        await self.req("POST", "/auth/logout", {})
        res = await self.client.get("/admin/api/panel/settings")
        self.assertEqual(res.status, 401)
        res = await self.client.get("/admin/api/panel/groups")
        self.assertEqual(res.status, 401)
        res = await self.client.post("/admin/api/panel/test", json={})
        self.assertEqual(res.status, 401)
        res = await self.client.post("/admin/api/orders/1/approve", json={})
        self.assertEqual(res.status, 401)
        res = await self.client.post("/admin/api/orders/1/retry", json={})
        self.assertEqual(res.status, 401)
        self.assertIsNotNone(await self.login())

        # بدون CSRF / با CSRF اشتباه → 403
        for path in ("/panel/settings", "/panel/test", "/orders/1/approve", "/orders/1/retry"):
            method = "PUT" if path == "/panel/settings" else "POST"
            res = await self.req(method, path, {}, csrf=None)
            self.assertEqual(res.status, 403, path)
            res = await self.req(method, path, {}, csrf="wrong-token")
            self.assertEqual(res.status, 403, path)

    async def test_settings_test_connection_and_groups(self):
        res = await self.req("GET", "/panel/settings")
        self.assertEqual(res.status, 200)
        settings = await res.json()
        self.assertFalse(settings["configured"])
        self.assertFalse(settings["has_api_key"])
        self.assertFalse(settings["has_password"])
        self.assertNotIn("password", settings)
        self.assertNotIn("api_key", settings)

        # پنل تنظیم نشده
        res = await self.req("POST", "/panel/test", {})
        self.assertEqual(res.status, 200)
        body = await res.json()
        self.assertFalse(body["ok"])
        self.assertIn("کامل نیست", body["error"])
        res = await self.req("GET", "/panel/groups")
        self.assertEqual(res.status, 502)

        # اعتبارسنجی ورودی‌ها
        bad_payloads = [
            {"url": "ftp://panel.example.com"},
            {"url": "http://user:pass@panel.example.com"},
            {"url": "https://panel example.com"},
            {"url": "https://" + "a" * 300 + ".com"},
            {"api_key": "not-a-pg-key"},
            {"auth_mode": "magic"},
            {"group_ids": "1,abc"},
            {"group_ids": [True]},
            {"group_ids": list(range(1, 60))},
        ]
        for payload in bad_payloads:
            res = await self.req("PUT", "/panel/settings", payload)
            self.assertEqual(res.status, 400, (payload, await res.text()))
        # هنوز چیزی ذخیره نشده
        self.assertFalse((await (await self.req("GET", "/panel/settings")).json())["configured"])

        # ذخیره تنظیمات با کلید API
        res = await self.req("PUT", "/panel/settings", {
            "url": self.mock.url,
            "api_key": self.state.api_key,
            "auth_mode": "api_key",
            "group_ids": "1,2",
        })
        self.assertEqual(res.status, 200, await res.text())
        raw_text = await res.text()
        self.assertNotIn(self.state.api_key, raw_text)
        settings = (await res.json())["settings"]
        self.assertTrue(settings["configured"])
        self.assertTrue(settings["has_api_key"])
        self.assertEqual(settings["effective_auth_mode"], "api_key")
        self.assertEqual(settings["group_ids"], [1, 2])
        self.assertTrue(settings["overridden"]["url"])
        self.assertTrue(settings["overridden"]["api_key"])
        self.assertTrue(settings["overridden"]["group_ids"])

        # فهرست گروه‌ها از پنل
        res = await self.req("GET", "/panel/groups")
        self.assertEqual(res.status, 200)
        groups_data = await res.json()
        self.assertEqual(len(groups_data["groups"]), 3)
        self.assertEqual(groups_data["configured_group_ids"], [1, 2])
        names = {g["name"] for g in groups_data["groups"]}
        self.assertEqual(names, {"Default", "Premium", "Old"})

        # تست اتصال موفق
        res = await self.req("POST", "/panel/test", {})
        self.assertEqual(res.status, 200)
        body = await res.json()
        self.assertTrue(body["ok"], body)
        self.assertEqual(body["admin_username"], "paneladmin")
        self.assertEqual(body["auth_mode"], "api_key")
        self.assertEqual(len(body["groups"]), 3)
        self.assertGreaterEqual(body["latency_ms"], 0)

        # تغییر به حالت نام کاربری/رمز؛ رمز و کلید در پاسخ افشا نمی‌شوند
        res = await self.req("PUT", "/panel/settings", {
            "url": self.mock.url,
            "username": self.state.admin_username,
            "password": self.state.admin_password,
            "auth_mode": "password",
            "clear_api_key": True,
            "group_ids": [],
        })
        self.assertEqual(res.status, 200, await res.text())
        raw_text = await res.text()
        self.assertNotIn(self.state.admin_password, raw_text)
        settings = (await res.json())["settings"]
        self.assertTrue(settings["has_password"])
        self.assertFalse(settings["has_api_key"])
        self.assertEqual(settings["effective_auth_mode"], "password")
        self.assertEqual(settings["group_ids"], [])

        self.state.requests.clear()
        res = await self.req("POST", "/panel/test", {})
        body = await res.json()
        self.assertTrue(body["ok"], body)
        self.assertEqual(body["auth_mode"], "password")
        token_reqs = [r for r in self.state.requests if r["path"] == "/api/admin/token"]
        self.assertEqual(len(token_reqs), 1)
        admin_reqs = [r for r in self.state.requests if r["path"] == "/api/admin"]
        self.assertTrue(admin_reqs[-1]["auth"]["bearer_valid"])

        # فیلد خالی رمز/کلید یعنی «بدون تغییر»
        res = await self.req("PUT", "/panel/settings", {
            "url": self.mock.url, "username": self.state.admin_username,
            "password": "", "api_key": "", "auth_mode": "password",
        })
        self.assertEqual(res.status, 200)
        settings = (await res.json())["settings"]
        self.assertTrue(settings["has_password"])
        self.assertTrue(settings["has_api_key"] is False)
        self.assertTrue((await (await self.req("POST", "/panel/test", {})).json())["ok"])

        # رمز اشتباه → ok=False بدون افشای رمز
        res = await self.req("PUT", "/panel/settings", {
            "url": self.mock.url, "username": self.state.admin_username,
            "password": "WrongPassword999", "auth_mode": "password",
        })
        self.assertEqual(res.status, 200)
        res = await self.req("POST", "/panel/test", {})
        body_text = await res.text()
        self.assertNotIn("WrongPassword999", body_text)
        body = json.loads(body_text)
        self.assertFalse(body["ok"])
        self.assertTrue(body["error"])

        # بازنشانی به .env: با env خالی → پنل تنظیم نشده
        res = await self.req("PUT", "/panel/settings", {"reset_to_env": True})
        self.assertEqual(res.status, 200)
        settings = (await res.json())["settings"]
        self.assertFalse(settings["configured"])
        self.assertFalse(any(settings["overridden"].values()))
        self.assertEqual(settings["url"], "")

        # بازنشانی به env: با env مقداردار → از .env خوانده می‌شود
        config.PANEL_URL = self.mock.url
        config.PANEL_API_KEY = self.state.api_key
        config.PANEL_AUTH_MODE = "api_key"
        res = await self.req("GET", "/panel/settings")
        settings = await res.json()
        self.assertTrue(settings["configured"])
        self.assertEqual(settings["url"], self.mock.url)
        self.assertTrue(settings["has_api_key"])
        self.assertFalse(any(settings["overridden"].values()))
        res = await self.req("POST", "/panel/test", {})
        body = await res.json()
        self.assertTrue(body["ok"], body)
        # حذف بازنویسی گروه‌ها/روش از DB و استفاده از env
        res = await self.req("PUT", "/panel/settings", {"group_ids": "1", "auth_mode": "api_key"})
        self.assertEqual(res.status, 200)
        settings = (await res.json())["settings"]
        self.assertEqual(settings["group_ids"], [1])
        self.assertTrue(settings["overridden"]["group_ids"])
        self.assertFalse(settings["overridden"]["url"])


class PlanDurationTests(BasePanelTest):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.setup_admin()

    async def test_plan_duration_days_validation_and_storage(self):
        base = {"title": "پلن مدت‌دار", "price": 70000, "type": "volume", "volume_gb": 20}
        res = await self.req("POST", "/plans", {**base, "plan_key": "dur_30", "duration_days": 30})
        self.assertEqual(res.status, 201, await res.text())
        plans = {p["plan_key"]: p for p in (await (await self.req("GET", "/plans")).json())["plans"]}
        self.assertEqual(plans["dur_30"]["duration_days"], 30)

        # خالی یا صفر → بدون انقضا (None)
        res = await self.req("POST", "/plans", {**base, "plan_key": "dur_none", "duration_days": ""})
        self.assertEqual(res.status, 201, await res.text())
        res = await self.req("POST", "/plans", {**base, "plan_key": "dur_zero", "duration_days": 0})
        self.assertEqual(res.status, 201, await res.text())
        plan_none = await db.get_plan("dur_none")
        plan_zero = await db.get_plan("dur_zero")
        self.assertIsNone(plan_none["duration_days"])
        self.assertIsNone(plan_zero["duration_days"])

        # مقادیر نامعتبر
        for bad in (-1, "abc", 50000, 1.5):
            res = await self.req("POST", "/plans", {**base, "plan_key": f"bad_{str(bad).replace('.', '_')}", "duration_days": bad})
            self.assertEqual(res.status, 400, bad)
            self.assertIn("duration_days", (await res.json()).get("fields", {}))

        # ویرایش مدت
        res = await self.req("PUT", "/plans/dur_30", {**base, "duration_days": 45})
        self.assertEqual(res.status, 200, await res.text())
        self.assertEqual((await db.get_plan("dur_30"))["duration_days"], 45)
        res = await self.req("PUT", "/plans/dur_30", {**base, "duration_days": -5})
        self.assertEqual(res.status, 400)
        self.assertEqual((await db.get_plan("dur_30"))["duration_days"], 45)

        # پلن seed پیش‌فرض مدت‌دار است
        seeded = await db.get_plan("vol_30")
        self.assertEqual(seeded["duration_days"], 30)

        # داشبورد آمار failed_purchases را برمی‌گرداند
        stats = await (await self.req("GET", "/overview")).json()
        self.assertEqual(stats["failed_purchases"], 0)


if __name__ == "__main__":
    unittest.main()

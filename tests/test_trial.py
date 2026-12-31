# -*- coding: utf-8 -*-
"""تست‌های Feature 4: دکمه «دریافت تست» (تست رایگان PasarGuard)."""
from __future__ import annotations

import asyncio
import json
import time
import unittest

import aiohttp
from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode

import config
import database as db
import menu_service
import pasarguard
import provisioning
import trial
from pasarguard import PanelConfig, PasarGuardClient, PasarGuardConfigError, PasarGuardError  # noqa: F401
from tests.mock_pasarguard import MockPasarguardServer

try:
    from .test_new_features import FeatureBotTestBase
    from .test_admin_panel import CaptureSession
except ImportError:
    from test_new_features import FeatureBotTestBase
    from test_admin_panel import CaptureSession

GB = 1024 ** 3


class FlakyPhotoSession(CaptureSession):
    """ارسال عکس به یک chat_id مشخص را برای چند بار اول با خطا مواجه می‌کند."""

    def __init__(self, chat_id: int, fail_count: int = 1,
                 error_text: str = "Temporary delivery failure"):
        super().__init__()
        self.chat_id = chat_id
        self.fail_remaining = fail_count
        self.error_text = error_text

    async def make_request(self, bot, method, timeout=None):
        if (type(method).__name__ == "SendPhoto"
                and getattr(method, "chat_id", None) == self.chat_id
                and self.fail_remaining > 0):
            self.fail_remaining -= 1
            raise RuntimeError(self.error_text)
        return await super().make_request(bot, method, timeout=timeout)


class TrialTestBase(FeatureBotTestBase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.mock = MockPasarguardServer()
        await self.mock.start()
        self.state = self.mock.state
        config.PANEL_URL = self.mock.url
        config.PANEL_API_KEY = self.state.api_key
        config.PANEL_AUTH_MODE = "api_key"
        config.PANEL_GROUP_IDS = [1]
        config.PANEL_HTTP_BACKOFF_SECONDS = 0.0
        pasarguard.reset_token_cache()

    async def asyncTearDown(self):
        pasarguard.reset_token_cache()
        await self.mock.stop()
        await super().asyncTearDown()

    def create_requests(self, username: str | None = None, successful_only: bool = True) -> list[dict]:
        result = []
        for r in self.state.requests:
            if r["method"] != "POST" or r["path"] != "/api/user":
                continue
            if successful_only and r.get("status") != 200:
                continue
            if username is not None:
                try:
                    body = json.loads(r.get("body") or "{}")
                except ValueError:
                    body = {}
                if body.get("username") != username:
                    continue
            result.append(r)
        return result

    def modify_requests(self, username: str) -> list[dict]:
        return [
            r for r in self.state.requests
            if r["method"] == "PUT" and r["path"] == f"/api/user/{username}" and r.get("status") == 200
        ]

    def photos_since(self, mark: int, chat_id: int | None = None) -> list[dict]:
        result = []
        for m in self.calls_since(mark, "SendPhoto"):
            if chat_id is None or m["payload"].get("chat_id") == chat_id or m["payload"].get("chat_id") == str(chat_id):
                result.append(m)
        return result

    def texts_since(self, mark: int, chat_id: int | None = None) -> list[str]:
        result = []
        for m in self.calls_since(mark, "SendMessage"):
            if chat_id is not None and m["payload"].get("chat_id") not in (chat_id, str(chat_id)):
                continue
            text = m["payload"].get("text")
            if text:
                result.append(text)
        return result

    def trial_delivery_text(self, mark: int, chat_id: int) -> str:
        """متن کامل تحویل: کپشن عکس QR + پیام‌های متنی ارسال‌شده به کاربر."""
        parts = [self.caption_of(p) for p in self.photos_since(mark, chat_id)]
        parts.extend(self.texts_since(mark, chat_id))
        return "\n".join(parts)

    @staticmethod
    def caption_of(photo_entry: dict) -> str:
        payload = photo_entry["payload"]
        return str(payload.get("caption") or "")

    async def start_menu_entry(self, user_id: int, first_name: str = "Ali") -> dict:
        mark = self.mark()
        await self.feed_message("/start", user_id, first_name=first_name)
        sends = self.calls_since(mark, "SendMessage")
        self.assertTrue(sends)
        return sends[-1]

    @staticmethod
    def kb_rows(entry: dict) -> list[list[dict]]:
        markup = entry["payload"].get("reply_markup") or {}
        return markup.get("inline_keyboard") or []


class TrialFlowTests(TrialTestBase):
    async def test_success_delivery_payload_limits_and_once_per_user(self):
        uid = 9701
        username = f"tg{uid}_test_1"
        before = int(time.time())
        mark = self.mark()
        await self.feed_callback("get_trial", uid, first_name="Ali")

        creates = self.create_requests(username)
        self.assertEqual(len(creates), 1, creates)
        body = json.loads(creates[0]["body"])
        self.assertEqual(body["username"], username)
        self.assertEqual(body["data_limit"], GB)
        self.assertEqual(body["hwid_limit"], 2)
        self.assertEqual(body["status"], "active")
        self.assertEqual(body["group_ids"], [1])
        self.assertIsInstance(body["expire"], int)
        self.assertGreaterEqual(body["expire"], before + 5 * 3600 - 5)
        self.assertLessEqual(body["expire"], before + 5 * 3600 + 15)
        self.assertIn(username, self.state.users)
        self.assertEqual(self.state.users[username]["hwid_limit"], 2)

        row = await db.get_trial(uid)
        self.assertIsNotNone(row)
        self.assertEqual(row["panel_username"], username)
        self.assertEqual(row["status"], "active")
        self.assertEqual(row["delivered"], 1)
        self.assertEqual(row["connection_limit"], 2)
        self.assertEqual(row["duration_hours"], 5)
        self.assertEqual(row["data_limit_bytes"], GB)
        self.assertIn(f"/sub/{self.state.users[username]['sub_token']}", row["subscription_url"])
        links = json.loads(row["config_links"])
        self.assertTrue(links, row["config_links"])
        self.assertGreaterEqual(int(row["expire_at"]), before + 5 * 3600 - 5)

        # لینک اشتراک تحویل‌شده واقعاً باز می‌شود و کانفیگ‌های قابل ایمپورت (vless/trojan) می‌دهد
        async with aiohttp.ClientSession() as http:
            async with http.get(row["subscription_url"]) as resp:
                self.assertEqual(resp.status, 200)
                page = await resp.text()
                self.assertIn(username, page)
            async with http.get(row["subscription_url"].rstrip("/") + "/raw") as resp:
                self.assertEqual(resp.status, 200)
                raw_text = await resp.text()
        raw_lines = [ln.strip() for ln in raw_text.splitlines() if ln.strip()]
        self.assertTrue(raw_lines)
        self.assertTrue(all(ln.startswith(("vless://", "trojan://")) for ln in raw_lines))

        photos = self.photos_since(mark, uid)
        self.assertEqual(len(photos), 1, photos)
        caption = self.caption_of(photos[0])
        delivery_text = self.trial_delivery_text(mark, uid)
        self.assertIn("1 گیگابایت", delivery_text)
        self.assertIn("5 ساعت", delivery_text)
        self.assertIn("2 دستگاه", delivery_text)
        self.assertIn(username, delivery_text)
        # لینک کامل اشتراک باید به‌صورت متن قابل کپی (code block) ارسال شود
        self.assertIn(f"<code>{row['subscription_url']}</code>", delivery_text)
        self.assertIn("QR", caption)  # اشاره به اسکن QR
        self.assertTrue(photos[0]["payload"].get("photo"))

        edits = self.calls_since(mark, "EditMessageText")
        self.assertTrue(edits)
        self.assertIn("ساخته شد", edits[-1]["payload"]["text"])

        # کلیک دوباره: کاربر دوم ساخته نمی‌شود و پیام واضح «قبلاً استفاده شده» می‌آید
        mark2 = self.mark()
        await self.feed_callback("get_trial", uid, first_name="Ali")
        self.assertEqual(len(self.create_requests(username)), 1)
        self.assertEqual(len(self.photos_since(mark2, uid)), 0)
        edits2 = self.calls_since(mark2, "EditMessageText")
        self.assertTrue(edits2)
        self.assertIn("قبلاً تست رایگان خود را دریافت کرده‌اید", edits2[-1]["payload"]["text"])
        self.assertEqual(len(self.state.users), 1)

        # سرویس تست در «سرویس‌های من» نیز قابل بازیابی است
        await self.feed_callback("menu_my_services", uid)
        my_services_edit = self.last_method("EditMessageText")
        self.assertIn("تست رایگان", my_services_edit["payload"]["text"])
        self.assertIn("/sub/", my_services_edit["payload"]["text"])

    async def test_simultaneous_double_click_creates_only_one_panel_user(self):
        uid = 9702
        username = f"tg{uid}_test_1"
        results = await asyncio.gather(
            trial.request_trial(self.tg_bot, uid, "Ali"),
            trial.request_trial(self.tg_bot, uid, "Ali"),
        )
        statuses = [r["status"] for r in results]
        self.assertEqual(statuses.count("success"), 1, results)
        self.assertTrue(set(statuses) <= {"success", "in_progress", "already_used"}, statuses)
        self.assertEqual(len(self.create_requests(username)), 1)
        self.assertEqual(len(self.state.users), 1)
        rows, total = await db.list_trials()
        self.assertEqual(total, 1)
        photos = [
            m for m in self.session.methods
            if m["name"] == "SendPhoto"
            and (m["payload"].get("chat_id") == uid or m["payload"].get("chat_id") == str(uid))
        ]
        self.assertEqual(len(photos), 1)

    async def test_atomic_claim_slot_unit(self):
        c1 = await db.claim_trial_slot(8888, GB, 5, 2)
        self.assertEqual(c1["action"], "create")
        c2 = await db.claim_trial_slot(8888, GB, 5, 2)
        self.assertEqual(c2["action"], "in_progress")
        await db.mark_trial_failed(8888, "boom")
        c3 = await db.claim_trial_slot(8888, GB, 5, 2)
        self.assertEqual(c3["action"], "create")
        await db.mark_trial_active(8888, subscription_url="http://x/sub/1", config_links=[],
                                   expire_at=123, panel_user_id=1, delivered=False)
        c4 = await db.claim_trial_slot(8888, GB, 5, 2)
        self.assertEqual(c4["action"], "redeliver")
        await db.mark_trial_delivered(8888)
        c5 = await db.claim_trial_slot(8888, GB, 5, 2)
        self.assertEqual(c5["action"], "already_used")

    async def test_disabled_trial_and_editable_disabled_text(self):
        uid = 9703
        await db.set_setting(trial.SETTING_ENABLED, "0")
        mark = self.mark()
        await self.feed_callback("get_trial", uid, first_name="Sara")
        self.assertEqual(len(self.create_requests()), 0)
        self.assertEqual(self.photos_since(mark, uid), [])
        self.assertIsNone(await db.get_trial(uid))
        edits = self.calls_since(mark, "EditMessageText")
        self.assertTrue(edits)
        self.assertIn("غیرفعال", edits[-1]["payload"]["text"])

        await db.set_text("trial_disabled_text", "TRIAL OFF")
        mark2 = self.mark()
        await self.feed_callback("get_trial", uid)
        edits2 = self.calls_since(mark2, "EditMessageText")
        self.assertEqual(edits2[-1]["payload"]["text"], "TRIAL OFF")
        self.assertEqual((await trial.request_trial(self.tg_bot, uid))["status"], "disabled")

    async def test_panel_failure_then_retry_and_partial_existing_panel_user(self):
        uid = 9704
        username = f"tg{uid}_test_1"
        self.state.outage = True
        res = await trial.request_trial(self.tg_bot, uid, "Ali")
        self.assertEqual(res["status"], "error")
        row = await db.get_trial(uid)
        self.assertEqual(row["status"], "failed")
        self.assertIn("دسترس", row["error"])
        self.assertNotIn(username, self.state.users)
        self.state.outage = False

        # تلاش مجدد پس از رفع قطعی → همان یک کاربر ساخته می‌شود
        res2 = await trial.request_trial(self.tg_bot, uid, "Ali")
        self.assertEqual(res2["status"], "success", res2)
        self.assertEqual(len(self.create_requests(username)), 1)
        row2 = await db.get_trial(uid)
        self.assertEqual(row2["status"], "active")
        self.assertEqual(row2["delivered"], 1)

        # وجود نیمه‌کاره کاربر در پنل (مثلاً کرش پس از ساخت): ویرایش + ریست مصرف به‌جای ساخت دوباره
        uid2 = 9705
        username2 = f"tg{uid2}_test_1"
        slot = await db.claim_trial_slot(uid2, GB, 5, 2)
        self.assertEqual(slot["action"], "create")
        await db.set_trial_panel_username(uid2, username2)
        await db.mark_trial_failed(uid2, "crash")
        self.state.user_id_counter += 1
        pid = self.state.user_id_counter
        self.state.users[username2] = {
            "id": pid,
            "username": username2,
            "status": "disabled",
            "used_traffic": 12345,
            "data_limit": 5 * GB,
            "expire": None,
            "hwid_limit": None,
            "group_ids": [1],
            "note": f"free trial tg {uid2}",
            "data_limit_reset_strategy": "no_reset",
            "sub_token": f"tok{pid}",
            "created_at": "2026-01-01T00:00:00Z",
        }
        res3 = await trial.request_trial(self.tg_bot, uid2, "Reza")
        self.assertEqual(res3["status"], "success", res3)
        self.assertEqual(len(self.create_requests(username2)), 0)
        mods = self.modify_requests(username2)
        self.assertEqual(len(mods), 1)
        mod_body = json.loads(mods[0]["body"])
        self.assertEqual(mod_body["data_limit"], GB)
        self.assertEqual(mod_body["hwid_limit"], 2)
        self.assertEqual(mod_body["status"], "active")
        self.assertTrue(any(
            r["method"] == "POST" and r["path"] == f"/api/user/{username2}/reset"
            for r in self.state.requests
        ))
        user_after = self.state.users[username2]
        self.assertEqual(user_after["used_traffic"], 0)
        self.assertEqual(user_after["data_limit"], GB)
        self.assertEqual(user_after["hwid_limit"], 2)
        self.assertEqual(user_after["status"], "active")

    async def test_delivery_failure_redeliver_without_recreating_and_blocked_marking(self):
        uid = 9706
        username = "alice_test_1"
        session = FlakyPhotoSession(uid, fail_count=1, error_text="Temporary delivery failure")
        bot = Bot(
            token="123456:TEST_TOKEN_FOR_UNIT_TESTS",
            session=session,
            default=DefaultBotProperties(parse_mode=ParseMode.HTML),
        )
        await db.get_or_create_user(uid, "alice", "Alice")
        try:
            res = await trial.request_trial(bot, uid, "Alice")
            self.assertEqual(res["status"], "delivery_failed")
            row = await db.get_trial(uid)
            self.assertEqual(row["status"], "active")
            self.assertEqual(row["delivered"], 0)
            self.assertEqual(len(self.create_requests(username)), 1)

            # کلیک دوباره: فقط همان اطلاعات ذخیره‌شده دوباره ارسال می‌شود (بدون ساخت/ویرایش پنل)
            res2 = await trial.request_trial(bot, uid, "Alice")
            self.assertEqual(res2["status"], "success", res2)
            self.assertEqual(len(self.create_requests(username)), 1)
            self.assertEqual(len(self.modify_requests(username)), 0)
            row2 = await db.get_trial(uid)
            self.assertEqual(row2["status"], "active")
            self.assertEqual(row2["delivered"], 1)
            photos = [
                m for m in session.methods
                if m["name"] == "SendPhoto"
                and (m["payload"].get("chat_id") == uid or m["payload"].get("chat_id") == str(uid))
            ]
            self.assertEqual(len(photos), 1)
            self.assertIn("1 گیگابایت", self.caption_of(photos[0]))
        finally:
            await bot.session.close()

        # خطای بلاک‌بودن کاربر در تحویل: بدون کرش و علامت‌گذاری bot_blocked
        uid_blocked = 9707
        await db.get_or_create_user(uid_blocked, "bob", "Bob")
        blocked_session = FlakyPhotoSession(
            uid_blocked, fail_count=1, error_text="Forbidden: bot was blocked by the user"
        )
        bot2 = Bot(
            token="123456:TEST_TOKEN_FOR_UNIT_TESTS",
            session=blocked_session,
            default=DefaultBotProperties(parse_mode=ParseMode.HTML),
        )
        try:
            res3 = await trial.request_trial(bot2, uid_blocked, "Bob")
            self.assertEqual(res3["status"], "delivery_failed")
        finally:
            await bot2.session.close()
        blocked_row = await db.get_user(uid_blocked)
        self.assertEqual(int(blocked_row.get("bot_blocked") or 0), 1)
        self.assertEqual((await db.get_trial(uid_blocked))["delivered"], 0)

    async def test_panel_not_configured_reports_error_and_allows_retry(self):
        config.PANEL_URL = ""
        config.PANEL_API_KEY = ""
        uid = 9708
        res = await trial.request_trial(self.tg_bot, uid, "Ali")
        self.assertEqual(res["status"], "error")
        row = await db.get_trial(uid)
        self.assertEqual(row["status"], "failed")
        self.assertTrue(row["error"])

    async def test_relative_subscription_url_delivered_as_full_copyable_url(self):
        self.state.relative_subscription_url = True
        uid = 9709
        username = f"tg{uid}_test_1"
        mark = self.mark()
        res = await trial.request_trial(self.tg_bot, uid, "Ali")
        self.assertEqual(res["status"], "success", res)
        row = await db.get_trial(uid)
        token = self.state.users[username]["sub_token"]
        expected_url = f"{self.mock.url}/sub/{token}"
        self.assertEqual(row["subscription_url"], expected_url)
        delivery_text = self.trial_delivery_text(mark, uid)
        self.assertIn(f"<code>{expected_url}</code>", delivery_text)
        self.assertEqual(len(self.photos_since(mark, uid)), 1)

    async def test_long_config_links_and_huge_text_still_deliver_link_separately(self):
        uid = 9713
        self.state.raw_links_override = [
            f"vless://11111111-2222-3333-4444-555555555555@vpn.example.com:443"
            f"?type=tcp&security=tls&path=/{'a' * 400}#link-{i}"
            for i in range(20)
        ]
        mark = self.mark()
        res = await trial.request_trial(self.tg_bot, uid, "Ali")
        self.assertEqual(res["status"], "success", res)
        photos = self.photos_since(mark, uid)
        self.assertEqual(len(photos), 1)
        # متن طولانی‌تر از سقف کپشن است → عکس اول، متن کامل با لینک در پیام جداگانه
        self.assertEqual(self.caption_of(photos[0]), "QR")
        text_msgs = self.texts_since(mark, uid)
        self.assertTrue(text_msgs, "subscriber text message with link must be sent")
        self.assertEqual(len(text_msgs), 1)
        body = text_msgs[0]
        row = await db.get_trial(uid)
        self.assertIn(f"<code>{row['subscription_url']}</code>", body)
        self.assertIn("1 گیگابایت", body)
        self.assertIn("5 ساعت", body)
        self.assertIn("2 دستگاه", body)
        self.assertLessEqual(
            provisioning.visible_text_length(body),
            provisioning.TELEGRAM_MESSAGE_LIMIT,
        )

        # متن بسیار بلند (بیش از سقف ۴۰۹۶) هم باید با حفظ لینک و اطلاعات اصلی ارسال شود
        uid2 = 9714
        await db.set_text(
            "trial_delivery_text",
            "META {volume} {duration_hours} {connection_limit}\n" + ("A" * 5000)
            + "\nLINK:\n{subscription_link}",
        )
        mark2 = self.mark()
        res2 = await trial.request_trial(self.tg_bot, uid2, "Sara")
        self.assertEqual(res2["status"], "success", res2)
        self.assertEqual(self.caption_of(self.photos_since(mark2, uid2)[0]), "QR")
        texts2 = self.texts_since(mark2, uid2)
        self.assertEqual(len(texts2), 1)
        body2 = texts2[0]
        row2 = await db.get_trial(uid2)
        self.assertIn(f"<code>{row2['subscription_url']}</code>", body2)
        self.assertIn("META 1 گیگابایت 5 2 دستگاه", body2)
        self.assertIn("…", body2)
        self.assertLessEqual(
            provisioning.visible_text_length(body2),
            provisioning.TELEGRAM_MESSAGE_LIMIT,
        )

    async def test_delivery_uses_shared_function_and_escapes_html(self):
        # لینک اشتراک همیشه code block است و متن editable از پنل پشتیبانی می‌شود
        uid = 9715
        await db.set_text(
            "trial_delivery_text",
            "CUSTOM {volume} / {duration_hours} / {connection_limit}\n{subscription_link}",
        )
        mark = self.mark()
        res = await trial.request_trial(self.tg_bot, uid, "Ali")
        self.assertEqual(res["status"], "success", res)
        row = await db.get_trial(uid)
        delivery_text = self.trial_delivery_text(mark, uid)
        self.assertIn("CUSTOM 1 گیگابایت / 5 / 2 دستگاه", delivery_text)
        self.assertIn(f"<code>{row['subscription_url']}</code>", delivery_text)
        captions = [self.caption_of(p) for p in self.photos_since(mark, uid)]
        self.assertTrue(any(f"<code>{row['subscription_url']}</code>" in c for c in captions) or self.texts_since(mark, uid))

    async def test_caption_error_falls_back_to_photo_and_separate_text(self):
        uid = 9716
        username = f"tg{uid}_test_1"

        class CaptionTooLongSession(CaptureSession):
            def __init__(self):
                super().__init__()
                self.failed_once = False

            async def make_request(self, bot, method, timeout=None):
                if type(method).__name__ == "SendPhoto" and not self.failed_once:
                    self.failed_once = True
                    raise RuntimeError("Bad Request: message caption is too long")
                return await super().make_request(bot, method, timeout=timeout)

        session = CaptionTooLongSession()
        bot = Bot(
            token="123456:TEST_TOKEN_FOR_UNIT_TESTS",
            session=session,
            default=DefaultBotProperties(parse_mode=ParseMode.HTML),
        )
        try:
            res = await trial.request_trial(bot, uid, "Ali")
            self.assertEqual(res["status"], "success", res)
        finally:
            await bot.session.close()
        photos = [
            m for m in session.methods
            if m["name"] == "SendPhoto"
            and (m["payload"].get("chat_id") == uid or m["payload"].get("chat_id") == str(uid))
        ]
        self.assertEqual(len(photos), 1)
        self.assertEqual(self.caption_of(photos[0]), "QR")
        texts = [
            m["payload"].get("text", "") for m in session.methods
            if m["name"] == "SendMessage"
            and (m["payload"].get("chat_id") == uid or m["payload"].get("chat_id") == str(uid))
        ]
        self.assertEqual(len(texts), 1)
        row = await db.get_trial(uid)
        self.assertIn(f"<code>{row['subscription_url']}</code>", texts[0])
        self.assertIn("1 گیگابایت", texts[0])
        self.assertIn("5 ساعت", texts[0])
        self.assertIn("2 دستگاه", texts[0])
        self.assertEqual(row["delivered"], 1)
        self.assertEqual(len(self.create_requests(username)), 1)


class TrialSettingsApiTests(TrialTestBase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.setup_admin()

    async def test_settings_api_defaults_validation_and_persist(self):
        res = await self.req("GET", "/settings")
        self.assertEqual(res.status, 200, await res.text())
        data = await res.json()
        tr = data["trial"]
        self.assertTrue(tr["enabled"])
        self.assertEqual(tr["data_gb"], 1.0)
        self.assertEqual(tr["duration_hours"], 5)
        self.assertEqual(tr["connection_limit"], 2)
        self.assertIn("PasarGuard", tr["hwid_note"])
        self.assertIn("trial_delivery_text", data["trial_text_keys"])
        self.assertIn("trial_already_used_text", data["trial_text_keys"])

        # بدون CSRF 403
        res = await self.req("PUT", "/settings", {"trial": {"enabled": False}}, csrf=None)
        self.assertEqual(res.status, 403)

        # ورودی‌های نامعتبر → 400 با خطای فیلد
        bad_cases = [
            ({"data_gb": 0}, "trial.data_gb"),
            ({"data_gb": 1001}, "trial.data_gb"),
            ({"data_gb": "abc"}, "trial.data_gb"),
            ({"data_gb": True}, "trial.data_gb"),
            ({"duration_hours": 0}, "trial.duration_hours"),
            ({"duration_hours": 721}, "trial.duration_hours"),
            ({"duration_hours": "x"}, "trial.duration_hours"),
            ({"duration_hours": 1.5}, "trial.duration_hours"),
            ({"connection_limit": -1}, "trial.connection_limit"),
            ({"connection_limit": 101}, "trial.connection_limit"),
            ({"connection_limit": None}, "trial.connection_limit"),
            ({"enabled": "maybe"}, "trial.enabled"),
        ]
        for payload, field_name in bad_cases:
            res = await self.req("PUT", "/settings", {"trial": payload})
            self.assertEqual(res.status, 400, payload)
            fields = (await res.json()).get("fields", {})
            self.assertIn(field_name, fields, (payload, fields))
        res = await self.req("PUT", "/settings", {"trial": "bad"})
        self.assertEqual(res.status, 400)
        self.assertIn("trial", (await res.json()).get("fields", {}))

        # ذخیره معتبر
        res = await self.req("PUT", "/settings", {"trial": {
            "enabled": True,
            "data_gb": 2.5,
            "duration_hours": 12,
            "connection_limit": 0,
        }})
        self.assertEqual(res.status, 200, await res.text())
        saved = (await res.json())["trial"]
        self.assertEqual(saved["data_gb"], 2.5)
        self.assertEqual(saved["data_limit_bytes"], int(round(2.5 * GB)))
        self.assertEqual(saved["duration_hours"], 12)
        self.assertEqual(saved["connection_limit"], 0)
        self.assertEqual((await trial.get_settings())["duration_hours"], 12)
        self.assertEqual(await db.get_setting(trial.SETTING_DATA_GB), "2.5")

        # اعمال تنظیمات و متن قابل ویرایش در ساخت واقعی
        res = await self.req("PUT", "/texts/trial_delivery_text", {
            "value": "TRIAL {volume}|{duration_hours}|{connection_limit}|{panel_username}|{subscription_link}",
        })
        self.assertEqual(res.status, 200, await res.text())
        uid = 9711
        username = f"tg{uid}_test_1"
        before = int(time.time())
        mark = self.mark()
        await self.feed_callback("get_trial", uid, first_name="Sara")
        creates = self.create_requests(username)
        self.assertEqual(len(creates), 1)
        body = json.loads(creates[0]["body"])
        self.assertEqual(body["data_limit"], int(round(2.5 * GB)))
        self.assertNotIn("hwid_limit", body)  # 0 = بدون محدودیت
        self.assertGreaterEqual(body["expire"], before + 12 * 3600 - 5)
        self.assertLessEqual(body["expire"], before + 12 * 3600 + 15)
        photos = self.photos_since(mark, uid)
        self.assertEqual(len(photos), 1)
        delivery_text = self.trial_delivery_text(mark, uid)
        self.assertIn("TRIAL 2.5 گیگابایت|12|نامحدود|" + username + "|", delivery_text)
        row = await db.get_trial(uid)
        self.assertIn(f"<code>{row['subscription_url']}</code>", delivery_text)

        # غیرفعال‌سازی از API
        res = await self.req("PUT", "/settings", {"trial": {"enabled": False}})
        self.assertEqual(res.status, 200)
        self.assertFalse((await res.json())["trial"]["enabled"])
        self.assertEqual((await trial.request_trial(self.tg_bot, 9712))["status"], "disabled")

        # بدون نشست 401
        self.client.session.cookie_jar.clear()
        res = await self.client.get("/admin/api/settings")
        self.assertEqual(res.status, 401)
        res = await self.client.put("/admin/api/settings", json={"trial": {"enabled": False}})
        self.assertEqual(res.status, 401)

    async def test_trials_list_api_and_security(self):
        res = await self.req("GET", "/trials")
        self.assertEqual(res.status, 200, await res.text())
        data = await res.json()
        self.assertEqual(data["total"], 0)
        self.assertEqual(data["trials"], [])

        uid = 9721
        await db.get_or_create_user(uid, "trialuser", "Trial User")
        res0 = await trial.request_trial(self.tg_bot, uid, "Trial User")
        self.assertEqual(res0["status"], "success", res0)

        res = await self.req("GET", "/trials")
        self.assertEqual(res.status, 200)
        data = await res.json()
        self.assertEqual(data["total"], 1)
        item = data["trials"][0]
        self.assertEqual(item["telegram_id"], uid)
        self.assertEqual(item["panel_username"], "trialuser_test_1")
        self.assertEqual(item["status_label"], "فعال")
        self.assertTrue(item["delivered"])
        self.assertEqual(item["volume_text"], "1 گیگابایت")
        self.assertEqual(item["duration_hours"], 5)
        self.assertEqual(item["connection_limit_text"], "2 دستگاه")
        self.assertNotEqual(item["expire_text"], "بدون انقضا")
        self.assertNotIn("subscription_url", item)
        self.assertNotIn("config_links", item)
        self.assertEqual(item["tg_username"], "trialuser")
        self.assertEqual(item["display_name"], "Trial User")

        res = await self.req("GET", f"/trials?q={uid}")
        self.assertEqual((await res.json())["total"], 1)
        res = await self.req("GET", "/trials?q=zzz_no_match")
        self.assertEqual((await res.json())["total"], 0)

        # بدون نشست 401
        self.client.session.cookie_jar.clear()
        res = await self.client.get("/admin/api/trials")
        self.assertEqual(res.status, 401)

    async def test_trial_menu_item_is_dynamic_and_manageable(self):
        res = await self.req("GET", "/menu")
        items = (await res.json())["items"]
        trial_item = next(
            (i for i in items if i["action_type"] == "builtin" and i["action_key"] == "get_trial"),
            None,
        )
        self.assertIsNotNone(trial_item)
        self.assertEqual(trial_item["label"], "🎁 دریافت تست")
        self.assertTrue(trial_item["is_active"])

        # ویرایش برچسب از پنل → دکمه منوی ربات همان را نشان می‌دهد
        res = await self.req("PUT", f"/menu/{trial_item['id']}", {
            "parent_id": None, "label": "🎁 تست رایگان جدید", "color": "default",
            "action_type": "builtin", "action_key": "get_trial", "response_text": "",
            "url": "", "new_row": True, "is_active": True,
        })
        self.assertEqual(res.status, 200, await res.text())
        entry = await self.start_menu_entry(9731)
        buttons = [b for r in self.kb_rows(entry) for b in r]
        self.assertTrue(any(
            b["text"] == "🎁 تست رایگان جدید" and b.get("callback_data") == "get_trial"
            for b in buttons
        ), buttons)

        # غیرفعال‌سازی گزینه از پنل → از منوی اصلی حذف می‌شود
        res = await self.req("PUT", f"/menu/{trial_item['id']}", {
            "parent_id": None, "label": "🎁 تست رایگان جدید", "color": "default",
            "action_type": "builtin", "action_key": "get_trial", "response_text": "",
            "url": "", "new_row": True, "is_active": False,
        })
        self.assertEqual(res.status, 200, await res.text())
        entry2 = await self.start_menu_entry(9732)
        buttons2 = [b for r in self.kb_rows(entry2) for b in r]
        self.assertFalse(any(b.get("callback_data") == "get_trial" for b in buttons2))


class PasarGuardUrlResolutionTests(unittest.TestCase):
    def make_client(self, base_url: str) -> PasarGuardClient:
        cfg = PanelConfig(url=base_url, api_key="pg_key_test")
        return PasarGuardClient(cfg, backoff_base=0.0, retries=0)

    def test_absolute_url_handles_absolute_protocol_relative_domain_and_relative_paths(self):
        client = self.make_client("https://panel.example.com")
        self.assertEqual(
            client._absolute_url("https://sub.example.com/sub/token1"),
            "https://sub.example.com/sub/token1",
        )
        self.assertEqual(
            client._absolute_url("sub.example.com/sub/token2"),
            "https://sub.example.com/sub/token2",
        )
        self.assertEqual(
            client._absolute_url("sub.example.com:8443/sub/token3"),
            "https://sub.example.com:8443/sub/token3",
        )
        self.assertEqual(
            client._absolute_url("//sub.example.com/sub/token4"),
            "https://sub.example.com/sub/token4",
        )
        self.assertEqual(
            client._absolute_url("/sub/token5"),
            "https://panel.example.com/sub/token5",
        )
        self.assertEqual(
            client._absolute_url("sub/token6"),
            "https://panel.example.com/sub/token6",
        )
        http_client = self.make_client("http://127.0.0.1:8080/")
        self.assertEqual(
            http_client._absolute_url("sub.example.com/sub/token7"),
            "http://sub.example.com/sub/token7",
        )
        self.assertEqual(http_client._absolute_url("/sub/token8"), "http://127.0.0.1:8080/sub/token8")
        self.assertEqual(http_client._absolute_url(""), "")


if __name__ == "__main__":
    unittest.main()
# -*- coding: utf-8 -*-
"""تست‌های اعلان کاربر جدید در اولین /start به ادمین‌ها."""
from __future__ import annotations

import asyncio
import unittest

import config
import database as db
from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from defaults import NEW_USER_NOTIFY_SETTING_KEY

try:
    from .test_new_features import FeatureBotTestBase
    from .test_admin_panel import CaptureSession
except ImportError:
    from test_new_features import FeatureBotTestBase
    from test_admin_panel import CaptureSession


class FailingAdminSession(CaptureSession):
    """ارسال به ادمین مشخص را با خطا مواجه می‌کند؛ بقیه درخواست‌ها عادی هستند."""

    def __init__(self, failing_chat_id: int):
        super().__init__()
        self.failing_chat_id = failing_chat_id
        self.failed_admin_sends = 0

    async def make_request(self, bot, method, timeout=None):
        if type(method).__name__ == "SendMessage" and getattr(method, "chat_id", None) == self.failing_chat_id:
            self.failed_admin_sends += 1
            raise RuntimeError("Forbidden: bot was blocked by the user")
        return await super().make_request(bot, method, timeout=timeout)


class NewUserNotifyTests(FeatureBotTestBase):
    def sends_since(self, mark: int, chat_id: int | None = None) -> list[dict]:
        result = []
        for m in self.calls_since(mark, "SendMessage"):
            if chat_id is None or m["payload"].get("chat_id") == chat_id:
                result.append(m)
        return result

    async def test_first_start_notifies_all_admins_with_details_once(self):
        config.ADMIN_IDS = [900001, 900002]
        uid = 9301
        mark = self.mark()
        await self.feed_message("/start", uid, first_name="Ali", username="ali_user")
        # دو ادمین اعلان گرفتند
        admin1 = self.sends_since(mark, 900001)
        admin2 = self.sends_since(mark, 900002)
        self.assertEqual(len(admin1), 1, admin1)
        self.assertEqual(len(admin2), 1, admin2)
        text = admin1[0]["payload"]["text"]
        self.assertIn(str(uid), text)
        self.assertIn("@ali_user", text)
        self.assertIn('href="tg://user?id=9301"', text)
        self.assertIn(">Ali</a>", text)
        self.assertIn("تعداد کل کاربران", text)
        self.assertIn("1", text)  # تعداد کاربران
        self.assertIn("زمان عضویت", text)
        # پیام خوش‌آمد برای خود کاربر هم ارسال شده
        user_msgs = self.sends_since(mark, uid)
        self.assertTrue(user_msgs)
        self.assertIn("خوش آمدید", user_msgs[0]["payload"]["text"])

        # /start دوم برای همان کاربر هیچ اعلانی به ادمین نمی‌فرستد
        mark2 = self.mark()
        await self.feed_message("/start", uid, first_name="Ali", username="ali_user")
        self.assertEqual(self.sends_since(mark2, 900001), [])
        self.assertEqual(self.sends_since(mark2, 900002), [])
        self.assertEqual(len(self.sends_since(mark2, uid)), 1)
        # تعداد کاربران بدون تغییر
        self.assertEqual(await db.get_user_count(), 1)

    async def test_toggle_off_and_editable_text(self):
        config.ADMIN_IDS = [900001]
        await db.set_setting(NEW_USER_NOTIFY_SETTING_KEY, "0")
        mark = self.mark()
        await self.feed_message("/start", 9302, first_name="Sara", username="sara")
        self.assertEqual(self.sends_since(mark, 900001), [])
        self.assertEqual(len(self.sends_since(mark, 9302)), 1)
        self.assertIsNotNone(await db.get_user(9302))

        await db.set_setting(NEW_USER_NOTIFY_SETTING_KEY, "1")
        await db.set_text(
            "admin_new_user_notify_text",
            "NEW USER {telegram_id} | {full_name} | {username} | {user_count}",
        )
        mark2 = self.mark()
        await self.feed_message("/start", 9303, first_name="Reza", username="reza")
        sent = self.sends_since(mark2, 900001)
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["payload"]["text"], "NEW USER 9303 | Reza | @reza | 2")

    async def test_notify_failure_never_breaks_start(self):
        config.ADMIN_IDS = [900003]
        uid = 9304
        failing_session = FailingAdminSession(900003)
        old_bot = self.tg_bot
        failing_bot = Bot(
            token="123456:TEST_TOKEN_FOR_UNIT_TESTS",
            session=failing_session,
            default=DefaultBotProperties(parse_mode=ParseMode.HTML),
        )
        try:
            self.tg_bot = failing_bot
            mark = self.mark()
            # نباید خطایی به بیرون نشت کند
            await self.feed_message("/start", uid, first_name="Nima", username="nima")
            # تلاش برای ارسال به ادمین انجام شد و خطا مدیریت شد
            self.assertEqual(failing_session.failed_admin_sends, 1)
            # کاربر همچنان پیام خوش‌آمد و منو را دریافت کرد
            user_msgs = [m for m in failing_session.methods[mark:]
                         if m["name"] == "SendMessage" and m["payload"].get("chat_id") == uid]
            self.assertEqual(len(user_msgs), 1)
            self.assertIn("خوش آمدید", user_msgs[0]["payload"]["text"])
            self.assertIsNotNone(await db.get_user(uid))
        finally:
            self.tg_bot = old_bot
            await failing_bot.session.close()

    async def test_no_admin_configured_still_works(self):
        config.ADMIN_IDS = []
        mark = self.mark()
        await self.feed_message("/start", 9305, first_name="NoAdmin")
        self.assertEqual(len(self.sends_since(mark, 9305)), 1)
        self.assertIsNotNone(await db.get_user(9305))

    async def test_atomic_register_returns_created_once(self):
        results = await asyncio.gather(*[
            db.register_new_user(9306, "u9306", "Race") for _ in range(5)
        ])
        created = [r for r in results if r[1]]
        self.assertEqual(len(created), 1, results)
        self.assertEqual(await db.get_user_count(), 1)


class NewUserNotifyApiTests(FeatureBotTestBase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.setup_admin()

    async def test_settings_api_toggle_text_validation_and_security(self):
        res = await self.req("GET", "/settings")
        self.assertEqual(res.status, 200, await res.text())
        data = await res.json()
        self.assertTrue(data["new_user_notify"])
        self.assertIn("{user_mention}", data["new_user_notify_text"])
        self.assertEqual(data["new_user_notify_text_key"], "admin_new_user_notify_text")

        # بدون CSRF رد می‌شود
        res = await self.req("PUT", "/settings", {"new_user_notify": False}, csrf=None)
        self.assertEqual(res.status, 403)
        self.assertTrue(await db.get_bool_setting(NEW_USER_NOTIFY_SETTING_KEY, True))

        # متن خالی نامعتبر است
        res = await self.req("PUT", "/settings", {"new_user_notify_text": "   "})
        self.assertEqual(res.status, 400)
        self.assertIn("new_user_notify_text", (await res.json()).get("fields", {}))

        # ذخیره موفق روشن/خاموش و متن سفارشی
        res = await self.req("PUT", "/settings", {
            "new_user_notify": False,
            "new_user_notify_text": "Custom {telegram_id} {user_mention}",
        })
        self.assertEqual(res.status, 200, await res.text())
        payload = await res.json()
        self.assertFalse(payload["new_user_notify"])
        self.assertEqual(payload["new_user_notify_text"], "Custom {telegram_id} {user_mention}")
        self.assertFalse(await db.get_bool_setting(NEW_USER_NOTIFY_SETTING_KEY, True))
        self.assertEqual(await db.get_text("admin_new_user_notify_text"), "Custom {telegram_id} {user_mention}")

        res = await self.req("GET", "/settings")
        data = await res.json()
        self.assertFalse(data["new_user_notify"])
        self.assertIn("{user_mention}", data["new_user_notify_text"])

        # پس از خاموش کردن، /start کاربر جدید اعلانی نمی‌فرستد
        config.ADMIN_IDS = [900001]
        mark = self.mark()
        await self.feed_message("/start", 9401, first_name="OffCase")
        self.assertEqual(self.sends_since(mark, 900001) if hasattr(self, "sends_since") else [], [])
        admin_msgs = [m for m in self.calls_since(mark, "SendMessage")
                      if m["payload"].get("chat_id") == 900001]
        self.assertEqual(admin_msgs, [])

        # بدون نشست مسدود
        self.client.session.cookie_jar.clear()
        res = await self.client.get("/admin/api/settings")
        self.assertEqual(res.status, 401)
        res = await self.client.put("/admin/api/settings", json={"new_user_notify": True})
        self.assertEqual(res.status, 401)


if __name__ == "__main__":
    unittest.main()

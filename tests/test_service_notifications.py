# -*- coding: utf-8 -*-
"""تست‌های Feature 3: اعلان‌های کمبود حجم / نزدیک انقضا / انقضا / پایان حجم."""
from __future__ import annotations

import time
import unittest

import aiosqlite
from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode

import config
import database as db
import pasarguard
import provisioning
import service_notifications as sn
from callback_data import EndedServiceCallback
from pasarguard import PasarGuardNotFound, PasarGuardUnavailable
from tests.mock_pasarguard import MockPasarguardServer, _to_iso

try:
    from .test_new_features import FeatureBotTestBase
    from .test_admin_panel import CaptureSession
except ImportError:
    from test_new_features import FeatureBotTestBase
    from test_admin_panel import CaptureSession

GB = 1024 ** 3


class BlockingSession(CaptureSession):
    """ارسال به یک chat_id مشخص را با خطای بلاک‌شدن مواجه می‌کند."""

    def __init__(self, blocked_chat_id: int):
        super().__init__()
        self.blocked_chat_id = blocked_chat_id

    async def make_request(self, bot, method, timeout=None):
        if type(method).__name__ == "SendMessage" and getattr(method, "chat_id", None) == self.blocked_chat_id:
            raise RuntimeError("Forbidden: bot was blocked by the user")
        return await super().make_request(bot, method, timeout=timeout)


class ServiceNotificationTestBase(FeatureBotTestBase):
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
        self._old_sn_cfg = {
            "SERVICE_NOTIFY_INTERVAL_MINUTES": getattr(config, "SERVICE_NOTIFY_INTERVAL_MINUTES", None),
            "SERVICE_NOTIFY_BATCH_SIZE": getattr(config, "SERVICE_NOTIFY_BATCH_SIZE", None),
            "SERVICE_NOTIFY_BATCH_DELAY_SECONDS": getattr(config, "SERVICE_NOTIFY_BATCH_DELAY_SECONDS", None),
            "SERVICE_NOTIFY_SEND_DELAY_SECONDS": getattr(config, "SERVICE_NOTIFY_SEND_DELAY_SECONDS", None),
        }
        config.SERVICE_NOTIFY_BATCH_SIZE = 2
        config.SERVICE_NOTIFY_BATCH_DELAY_SECONDS = 0
        config.SERVICE_NOTIFY_SEND_DELAY_SECONDS = 0
        pasarguard.reset_token_cache()

    async def asyncTearDown(self):
        pasarguard.reset_token_cache()
        await self.mock.stop()
        for key, value in self._old_sn_cfg.items():
            if value is None:
                if hasattr(config, key):
                    delattr(config, key)
            else:
                setattr(config, key, value)
        await super().asyncTearDown()

    async def make_service(self, uid: int, username: str, *, total_bytes: int,
                           used_bytes: int, expire_ts: int, status: str = "active",
                           plan_key: str = "vol_30") -> int:
        await db.get_or_create_user(uid, f"u{uid}", f"User{uid}")
        self.state.user_id_counter += 1
        uid_panel = self.state.user_id_counter
        self.state.users[username] = {
            "id": uid_panel,
            "username": username,
            "status": status,
            "used_traffic": int(used_bytes),
            "data_limit": int(total_bytes),
            "expire": _to_iso(expire_ts),
            "group_ids": [1],
            "note": "",
            "data_limit_reset_strategy": "no_reset",
            "sub_token": f"tok{uid_panel}",
            "created_at": "2026-01-01T00:00:00Z",
        }
        tx_id = await db.create_transaction(
            uid, 90000, "purchase", "provisioned", plan_key=plan_key,
            payment_state="legacy_charged",
        )
        await db.get_or_create_service_record(tx_id, uid, username)
        await db.update_service_record(
            tx_id, status="provisioned", applied=1, action="create",
            panel_username=username, data_limit_bytes=int(total_bytes),
            expire_at=int(expire_ts or 0),
            subscription_url=f"{self.state.base_url}/sub/tok{uid_panel}",
        )
        return tx_id

    async def make_trial(self, uid: int, *, total_bytes: int, used_bytes: int,
                         expire_ts: int, status: str = "active",
                         username: str | None = None) -> str:
        username = username or f"tg{uid}_test"
        await db.get_or_create_user(uid, f"u{uid}", f"User{uid}")
        slot = await db.claim_trial_slot(uid, int(total_bytes), 5, 2)
        self.assertEqual(slot["action"], "create", slot)
        await db.set_trial_panel_username(uid, username)
        self.state.user_id_counter += 1
        uid_panel = self.state.user_id_counter
        self.state.users[username] = {
            "id": uid_panel,
            "username": username,
            "status": status,
            "used_traffic": int(used_bytes),
            "data_limit": int(total_bytes),
            "hwid_limit": 2,
            "expire": _to_iso(expire_ts),
            "group_ids": [1],
            "note": "",
            "data_limit_reset_strategy": "no_reset",
            "sub_token": f"tok{uid_panel}",
            "created_at": "2026-01-01T00:00:00Z",
        }
        await db.mark_trial_active(
            uid,
            subscription_url=f"{self.state.base_url}/sub/tok{uid_panel}",
            config_links=[],
            expire_at=int(expire_ts or 0),
            panel_user_id=uid_panel,
            delivered=True,
        )
        return username

    def user_msgs_since(self, mark: int, chat_id: int | None = None) -> list[dict]:
        result = []
        for m in self.calls_since(mark, "SendMessage"):
            if chat_id is None or m["payload"].get("chat_id") == chat_id:
                result.append(m)
        return result

    @staticmethod
    def extract_button_texts(payload: dict) -> list[tuple[str, str]]:
        markup = payload.get("reply_markup") or {}
        return [
            (b.get("text"), b.get("callback_data"))
            for row in (markup.get("inline_keyboard") or [])
            for b in row
        ]


class ServiceNotificationFlowTests(ServiceNotificationTestBase):
    async def test_low_and_critical_volume_once_and_buttons(self):
        now = int(time.time())
        expire = now + 20 * 86400
        total = 10 * GB
        uid = 9801
        await self.make_service(uid, "tg9801_1", total_bytes=total,
                                used_bytes=int(total * 0.85), expire_ts=expire)
        # 15% باقی‌مانده → اعلان عادی ≤20
        mark = self.mark()
        stats = await sn.check_services(self.tg_bot, now=now)
        self.assertEqual(stats["notified"], 1, stats)
        msgs = self.user_msgs_since(mark, uid)
        self.assertEqual(len(msgs), 1)
        payload = msgs[0]["payload"]
        self.assertIn("۳۰ گیگابایت", payload["text"])  # plan title vol_30
        self.assertIn("1.5 گیگابایت", payload["text"])
        self.assertIn("15٪", payload["text"])
        btns = self.extract_button_texts(payload)
        self.assertEqual([b[1] for b in btns], ["menu_renew", "menu_my_services"])
        self.assertIn("تمدید", btns[0][0])
        self.assertIn("سرویس‌های من", btns[1][0])

        # بررسی دوباره → تکرار نمی‌شود
        mark2 = self.mark()
        stats2 = await sn.check_services(self.tg_bot, now=now + 10)
        self.assertEqual(stats2["notified"], 0, stats2)
        self.assertEqual(self.user_msgs_since(mark2, uid), [])

        # مصرف بیشتر → 4% باقی‌مانده → هشدار شدید ≤5
        self.state.users["tg9801_1"]["used_traffic"] = int(total * 0.96)
        mark3 = self.mark()
        stats3 = await sn.check_services(self.tg_bot, now=now + 20)
        self.assertEqual(stats3["notified"], 1, stats3)
        msgs3 = self.user_msgs_since(mark3, uid)
        self.assertEqual(len(msgs3), 1)
        self.assertIn("هشدار فوری", msgs3[0]["payload"]["text"])

        mark4 = self.mark()
        stats4 = await sn.check_services(self.tg_bot, now=now + 30)
        self.assertEqual(stats4["notified"], 0)
        self.assertEqual(self.user_msgs_since(mark4, uid), [])

    async def test_expiry_critical_expiry_expired_and_exhausted(self):
        now = int(time.time())
        total = 10 * GB
        # 1) انقضا ≤3 روز → expiry
        uid1 = 9811
        self.state.user_id_counter += 1
        await self.make_service(uid1, "tg9811_1", total_bytes=total,
                                used_bytes=0, expire_ts=now + 2 * 86400 + 3600)
        # 2) انقضا ≤1 روز → critical expiry
        uid2 = 9812
        await self.make_service(uid2, "tg9812_1", total_bytes=total,
                                used_bytes=0, expire_ts=now + 12 * 3600)
        mark = self.mark()
        stats = await sn.check_services(self.tg_bot, now=now)
        self.assertEqual(stats["notified"], 2, stats)
        text = self.user_msgs_since(mark, uid1)[0]["payload"]["text"]
        self.assertIn("به زودی منقضی", text)
        self.assertIn("۳۰ گیگابایت", text)
        text2 = self.user_msgs_since(mark, uid2)[0]["payload"]["text"]
        self.assertIn("کمتر از", text2)
        self.assertIn("تمدید", text2)
        # تکرار نمی‌شود
        mark2 = self.mark()
        await sn.check_services(self.tg_bot, now=now + 60)
        self.assertEqual(self.user_msgs_since(mark2, uid1), [])
        self.assertEqual(self.user_msgs_since(mark2, uid2), [])

        # 3) سرویس منقضی‌شده → اعلان «پایان سرویس» (متن سرویس پولی + دکمه تمدید)
        uid3 = 9813
        tx3 = await self.make_service(uid3, "tg9813_1", total_bytes=total,
                                      used_bytes=0, expire_ts=now - 3600, status="expired")
        mark4 = self.mark()
        stats4 = await sn.check_services(self.tg_bot, now=now)
        # هم uid1 هم uid3 ممکن است اعلان بگیرند؟ uid1 انقضا 2 روز + 1 ساعت هنوز >1 روز
        # و expiry قبلاً ارسال شده؛ پس فقط uid3
        self.assertEqual(stats4["notified"], 1, stats4)
        ended_msg3 = self.user_msgs_since(mark4, uid3)[0]["payload"]
        text3 = ended_msg3["text"]
        self.assertIn("سرویس شما با نام کاربری tg9813_1 به پایان رسیده است", text3)
        self.assertIn("تمدید سرویس", text3)
        self.assertEqual(
            self.extract_button_texts(ended_msg3),
            [("تمدید سرویس", EndedServiceCallback(kind="paid", service_id=tx3).pack())],
        )
        state3 = await db.get_service_notification_state("tg9813_1")
        self.assertEqual(state3["ended_sent"], 1)
        mark5 = self.mark()
        await sn.check_services(self.tg_bot, now=now + 60)
        self.assertEqual(self.user_msgs_since(mark5, uid3), [])

        # 4) حجم کاملاً مصرف‌شده (سرویس فعال، حجم 100٪) → همان اعلان پایان سرویس
        uid4 = 9814
        tx4 = await self.make_service(uid4, "tg9814_1", total_bytes=total,
                                      used_bytes=total, expire_ts=now + 20 * 86400)
        mark6 = self.mark()
        stats6 = await sn.check_services(self.tg_bot, now=now)
        self.assertEqual(stats6["notified"], 1, stats6)
        ended_msg4 = self.user_msgs_since(mark6, uid4)[0]["payload"]
        text4 = ended_msg4["text"]
        self.assertIn("سرویس شما با نام کاربری tg9814_1 به پایان رسیده است", text4)
        self.assertNotIn("سرویس‌ تست", text4)
        self.assertIn("تمدید سرویس", text4)
        self.assertEqual(
            self.extract_button_texts(ended_msg4),
            [("تمدید سرویس", EndedServiceCallback(kind="paid", service_id=tx4).pack())],
        )
        mark7 = self.mark()
        await sn.check_services(self.tg_bot, now=now + 60)
        self.assertEqual(self.user_msgs_since(mark7, uid4), [])

    async def test_flags_reset_after_volume_added_or_expiry_extended(self):
        now = int(time.time())
        total = 10 * GB
        uid = 9821
        username = "tg9821_1"
        await self.make_service(uid, username, total_bytes=total,
                                used_bytes=int(total * 0.85), expire_ts=now + 2 * 86400)
        stats = await sn.check_services(self.tg_bot, now=now)
        self.assertEqual(stats["notified"], 1, stats)
        # اعلان کم‌حجم + نزدیک انقضا: این دور یکی (حجم) ارسال شد؛ پرچم ذخیره شد
        state = await db.get_service_notification_state(username)
        self.assertEqual(state["low_volume_sent"], 1)

        # افزایش حجم در پنل: 20GB با 18GB مصرف → 10% باقی‌مانده (هنوز کم)؛
        # تشخیص افزایش حجم پرچم‌ها را ریست می‌کند و دوباره اعلان کم‌حجم می‌رود
        self.state.users[username]["data_limit"] = 20 * GB
        self.state.users[username]["used_traffic"] = int(18 * GB)
        self.state.users[username]["expire"] = _to_iso(now + 30 * 86400)
        mark = self.mark()
        stats2 = await sn.check_services(self.tg_bot, now=now + 10)
        self.assertEqual(stats2["notified"], 1, stats2)
        self.assertIn("2 گیگابایت", self.user_msgs_since(mark, uid)[0]["payload"]["text"])
        state2 = await db.get_service_notification_state(username)
        self.assertEqual(state2["low_volume_sent"], 1)
        self.assertEqual(state2["last_data_limit"], 20 * GB)
        # انقضا تمدید شده و پرچم‌های انقضا در بازیابی/ریست پاک شده‌اند
        self.assertEqual(state2["expiry_sent"], 0)
        self.assertEqual(state2["critical_expiry_sent"], 0)

        # نزدیک انقضا شدن مجدد پس از تمدید → اعلان انقضا دوباره ارسال می‌شود
        self.state.users[username]["expire"] = _to_iso(now + 2 * 86400)
        mark2 = self.mark()
        stats3 = await sn.check_services(self.tg_bot, now=now + 20)
        self.assertEqual(stats3["notified"], 1, stats3)
        text3 = self.user_msgs_since(mark2, uid)[0]["payload"]["text"]
        self.assertIn("به زودی منقضی", text3)

        # ریست صریح (مثل hook پس از provisioning) نیز پرچم‌ها را پاک می‌کند
        self.state.users[username]["data_limit"] = 10 * GB
        self.state.users[username]["used_traffic"] = int(8.5 * GB)
        await db.reset_service_notifications(username)
        self.assertIsNone(await db.get_service_notification_state(username))
        mark3 = self.mark()
        stats4 = await sn.check_services(self.tg_bot, now=now + 40)
        self.assertGreaterEqual(stats4["notified"], 1)
        self.assertTrue(self.user_msgs_since(mark3, uid))

    async def test_custom_settings_and_editable_texts(self):
        now = int(time.time())
        uid = 9831
        username = "tg9831_1"
        total = 10 * GB
        await self.make_service(uid, username, total_bytes=total,
                                used_bytes=int(total * 0.75), expire_ts=now + 20 * 86400)
        await db.set_setting(sn.SETTING_LOW_PERCENT, "30")
        await db.set_setting(sn.SETTING_CRITICAL_PERCENT, "10")
        await db.set_text("service_notify_low_volume_text", "LOW {service_name} {remaining_percent} {remaining_volume}")
        await db.set_text("btn_service_notify_renew", "RENEW!")
        mark = self.mark()
        stats = await sn.check_services(self.tg_bot, now=now)
        self.assertEqual(stats["notified"], 1, stats)
        msg = self.user_msgs_since(mark, uid)[0]["payload"]
        self.assertEqual(msg["text"], "LOW ۳۰ گیگابایت 25 2.5 گیگابایت")
        btns = self.extract_button_texts(msg)
        self.assertEqual(btns[0][0], "RENEW!")

        # غیرفعال کردن کل اعلان‌ها
        await db.set_setting(sn.SETTING_ENABLED, "0")
        self.state.users[username]["used_traffic"] = int(total * 0.99)
        mark2 = self.mark()
        stats2 = await sn.check_services(self.tg_bot, now=now + 10)
        self.assertTrue(stats2["disabled"])
        self.assertEqual(self.user_msgs_since(mark2, uid), [])

        # خاموش کردن فقط اعلان حجم؛ اعلان انقضا هنوز باید کار کند
        await db.set_setting(sn.SETTING_ENABLED, "1")
        await db.set_setting(sn.SETTING_VOLUME_ENABLED, "0")
        self.state.users[username]["expire"] = _to_iso(now + 2 * 86400)
        mark3 = self.mark()
        stats3 = await sn.check_services(self.tg_bot, now=now + 20)
        self.assertEqual(stats3["notified"], 1, stats3)
        self.assertIn("به زودی منقضی", self.user_msgs_since(mark3, uid)[0]["payload"]["text"])

    async def test_blocked_deleted_outage_and_pagination(self):
        now = int(time.time())
        total = 10 * GB
        # ۴ سرویس تا با batch_size=2 دو صفحه واقعی (۳ کاربر در پنل) تست شود
        uid_ok = 9841
        uid_blocked = 9842
        uid_ok2 = 9844
        uid_deleted = 9843
        await self.make_service(uid_ok, "tg9841_1", total_bytes=total,
                                used_bytes=int(total * 0.9), expire_ts=now + 20 * 86400)
        await self.make_service(uid_blocked, "tg9842_1", total_bytes=total,
                                used_bytes=int(total * 0.9), expire_ts=now + 20 * 86400)
        await self.make_service(uid_ok2, "tg9844_1", total_bytes=total,
                                used_bytes=int(total * 0.9), expire_ts=now + 20 * 86400)
        await self.make_service(uid_deleted, "tg9843_1", total_bytes=total,
                                used_bytes=int(total * 0.9), expire_ts=now + 20 * 86400)
        # کاربر حذف‌شده در پنل (۳ کاربر در پنل می‌ماند → صفحه‌بندی ۲ صفحه‌ای با limit=2)
        del self.state.users["tg9843_1"]

        failing_session = BlockingSession(uid_blocked)
        bot2 = Bot(
            token="123456:TEST_TOKEN_FOR_UNIT_TESTS",
            session=failing_session,
            default=DefaultBotProperties(parse_mode=ParseMode.HTML),
        )
        try:
            stats = await sn.check_services(bot2, now=now)
        finally:
            await bot2.session.close()
        self.assertTrue(stats["ok"], stats)
        self.assertGreaterEqual(stats["deleted"], 1)
        self.assertEqual(stats["notified"], 2, stats)  # کاربران ok و ok2
        self.assertGreaterEqual(stats["errors"], 1)  # ارسال به کاربر بلاک‌شده
        for good_uid in (uid_ok, uid_ok2):
            ok_msgs = [m for m in failing_session.methods
                       if m["name"] == "SendMessage" and m["payload"].get("chat_id") == good_uid]
            self.assertEqual(len(ok_msgs), 1, good_uid)
        blocked_row = await db.get_user(uid_blocked)
        self.assertEqual(int(blocked_row.get("bot_blocked") or 0), 1)
        # صفحه‌بندی GET /api/users با limit/offset
        list_reqs = [r for r in self.state.requests
                     if r["method"] == "GET" and r["path"] == "/api/users"]
        self.assertGreaterEqual(len(list_reqs), 2, list_reqs)
        self.assertEqual(list_reqs[0]["query"].get("limit"), "2")
        self.assertEqual(list_reqs[0]["query"].get("offset"), "0")
        self.assertEqual(list_reqs[1]["query"].get("offset"), "2")

        # کاربر مسدود در دیتابیس نادیده گرفته می‌شود
        await db.set_ban_status(uid_ok, True)
        mark = self.mark()
        stats2 = await sn.check_services(self.tg_bot, now=now + 10)
        self.assertEqual(self.user_msgs_since(mark, uid_ok), [])
        self.assertGreaterEqual(stats2["skipped_blocked"], 1)

        # قطعی پنل: بدون استثنا و بدون ارسال
        self.state.outage = True
        mark2 = self.mark()
        stats3 = await sn.check_services(self.tg_bot, now=now + 20)
        self.assertFalse(stats3["ok"])
        self.assertEqual(stats3["notified"], 0)
        self.assertEqual(self.user_msgs_since(mark2), [])
        self.state.outage = False


class StaleSnapshotClient:
    """کلاینت جعلی: لیست کاربران snapshot قدیمی می‌دهد اما get_user پاسخ تازه دارد."""

    def __init__(self, stale_user: dict, fresh_result):
        self.stale_user = dict(stale_user)
        self.fresh_result = fresh_result
        self.get_user_calls = 0

    async def list_users(self, offset: int = 0, limit: int = 100, search: str | None = None):
        return {"users": [dict(self.stale_user)] if offset == 0 else [], "total": 1}

    async def get_user(self, username: str):
        self.get_user_calls += 1
        if isinstance(self.fresh_result, Exception):
            raise self.fresh_result
        return dict(self.fresh_result)


class EndedNotificationTests(ServiceNotificationTestBase):
    async def test_trial_ended_exact_message_once_and_button_opens_buy_flow(self):
        now = int(time.time())
        total = GB
        uid = 9861
        username = f"tg{uid}_test"
        expire_ts = now + 5 * 3600
        await self.make_trial(uid, total_bytes=total, used_bytes=0, expire_ts=expire_ts)
        # انقضا بر اساس زمان گذشته (حتی اگر status هنوز active باشد)
        check_now = expire_ts + 1

        mark = self.mark()
        stats = await sn.check_services(self.tg_bot, now=check_now)
        self.assertEqual(stats["notified"], 1, stats)
        msgs = self.user_msgs_since(mark, uid)
        self.assertEqual(len(msgs), 1, msgs)
        payload = msgs[0]["payload"]

        expected_text = (await db.get_text("service_notify_ended_trial_text")).replace(
            "{username}", username
        )
        self.assertEqual(payload["text"], expected_text)
        # عیناً متن خواسته‌شده برای سرویس تست با نام کاربری واقعی پنل
        self.assertIn("با سلام خدمت شما کاربر گرامی 👋", payload["text"])
        self.assertIn(f"سرویس شما با نام کاربری {username} به پایان رسیده است", payload["text"])
        self.assertIn("از سرویس‌ تست خودتون راضی بودین", payload["text"])
        self.assertIn("سرویس اختصاصی خودتون رو تهیه کنید", payload["text"])
        self.assertIn("🛍 برای تهیه سرویس با کیفیت می‌تونید از دکمه زیر استفاده نمایید:", payload["text"])
        self.assertNotIn("{username}", payload["text"])

        btn_cb = EndedServiceCallback(kind="trial", service_id=uid).pack()
        self.assertEqual(self.extract_button_texts(payload), [("تمدید سرویس", btn_cb)])
        state = await db.get_service_notification_state(username)
        self.assertEqual(state["ended_sent"], 1)
        self.assertEqual(state["expired_sent"], 1)

        # ارسال دوباره → بدون تکرار
        mark2 = self.mark()
        stats2 = await sn.check_services(self.tg_bot, now=check_now + 60)
        self.assertEqual(stats2["notified"], 0, stats2)
        self.assertEqual(self.user_msgs_since(mark2, uid), [])

        # دکمه «تمدید سرویس» تست → ورود به جریان عادی خرید (فهرست دسته‌بندی‌ها)
        mark3 = self.mark()
        await self.feed_callback(btn_cb, uid, first_name="Ali")
        edits = self.calls_since(mark3, "EditMessageText")
        self.assertTrue(edits, self.calls_since(mark3))
        self.assertEqual(edits[-1]["payload"]["text"], "دسته بندی سرویس مورد نظرت رو انتخاب کن.")
        labels = [b["text"] for b in self.kb_flat(edits[-1])]
        self.assertIn("نامگذاری", labels)
        self.assertIn("حجمی", labels)
        self.assertEqual(len(await db.get_user_purchases(uid)), 0)

        # جعل callback برای کاربر دیگر → رد سرورساید
        other_uid = 9862
        mark4 = self.mark()
        await self.feed_callback(btn_cb, other_uid, first_name="Other")
        answers = self.calls_since(mark4, "AnswerCallbackQuery")
        self.assertTrue(answers)
        self.assertEqual(answers[-1]["payload"].get("text"), "سرویس یافت نشد.")
        self.assertTrue(answers[-1]["payload"].get("show_alert"))
        self.assertEqual(self.calls_since(mark4, "EditMessageText"), [])

    async def test_trial_ended_by_volume_exhaustion_and_reenable_after_volume_added(self):
        now = int(time.time())
        uid = 9863
        username = f"tg{uid}_test"
        await self.make_trial(uid, total_bytes=GB, used_bytes=GB, expire_ts=now + 5 * 3600)

        mark = self.mark()
        stats = await sn.check_services(self.tg_bot, now=now)
        self.assertEqual(stats["notified"], 1, stats)
        payload = self.user_msgs_since(mark, uid)[0]["payload"]
        self.assertIn(f"سرویس شما با نام کاربری {username} به پایان رسیده است", payload["text"])
        self.assertEqual(
            self.extract_button_texts(payload),
            [("تمدید سرویس", EndedServiceCallback(kind="trial", service_id=uid).pack())],
        )
        self.assertEqual((await db.get_service_notification_state(username))["ended_sent"], 1)

        # افزودن حجم توسط ادمین → دیگر Ended نیست؛ پرچم ریست می‌شود
        self.state.users[username]["data_limit"] = 2 * GB
        self.state.users[username]["used_traffic"] = GB
        mark2 = self.mark()
        stats2 = await sn.check_services(self.tg_bot, now=now + 30)
        self.assertEqual(stats2["notified"], 0, stats2)
        self.assertEqual(self.user_msgs_since(mark2, uid), [])
        state2 = await db.get_service_notification_state(username)
        self.assertEqual(state2["ended_sent"], 0)
        self.assertEqual(state2["last_data_limit"], 2 * GB)

        # مصرف کامل حجم جدید → اعلان پایان جدید فقط یک بار
        self.state.users[username]["used_traffic"] = 2 * GB
        mark3 = self.mark()
        stats3 = await sn.check_services(self.tg_bot, now=now + 60)
        self.assertEqual(stats3["notified"], 1, stats3)
        msgs3 = self.user_msgs_since(mark3, uid)
        self.assertEqual(len(msgs3), 1)
        self.assertIn(username, msgs3[0]["payload"]["text"])
        self.assertEqual((await db.get_service_notification_state(username))["ended_sent"], 1)
        mark4 = self.mark()
        await sn.check_services(self.tg_bot, now=now + 90)
        self.assertEqual(self.user_msgs_since(mark4, uid), [])

    async def test_paid_ended_resets_after_volume_added_or_expiry_extended(self):
        now = int(time.time())
        total = 10 * GB
        # 1) پایان با اتمام حجم سپس افزایش حجم و اتمام مجدد
        uid1 = 9864
        name1 = "tg9864_1"
        await self.make_service(uid1, name1, total_bytes=total,
                                used_bytes=total, expire_ts=now + 20 * 86400)
        mark = self.mark()
        stats = await sn.check_services(self.tg_bot, now=now)
        self.assertEqual(stats["notified"], 1, stats)
        self.assertIn(name1, self.user_msgs_since(mark, uid1)[0]["payload"]["text"])
        self.assertEqual((await db.get_service_notification_state(name1))["ended_sent"], 1)

        self.state.users[name1]["data_limit"] = 20 * GB
        self.state.users[name1]["used_traffic"] = 10 * GB
        mark2 = self.mark()
        stats2 = await sn.check_services(self.tg_bot, now=now + 30)
        self.assertEqual(stats2["notified"], 0, stats2)
        self.assertEqual(self.user_msgs_since(mark2, uid1), [])
        state2 = await db.get_service_notification_state(name1)
        self.assertEqual(state2["ended_sent"], 0)
        self.assertEqual(state2["exhausted_sent"], 0)
        self.assertEqual(state2["last_data_limit"], 20 * GB)

        self.state.users[name1]["used_traffic"] = 20 * GB
        mark3 = self.mark()
        stats3 = await sn.check_services(self.tg_bot, now=now + 60)
        self.assertEqual(stats3["notified"], 1, stats3)
        msgs3 = self.user_msgs_since(mark3, uid1)
        self.assertEqual(len(msgs3), 1)
        self.assertIn("به پایان رسیده است", msgs3[0]["payload"]["text"])
        self.assertEqual((await db.get_service_notification_state(name1))["ended_sent"], 1)

        # 2) پایان با گذشت زمان، تمدید زمان، و پایان مجدد با زمان جدید
        uid2 = 9865
        name2 = "tg9865_1"
        old_expire = now + 100
        await self.make_service(uid2, name2, total_bytes=total, used_bytes=0,
                                expire_ts=old_expire)
        check_now = old_expire + 1
        mark4 = self.mark()
        stats4 = await sn.check_services(self.tg_bot, now=check_now)
        self.assertEqual(stats4["notified"], 1, stats4)
        self.assertIn(name2, self.user_msgs_since(mark4, uid2)[0]["payload"]["text"])
        self.assertEqual((await db.get_service_notification_state(name2))["ended_sent"], 1)

        new_expire = old_expire + 30 * 86400
        self.state.users[name2]["expire"] = _to_iso(new_expire)
        mark5 = self.mark()
        stats5 = await sn.check_services(self.tg_bot, now=check_now + 10)
        self.assertEqual(stats5["notified"], 0, stats5)
        self.assertEqual(self.user_msgs_since(mark5, uid2), [])
        state5 = await db.get_service_notification_state(name2)
        self.assertEqual(state5["ended_sent"], 0)
        self.assertEqual(state5["last_expire"], new_expire)

        mark6 = self.mark()
        stats6 = await sn.check_services(self.tg_bot, now=new_expire + 1)
        self.assertEqual(stats6["notified"], 1, stats6)
        self.assertEqual(len(self.user_msgs_since(mark6, uid2)), 1)
        self.assertEqual((await db.get_service_notification_state(name2))["ended_sent"], 1)

    async def test_editable_trial_paid_texts_button_label_and_toggle(self):
        now = int(time.time())
        await db.set_text("service_notify_ended_trial_text", "TRIAL-END {username}")
        await db.set_text("service_notify_ended_paid_text", "PAID-END {username}")
        await db.set_text("btn_service_notify_ended_renew", "RENEW CUSTOM")

        uid_paid = 9866
        await self.make_service(uid_paid, "tg9866_1", total_bytes=GB, used_bytes=GB,
                                expire_ts=now + 5 * 86400)
        uid_trial = 9867
        trial_name = f"tg{uid_trial}_test"
        await self.make_trial(uid_trial, total_bytes=GB, used_bytes=0,
                              expire_ts=now - 10, status="expired")

        # خاموش بودن اعلان پایان → هیچ پیامی ارسال نمی‌شود
        await db.set_setting(sn.SETTING_ENDED_ENABLED, "0")
        await db.set_setting(sn.SETTING_EXPIRED_ENABLED, "0")
        mark_off = self.mark()
        stats_off = await sn.check_services(self.tg_bot, now=now)
        self.assertEqual(stats_off["notified"], 0, stats_off)
        self.assertEqual(self.user_msgs_since(mark_off, uid_paid), [])
        self.assertEqual(self.user_msgs_since(mark_off, uid_trial), [])
        self.assertEqual((await db.get_service_notification_state("tg9866_1"))["ended_sent"], 0)
        self.assertEqual((await db.get_service_notification_state(trial_name))["ended_sent"], 0)

        # روشن کردن تنظیمات → متن‌ها و برچسب دکمه سفارشی ارسال می‌شوند
        await sn.save_settings({"ended_enabled": True})
        self.assertTrue((await sn.get_settings())["ended_enabled"])
        mark = self.mark()
        stats = await sn.check_services(self.tg_bot, now=now)
        self.assertEqual(stats["notified"], 2, stats)
        paid_msg = self.user_msgs_since(mark, uid_paid)[0]["payload"]
        trial_msg = self.user_msgs_since(mark, uid_trial)[0]["payload"]
        self.assertEqual(paid_msg["text"], "PAID-END tg9866_1")
        self.assertEqual(trial_msg["text"], f"TRIAL-END {trial_name}")
        self.assertEqual(self.extract_button_texts(paid_msg)[0][0], "RENEW CUSTOM")
        self.assertEqual(self.extract_button_texts(trial_msg)[0][0], "RENEW CUSTOM")

    async def test_paid_ended_button_renews_same_service_and_rejects_forgery(self):
        now = int(time.time())
        uid = 9881
        other_uid = 9882
        tx_id = await self.make_service(uid, "tg9881_1", total_bytes=GB, used_bytes=GB,
                                        expire_ts=now + 20 * 86400)
        await db.update_balance(uid, 100000)

        mark = self.mark()
        stats = await sn.check_services(self.tg_bot, now=now)
        self.assertEqual(stats["notified"], 1, stats)
        cb = self.extract_button_texts(self.user_msgs_since(mark, uid)[0]["payload"])[0][1]
        self.assertEqual(cb, EndedServiceCallback(kind="paid", service_id=tx_id).pack())

        # کاربر دیگر با callback دستکاری‌شده نمی‌تواند سرویس را تمدید کند
        mark2 = self.mark()
        await self.feed_callback(cb, other_uid, first_name="Other")
        answers = self.calls_since(mark2, "AnswerCallbackQuery")
        self.assertTrue(answers)
        self.assertEqual(answers[-1]["payload"].get("text"), "سرویس یافت نشد.")
        self.assertEqual(self.calls_since(mark2, "EditMessageText"), [])
        self.assertEqual(await db.get_user_purchases(other_uid), [])

        # صاحب سرویس → جریان تمدید همان سرویس (همان plan_key)
        mark3 = self.mark()
        await self.feed_callback(cb, uid, first_name="User9881")
        edits = self.calls_since(mark3, "EditMessageText")
        self.assertTrue(edits, self.calls_since(mark3))
        # The renewal button opens a quote. Only the owner confirming that quote pays.
        self.assertEqual(len(await db.get_user_transactions(uid)), 1)
        self.assertIn('tg9881_1', edits[-1]['payload']['text'])
        confirm = self.extract_button_texts(edits[-1]['payload'])[0][1]
        self.assertTrue(confirm.startswith('confirm_buy:'))
        await self.feed_callback(confirm, uid, first_name='User9881')
        edits = self.calls_since(mark3, 'EditMessageText')
        purchases = await db.get_user_purchases(uid)
        # سفارش جدید با پلن همان سرویس ساخته شده است
        txs = await db.get_user_transactions(uid)
        self.assertGreaterEqual(len(txs), 2)
        new_tx = txs[0]
        self.assertEqual(new_tx["user_id"], uid)
        self.assertEqual(new_tx["plan_key"], "vol_30")
        self.assertEqual(new_tx["type"], "purchase")
        self.assertNotEqual(new_tx["id"], tx_id)
        self.assertIn(str(new_tx["id"]), edits[-1]["payload"]["text"])
        self.assertIsInstance(purchases, list)

    async def test_ended_fresh_recheck_prevents_false_message_and_handles_errors(self):
        now = int(time.time())
        total = GB
        uid = 9871
        username = "tg9871_1"
        tx_id = await self.make_service(uid, username, total_bytes=total, used_bytes=0,
                                        expire_ts=now - 100, status="expired")
        self.assertGreater(tx_id, 0)
        stale = dict(self.state.users[username])
        fresh_active = dict(stale)
        fresh_active.update({
            "status": "active",
            "expire": _to_iso(now + 30 * 86400),
            "used_traffic": 0,
            "data_limit": total,
        })

        # snapshot قدیمی منقضی است اما بازبینی تازه پیش از ارسال → تمدیدشده؛ نباید پیام برود
        client = StaleSnapshotClient(stale, fresh_active)
        mark = self.mark()
        stats = await sn.check_services(self.tg_bot, now=now, client=client)
        self.assertEqual(client.get_user_calls, 1)
        self.assertEqual(stats["notified"], 0, stats)
        self.assertEqual(self.user_msgs_since(mark, uid), [])
        state = await db.get_service_notification_state(username)
        self.assertEqual(state["ended_sent"], 0)
        self.assertEqual(state["last_expire"], now + 30 * 86400)

        # بازبینی تازه: disabled دستی توسط ادمین → ارسال نمی‌شود
        uid_dis = 9872
        name_dis = "tg9872_1"
        await self.make_service(uid_dis, name_dis, total_bytes=total, used_bytes=total,
                                expire_ts=now - 100, status="expired")
        stale_dis = dict(self.state.users[name_dis])
        fresh_dis = dict(stale_dis, status="disabled")
        client_dis = StaleSnapshotClient(stale_dis, fresh_dis)
        mark2 = self.mark()
        stats2 = await sn.check_services(self.tg_bot, now=now, client=client_dis)
        self.assertEqual(stats2["notified"], 0, stats2)
        self.assertEqual(self.user_msgs_since(mark2, uid_dis), [])

        # بازبینی تازه: حذف‌شده در پنل → رد می‌شود
        client_gone = StaleSnapshotClient(stale_dis, PasarGuardNotFound("not found"))
        mark3 = self.mark()
        stats3 = await sn.check_services(self.tg_bot, now=now, client=client_gone)
        self.assertEqual(stats3["notified"], 0, stats3)
        self.assertGreaterEqual(stats3["deleted"], 1)
        self.assertEqual(self.user_msgs_since(mark3, uid_dis), [])

        # قطعی پنل در بازبینی تازه → چرخه متوقف، بدون ارسال؛ دور بعد با پنل سالم ارسال می‌شود
        uid_down = 9873
        name_down = "tg9873_1"
        await self.make_service(uid_down, name_down, total_bytes=total, used_bytes=total,
                                expire_ts=now - 100, status="expired")
        stale_down = dict(self.state.users[name_down])
        client_down = StaleSnapshotClient(stale_down, PasarGuardUnavailable("panel down"))
        mark4 = self.mark()
        stats4 = await sn.check_services(self.tg_bot, now=now, client=client_down)
        self.assertFalse(stats4["ok"])
        self.assertGreaterEqual(stats4["errors"], 1)
        self.assertEqual(stats4["notified"], 0)
        self.assertEqual(self.user_msgs_since(mark4, uid_down), [])
        self.assertIsNone(await db.get_service_notification_state(name_down))

        # حذف سرویس disabled از پنل تا در بررسی نهایی مزاحم نباشد
        del self.state.users[name_dis]

        # دور بعد: پنل سالم است و سرویس‌های هنوز منقضی (9871 و 9873) هر کدام یک پیام می‌گیرند
        mark5 = self.mark()
        stats5 = await sn.check_services(self.tg_bot, now=now)
        self.assertEqual(stats5["notified"], 2, stats5)
        msgs5 = self.user_msgs_since(mark5, uid)
        self.assertEqual(len(msgs5), 1)
        self.assertIn(username, msgs5[0]["payload"]["text"])
        msgs_down = self.user_msgs_since(mark5, uid_down)
        self.assertEqual(len(msgs_down), 1)
        self.assertIn(name_down, msgs_down[0]["payload"]["text"])

    async def test_deleted_disabled_on_hold_and_blocked_ended_are_skipped(self):
        now = int(time.time())
        total = GB
        # حذف‌شده از پنل
        uid_deleted = 9891
        await self.make_service(uid_deleted, "tg9891_1", total_bytes=total,
                                used_bytes=total, expire_ts=now - 10)
        del self.state.users["tg9891_1"]
        # disabled دستی
        uid_disabled = 9892
        await self.make_service(uid_disabled, "tg9892_1", total_bytes=total,
                                used_bytes=total, expire_ts=now - 10, status="disabled")
        # on_hold
        uid_hold = 9893
        await self.make_service(uid_hold, "tg9893_1", total_bytes=total,
                                used_bytes=total, expire_ts=now - 10, status="on_hold")

        mark = self.mark()
        stats = await sn.check_services(self.tg_bot, now=now)
        self.assertEqual(stats["notified"], 0, stats)
        self.assertGreaterEqual(stats["deleted"], 1)
        self.assertGreaterEqual(stats["skipped"], 2)
        self.assertEqual(self.user_msgs_since(mark), [])
        for name in ("tg9891_1", "tg9892_1", "tg9893_1"):
            self.assertIsNone(await db.get_service_notification_state(name))

        # کاربر بلاک‌کرده ربات: خطا مدیریت می‌شود، کاربر inactive علامت می‌خورد، job نمی‌خوابد
        uid_blocked = 9894
        await self.make_service(uid_blocked, "tg9894_1", total_bytes=total,
                                used_bytes=total, expire_ts=now + 10 * 86400)
        session = BlockingSession(uid_blocked)
        bot2 = Bot(
            token="123456:TEST_TOKEN_FOR_UNIT_TESTS",
            session=session,
            default=DefaultBotProperties(parse_mode=ParseMode.HTML),
        )
        try:
            stats_blocked = await sn.check_services(bot2, now=now)
        finally:
            await bot2.session.close()
        self.assertTrue(stats_blocked["ok"], stats_blocked)
        self.assertGreaterEqual(stats_blocked["errors"], 1)
        self.assertEqual(stats_blocked["notified"], 0, stats_blocked)
        blocked_user = await db.get_user(uid_blocked)
        self.assertEqual(int(blocked_user.get("bot_blocked") or 0), 1)
        blocked_state = await db.get_service_notification_state("tg9894_1")
        self.assertEqual(blocked_state["ended_sent"], 0)

        # دور بعد کاربر بلاک‌شده نادیده گرفته می‌شود و ارسال مجدد تلاش نمی‌شود
        mark2 = self.mark()
        stats2 = await sn.check_services(self.tg_bot, now=now + 30)
        self.assertEqual(self.user_msgs_since(mark2, uid_blocked), [])
        self.assertGreaterEqual(stats2["skipped_blocked"], 1)

    async def test_migration_backfills_ended_sent_for_legacy_notification_rows(self):
        async with aiosqlite.connect(db.DB_NAME) as conn:
            await conn.execute("DROP TABLE service_notifications")
            await conn.execute(
                """CREATE TABLE service_notifications (
                    panel_username TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    low_volume_sent INTEGER NOT NULL DEFAULT 0,
                    critical_volume_sent INTEGER NOT NULL DEFAULT 0,
                    expiry_sent INTEGER NOT NULL DEFAULT 0,
                    critical_expiry_sent INTEGER NOT NULL DEFAULT 0,
                    expired_sent INTEGER NOT NULL DEFAULT 0,
                    exhausted_sent INTEGER NOT NULL DEFAULT 0,
                    last_data_limit INTEGER,
                    last_expire INTEGER,
                    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
                )"""
            )
            await conn.execute(
                """INSERT INTO service_notifications
                   (panel_username, user_id, expired_sent, exhausted_sent)
                   VALUES ('legacy_expired', 101, 1, 0), ('legacy_exhausted', 102, 0, 1),
                          ('legacy_active', 103, 0, 0)"""
            )
            await conn.commit()
        await db.init_db()
        await db.init_db()  # idempotent
        s1 = await db.get_service_notification_state("legacy_expired")
        s2 = await db.get_service_notification_state("legacy_exhausted")
        s3 = await db.get_service_notification_state("legacy_active")
        self.assertEqual(s1["ended_sent"], 1)
        self.assertEqual(s2["ended_sent"], 1)
        self.assertEqual(s3["ended_sent"], 0)


class ServiceNotificationSettingsApiTests(ServiceNotificationTestBase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.setup_admin()

    async def test_settings_api_defaults_validation_persist_and_security(self):
        res = await self.req("GET", "/settings")
        self.assertEqual(res.status, 200, await res.text())
        data = await res.json()
        sn_data = data["service_notify"]
        self.assertTrue(sn_data["enabled"])
        self.assertTrue(sn_data["volume_enabled"])
        self.assertTrue(sn_data["expiry_enabled"])
        self.assertTrue(sn_data["expired_enabled"])
        self.assertTrue(sn_data["ended_enabled"])
        self.assertEqual(sn_data["low_volume_percent"], 20)
        self.assertEqual(sn_data["critical_volume_percent"], 5)
        self.assertEqual(sn_data["expiry_days"], 3)
        self.assertEqual(sn_data["critical_expiry_days"], 1)
        self.assertIn("service_notify_low_volume_text", data["service_notify_texts"])
        self.assertIn("service_notify_ended_trial_text", data["service_notify_texts"])
        self.assertIn("service_notify_ended_paid_text", data["service_notify_texts"])
        self.assertIn("btn_service_notify_ended_renew", data["service_notify_text_keys"])
        self.assertEqual(data["service_notify_interval_minutes"], 5)

        # بدون CSRF 403
        res = await self.req("PUT", "/settings", {"service_notify": {"enabled": False}}, csrf=None)
        self.assertEqual(res.status, 403)

        # آستانه شدید > آستانه عادی → 400
        res = await self.req("PUT", "/settings", {"service_notify": {
            "low_volume_percent": 10, "critical_volume_percent": 15,
        }})
        self.assertEqual(res.status, 400)
        fields = (await res.json()).get("fields", {})
        self.assertIn("service_notify.critical_volume_percent", fields)
        res = await self.req("PUT", "/settings", {"service_notify": {
            "expiry_days": 2, "critical_expiry_days": 3,
        }})
        self.assertEqual(res.status, 400)
        self.assertIn("service_notify.critical_expiry_days", (await res.json()).get("fields", {}))
        # خارج از بازه
        for bad in (0, 100, "abc", None, True):
            res = await self.req("PUT", "/settings", {"service_notify": {"low_volume_percent": bad}})
            self.assertEqual(res.status, 400, bad)

        # ذخیره معتبر
        res = await self.req("PUT", "/settings", {"service_notify": {
            "enabled": True,
            "volume_enabled": False,
            "expiry_enabled": True,
            "expired_enabled": False,
            "low_volume_percent": 25,
            "critical_volume_percent": 10,
            "expiry_days": 5,
            "critical_expiry_days": 2,
        }})
        self.assertEqual(res.status, 200, await res.text())
        saved = (await res.json())["service_notify"]
        self.assertFalse(saved["volume_enabled"])
        self.assertFalse(saved["expired_enabled"])
        self.assertFalse(saved["ended_enabled"])
        self.assertEqual(saved["low_volume_percent"], 25)
        self.assertEqual(saved["critical_volume_percent"], 10)
        self.assertEqual(saved["expiry_days"], 5)
        self.assertEqual(saved["critical_expiry_days"], 2)
        self.assertEqual((await sn.get_settings())["low_volume_percent"], 25)
        self.assertEqual(await db.get_setting(sn.SETTING_EXPIRY_DAYS), "5")

        # متن اعلان‌ها در تب متن‌ها قابل ویرایش است
        res = await self.req("PUT", "/texts/service_notify_low_volume_text", {
            "value": "CUSTOM LOW {remaining_percent}",
        })
        self.assertEqual(res.status, 200, await res.text())
        self.assertEqual(await db.get_text("service_notify_low_volume_text"), "CUSTOM LOW {remaining_percent}")
        for key, value in (
            ("service_notify_ended_trial_text", "TRIAL ENDED {username}"),
            ("service_notify_ended_paid_text", "PAID ENDED {username}"),
            ("btn_service_notify_ended_renew", "RENEW NOW"),
        ):
            res = await self.req("PUT", f"/texts/{key}", {"value": value})
            self.assertEqual(res.status, 200, await res.text())
            self.assertEqual(await db.get_text(key), value)

        # روشن کردن مجدد اعلان پایان با کلید جدید ended_enabled
        res = await self.req("PUT", "/settings", {"service_notify": {"ended_enabled": True}})
        self.assertEqual(res.status, 200, await res.text())
        saved2 = (await res.json())["service_notify"]
        self.assertTrue(saved2["ended_enabled"])
        self.assertTrue(saved2["expired_enabled"])

        # بدون نشست 401
        self.client.session.cookie_jar.clear()
        res = await self.client.get("/admin/api/settings")
        self.assertEqual(res.status, 401)
        res = await self.client.put("/admin/api/settings", json={"service_notify": {"enabled": False}})
        self.assertEqual(res.status, 401)


if __name__ == "__main__":
    unittest.main()

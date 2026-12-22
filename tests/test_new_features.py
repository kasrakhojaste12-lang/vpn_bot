# -*- coding: utf-8 -*-
"""تست‌های سه قابلیت جدید: پیام همگانی، کدهای تخفیف و انقضای پلن/تمدید."""
from __future__ import annotations

import asyncio
import io
import json
import time
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import aiohttp
import aiosqlite
from aiohttp import FormData
from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramRetryAfter,
)
from aiogram.methods import SendMessage as TgSendMessage
from aiogram.types import CallbackQuery, Chat, Message, MessageEntity, PhotoSize, Update, User

import broadcast
import config
import database as db
import discounts
import filters
import instant_delivery
import menu_service
import pasarguard
import provisioning
import services
from handlers import common_handlers, purchase_handlers, user_handlers
from tests.mock_pasarguard import MockPasarguardServer

try:
    from .test_admin_panel import BasePanelTest, CaptureSession, get_shared_dispatcher
except ImportError:  # اجرای مستقیم
    from test_admin_panel import BasePanelTest, CaptureSession, get_shared_dispatcher

ADMIN_ID = 900001
CALLBACK_BOT_ID = 123456


class FeatureBotTestBase(BasePanelTest):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        await broadcast.stop_worker()
        self._old_filter_admins = filters.ADMIN_IDS
        self._old_config_admins = config.ADMIN_IDS
        filters.ADMIN_IDS = [ADMIN_ID]
        config.ADMIN_IDS = [ADMIN_ID]
        self.session = CaptureSession()
        self.tg_bot = Bot(
            token="123456:TEST_TOKEN_FOR_UNIT_TESTS",
            session=self.session,
            default=DefaultBotProperties(parse_mode=ParseMode.HTML),
        )
        self.dp = get_shared_dispatcher()
        self.update_id = 9000

    async def asyncTearDown(self):
        await broadcast.stop_worker()
        await self.tg_bot.session.close()
        filters.ADMIN_IDS = self._old_filter_admins
        config.ADMIN_IDS = self._old_config_admins
        await super().asyncTearDown()

    # ---------- helpers ----------
    def mark(self) -> int:
        return len(self.session.methods)

    def calls_since(self, mark: int, name: str | None = None) -> list[dict]:
        return [
            m for m in self.session.methods[mark:]
            if name is None or m["name"] == name
        ]

    def last_method(self, name: str | None = None):
        for entry in reversed(self.session.methods):
            if name is None or entry["name"] == name:
                return entry
        return None

    def kb_flat(self, entry: dict) -> list[dict]:
        markup = entry["payload"].get("reply_markup") or {}
        return [b for row in (markup.get("inline_keyboard") or []) for b in row]

    def confirmation_button(self) -> str:
        buttons = self.kb_flat(self.last_method("EditMessageText"))
        callback = next(b["callback_data"] for b in buttons if b.get("callback_data", "").startswith("confirm_buy:"))
        self.assertRegex(callback, r"^confirm_buy:[0-9a-f]{32}$")
        return callback

    def texts_since(self, mark: int) -> list[str]:
        result = []
        for m in self.calls_since(mark):
            if m["name"] in ("SendMessage", "EditMessageText"):
                text = m["payload"].get("text")
                if text:
                    result.append(text)
        return result

    async def feed_message(self, text: str, user_id: int, first_name: str = "User",
                           username: str | None = None):
        self.update_id += 1
        entities = None
        if text.startswith("/"):
            token = text.split()[0]
            entities = [MessageEntity(type="bot_command", offset=0, length=len(token))]
        update = Update(
            update_id=self.update_id,
            message=Message(
                message_id=self.update_id,
                date=datetime.now(),
                chat=Chat(id=user_id, type="private"),
                from_user=User(id=user_id, is_bot=False, first_name=first_name,
                               username=username or f"u{user_id}"),
                text=text,
                entities=entities,
            ),
        )
        await self.dp.feed_update(self.tg_bot, update)

    async def feed_callback(self, data: str, user_id: int, first_name: str = "User",
                            message_text: str = "منو", message_id: int = 10):
        self.update_id += 1
        update = Update(
            update_id=self.update_id,
            callback_query=CallbackQuery(
                id=f"cb{self.update_id}",
                from_user=User(id=user_id, is_bot=False, first_name=first_name,
                               username=f"u{user_id}"),
                chat_instance="test-chat-instance",
                data=data,
                message=Message(
                    message_id=message_id,
                    date=datetime.now(),
                    chat=Chat(id=user_id, type="private"),
                    from_user=User(id=CALLBACK_BOT_ID, is_bot=True, first_name="VPN Bot"),
                    text=message_text,
                ),
            ),
        )
        await self.dp.feed_update(self.tg_bot, update)

    def fsm_context(self, user_id: int):
        return self.dp.fsm.get_context(self.tg_bot, chat_id=user_id, user_id=user_id)

    async def state_of(self, user_id: int):
        return await self.fsm_context(user_id).get_state()

    async def data_of(self, user_id: int) -> dict:
        return await self.fsm_context(user_id).get_data()

    async def start_user(self, user_id: int, balance: int = 0):
        await self.feed_message("/start", user_id, first_name=f"User{user_id}")
        await db.get_or_create_user(user_id, f"u{user_id}", f"User{user_id}")
        if balance:
            await db.update_balance(user_id, balance)


# ============================================================================
#                              کدهای تخفیف - ربات
# ============================================================================

class DiscountBotTests(FeatureBotTestBase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        # این تست‌ها مسیر قدیمی تایید دستی/بررسی را تست می‌کنند
        await instant_delivery.save_settings({"enabled": False})

    async def _apply_code(self, uid: int, code: str, plan_key: str = "vol_30",
                          press_button: bool = True) -> list[str]:
        await self.feed_callback(f"plan:{plan_key}", uid)
        if press_button:
            await self.feed_callback(f"disc_apply:{plan_key}", uid)
        mark = self.mark()
        await self.feed_message(code, uid)
        return self.texts_since(mark)

    async def _confirm(self, uid: int, plan_key: str = "vol_30") -> list[str]:
        mark = self.mark()
        self.assertEqual((await self.data_of(uid))["plan_key"], plan_key)
        await self.feed_callback(self.confirmation_button(), uid)
        return self.texts_since(mark)

    async def test_discount_limit_price_reuse_and_price_display(self):
        await db.create_discount_code(
            code="SAVE20", code_norm="SAVE20", percent=20, max_uses=2,
            per_user_limit=1, expires_at=None, allowed_plans=None, is_active=True,
        )
        for uid in (1101, 1102, 1103):
            await self.start_user(uid, balance=100000)

        # کاربر ۱: کد با حروف کوچک (غیرحساس به بزرگی/کوچکی) از دکمه کد تخفیف
        texts = await self._apply_code(1101, "save20", press_button=True)
        joined = "\n".join(texts)
        self.assertIn("SAVE20", joined)
        self.assertIn(config.format_toman(90000), joined)   # قیمت اصلی
        self.assertIn("20٪", joined)
        self.assertIn(config.format_toman(18000), joined)   # مبلغ تخفیف
        self.assertIn(config.format_toman(72000), joined)   # مبلغ نهایی
        data = await self.data_of(1101)
        self.assertEqual(int(data["discount"]["redemption_id"]) > 0, True)
        red = await db.get_discount_redemption(data["discount"]["redemption_id"])
        self.assertEqual(red["status"], "reserved")

        texts = await self._confirm(1101)
        self.assertTrue(any("خرید شما با موفقیت ثبت شد" in t for t in texts), texts)
        tx1 = (await db.get_user_transactions(1101))[0]
        self.assertEqual(tx1["amount"], 72000)
        self.assertEqual(tx1["original_amount"], 90000)
        self.assertEqual(tx1["discount_code"], "SAVE20")
        self.assertEqual(tx1["discount_amount"], 18000)
        # مبلغ هنوز کسر نشده؛ فقط رزرو (هولد) شده است
        self.assertEqual((await db.get_user(1101))["wallet_balance"], 100000)
        summary1 = await db.get_wallet_summary(1101)
        self.assertEqual(summary1["held"], 72000)
        self.assertEqual(summary1["available"], 28000)
        red = await db.get_discount_redemption(red["id"])
        self.assertEqual(red["status"], "used")
        self.assertEqual(red["transaction_id"], tx1["id"])
        self.assertEqual(red["discount_amount"], 18000)
        self.assertEqual(red["final_amount"], 72000)

        # همان کاربر دوباره همان کد را نمی‌تواند استفاده کند (سقف هر کاربر)
        texts = await self._apply_code(1101, "SAVE20", press_button=True)
        self.assertTrue(any("قبلاً از این کد تخفیف استفاده کرده‌اید" in t for t in texts), texts)
        rows = await db.list_discount_redemptions((await db.get_discount_code_by_norm("SAVE20"))["id"])
        self.assertEqual(len([r for r in rows if r["user_id"] == 1101]), 1)

        # کاربر ۲: تایپ مستقیم کد روی صفحه تأیید خرید (بدون زدن دکمه) → اسلات دوم
        texts = await self._apply_code(1102, "SaVe20", press_button=False)
        self.assertTrue(any(config.format_toman(72000) in t for t in texts), texts)
        await self._confirm(1102)
        tx2 = (await db.get_user_transactions(1102))[0]
        self.assertEqual(tx2["amount"], 72000)
        self.assertEqual((await db.get_user(1102))["wallet_balance"], 100000)
        summary2 = await db.get_wallet_summary(1102)
        self.assertEqual(summary2["held"], 72000)
        self.assertEqual(summary2["available"], 28000)

        # کاربر ۳: ظرفیت کل (۲ استفاده) پر شده → رد می‌شود
        texts = await self._apply_code(1103, "SAVE20", press_button=True)
        self.assertTrue(any("ظرفیت استفاده از این کد تخفیف به پایان رسیده" in t for t in texts), texts)
        self.assertEqual((await db.get_user(1103))["wallet_balance"], 100000)
        data3 = await self.data_of(1103)
        self.assertFalse(data3.get("discount"))

        # آمار کد
        code_row = await db.get_discount_code_by_norm("SAVE20")
        stats_rows = await db.list_discount_codes_with_stats()
        stat = next(x for x in stats_rows if x["id"] == code_row["id"])
        self.assertEqual(stat["used_count"], 2)
        self.assertEqual(stat["remaining_uses"], 0)
        self.assertEqual(stat["total_discount"], 36000)

    async def test_discount_validation_errors_expired_disabled_plan_notfound(self):
        now = int(time.time())
        await db.create_discount_code("EXPIRED10", "EXPIRED10", 10, 5, 1, now - 3600, None, True)
        await db.create_discount_code("DISABLED10", "DISABLED10", 10, 5, 1, None, None, False)
        await db.create_discount_code("PLANONLY", "PLANONLY", 10, 5, 1, None, ["vol_50"], True)
        uid = 1201
        await self.start_user(uid, balance=100000)

        texts = await self._apply_code(uid, "NOPE404")
        self.assertTrue(any("معتبر نیست" in t for t in texts), texts)
        texts = await self._apply_code(uid, "EXPIRED10")
        self.assertTrue(any("منقضی شده است" in t for t in texts), texts)
        texts = await self._apply_code(uid, "DISABLED10")
        self.assertTrue(any("غیرفعال است" in t for t in texts), texts)
        texts = await self._apply_code(uid, "PLANONLY")
        self.assertTrue(any("برای پلن انتخابی شما معتبر نیست" in t for t in texts), texts)
        # هیچ رزروی ساخته نشده و موجودی دست نخورده
        for code in ("EXPIRED10", "DISABLED10", "PLANONLY"):
            row = await db.get_discount_code_by_norm(code)
            self.assertEqual(await db.list_discount_redemptions(row["id"]), [])
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 100000)

        # همان کد PLANONLY روی پلن مجاز (vol_50) پذیرفته می‌شود
        texts = await self._apply_code(uid, "PLANONLY", plan_key="vol_50")
        self.assertTrue(any("PLANONLY" in t and config.format_toman(135000) in t for t in texts), texts)

    async def test_cancel_releases_reservation_and_remove_code_works(self):
        await db.create_discount_code("ONCE10", "ONCE10", 10, 1, 1, None, None, True)
        u201, u202 = 1301, 1302
        await self.start_user(u201, balance=100000)
        await self.start_user(u202, balance=100000)

        await self._apply_code(u201, "ONCE10")
        code = await db.get_discount_code_by_norm("ONCE10")
        reds = await db.list_discount_redemptions(code["id"])
        self.assertEqual(len(reds), 1)
        self.assertEqual(reds[0]["status"], "reserved")

        # /cancel باید رزرو را آزاد کند و منوی اصلی را نشان دهد
        mark = self.mark()
        await self.feed_message("/cancel", u201)
        texts = self.texts_since(mark)
        self.assertIn("✅ عملیات جاری لغو شد.", texts)
        self.assertIsNone(await self.state_of(u201))
        reds = await db.list_discount_redemptions(code["id"])
        self.assertEqual(reds[0]["status"], "released")

        # حالا کاربر دوم می‌تواند از تک‌ظرفیت استفاده کند؛ 10% از 90000 = 9000 → 81000
        texts = await self._apply_code(u202, "ONCE10")
        self.assertTrue(any(config.format_toman(81000) in t for t in texts), texts)
        # حذف کد پیش از پرداخت → رزرو آزاد و صفحه بدون تخفیف
        mark = self.mark()
        await self.feed_callback("disc_remove:vol_30", u202)
        answers = [m["payload"].get("text", "") for m in self.calls_since(mark, "AnswerCallbackQuery")]
        self.assertTrue(any("کد تخفیف حذف شد" in t for t in answers), answers)
        self.assertTrue(any("📦 پلن انتخابی" in t for t in self.texts_since(mark)))
        data = await self.data_of(u202)
        self.assertFalse(data.get("discount"))
        reds = await db.list_discount_redemptions(code["id"])
        self.assertEqual(reds[-1]["status"], "released")
        # خرید بدون کد با قیمت کامل انجام می‌شود
        await self._confirm(u202)
        tx = (await db.get_user_transactions(u202))[0]
        self.assertEqual(tx["amount"], 90000)
        self.assertEqual((await db.get_user(u202))["wallet_balance"], 100000)
        summary202 = await db.get_wallet_summary(u202)
        self.assertEqual(summary202["held"], 90000)
        self.assertEqual(summary202["available"], 10000)

    async def test_concurrent_reservations_never_exceed_last_slot(self):
        code_id = await db.create_discount_code("LAST1", "LAST1", 50, 1, 1, None, None, True)
        now = int(time.time())
        results = await asyncio.gather(*[
            db.reserve_discount_redemption("LAST1", 2000 + i, "vol_30", 90000, now)
            for i in range(6)
        ])
        ok = [r for r in results if r.get("ok")]
        failed = [r for r in results if not r.get("ok")]
        self.assertEqual(len(ok), 1, results)
        self.assertEqual(len(failed), 5, results)
        self.assertTrue(all(r.get("error") == "limit" for r in failed), failed)
        reds = await db.list_discount_redemptions(code_id)
        self.assertEqual(len(reds), 1)
        self.assertEqual(reds[0]["status"], "reserved")


# ============================================================================
#                              کدهای تخفیف - API پنل
# ============================================================================

class DiscountApiTests(BasePanelTest):
    async def test_discount_crud_validation_stats_and_security(self):
        # بدون ورود
        res = await self.client.get("/admin/api/discounts")
        self.assertEqual(res.status, 401)
        res = await self.client.post("/admin/api/discounts", json={"percent": 10})
        self.assertEqual(res.status, 401)
        await self.setup_admin()
        # بدون CSRF (نشست معتبر است چون setup_admin وارد شده)
        res = await self.client.post(
            "/admin/api/discounts",
            json={"code": "NOXSRF", "percent": 10},
        )
        self.assertEqual(res.status, 403)

        # ساخت با پلن محدود و تاریخ انقضا
        res = await self.req("POST", "/discounts", {
            "code": "summer20", "percent": 20, "max_uses": 2, "per_user_limit": 1,
            "expires_at": "2030-01-01T12:30", "allowed_plans": ["vol_30"], "is_active": True,
        })
        self.assertEqual(res.status, 201, await res.text())
        created = (await res.json())["discount"]
        self.assertEqual(created["code"], "summer20")
        self.assertEqual(created["percent"], 20)
        self.assertEqual(created["allowed_plans"], ["vol_30"])
        self.assertEqual(created["expires_at_local"], "2030-01-01T12:30")
        self.assertTrue(created["is_active"])
        self.assertFalse(created["is_expired"])
        code_id = created["id"]

        # کد تکراری با حروف بزرگ‌تر → 409
        res = await self.req("POST", "/discounts", {"code": "SUMMER20", "percent": 10})
        self.assertEqual(res.status, 409)
        # اعتبارسنجی‌های نامعتبر
        for bad in (
            {"code": "B", "percent": 10},
            {"code": "BAD1", "percent": 0},
            {"code": "BAD2", "percent": 101},
            {"code": "BAD3", "percent": 10, "max_uses": 0},
            {"code": "BAD4", "percent": 10, "per_user_limit": 0},
            {"code": "BAD5", "percent": 10, "expires_at": "not-a-date"},
            {"code": "BAD6", "percent": 10, "allowed_plans": ["nope_plan"]},
            {"code": "BAD7", "percent": 10, "allowed_plans": ["../evil"]},
        ):
            res = await self.req("POST", "/discounts", bad)
            self.assertEqual(res.status, 400, bad)

        # تولید خودکار کد
        res = await self.req("POST", "/discounts", {"percent": 15, "max_uses": None})
        self.assertEqual(res.status, 201, await res.text())
        auto = (await res.json())["discount"]
        self.assertRegex(auto["code"], r"^[A-Z0-9]{8}$")
        self.assertIsNone(auto["max_uses"])
        self.assertIsNone(auto["remaining_uses"])

        # ویرایش جزئی (فعال/غیرفعال)
        res = await self.req("PUT", f"/discounts/{code_id}", {"is_active": False})
        self.assertEqual(res.status, 200, await res.text())
        self.assertFalse((await res.json())["discount"]["is_active"])
        self.assertEqual((await res.json())["discount"]["code"], "summer20")

        # ویرایش کامل
        res = await self.req("PUT", f"/discounts/{code_id}", {
            "code": "SUMMER25", "percent": 25, "max_uses": 3, "per_user_limit": 2,
            "expires_at": "", "allowed_plans": [], "is_active": True,
        })
        self.assertEqual(res.status, 200, await res.text())
        updated = (await res.json())["discount"]
        self.assertEqual(updated["code"], "SUMMER25")
        self.assertEqual(updated["percent"], 25)
        self.assertIsNone(updated["expires_at"])
        self.assertTrue(updated["is_active"])

        # یک استفاده موفق برای کاربر 3001
        result = await db.reserve_discount_redemption("SUMMER25", 3001, "vol_30", 90000, int(time.time()))
        self.assertTrue(result["ok"])
        tx_id = await db.create_transaction(3001, 67500, "purchase", "provisioned", plan_key="vol_30",
                                            original_amount=90000, discount_code="SUMMER25", discount_amount=22500)
        # مصرف دستی رزرو برای تست آمار
        async with aiosqlite.connect(db.DB_NAME) as conn:
            await conn.execute(
                """UPDATE discount_redemptions
                   SET status='used', transaction_id=?, used_at=CURRENT_TIMESTAMP,
                       original_amount=90000, discount_amount=22500, final_amount=67500
                   WHERE id=?""",
                (tx_id, result["redemption_id"]),
            )
            await conn.commit()

        res = await self.req("GET", f"/discounts/{code_id}/usages")
        self.assertEqual(res.status, 200, await res.text())
        usage_data = await res.json()
        self.assertEqual(usage_data["discount"]["used_count"], 1)
        self.assertEqual(usage_data["discount"]["remaining_uses"], 2)
        self.assertEqual(usage_data["discount"]["total_discount"], 22500)
        self.assertEqual(len(usage_data["usages"]), 1)
        self.assertEqual(usage_data["usages"][0]["user_id"], 3001)
        self.assertEqual(usage_data["usages"][0]["status"], "used")
        self.assertEqual(usage_data["usages"][0]["transaction_id"], tx_id)

        # حذف
        res = await self.req("DELETE", f"/discounts/{code_id}")
        self.assertEqual(res.status, 200)
        res = await self.req("DELETE", f"/discounts/{code_id}")
        self.assertEqual(res.status, 404)


# ============================================================================
#                              پیام همگانی
# ============================================================================

class BroadcastCoreTests(BasePanelTest):
    async def _add_user(self, uid: int) -> None:
        await db.get_or_create_user(uid, f"u{uid}", f"User{uid}")

    async def _add_service(self, uid: int, expire_at: int, status: str = "provisioned"):
        tx_id = await db.create_transaction(uid, 1000, "purchase", "provisioned", plan_key="vol_30")
        username = f"tg{uid}_{tx_id}"
        await db.get_or_create_service_record(tx_id, uid, username)
        await db.update_service_record(
            tx_id, status=status, applied=1, expire_at=expire_at,
            panel_username=username,
        )

    async def test_audience_segments_exclude_blocked_and_banned(self):
        now = int(time.time())
        for uid in (4001, 4002, 4003, 4004, 4005, 4006, 4007, 4008):
            await self._add_user(uid)
        await self._add_service(4002, now + 10 * 86400)          # active
        await self._add_service(4003, now + 2 * 86400)           # near expiry (3d)
        await self._add_service(4004, now - 2 * 86400)           # expired
        await self._add_service(4005, now + 10 * 86400, status="disabled")
        await db.set_ban_status(4006, True)
        await db.mark_bot_blocked(4007, "blocked_or_deactivated")

        all_ids = await db.get_broadcast_recipient_ids("all", 3, now)
        self.assertNotIn(4006, all_ids)
        self.assertNotIn(4007, all_ids)
        for uid in (4001, 4002, 4003, 4004, 4005, 4008):
            self.assertIn(uid, all_ids)

        active = await db.get_broadcast_recipient_ids("active", 3, now)
        self.assertIn(4002, active)
        self.assertIn(4003, active)  # هنوز فعال است (نزدیک انقضا)
        self.assertNotIn(4004, active)
        self.assertNotIn(4005, active)
        self.assertNotIn(4001, active)

        no_service = await db.get_broadcast_recipient_ids("no_service", 3, now)
        self.assertIn(4001, no_service)
        self.assertIn(4008, no_service)
        self.assertNotIn(4002, no_service)
        self.assertNotIn(4002, no_service)

        expiring = await db.get_broadcast_recipient_ids("expiring", 3, now)
        self.assertIn(4003, expiring)
        self.assertIn(4004, expiring)
        self.assertNotIn(4002, expiring)
        self.assertNotIn(4001, expiring)
        self.assertNotIn(4007, expiring)

    async def test_worker_handles_429_blocked_errors_rate_limit_and_skips_blocked(self):
        now = int(time.time())
        for uid in (5001, 5002, 5003, 5004, 5005):
            await self._add_user(uid)
        bid = await db.create_broadcast(
            admin_id=ADMIN_ID, admin_username="admin", content_type="text",
            text="سلام تست", photo_id=None, parse_mode=None, audience="all", target_count=5,
        )

        class ScriptedBot:
            def __init__(self):
                self.sent = []
                self.attempts = {}

            async def send_message(self, chat_id, text, **kwargs):
                self.sent.append({"chat_id": chat_id, "text": text, "kwargs": kwargs})
                if chat_id == ADMIN_ID:
                    return None
                self.attempts[chat_id] = self.attempts.get(chat_id, 0) + 1
                method = TgSendMessage(chat_id=chat_id, text=text)
                if chat_id == 5002 and self.attempts[chat_id] == 1:
                    raise TelegramRetryAfter(method=method, message="Too Many Requests", retry_after=1)
                if chat_id == 5003:
                    raise TelegramForbiddenError(method=method, message="Forbidden: bot was blocked by the user")
                if chat_id == 5004:
                    raise TelegramBadRequest(method=method, message="Bad Request: chat not found")
                if chat_id == 5005:
                    raise RuntimeError("boom")
                return None

        bot = ScriptedBot()
        sleeps = []

        async def fake_sleep(seconds):
            sleeps.append(float(seconds))

        with patch("broadcast.asyncio.sleep", new=AsyncMock(side_effect=fake_sleep)):
            await broadcast.run_broadcast(bot, bid)

        row = await db.get_broadcast(bid)
        self.assertEqual(row["status"], "completed")
        self.assertEqual(row["target_count"], 5)
        self.assertEqual(row["sent_count"], 2)      # 5001, 5002 (پس از retry)
        self.assertEqual(row["blocked_count"], 2)   # 5003, 5004
        self.assertEqual(row["failed_count"], 1)    # 5005
        self.assertEqual(bot.attempts[5002], 2)
        # احترام به retry_after=1 و فاصله نرخ ارسال (پیش‌فرض 20/sec → 0.05s)
        self.assertTrue(any(abs(s - 1.0) < 1e-6 for s in sleeps), sleeps)
        self.assertTrue(any(0 < s <= 0.06 for s in sleeps), sleeps)
        # کاربران بلاک/غیرفعال علامت خوردند
        u3 = await db.get_user(5003)
        u4 = await db.get_user(5004)
        self.assertEqual(u3["bot_blocked"], 1)
        self.assertEqual(u4["bot_blocked"], 1)
        # گزارش نهایی برای ادمین
        report = [m for m in bot.sent if m["chat_id"] == ADMIN_ID]
        self.assertTrue(report)
        self.assertIn("گزارش پیام همگانی", report[-1]["text"])
        self.assertIn("موفق: 2", report[-1]["text"])
        self.assertIn("ناموفق: 1", report[-1]["text"])
        self.assertIn("بلاک‌شده: 2", report[-1]["text"])

        # ارسال بعدی کاربران بلاک‌شده را نادیده می‌گیرد
        bid2 = await db.create_broadcast(
            admin_id=None, admin_username="admin", content_type="text",
            text="دوم", photo_id=None, parse_mode=None, audience="all", target_count=3,
        )

        class OkBot:
            def __init__(self):
                self.sent = []

            async def send_message(self, chat_id, text, **kwargs):
                self.sent.append(chat_id)
                return None

        bot2 = OkBot()
        with patch("broadcast.asyncio.sleep", new=AsyncMock(side_effect=fake_sleep)):
            await broadcast.run_broadcast(bot2, bid2)
        row2 = await db.get_broadcast(bid2)
        self.assertEqual(row2["status"], "completed")
        self.assertEqual(row2["target_count"], 3)
        self.assertEqual(row2["sent_count"], 3)
        self.assertEqual(sorted(bot2.sent), [5001, 5002, 5005])


class BroadcastBotAndPanelTests(FeatureBotTestBase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.setup_admin()
        for uid in (6001, 6002):
            await db.get_or_create_user(uid, f"u{uid}", f"User{uid}")
        await db.get_or_create_user(6003, "blocked", "Blocked")
        await db.mark_bot_blocked(6003, "blocked_or_deactivated")

    async def test_only_admin_can_access_bot_broadcast_and_flow_works(self):
        # دستور /broadcast در منوی عمومی ثبت نشده است
        commands = await common_handlers.get_bot_commands()
        self.assertNotIn("broadcast", [c.command for c in commands])

        # کاربر عادی: دستور و کال‌بک نادیده گرفته می‌شوند
        mark = self.mark()
        await self.feed_message("/broadcast", 7777, first_name="Regular")
        await self.feed_callback("admin_broadcast", 7777)
        await self.feed_callback("bc_aud:all", 7777)
        sent = self.calls_since(mark)
        self.assertFalse(any("مخاطب پیام همگانی" in (m["payload"].get("text") or "") for m in sent))

        # ادمین: /broadcast → انتخاب مخاطب
        mark = self.mark()
        await self.feed_message("/broadcast", ADMIN_ID, first_name="Admin")
        msgs = self.calls_since(mark, "SendMessage")
        self.assertTrue(msgs)
        self.assertIn("مخاطب پیام همگانی", msgs[-1]["payload"]["text"])
        aud_buttons = self.kb_flat(msgs[-1])
        self.assertEqual(
            [b["callback_data"] for b in aud_buttons],
            ["bc_aud:all", "bc_aud:active", "bc_aud:no_service", "bc_aud:expiring"],
        )

        # انتخاب دسته «همه» → درخواست محتوا
        mark = self.mark()
        await self.feed_callback("bc_aud:all", ADMIN_ID)
        edits = self.calls_since(mark, "EditMessageText")
        self.assertTrue(edits)
        self.assertIn("متن پیام همگانی را ارسال کنید", edits[-1]["payload"]["text"])

        # ارسال محتوا → پیش‌نمایش + تعداد گیرندگان + دکمه تأیید
        mark = self.mark()
        await self.feed_message("سلام <b>دنیا</b>", ADMIN_ID)
        sent_texts = [m["payload"].get("text") or "" for m in self.calls_since(mark, "SendMessage")]
        joined = "\n".join(sent_texts)
        self.assertIn("پیش‌نمایش پیام همگانی", joined)
        self.assertIn("تعداد گیرندگان: 2", joined)
        self.assertIn("سلام <b>دنیا</b>", sent_texts)
        self.assertIn("برای 2 کاربر ارسال شود", joined)
        confirm_msg = [m for m in self.calls_since(mark, "SendMessage") if m["payload"].get("reply_markup")]
        self.assertTrue(confirm_msg)
        confirm_buttons = self.kb_flat(confirm_msg[-1])
        preview = (await self.data_of(ADMIN_ID))["preview"]
        self.assertRegex(preview, r"^[0-9a-f]{32}$")
        self.assertEqual([b["callback_data"] for b in confirm_buttons],
                         [f"bc_ok:send:{preview}", f"bc_ok:cancel:{preview}"])
        # هنوز چیزی برای گیرندگان ارسال نشده
        self.assertFalse(any(
            m["payload"].get("chat_id") in (6001, 6002)
            for m in self.session.methods
            if m["name"] == "SendMessage"
        ))

        # تأیید و ارسال در پس‌زمینه
        mark = self.mark()
        await self.feed_callback(confirm_buttons[0]["callback_data"], ADMIN_ID)
        self.assertEqual(await self.data_of(ADMIN_ID), {})
        await broadcast.manager.wait_for_idle(timeout=15)
        rows = await db.list_broadcasts(10)
        self.assertTrue(rows)
        latest = rows[0]
        self.assertEqual(latest["status"], "completed")
        self.assertEqual(latest["audience"], "all")
        self.assertEqual(latest["target_count"], 2)
        self.assertEqual(latest["sent_count"], 2)
        self.assertEqual(latest["failed_count"], 0)
        self.assertEqual(latest["blocked_count"], 0)
        self.assertEqual(latest["parse_mode"], "HTML")

        delivered = [
            m for m in self.session.methods
            if m["name"] == "SendMessage" and m["payload"].get("chat_id") in (6001, 6002)
        ]
        self.assertEqual({m["payload"]["chat_id"] for m in delivered}, {6001, 6002})
        for m in delivered:
            self.assertEqual(m["payload"]["text"], "سلام <b>دنیا</b>")
            self.assertEqual(m["payload"].get("parse_mode"), "HTML")
        self.assertFalse(any(
            m["name"] == "SendMessage" and m["payload"].get("chat_id") == 6003
            for m in self.session.methods
        ))
        report = [
            m for m in self.session.methods
            if m["name"] == "SendMessage" and m["payload"].get("chat_id") == ADMIN_ID
            and "گزارش پیام همگانی" in (m["payload"].get("text") or "")
        ]
        self.assertTrue(report)

    async def test_panel_broadcast_preview_create_history_photo_and_upload(self):
        # پیش‌نمایش و اعتبارسنجی
        res = await self.req("POST", "/broadcasts/preview", {
            "text": "پیام آزمایشی", "audience": "all", "format": "HTML",
        })
        self.assertEqual(res.status, 200, await res.text())
        self.assertEqual((await res.json())["count"], 2)

        res = await self.req("POST", "/broadcasts/preview", {
            "text": "   ", "audience": "all",
        })
        self.assertEqual(res.status, 400)
        self.assertIn("text", (await res.json()).get("fields", {}))
        res = await self.req("POST", "/broadcasts/preview", {
            "text": "x", "audience": "invalid",
        })
        self.assertEqual(res.status, 400)

        # آپلود تصویر (با جایگزینی send_photo برای برگرداندن photo.file_id)
        async def fake_send_photo(chat_id, photo, caption=None, **kwargs):
            return SimpleNamespace(photo=[SimpleNamespace(file_id="UPLOADED_FILE_1")])

        old_send_photo = self.fake_bot.send_photo
        self.fake_bot.send_photo = fake_send_photo
        try:
            form = FormData()
            form.add_field("photo", b"\x89PNG\r\n\x1a\nfakepng", filename="banner.png",
                           content_type="image/png")
            res = await self.client.post(
                "/admin/api/broadcasts/photo", data=form,
                headers={"X-CSRF-Token": self.csrf},
            )
            self.assertEqual(res.status, 200, await res.text())
            self.assertEqual((await res.json())["photo_file_id"], "UPLOADED_FILE_1")
        finally:
            self.fake_bot.send_photo = old_send_photo

        # ساخت پیام با تصویر و کپشن
        res = await self.req("POST", "/broadcasts", {
            "text": "کپشن <b>مهم</b>", "format": "HTML",
            "photo_file_id": "UPLOADED_FILE_1", "audience": "all",
        })
        self.assertEqual(res.status, 201, await res.text())
        created = await res.json()
        self.assertEqual(created["target_count"], 2)
        await broadcast.manager.wait_for_idle(timeout=15)
        row = await db.get_broadcast(created["broadcast_id"])
        self.assertEqual(row["status"], "completed")
        self.assertEqual(row["content_type"], "photo")
        self.assertEqual(row["sent_count"], 2)

        # گیرندگان عکس با کپشن را دریافت کرده‌اند
        photo_msgs = [p for p in self.fake_bot.photos if p["chat_id"] in (6001, 6002)]
        self.assertEqual(len(photo_msgs), 2)
        self.assertEqual(photo_msgs[0]["caption"], "کپشن <b>مهم</b>")

        # تاریخچه و جزئیات از API
        res = await self.req("GET", "/broadcasts")
        self.assertEqual(res.status, 200)
        history = (await res.json())["broadcasts"]
        self.assertTrue(history)
        self.assertEqual(history[0]["id"], created["broadcast_id"])
        self.assertEqual(history[0]["processed_count"], 2)
        res = await self.req("GET", f"/broadcasts/{created['broadcast_id']}")
        self.assertEqual(res.status, 200)
        self.assertEqual((await res.json())["broadcast"]["sent_count"], 2)

        # امنیت مسیرهای جدید
        res = await self.client.get("/admin/api/broadcasts")
        self.assertEqual(res.status, 200)  # نشست فعال است
        res = await self.client.post("/admin/api/broadcasts", json={"text": "x", "audience": "all"})
        self.assertEqual(res.status, 403)  # بدون CSRF
        # بدون نشست (کوکی‌ها را پاک می‌کنیم)
        self.client.session.cookie_jar.clear()
        res = await self.client.get("/admin/api/broadcasts")
        self.assertEqual(res.status, 401)
        res = await self.client.get("/admin/api/discounts")
        self.assertEqual(res.status, 401)


# ============================================================================
#                              انقضای پلن و تمدید (PasarGuard)
# ============================================================================

class PlanExpiryFlowTests(FeatureBotTestBase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        await instant_delivery.save_settings({"enabled": False})
        self.mock = MockPasarguardServer()
        await self.mock.start()
        self.state = self.mock.state
        config.PANEL_URL = self.mock.url
        config.PANEL_API_KEY = self.state.api_key
        config.PANEL_AUTH_MODE = "api_key"
        config.PANEL_GROUP_IDS = [1]
        config.PANEL_HTTP_BACKOFF_SECONDS = 0.0
        pasarguard.reset_token_cache()
        await self.setup_admin()

    async def asyncTearDown(self):
        pasarguard.reset_token_cache()
        await self.mock.stop()
        await super().asyncTearDown()

    async def test_30_day_plan_create_buy_approve_extension_and_expired_extension(self):
        res = await self.req("POST", "/plans", {
            "plan_key": "exp30", "title": "۵۰ گیگابایت", "price": 150000,
            "type": "volume", "volume_gb": 50, "users": None, "duration_days": 30,
        })
        self.assertEqual(res.status, 201, await res.text())
        res = await self.req("POST", "/plans", {
            "plan_key": "noexp", "title": "بدون انقضا", "price": 100000,
            "type": "volume", "volume_gb": 10, "users": None, "duration_days": 0,
        })
        self.assertEqual(res.status, 201, await res.text())

        # برچسب مدت اعتبار در دکمه‌های لیست پلن ربات
        item = await db.get_menu_item_by_type_key("plan_list", "volume")
        extra = await menu_service.user_context(8001, self.tg_bot)
        _text, markup = await menu_service.plan_list_view(item, extra)
        labels = {b.callback_data: b.text for row in markup.inline_keyboard for b in row}
        self.assertIn("30 روزه", labels["plan:exp30"])
        self.assertIn("بدون انقضا", labels["plan:noexp"])

        uid = 8001
        await self.start_user(uid, balance=400000)

        # خرید اول: ۳۰ روزه از کیف پول
        await self.feed_callback("plan:exp30", uid)
        mark = self.mark()
        await self.feed_callback(self.confirmation_button(), uid)
        self.assertTrue(any("خرید شما با موفقیت ثبت شد" in t for t in self.texts_since(mark)))
        tx1 = (await db.get_user_transactions(uid))[0]
        self.assertEqual(tx1["status"], "awaiting_delivery")
        self.assertEqual(tx1["amount"], 150000)
        username = f"tg{uid}_{tx1['id']}"

        before = int(time.time())
        res = await self.req("POST", f"/orders/{tx1['id']}/approve", {})
        after = int(time.time())
        self.assertEqual(res.status, 200, await res.text())
        data = await res.json()
        self.assertTrue(data["ok"], data)
        self.assertEqual(data["result"]["action"], "create")
        self.assertEqual(data["result"]["status"], "provisioned")

        self.assertIn(username, self.state.users)
        panel_user = self.state.users[username]
        self.assertEqual(panel_user["data_limit"], 50 * provisioning.GB)
        expire1 = provisioning.parse_panel_expire(panel_user["expire"])
        self.assertGreaterEqual(expire1, before + 30 * 86400)
        self.assertLessEqual(expire1, after + 30 * 86400)

        # درخواست ساخت به پنل expire را به صورت unix timestamp صحیح فرستاده است
        create_reqs = [r for r in self.state.requests if r["method"] == "POST" and r["path"] == "/api/user"]
        self.assertTrue(create_reqs)
        body = json.loads(create_reqs[-1]["body"])
        self.assertEqual(body["expire"], expire1)
        self.assertIsInstance(body["expire"], int)

        # تاریخ انقضا در پیام تحویل و «سرویس‌های من»
        expiry_text = provisioning.format_expiry(expire1)
        delivery = [p for p in self.fake_bot.photos if p["chat_id"] == uid]
        self.assertTrue(delivery)
        self.assertIn(expiry_text, delivery[-1]["caption"])
        my_services = await user_handlers.build_my_services_message(uid)
        self.assertIn(expiry_text, my_services)

        # خرید دوم (تمدید) در حالی که سرویس فعال است:
        # همان کاربر پنل ویرایش می‌شود؛ ۳۰ روز روی زمان باقی‌مانده + ۵۰ گیگ حجم اضافه
        await self.feed_callback("plan:exp30", uid)
        await self.feed_callback(self.confirmation_button(), uid)
        tx2 = (await db.get_user_transactions(uid))[0]
        self.assertNotEqual(tx2["id"], tx1["id"])
        res = await self.req("POST", f"/orders/{tx2['id']}/approve", {})
        self.assertEqual(res.status, 200, await res.text())
        data = await res.json()
        self.assertTrue(data["ok"], data)
        self.assertEqual(data["result"]["action"], "extend")
        self.assertEqual(set(self.state.users.keys()), {username})
        panel_user = self.state.users[username]
        self.assertEqual(panel_user["data_limit"], 100 * provisioning.GB)
        expire2 = provisioning.parse_panel_expire(panel_user["expire"])
        self.assertEqual(expire2, expire1 + 30 * 86400)
        record2 = await db.get_service_by_transaction(tx2["id"])
        self.assertEqual(record2["action"], "extend")
        self.assertEqual(record2["panel_username"], username)
        self.assertEqual(record2["expire_at"], expire2)

        # خرید سوم وقتی سرویس منقضی شده: انقضا از «همین حالا» + ۳۰ روز محاسبه می‌شود
        panel_user["status"] = "expired"
        panel_user["expire"] = (datetime.now(timezone.utc) - timedelta(days=5)).isoformat()
        await db.update_balance(uid, 150000)
        await self.feed_callback("plan:exp30", uid)
        await self.feed_callback(self.confirmation_button(), uid)
        tx3 = (await db.get_user_transactions(uid))[0]
        before = int(time.time())
        res = await self.req("POST", f"/orders/{tx3['id']}/approve", {})
        after = int(time.time())
        self.assertEqual(res.status, 200, await res.text())
        data = await res.json()
        self.assertTrue(data["ok"], data)
        self.assertEqual(data["result"]["action"], "extend")
        self.assertEqual(set(self.state.users.keys()), {username})
        panel_user = self.state.users[username]
        self.assertEqual(panel_user["data_limit"], 150 * provisioning.GB)
        expire3 = provisioning.parse_panel_expire(panel_user["expire"])
        self.assertGreaterEqual(expire3, before + 30 * 86400)
        self.assertLessEqual(expire3, after + 30 * 86400)


if __name__ == "__main__":
    unittest.main()

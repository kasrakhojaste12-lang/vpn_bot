# -*- coding: utf-8 -*-
"""تست‌های عضویت اجباری کانال (Membership Gate) و تنظیمات/API پنل آن."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
from urllib.parse import urlencode
from types import SimpleNamespace

import aiosqlite
from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramRetryAfter
from aiogram.methods import GetChatMember

import config
import database as db
import instant_delivery
import membership
import menu_service
import webapp
from defaults import NEW_USER_NOTIFY_SETTING_KEY

try:
    from .test_admin_panel import BasePanelTest, CaptureSession, ADMIN_USER, ADMIN_PASS
    from .test_new_features import ADMIN_ID, FeatureBotTestBase
except ImportError:  # اجرای مستقیم
    from test_admin_panel import BasePanelTest, CaptureSession, ADMIN_USER, ADMIN_PASS
    from test_new_features import ADMIN_ID, FeatureBotTestBase


# متن‌های دقیق پیش‌فرض خواسته‌شده
DEFAULT_WELCOME_JOIN = (
    "👋 سلام {name} عزیز، به ربات V2rayGo خوش اومدی!\n\n"
    "📢 برای استفاده از امکانات ربات، لطفاً ابتدا در کانال اصلی ما عضو شوید.\n\n"
    "بعد از عضویت، به ربات برگردید و روی دکمه «✅ عضو شدم» بزنید."
)
DEFAULT_JOIN_NOTICE = (
    "📢 برای استفاده از امکانات ربات، لطفاً ابتدا در کانال اصلی ما عضو شوید.\n\n"
    "بعد از عضویت، به ربات برگردید و روی دکمه «✅ عضو شدم» بزنید."
)
DEFAULT_BTN_JOIN = "📢 عضویت در کانال"
DEFAULT_BTN_CHECK = "✅ عضو شدم"
DEFAULT_NOT_JOINED = (
    "❌ هنوز در کانال عضو نشده‌اید.\n\n"
    "لطفاً ابتدا از دکمه «عضویت در کانال» وارد کانال شوید و سپس دوباره «✅ عضو شدم» را بزنید."
)
DEFAULT_SUCCESS = (
    "✅ عضویت شما تأیید شد.\n\n"
    "از این لحظه می‌توانید از تمام امکانات ربات استفاده کنید. 🌹"
)
DEFAULT_BLOCKED = "🔒 برای استفاده از ربات ابتدا باید در کانال اصلی عضو شوید."

CHANNEL = {
    "chat_id": "@test_channel",
    "join_url": "https://t.me/test_channel",
    "label": "",
}


class MembershipCaptureSession(CaptureSession):
    """نشست جعلی با پاسخ‌دهی به GetChatMember (موفق/ناموفق/خطا/توالی 429)."""

    def __init__(self):
        super().__init__()
        self.member_statuses = {}   # (chat_id, user_id) یا chat_id -> status
        self.member_errors = {}     # (chat_id, user_id) یا chat_id -> Exception
        self.poll_sequences = {}    # (chat_id, user_id) -> [status | Exception | callable]
        self.status_calls = []

    async def make_request(self, bot, method, timeout=None):
        name = type(method).__name__
        if name == "GetChatMember":
            try:
                payload = method.model_dump(by_alias=True, exclude_none=True, warnings=False)
            except Exception:
                payload = {}
            self.methods.append({"name": name, "method": method, "payload": payload})
            chat_id = str(getattr(method, "chat_id", ""))
            user_id = int(getattr(method, "user_id", 0))
            key = (chat_id, user_id)
            self.status_calls.append(key)

            seq = self.poll_sequences.get(key)
            if seq:
                item = seq.pop(0)
                if isinstance(item, Exception):
                    raise item
                if callable(item):
                    item = item(method)
                return SimpleNamespace(status=item)

            if key in self.member_errors:
                raise self.member_errors[key]
            if chat_id in self.member_errors:
                raise self.member_errors[chat_id]
            if key in self.member_statuses:
                status = self.member_statuses[key]
            else:
                status = self.member_statuses.get(chat_id, "left")
            if isinstance(status, Exception):
                raise status
            if callable(status):
                status = status(method)
            return SimpleNamespace(status=status)
        return await super().make_request(bot, method, timeout)


class MembershipBotTestBase(FeatureBotTestBase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        membership.reset_state()
        await self.tg_bot.session.close()
        self.session = MembershipCaptureSession()
        self.tg_bot = Bot(
            token="123456:TEST_TOKEN_FOR_UNIT_TESTS",
            session=self.session,
            default=DefaultBotProperties(parse_mode=ParseMode.HTML),
        )
        # اعلان کاربر جدید را خاموش می‌کنیم تا شمارش اعلان‌های ادمین دقیق باشد
        await db.set_setting(NEW_USER_NOTIFY_SETTING_KEY, "0")
        # تست‌های این ماژول مسیر خرید/تایید قدیمی را بررسی می‌کنند (بدون پنل واقعی/ماک)
        await instant_delivery.save_settings({"enabled": False})

    async def asyncTearDown(self):
        membership.reset_state()
        await super().asyncTearDown()

    async def enable_gate(self, channels=None, allow_on_error=True):
        await membership.save_settings({
            "enabled": True,
            "allow_on_error": allow_on_error,
            "channels": channels if channels is not None else [CHANNEL],
        })
        membership.clear_cache()

    def kb_flat_payload(self, payload: dict) -> list[dict]:
        markup = payload.get("reply_markup") or {}
        return [b for row in (markup.get("inline_keyboard") or []) for b in row]

    def kb_rows_payload(self, payload: dict) -> list[list[dict]]:
        markup = payload.get("reply_markup") or {}
        return markup.get("inline_keyboard") or []

    def callback_answers_since(self, mark: int) -> list[dict]:
        return [m["payload"] for m in self.calls_since(mark, "AnswerCallbackQuery")]

    def method_payload_since(self, mark: int, name: str) -> list[dict]:
        return [m["payload"] for m in self.calls_since(mark, name)]

    def sends_to(self, mark: int, chat_id: int) -> list[dict]:
        result = []
        for m in self.calls_since(mark, "SendMessage"):
            payload = m["payload"]
            if str(payload.get("chat_id")) == str(chat_id):
                result.append(payload)
        return result


# ============================================================================
#                                تست‌های ربات
# ============================================================================

class MembershipBotTests(MembershipBotTestBase):
    async def test_default_off_does_not_block_or_call_telegram(self):
        uid = 5001
        mark = self.mark()
        await self.feed_message("/start", uid, first_name="Ali")
        sent = self.sends_to(mark, uid)
        self.assertEqual(len(sent), 1)
        self.assertIn("خوش آمدید", sent[0]["text"])
        self.assertEqual(self.session.status_calls, [])

        mark = self.mark()
        await self.feed_message("/buy", uid, first_name="Ali")
        sent = self.sends_to(mark, uid)
        self.assertEqual(len(sent), 1)
        self.assertNotIn(DEFAULT_BLOCKED, sent[0]["text"])
        self.assertIn("دسته بندی", sent[0]["text"])
        self.assertEqual(self.session.status_calls, [])

    async def test_start_not_joined_buttons_and_all_features_blocked_then_verified(self):
        uid = 5101
        await self.enable_gate()
        self.session.member_statuses[("@test_channel", uid)] = "left"

        mark = self.mark()
        await self.feed_message("/start", uid, first_name="Ali")
        sends = self.sends_to(mark, uid)
        # کاربر غیرعضو فقط یک پیام ترکیبی (خوش‌آمد کوتاه + درخواست عضویت) می‌گیرد؛
        # هیچ پیام منوی اصلی/تاریخ/کانال/پشتیبانی جداگانه‌ای ارسال نمی‌شود.
        self.assertEqual(len(sends), 1, sends)
        self.assertEqual(sends[0]["text"], DEFAULT_WELCOME_JOIN.format(name="Ali"))
        self.assertNotIn("خوش آمدید", sends[0]["text"])

        rows = self.kb_rows_payload(sends[0])
        self.assertEqual(len(rows), 2)
        join_btn = rows[0][0]
        self.assertEqual(join_btn["text"], DEFAULT_BTN_JOIN)
        self.assertEqual(join_btn["url"], "https://t.me/test_channel")
        check_btn = rows[1][0]
        self.assertEqual(check_btn["text"], DEFAULT_BTN_CHECK)
        self.assertEqual(check_btn["callback_data"], "membership_check")
        # فقط دکمه‌های عضویت؛ هیچ دکمه/کال‌بک منوی اصلی وجود ندارد
        self.assertEqual(
            [b.get("callback_data") for b in self.kb_flat_payload(sends[0])],
            [None, "membership_check"],
        )
        self.assertEqual(self.session.status_calls, [("@test_channel", uid)])
        user = await db.get_user(uid)
        self.assertEqual(int(user["membership_verified"]), 0)
        self.assertEqual(await db.get_membership_verified_count(), 0)

        # دستورات نباید کار کنند؛ هر تلاش → پیام کوتاه + تکرار درخواست عضویت با دکمه‌ها
        status_calls_before = len(self.session.status_calls)
        for cmd in ("/buy", "/services", "/wallet", "/support", "/cancel", "/unknown"):
            mark = self.mark()
            await self.feed_message(cmd, uid, first_name="Ali")
            sends = self.sends_to(mark, uid)
            self.assertEqual(len(sends), 2, (cmd, sends))
            self.assertEqual(sends[0]["text"], DEFAULT_BLOCKED, cmd)
            self.assertEqual(sends[1]["text"], DEFAULT_JOIN_NOTICE, cmd)
            buttons = self.kb_flat_payload(sends[1])
            self.assertEqual(
                [b.get("callback_data") for b in buttons],
                [None, "membership_check"],
            )
            self.assertEqual(buttons[0]["url"], "https://t.me/test_channel")
        # کش کوتاه‌مدت: تلاش‌های پیاپی باعث فراخوانی مجدد API نشدند
        self.assertEqual(len(self.session.status_calls), status_calls_before)

        # کلیک روی دکمه‌های منو/کال‌بک‌های قابلیت‌ها مسدود است
        buy_item = await db.get_menu_item_by_legacy_key("menu_buy")
        for data in (f"dm:{buy_item['id']}", "menu_wallet", "confirm_buy:vol_30", "get_trial"):
            mark = self.mark()
            await self.feed_callback(data, uid, first_name="Ali")
            answers = self.callback_answers_since(mark)
            self.assertEqual(len(answers), 1, data)
            self.assertEqual(answers[0]["text"], DEFAULT_BLOCKED, data)
            self.assertTrue(answers[0].get("show_alert"), data)
            edits = self.method_payload_since(mark, "EditMessageText")
            self.assertEqual(len(edits), 1, data)
            self.assertEqual(edits[0]["text"], DEFAULT_JOIN_NOTICE, data)
            self.assertEqual(
                [b.get("callback_data") for b in self.kb_flat_payload(edits[0])],
                [None, "membership_check"],
            )
        self.assertEqual(await db.get_user_transactions(uid), [])
        self.assertEqual(len(self.session.status_calls), status_calls_before)

        # دکمه «✅ عضو شدم» وقتی عضو نیست: هشدار کوتاه، بدون باز کردن منو، حفظ دکمه‌ها
        mark = self.mark()
        await self.feed_callback("membership_check", uid, first_name="Ali")
        answers = self.callback_answers_since(mark)
        self.assertEqual(len(answers), 1)
        self.assertEqual(answers[0]["text"], DEFAULT_NOT_JOINED)
        self.assertTrue(answers[0].get("show_alert"))
        self.assertEqual(self.sends_to(mark, uid), [])  # منویی باز نشد
        self.assertEqual(self.method_payload_since(mark, "EditMessageText"), [])
        markup_edits = self.method_payload_since(mark, "EditMessageReplyMarkup")
        self.assertEqual(len(markup_edits), 1)
        self.assertEqual(
            [b.get("callback_data") for b in self.kb_flat_payload(markup_edits[0])],
            [None, "membership_check"],
        )
        self.assertEqual(len(self.session.status_calls), status_calls_before + 1)  # force refresh
        self.assertEqual(int((await db.get_user(uid))["membership_verified"]), 0)

        # عضویت انجام شد؛ «عضو شدم» → پیام موفقیت + منوی اصلی
        self.session.member_statuses[("@test_channel", uid)] = "member"
        mark = self.mark()
        await self.feed_callback("membership_check", uid, first_name="Ali")
        self.assertEqual(len(self.session.status_calls), status_calls_before + 2)
        edits = self.method_payload_since(mark, "EditMessageText")
        self.assertEqual(len(edits), 1)
        self.assertEqual(edits[0]["text"], DEFAULT_SUCCESS)
        sends = self.sends_to(mark, uid)
        self.assertEqual(len(sends), 1)
        self.assertIn("خوش آمدید", sends[0]["text"])
        self.assertTrue(self.kb_flat_payload(sends[0]))  # منوی اصلی
        self.assertEqual(int((await db.get_user(uid))["membership_verified"]), 1)
        self.assertEqual(await db.get_membership_verified_count(), 1)

        # /start بعدی کاربر تأییدشده مستقیماً منوی اصلی عادی را می‌فرستد (بدون پیام عضویت)
        mark = self.mark()
        await self.feed_message("/start", uid, first_name="Ali")
        sends = self.sends_to(mark, uid)
        self.assertEqual(len(sends), 1)
        self.assertIn("خوش آمدید", sends[0]["text"])
        self.assertTrue(self.kb_flat_payload(sends[0]))

        # اکنون امکانات بدون پیام اضافه کار می‌کنند و از کش استفاده می‌شود
        calls_after_verify = len(self.session.status_calls)
        mark = self.mark()
        await self.feed_message("/wallet", uid, first_name="Ali")
        sends = self.sends_to(mark, uid)
        self.assertEqual(len(sends), 1)
        self.assertIn("موجودی فعلی کیف پول", sends[0]["text"])
        self.assertEqual(len(self.session.status_calls), calls_after_verify)

        mark = self.mark()
        await self.feed_callback("menu_wallet", uid, first_name="Ali")
        edits = self.method_payload_since(mark, "EditMessageText")
        self.assertEqual(len(edits), 1)
        self.assertIn("موجودی فعلی کیف پول", edits[0]["text"])
        self.assertEqual(len(self.session.status_calls), calls_after_verify)

    async def test_admins_are_never_blocked(self):
        await self.enable_gate()
        self.session.member_statuses["@test_channel"] = "left"
        mark = self.mark()
        await self.feed_message("/start", ADMIN_ID, first_name="Admin")
        sends = self.sends_to(mark, ADMIN_ID)
        self.assertEqual(len(sends), 1)
        self.assertIn("خوش آمدید", sends[0]["text"])
        mark = self.mark()
        await self.feed_message("/buy", ADMIN_ID, first_name="Admin")
        sends = self.sends_to(mark, ADMIN_ID)
        self.assertEqual(len(sends), 1)
        self.assertIn("دسته بندی", sends[0]["text"])
        self.assertEqual(self.session.status_calls, [])

    async def test_multiple_channels_all_required_and_one_button_each(self):
        uid = 5202
        await self.enable_gate(channels=[
            {"chat_id": "@chan_a", "join_url": "https://t.me/chan_a", "label": "کانال اصلی"},
            {"chat_id": "@chan_b", "join_url": "https://t.me/+PrivateInvite", "label": ""},
        ])
        self.session.member_statuses[("@chan_a", uid)] = "member"
        self.session.member_statuses[("@chan_b", uid)] = "left"

        mark = self.mark()
        await self.feed_message("/start", uid, first_name="Sara")
        sends = self.sends_to(mark, uid)
        self.assertEqual(len(sends), 1, sends)
        self.assertEqual(sends[0]["text"], DEFAULT_WELCOME_JOIN.format(name="Sara"))
        rows = self.kb_rows_payload(sends[0])
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0][0]["text"], "کانال اصلی")
        self.assertEqual(rows[0][0]["url"], "https://t.me/chan_a")
        self.assertEqual(rows[1][0]["text"], DEFAULT_BTN_JOIN)
        self.assertEqual(rows[1][0]["url"], "https://t.me/+PrivateInvite")
        self.assertEqual(rows[2][0]["callback_data"], "membership_check")
        self.assertIn(("@chan_a", uid), self.session.status_calls)
        self.assertIn(("@chan_b", uid), self.session.status_calls)

        # فقط یکی عضو است → هنوز مسدود
        mark = self.mark()
        await self.feed_callback("membership_check", uid, first_name="Sara")
        answers = self.callback_answers_since(mark)
        self.assertEqual(answers[0]["text"], DEFAULT_NOT_JOINED)
        self.assertEqual(self.sends_to(mark, uid), [])

        # هر دو عضو شدند → تأیید
        self.session.member_statuses[("@chan_b", uid)] = "administrator"
        mark = self.mark()
        await self.feed_callback("membership_check", uid, first_name="Sara")
        sends = self.sends_to(mark, uid)
        self.assertEqual(len(sends), 1)
        self.assertIn("خوش آمدید", sends[0]["text"])
        self.assertEqual(int((await db.get_user(uid))["membership_verified"]), 1)

    async def test_cache_leave_channel_and_force_refresh(self):
        uid = 5303
        await self.enable_gate()
        self.session.member_statuses[("@test_channel", uid)] = "member"

        await self.feed_message("/start", uid, first_name="Reza")
        self.assertEqual(int((await db.get_user(uid))["membership_verified"]), 1)
        calls = len(self.session.status_calls)

        # در کش عضو است → بدون فراخوانی API مجاز
        mark = self.mark()
        await self.feed_message("/wallet", uid, first_name="Reza")
        self.assertEqual(len(self.sends_to(mark, uid)), 1)
        self.assertEqual(len(self.session.status_calls), calls)

        # کاربر کانال را ترک می‌کند؛ تا انقضای کش هنوز مجاز است و API صدا زده نمی‌شود
        self.session.member_statuses[("@test_channel", uid)] = "left"
        mark = self.mark()
        await self.feed_message("/wallet", uid, first_name="Reza")
        self.assertNotIn(DEFAULT_BLOCKED, self.sends_to(mark, uid)[0]["text"])
        self.assertEqual(len(self.session.status_calls), calls)

        # «عضو شدم» کش را دور می‌زند و بلافاصله متوجه ترک کانال می‌شود
        mark = self.mark()
        await self.feed_callback("membership_check", uid, first_name="Reza")
        self.assertEqual(self.callback_answers_since(mark)[0]["text"], DEFAULT_NOT_JOINED)
        self.assertEqual(self.sends_to(mark, uid), [])
        self.assertEqual(len(self.session.status_calls), calls + 1)
        self.assertEqual(int((await db.get_user(uid))["membership_verified"]), 0)
        self.assertEqual(await db.get_membership_verified_count(), 0)

        # تا انقضای کش، مسدود است حتی اگر دوباره عضو شده باشد (بدون فراخوانی API)
        self.session.member_statuses[("@test_channel", uid)] = "member"
        mark = self.mark()
        await self.feed_message("/wallet", uid, first_name="Reza")
        self.assertEqual(self.sends_to(mark, uid)[0]["text"], DEFAULT_BLOCKED)
        self.assertEqual(len(self.session.status_calls), calls + 1)

        # «عضو شدم» دوباره بررسی تازه → موفق
        mark = self.mark()
        await self.feed_callback("membership_check", uid, first_name="Reza")
        self.assertEqual(self.method_payload_since(mark, "EditMessageText")[0]["text"], DEFAULT_SUCCESS)
        self.assertEqual(len(self.session.status_calls), calls + 2)
        self.assertEqual(int((await db.get_user(uid))["membership_verified"]), 1)

        # انقضای طبیعی کش: عضویت را ترک می‌کند و کش را منقضی می‌کنیم → مسدود
        self.session.member_statuses[("@test_channel", uid)] = "left"
        if uid in membership._cache:
            _exp, result = membership._cache[uid]
            membership._cache[uid] = (time.monotonic() - 1, result)
        mark = self.mark()
        await self.feed_message("/wallet", uid, first_name="Reza")
        sends = self.sends_to(mark, uid)
        self.assertEqual(len(sends), 2)
        self.assertEqual(sends[0]["text"], DEFAULT_BLOCKED)
        self.assertEqual(sends[1]["text"], DEFAULT_JOIN_NOTICE)
        self.assertEqual(len(self.session.status_calls), calls + 3)
        self.assertEqual(int((await db.get_user(uid))["membership_verified"]), 0)

        # منوی قدیمی که هنوز باز است: کلیک روی دکمه منو پس از ترک کانال → مسدود و
        # ویرایش همان پیام به درخواست عضویت با دکمه‌ها (بدون اجرای قابلیت/باز کردن منو)
        mark = self.mark()
        await self.feed_callback("menu_wallet", uid, first_name="Reza")
        answers = self.callback_answers_since(mark)
        self.assertEqual(len(answers), 1)
        self.assertEqual(answers[0]["text"], DEFAULT_BLOCKED)
        self.assertTrue(answers[0].get("show_alert"))
        edits = self.method_payload_since(mark, "EditMessageText")
        self.assertEqual(len(edits), 1)
        self.assertEqual(edits[0]["text"], DEFAULT_JOIN_NOTICE)
        self.assertEqual(
            [b.get("callback_data") for b in self.kb_flat_payload(edits[0])],
            [None, "membership_check"],
        )
        # از کش not_member استفاده شد؛ درخواست اضافه‌ای به API تلگرام نرفت
        self.assertEqual(len(self.session.status_calls), calls + 3)

    async def test_error_fallback_allow_notifies_admins_once_and_can_block(self):
        uid = 5404
        await self.enable_gate(allow_on_error=True)
        self.session.member_errors[("@test_channel", uid)] = RuntimeError(
            "Bad Request: member list is inaccessible"
        )

        mark = self.mark()
        await self.feed_message("/start", uid, first_name="Nima")
        sends = self.sends_to(mark, uid)
        self.assertEqual(len(sends), 1)
        self.assertIn("خوش آمدید", sends[0]["text"])  # fallback allow
        self.assertNotEqual(sends[0]["text"], DEFAULT_JOIN_NOTICE)
        admin_alerts = [
            p for p in self.sends_to(mark, ADMIN_ID)
            if "خطا در بررسی عضویت اجباری" in p.get("text", "")
        ]
        self.assertEqual(len(admin_alerts), 1)
        alert_text = admin_alerts[0]["text"]
        self.assertIn("ادمین", alert_text)
        self.assertIn("کانال", alert_text)
        self.assertIn("@test_channel", alert_text)
        self.assertIn("اجازه دادن به کاربران هنگام خطا", alert_text)
        # fallback allowed جزو «تأییدشده‌ها» شمرده نمی‌شود
        self.assertEqual(int((await db.get_user(uid))["membership_verified"]), 0)

        # Access by fallback is not the same thing as successful verification.
        mark = self.mark()
        await self.feed_callback(membership.MEMBERSHIP_CALLBACK, uid, first_name="Nima")
        self.assertIn("خوش آمدید", self.method_payload_since(mark, "EditMessageText")[0]["text"])
        self.assertNotIn(await membership.success_text("Nima"), self.texts_since(mark))

        # کاربر دوم هم خطا می‌گیرد اما اعلان ادمین rate-limited است (فقط یک بار)
        uid2 = 5405
        self.session.member_errors[("@test_channel", uid2)] = RuntimeError(
            "Bad Request: chat not found"
        )
        mark = self.mark()
        await self.feed_message("/start", uid2, first_name="Mina")
        self.assertEqual(len(self.sends_to(mark, uid2)), 1)
        admin_alerts = [
            p for p in self.sends_to(mark, ADMIN_ID)
            if "خطا در بررسی عضویت اجباری" in p.get("text", "")
        ]
        self.assertEqual(admin_alerts, [])

        # کاربر اول در کش error_allowed است؛ /buy بدون API و بدون اعلان اضافه کار می‌کند
        calls = len(self.session.status_calls)
        mark = self.mark()
        await self.feed_message("/buy", uid, first_name="Nima")
        self.assertEqual(len(self.sends_to(mark, uid)), 1)
        self.assertIn("دسته بندی", self.sends_to(mark, uid)[0]["text"])
        self.assertEqual(len(self.session.status_calls), calls)

        # خاموش کردن fallback → خطا باعث مسدود شدن می‌شود
        await membership.save_settings({"allow_on_error": False})
        uid3 = 5406
        self.session.member_errors[("@test_channel", uid3)] = RuntimeError(
            "Bad Request: member list is inaccessible"
        )
        mark = self.mark()
        await self.feed_message("/start", uid3, first_name="Omid")
        sends = self.sends_to(mark, uid3)
        self.assertEqual(len(sends), 1, sends)
        self.assertEqual(sends[0]["text"], DEFAULT_WELCOME_JOIN.format(name="Omid"))
        self.assertEqual(self.session.status_calls[-1], ("@test_channel", uid3))

        # پس از پایان cooldown، اعلان ادمین دوباره ارسال می‌شود
        await db.set_setting(membership.SETTING_LAST_ALERT_AT, "0")
        mark = self.mark()
        await self.feed_callback("membership_check", uid3, first_name="Omid")
        alerts = [
            p for p in self.sends_to(mark, ADMIN_ID)
            if "خطا در بررسی عضویت اجباری" in p.get("text", "")
        ]
        self.assertEqual(len(alerts), 1)
        self.assertIn("خاموش است", alerts[0]["text"])

    async def test_mixed_channel_error_and_not_member_still_blocks_and_notifies(self):
        uid = 5555
        await self.enable_gate(
            channels=[
                {"chat_id": "@err_channel", "join_url": "https://t.me/err_channel", "label": ""},
                {"chat_id": "@left_channel", "join_url": "https://t.me/left_channel", "label": ""},
            ],
            allow_on_error=True,
        )
        self.session.member_errors[("@err_channel", uid)] = RuntimeError(
            "Bad Request: member list is inaccessible"
        )
        self.session.member_statuses[("@left_channel", uid)] = "left"
        mark = self.mark()
        await self.feed_message("/start", uid, first_name="Sina")
        sends = self.sends_to(mark, uid)
        self.assertEqual(len(sends), 1, sends)
        self.assertEqual(sends[0]["text"], DEFAULT_WELCOME_JOIN.format(name="Sina"))
        self.assertEqual(int((await db.get_user(uid))["membership_verified"]), 0)
        alerts = [
            p for p in self.sends_to(mark, ADMIN_ID)
            if "خطا در بررسی عضویت اجباری" in p.get("text", "")
        ]
        self.assertEqual(len(alerts), 1)
        self.assertIn("@err_channel", alerts[0]["text"])

    async def test_429_rate_limit_is_retried_gracefully(self):
        uid = 5506
        await self.enable_gate()
        key = ("@test_channel", uid)
        method = GetChatMember(chat_id="@test_channel", user_id=uid)
        self.session.poll_sequences[key] = [
            TelegramRetryAfter(method=method, message="Too Many Requests", retry_after=0),
            TelegramRetryAfter(method=method, message="Too Many Requests", retry_after=0),
            "member",
        ]
        mark = self.mark()
        await self.feed_message("/start", uid, first_name="Hana")
        sends = self.sends_to(mark, uid)
        self.assertEqual(len(sends), 1)
        self.assertIn("خوش آمدید", sends[0]["text"])
        self.assertEqual(self.session.status_calls.count(key), 3)
        self.assertEqual(int((await db.get_user(uid))["membership_verified"]), 1)
        self.assertEqual(await db.get_membership_verified_count(), 1)
        alerts = [
            p for p in self.sends_to(mark, ADMIN_ID)
            if "خطا در بررسی عضویت اجباری" in p.get("text", "")
        ]
        self.assertEqual(alerts, [])

    async def test_429_exhausted_uses_fallback_and_notifies(self):
        uid = 5507
        await self.enable_gate(allow_on_error=True)
        key = ("@test_channel", uid)
        method = GetChatMember(chat_id="@test_channel", user_id=uid)
        self.session.poll_sequences[key] = [
            TelegramRetryAfter(method=method, message="Too Many Requests", retry_after=0)
            for _ in range(membership.MAX_ATTEMPTS)
        ]
        mark = self.mark()
        await self.feed_message("/start", uid, first_name="Hasti")
        sends = self.sends_to(mark, uid)
        self.assertEqual(len(sends), 1)
        self.assertIn("خوش آمدید", sends[0]["text"])
        self.assertEqual(self.session.status_calls.count(key), membership.MAX_ATTEMPTS)
        alerts = [
            p for p in self.sends_to(mark, ADMIN_ID)
            if "خطا در بررسی عضویت اجباری" in p.get("text", "")
        ]
        self.assertEqual(len(alerts), 1)
        self.assertIn("429", alerts[0]["text"])

    async def test_verified_member_can_purchase_without_extra_messages(self):
        uid = 5709
        await self.enable_gate()
        self.session.member_statuses[("@test_channel", uid)] = "member"
        await self.feed_message("/start", uid, first_name="Sara")
        await db.update_balance(uid, 200000)
        calls = len(self.session.status_calls)

        mark = self.mark()
        await self.feed_callback("plan:vol_30", uid, first_name="Sara")
        self.assertGreater(len(self.method_payload_since(mark, "EditMessageText")), 0)
        mark = self.mark()
        await self.feed_callback(self.confirmation_button(), uid, first_name="Sara")
        texts = self.texts_since(mark)
        self.assertTrue(any("خرید شما با موفقیت ثبت شد" in t for t in texts), texts)
        txs = await db.get_user_transactions(uid)
        self.assertEqual(len(txs), 1)
        self.assertEqual(txs[0]["type"], "purchase")
        self.assertEqual(txs[0]["plan_key"], "vol_30")
        self.assertEqual(len(self.session.status_calls), calls)  # از کش، بدون API اضافه

    async def test_admin_texts_edits_apply_to_combined_start_and_join_prompt(self):
        uid = 5608
        await self.enable_gate()
        await db.set_text("membership_welcome_join_text", "WELCOME {name}\nJOIN {first_name}", "x")
        await db.set_text("membership_join_notice_text", "JOIN NOW {first_name}", "x")
        await db.set_text("membership_btn_join", "GO CHANNEL", "x")
        await db.set_text("membership_btn_check", "I JOINED", "x")

        mark = self.mark()
        await self.feed_message("/start", uid, first_name="Ali")
        sends = self.sends_to(mark, uid)
        self.assertEqual(len(sends), 1, sends)
        self.assertEqual(sends[0]["text"], "WELCOME Ali\nJOIN Ali")
        buttons = self.kb_flat_payload(sends[0])
        self.assertEqual(buttons[0]["text"], "GO CHANNEL")
        self.assertEqual(buttons[1]["text"], "I JOINED")

        # متن درخواست عضویت جداگانه هنوز برای تلاش‌های مسدودشده (دستورها/کال‌بک‌ها) استفاده می‌شود
        mark = self.mark()
        await self.feed_message("/wallet", uid, first_name="Ali")
        blocked_sends = self.sends_to(mark, uid)
        self.assertEqual(len(blocked_sends), 2, blocked_sends)
        self.assertEqual(blocked_sends[1]["text"], "JOIN NOW Ali")

    async def test_referral_and_admin_notify_once_through_join_flow(self):
        uid = 5610
        inviter_id = 5611
        await db.register_new_user(inviter_id, "inviter", "Inviter")
        await self.enable_gate()
        # اعلان کاربر جدید در تست‌های پایه خاموش است؛ اینجا روشنش می‌کنیم
        await db.set_setting(NEW_USER_NOTIFY_SETTING_KEY, "1")
        self.session.member_statuses[("@test_channel", uid)] = "left"

        mark = self.mark()
        await self.feed_message(f"/start ref_{inviter_id}", uid, first_name="Ali", username="ali_ref")
        sends = self.sends_to(mark, uid)
        self.assertEqual(len(sends), 1, sends)
        self.assertEqual(sends[0]["text"], DEFAULT_WELCOME_JOIN.format(name="Ali"))
        self.assertNotIn("خوش آمدید", sends[0]["text"])
        # پارامتر دعوت در همان اولین /start ذخیره و اعمال شده است
        user = await db.get_user(uid)
        self.assertEqual(int(user["referred_by"]), inviter_id)
        self.assertEqual(int((await db.get_user(inviter_id))["invite_count"]), 1)
        # اعلان کاربر جدید فقط یک بار و همان زمان اولین /start (قبل از عضویت) به ادمین می‌رسد
        admin_sends = [
            p for p in self.sends_to(mark, ADMIN_ID)
            if "کاربر جدید" in p.get("text", "") or "تعداد کل کاربران" in p.get("text", "")
        ]
        self.assertEqual(len(admin_sends), 1, self.sends_to(mark, ADMIN_ID))
        self.assertIn(str(uid), admin_sends[0]["text"])

        # هنوز عضو نیست → هشدار، بدون منو، بدون از دست رفتن دعوت یا اعلان تکراری
        mark = self.mark()
        await self.feed_callback("membership_check", uid, first_name="Ali")
        self.assertEqual(self.callback_answers_since(mark)[0]["text"], DEFAULT_NOT_JOINED)
        self.assertEqual(self.sends_to(mark, uid), [])
        self.assertEqual(int((await db.get_user(uid))["referred_by"]), inviter_id)
        self.assertEqual(int((await db.get_user(inviter_id))["invite_count"]), 1)
        self.assertEqual(self.sends_to(mark, ADMIN_ID), [])

        # عضویت + دکمه «عضو شدم» → پیام موفقیت و سپس منوی اصلی کامل
        self.session.member_statuses[("@test_channel", uid)] = "member"
        mark = self.mark()
        await self.feed_callback("membership_check", uid, first_name="Ali")
        edits = self.method_payload_since(mark, "EditMessageText")
        self.assertEqual(len(edits), 1)
        self.assertEqual(edits[0]["text"], DEFAULT_SUCCESS)
        sends = self.sends_to(mark, uid)
        self.assertEqual(len(sends), 1, sends)
        self.assertIn("خوش آمدید", sends[0]["text"])
        self.assertTrue(self.kb_flat_payload(sends[0]))
        self.assertEqual(int((await db.get_user(uid))["referred_by"]), inviter_id)
        self.assertEqual(int((await db.get_user(inviter_id))["invite_count"]), 1)
        self.assertEqual(self.sends_to(mark, ADMIN_ID), [])

        # /start دوم: منوی عادی مستقیم، بدون پیام عضویت، بدون اعلان/شمارش دوباره
        mark = self.mark()
        await self.feed_message(f"/start ref_{inviter_id}", uid, first_name="Ali", username="ali_ref")
        sends = self.sends_to(mark, uid)
        self.assertEqual(len(sends), 1, sends)
        self.assertIn("خوش آمدید", sends[0]["text"])
        self.assertNotIn("عضو شوید", sends[0]["text"])
        self.assertEqual(int((await db.get_user(uid))["referred_by"]), inviter_id)
        self.assertEqual(int((await db.get_user(inviter_id))["invite_count"]), 1)
        self.assertEqual(self.sends_to(mark, ADMIN_ID), [])


# ============================================================================
#                         تست‌های API پنل مدیریت
# ============================================================================

class MembershipAdminApiTests(BasePanelTest):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.setup_admin()
        membership.reset_state()

    async def asyncTearDown(self):
        membership.reset_state()
        await super().asyncTearDown()

    def _channel(self, **overrides):
        ch = {"chat_id": "@test_channel", "join_url": "https://t.me/test_channel", "label": ""}
        ch.update(overrides)
        return ch

    async def test_default_texts_settings_payload_and_auth_csrf(self):
        # متن‌های پیش‌فرض دقیقاً مطابق خواسته
        self.assertEqual(await db.get_text("membership_welcome_join_text"), DEFAULT_WELCOME_JOIN)
        self.assertEqual(await db.get_text("membership_join_notice_text"), DEFAULT_JOIN_NOTICE)
        self.assertEqual(await db.get_text("membership_btn_join"), DEFAULT_BTN_JOIN)
        self.assertEqual(await db.get_text("membership_btn_check"), DEFAULT_BTN_CHECK)
        self.assertEqual(await db.get_text("membership_not_joined_text"), DEFAULT_NOT_JOINED)
        self.assertEqual(await db.get_text("membership_success_text"), DEFAULT_SUCCESS)
        self.assertEqual(await db.get_text("membership_blocked_text"), DEFAULT_BLOCKED)

        res = await self.req("GET", "/settings")
        self.assertEqual(res.status, 200, await res.text())
        data = await res.json()
        ms = data["membership"]
        self.assertFalse(ms["enabled"])
        self.assertFalse(ms["active"])
        self.assertTrue(ms["allow_on_error"])
        self.assertEqual(ms["channels"], [])
        self.assertEqual(ms["verified_count"], 0)
        for key in (
            "membership_welcome_join_text", "membership_join_notice_text",
            "membership_btn_join", "membership_btn_check",
            "membership_not_joined_text", "membership_success_text", "membership_blocked_text",
        ):
            self.assertIn(key, ms["text_keys"])

        # کلیدهای جدید در لیست متن‌ها هستند
        res = await self.req("GET", "/texts")
        texts = {t["key"]: t["value"] for t in (await res.json())["texts"]}
        self.assertEqual(texts["membership_welcome_join_text"], DEFAULT_WELCOME_JOIN)
        self.assertEqual(texts["membership_join_notice_text"], DEFAULT_JOIN_NOTICE)
        self.assertEqual(texts["membership_btn_check"], DEFAULT_BTN_CHECK)

        # ویرایش متن دکمه از تب متن‌ها
        res = await self.req("PUT", "/texts/membership_btn_check", {"value": "عضو شدم ✅"})
        self.assertEqual(res.status, 200, await res.text())
        self.assertEqual(await db.get_text("membership_btn_check"), "عضو شدم ✅")
        # متن ترکیبی خوش‌آمد + عضویت هم از تب متن‌ها قابل ویرایش است
        res = await self.req("PUT", "/texts/membership_welcome_join_text", {"value": "سلام {name} 👋"})
        self.assertEqual(res.status, 200, await res.text())
        self.assertEqual(await db.get_text("membership_welcome_join_text"), "سلام {name} 👋")

        # CSRF و احراز هویت
        res = await self.req("PUT", "/settings", {"membership": {"enabled": False}}, csrf=None)
        self.assertEqual(res.status, 403)
        res = await self.req("POST", "/membership/test", {"channels": [{"chat_id": "@x"}]}, csrf=None)
        self.assertEqual(res.status, 403)
        self.client.session.cookie_jar.clear()
        res = await self.client.post(
            "/admin/api/membership/test", json={"channels": [{"chat_id": "@x"}]}
        )
        self.assertEqual(res.status, 401)
        res = await self.client.get("/admin/api/settings")
        self.assertEqual(res.status, 401)

    async def test_settings_validation_and_persistence(self):
        # فعال‌سازی بدون کانال
        res = await self.req("PUT", "/settings", {"membership": {"enabled": True}})
        self.assertEqual(res.status, 400)
        self.assertIn("membership.channels", (await res.json()).get("fields", {}))

        bad_cases = [
            ({"membership": "bad"}, "membership"),
            ({"membership": {"enabled": "maybe"}}, "membership.enabled"),
            ({"membership": {"allow_on_error": "maybe"}}, "membership.allow_on_error"),
            ({"membership": {"channels": "bad"}}, "membership.channels"),
            ({"membership": {"channels": [{"chat_id": "", "join_url": "https://t.me/x"}]}}, "membership.channels"),
            ({"membership": {"channels": [{"chat_id": "https://t.me/x", "join_url": "https://t.me/x"}]}}, "membership.channels"),
            ({"membership": {"channels": [{"chat_id": "@ok_channel", "join_url": ""}]}}, "membership.channels"),
            ({"membership": {"channels": [{"chat_id": "@ok_channel", "join_url": "javascript:alert(1)"}]}}, "membership.channels"),
            ({"membership": {"channels": [{"chat_id": "@ok_channel", "join_url": "https://t.me/a b"}]}}, "membership.channels"),
            ({"membership": {"channels": [
                {"chat_id": "@dup", "join_url": "https://t.me/a"},
                {"chat_id": "@DUP", "join_url": "https://t.me/b"},
            ]}}, "membership.channels"),
            ({"membership": {"channels": [self._channel(label="x" * 65)]}}, "membership.channels"),
            ({"membership": {"channels": [self._channel(chat_id=str(-1000000000000 - i)) for i in range(21)]}}, "membership.channels"),
            ({"membership": {"enabled": True, "channels": []}}, "membership.channels"),
        ]
        for body, field_name in bad_cases:
            res = await self.req("PUT", "/settings", body)
            self.assertEqual(res.status, 400, (body, await res.text()))
            fields = (await res.json()).get("fields", {})
            self.assertIn(field_name, fields, (body, fields))

        # ذخیره معتبر با دو کانال + نادیده گرفتن ردیف خالی + برچسب تمیز
        res = await self.req("PUT", "/settings", {"membership": {
            "enabled": True,
            "allow_on_error": False,
            "channels": [
                {"chat_id": " -1001234567890 ", "join_url": "https://t.me/+Invite", "label": "کانال اصلی\n"},
                {"chat_id": "", "join_url": "", "label": ""},
                {"chat_id": "@public_channel", "join_url": "https://t.me/public_channel"},
            ],
        }})
        self.assertEqual(res.status, 200, await res.text())
        saved = (await res.json())["membership"]
        self.assertTrue(saved["enabled"])
        self.assertTrue(saved["active"])
        self.assertFalse(saved["allow_on_error"])
        self.assertEqual(len(saved["channels"]), 2)
        self.assertEqual(saved["channels"][0]["chat_id"], "-1001234567890")
        self.assertEqual(saved["channels"][0]["label"], "کانال اصلی")
        self.assertEqual(saved["channels"][1]["chat_id"], "@public_channel")
        self.assertEqual(saved["channels"][1]["label"], "")

        stored = await membership.get_settings()
        self.assertTrue(stored["active"])
        self.assertEqual(len(stored["channels"]), 2)
        self.assertFalse(stored["allow_on_error"])
        raw = json.loads(await db.get_setting(membership.SETTING_CHANNELS))
        self.assertEqual(len(raw), 2)

        # شمارنده کاربران تأییدشده
        await db.get_or_create_user(8801, "u8801", "U")
        await db.get_or_create_user(8802, "u8802", "U")
        await db.set_user_membership_verified(8801, True)
        res = await self.req("GET", "/settings")
        self.assertEqual((await res.json())["membership"]["verified_count"], 1)

        # خاموش کردن بدون حذف کانال‌ها
        res = await self.req("PUT", "/settings", {"membership": {"enabled": False}})
        self.assertEqual(res.status, 200)
        saved = (await res.json())["membership"]
        self.assertFalse(saved["enabled"])
        self.assertFalse(saved["active"])
        self.assertEqual(len(saved["channels"]), 2)

    async def test_membership_test_endpoint_statuses(self):
        bot = self.fake_bot
        bot.id = 123456
        statuses = {
            "@ok_channel": "administrator",
            "@creator_channel": "creator",
            "@plain_channel": "member",
            "@left_channel": "left",
            "@kicked_channel": "kicked",
        }

        async def fake_get_chat(chat_id):
            if chat_id == "@missing":
                raise RuntimeError("Bad Request: chat not found")
            return SimpleNamespace(title="کانال " + chat_id, username=chat_id.lstrip("@"))

        async def fake_get_chat_member(chat_id, user_id):
            self.assertEqual(int(user_id), 123456)
            return SimpleNamespace(status=statuses.get(chat_id, "left"))

        async def fake_get_chat_member_count(chat_id):
            return 42

        bot.get_chat = fake_get_chat
        bot.get_chat_member = fake_get_chat_member
        bot.get_chat_member_count = fake_get_chat_member_count

        res = await self.req("POST", "/membership/test", {"channels": [
            {"chat_id": "@ok_channel"},
            {"chat_id": "@creator_channel"},
            {"chat_id": "@plain_channel"},
            {"chat_id": "@left_channel"},
            {"chat_id": "@missing"},
            {"chat_id": "not a channel"},
        ]})
        self.assertEqual(res.status, 200, await res.text())
        data = await res.json()
        self.assertFalse(data["ok"])
        results = {r["chat_id"]: r for r in data["results"]}
        self.assertEqual(len(results), 6)

        ok = results["@ok_channel"]
        self.assertTrue(ok["ok"])
        self.assertTrue(ok["is_admin"])
        self.assertTrue(ok["can_read_members"])
        self.assertEqual(ok["members_count"], 42)
        self.assertEqual(ok["title"], "کانال @ok_channel")
        self.assertIn("ادمین است", ok["message"])

        creator = results["@creator_channel"]
        self.assertTrue(creator["ok"])
        self.assertTrue(creator["is_admin"])

        plain = results["@plain_channel"]
        self.assertFalse(plain["ok"])
        self.assertFalse(plain["is_admin"])
        self.assertFalse(plain["can_read_members"])
        self.assertIn("ادمین نیست", plain["message"])

        self.assertIn("عضو این کانال نیست", results["@left_channel"]["message"])
        missing = results["@missing"]
        self.assertFalse(missing["ok"])
        self.assertIn("کانال پیدا نشد", missing["message"])
        invalid = results["not a channel"]
        self.assertFalse(invalid["ok"])
        self.assertIn("نامعتبر", invalid["message"])

        # فقط کانال سالم → ok True
        res = await self.req("POST", "/membership/test", {"channels": [{"chat_id": "@ok_channel"}]})
        data = await res.json()
        self.assertTrue(data["ok"])

        # تست با تنظیمات ذخیره‌شده (بدون ارسال channels)
        res = await self.req("PUT", "/settings", {"membership": {
            "enabled": True, "channels": [self._channel(chat_id="@ok_channel")]
        }})
        self.assertEqual(res.status, 200, await res.text())
        res = await self.req("POST", "/membership/test", {})
        data = await res.json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["results"][0]["chat_id"], "@ok_channel")

        # بدون کانال → 400
        await membership.save_settings({"enabled": False, "channels": []})
        res = await self.req("POST", "/membership/test", {})
        self.assertEqual(res.status, 400)

        # خطای شمارش اعضا → can_read_members False
        async def failing_count(chat_id):
            raise RuntimeError("Bad Request: not enough rights")

        bot.get_chat_member_count = failing_count
        res = await self.req("POST", "/membership/test", {"channels": [{"chat_id": "@ok_channel"}]})
        data = await res.json()
        self.assertFalse(data["ok"])
        r = data["results"][0]
        self.assertTrue(r["is_admin"])
        self.assertFalse(r["can_read_members"])


    async def test_mini_app_api_blocked_for_non_member(self):
        uid = 8820
        await db.get_or_create_user(uid, "miniapp", "Mini")

        async def fake_get_chat_member(chat_id, user_id):
            self.assertEqual(chat_id, "@test_channel")
            return SimpleNamespace(status=self.member_statuses.get(int(user_id), "left"))

        self.fake_bot.get_chat_member = fake_get_chat_member
        self.fake_bot.id = 123456
        self.member_statuses = {}

        old_token = config.BOT_TOKEN
        old_webapp_token = webapp.BOT_TOKEN
        token = "123456:TEST_TOKEN_FOR_UNIT_TESTS"
        config.BOT_TOKEN = token
        webapp.BOT_TOKEN = token
        try:
            ok = await membership.save_settings({
                "enabled": True,
                "allow_on_error": True,
                "channels": [self._channel()],
            })
            membership.clear_cache()
            pairs = {
                "auth_date": str(int(time.time())),
                "query_id": "AAE-test",
                "user": json.dumps({"id": uid, "first_name": "Mini", "username": "miniapp"}),
            }
            check = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
            secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
            pairs["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
            init_data = urlencode(pairs)
            headers = {"X-Telegram-Init-Data": init_data}

            # غیرعضو → 403
            res = await self.client.get("/api/me", headers=headers)
            self.assertEqual(res.status, 403)
            data = await res.json()
            self.assertEqual(data["error"], "membership_required")
            self.assertIn("عضو شوید", data["message"])

            # عضو → 200
            self.member_statuses[uid] = "member"
            membership.clear_cache()
            res = await self.client.get("/api/me", headers=headers)
            self.assertEqual(res.status, 200, await res.text())
            data = await res.json()
            self.assertEqual(data["id"], uid)
        finally:
            config.BOT_TOKEN = old_token
            webapp.BOT_TOKEN = old_webapp_token
            membership.reset_state()


class MembershipMigrationTests(BasePanelTest):
    async def test_old_database_migration_is_safe_and_idempotent(self):
        old_db = db.DB_NAME
        new_db = os.path.join(self.tmpdir.name, "old_vpnbot.db")
        async with aiosqlite.connect(new_db) as conn:
            await conn.execute(
                """CREATE TABLE users (
                    telegram_id INTEGER PRIMARY KEY,
                    username TEXT,
                    first_name TEXT,
                    wallet_balance INTEGER DEFAULT 0,
                    invite_count INTEGER DEFAULT 0,
                    referred_by INTEGER,
                    is_banned INTEGER DEFAULT 0,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP
                )"""
            )
            await conn.execute(
                "INSERT INTO users (telegram_id, username, first_name, wallet_balance) VALUES (?, ?, ?, ?)",
                (4444, "olduser", "Old", 50000),
            )
            await conn.commit()

        db.DB_NAME = new_db
        try:
            await db.init_db()
            await db.init_db()  # idempotent
            async with aiosqlite.connect(new_db) as conn:
                cur = await conn.execute("PRAGMA table_info(users)")
                cols = {row[1] for row in await cur.fetchall()}
            self.assertIn("membership_verified", cols)
            self.assertIn("membership_verified_at", cols)
            user = await db.get_user(4444)
            self.assertEqual(user["wallet_balance"], 50000)
            self.assertEqual(int(user["membership_verified"]), 0)
            await db.set_user_membership_verified(4444, True)
            self.assertEqual(await db.get_membership_verified_count(), 1)
            await db.set_user_membership_verified(4444, False)
            self.assertEqual(await db.get_membership_verified_count(), 0)
            # متن ترکیبی جدید /start هم به‌صورت idempotent روی دیتابیس قدیمی seed می‌شود
            self.assertEqual(await db.get_text("membership_welcome_join_text"), DEFAULT_WELCOME_JOIN)
        finally:
            db.DB_NAME = old_db

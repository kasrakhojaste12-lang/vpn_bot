# -*- coding: utf-8 -*-
"""تست‌های Feature 2: اعلان تایید/رد پرداخت به کاربر با دکمه خرید و دلیل اختیاری."""
from __future__ import annotations

import time
import unittest
from types import SimpleNamespace

import config
import database as db
import instant_delivery
import menu_service
import pasarguard
import provisioning
import services
from callback_data import ChargeDecisionCallback
from tests.mock_pasarguard import MockPasarguardServer
from states import AdminRejectStates

try:
    from .test_new_features import FeatureBotTestBase
    from .test_admin_panel import CaptureSession
except ImportError:
    from test_new_features import FeatureBotTestBase
    from test_admin_panel import CaptureSession

ADMIN_ID = 900001


class FailingUserSendSession(CaptureSession):
    """ارسال به کاربر مشخص را با خطا (بلاک بودن) مواجه می‌کند."""

    def __init__(self, failing_chat_id: int):
        super().__init__()
        self.failing_chat_id = failing_chat_id

    async def make_request(self, bot, method, timeout=None):
        if type(method).__name__ == "SendMessage" and getattr(method, "chat_id", None) == self.failing_chat_id:
            raise RuntimeError("Forbidden: bot was blocked by the user")
        return await super().make_request(bot, method, timeout=timeout)


class PaymentNotificationTests(FeatureBotTestBase):
    def sends_since(self, mark: int, chat_id: int | None = None) -> list[dict]:
        result = []
        for m in self.calls_since(mark, "SendMessage"):
            if chat_id is None or m["payload"].get("chat_id") == chat_id:
                result.append(m)
        return result

    async def make_charge(self, user_id: int, balance: int = 0) -> int:
        await db.get_or_create_user(user_id, f"u{user_id}", f"User{user_id}")
        if balance:
            await db.update_balance(user_id, balance)
        return await db.create_transaction(user_id, 0, "charge", "pending")

    async def test_bot_admin_approve_sends_editable_message_with_buy_button_flow(self):
        uid = 9501
        tx_id = await self.make_charge(uid)

        # ادمین روی دکمه تایید کلیک می‌کند و مبلغ را می‌فرستد
        await self.feed_callback(ChargeDecisionCallback(action="approve", tx_id=tx_id).pack(), ADMIN_ID)
        mark = self.mark()
        await self.feed_message("50000", ADMIN_ID)
        self.assertEqual((await db.get_transaction(tx_id))["status"], "approved")
        self.assertEqual((await db.get_transaction(tx_id))["amount"], 50000)
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 50000)

        user_msgs = self.sends_since(mark, uid)
        self.assertEqual(len(user_msgs), 1, user_msgs)
        payload = user_msgs[0]["payload"]
        expected_text = await db.get_text("charge_approved_text")
        self.assertTrue(expected_text)
        self.assertIn(config.format_toman(50000), payload["text"])
        self.assertIn(config.format_toman(50000), payload["text"])
        self.assertIn("موجودی جدید", payload["text"])
        buttons = [b for row in (payload.get("reply_markup") or {}).get("inline_keyboard", []) for b in row]
        self.assertEqual(len(buttons), 1, buttons)
        self.assertEqual(buttons[0]["text"], "🛒 خرید")

        # کلیک روی دکمه خرید مستقیماً جریان خرید (دسته‌بندی‌ها) را باز می‌کند
        buy_item = await db.get_menu_item_by_legacy_key("menu_buy")
        mark2 = self.mark()
        await self.feed_callback(buttons[0]["callback_data"], uid, message_text=payload["text"])
        edits = self.calls_since(mark2, "EditMessageText")
        self.assertTrue(edits, self.calls_since(mark2))
        edit_payload = edits[-1]["payload"]
        self.assertEqual(edit_payload["text"], buy_item["response_text"])
        edit_buttons = [b for row in (edit_payload.get("reply_markup") or {}).get("inline_keyboard", []) for b in row]
        self.assertTrue(any("dm:" in (b.get("callback_data") or "") for b in edit_buttons), edit_buttons)

        # تایید دوباره rejected و بدون شارژ/پیام اضافه
        from aiogram.types import CallbackQuery
        # سرویس مستقیماً خطا می‌دهد
        with self.assertRaises(services.ServiceError):
            await services.approve_charge(self.tg_bot, tx_id, 50000)
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 50000)

    async def test_approved_text_and_button_are_editable(self):
        uid = 9502
        tx_id = await self.make_charge(uid)
        await db.set_text("charge_approved_text", "APPROVED {amount} / {new_balance}")
        await db.set_text("btn_charge_approved_buy", "BUY NOW")
        mark = self.mark()
        new_balance = await services.approve_charge(self.tg_bot, tx_id, 12000)
        self.assertEqual(new_balance, 12000)
        msgs = self.sends_since(mark, uid)
        self.assertEqual(len(msgs), 1)
        self.assertEqual(msgs[0]["payload"]["text"], f"APPROVED {config.format_toman(12000)} / {config.format_toman(12000)}")
        buttons = [b for row in (msgs[0]["payload"].get("reply_markup") or {}).get("inline_keyboard", []) for b in row]
        self.assertEqual(buttons[0]["text"], "BUY NOW")

    async def test_bot_admin_reject_with_typed_reason_and_skip_button(self):
        uid1, uid2 = 9503, 9504
        tx1 = await self.make_charge(uid1)
        tx2 = await self.make_charge(uid2)
        await db.set_text("charge_rejected_text", "REJECTED {reason} / {tx_id}")

        # رد با دلیل: ابتدا ادمین دکمه رد را می‌زند → درخواست دلیل
        mark_prompt = self.mark()
        await self.feed_callback(ChargeDecisionCallback(action="reject", tx_id=tx1).pack(), ADMIN_ID)
        self.assertEqual(await self.state_of(ADMIN_ID), AdminRejectStates.waiting_reason.state)
        prompt_msgs = self.sends_since(mark_prompt, ADMIN_ID)
        self.assertTrue(prompt_msgs)
        self.assertIn("دلیل رد", prompt_msgs[-1]["payload"]["text"])
        prompt_buttons = [b for row in (prompt_msgs[-1]["payload"].get("reply_markup") or {}).get("inline_keyboard", []) for b in row]
        self.assertTrue(any(b.get("callback_data", "").startswith("charge:") for b in prompt_buttons), prompt_buttons)

        mark = self.mark()
        await self.feed_message("فیش تکراری است <b>", ADMIN_ID)
        self.assertIsNone(await self.state_of(ADMIN_ID))
        tx = await db.get_transaction(tx1)
        self.assertEqual(tx["status"], "rejected")
        self.assertEqual(tx["reject_reason"], "فیش تکراری است <b>")
        self.assertEqual((await db.get_user(uid1))["wallet_balance"], 0)
        rejected_msgs = self.sends_since(mark, uid1)
        self.assertEqual(len(rejected_msgs), 1, rejected_msgs)
        text1 = rejected_msgs[0]["payload"]["text"]
        self.assertIn("REJECTED", text1)
        self.assertIn("فیش تکراری است &lt;b&gt;", text1)  # HTML-escaped
        self.assertIn(str(tx1), text1)
        # پاسخ تایید به ادمین
        self.assertTrue(self.sends_since(mark, ADMIN_ID))

        # رد بدون دلیل با دکمه skip
        await self.feed_callback(ChargeDecisionCallback(action="reject", tx_id=tx2).pack(), ADMIN_ID)
        mark2 = self.mark()
        await self.feed_callback(ChargeDecisionCallback(action="reject_skip", tx_id=tx2).pack(), ADMIN_ID)
        tx_b = await db.get_transaction(tx2)
        self.assertEqual(tx_b["status"], "rejected")
        self.assertIsNone(tx_b["reject_reason"])
        rejected2 = self.sends_since(mark2, uid2)
        self.assertEqual(len(rejected2), 1, rejected2)
        text2 = rejected2[0]["payload"]["text"]
        self.assertIn("REJECTED", text2)
        self.assertIn("ذکر نشده", text2)
        self.assertNotIn("دلیل رد:", text2)

    async def test_blocked_user_approve_reject_are_graceful(self):
        uid = 9505
        tx1 = await self.make_charge(uid)
        tx2 = await self.make_charge(uid)
        failing_bot = SimpleNamespace(
            send_message=self._blocked_send,
        )
        # نباید خطا بدهد؛ عملیات مالی/وضعیت کامل می‌شود
        new_balance = await services.approve_charge(failing_bot, tx1, 7000)
        self.assertEqual(new_balance, 7000)
        self.assertEqual((await db.get_transaction(tx1))["status"], "approved")
        await services.reject_charge(failing_bot, tx2, reason="تست")
        self.assertEqual((await db.get_transaction(tx2))["status"], "rejected")
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 7000)

    async def _blocked_send(self, *args, **kwargs):
        raise RuntimeError("Forbidden: bot was blocked by the user")


class PaymentNotificationPanelApiTests(FeatureBotTestBase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.setup_admin()

    async def test_panel_approve_reject_charge_api_validation_notify_and_security(self):
        uid = 9601
        await db.get_or_create_user(uid, "u9601", "User9601")
        tx1 = await db.create_transaction(uid, 0, "charge", "pending")
        tx2 = await db.create_transaction(uid, 0, "charge", "pending")

        # بدون CSRF 403
        res = await self.req("POST", f"/orders/{tx1}/approve-charge", {"amount": 20000}, csrf=None)
        self.assertEqual(res.status, 403)
        # مبلغ نامعتبر 400
        for bad in (0, -5, "abc", None, True):
            res = await self.req("POST", f"/orders/{tx1}/approve-charge", {"amount": bad})
            self.assertEqual(res.status, 400, bad)
        self.assertEqual((await db.get_transaction(tx1))["status"], "pending")

        res = await self.req("POST", f"/orders/{tx1}/approve-charge", {"amount": 20000})
        self.assertEqual(res.status, 200, await res.text())
        data = await res.json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["new_balance"], 20000)
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 20000)
        tx = await db.get_transaction(tx1)
        self.assertEqual(tx["status"], "approved")
        self.assertEqual(tx["amount"], 20000)
        # پیام تایید به کاربر با دکمه خرید (FakeBot)
        sent = [s for s in self.fake_bot.sent if s["chat_id"] == uid]
        self.assertEqual(len(sent), 1, sent)
        self.assertIn(config.format_toman(20000), sent[0]["text"])
        markup = sent[0]["kwargs"].get("reply_markup")
        btn = markup.inline_keyboard[0][0]
        self.assertEqual(btn.text, "🛒 خرید")

        # تایید دوباره 409
        res = await self.req("POST", f"/orders/{tx1}/approve-charge", {"amount": 20000})
        self.assertEqual(res.status, 409)

        # رد با دلیل
        res = await self.req("POST", f"/orders/{tx2}/reject-charge", {"reason": "مبلغ اشتباه"})
        self.assertEqual(res.status, 200, await res.text())
        tx_b = await db.get_transaction(tx2)
        self.assertEqual(tx_b["status"], "rejected")
        self.assertEqual(tx_b["reject_reason"], "مبلغ اشتباه")
        sent2 = [s for s in self.fake_bot.sent if s["chat_id"] == uid]
        self.assertEqual(len(sent2), 2, sent2)
        self.assertIn("مبلغ اشتباه", sent2[1]["text"])
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 20000)

        # مسیرهای جدید بدون نشست مسدود
        self.client.session.cookie_jar.clear()
        res = await self.client.post(f"/admin/api/orders/{tx2}/approve-charge", json={"amount": 100})
        self.assertEqual(res.status, 401)
        res = await self.client.post(f"/admin/api/orders/{tx2}/reject-charge", json={"reason": "x"})
        self.assertEqual(res.status, 401)
        res = await self.client.get(f"/admin/api/orders/{tx1}/receipt")
        self.assertEqual(res.status, 401)


class DirectPurchaseNoDuplicateMessageTests(FeatureBotTestBase):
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

    async def asyncTearDown(self):
        pasarguard.reset_token_cache()
        await self.mock.stop()
        await super().asyncTearDown()

    async def test_direct_purchase_approval_only_sends_config_delivery(self):
        uid = 9701
        await db.get_or_create_user(uid, "u9701", "User9701")
        await db.update_balance(uid, 100000)
        plan = await db.get_plan("vol_30")
        tx_id = await services.buy_plan(self.tg_bot, uid, "vol_30")
        mark = self.mark()
        result = await provisioning.approve_purchase(self.tg_bot, tx_id)
        self.assertTrue(result["ok"], result)
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 100000 - int(plan["price"]))
        # پیام موجود «در حال آماده‌سازی/تحویل» مجاز است، اما پیام جداگانه «تایید شارژ» نباید ارسال شود
        pending_text = await menu_service.text("provisioning_pending_text")
        text_msgs = [
            m for m in self.calls_since(mark, "SendMessage")
            if m["payload"].get("chat_id") == uid
        ]
        self.assertEqual(len(text_msgs), 1, text_msgs)
        self.assertEqual(text_msgs[0]["payload"]["text"], pending_text)
        photos = [m for m in self.calls_since(mark, "SendPhoto")
                  if m["payload"].get("chat_id") == uid]
        self.assertEqual(len(photos), 1, photos)
        # متن تحویل داخل کپشن/پیام QR است
        delivery_text = await db.get_text("config_delivery_text")
        self.assertTrue(delivery_text)
        approved_text = await db.get_text("charge_approved_text")
        sent_texts = [m["payload"].get("caption", "") for m in photos] + [
            m["payload"].get("text", "") for m in text_msgs
        ]
        self.assertFalse(any(approved_text[:20] in t for t in sent_texts))
        self.assertFalse(any("موجودی جدید کیف پول" in t for t in sent_texts))


if __name__ == "__main__":
    unittest.main()

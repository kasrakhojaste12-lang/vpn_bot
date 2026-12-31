# -*- coding: utf-8 -*-
"""تست‌های حالت تایید خودکار سفارش‌ها و دکمه «عدم ارسال و بازگشت وجه به کیف پول»."""
from __future__ import annotations

import asyncio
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
import auto_approval
from callback_data import (
    ApprovePurchaseCallback,
    RefundDecisionCallback,
    RefundPurchaseCallback,
    RetryProvisioningCallback,
)
from tests.mock_pasarguard import MockPasarguardServer

try:
    from .test_new_features import FeatureBotTestBase
    from .test_admin_panel import ADMIN_USER
except ImportError:
    from test_new_features import FeatureBotTestBase
    from test_admin_panel import ADMIN_USER

ADMIN_ID = 900001


class RecordingBot:
    """ربات جعلی با شناسه پیام واقعی برای بررسی ویرایش/حذف دکمه‌های اعلان ادمین."""

    def __init__(self):
        self.sent: list[dict] = []
        self.photos: list[dict] = []
        self.edits: list[dict] = []
        self._next_id = 5000

    async def send_message(self, chat_id, text, reply_markup=None, **kwargs):
        self._next_id += 1
        self.sent.append({
            "chat_id": int(chat_id), "text": text, "reply_markup": reply_markup,
            "message_id": self._next_id, "kind": "text",
        })
        return SimpleNamespace(message_id=self._next_id, chat=SimpleNamespace(id=int(chat_id)))

    async def send_photo(self, chat_id, photo, caption=None, reply_markup=None, **kwargs):
        self._next_id += 1
        self.photos.append({
            "chat_id": int(chat_id), "caption": caption, "reply_markup": reply_markup,
            "message_id": self._next_id,
        })
        return SimpleNamespace(message_id=self._next_id, photo=[SimpleNamespace(file_id="ph")])

    async def edit_message_text(self, chat_id, message_id, text, reply_markup=None, **kwargs):
        self.edits.append({
            "chat_id": int(chat_id), "message_id": int(message_id),
            "text": text, "reply_markup": reply_markup,
        })
        return True


def kb_buttons(reply_markup) -> list[tuple[str | None, str | None]]:
    """لیست (callback_data, text) دکمه‌های InlineKeyboardMarkup"""
    rows = getattr(reply_markup, "inline_keyboard", None)
    if not rows and isinstance(reply_markup, dict):
        rows = reply_markup.get("inline_keyboard") or []
    out = []
    for row in rows or []:
        for btn in row:
            if isinstance(btn, dict):
                out.append((btn.get("callback_data"), btn.get("text")))
            else:
                out.append((getattr(btn, "callback_data", None), getattr(btn, "text", None)))
    return out


class AutoRefundBase(FeatureBotTestBase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        # این تست‌ها مسیر قدیمی «حالت تایید خودکار» و بازگشت وجه را جدا از ارسال فوری بررسی می‌کنند
        await instant_delivery.save_settings({"enabled": False})
        self.mock = MockPasarguardServer()
        await self.mock.start()
        self.state = self.mock.state
        config.PANEL_URL = self.mock.url
        config.PANEL_API_KEY = self.state.api_key
        config.PANEL_AUTH_MODE = "api_key"
        config.PANEL_GROUP_IDS = [1]
        config.PANEL_HTTP_BACKOFF_SECONDS = 0.0
        config.PANEL_RETRY_BASE_SECONDS = 60
        config.PANEL_RETRY_INTERVAL_SECONDS = 0
        pasarguard.reset_token_cache()
        self.rbot = RecordingBot()
        await db.create_plan("aa_plan", "پلن تست خودکار", 50000, "volume", 12, None, 15)
        await db.create_plan("aa_rich", "پلن گران", 80000, "volume", 30, None, 30)

    async def asyncTearDown(self):
        pasarguard.reset_token_cache()
        await self.mock.stop()
        await super().asyncTearDown()

    async def make_user(self, uid: int, balance: int = 0, username: str | None = None):
        await db.get_or_create_user(uid, username or f"u{uid}", f"User{uid}")
        if balance:
            await db.update_balance(uid, balance)

    def panel_username(self, uid: int, tx_id: int) -> str:
        return f"u{uid}_1"

    def panel_users(self) -> dict:
        return self.state.users

    async def admin_messages(self, bot=None) -> list[dict]:
        bot = bot or self.rbot
        return [m for m in bot.sent if m["chat_id"] == ADMIN_ID]

    async def customer_messages(self, uid: int, bot=None) -> list[dict]:
        bot = bot or self.rbot
        return [m for m in bot.sent if m["chat_id"] == uid]

    async def auto_settings(self, **values):
        base = {"enabled": True, "scope": "wallet", "max_amount": 0, "daily_limit_per_user": 0}
        base.update(values)
        await auto_approval.save_settings(base)
        return await auto_approval.get_settings()


# ============================================================================
#                          حالت تایید خودکار
# ============================================================================

class AutoApprovalFlowTests(AutoRefundBase):
    async def test_auto_off_new_purchase_shows_three_buttons_and_waits(self):
        self.assertFalse((await auto_approval.get_settings())["enabled"])
        uid = 6001
        await self.make_user(uid, 120000)

        tx_id = await services.buy_plan(self.rbot, uid, "aa_plan")

        tx = await db.get_transaction(tx_id)
        self.assertEqual(tx["status"], "awaiting_delivery")
        self.assertEqual(tx["payment_state"], "held")
        self.assertIsNone(tx["approval_mode"])
        self.assertEqual(self.panel_users(), {})

        admins = await self.admin_messages()
        self.assertEqual(len(admins), 1)
        admin_msg = admins[0]
        self.assertIn("خرید جدید ثبت شد", admin_msg["text"])
        self.assertIn(str(tx_id), admin_msg["text"])
        callbacks = [cb for cb, _ in kb_buttons(admin_msg["reply_markup"])]
        self.assertEqual(len(callbacks), 3)
        self.assertIn(ApprovePurchaseCallback(tx_id=tx_id).pack(), callbacks)
        self.assertIn(RefundPurchaseCallback(tx_id=tx_id).pack(), callbacks)
        labels = [text for _, text in kb_buttons(admin_msg["reply_markup"])]
        self.assertTrue(any("عدم ارسال و بازگشت وجه به کیف پول" in (t or "") for t in labels), labels)

        # هیچ پیام «در حال آماده‌سازی» یا کانفیگی برای کاربر ارسال نشده
        self.assertEqual((await self.customer_messages(uid)), [])
        self.assertEqual(self.rbot.photos, [])
        # موجودی فقط رزرو شده، کسر نشده است
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 120000)
        summary = await db.get_wallet_summary(uid)
        self.assertEqual(summary["held"], 50000)
        self.assertEqual(summary["available"], 70000)
        self.assertEqual(await db.list_order_history(tx_id), [])

    async def test_auto_on_wallet_purchase_provisions_without_click_and_logs_auto(self):
        await self.auto_settings(enabled=True, scope="wallet")
        uid = 6002
        await self.make_user(6002, 100000)

        tx_id = await services.buy_plan(self.rbot, uid, "aa_plan")

        tx = await db.get_transaction(tx_id)
        self.assertEqual(tx["status"], "provisioned")
        self.assertEqual(tx["approval_mode"], "auto")
        self.assertEqual(tx["approved_by"], "auto")
        self.assertEqual(tx["payment_state"], "charged")
        self.assertGreater(int(tx["auto_approved_at"] or 0), 0)
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 50000)
        summary = await db.get_wallet_summary(uid)
        self.assertEqual(summary["held"], 0)
        self.assertEqual(summary["available"], 50000)

        username = self.panel_username(uid, tx_id)
        self.assertIn(username, self.panel_users())
        self.assertEqual(len(self.rbot.photos), 1)
        self.assertEqual(self.rbot.photos[0]["chat_id"], uid)

        # اعلان اطلاعاتی ادمین برای تایید خودکار: نتیجه موفق و بدون دکمه
        admins = await self.admin_messages()
        self.assertEqual(len(admins), 1)
        self.assertIn("خودکار", admins[0]["text"])
        self.assertIn("نتیجه: موفق", admins[0]["text"])
        self.assertIn(str(tx_id), admins[0]["text"])
        self.assertIsNone(admins[0]["reply_markup"])

        history = await db.list_order_history(tx_id)
        events = [h["event"] for h in history]
        self.assertIn("auto_approved", events)
        self.assertIn("provisioned", events)
        auto_ev = next(h for h in history if h["event"] == "auto_approved")
        self.assertEqual(auto_ev["actor_type"], "auto")
        self.assertEqual(auto_ev["detail"], "auto")

    async def test_auto_scope_wallet_skips_receipt_and_wallet_receipt_allows_it(self):
        await self.auto_settings(enabled=True, scope="wallet")
        uid = 6003
        await self.make_user(uid, 0)

        # سفارش با فیش/کارت‌به‌کارت (خارج از دامنه wallet)
        tx_receipt = await db.create_transaction(
            uid, 50000, "purchase", "awaiting_delivery", plan_key="aa_plan",
            receipt_photo_id="receipt_file_1", payment_state="legacy_charged",
        )
        outcome = await services.handle_new_purchase(self.rbot, tx_receipt)
        self.assertFalse(outcome.get("handled"))
        self.assertEqual(outcome.get("reason"), "scope")
        self.assertEqual((await db.get_transaction(tx_receipt))["status"], "awaiting_delivery")
        self.assertEqual(self.panel_users(), {})
        self.assertEqual(len(await self.admin_messages()), 1)
        self.assertEqual(len(kb_buttons((await self.admin_messages())[0]["reply_markup"])), 3)
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 0)

        # لغو سفارش اول: چون پرداخت فیشی خارج از کیف پول بوده، مبلغ به کیف پول برمی‌گردد
        cancelled = await db.refund_order_to_wallet(tx_receipt)
        self.assertTrue(cancelled["ok"])
        self.assertEqual(cancelled["action"], "refunded")
        self.assertEqual(cancelled["credited"], 50000)
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 50000)

        # دامنه wallet_receipt → سفارش فیشی خودکار تایید/ساخته می‌شود (موجودی کیف پول دست‌نخورده)
        tx_receipt2 = await db.create_transaction(
            uid, 50000, "purchase", "awaiting_delivery", plan_key="aa_plan",
            receipt_photo_id="receipt_file_2", payment_state="legacy_charged",
        )
        await self.auto_settings(enabled=True, scope="wallet_receipt")
        outcome2 = await services.handle_new_purchase(self.rbot, tx_receipt2)
        self.assertTrue(outcome2.get("handled"))
        self.assertTrue(outcome2.get("auto"))
        tx2 = await db.get_transaction(tx_receipt2)
        self.assertEqual(tx2["status"], "provisioned")
        self.assertEqual(tx2["approval_mode"], "auto")
        self.assertEqual(tx2["payment_method"], "receipt")
        self.assertIn(self.panel_username(uid, tx_receipt2), self.panel_users())
        # چون payment_state=legacy_charged بود، چیزی از کیف پول کسر نشد
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 50000)

        # دامنه wallet_receipt روش پرداخت ناشناخته را نمی‌پذیرد اما دامنه all می‌پذیرد
        settings = await auto_approval.get_settings()
        self.assertFalse(auto_approval.evaluate_eligibility(
            {"amount": 1000, "payment_method": "crypto"}, settings, 0)[0])
        self.assertTrue(auto_approval.evaluate_eligibility(
            {"amount": 1000, "payment_method": "crypto"},
            {**settings, "scope": "all"}, 0)[0])

    async def test_auto_max_amount_limit_keeps_expensive_order_manual(self):
        await self.auto_settings(enabled=True, scope="wallet", max_amount=60000)
        uid = 6004
        await self.make_user(uid, 300000)

        rich_tx = await services.buy_plan(self.rbot, uid, "aa_rich")
        tx_rich = await db.get_transaction(rich_tx)
        self.assertEqual(tx_rich["status"], "awaiting_delivery")
        self.assertIsNone(tx_rich["approval_mode"])
        self.assertEqual(self.panel_users(), {})
        admins = await self.admin_messages()
        self.assertEqual(len(admins), 1)
        self.assertEqual(len(kb_buttons(admins[0]["reply_markup"])), 3)

        # سفارش زیر/مساوی سقف → خودکار
        cheap_tx = await services.buy_plan(self.rbot, uid, "aa_plan")
        self.assertEqual((await db.get_transaction(cheap_tx))["status"], "provisioned")
        self.assertIn(self.panel_username(uid, cheap_tx), self.panel_users())
        # سفارش گران همچنان در انتظار است
        self.assertEqual((await db.get_transaction(rich_tx))["status"], "awaiting_delivery")

    async def test_auto_daily_limit_per_user(self):
        await self.auto_settings(enabled=True, scope="wallet", daily_limit_per_user=1)
        uid = 6005
        await self.make_user(uid, 300000)

        tx1 = await services.buy_plan(self.rbot, uid, "aa_plan")
        self.assertEqual((await db.get_transaction(tx1))["status"], "provisioned")
        self.assertEqual((await db.get_transaction(tx1))["approval_mode"], "auto")

        # سفارش دوم همان کاربر در همان روز → منتظر تایید دستی
        tx2 = await services.buy_plan(self.rbot, uid, "aa_plan")
        tx2_row = await db.get_transaction(tx2)
        self.assertEqual(tx2_row["status"], "awaiting_delivery")
        self.assertIsNone(tx2_row["approval_mode"])
        self.assertNotIn(f"u{uid}_2", self.panel_users())
        manual_msgs = [m for m in await self.admin_messages() if str(tx2) in m["text"]]
        self.assertEqual(len(manual_msgs), 1)
        self.assertEqual(len(kb_buttons(manual_msgs[0]["reply_markup"])), 3)

        # کاربر دیگر سهمیه مستقل دارد → خودکار
        other = 6006
        await self.make_user(other, 100000)
        tx3 = await services.buy_plan(self.rbot, other, "aa_plan")
        self.assertEqual((await db.get_transaction(tx3))["status"], "provisioned")

    async def test_auto_panel_failure_leaves_retry_state_without_charging_and_retry_charges_once(self):
        await self.auto_settings(enabled=True, scope="wallet")
        uid = 6007
        await self.make_user(uid, 100000)
        self.state.outage = True

        tx_id = await services.buy_plan(self.rbot, uid, "aa_plan")

        tx = await db.get_transaction(tx_id)
        self.assertEqual(tx["status"], "failed")
        self.assertEqual(tx["approval_mode"], "auto")
        self.assertEqual(tx["payment_state"], "released")
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 100000)
        summary = await db.get_wallet_summary(uid)
        self.assertEqual(summary["held"], 0)
        self.assertEqual(summary["available"], 100000)
        self.assertEqual(self.panel_users(), {})
        self.assertEqual(self.rbot.photos, [])

        # پیام موقت به مشتری
        pending = await menu_service.text("provisioning_pending_text")
        customer = await self.customer_messages(uid)
        self.assertEqual(len(customer), 1)
        self.assertEqual(customer[0]["text"], pending)

        # اعلان ادمین: نتیجه ناموفق + دکمه‌های تلاش مجدد و بازگشت وجه
        admins = await self.admin_messages()
        self.assertEqual(len(admins), 1)
        fail_msg = admins[0]
        self.assertIn("ناموفق", fail_msg["text"])
        self.assertIn("خودکار", fail_msg["text"])
        callbacks = [cb for cb, _ in kb_buttons(fail_msg["reply_markup"])]
        self.assertIn(RetryProvisioningCallback(tx_id=tx_id).pack(), callbacks)
        self.assertIn(RefundPurchaseCallback(tx_id=tx_id).pack(), callbacks)
        self.assertEqual(len(callbacks), 2)

        history = [h["event"] for h in await db.list_order_history(tx_id)]
        self.assertIn("auto_approved", history)
        self.assertIn("provisioning_failed", history)

        # بازیابی پنل + تلاش مجدد خودکار: فقط یک بار کسر از کیف پول
        self.state.outage = False
        res = await provisioning.auto_retry_failed(self.rbot, now=int(time.time()) + 10000)
        self.assertEqual(res["attempted"], 1)
        self.assertEqual(res["succeeded"], 1)
        tx_after = await db.get_transaction(tx_id)
        self.assertEqual(tx_after["status"], "provisioned")
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 50000)
        self.assertEqual((await db.get_wallet_summary(uid))["held"], 0)
        self.assertIn(self.panel_username(uid, tx_id), self.panel_users())
        self.assertEqual(len(self.rbot.photos), 1)
        # اعلان موفقیت تایید خودکار پس از تلاش مجدد
        success_msgs = [m for m in await self.admin_messages() if "نتیجه: موفق" in m["text"]]
        self.assertEqual(len(success_msgs), 1)
        ledger_rows, _ = await db.list_wallet_ledger(uid, limit=100)
        self.assertEqual(
            sum(1 for row in ledger_rows if row["type"] == "purchase_charge"), 1
        )


    async def test_concurrent_approvals_provision_and_charge_exactly_once(self):
        uid = 6008
        await self.make_user(uid, 100000)
        tx_id = await services.buy_plan(self.rbot, uid, "aa_plan")
        results = await asyncio.gather(
            provisioning.approve_purchase(self.rbot, tx_id, auto=False, actor_username="admin1"),
            provisioning.approve_purchase(self.rbot, tx_id, auto=False, actor_username="admin2"),
            return_exceptions=True,
        )
        successes = [r for r in results if isinstance(r, dict) and r.get("ok")]
        errors = [r for r in results if isinstance(r, provisioning.ProvisioningError)]
        self.assertEqual(len(successes), 1, results)
        self.assertEqual(len(errors), 1, results)
        self.assertIn(getattr(errors[0], "code", None), ("in_progress", "already_done"))
        tx = await db.get_transaction(tx_id)
        self.assertEqual(tx["status"], "provisioned")
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 50000)
        self.assertEqual((await db.get_wallet_summary(uid))["held"], 0)
        history = await db.list_order_history(tx_id)
        self.assertEqual(len([h for h in history if h["event"] == "manual_approved"]), 1)
        self.assertEqual(len([h for h in history if h["event"] == "provisioned"]), 1)
        self.assertEqual(len(self.rbot.photos), 1)
        creates = [r for r in self.state.requests
                   if r["method"] == "POST" and r["path"] == "/api/user"]
        self.assertEqual(len(creates), 1)


# ============================================================================
#                    دکمه عدم ارسال و بازگشت وجه به کیف پول
# ============================================================================

class RefundBotFlowTests(AutoRefundBase):
    async def test_refund_button_confirm_cancel_reason_and_admin_message_edit(self):
        uid = 6101
        await self.make_user(uid, 100000)
        tx_id = await services.buy_plan(self.rbot, uid, "aa_plan")
        original_admin_msg = (await self.admin_messages())[0]
        original_id = original_admin_msg["message_id"]
        self.assertEqual((await db.get_transaction(tx_id))["status"], "awaiting_delivery")

        # ۱) زدن دکمه بازگشت وجه → پیام تاییدیه «آیا مطمئن هستید؟»
        mark = self.mark()
        await self.feed_callback(RefundPurchaseCallback(tx_id=tx_id).pack(), ADMIN_ID)
        edits = self.calls_since(mark, "EditMessageText")
        self.assertTrue(edits)
        confirm_payload = edits[-1]["payload"]
        self.assertIn("آیا از «عدم ارسال و بازگشت وجه به کیف پول»", confirm_payload["text"])
        confirm_kb = confirm_payload.get("reply_markup") or {}
        confirm_cbs = [b.get("callback_data") for row in confirm_kb.get("inline_keyboard", []) for b in row]
        self.assertIn(RefundDecisionCallback(action="confirm", tx_id=tx_id).pack(), confirm_cbs)
        self.assertIn(RefundDecisionCallback(action="reason", tx_id=tx_id).pack(), confirm_cbs)
        self.assertIn(RefundDecisionCallback(action="cancel", tx_id=tx_id).pack(), confirm_cbs)
        # هنوز هیچ تغییری در سفارش/کیف پول رخ نداده
        self.assertEqual((await db.get_transaction(tx_id))["status"], "awaiting_delivery")

        # ۲) انصراف → بازگشت به پیام اولیه با ۳ دکمه
        mark = self.mark()
        await self.feed_callback(
            RefundDecisionCallback(action="cancel", tx_id=tx_id).pack(), ADMIN_ID
        )
        edits = self.calls_since(mark, "EditMessageText")
        self.assertTrue(edits)
        restored = edits[-1]["payload"]
        self.assertIn("خرید جدید ثبت شد", restored["text"])
        restored_cbs = [b.get("callback_data") for row in restored["reply_markup"]["inline_keyboard"] for b in row]
        self.assertEqual(len(restored_cbs), 3)
        self.assertEqual((await db.get_transaction(tx_id))["status"], "awaiting_delivery")

        # ۳) بازگشت وجه با ذکر دلیل: ابتدا دکمه دلیل → دریافت دلیل متنی
        mark = self.mark()
        await self.feed_callback(
            RefundDecisionCallback(action="reason", tx_id=tx_id).pack(), ADMIN_ID
        )
        prompt_edit = self.calls_since(mark, "EditMessageText")[-1]["payload"]
        self.assertIn("دلیل بازگشت وجه", prompt_edit["text"])
        self.assertEqual(await self.state_of(ADMIN_ID), "AdminRefundStates:waiting_reason")

        mark = self.mark()
        await self.feed_message("خطای فنی در ساخت کانفیگ", ADMIN_ID)
        self.assertIsNone(await self.state_of(ADMIN_ID))

        # مالی: سفارش لغو، هولد آزاد، موجودی دست‌نخورده و قابل‌استفاده کامل
        tx = await db.get_transaction(tx_id)
        self.assertEqual(tx["status"], "cancelled")
        self.assertEqual(tx["payment_state"], "refunded")
        self.assertEqual(tx["refund_amount"], 50000)
        self.assertEqual(tx["refund_reason"], "خطای فنی در ساخت کانفیگ")
        self.assertTrue(tx["refunded_by"])
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 100000)
        summary = await db.get_wallet_summary(uid)
        self.assertEqual(summary["held"], 0)
        self.assertEqual(summary["available"], 100000)
        self.assertEqual(self.panel_users(), {})
        self.assertIsNone((await db.get_service_by_transaction(tx_id)))

        # دفتر کیف پول: ثبت refund مرتبط با سفارش
        ledger, _ = await db.list_wallet_ledger(uid, limit=100)
        refunds = [r for r in ledger if r["type"] == "refund" and r["transaction_id"] == tx_id]
        self.assertEqual(len(refunds), 1)
        self.assertEqual(refunds[0]["amount"], 50000)
        self.assertEqual(refunds[0]["hold_amount"], -50000)
        self.assertTrue(refunds[0]["description"])

        # تاریخچه سفارش: رویداد refunded
        history = await db.list_order_history(tx_id)
        refund_events = [h for h in history if h["event"] == "refunded"]
        self.assertEqual(len(refund_events), 1)
        self.assertEqual(refund_events[0]["actor_type"], "admin")
        self.assertIn("action=refunded_hold", refund_events[0]["detail"])
        self.assertIn("خطای فنی در ساخت کانفیگ", refund_events[0]["detail"])

        # پیام ادمین (همان پیام اصلی) با متن نهایی و بدون دکمه ویرایش شده
        # (هندلر کالبک با bot اصلی دیسپچر یعنی tg_bot اجرا شده است)
        admin_edits = [
            m["payload"] for m in self.calls_since(mark, "EditMessageText")
            if int(m["payload"].get("chat_id") or 0) == ADMIN_ID
            and int(m["payload"].get("message_id") or 0) == original_id
        ]
        self.assertTrue(admin_edits)
        final_edit = admin_edits[-1]
        self.assertIn("بازگشت وجه", final_edit["text"])
        self.assertIn(str(tx_id), final_edit["text"])
        self.assertIn("خطای فنی در ساخت کانفیگ", final_edit["text"])
        self.assertNotIn("reply_markup", final_edit)
        # هیچ کانفیگی ساخته یا ارسال نشده
        self.assertEqual(self.rbot.photos, [])

        # پیام کاربر: مبلغ، موجودی جدید، دلیل و دکمه خرید مجدد
        customer_calls = [
            m["payload"] for m in self.calls_since(mark, "SendMessage")
            if int(m["payload"].get("chat_id") or 0) == uid
        ]
        refund_msgs = [m for m in customer_calls if "بازگردانده شد" in (m.get("text") or "")]
        self.assertEqual(len(refund_msgs), 1)
        msg = refund_msgs[0]
        self.assertIn(config.format_toman(50000), msg["text"])
        self.assertIn(config.format_toman(100000), msg["text"])
        self.assertIn("خطای فنی در ساخت کانفیگ", msg["text"])
        self.assertIn(str(tx_id), msg["text"])
        buttons = kb_buttons(msg.get("reply_markup"))
        self.assertEqual(len(buttons), 1)
        self.assertEqual(buttons[0][1], await menu_service.get_template("btn_refund_buy_again"))

        # زدن دوباره دکمه تایید (double-tap) → خطای واضح و بدون بازپرداخت دوباره
        mark = self.mark()
        await self.feed_callback(
            RefundDecisionCallback(action="confirm", tx_id=tx_id).pack(), ADMIN_ID
        )
        answers = self.calls_since(mark, "AnswerCallbackQuery")
        self.assertTrue(any(a["payload"].get("show_alert") for a in answers), answers)
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 100000)
        self.assertEqual(
            len([r for r in (await db.list_wallet_ledger(uid, limit=100))[0]
                 if r["type"] == "refund" and r["transaction_id"] == tx_id]), 1)

    async def test_refund_confirm_direct_click_edits_current_message_and_no_duplicate(self):
        uid = 6102
        await self.make_user(uid, 80000)
        tx_id = await services.buy_plan(self.rbot, uid, "aa_plan")
        # مستقیم دکمه تایید در پیام تاییدیه
        mark = self.mark()
        await self.feed_callback(
            RefundDecisionCallback(action="confirm", tx_id=tx_id).pack(), ADMIN_ID
        )
        edits = self.calls_since(mark, "EditMessageText")
        self.assertTrue(edits)
        final = edits[-1]["payload"]
        self.assertIn("بازگشت وجه", final["text"])
        self.assertNotIn("reply_markup", final)
        tx = await db.get_transaction(tx_id)
        self.assertEqual(tx["status"], "cancelled")
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 80000)
        self.assertEqual((await db.get_wallet_summary(uid))["held"], 0)
        # کاربر پیام گرفت
        customer_calls = [
            m["payload"] for m in self.calls_since(mark, "SendMessage")
            if int(m["payload"].get("chat_id") or 0) == uid
        ]
        self.assertTrue(any("بازگردانده شد" in (m.get("text") or "") for m in customer_calls))

    async def test_refund_receipt_paid_order_credits_real_balance_once_and_frees_discount(self):
        uid = 6103
        await self.make_user(uid, 100000)
        await db.create_discount_code("AAREF10", "AAREF10", 10, 1, 1, None, None, True)
        now = int(time.time())
        r = await db.reserve_discount_redemption("AAREF10", uid, "aa_plan", 50000, now)
        self.assertTrue(r["ok"], r)
        tx_id = await services.buy_plan(
            self.rbot, uid, "aa_plan", discount={"redemption_id": r["redemption_id"]}
        )
        final_amount = 50000 - (50000 * 10 // 100)
        tx = await db.get_transaction(tx_id)
        self.assertEqual(tx["amount"], final_amount)
        self.assertEqual(tx["payment_state"], "held")
        self.assertEqual((await db.get_wallet_summary(uid))["held"], final_amount)
        red = await db.get_discount_redemption(r["redemption_id"])
        self.assertEqual(red["status"], "used")

        result = await services.refund_order_to_wallet(
            self.rbot, tx_id, admin_username="adminA", reason="درخواست کاربر"
        )
        self.assertEqual(result["action"], "refunded_hold")
        self.assertEqual(result["credited"], 0)
        self.assertEqual(result["released_amount"], final_amount)
        self.assertEqual(result["refunded_amount"], final_amount)
        tx_after = await db.get_transaction(tx_id)
        self.assertEqual(tx_after["status"], "cancelled")
        self.assertEqual(tx_after["refund_amount"], final_amount)
        self.assertEqual(tx_after["refund_reason"], "درخواست کاربر")
        self.assertEqual(tx_after["refunded_by"], "adminA")
        # مبلغ نهایی پرداخت‌شده (با تخفیف) در دفتر کیف پول به‌عنوان refund ثبت شده
        ledger, _ = await db.list_wallet_ledger(uid, limit=100)
        refund_rows = [row for row in ledger if row["type"] == "refund" and row["transaction_id"] == tx_id]
        self.assertEqual(len(refund_rows), 1)
        self.assertEqual(refund_rows[0]["amount"], final_amount)
        self.assertEqual(refund_rows[0]["hold_amount"], -final_amount)
        self.assertEqual((await db.get_wallet_summary(uid))["held"], 0)
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 100000)
        # کد تخفیف آزاد شده و دوباره قابل استفاده است
        red = await db.get_discount_redemption(r["redemption_id"])
        self.assertEqual(red["status"], "released")
        r2 = await db.reserve_discount_redemption("AAREF10", uid, "aa_plan", 50000, now)
        self.assertTrue(r2["ok"], r2)

    async def test_refund_legacy_charged_credits_wallet_and_edits_stored_admin_messages(self):
        uid = 6104
        await self.make_user(uid, 5000)
        tx_id = await db.create_transaction(
            uid, 60000, "purchase", "awaiting_delivery", plan_key="aa_plan",
            payment_state="legacy_charged",
        )
        # اعلان اولیه ادمین با شناسه پیام (برای بررسی ویرایش پس از بازگشت وجه)
        await services.handle_new_purchase(self.rbot, tx_id)
        original = (await self.admin_messages())[-1]
        self.assertIn(str(tx_id), original["text"])
        self.assertEqual(len(kb_buttons(original["reply_markup"])), 3)

        result = await services.refund_order_to_wallet(
            self.rbot, tx_id, admin_username="adminB", reason="پرداخت تکراری"
        )
        self.assertEqual(result["action"], "refunded")
        self.assertEqual(result["credited"], 60000)
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 65000)
        ledger, _ = await db.list_wallet_ledger(uid, limit=100)
        refund_rows = [row for row in ledger if row["type"] == "refund" and row["transaction_id"] == tx_id]
        self.assertEqual(len(refund_rows), 1)
        self.assertEqual(refund_rows[0]["amount"], 60000)
        # پیام ادمین ذخیره‌شده ویرایش شد و دکمه‌ها حذف شدند
        edits = [e for e in self.rbot.edits if e["chat_id"] == ADMIN_ID and e["message_id"] == original["message_id"]]
        self.assertEqual(len(edits), 1)
        self.assertIn("بازگشت وجه", edits[0]["text"])
        self.assertIn("adminB", edits[0]["text"])
        self.assertIsNone(edits[0]["reply_markup"])
        # کاربر پیام با موجودی جدید گرفت
        msg = [m for m in await self.customer_messages(uid) if "بازگردانده شد" in m["text"]][-1]
        self.assertIn(config.format_toman(60000), msg["text"])
        self.assertIn(config.format_toman(65000), msg["text"])

        # بازگشت دوباره ممکن نیست
        with self.assertRaises(services.RefundError) as ctx:
            await services.refund_order_to_wallet(self.rbot, tx_id)
        self.assertEqual(ctx.exception.code, "already_refunded")
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 65000)

    async def test_refund_delivered_and_in_progress_orders_are_refused(self):
        uid = 6105
        await self.make_user(uid, 20000)
        delivered_id = await db.create_transaction(
            uid, 50000, "purchase", "provisioned", plan_key="aa_plan",
            payment_state="legacy_charged",
        )
        with self.assertRaises(services.RefundError) as ctx:
            await services.refund_order_to_wallet(self.rbot, delivered_id)
        self.assertEqual(ctx.exception.code, "already_delivered")
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 20000)
        self.assertEqual((await db.get_transaction(delivered_id))["status"], "provisioned")

        in_progress_id = await db.create_transaction(
            uid, 50000, "purchase", "approved", plan_key="aa_plan",
            payment_state="legacy_charged",
        )
        with self.assertRaises(services.RefundError) as ctx2:
            await services.refund_order_to_wallet(self.rbot, in_progress_id)
        self.assertEqual(ctx2.exception.code, "in_progress")
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 20000)
        self.assertEqual((await db.get_transaction(in_progress_id))["status"], "approved")

    async def test_refund_concurrent_two_admins_credits_exactly_once(self):
        uid = 6106
        await self.make_user(uid, 10000)
        tx_id = await db.create_transaction(
            uid, 40000, "purchase", "awaiting_delivery", plan_key="aa_plan",
            payment_state="legacy_charged",
        )
        results = await asyncio.gather(
            services.refund_order_to_wallet(None, tx_id, admin_username="admin1"),
            services.refund_order_to_wallet(None, tx_id, admin_username="admin2"),
            return_exceptions=True,
        )
        successes = [r for r in results if isinstance(r, dict) and r.get("ok")]
        errors = [r for r in results if isinstance(r, services.RefundError)]
        self.assertEqual(len(successes), 1, results)
        self.assertEqual(len(errors), 1, results)
        self.assertEqual(errors[0].code, "already_refunded")
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 50000)
        ledger, _ = await db.list_wallet_ledger(uid, limit=100)
        self.assertEqual(
            len([r for r in ledger if r["type"] == "refund" and r["transaction_id"] == tx_id]), 1
        )
        history = await db.list_order_history(tx_id)
        self.assertEqual(len([h for h in history if h["event"] == "refunded"]), 1)

    async def test_refund_disables_created_panel_user_but_not_extended_shared_service(self):
        uid = 6107
        await self.make_user(uid, 0)
        # سفارش ۱: کاربر پنل اختصاصی همین سفارش ساخته شده اما تحویل ناموفق بوده
        tx1 = await db.create_transaction(
            uid, 50000, "purchase", "awaiting_delivery", plan_key="aa_plan",
            payment_state="legacy_charged",
        )
        username1 = self.panel_username(uid, tx1)
        self.assertTrue(await db.claim_panel_username_candidate(username1, uid, tx1, kind="paid"))
        client = await provisioning.get_client()
        await client.create_user(username1, data_limit=1024, expire=0, note="test")
        await db.get_or_create_service_record(tx1, uid, username1)
        await db.update_service_record(
            tx1, status="failed", applied=1, panel_username=username1, action="create",
            last_error="delivery failed",
        )
        res1 = await services.refund_order_to_wallet(self.rbot, tx1, admin_username="adminC")
        self.assertEqual(res1["panel_cleanup"], "disabled")
        self.assertEqual(self.state.users[username1]["status"], "disabled")
        history1 = await db.list_order_history(tx1)
        self.assertTrue(any(h["event"] == "panel_cleanup" and "disabled" in (h["detail"] or "")
                            for h in history1))

        # سفارش ۲: فقط سرویس قبلی کاربر (extend) تمدید شده بود → نباید غیرفعال شود
        shared = username1  # همان کاربر پنل، ولی فرض می‌کنیم سرویس اشتراکی قدیمی است
        self.state.users[shared]["status"] = "active"
        tx2 = await db.create_transaction(
            uid, 50000, "purchase", "awaiting_delivery", plan_key="aa_plan",
            payment_state="legacy_charged",
        )
        await db.get_or_create_service_record(tx2, uid, shared)
        await db.update_service_record(
            tx2, status="failed", applied=1, panel_username=shared, action="extend",
            last_error="delivery failed",
        )
        # Refunding an applied extension without reversing it would grant unpaid traffic.
        with self.assertRaises(services.RefundError) as rejected:
            await services.refund_order_to_wallet(self.rbot, tx2, admin_username="adminC")
        self.assertEqual(rejected.exception.code, "reconciliation_required")
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 50000)
        self.assertIsNone((await db.get_transaction(tx2))["refunded_at"])
        self.assertEqual(self.state.users[shared]["status"], "active")
        history2 = await db.list_order_history(tx2)
        self.assertFalse(any(h["event"] == "panel_cleanup" for h in history2))


class AdminSecurityAndToggleTests(AutoRefundBase):
    async def test_admin_toggle_in_bot_persists_and_non_admin_cannot_toggle(self):
        self.assertFalse((await auto_approval.get_settings())["enabled"])
        # /admin → دکمه با وضعیت خاموش
        mark = self.mark()
        await self.feed_message("/admin", ADMIN_ID)
        sends = self.calls_since(mark, "SendMessage")
        self.assertTrue(sends)
        kb = sends[-1]["payload"]["reply_markup"]
        flat = [(b["callback_data"], b["text"]) for row in kb["inline_keyboard"] for b in row]
        toggle_labels = [text for cb, text in flat if cb == "admin_toggle_auto_approve"]
        self.assertEqual(len(toggle_labels), 1)
        self.assertIn("🔴", toggle_labels[0])

        # کاربر غیرادمین نمی‌تواند تغییر دهد
        await self.feed_callback("admin_toggle_auto_approve", 5555)
        self.assertFalse((await auto_approval.get_settings())["enabled"])

        # ادمین: یک ضربه روشن → ذخیره در DB + برچسب 🟢
        mark = self.mark()
        await self.feed_callback("admin_toggle_auto_approve", ADMIN_ID)
        self.assertTrue((await auto_approval.get_settings())["enabled"])
        edits = self.calls_since(mark, "EditMessageText")
        self.assertTrue(edits)
        text = edits[-1]["payload"]["text"]
        self.assertIn("🟢 روشن", text)
        kb2 = edits[-1]["payload"]["reply_markup"]
        labels2 = [b["text"] for row in kb2["inline_keyboard"] for b in row
                   if b["callback_data"] == "admin_toggle_auto_approve"]
        self.assertIn("🟢", labels2[0])

        # ضربه دوم خاموش → 🔴
        mark = self.mark()
        await self.feed_callback("admin_toggle_auto_approve", ADMIN_ID)
        self.assertFalse((await auto_approval.get_settings())["enabled"])
        edits2 = self.calls_since(mark, "EditMessageText")
        self.assertIn("🔴 خاموش", edits2[-1]["payload"]["text"])
        kb3 = edits2[-1]["payload"]["reply_markup"]
        labels3 = [b["text"] for row in kb3["inline_keyboard"] for b in row
                   if b["callback_data"] == "admin_toggle_auto_approve"]
        self.assertIn("🔴", labels3[0])

    async def test_non_admin_cannot_trigger_approve_retry_refund_callbacks(self):
        uid = 6108
        await self.make_user(uid, 100000)
        tx_id = await services.buy_plan(self.rbot, uid, "aa_plan")
        fail_id = await db.create_transaction(
            uid, 50000, "purchase", "failed", plan_key="aa_plan", payment_state="released"
        )
        # سفارش دوم کاربر (هولد قبلی موجود است) برای تلاش مجدد
        await self.feed_callback(ApprovePurchaseCallback(tx_id=tx_id).pack(), 5555)
        self.assertEqual((await db.get_transaction(tx_id))["status"], "awaiting_delivery")
        self.assertEqual(self.panel_users(), {})

        await self.feed_callback(RefundPurchaseCallback(tx_id=tx_id).pack(), 5555)
        await self.feed_callback(
            RefundDecisionCallback(action="confirm", tx_id=tx_id).pack(), 5555
        )
        self.assertEqual((await db.get_transaction(tx_id))["status"], "awaiting_delivery")
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 100000)
        self.assertEqual((await db.get_wallet_summary(uid))["held"], 50000)

        await self.feed_callback(RetryProvisioningCallback(tx_id=fail_id).pack(), 5555)
        self.assertEqual((await db.get_transaction(fail_id))["status"], "failed")
        self.assertEqual(self.panel_users(), {})


# ============================================================================
#                        پنل وب و API
# ============================================================================

class AutoRefundPanelApiTests(AutoRefundBase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.setup_admin()

    async def test_settings_api_validation_persistence_and_auth(self):
        res = await self.req("GET", "/settings")
        self.assertEqual(res.status, 200)
        data = await res.json()
        self.assertEqual(data["auto_approve"]["enabled"], False)
        self.assertEqual(data["auto_approve"]["scope"], "wallet")
        self.assertEqual(data["auto_approve"]["max_amount"], 0)
        self.assertEqual(data["auto_approve"]["daily_limit_per_user"], 0)
        self.assertEqual({o["key"] for o in data["auto_approve_scopes"]},
                         {"wallet", "wallet_receipt", "all"})

        # بدون CSRF رد می‌شود
        res = await self.req("PUT", "/settings", {"auto_approve": {"enabled": True}}, csrf=None)
        self.assertEqual(res.status, 403)
        self.assertFalse((await auto_approval.get_settings())["enabled"])

        # ورودی‌های نامعتبر
        for payload, field in [
            ({"enabled": "maybe"}, "auto_approve.enabled"),
            ({"scope": "everything"}, "auto_approve.scope"),
            ({"max_amount": -1}, "auto_approve.max_amount"),
            ({"max_amount": 10 ** 13}, "auto_approve.max_amount"),
            ({"daily_limit_per_user": 1001}, "auto_approve.daily_limit_per_user"),
            ({"daily_limit_per_user": "abc"}, "auto_approve.daily_limit_per_user"),
        ]:
            res = await self.req("PUT", "/settings", {"auto_approve": payload})
            self.assertEqual(res.status, 400, (payload, await res.text()))
            body = await res.json()
            self.assertIn(field, body.get("fields", {}), body)
        self.assertEqual((await auto_approval.get_settings())["scope"], "wallet")

        # مقدار معتبر ذخیره و در GET برگردانده می‌شود
        res = await self.req("PUT", "/settings", {"auto_approve": {
            "enabled": True, "scope": "wallet_receipt",
            "max_amount": 120000, "daily_limit_per_user": 3,
        }})
        self.assertEqual(res.status, 200, await res.text())
        body = await res.json()
        self.assertEqual(body["auto_approve"]["enabled"], True)
        self.assertEqual(body["auto_approve"]["scope"], "wallet_receipt")
        self.assertEqual(body["auto_approve"]["max_amount"], 120000)
        self.assertEqual(body["auto_approve"]["daily_limit_per_user"], 3)
        settings = await auto_approval.get_settings()
        self.assertTrue(settings["enabled"])
        self.assertEqual(settings["scope"], "wallet_receipt")
        status_text = await auto_approval.status_text()
        self.assertIn("🟢 روشن", status_text)
        self.assertIn("120", status_text)

        # خروج → دسترسی بدون نشست مسدود
        await self.req("POST", "/auth/logout", {})
        res = await self.req("GET", "/settings")
        self.assertEqual(res.status, 401)
        res = await self.req("PUT", "/settings", {"auto_approve": {"enabled": False}})
        self.assertEqual(res.status, 401)

    async def test_orders_api_exposes_auto_history_and_web_refund_pending_order(self):
        await self.auto_settings(enabled=True, scope="wallet")
        uid = 6201
        await self.make_user(uid, 150000)
        auto_tx = await services.buy_plan(self.rbot, uid, "aa_plan")
        self.assertEqual((await db.get_transaction(auto_tx))["status"], "provisioned")

        res = await self.req("GET", "/transactions?type=purchase")
        self.assertEqual(res.status, 200, await res.text())
        rows = (await res.json())["transactions"]
        row = next(r for r in rows if r["id"] == auto_tx)
        self.assertTrue(row["auto_approved"])
        self.assertEqual(row["approval_mode"], "auto")
        self.assertTrue(any(h["event"] == "auto_approved" and h["actor_type"] == "auto"
                            for h in row["history"]))

        # سفارش دستی (خاموش کردن تایید خودکار) و بازگشت وجه از پنل وب با دلیل
        await self.auto_settings(enabled=False)
        manual_tx = await services.buy_plan(self.rbot, uid, "aa_plan")
        self.assertEqual((await db.get_transaction(manual_tx))["status"], "awaiting_delivery")
        balance_before = (await db.get_user(uid))["wallet_balance"]
        res = await self.req("POST", f"/orders/{manual_tx}/refund", {"reason": "لغو از پنل وب"})
        self.assertEqual(res.status, 200, await res.text())
        body = await res.json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["result"]["action"], "refunded_hold")
        self.assertEqual(body["result"]["refunded_amount"], 50000)
        self.assertEqual(body["transaction"]["status"], "cancelled")
        self.assertEqual(body["transaction"]["refund_reason"], "لغو از پنل وب")
        self.assertEqual(body["transaction"]["refunded_by"], ADMIN_USER)
        self.assertEqual((await db.get_user(uid))["wallet_balance"], balance_before)
        self.assertEqual((await db.get_wallet_summary(uid))["held"], 0)
        self.assertEqual(self.panel_users()[self.panel_username(uid, auto_tx)]["status"], "active")
        # کاربر از طریق FakeBot اپلیکیشن پیام گرفت
        refund_msgs = [m for m in self.fake_bot.sent
                       if m["chat_id"] == uid and "بازگردانده شد" in m["text"]]
        self.assertTrue(refund_msgs)
        self.assertIn("لغو از پنل وب", refund_msgs[-1]["text"])
        tx_row = await db.get_transaction(manual_tx)
        self.assertEqual(tx_row["status"], "cancelled")
        # بازگشت دوباره → 409
        res = await self.req("POST", f"/orders/{manual_tx}/refund", {})
        self.assertEqual(res.status, 409, await res.text())

        # سفارش تحویل‌شده قابل بازگشت نیست → 409
        res = await self.req("POST", f"/orders/{auto_tx}/refund", {})
        self.assertEqual(res.status, 409, await res.text())
        self.assertEqual((await db.get_transaction(auto_tx))["status"], "provisioned")

        # سفارش ناموجود → 404
        res = await self.req("POST", "/orders/999999/refund", {})
        self.assertEqual(res.status, 404, await res.text())

        # بدون CSRF → 403
        res = await self.req("POST", f"/orders/{manual_tx}/refund", {}, csrf=None)
        self.assertEqual(res.status, 403)
        # بدون نشست → 401
        self.client.session.cookie_jar.clear()
        res = await self.req("POST", f"/orders/{manual_tx}/refund", {}, csrf=None)
        self.assertEqual(res.status, 401)


if __name__ == "__main__":
    unittest.main()

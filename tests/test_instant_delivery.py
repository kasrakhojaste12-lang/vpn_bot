# -*- coding: utf-8 -*-
"""تست‌های ارسال فوری کانفیگ برای خرید از کیف پول (Instant wallet delivery)."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import time
import unittest
from types import SimpleNamespace
from urllib.parse import urlencode

import config
import database as db
import instant_delivery
import menu_service
import pasarguard
import provisioning
import services
import auto_approval
import webapp
from callback_data import (
    ApprovePurchaseCallback,
    MyServiceRenewCallback,
    RefundPurchaseCallback,
    RetryProvisioningCallback,
)
from tests.mock_pasarguard import MockPasarguardServer

try:
    from .test_new_features import FeatureBotTestBase, ADMIN_ID
    from .test_admin_panel import BasePanelTest, ADMIN_USER
except ImportError:
    from test_new_features import FeatureBotTestBase, ADMIN_ID
    from test_admin_panel import BasePanelTest, ADMIN_USER


class RecordingBot:
    """ربات جعلی با شناسه پیام واقعی (برای تست اعلان‌ها/ویرایش‌ها)."""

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


class InstantBase(FeatureBotTestBase):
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
        config.PANEL_RETRY_BASE_SECONDS = 60
        config.PANEL_RETRY_INTERVAL_SECONDS = 0
        pasarguard.reset_token_cache()
        self.rbot = RecordingBot()
        await db.create_plan("instant_plan", "پلن فوری ۱۲ گیگ", 50000, "volume", 12, None, 15)
        await db.create_plan("instant_rich", "پلن گران ۳۰ گیگ", 80000, "volume", 30, None, 30)

    async def asyncTearDown(self):
        pasarguard.reset_token_cache()
        await self.mock.stop()
        await super().asyncTearDown()

    async def make_user(self, uid: int, balance: int = 0, username: str | None = None):
        await db.get_or_create_user(uid, username or f"u{uid}", f"User{uid}")
        if balance:
            await db.update_balance(uid, balance)

    def panel_username(self, uid: int, tx_id: int) -> str:
        return provisioning.build_panel_username(uid, tx_id)

    async def admin_messages(self) -> list[dict]:
        return [m for m in self.rbot.sent if m["chat_id"] == ADMIN_ID]

    async def customer_messages(self, uid: int) -> list[dict]:
        return [m for m in self.rbot.sent if m["chat_id"] == uid]

    async def ledger(self, uid: int) -> list[dict]:
        rows, _ = await db.list_wallet_ledger(uid, limit=100)
        return rows

    def user_create_requests(self) -> list[dict]:
        return [
            r for r in self.state.requests
            if r["method"] == "POST" and r["path"] == "/api/user"
        ]


class InstantDeliveryServiceTests(InstantBase):
    async def test_default_on_instantly_provisions_charges_once_and_sends_info_without_buttons(self):
        # پیش‌فرض روی دیتابیس تازه: روشن و بدون سقف
        settings = await instant_delivery.get_settings()
        self.assertTrue(settings["enabled"])
        self.assertEqual(settings["max_amount"], 0)

        uid = 7001
        await self.make_user(uid, 100000)
        tx_id = await services.buy_plan(self.rbot, uid, "instant_plan")

        tx = await db.get_transaction(tx_id)
        self.assertEqual(tx["status"], "provisioned")
        self.assertEqual(tx["approval_mode"], "instant")
        self.assertEqual(tx["approved_by"], "instant_wallet")
        self.assertEqual(tx["payment_state"], "charged")
        self.assertEqual(tx["amount"], 50000)
        self.assertEqual(int(tx["auto_approved_at"] or 0), 0)
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 50000)
        summary = await db.get_wallet_summary(uid)
        self.assertEqual(summary["held"], 0)
        self.assertEqual(summary["available"], 50000)

        # کاربر پنل ساخته شد و یک بار درخواست ساخت ارسال شد
        username = self.panel_username(uid, tx_id)
        self.assertEqual(set(self.state.users.keys()), {username})
        self.assertEqual(self.state.users[username]["data_limit"], 12 * provisioning.GB)
        self.assertEqual(len(self.user_create_requests()), 1)
        photos = [p for p in self.rbot.photos if p["chat_id"] == uid]
        self.assertEqual(len(photos), 1)
        self.assertIn("/sub/", photos[0]["caption"])
        # پیام «در حال آماده‌سازی» استاندارد به کاربر
        pending_text = await menu_service.text("provisioning_pending_text")
        cust = await self.customer_messages(uid)
        self.assertEqual([m["text"] for m in cust], [pending_text])

        # فقط یک بار کسر از کیف پول
        ledger = await self.ledger(uid)
        charges = [r for r in ledger if r["type"] == "purchase_charge"]
        self.assertEqual(len(charges), 1)
        self.assertEqual(charges[0]["amount"], -50000)

        # اعلان اطلاعاتی ادمین: بدون دکمه + شامل کاربر/پلن/مبلغ/سفارش/موجودی/نتیجه موفق
        admins = await self.admin_messages()
        self.assertEqual(len(admins), 1, admins)
        msg = admins[0]
        self.assertIsNone(msg["reply_markup"])
        self.assertEqual(kb_buttons(msg["reply_markup"]), [])
        self.assertIn(str(uid), msg["text"])
        self.assertIn(f"@{self.state.users and 'u' + str(uid)}", msg["text"])
        self.assertIn("پلن فوری ۱۲ گیگ", msg["text"])
        self.assertIn(config.format_toman(50000), msg["text"])
        self.assertIn(str(tx_id), msg["text"])
        self.assertIn(config.format_toman(50000), msg["text"])  # موجودی باقی‌مانده
        self.assertIn("نتیجه: موفق", msg["text"])

        # نشانه instant/wallet در تاریخچه سفارش
        history = await db.list_order_history(tx_id)
        events = {h["event"]: h for h in history}
        self.assertIn("instant_approved", events)
        self.assertNotIn("auto_approved", events)
        self.assertEqual(events["instant_approved"]["detail"], "instant_wallet")
        self.assertEqual(events["instant_approved"]["actor_type"], "system")
        self.assertIn("provisioned", events)

        # حالت تایید خودکار نباید سفارش تحویل‌شده فوری را دوباره پردازش کند
        await auto_approval.save_settings({"enabled": True, "scope": "wallet"})
        outcome = await auto_approval.try_auto_approve(self.rbot, tx_id)
        self.assertFalse(outcome.get("handled"))
        self.assertEqual(outcome.get("reason"), "already_processed")
        self.assertEqual(len(self.state.users), 1)
        self.assertEqual(len([r for r in await self.ledger(uid) if r["type"] == "purchase_charge"]), 1)
        self.assertEqual(len(await self.admin_messages()), 1)
        self.assertEqual(self.state.users[username]["data_limit"], 12 * provisioning.GB)

    async def test_insufficient_balance_keeps_old_behavior_and_creates_no_order(self):
        uid = 7011
        await self.make_user(uid, 10000)
        before_requests = len(self.state.requests)
        with self.assertRaises(services.InsufficientBalance) as ctx:
            await services.buy_plan(self.rbot, uid, "instant_plan")
        self.assertEqual(ctx.exception.balance, 10000)
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 10000)
        purchases = [t for t in await db.get_user_transactions(uid, limit=20) if t["type"] == "purchase"]
        self.assertEqual(purchases, [])
        self.assertEqual(len(self.state.requests), before_requests)
        self.assertEqual(self.state.users, {})
        self.assertEqual(await self.admin_messages(), [])
        self.assertEqual(self.rbot.photos, [])
        self.assertEqual((await db.get_wallet_summary(uid))["held"], 0)

    async def test_panel_failure_releases_balance_admin_retry_button_and_retry_charges_once(self):
        uid = 7021
        await self.make_user(uid, 100000)
        self.state.outage = True

        tx_id = await services.buy_plan(self.rbot, uid, "instant_plan")
        tx = await db.get_transaction(tx_id)
        self.assertEqual(tx["status"], "failed")
        self.assertEqual(tx["approval_mode"], "instant")
        self.assertEqual(tx["payment_state"], "released")
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 100000)
        summary = await db.get_wallet_summary(uid)
        self.assertEqual(summary["held"], 0)
        self.assertEqual(summary["available"], 100000)
        self.assertEqual(self.state.users, {})
        self.assertEqual(self.rbot.photos, [])

        pending_text = await menu_service.text("provisioning_pending_text")
        cust = await self.customer_messages(uid)
        self.assertEqual([m["text"] for m in cust], [pending_text])

        # اعلان خطای ادمین با دکمه تلاش مجدد + اطلاعات کامل
        admins = await self.admin_messages()
        self.assertEqual(len(admins), 1, admins)
        fail_msg = admins[0]
        self.assertIn("ناموفق", fail_msg["text"])
        self.assertIn(str(uid), fail_msg["text"])
        self.assertIn("پلن فوری ۱۲ گیگ", fail_msg["text"])
        self.assertIn(config.format_toman(50000), fail_msg["text"])
        self.assertIn(str(tx_id), fail_msg["text"])
        self.assertIn(config.format_toman(100000), fail_msg["text"])  # موجودی بدون کسر
        self.assertIn("نتیجه: ناموفق", fail_msg["text"])
        callbacks = [cb for cb, _ in kb_buttons(fail_msg["reply_markup"])]
        self.assertIn(RetryProvisioningCallback(tx_id=tx_id).pack(), callbacks)
        self.assertIn(RefundPurchaseCallback(tx_id=tx_id).pack(), callbacks)

        history = [h["event"] for h in await db.list_order_history(tx_id)]
        self.assertIn("instant_approved", history)
        self.assertIn("provisioning_failed", history)
        self.assertNotIn("purchase_charge", [r["type"] for r in await self.ledger(uid)])

        # بازیابی پنل و تلاش مجدد خودکار → موفق و کسر دقیقاً یک بار
        self.state.outage = False
        out = await provisioning.auto_retry_failed(self.rbot, now=int(time.time()) + 10000)
        self.assertEqual(out["attempted"], 1)
        self.assertEqual(out["succeeded"], 1)
        tx_after = await db.get_transaction(tx_id)
        self.assertEqual(tx_after["status"], "provisioned")
        self.assertEqual(tx_after["approval_mode"], "instant")
        self.assertEqual(tx_after["payment_state"], "charged")
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 50000)
        self.assertEqual((await db.get_wallet_summary(uid))["held"], 0)
        username = self.panel_username(uid, tx_id)
        self.assertIn(username, self.state.users)
        self.assertEqual(len(self.rbot.photos), 1)
        charges = [r for r in await self.ledger(uid) if r["type"] == "purchase_charge"]
        self.assertEqual(len(charges), 1)
        self.assertEqual(charges[0]["amount"], -50000)

        # اعلان موفقیت اطلاعاتی بدون دکمه پس از تلاش مجدد
        success_msgs = [m for m in await self.admin_messages() if "نتیجه: موفق" in m["text"]]
        self.assertEqual(len(success_msgs), 1)
        self.assertIsNone(success_msgs[0]["reply_markup"])
        self.assertIn(config.format_toman(50000), success_msgs[0]["text"])

        # تلاش مجدد/نهایی‌سازی دوباره هرگز دوباره کسر نمی‌کند
        finalized = await db.finalize_order_payment(
            tx_id, expected_status="provisioned", new_status="provisioned"
        )
        self.assertTrue(finalized["ok"])
        self.assertEqual(finalized["charged"], 0)
        with self.assertRaises(provisioning.ProvisioningError):
            await provisioning.retry_purchase(self.rbot, tx_id)
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 50000)
        self.assertEqual(
            len([r for r in await self.ledger(uid) if r["type"] == "purchase_charge"]), 1
        )

    async def test_double_purchase_idempotency_and_concurrent_balance_never_overdraws(self):
        # دو فراخوانی همزمان با یک کلید idempotency و موجودی کافی برای چند خرید → فقط یک سفارش/سرویس
        uid = 7031
        await self.make_user(uid, 120000)
        results = await asyncio.gather(
            services.buy_plan(self.rbot, uid, "instant_plan", idempotency_key="same-intent-1"),
            services.buy_plan(self.rbot, uid, "instant_plan", idempotency_key="same-intent-1"),
        )
        self.assertEqual(results[0], results[1])
        purchases = [t for t in await db.get_user_transactions(uid, limit=20) if t["type"] == "purchase"]
        self.assertEqual(len(purchases), 1)
        self.assertEqual(purchases[0]["status"], "provisioned")
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 70000)
        self.assertEqual(len(self.state.users), 1)
        self.assertEqual(len(self.user_create_requests()), 1)
        self.assertEqual(
            len([r for r in await self.ledger(uid) if r["type"] == "purchase_charge"]), 1
        )
        self.assertEqual(len(await self.admin_messages()), 1)

        # دو خرید همزمان با کلیدهای متفاوت اما موجودی فقط برای یکی → فقط یکی موفق، موجودی منفی نمی‌شود
        uid2 = 7032
        await self.make_user(uid2, 70000)
        results2 = await asyncio.gather(
            *[
                services.buy_plan(self.rbot, uid2, "instant_plan", idempotency_key=f"intent-{i}")
                for i in range(4)
            ],
            return_exceptions=True,
        )
        successes = [r for r in results2 if isinstance(r, int)]
        failures = [r for r in results2 if isinstance(r, services.InsufficientBalance)]
        self.assertEqual(len(successes), 1, results2)
        self.assertEqual(len(failures), 3, results2)
        self.assertEqual((await db.get_user(uid2))["wallet_balance"], 20000)
        self.assertGreaterEqual((await db.get_user(uid2))["wallet_balance"], 0)
        purchases2 = [t for t in await db.get_user_transactions(uid2, limit=20) if t["type"] == "purchase"]
        self.assertEqual(len(purchases2), 1)
        self.assertEqual(purchases2[0]["status"], "provisioned")
        self.assertEqual(len(self.state.users), 2)
        self.assertEqual(
            len([r for r in await self.ledger(uid2) if r["type"] == "purchase_charge"]), 1
        )

    async def test_discount_code_final_price_usage_count_and_idempotent_retry(self):
        await db.create_discount_code("INST10", "INST10", 10, 1, 1, None, None, True)
        uid = 7041
        await self.make_user(uid, 100000)
        now = int(time.time())
        r = await db.reserve_discount_redemption("INST10", uid, "instant_plan", 50000, now)
        self.assertTrue(r["ok"], r)
        discount = {"redemption_id": r["redemption_id"]}
        result = await services.buy_plan_detailed(
            self.rbot, uid, "instant_plan", discount=discount, idempotency_key="disc-intent",
        )
        self.assertFalse(result["duplicate"])
        tx_id = result["tx_id"]
        tx = await db.get_transaction(tx_id)
        self.assertEqual(tx["status"], "provisioned")
        self.assertEqual(tx["approval_mode"], "instant")
        self.assertEqual(tx["amount"], 45000)
        self.assertEqual(tx["original_amount"], 50000)
        self.assertEqual(tx["discount_code"], "INST10")
        self.assertEqual(tx["discount_amount"], 5000)
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 55000)
        self.assertEqual((await db.get_wallet_summary(uid))["held"], 0)
        red = await db.get_discount_redemption(r["redemption_id"])
        self.assertEqual(red["status"], "used")
        self.assertEqual(red["transaction_id"], tx_id)
        self.assertEqual(red["final_amount"], 45000)
        code = await db.get_discount_code_by_norm("INST10")
        reds = await db.list_discount_redemptions(code["id"])
        self.assertEqual(len(reds), 1)
        self.assertEqual(reds[0]["status"], "used")
        admins = await self.admin_messages()
        self.assertEqual(len(admins), 1)
        self.assertIn("INST10", admins[0]["text"])
        self.assertIn("10٪", admins[0]["text"])
        self.assertIn(config.format_toman(45000), admins[0]["text"])
        self.assertIn(config.format_toman(55000), admins[0]["text"])
        self.assertIsNone(admins[0]["reply_markup"])

        # تکرار همان درخواست (double-tap) با همان کلید → همان سفارش، بدون مصرف دوباره یا کسر دوباره
        again = await services.buy_plan_detailed(
            self.rbot, uid, "instant_plan", discount=discount, idempotency_key="disc-intent",
        )
        self.assertTrue(again["duplicate"])
        self.assertEqual(again["tx_id"], tx_id)
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 55000)
        self.assertEqual(len(self.state.users), 1)
        self.assertEqual(len(await self.admin_messages()), 1)
        self.assertEqual(
            len([r for r in await self.ledger(uid) if r["type"] == "purchase_charge"]), 1
        )
        reds = await db.list_discount_redemptions(code["id"])
        self.assertEqual(len(reds), 1)
        self.assertEqual(reds[0]["status"], "used")

    async def test_switch_off_and_max_amount_fall_back_to_old_approval_flow(self):
        # خاموش کردن سوییچ → مسیر قبلی: سفارش در انتظار تایید + هولد + اعلان ۳ دکمه‌ای
        await instant_delivery.save_settings({"enabled": False})
        uid = 7051
        await self.make_user(uid, 120000)
        tx_id = await services.buy_plan(self.rbot, uid, "instant_plan")
        tx = await db.get_transaction(tx_id)
        self.assertEqual(tx["status"], "awaiting_delivery")
        self.assertIsNone(tx["approval_mode"])
        self.assertEqual(tx["payment_state"], "held")
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 120000)
        summary = await db.get_wallet_summary(uid)
        self.assertEqual(summary["held"], 50000)
        self.assertEqual(summary["available"], 70000)
        self.assertEqual(self.state.users, {})
        self.assertEqual(self.rbot.photos, [])
        admins = await self.admin_messages()
        self.assertEqual(len(admins), 1)
        self.assertIn("خرید جدید ثبت شد", admins[0]["text"])
        callbacks = [cb for cb, _ in kb_buttons(admins[0]["reply_markup"])]
        self.assertEqual(len(callbacks), 3)
        self.assertIn(ApprovePurchaseCallback(tx_id=tx_id).pack(), callbacks)
        self.assertIn(RefundPurchaseCallback(tx_id=tx_id).pack(), callbacks)

        # روشن + سقف مبلغ: بالاتر از سقف → مسیر قبلی؛ زیر سقف → فوری
        await instant_delivery.save_settings({"enabled": True, "max_amount": 60000})
        uid2 = 7052
        await self.make_user(uid2, 300000)
        rich_tx = await services.buy_plan_detailed(self.rbot, uid2, "instant_rich")
        self.assertFalse(rich_tx["duplicate"])
        tx_rich = await db.get_transaction(rich_tx["tx_id"])
        self.assertEqual(tx_rich["status"], "awaiting_delivery")
        self.assertIsNone(tx_rich["approval_mode"])
        self.assertEqual((await db.get_user(uid2))["wallet_balance"], 300000)
        self.assertEqual((await db.get_wallet_summary(uid2))["held"], 80000)
        self.assertEqual(self.state.users, {})
        rich_admin = [m for m in await self.admin_messages() if str(rich_tx["tx_id"]) in m["text"]]
        self.assertEqual(len(rich_admin), 1)
        self.assertEqual(len(kb_buttons(rich_admin[0]["reply_markup"])), 3)

        cheap_tx = await services.buy_plan(self.rbot, uid2, "instant_plan")
        tx_cheap = await db.get_transaction(cheap_tx)
        self.assertEqual(tx_cheap["status"], "provisioned")
        self.assertEqual(tx_cheap["approval_mode"], "instant")
        self.assertEqual((await db.get_user(uid2))["wallet_balance"], 250000)
        self.assertEqual(len(self.state.users), 1)
        self.assertIn(self.panel_username(uid2, cheap_tx), self.state.users)
        # سفارش گران همچنان در انتظار تایید دستی است
        self.assertEqual((await db.get_transaction(rich_tx["tx_id"]))["status"], "awaiting_delivery")

    async def test_auto_approve_feature_coexists_without_processing_instant_orders_twice(self):
        # هر دو روشن: خرید کیف پول فوری انجام می‌شود و نشانه auto نمی‌گیرد
        await auto_approval.save_settings({
            "enabled": True, "scope": "wallet", "max_amount": 0, "daily_limit_per_user": 0,
        })
        uid = 7061
        await self.make_user(uid, 120000)
        instant_tx = await services.buy_plan(self.rbot, uid, "instant_plan")
        tx = await db.get_transaction(instant_tx)
        self.assertEqual(tx["status"], "provisioned")
        self.assertEqual(tx["approval_mode"], "instant")
        events = [h["event"] for h in await db.list_order_history(instant_tx)]
        self.assertIn("instant_approved", events)
        self.assertNotIn("auto_approved", events)
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 70000)
        self.assertEqual(len(self.state.users), 1)
        self.assertEqual(len(await self.admin_messages()), 1)
        self.assertIsNone((await self.admin_messages())[0]["reply_markup"])

        # خاموش کردن ارسال فوری + روشن بودن auto → رفتار قبلی auto برمی‌گردد
        await instant_delivery.save_settings({"enabled": False})
        uid2 = 7062
        await self.make_user(uid2, 100000)
        auto_tx = await services.buy_plan(self.rbot, uid2, "instant_plan")
        tx_auto = await db.get_transaction(auto_tx)
        self.assertEqual(tx_auto["status"], "provisioned")
        self.assertEqual(tx_auto["approval_mode"], "auto")
        self.assertEqual((await db.get_user(uid2))["wallet_balance"], 50000)
        events_auto = [h["event"] for h in await db.list_order_history(auto_tx)]
        self.assertIn("auto_approved", events_auto)
        self.assertNotIn("instant_approved", events_auto)
        auto_admins = [m for m in await self.admin_messages() if str(auto_tx) in m["text"]]
        self.assertEqual(len(auto_admins), 1)
        self.assertIn("خودکار", auto_admins[0]["text"])

        # سفارش فیشی حتی با روشن بودن ارسال فوری و دامنه wallet_receipt در مسیر auto می‌ماند
        await instant_delivery.save_settings({"enabled": True})
        await auto_approval.save_settings({
            "enabled": True, "scope": "wallet_receipt", "max_amount": 0, "daily_limit_per_user": 0,
        })
        uid3 = 7063
        await self.make_user(uid3, 0)
        receipt_tx = await db.create_transaction(
            uid3, 50000, "purchase", "awaiting_delivery", plan_key="instant_plan",
            receipt_photo_id="receipt_file_auto", payment_state="legacy_charged",
        )
        outcome = await services.handle_new_purchase(self.rbot, receipt_tx)
        self.assertTrue(outcome.get("handled"))
        self.assertTrue(outcome.get("auto"))
        tx_receipt = await db.get_transaction(receipt_tx)
        self.assertEqual(tx_receipt["status"], "provisioned")
        self.assertEqual(tx_receipt["approval_mode"], "auto")
        self.assertEqual(tx_receipt["payment_method"], "receipt")
        self.assertEqual((await db.get_user(uid3))["wallet_balance"], 0)
        self.assertEqual(len(self.state.users), 3)
        self.assertIn("auto_approved", [h["event"] for h in await db.list_order_history(receipt_tx)])
        self.assertNotIn("instant_approved", [h["event"] for h in await db.list_order_history(receipt_tx)])

    async def test_receipt_purchase_is_not_instant_and_keeps_manual_approval(self):
        uid = 7071
        await self.make_user(uid, 0)
        receipt_tx = await db.create_transaction(
            uid, 50000, "purchase", "awaiting_delivery", plan_key="instant_plan",
            receipt_photo_id="receipt_file_manual", payment_state="legacy_charged",
        )
        outcome = await services.handle_new_purchase(self.rbot, receipt_tx)
        self.assertFalse(outcome.get("handled"))
        tx = await db.get_transaction(receipt_tx)
        self.assertEqual(tx["status"], "awaiting_delivery")
        self.assertIsNone(tx["approval_mode"])
        self.assertEqual(tx["payment_method"], "receipt")
        self.assertEqual(self.state.users, {})
        self.assertEqual(self.rbot.photos, [])
        admins = await self.admin_messages()
        self.assertEqual(len(admins), 1)
        self.assertIn("خرید جدید ثبت شد", admins[0]["text"])
        callbacks = [cb for cb, _ in kb_buttons(admins[0]["reply_markup"])]
        self.assertEqual(len(callbacks), 3)
        self.assertIn(ApprovePurchaseCallback(tx_id=receipt_tx).pack(), callbacks)

    async def test_renewal_and_add_volume_are_instant_and_charge_once_each(self):
        uid = 7081
        await self.make_user(uid, 200000)
        tx1 = await services.buy_plan(self.rbot, uid, "instant_plan")
        rec1 = await db.get_service_by_transaction(tx1)
        username = rec1["panel_username"]
        self.assertEqual(self.state.users[username]["data_limit"], 12 * provisioning.GB)
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 150000)

        # تمدید از کیف پول → فوری، همان کاربر پنل تمدید می‌شود
        tx2 = await services.renew_plan(self.rbot, uid, tx1)
        tx2_row = await db.get_transaction(tx2)
        self.assertEqual(tx2_row["status"], "provisioned")
        self.assertEqual(tx2_row["approval_mode"], "instant")
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 100000)
        self.assertEqual(set(self.state.users.keys()), {username})
        self.assertEqual(self.state.users[username]["data_limit"], 24 * provisioning.GB)
        rec2 = await db.get_service_by_transaction(tx2)
        self.assertEqual(rec2["action"], "extend")
        self.assertEqual(rec2["panel_username"], username)
        self.assertIn("instant_approved", [h["event"] for h in await db.list_order_history(tx2)])

        # افزایش حجم (خرید پلن دیگر روی سرویس فعال) → فوری و همان کاربر پنل
        tx3 = await services.buy_plan(self.rbot, uid, "instant_rich")
        tx3_row = await db.get_transaction(tx3)
        self.assertEqual(tx3_row["status"], "provisioned")
        self.assertEqual(tx3_row["approval_mode"], "instant")
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 20000)
        self.assertEqual(set(self.state.users.keys()), {username})
        self.assertEqual(self.state.users[username]["data_limit"], 54 * provisioning.GB)
        rec3 = await db.get_service_by_transaction(tx3)
        self.assertEqual(rec3["action"], "extend")
        charges = [r for r in await self.ledger(uid) if r["type"] == "purchase_charge"]
        self.assertEqual(len(charges), 3)
        self.assertEqual(sorted(r["amount"] for r in charges), [-80000, -50000, -50000])
        # اعلان‌های موفق اطلاعاتی بدون دکمه برای هر سه سفارش
        admins = await self.admin_messages()
        success_admins = [m for m in admins if "نتیجه: موفق" in m["text"]]
        self.assertEqual(len(success_admins), 3)
        self.assertTrue(all(m["reply_markup"] is None for m in success_admins))


class InstantBotFlowTests(InstantBase):
    def sends_to(self, mark: int, chat_id: int) -> list[dict]:
        out = []
        for m in self.calls_since(mark, "SendMessage"):
            p = m["payload"]
            if int(p.get("chat_id") or 0) == int(chat_id):
                out.append(p)
        return out

    def photos_to(self, mark: int, chat_id: int) -> list[dict]:
        out = []
        for m in self.calls_since(mark, "SendPhoto"):
            p = m["payload"]
            if int(p.get("chat_id") or 0) == int(chat_id):
                out.append(p)
        return out

    async def test_bot_double_tap_confirm_creates_one_service_and_one_charge(self):
        uid = 7201
        await self.make_user(uid, 160000)  # موجودی برای چند خرید کافی است
        await self.feed_callback("plan:instant_plan", uid, first_name="Ali")
        # اسکرین تأیید برای همین پیام ساخته شد؛ دو بار همزمان روی تایید بزن
        mark = self.mark()
        confirm = self.confirmation_button()
        await asyncio.gather(
            self.feed_callback(confirm, uid, first_name="Ali"),
            self.feed_callback(confirm, uid, first_name="Ali"),
        )

        purchases = [t for t in await db.get_user_transactions(uid, limit=20) if t["type"] == "purchase"]
        self.assertEqual(len(purchases), 1, purchases)
        tx = purchases[0]
        self.assertEqual(tx["status"], "provisioned")
        self.assertEqual(tx["approval_mode"], "instant")
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 110000)
        self.assertEqual((await db.get_wallet_summary(uid))["held"], 0)
        self.assertEqual(set(self.state.users.keys()), {self.panel_username(uid, tx["id"])})
        self.assertEqual(len(self.user_create_requests()), 1)
        ledger = await self.ledger(uid)
        self.assertEqual(
            len([r for r in ledger if r["type"] == "purchase_charge"]), 1
        )
        self.assertEqual(len(self.photos_to(mark, uid)), 1)
        admin_sends = self.sends_to(mark, ADMIN_ID)
        self.assertEqual(len(admin_sends), 1, admin_sends)
        self.assertNotIn("reply_markup", admin_sends[0])
        # پیام تأیید خرید به متن موفقیت فوری ویرایش شده است (نه متن قدیمی «بررسی پشتیبانی»)
        edits = [m["payload"] for m in self.calls_since(mark, "EditMessageText")]
        instant_success = await menu_service.text("purchase_instant_success_text", tx_id=tx["id"])
        self.assertTrue(any(e.get("text") == instant_success for e in edits), edits)
        self.assertFalse(any("بررسی توسط پشتیبانی" in (e.get("text") or "") for e in edits))

        # ضربه بعدی روی همان دکمه قدیمی → سفارش/سرویس دوم ساخته نمی‌شود
        mark2 = self.mark()
        await self.feed_callback(confirm, uid, first_name="Ali")
        purchases2 = [t for t in await db.get_user_transactions(uid, limit=20) if t["type"] == "purchase"]
        self.assertEqual(len(purchases2), 1)
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 110000)
        self.assertEqual(len(self.state.users), 1)
        self.assertEqual(len(self.user_create_requests()), 1)
        self.assertEqual(len(self.photos_to(mark2, uid)), 0)
        self.assertEqual(len(self.sends_to(mark2, ADMIN_ID)), 0)

    async def test_bot_insufficient_balance_shows_shortage_topup_and_creates_no_order(self):
        uid = 7202
        await self.make_user(uid, 10000)
        await self.feed_callback("plan:instant_plan", uid, first_name="Ali")
        before_panel = len(self.state.requests)
        mark = self.mark()
        await self.feed_callback(self.confirmation_button(), uid, first_name="Ali")
        purchases = [t for t in await db.get_user_transactions(uid, limit=20) if t["type"] == "purchase"]
        self.assertEqual(purchases, [])
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 10000)
        self.assertEqual((await db.get_wallet_summary(uid))["held"], 0)
        self.assertEqual(len(self.state.requests), before_panel)
        self.assertEqual(self.state.users, {})
        self.assertEqual(len(self.sends_to(mark, ADMIN_ID)), 0)
        edits = [m["payload"] for m in self.calls_since(mark, "EditMessageText")]
        self.assertTrue(edits)
        expected = await menu_service.text(
            "purchase_shortage_text",
            plan_title="پلن فوری ۱۲ گیگ",
            price=config.format_toman(50000),
            balance=config.format_toman(10000),
            shortage=config.format_toman(40000),
        )
        self.assertEqual(edits[-1]["text"], expected)
        self.assertIn(config.format_toman(40000), edits[-1]["text"])
        markup = edits[-1].get("reply_markup") or {}
        rows = markup.get("inline_keyboard") or []
        self.assertEqual([r[0]["text"] for r in rows], ["💳 شارژ کیف پول", "🏷 کد تخفیف", "🔙 انصراف"])
        self.assertRegex(rows[0][0]["callback_data"], r"^topup_buy:\d+$")
        self.assertEqual(rows[1][0]["callback_data"], "disc_apply:instant_plan")
        self.assertTrue(rows[2][0]["callback_data"].startswith("cancel_buy:"))
        pending = await db.get_pending_purchase(uid)
        self.assertIsNotNone(pending)
        self.assertEqual(pending["plan_key"], "instant_plan")
        self.assertEqual(pending["shortage_amount"], 40000)
        self.assertIsNone(pending["discount_code"])

    async def test_bot_renewal_double_tap_extends_once_and_charges_once(self):
        uid = 7203
        await self.make_user(uid, 200000)
        await self.feed_callback("plan:instant_plan", uid, first_name="Ali")
        await self.feed_callback(self.confirmation_button(), uid, first_name="Ali")
        purchases = [t for t in await db.get_user_transactions(uid, limit=20) if t["type"] == "purchase"]
        self.assertEqual(len(purchases), 1)
        tx1 = purchases[0]["id"]
        username = self.panel_username(uid, tx1)
        self.assertEqual(self.state.users[username]["data_limit"], 12 * provisioning.GB)
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 150000)

        mark = self.mark()
        await self.feed_callback(MyServiceRenewCallback(tx_id=tx1).pack(), uid, first_name="Ali")
        self.assertEqual(len(await db.get_user_transactions(uid)), 1)
        self.assertIn(config.format_toman(50000), self.last_method("EditMessageText")["payload"]["text"])
        renew_data = self.confirmation_button()
        await asyncio.gather(
            self.feed_callback(renew_data, uid, first_name="Ali"),
            self.feed_callback(renew_data, uid, first_name="Ali"),
        )
        purchases_after = [t for t in await db.get_user_transactions(uid, limit=20) if t["type"] == "purchase"]
        self.assertEqual(len(purchases_after), 2, purchases_after)
        tx2 = next(t for t in purchases_after if t["id"] != tx1)
        self.assertEqual(tx2["status"], "provisioned")
        self.assertEqual(tx2["approval_mode"], "instant")
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 100000)
        self.assertEqual(set(self.state.users.keys()), {username})
        self.assertEqual(self.state.users[username]["data_limit"], 24 * provisioning.GB)
        charges = [r for r in await self.ledger(uid) if r["type"] == "purchase_charge"]
        self.assertEqual(len(charges), 2)
        success_admin = [p for p in self.sends_to(mark, ADMIN_ID) if "نتیجه: موفق" in p.get("text", "")]
        self.assertEqual(len(success_admin), 1)
        self.assertNotIn("reply_markup", success_admin[0])


class InstantAdminApiTests(InstantBase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.setup_admin()

    async def test_settings_api_defaults_validation_persistence_and_auth(self):
        res = await self.req("GET", "/settings")
        self.assertEqual(res.status, 200, await res.text())
        data = await res.json()
        instant = data["instant_delivery"]
        self.assertTrue(instant["enabled"])
        self.assertEqual(instant["max_amount"], 0)
        self.assertTrue(instant.get("default_enabled", True))

        # بدون CSRF
        res = await self.req("PUT", "/settings", {"instant_delivery": {"enabled": False}}, csrf=None)
        self.assertEqual(res.status, 403)
        self.assertTrue((await instant_delivery.get_settings())["enabled"])

        # ورودی‌های نامعتبر
        for payload, field in [
            ("bad", "instant_delivery"),
            ({"enabled": "maybe"}, "instant_delivery.enabled"),
            ({"max_amount": -1}, "instant_delivery.max_amount"),
            ({"max_amount": 10 ** 13}, "instant_delivery.max_amount"),
            ({"max_amount": "abc"}, "instant_delivery.max_amount"),
            ({"max_amount": 1.5}, "instant_delivery.max_amount"),
            ({"max_amount": True}, "instant_delivery.max_amount"),
        ]:
            res = await self.req("PUT", "/settings", {"instant_delivery": payload})
            self.assertEqual(res.status, 400, (payload, await res.text()))
            body = await res.json()
            self.assertIn(field, body.get("fields", {}), body)
        self.assertTrue((await instant_delivery.get_settings())["enabled"])

        # ذخیره معتبر (خالی = بدون محدودیت)
        res = await self.req("PUT", "/settings", {"instant_delivery": {
            "enabled": False, "max_amount": "",
        }})
        self.assertEqual(res.status, 200, await res.text())
        body = await res.json()
        self.assertFalse(body["instant_delivery"]["enabled"])
        self.assertEqual(body["instant_delivery"]["max_amount"], 0)
        saved = await instant_delivery.get_settings()
        self.assertFalse(saved["enabled"])
        self.assertEqual(saved["max_amount"], 0)

        # سقف عددی
        res = await self.req("PUT", "/settings", {"instant_delivery": {
            "enabled": True, "max_amount": 75000,
        }})
        self.assertEqual(res.status, 200, await res.text())
        self.assertEqual((await instant_delivery.get_settings())["max_amount"], 75000)
        res = await self.req("GET", "/settings")
        data = await res.json()
        self.assertTrue(data["instant_delivery"]["enabled"])
        self.assertEqual(data["instant_delivery"]["max_amount"], 75000)

        # خروج → دسترسی بدون نشست مسدود
        await self.req("POST", "/auth/logout", {})
        res = await self.req("GET", "/settings")
        self.assertEqual(res.status, 401)
        res = await self.req("PUT", "/settings", {"instant_delivery": {"enabled": False}})
        self.assertEqual(res.status, 401)

    async def test_new_texts_are_seeded_listed_and_editable(self):
        keys = [
            "admin_instant_delivery_success_text",
            "admin_instant_delivery_failed_text",
            "purchase_instant_success_text",
            "purchase_instant_pending_text",
            "renew_instant_success_text",
            "renew_instant_pending_text",
        ]
        res = await self.req("GET", "/texts")
        self.assertEqual(res.status, 200, await res.text())
        texts = {t["key"]: t["value"] for t in (await res.json())["texts"]}
        for key in keys:
            self.assertIn(key, texts, key)
            self.assertTrue(texts[key].strip(), key)
        self.assertIn("{wallet_balance}", texts["admin_instant_delivery_success_text"])
        self.assertIn("{discount_line}", texts["admin_instant_delivery_success_text"])
        self.assertIn("{error}", texts["admin_instant_delivery_failed_text"])

        res = await self.req("PUT", "/texts/admin_instant_delivery_success_text",
                             {"value": "INSTANT OK #{tx_id} -> {wallet_balance}"})
        self.assertEqual(res.status, 200, await res.text())
        self.assertEqual(
            await menu_service.text(
                "admin_instant_delivery_success_text", tx_id="9", wallet_balance="100",
            ),
            "INSTANT OK #9 -> 100",
        )

    async def test_orders_api_instant_marker_and_web_refund_rules(self):
        uid = 7301
        await self.make_user(uid, 200000)
        tx_ok = await services.buy_plan(self.rbot, uid, "instant_plan")
        self.state.outage = True
        tx_fail = await services.buy_plan(self.rbot, uid, "instant_plan")
        self.state.outage = False
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 150000)

        res = await self.req("GET", "/transactions?type=purchase")
        self.assertEqual(res.status, 200, await res.text())
        rows = {r["id"]: r for r in (await res.json())["transactions"]}
        row_ok = rows[tx_ok]
        self.assertTrue(row_ok["instant_delivery"])
        self.assertFalse(row_ok["auto_approved"])
        self.assertEqual(row_ok["approval_mode"], "instant")
        self.assertTrue(any(
            h["event"] == "instant_approved" and h["actor_type"] == "system"
            and h["detail"] == "instant_wallet"
            for h in row_ok["history"]
        ))
        row_fail = rows[tx_fail]
        self.assertTrue(row_fail["instant_delivery"])
        self.assertEqual(row_fail["status"], "failed")

        # کاربر جزئیات هم نشانه instant/wallet را دارد
        res = await self.req("GET", f"/users/{uid}")
        self.assertEqual(res.status, 200, await res.text())
        user_txs = {t["id"]: t for t in (await res.json())["transactions"]}
        self.assertTrue(user_txs[tx_ok]["instant_delivery"])
        self.assertTrue(any(h["event"] == "instant_approved" for h in user_txs[tx_ok]["history"]))

        # سفارش تحویل‌شده فوری طبق قوانین موجود قابل بازگشت وجه نیست
        res = await self.req("POST", f"/orders/{tx_ok}/refund", {"reason": "تست"})
        self.assertEqual(res.status, 409, await res.text())
        self.assertEqual((await db.get_transaction(tx_ok))["status"], "provisioned")
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 150000)

        # سفارش ناموفق فوری (که هولدش قبلاً آزاد شده) از پنل وب قابل لغو است و دوباره پول اضافه نمی‌کند
        res = await self.req("POST", f"/orders/{tx_fail}/refund", {"reason": "لغو سفارش ناموفق"})
        self.assertEqual(res.status, 200, await res.text())
        body = await res.json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["result"]["action"], "cancelled")
        self.assertEqual(body["result"]["credited"], 0)
        self.assertEqual(body["transaction"]["status"], "cancelled")
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 150000)

    def _tg_headers(self, uid: int, username: str, token: str) -> dict:
        pairs = {
            "auth_date": str(int(time.time())),
            "query_id": "AAE-instant",
            "user": json.dumps({"id": uid, "first_name": "Mini", "username": username}),
        }
        check = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
        secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
        pairs["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
        return {"X-Telegram-Init-Data": urlencode(pairs)}

    async def test_miniapp_buy_idempotency_with_discount_and_renew(self):
        old_config_token = config.BOT_TOKEN
        old_webapp_token = webapp.BOT_TOKEN
        token = "123456:TEST_TOKEN_FOR_INSTANT_TESTS"
        config.BOT_TOKEN = token
        webapp.BOT_TOKEN = token
        try:
            uid = 7311
            await self.make_user(uid, 100000, username="miniinst")
            headers = self._tg_headers(uid, "miniinst", token)

            async def quote(body, auth):
                quoted = await self.client.post('/api/quote', json=body, headers=auth)
                self.assertEqual(quoted.status, 200, await quoted.text())
                return {**body, **await quoted.json()}

            buy_body = await quote({"plan_key": "instant_plan", "idempotency_key": "web-i-1"}, headers)
            res = await self.client.post(
                "/api/buy",
                json=buy_body,
                headers=headers,
            )
            self.assertEqual(res.status, 200, await res.text())
            first = await res.json()
            self.assertTrue(first["ok"])
            self.assertTrue(first["instant"])
            self.assertFalse(first["duplicate"])
            self.assertEqual(first["status"], "provisioned")
            self.assertEqual(first["amount"], 50000)
            self.assertEqual((await db.get_user(uid))["wallet_balance"], 50000)
            self.assertEqual(len(self.state.users), 1)
            self.assertEqual(len(
                [r for r in await self.ledger(uid) if r["type"] == "purchase_charge"]
            ), 1)

            # تکرار همان کلید (retry بعد از قطعی شبکه/double tap) → همان سفارش
            res = await self.client.post(
                "/api/buy",
                json=buy_body,
                headers=headers,
            )
            self.assertEqual(res.status, 200, await res.text())
            again = await res.json()
            self.assertTrue(again["duplicate"])
            self.assertEqual(again["tx_id"], first["tx_id"])
            self.assertEqual((await db.get_user(uid))["wallet_balance"], 50000)
            self.assertEqual(len(self.state.users), 1)

            # خرید با کد تخفیف + تکرار همان درخواست پس از مصرف کد → همان سفارش
            await db.create_discount_code("WEB10", "WEB10", 10, 1, 1, None, None, True)
            uid2 = 7312
            await self.make_user(uid2, 100000, username="miniinst2")
            headers2 = self._tg_headers(uid2, "miniinst2", token)
            body = {
                "plan_key": "instant_plan",
                "discount_code": "web10",
                "idempotency_key": "web-i-disc",
            }
            body = await quote(body, headers2)
            self.assertEqual(body["expected_amount"], 45000)
            res = await self.client.post("/api/buy", json=body, headers=headers2)
            self.assertEqual(res.status, 200, await res.text())
            disc = await res.json()
            self.assertTrue(disc["ok"])
            self.assertTrue(disc["instant"])
            self.assertFalse(disc["duplicate"])
            self.assertEqual(disc["amount"], 45000)
            self.assertEqual((await db.get_user(uid2))["wallet_balance"], 55000)
            res = await self.client.post("/api/buy", json=body, headers=headers2)
            self.assertEqual(res.status, 200, await res.text())
            disc_again = await res.json()
            self.assertTrue(disc_again["duplicate"])
            self.assertEqual(disc_again["tx_id"], disc["tx_id"])
            self.assertEqual(disc_again["amount"], 45000)
            self.assertEqual((await db.get_user(uid2))["wallet_balance"], 55000)
            self.assertEqual(len(self.state.users), 2)
            code = await db.get_discount_code_by_norm("WEB10")
            reds = await db.list_discount_redemptions(code["id"])
            self.assertEqual(len(reds), 1)
            self.assertEqual(reds[0]["status"], "used")

            # تمدید از Mini App: فوری + تکرار همان کلید → همان سفارش تمدید
            renew_body = await quote({"tx_id": first["tx_id"], "idempotency_key": "web-r-1"}, headers)
            res = await self.client.post("/api/renew", json=renew_body, headers=headers)
            self.assertEqual(res.status, 200, await res.text())
            renew = await res.json()
            self.assertTrue(renew["ok"])
            self.assertTrue(renew["instant"])
            self.assertFalse(renew["duplicate"])
            self.assertEqual((await db.get_user(uid))["wallet_balance"], 0)
            res = await self.client.post("/api/renew", json=renew_body, headers=headers)
            self.assertEqual(res.status, 200, await res.text())
            renew_again = await res.json()
            self.assertTrue(renew_again["duplicate"])
            self.assertEqual(renew_again["tx_id"], renew["tx_id"])
            self.assertEqual((await db.get_user(uid))["wallet_balance"], 0)
            self.assertEqual(
                len([r for r in await self.ledger(uid) if r["type"] == "purchase_charge"]), 2
            )
        finally:
            config.BOT_TOKEN = old_config_token
            webapp.BOT_TOKEN = old_webapp_token


if __name__ == "__main__":
    unittest.main()

# -*- coding: utf-8 -*-
"""تست‌های رفع باگ کیف پول: هولد/کسر پس از تحویل، تلاش مجدد idempotent، همزمانی و بازپرداخت."""
from __future__ import annotations

import asyncio
import time
import unittest
from types import SimpleNamespace

import config
import database as db
import instant_delivery
import pasarguard
import provisioning
import services
from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramForbiddenError
from aiogram.methods import SendMessage
from tests.mock_pasarguard import MockPasarguardServer

try:
    from .test_new_features import FeatureBotTestBase
except ImportError:
    from test_new_features import FeatureBotTestBase


class WalletPanelFlowBase(FeatureBotTestBase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        # تست‌های این ماژول جریان هولد/تایید دستی را با تنظیمات قبلی بررسی می‌کنند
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
        pasarguard.reset_token_cache()
        self.plan = await db.get_plan("vol_30")
        self.assertIsNotNone(self.plan)
        self.price = int(self.plan["price"])

    async def asyncTearDown(self):
        pasarguard.reset_token_cache()
        await self.mock.stop()
        await super().asyncTearDown()

    async def make_user(self, uid: int, balance: int):
        await db.get_or_create_user(uid, f"u{uid}", f"User{uid}")
        if balance:
            await db.update_balance(uid, balance)

    async def ledger_types(self, uid: int) -> list[str]:
        rows, _ = await db.list_wallet_ledger(uid, limit=100)
        return [r["type"] for r in rows]


class WalletHoldFlowTests(WalletPanelFlowBase):
    async def test_panel_failure_leaves_balance_unchanged_and_retry_charges_once(self):
        uid = 9101
        await self.make_user(uid, 100000)

        tx_id = await services.buy_plan(self.tg_bot, uid, "vol_30", username=f"u{uid}")
        # هنوز کسر نشده؛ فقط رزرو شده است
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 100000)
        summary = await db.get_wallet_summary(uid)
        self.assertEqual(summary["held"], self.price)
        self.assertEqual(summary["available"], 100000 - self.price)
        tx = await db.get_transaction(tx_id)
        self.assertEqual(tx["payment_state"], "held")

        # قطعی پنل → ساخت ناموفق → آزادسازی هولد؛ موجودی دست‌نخورده
        self.state.outage = True
        result = await provisioning.approve_purchase(self.tg_bot, tx_id)
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "failed")
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 100000)
        summary = await db.get_wallet_summary(uid)
        self.assertEqual(summary["held"], 0)
        self.assertEqual(summary["available"], 100000)
        tx = await db.get_transaction(tx_id)
        self.assertEqual(tx["status"], "failed")
        self.assertEqual(tx["payment_state"], "released")
        types = await self.ledger_types(uid)
        self.assertIn("purchase_hold", types)
        self.assertIn("purchase_release", types)
        self.assertNotIn("purchase_charge", types)
        # سفارش هولدشده جزو کاندیدهای بازپرداخت نیست (پولی کسر نشده)
        self.assertEqual(await db.find_refund_candidates(), [])

        # پنل برمی‌گردد → تلاش مجدد موفق → کسر دقیقاً یک بار
        self.state.outage = False
        self.assertTrue((await provisioning.retry_purchase(self.tg_bot, tx_id))["ok"])
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 100000 - self.price)
        summary = await db.get_wallet_summary(uid)
        self.assertEqual(summary["held"], 0)
        self.assertEqual(summary["available"], 100000 - self.price)
        tx = await db.get_transaction(tx_id)
        self.assertEqual(tx["status"], "provisioned")
        self.assertEqual(tx["payment_state"], "charged")
        rows, _ = await db.list_wallet_ledger(uid, limit=100)
        charges = [r for r in rows if r["type"] == "purchase_charge"]
        self.assertEqual(len(charges), 1)
        self.assertEqual(charges[0]["amount"], -self.price)

        # تلاش مجدد/نهایی‌سازی دوباره هرگز دوباره کسر نمی‌کند
        finalized = await db.finalize_order_payment(
            tx_id, expected_status="provisioned", new_status="provisioned"
        )
        self.assertTrue(finalized["ok"])
        self.assertEqual(finalized["charged"], 0)
        with self.assertRaises(provisioning.ProvisioningError):
            await provisioning.retry_purchase(self.tg_bot, tx_id)
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 100000 - self.price)

    async def test_auto_retry_after_failure_charges_once(self):
        uid = 9102
        await self.make_user(uid, 100000)
        tx_id = await services.buy_plan(self.tg_bot, uid, "vol_30")

        self.state.outage = True
        res = await provisioning.approve_purchase(self.tg_bot, tx_id)
        self.assertFalse(res["ok"])
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 100000)

        self.state.outage = False
        out = await provisioning.auto_retry_failed(self.tg_bot, now=int(time.time()) + 1000)
        self.assertEqual(out["attempted"], 1)
        self.assertEqual(out["succeeded"], 1)
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 100000 - self.price)

        # دور بعدی چیزی برای انجام ندارد و دوباره کسر نمی‌شود
        out2 = await provisioning.auto_retry_failed(self.tg_bot, now=int(time.time()) + 5000)
        self.assertEqual(out2["attempted"], 0)
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 100000 - self.price)
        rows, _ = await db.list_wallet_ledger(uid, limit=100)
        self.assertEqual(len([r for r in rows if r["type"] == "purchase_charge"]), 1)

    async def test_success_charges_exactly_once_manual_delivery(self):
        uid = 9103
        await self.make_user(uid, 100000)
        tx_id = await services.buy_plan(self.tg_bot, uid, "vol_30")
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 100000)

        # ارسال ناموفق: وضعیت برمی‌گردد و هولد/موجودی دست‌نخورده می‌ماند
        failing_bot = SimpleNamespace(
            send_message=self._raise_send_error,
        )
        with self.assertRaises(services.ServiceError):
            await services.deliver_config(failing_bot, tx_id, "vless://config")
        self.assertEqual((await db.get_transaction(tx_id))["status"], "awaiting_delivery")
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 100000)
        self.assertEqual((await db.get_wallet_summary(uid))["held"], self.price)

        # تحویل موفق دستی → کسر دقیقاً یک بار
        await services.deliver_config(self.tg_bot, tx_id, "vless://config")
        self.assertEqual((await db.get_transaction(tx_id))["status"], "delivered")
        self.assertEqual((await db.get_transaction(tx_id))["payment_state"], "charged")
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 100000 - self.price)
        self.assertEqual((await db.get_wallet_summary(uid))["held"], 0)
        with self.assertRaises(services.ServiceError):
            await services.deliver_config(self.tg_bot, tx_id, "vless://config")
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 100000 - self.price)
        rows, _ = await db.list_wallet_ledger(uid, limit=100)
        self.assertEqual(len([r for r in rows if r["type"] == "purchase_charge"]), 1)

    async def _raise_send_error(self, *args, **kwargs):
        raise TelegramForbiddenError(method=SendMessage(chat_id=args[0], text=args[1]), message="blocked")

    async def test_simultaneous_purchases_prevent_double_spend(self):
        uid = 9104
        await self.make_user(uid, 100000)
        results = await asyncio.gather(
            *[services.buy_plan(self.tg_bot, uid, "vol_30") for _ in range(4)],
            return_exceptions=True,
        )
        successes = [r for r in results if isinstance(r, int)]
        failures = [r for r in results if isinstance(r, services.InsufficientBalance)]
        self.assertEqual(len(successes), 1, results)
        self.assertEqual(len(failures), 3, results)
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 100000)
        summary = await db.get_wallet_summary(uid)
        self.assertEqual(summary["held"], self.price)
        self.assertEqual(summary["available"], 100000 - self.price)
        rows = await db.get_user_transactions(uid, limit=20)
        self.assertEqual(len([r for r in rows if r["type"] == "purchase"]), 1)

        # همزمانی شدیدتر در لایه دیتابیس: موجودی ۲۵۰٬۰۰۰ و هر خرید ۹۰٬۰۰۰ → فقط ۲ موفق
        uid2 = 9105
        await self.make_user(uid2, 250000)
        db_results = await asyncio.gather(*[
            db.create_purchase_order_with_hold(uid2, "vol_30", self.price)
            for _ in range(6)
        ])
        ok = [r for r in db_results if r.get("ok")]
        self.assertEqual(len(ok), 2, db_results)
        summary2 = await db.get_wallet_summary(uid2)
        self.assertEqual(summary2["balance"], 250000)
        self.assertEqual(summary2["held"], self.price * 2)
        self.assertEqual(summary2["available"], 250000 - self.price * 2)
        self.assertGreaterEqual(summary2["available"], 0)

    async def test_retry_blocked_by_insufficient_available_balance(self):
        uid = 9106
        await self.make_user(uid, 100000)
        tx_id = await services.buy_plan(self.tg_bot, uid, "vol_30")
        self.state.outage = True
        await provisioning.approve_purchase(self.tg_bot, tx_id)
        self.state.outage = False
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 100000)

        # ادمین بخشی از موجودی را کم می‌کند (در زمان آزاد بودن هولد)
        adj = await db.manual_adjust_wallet(uid, -30000, "تصحیح دستی")
        self.assertTrue(adj["ok"])
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 70000)
        panel_requests_before = len(self.state.requests)
        with self.assertRaises(provisioning.ProvisioningError):
            await provisioning.retry_purchase(self.tg_bot, tx_id)
        # هیچ درخواستی به پنل ارسال نشده و سفارش failed مانده است
        self.assertEqual(len(self.state.requests), panel_requests_before)
        self.assertEqual((await db.get_transaction(tx_id))["status"], "failed")
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 70000)
        self.assertEqual((await db.get_wallet_summary(uid))["held"], 0)

        # شارژ مجدد کاربر → تلاش مجدد موفق و کسر یک بار
        await db.credit_wallet(uid, 20000, "topup", description="شارژ")
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 90000)
        self.assertTrue((await provisioning.retry_purchase(self.tg_bot, tx_id))["ok"])
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 0)

    async def test_auto_retry_skips_without_panel_call_when_insufficient(self):
        uid = 9107
        await self.make_user(uid, 100000)
        tx_id = await services.buy_plan(self.tg_bot, uid, "vol_30")
        self.state.outage = True
        await provisioning.approve_purchase(self.tg_bot, tx_id)
        self.state.outage = False
        await db.manual_adjust_wallet(uid, -50000)
        panel_requests_before = len(self.state.requests)
        out = await provisioning.auto_retry_failed(self.tg_bot, now=int(time.time()) + 1000)
        self.assertEqual(out["attempted"], 0)
        self.assertEqual(len(self.state.requests), panel_requests_before)
        self.assertEqual((await db.get_transaction(tx_id))["status"], "failed")
        rec = await db.get_service_by_transaction(tx_id)
        self.assertIn("کافی نیست", rec.get("last_error") or "")
        self.assertIsNotNone(rec.get("next_retry_at"))

    async def test_approve_charge_and_manual_adjust_ledger_and_holds(self):
        uid = 9108
        await self.make_user(uid, 0)
        charge_id = await db.create_transaction(uid, 0, "charge", "pending")
        new_balance = await services.approve_charge(self.tg_bot, charge_id, 100000)
        self.assertEqual(new_balance, 100000)
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 100000)
        with self.assertRaises(services.ServiceError):
            await services.approve_charge(self.tg_bot, charge_id, 100000)
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 100000)
        self.assertEqual((await self.ledger_types(uid)).count("topup"), 1)

        # خرید → هولد ۹۰٬۰۰۰؛ موجودی قابل‌استفاده ۱۰٬۰۰۰
        await services.buy_plan(self.tg_bot, uid, "vol_30")
        blocked = await db.manual_adjust_wallet(uid, -20000)
        self.assertFalse(blocked["ok"])
        self.assertEqual(blocked["error"], "insufficient_available")
        self.assertEqual(blocked["available"], 10000)
        allowed = await db.manual_adjust_wallet(uid, -10000)
        self.assertTrue(allowed["ok"])
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 90000)
        self.assertEqual((await db.get_wallet_summary(uid))["available"], 0)
        # موجودی هرگز منفی نمی‌شود
        blocked2 = await db.manual_adjust_wallet(uid, -90001)
        self.assertFalse(blocked2["ok"])
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 90000)
        rows, _ = await db.list_wallet_ledger(uid, limit=100)
        types = [r["type"] for r in rows]
        self.assertIn("manual_deduct", types)
        self.assertIn("purchase_hold", types)

    async def test_refund_legacy_charged_idempotent_and_delivered_protected(self):
        uid = 9109
        await self.make_user(uid, 0)
        tx_id = await db.create_transaction(
            uid, 50000, "purchase", "awaiting_delivery", plan_key="vol_30",
            payment_state="legacy_charged",
        )
        delivered_id = await db.create_transaction(
            uid, 90000, "purchase", "delivered", plan_key="vol_30",
            payment_state="legacy_charged",
        )
        candidates = await db.find_refund_candidates()
        ids = {c["id"] for c in candidates}
        self.assertIn(tx_id, ids)
        self.assertNotIn(delivered_id, ids)

        res = await db.refund_purchase_order(tx_id, admin_username="admin", reason="تست")
        self.assertTrue(res["ok"])
        self.assertEqual(res["action"], "refunded")
        self.assertEqual(res["credited"], 50000)
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 50000)
        tx = await db.get_transaction(tx_id)
        self.assertEqual(tx["status"], "cancelled")
        self.assertEqual(tx["payment_state"], "refunded")
        self.assertEqual(tx["refund_amount"], 50000)
        self.assertIsNotNone(tx["refunded_at"])
        types = await self.ledger_types(uid)
        self.assertEqual(types.count("refund"), 1)

        # فراخوانی دوباره idempotent است و دوباره پول اضافه نمی‌کند
        res2 = await db.refund_purchase_order(tx_id)
        self.assertTrue(res2["ok"])
        self.assertTrue(res2["already"])
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 50000)
        self.assertNotIn(tx_id, {c["id"] for c in await db.find_refund_candidates()})

        # سفارش تحویل‌شده قابل بازپرداخت نیست
        res3 = await db.refund_purchase_order(delivered_id)
        self.assertFalse(res3["ok"])
        self.assertEqual(res3["error"], "already_delivered")
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 50000)

    async def test_refund_held_order_releases_hold_without_balance_change(self):
        uid = 9110
        await self.make_user(uid, 100000)
        tx_id = await services.buy_plan(self.tg_bot, uid, "vol_30")
        res = await db.refund_purchase_order(tx_id, reason="لغو توسط ادمین")
        self.assertTrue(res["ok"])
        self.assertEqual(res["action"], "refunded_hold")
        self.assertEqual(res["credited"], 0)
        self.assertEqual(res["released_amount"], self.price)
        self.assertEqual(res["refunded_amount"], self.price)
        ledger, _ = await db.list_wallet_ledger(uid)
        self.assertEqual((ledger[0]['type'], ledger[0]['hold_amount']), ('refund', -self.price))
        self.assertEqual(ledger[0]['balance_after'], 100000)
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 100000)
        summary = await db.get_wallet_summary(uid)
        self.assertEqual(summary["held"], 0)
        self.assertEqual(summary["available"], 100000)
        tx = await db.get_transaction(tx_id)
        self.assertEqual(tx["status"], "cancelled")
        self.assertEqual(tx["payment_state"], "refunded")
        self.assertEqual(tx["refund_amount"], self.price)
        # تلاش برای تایید سفارش لغوشده رد می‌شود و پولی کسر نمی‌شود
        with self.assertRaises(provisioning.ProvisioningError):
            await provisioning.approve_purchase(self.tg_bot, tx_id)
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 100000)

    async def test_refund_releases_discount_redemption(self):
        uid = 9111
        await self.make_user(uid, 100000)
        await db.create_discount_code("REF10", "REF10", 10, 1, 1, None, None, True)
        now = int(time.time())
        r = await db.reserve_discount_redemption("REF10", uid, "vol_30", self.price, now)
        self.assertTrue(r["ok"], r)
        tx_id = await services.buy_plan(
            self.tg_bot, uid, "vol_30", discount={"redemption_id": r["redemption_id"]}
        )
        expected = self.price - (self.price * 10 // 100)
        self.assertEqual((await db.get_wallet_summary(uid))["held"], expected)
        refunded = await db.refund_purchase_order(tx_id)
        self.assertTrue(refunded["ok"])
        self.assertEqual((await db.get_wallet_summary(uid))["held"], 0)
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 100000)
        red = await db.get_discount_redemption(r["redemption_id"])
        self.assertEqual(red["status"], "released")
        r2 = await db.reserve_discount_redemption("REF10", uid, "vol_30", self.price, now)
        self.assertTrue(r2["ok"], r2)
        await db.release_discount_redemption(r2["redemption_id"])


class WalletPanelApiTests(WalletPanelFlowBase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.setup_admin()

    async def test_wallet_ledger_and_refund_api_security_and_flow(self):
        uid = 9201
        await self.make_user(uid, 0)
        legacy_id = await db.create_transaction(
            uid, 40000, "purchase", "awaiting_delivery", plan_key="vol_30",
            payment_state="legacy_charged",
        )
        await db.credit_wallet(uid, 1000, "topup", description="تست شارژ")

        res = await self.req("GET", f"/wallet/ledger?user_id={uid}")
        self.assertEqual(res.status, 200, await res.text())
        data = await res.json()
        self.assertTrue(data["entries"])
        self.assertEqual(data["summary"]["balance"], 1000)
        self.assertEqual(data["summary"]["held"], 0)
        self.assertEqual(data["summary"]["available"], 1000)
        self.assertEqual(data["entries"][0]["type"], "topup")

        res = await self.req("GET", "/wallet/refund-candidates")
        self.assertEqual(res.status, 200)
        cand = await res.json()
        self.assertIn(legacy_id, [c["id"] for c in cand["candidates"]])
        # مبلغ متنی سفارش در API تراکنش‌ها موجود است
        res = await self.req("GET", "/transactions?type=purchase")
        self.assertEqual(res.status, 200)
        tx_row = next(t for t in (await res.json())["transactions"] if t["id"] == legacy_id)
        self.assertEqual(tx_row["payment_state"], "legacy_charged")

        # بدون CSRF رد می‌شود
        res = await self.req("POST", f"/orders/{legacy_id}/refund", {}, csrf=None)
        self.assertEqual(res.status, 403)
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 1000)

        # با CSRF و تایید ادمین بازپرداخت انجام می‌شود
        res = await self.req("POST", f"/orders/{legacy_id}/refund", {"reason": "تست پنل"})
        self.assertEqual(res.status, 200, await res.text())
        payload = await res.json()
        self.assertTrue(payload["ok"])
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 41000)
        tx = await db.get_transaction(legacy_id)
        self.assertEqual(tx["status"], "cancelled")
        self.assertEqual(tx["payment_state"], "refunded")
        res = await self.req("GET", "/wallet/refund-candidates")
        self.assertNotIn(legacy_id, [c["id"] for c in (await res.json())["candidates"]])

        # مسیرهای جدید بدون نشست مسدود هستند
        self.client.session.cookie_jar.clear()
        res = await self.client.get("/admin/api/wallet/ledger")
        self.assertEqual(res.status, 401)
        res = await self.client.get("/admin/api/wallet/refund-candidates")
        self.assertEqual(res.status, 401)
        res = await self.client.post(f"/admin/api/orders/{legacy_id}/refund", json={})
        self.assertEqual(res.status, 401)


if __name__ == "__main__":
    unittest.main()

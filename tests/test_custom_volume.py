# -*- coding: utf-8 -*-
"""تست‌های کامل گزینه «حجم دلخواه» (ربات، قیمت‌گذاری، تخفیف، کمبود موجودی، تمدید و پنل)."""
from __future__ import annotations

import asyncio
import json
import time
import unittest
from unittest.mock import patch

import aiosqlite

import custom_volume
import database as db
import discounts
import menu_service
import provisioning
import services
import instant_delivery
import webapp
from states import PurchaseStates
from callback_data import PlanCallback

try:
    from .test_instant_delivery import InstantBase
    from .test_admin_panel import BasePanelTest
    from .test_new_features import ADMIN_ID
except ImportError:
    from test_instant_delivery import InstantBase
    from test_admin_panel import BasePanelTest
    from test_new_features import ADMIN_ID


def kb_flat(payload: dict) -> list[dict]:
    markup = payload.get("reply_markup") or {}
    rows = markup.get("inline_keyboard") or []
    return [b for row in rows for b in row]


def kb_rows(payload: dict) -> list[list[dict]]:
    markup = payload.get("reply_markup") or {}
    return markup.get("inline_keyboard") or []


def find_cb(payload: dict, prefix: str) -> str:
    for b in kb_flat(payload):
        cb = b.get("callback_data") or ""
        if cb.startswith(prefix):
            return cb
    raise AssertionError(f"button {prefix!r} not found in {payload!r}")


class CustomVolumeBotTests(InstantBase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        # تست‌های این کلاس مسیر ارسال فوری پیش‌فرض را بررسی می‌کنند.

    async def make_user(self, uid: int, balance: int = 0):
        await db.get_or_create_user(uid, f"u{uid}", f"User{uid}")
        if balance:
            await db.update_balance(uid, balance)

    def last_edit_payload(self) -> dict:
        entry = self.last_method("EditMessageText")
        self.assertIsNotNone(entry)
        return entry["payload"]

    def last_send_to(self, uid: int) -> dict:
        for entry in reversed(self.session.methods):
            if entry["name"] == "SendMessage" and int(entry["payload"].get("chat_id") or 0) == int(uid):
                return entry["payload"]
        raise AssertionError(f"no SendMessage to {uid}")

    async def open_volume_prompt(self, uid: int, first_name: str = "Ali") -> dict:
        vol_cat = await db.get_menu_item_by_type_key("plan_list", "volume")
        self.assertIsNotNone(vol_cat)
        await self.feed_callback(f"dm:{vol_cat['id']}", uid, first_name=first_name)
        plan_list = self.last_edit_payload()
        custom_btn = next(b for b in kb_flat(plan_list) if b.get("text") == "📏 حجم دلخواه")
        await self.feed_callback(custom_btn["callback_data"], uid, first_name=first_name)
        return self.last_edit_payload()

    async def start_quote(self, uid: int, volume: str = "50", first_name: str = "Ali") -> dict:
        await self.open_volume_prompt(uid, first_name=first_name)
        await self.feed_message(volume, uid, first_name=first_name)
        return self.last_edit_payload()

    async def apply_discount(self, uid: int, payload: dict, code: str,
                             first_name: str = "Ali") -> dict:
        cb = find_cb(payload, "disc_apply:")
        await self.feed_callback(cb, uid, first_name=first_name)
        self.assertEqual(await self.state_of(uid), PurchaseStates.waiting_discount_code.state)
        await self.feed_message(code, uid, first_name=first_name)
        return self.last_edit_payload()

    async def approve_charge_service(self, uid: int, amount: int):
        tx_id = await db.create_transaction(uid, 0, "charge", "pending", receipt_photo_id="r")
        mark = self.mark()
        balance = await services.approve_charge(self.tg_bot, tx_id, amount)
        msgs = [
            m["payload"] for m in self.calls_since(mark, "SendMessage")
            if int(m["payload"].get("chat_id") or 0) == int(uid)
        ]
        self.assertEqual(len(msgs), 1, msgs)
        return tx_id, balance, msgs[0]

    async def test_prompt_validation_repeats_range_and_accepts_persian_digits(self):
        uid = 8201
        await self.make_user(uid, 0)
        prompt = await self.open_volume_prompt(uid)
        expected_prompt = await menu_service.text("custom_volume_prompt_text", min="10", max="500")
        self.assertEqual(prompt["text"], expected_prompt)
        self.assertIn("🔻 حداقل: 10 گیگابایت", prompt["text"])
        self.assertIn("🔺 حداکثر: 500 گیگابایت", prompt["text"])
        rows = kb_rows(prompt)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0]["text"], "🔙 انصراف")
        self.assertTrue(rows[0][0]["callback_data"].startswith("cancel_buy:"))
        self.assertEqual(await self.state_of(uid), PurchaseStates.custom_volume.state)

        invalid_cases = [
            ("9", "out_of_range"),
            ("501", "out_of_range"),
            ("0", "out_of_range"),
            ("abc", "invalid"),
            ("12.5", "invalid"),
            ("-5", "invalid"),
            ("😀", "invalid"),
            ("5 0", "invalid"),
        ]
        for raw, kind in invalid_cases:
            mark = self.mark()
            await self.feed_message(raw, uid)
            self.assertEqual(await self.state_of(uid), PurchaseStates.custom_volume.state, raw)
            sent = [m["payload"]["text"] for m in self.calls_since(mark, "SendMessage")]
            key = "custom_volume_out_of_range_text" if kind == "out_of_range" else "custom_volume_invalid_text"
            expected = await menu_service.text(key, min="10", max="500")
            self.assertEqual(sent[-1], expected, raw)
            self.assertIn("10", sent[-1])
            self.assertIn("500", sent[-1])
            self.assertEqual([t for t in await db.get_user_transactions(uid) if t["type"] == "purchase"], [])

        # رقم فارسی: ۵۰ = 50 گیگابایت و 175,000 تومان؛ صفحه تأیید استاندارد
        await self.feed_message("۵۰", uid)
        quote = self.last_edit_payload()
        self.assertEqual(await self.state_of(uid), PurchaseStates.confirm.state)
        self.assertIn("📊 سرویس حجمی | 50 گیگابایت | 1 ماهه", quote["text"])
        self.assertIn("175٬000 تومان", quote["text"])
        rows = kb_rows(quote)
        self.assertEqual([r[0]["text"] for r in rows],
                         ["✅ تایید و پرداخت از کیف پول", "🏷 کد تخفیف", "🔙 انصراف"])
        self.assertEqual(find_cb(quote, "disc_apply:"), "disc_apply:custom_volume")

    async def test_instant_purchase_custom_volume_charges_once_and_double_tap_is_idempotent(self):
        uid = 8202
        await self.make_user(uid, 200000)
        quote = await self.start_quote(uid, "50")
        self.assertIn("📊 سرویس حجمی | 50 گیگابایت | 1 ماهه", quote["text"])
        confirm = find_cb(quote, "confirm_buy:")
        before = int(time.time())
        mark = self.mark()
        await self.feed_callback(confirm, uid)
        after = int(time.time())

        purchases = [t for t in await db.get_user_transactions(uid) if t["type"] == "purchase"]
        self.assertEqual(len(purchases), 1, purchases)
        tx = purchases[0]
        self.assertEqual(tx["status"], "provisioned")
        self.assertEqual(tx["approval_mode"], "instant")
        self.assertEqual(tx["amount"], 175000)
        self.assertEqual(tx["original_amount"], 175000)
        self.assertEqual(tx["plan_key"], "custom_volume")
        self.assertEqual(tx["plan_type"], "custom_volume")
        self.assertEqual(tx["volume_gb"], 50)
        self.assertEqual(tx["price_per_gb"], 3500)
        snapshot = await db.get_order_plan(tx)
        self.assertEqual(snapshot["type"], "custom_volume")
        self.assertEqual(snapshot["volume_gb"], 50)
        self.assertEqual(snapshot["price_per_gb"], 3500)
        self.assertEqual(snapshot["price"], 175000)
        self.assertEqual(snapshot["duration_days"], 30)
        self.assertEqual(snapshot["title"], "📊 سرویس حجمی | 50 گیگابایت | 1 ماهه")

        username = provisioning.build_panel_username(uid, tx["id"])
        self.assertEqual(set(self.state.users.keys()), {username})
        self.assertEqual(self.state.users[username]["data_limit"], 50 * provisioning.GB)
        record = await db.get_service_by_transaction(tx["id"])
        self.assertGreaterEqual(record["expire_at"], before + 30 * 86400)
        self.assertLessEqual(record["expire_at"], after + 30 * 86400 + 5)
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 25000)
        self.assertEqual((await db.get_wallet_summary(uid))["held"], 0)
        charges = [r for r in await self.ledger(uid) if r["type"] == "purchase_charge"]
        self.assertEqual(len(charges), 1)
        self.assertEqual(charges[0]["amount"], -175000)
        self.assertEqual(len(self.user_create_requests()), 1)
        photos = [
            m["payload"] for m in self.calls_since(mark, "SendPhoto")
            if int(m["payload"].get("chat_id") or 0) == int(uid)
        ]
        self.assertEqual(len(photos), 1, photos)
        self.assertIn("50 گیگابایت", photos[0]["caption"])
        self.assertIn("📊 سرویس حجمی | 50 گیگابایت | 1 ماهه", photos[0]["caption"])

        # ضربه دوم روی همان دکمه قدیمی → همان سفارش؛ بدون سفارش/کسر/ساخت دوم
        await self.feed_callback(confirm, uid)
        purchases2 = [t for t in await db.get_user_transactions(uid) if t["type"] == "purchase"]
        self.assertEqual(len(purchases2), 1)
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 25000)
        self.assertEqual(len(self.user_create_requests()), 1)
        self.assertEqual(len([r for r in await self.ledger(uid) if r["type"] == "purchase_charge"]), 1)

    async def test_discount_shortage_topup_continue_and_resume_price_change(self):
        # بخش اول: 20% تخفیف مخصوص حجم دلخواه + کمبود + شارژ + ادامه + خرید نهایی
        uid = 8203
        await self.make_user(uid, 10000)
        await db.create_discount_code("CV20", "CV20", 20, 1, 1, None, ["custom_volume"])
        quote = await self.start_quote(uid, "50")
        discounted = await self.apply_discount(uid, quote, "CV20")
        self.assertIn("CV20", discounted["text"])
        self.assertIn("140٬000 تومان", discounted["text"])
        self.assertEqual(find_cb(discounted, "disc_apply:") if any(
            (b.get("callback_data") or "").startswith("disc_apply:") for b in kb_flat(discounted)
        ) else "disc_remove:custom_volume", "disc_remove:custom_volume")

        await self.feed_callback(find_cb(discounted, "confirm_buy:"), uid)
        shortage = self.last_edit_payload()
        self.assertIn("140٬000 تومان", shortage["text"])
        self.assertIn("130٬000 تومان", shortage["text"])
        rows = kb_rows(shortage)
        self.assertEqual([r[0]["text"] for r in rows], ["💳 شارژ کیف پول", "❌ حذف کد تخفیف", "🔙 انصراف"])
        topup_cb = rows[0][0]["callback_data"]
        self.assertTrue(topup_cb.startswith("topup_buy:"))
        pending = await db.get_pending_purchase(uid)
        self.assertEqual(
            (pending["plan_key"], pending["custom_volume_gb"], pending["custom_price_per_gb"],
             pending["custom_price"], pending["discount_code"], pending["shortage_amount"]),
            ("custom_volume", 50, 3500, 175000, "CV20", 130000),
        )
        self.assertEqual([t for t in await db.get_user_transactions(uid) if t["type"] == "purchase"], [])

        # شروع شارژ از کمبود: نام پلن حجم دلخواه در پیشنهاد مبلغ
        await self.feed_callback(topup_cb, uid)
        self.assertIn("📊 سرویس حجمی | 50 گیگابایت | 1 ماهه", self.last_edit_payload()["text"])
        self.assertIsNotNone(await db.get_pending_purchase(uid))

        _, balance, approved = await self.approve_charge_service(uid, 130000)
        self.assertEqual(balance, 140000)
        cont = find_cb(approved, "resume_buy:")
        await self.feed_callback(cont, uid, message_text=approved["text"])
        resumed = self.last_edit_payload()
        self.assertIn("CV20", resumed["text"])
        self.assertIn("140٬000 تومان", resumed["text"])
        await self.feed_callback(find_cb(resumed, "confirm_buy:"), uid)
        purchases = [t for t in await db.get_user_transactions(uid) if t["type"] == "purchase"]
        self.assertEqual(len(purchases), 1)
        tx = purchases[0]
        self.assertEqual(tx["status"], "provisioned")
        self.assertEqual(tx["amount"], 140000)
        self.assertEqual(tx["original_amount"], 175000)
        self.assertEqual(tx["discount_code"], "CV20")
        self.assertEqual(tx["discount_amount"], 35000)
        self.assertEqual(tx["plan_type"], "custom_volume")
        self.assertEqual(tx["volume_gb"], 50)
        self.assertEqual(tx["price_per_gb"], 3500)
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 0)
        self.assertIsNone(await db.get_pending_purchase(uid))
        self.assertEqual(self.state.users[provisioning.build_panel_username(uid, tx["id"])]["data_limit"], 50 * provisioning.GB)

        # بخش دوم: تغییر قیمت هر گیگابایت پیش از ادامه → پیام قیمت جدید + محاسبه مجدد تخفیف روی قیمت جدید
        uid2 = 8204
        await self.make_user(uid2, 10000)
        await db.create_discount_code("CV20B", "CV20B", 20, 1, 1, None, ["custom_volume"])
        quote2 = await self.start_quote(uid2, "50")
        discounted2 = await self.apply_discount(uid2, quote2, "CV20B")
        await self.feed_callback(find_cb(discounted2, "confirm_buy:"), uid2)
        pending2 = await db.get_pending_purchase(uid2)
        self.assertEqual((pending2["custom_price"], pending2["custom_price_per_gb"]), (175000, 3500))
        await custom_volume.save_settings({"price_per_gb": 4000})
        self.assertEqual((await custom_volume.get_settings())["price_per_gb"], 4000)
        _, balance2, approved2 = await self.approve_charge_service(uid2, 150000)
        self.assertEqual(balance2, 160000)
        mark = self.mark()
        await self.feed_callback(find_cb(approved2, "resume_buy:"), uid2, message_text=approved2["text"])
        notices = [m["payload"]["text"] for m in self.calls_since(mark, "SendMessage")
                   if int(m["payload"].get("chat_id") or 0) == uid2]
        expected_notice = await custom_volume.price_changed_text(await custom_volume.plan_for_volume(50), old_price=175000)
        self.assertIn(expected_notice, notices)
        self.assertIn("200٬000 تومان", expected_notice)
        self.assertIn("4٬000 تومان", expected_notice)
        resumed2 = self.last_edit_payload()
        self.assertIn("200٬000 تومان", resumed2["text"])
        self.assertIn("160٬000 تومان", resumed2["text"])
        self.assertIn("CV20B", resumed2["text"])
        await self.feed_callback(find_cb(resumed2, "confirm_buy:"), uid2)
        purchases2 = [t for t in await db.get_user_transactions(uid2) if t["type"] == "purchase"]
        self.assertEqual(len(purchases2), 1)
        tx2 = purchases2[0]
        self.assertEqual(tx2["status"], "provisioned")
        self.assertEqual(tx2["amount"], 160000)
        self.assertEqual(tx2["original_amount"], 200000)
        self.assertEqual(tx2["discount_amount"], 40000)
        self.assertEqual(tx2["price_per_gb"], 4000)
        self.assertEqual((await db.get_user(uid2))["wallet_balance"], 0)
        self.assertEqual((await db.get_order_plan(tx2))["price"], 200000)

    async def test_panel_failure_keeps_balance_and_retry_charges_once(self):
        uid = 8205
        await self.make_user(uid, 200000)
        quote = await self.start_quote(uid, "50")
        self.state.outage = True
        await self.feed_callback(find_cb(quote, "confirm_buy:"), uid)
        tx = next(t for t in await db.get_user_transactions(uid) if t["type"] == "purchase")
        self.assertEqual(tx["status"], "failed")
        self.assertEqual(tx["payment_state"], "released")
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 200000)
        self.assertEqual((await db.get_wallet_summary(uid))["held"], 0)
        self.assertEqual(self.state.users, {})
        self.assertEqual([r for r in await self.ledger(uid) if r["type"] == "purchase_charge"], [])

        self.state.outage = False
        result = await provisioning.retry_purchase(self.rbot, tx["id"])
        self.assertTrue(result["ok"], result)
        fresh = await db.get_transaction(tx["id"])
        self.assertEqual(fresh["status"], "provisioned")
        self.assertEqual(fresh["amount"], 175000)
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 25000)
        charges = [r for r in await self.ledger(uid) if r["type"] == "purchase_charge"]
        self.assertEqual(len(charges), 1)
        self.assertEqual(charges[0]["amount"], -175000)
        username = provisioning.build_panel_username(uid, tx["id"])
        self.assertEqual(self.state.users[username]["data_limit"], 50 * provisioning.GB)
        rec = await db.get_service_by_transaction(tx["id"])
        self.assertGreaterEqual(rec["expire_at"], int(time.time()) + 30 * 86400 - 60)

    async def test_cancel_commands_unknown_commands_and_menu_navigation_clear_state(self):
        # انصراف با دکمه زیر پیام ورود حجم
        uid = 8206
        await self.make_user(uid, 500000)
        prompt = await self.open_volume_prompt(uid)
        cancel_cb = kb_rows(prompt)[0][0]["callback_data"]
        await self.feed_callback(cancel_cb, uid)
        self.assertIsNone(await self.state_of(uid))
        self.assertIsNone(await db.get_pending_purchase(uid))
        self.assertIn("یک پلن را انتخاب کنید", self.last_edit_payload()["text"])
        await self.feed_message("50", uid)
        self.assertEqual([t for t in await db.get_user_transactions(uid) if t["type"] == "purchase"], [])

        # /cancel
        await self.open_volume_prompt(uid)
        mark = self.mark()
        await self.feed_message("/cancel", uid)
        self.assertIsNone(await self.state_of(uid))
        sent = [m["payload"]["text"] for m in self.calls_since(mark, "SendMessage")]
        self.assertEqual(sent[0], await menu_service.text("cancel_done_text"))
        await self.feed_message("50", uid)
        self.assertEqual([t for t in await db.get_user_transactions(uid) if t["type"] == "purchase"], [])

        # /buy وسط ورود حجم → خروج از حالت و نمایش منوی خرید
        await self.open_volume_prompt(uid)
        await self.feed_message("/buy", uid)
        self.assertIsNone(await self.state_of(uid))
        self.assertIn("دسته بندی سرویس", self.last_send_to(uid)["text"])
        await self.feed_message("50", uid)
        self.assertEqual([t for t in await db.get_user_transactions(uid) if t["type"] == "purchase"], [])

        # دستور ناشناخته وسط ورود حجم → خروج تمیز و عدم تفسیر به‌عنوان حجم
        await self.open_volume_prompt(uid)
        mark = self.mark()
        await self.feed_message("/unknown", uid)
        self.assertIsNone(await self.state_of(uid))
        sent = [m["payload"]["text"] for m in self.calls_since(mark, "SendMessage")]
        self.assertEqual(sent[0], await menu_service.text("cancel_done_text"))
        await self.feed_message("50", uid)
        self.assertEqual([t for t in await db.get_user_transactions(uid) if t["type"] == "purchase"], [])

        # دکمه منوی دیگر (آموزش اتصال) وسط ورود حجم
        await self.open_volume_prompt(uid)
        tutorial = await db.get_menu_item_by_legacy_key("menu_support")
        await self.feed_callback(f"dm:{tutorial['id']}", uid)
        self.assertIsNone(await self.state_of(uid))
        await self.feed_message("50", uid)
        self.assertEqual([t for t in await db.get_user_transactions(uid) if t["type"] == "purchase"], [])

        # انتخاب مستقیم پلن عادی (دکمه قدیمی روی همان پیام) حالت حجم دلخواه را قطع می‌کند
        await self.open_volume_prompt(uid)
        await self.feed_callback("plan:vol_30", uid)
        self.assertEqual(await self.state_of(uid), PurchaseStates.confirm.state)
        self.assertNotEqual((await self.data_of(uid)).get("plan_key"), "custom_volume")
        self.assertEqual([t for t in await db.get_user_transactions(uid) if t["type"] == "purchase"], [])

    async def test_renewal_and_new_custom_volume_follow_extension_rules_and_history_snapshot(self):
        uid = 8207
        await self.make_user(uid, 500000)
        quote = await self.start_quote(uid, "50")
        await self.feed_callback(find_cb(quote, "confirm_buy:"), uid)
        tx1 = next(t for t in await db.get_user_transactions(uid) if t["type"] == "purchase")
        rec1 = await db.get_service_by_transaction(tx1["id"])
        username = rec1["panel_username"]
        expire1 = rec1["expire_at"]
        self.assertEqual(self.state.users[username]["data_limit"], 50 * provisioning.GB)
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 325000)

        # تغییر قیمت هر گیگابایت: تاریخچه سفارش قبلی نباید تغییر کند
        await custom_volume.save_settings({"price_per_gb": 4000})
        old_snapshot = await db.get_order_plan(await db.get_transaction(tx1["id"]))
        self.assertEqual((old_snapshot["price"], old_snapshot["price_per_gb"], old_snapshot["title"]),
                         (175000, 3500, "📊 سرویس حجمی | 50 گیگابایت | 1 ماهه"))

        # لیست تمدید شامل سرویس حجم دلخواه با قیمت جدید (50 × 4000 = 200,000)
        await self.feed_callback("menu_renew", uid)
        renew_payload = self.last_edit_payload()
        renew_btn = next(b for b in kb_flat(renew_payload) if (b.get("callback_data") or "").startswith("renew:"))
        self.assertIn("📊 سرویس حجمی | 50 گیگابایت | 1 ماهه", renew_btn["text"])
        self.assertIn("200٬000 تومان", renew_btn["text"])
        await self.feed_callback(renew_btn["callback_data"], uid)
        renewal_quote = self.last_edit_payload()
        self.assertIn("تمدید سرویس", renewal_quote["text"])
        self.assertIn("200٬000 تومان", renewal_quote["text"])
        self.assertEqual(await self.state_of(uid), PurchaseStates.renew.state)
        await self.feed_callback(find_cb(renewal_quote, "confirm_buy:"), uid)
        purchases = [t for t in await db.get_user_transactions(uid) if t["type"] == "purchase"]
        self.assertEqual(len(purchases), 2, purchases)
        tx2 = purchases[0]
        self.assertEqual(tx2["status"], "provisioned")
        self.assertEqual(tx2["plan_key"], "custom_volume")
        self.assertEqual(tx2["renewal_source_id"], tx1["id"])
        self.assertEqual(tx2["amount"], 200000)
        self.assertEqual(tx2["price_per_gb"], 4000)
        self.assertEqual(tx2["volume_gb"], 50)
        self.assertEqual((await db.get_order_plan(tx2))["price"], 200000)
        rec2 = await db.get_service_by_transaction(tx2["id"])
        self.assertEqual(rec2["action"], "extend")
        self.assertEqual(rec2["panel_username"], username)
        self.assertEqual(set(self.state.users.keys()), {username})
        self.assertEqual(self.state.users[username]["data_limit"], 100 * provisioning.GB)
        self.assertEqual(rec2["expire_at"], expire1 + 30 * 86400)
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 125000)
        self.assertEqual(len(self.user_create_requests()), 1)

        # خرید یک حجم دلخواه دیگر روی سرویس فعال → همان قانون افزایش حجم/تمدید
        quote3 = await self.start_quote(uid, "20")
        self.assertIn("80٬000 تومان", quote3["text"])
        await self.feed_callback(find_cb(quote3, "confirm_buy:"), uid)
        tx3 = [t for t in await db.get_user_transactions(uid) if t["type"] == "purchase"][0]
        self.assertEqual(tx3["renewal_source_id"], None)
        rec3 = await db.get_service_by_transaction(tx3["id"])
        self.assertEqual(rec3["action"], "extend")
        self.assertEqual(rec3["panel_username"], username)
        self.assertEqual(self.state.users[username]["data_limit"], 120 * provisioning.GB)
        self.assertEqual(rec3["expire_at"], expire1 + 60 * 86400)
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 45000)
        self.assertEqual(len(self.user_create_requests()), 1)

    async def test_editable_texts_and_settings_apply_immediately(self):
        uid = 8208
        await self.make_user(uid, 100000)
        await db.set_text("custom_volume_prompt_text", "حجم؟ {min} تا {max}")
        await db.set_text("custom_volume_invalid_text", "بد {min}-{max}")
        await db.set_text("custom_volume_out_of_range_text", "بیرون {min}..{max}")
        await db.set_text("custom_volume_title_format", "پلن {volume}GB / {days} روز")
        await db.set_text("custom_volume_cancel_label", "لغو حجم")
        await custom_volume.save_settings({
            "min_gb": 5, "max_gb": 100, "price_per_gb": 2000, "duration_days": 15,
        })
        prompt = await self.open_volume_prompt(uid)
        self.assertEqual(prompt["text"], "حجم؟ 5 تا 100")
        self.assertEqual(kb_flat(prompt)[0]["text"], "لغو حجم")
        await self.feed_message("abc", uid)
        self.assertEqual(self.last_send_to(uid)["text"], "بد 5-100")
        await self.feed_message("101", uid)
        self.assertEqual(self.last_send_to(uid)["text"], "بیرون 5..100")
        await self.feed_message("50", uid)
        quote = self.last_edit_payload()
        self.assertIn("پلن 50GB / 15 روز", quote["text"])
        self.assertIn("100٬000 تومان", quote["text"])
        self.state.outage = True
        await self.feed_callback(find_cb(quote, "confirm_buy:"), uid)
        tx = next(t for t in await db.get_user_transactions(uid) if t["type"] == "purchase")
        snap = await db.get_order_plan(tx)
        self.assertEqual(snap["duration_days"], 15)
        self.assertEqual(snap["price_per_gb"], 2000)
        self.assertEqual(snap["title"], "پلن 50GB / 15 روز")
        self.state.outage = False
        await provisioning.retry_purchase(self.rbot, tx["id"])
        rec = await db.get_service_by_transaction(tx["id"])
        self.assertGreaterEqual(rec["expire_at"], int(time.time()) + 15 * 86400 - 60)
        self.assertLessEqual(rec["expire_at"], int(time.time()) + 15 * 86400 + 60)

    async def test_disabled_option_hidden_and_prompt_disabled_midway(self):
        uid = 8209
        await self.make_user(uid, 100000)
        await self.open_volume_prompt(uid)
        await custom_volume.save_settings({"enabled": False})
        await self.feed_message("50", uid)
        self.assertIsNone(await self.state_of(uid))
        self.assertEqual(self.last_send_to(uid)["text"], await custom_volume.disabled_text())
        self.assertEqual([t for t in await db.get_user_transactions(uid) if t["type"] == "purchase"], [])
        vol_cat = await db.get_menu_item_by_type_key("plan_list", "volume")
        await self.feed_callback(f"dm:{vol_cat['id']}", uid)
        plan_list = self.last_edit_payload()
        self.assertFalse(any("حجم دلخواه" in (b.get("text") or "") for b in kb_flat(plan_list)))
        # کلیک مستقیم روی گزینه غیرفعال‌شده در تنظیمات → هشدار و بدون state
        custom_item = next(i for i in await db.get_all_menu_items() if i["action_type"] == "custom_volume")
        await self.feed_callback(f"dm:{custom_item['id']}", uid)
        alert = self.last_method("AnswerCallbackQuery")["payload"]
        self.assertEqual(alert.get("text"), await custom_volume.disabled_text())
        self.assertIsNone(await self.state_of(uid))


class CustomVolumeAdminTests(BasePanelTest):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.setup_admin()

    async def test_settings_api_validation_and_live_apply(self):
        res = await self.req("GET", "/custom-volume")
        self.assertEqual(res.status, 200)
        data = await res.json()
        self.assertEqual(data["settings"], {
            "enabled": True, "min_gb": 10, "max_gb": 500,
            "price_per_gb": 3500, "duration_days": 30,
        })
        for key in ("custom_volume_prompt_text", "custom_volume_invalid_text",
                    "custom_volume_out_of_range_text", "custom_volume_title_format",
                    "custom_volume_cancel_label", "custom_volume_disabled_text",
                    "custom_volume_price_changed_text"):
            self.assertIn(key, data["texts"])
            self.assertTrue(data["texts"][key])
        self.assertEqual(data["sample_plan"]["price"], 50 * 3500)

        for bad, field in [
            ({"min_gb": 0}, "min_gb"),
            ({"max_gb": "abc"}, "max_gb"),
            ({"price_per_gb": 1.5}, "price_per_gb"),
            ({"duration_days": 0}, "duration_days"),
            ({"min_gb": 200, "max_gb": 100}, "min_gb"),
        ]:
            res = await self.req("PUT", "/custom-volume", bad)
            self.assertEqual(res.status, 400, (bad, await res.text()))
            self.assertIn(field, (await res.json())["fields"])
        # پس از ورودی نامعتبر، مقادیر قبلی دست‌نخورده می‌مانند
        self.assertEqual((await custom_volume.get_settings())["price_per_gb"], 3500)

        res = await self.req("PUT", "/custom-volume", {
            "enabled": False, "min_gb": 5, "max_gb": 90,
            "price_per_gb": 4200, "duration_days": 45,
        })
        self.assertEqual(res.status, 200, await res.text())
        payload = await res.json()
        self.assertEqual(payload["settings"], {
            "enabled": False, "min_gb": 5, "max_gb": 90,
            "price_per_gb": 4200, "duration_days": 45,
        })
        self.assertEqual(payload["sample_volume"], 50)
        self.assertEqual(payload["sample_plan"]["price"], 50 * 4200)
        self.assertEqual(payload["sample_plan"]["duration_days"], 45)
        self.assertIn("45", payload["sample_plan"]["title"])
        self.assertEqual(await custom_volume.get_settings(), payload["settings"])

    async def test_menu_discount_plan_and_conflicts_constraints(self):
        items = (await (await self.req("GET", "/menu")).json())["items"]
        vol_cat = next(i for i in items if i["action_type"] == "plan_list" and i["action_key"] == "volume")
        unlim_cat = next(i for i in items if i["action_type"] == "plan_list" and i["action_key"] == "unlimited")
        custom_item = next(i for i in items if i["action_type"] == "custom_volume")
        self.assertEqual(custom_item["parent_id"], vol_cat["id"])
        self.assertEqual(custom_item["label"], "📏 حجم دلخواه")

        # ویرایش برچسب/رنگ/فعال‌بودن/ترتیب آیتم داینامیک حجم دلخواه
        res = await self.req("PUT", f"/menu/{custom_item['id']}", {
            "parent_id": vol_cat["id"], "label": "📐 حجم سفارشی", "color": "success",
            "action_type": "custom_volume", "response_text": "", "action_key": None,
            "url": "", "new_row": False, "is_active": True,
        })
        self.assertEqual(res.status, 200, await res.text())
        saved = (await db.get_menu_item(custom_item["id"]))
        self.assertEqual((saved["label"], saved["color"], saved["new_row"]), ("📐 حجم سفارشی", "success", 0))

        # ساخت گزینه حجم دلخواه در والد غیر از لیست پلن‌های حجمی مجاز نیست
        res = await self.req("POST", "/menu", {
            "parent_id": unlim_cat["id"], "label": "📏 حجم دلخواه", "color": "default",
            "action_type": "custom_volume", "response_text": "", "new_row": True, "is_active": True,
        })
        self.assertEqual(res.status, 400)
        self.assertIn("parent_id", (await res.json())["fields"])
        # نوع دیگر داخل plan_list مجاز نیست
        res = await self.req("POST", "/menu", {
            "parent_id": vol_cat["id"], "label": "x", "color": "default",
            "action_type": "text", "response_text": "y", "new_row": True, "is_active": True,
        })
        self.assertEqual(res.status, 400)
        self.assertIn("parent_id", (await res.json())["fields"])
        # ساخت نمونه دوم حجم دلخواه در همان دسته مجاز است (ترتیب/رنگ مستقل)
        res = await self.req("POST", "/menu", {
            "parent_id": vol_cat["id"], "label": "📏 دوم", "color": "primary",
            "action_type": "custom_volume", "response_text": "", "new_row": True, "is_active": True,
        })
        self.assertEqual(res.status, 201, await res.text())

        # کلید رزروشده در ساخت پلن عادی مجاز نیست
        res = await self.req("POST", "/plans", {
            "plan_key": "custom_volume", "title": "x", "price": 1, "type": "volume", "volume_gb": 1,
        })
        self.assertEqual(res.status, 400)
        self.assertIn("plan_key", (await res.json())["fields"])

        # کد تخفیف می‌تواند مخصوص حجم دلخواه تعریف شود
        res = await self.req("POST", "/discounts", {
            "code": "CVONLY", "percent": 15, "max_uses": 10, "per_user_limit": 1,
            "allowed_plans": ["custom_volume"], "is_active": True,
        })
        self.assertEqual(res.status, 201, await res.text())
        res = await self.req("POST", "/discounts", {
            "code": "BADPLAN", "percent": 15, "max_uses": 10, "per_user_limit": 1,
            "allowed_plans": ["does_not_exist"], "is_active": True,
        })
        self.assertEqual(res.status, 400)

        # متن‌های قابل ویرایش حجم دلخواه از API متن‌ها
        res = await self.req("GET", "/texts")
        keys = {t["key"] for t in (await res.json())["texts"]}
        self.assertTrue(set(custom_volume.EDITABLE_TEXT_KEYS).issubset(keys))
        res = await self.req("PUT", "/texts/custom_volume_title_format", {
            "value": "سفارشی {volume} گیگ | {duration}",
        })
        self.assertEqual(res.status, 200)
        plan = await custom_volume.plan_for_volume(50)
        self.assertEqual(plan["title"], "سفارشی 50 گیگ | 1 ماهه")

    async def test_orders_api_exposes_custom_volume_terms(self):
        await db.register_new_user(91234, "buyer", "Buyer")
        await db.credit_wallet(91234, 300000)
        plan = await custom_volume.plan_for_volume(50)
        placed = await db.create_purchase_order_with_hold(
            91234, "custom_volume", plan["price"], original_amount=plan["price"],
            expected_amount=plan["price"], expected_plan=plan, idempotency_key="cv-api-test",
        )
        self.assertTrue(placed.get("ok"), placed)
        tx_id = placed["tx_id"]
        res = await self.req("GET", "/transactions")
        self.assertEqual(res.status, 200)
        data = await res.json()
        row = next(r for r in data["transactions"] if r["id"] == tx_id)
        self.assertEqual(row["plan_key"], "custom_volume")
        self.assertEqual(row["plan_type"], "custom_volume")
        self.assertEqual(row["volume_gb"], 50)
        self.assertEqual(row["price_per_gb"], 3500)
        self.assertTrue(row["is_custom_volume"])
        self.assertEqual(row["plan_title"], "📊 سرویس حجمی | 50 گیگابایت | 1 ماهه")
        self.assertEqual(row["amount"], 175000)

        # تغییر قیمت بعدی نباید اطلاعات سفارش ثبت‌شده را عوض کند
        await custom_volume.save_settings({"price_per_gb": 9999})
        data2 = await (await self.req("GET", "/transactions")).json()
        row2 = next(r for r in data2["transactions"] if r["id"] == tx_id)
        self.assertEqual((row2["plan_title"], row2["volume_gb"], row2["price_per_gb"], row2["amount"]),
                         ("📊 سرویس حجمی | 50 گیگابایت | 1 ماهه", 50, 3500, 175000))



class CustomVolumeMiniAppTests(BasePanelTest):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.uid = 71224
        self.enterContext(patch.object(webapp, "validate_init_data", return_value={"id": self.uid}))
        await db.register_new_user(self.uid)
        await db.credit_wallet(self.uid, 300000)
        await instant_delivery.save_settings({"enabled": False})
        plan = await custom_volume.plan_for_volume(50)
        self.source_tx = await db.create_transaction(
            self.uid, 175000, "purchase", "provisioned", plan_key="custom_volume",
        )
        async with aiosqlite.connect(db.DB_NAME) as conn:
            await conn.execute(
                """UPDATE transactions
                   SET plan_snapshot = ?, plan_type = ?, volume_gb = ?, price_per_gb = ?,
                       payment_state = 'charged'
                   WHERE id = ?""",
                (json.dumps(plan, ensure_ascii=False), "custom_volume", 50, 3500, self.source_tx),
            )
            await conn.commit()
        await db.get_or_create_service_record(self.source_tx, self.uid, "cv-mini-user")
        await db.update_service_record(
            self.source_tx, status="provisioned", applied=1, expire_at=int(time.time()) + 86400,
        )

    async def test_miniapp_custom_service_is_renewable_at_current_price(self):
        res = await self.client.get("/api/services")
        self.assertEqual(res.status, 200)
        rows = (await res.json())["services"]
        paid = next(r for r in rows if r["kind"] == "paid")
        self.assertEqual(paid["title"], "📊 سرویس حجمی | 50 گیگابایت | 1 ماهه")
        self.assertTrue(paid["renewable"])

        # تغییر قیمت هر گیگابایت باید در پیش‌فاکتور تمدید همان حجم ذخیره‌شده اعمال شود
        await custom_volume.save_settings({"price_per_gb": 4000})
        quote_body = {"idempotency_key": "web-renew:cv-50", "tx_id": self.source_tx}
        res = await self.client.post("/api/quote", json=quote_body)
        self.assertEqual(res.status, 200, await res.text())
        quote = await res.json()
        self.assertEqual(quote["expected_amount"], 200000)
        self.assertEqual(quote["expected_plan"]["plan_key"], "custom_volume")
        self.assertEqual(quote["expected_plan"]["volume_gb"], 50)
        self.assertEqual(quote["expected_plan"]["price_per_gb"], 4000)

        res = await self.client.post("/api/renew", json={**quote_body, **quote})
        self.assertEqual(res.status, 200, await res.text())
        placed = await res.json()
        self.assertTrue(placed["ok"])
        tx = await db.get_transaction(placed["tx_id"])
        self.assertEqual(tx["plan_key"], "custom_volume")
        self.assertEqual(tx["amount"], 200000)
        self.assertEqual(tx["renewal_source_id"], self.source_tx)
        self.assertEqual((tx["plan_type"], tx["volume_gb"], tx["price_per_gb"]), ("custom_volume", 50, 4000))
        snapshot = json.loads(tx["plan_snapshot"])
        self.assertEqual((snapshot["volume_gb"], snapshot["price_per_gb"], snapshot["price"]), (50, 4000, 200000))

        # سفارش قبلی نباید با قیمت جدید بازنویسی شود
        old = await db.get_transaction(self.source_tx)
        self.assertEqual((old["amount"], old["price_per_gb"]), (175000, 3500))
        self.assertEqual(json.loads(old["plan_snapshot"])["price"], 175000)

        # غیرفعال‌کردن حجم دلخواه، تمدید و پیش‌فاکتور آن را غیرفعال می‌کند
        await custom_volume.save_settings({"enabled": False})
        rows = (await (await self.client.get("/api/services")).json())["services"]
        self.assertFalse(next(r for r in rows if r["kind"] == "paid")["renewable"])
        res = await self.client.post("/api/quote", json={"idempotency_key": "web-renew:off", "tx_id": self.source_tx})
        self.assertEqual(res.status, 400)


if __name__ == "__main__":
    unittest.main()

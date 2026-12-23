# -*- coding: utf-8 -*-
"""تست‌های جریان «کمبود موجودی → شارژ کیف پول → ادامه خرید معلق» و ویرایش متن/دکمه‌ها."""
from __future__ import annotations

import time
import unittest
from datetime import datetime

import aiosqlite
from aiogram.types import Chat, Message, PhotoSize, Update, User

import config
import database as db
import discounts
import menu_service
import services
from states import PurchaseStates, WalletStates

try:
    from .test_instant_delivery import InstantBase
    from .test_new_features import ADMIN_ID
except ImportError:
    from test_instant_delivery import InstantBase
    from test_new_features import ADMIN_ID


def kb_rows(payload: dict) -> list[list[dict]]:
    markup = payload.get("reply_markup") or {}
    return markup.get("inline_keyboard") or []


def kb_flat(payload: dict) -> list[dict]:
    return [b for row in kb_rows(payload) for b in row]


def confirm_callback(payload: dict) -> str:
    for b in kb_flat(payload):
        cb = b.get("callback_data") or ""
        if cb.startswith("confirm_buy:"):
            return cb
    raise AssertionError(f"confirm button not found in {payload!r}")


class PurchaseShortageFlowTests(InstantBase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        from handlers import wallet_handlers
        self._old_wallet_admins = wallet_handlers.ADMIN_IDS
        wallet_handlers.ADMIN_IDS = [ADMIN_ID]
        await db.create_plan("short_plan", "پلن صد هزار", 100000, "volume", 20, None, 30)

    async def asyncTearDown(self):
        from handlers import wallet_handlers
        wallet_handlers.ADMIN_IDS = self._old_wallet_admins
        await super().asyncTearDown()

    async def feed_photo(self, user_id: int, username: str = "u"):
        self.update_id += 1
        update = Update(
            update_id=self.update_id,
            message=Message(
                message_id=self.update_id,
                date=datetime.now(),
                chat=Chat(id=user_id, type="private"),
                from_user=User(id=user_id, is_bot=False, first_name="User", username=username),
                photo=[PhotoSize(
                    file_id="receipt_photo_1", file_unique_id="uniq_receipt_1",
                    width=100, height=100,
                )],
            ),
        )
        await self.dp.feed_update(self.tg_bot, update)

    def last_edit_payload(self) -> dict:
        entry = self.last_method("EditMessageText")
        self.assertIsNotNone(entry)
        return entry["payload"]

    def sends_to(self, mark: int, chat_id: int) -> list[dict]:
        return [
            m["payload"] for m in self.calls_since(mark, "SendMessage")
            if int(m["payload"].get("chat_id") or 0) == int(chat_id)
        ]

    async def approve_charge_service(self, uid: int, amount: int):
        tx_id = await db.create_transaction(uid, 0, "charge", "pending", receipt_photo_id="r")
        mark = self.mark()
        balance = await services.approve_charge(self.tg_bot, tx_id, amount)
        msgs = self.sends_to(mark, uid)
        self.assertEqual(len(msgs), 1, msgs)
        return tx_id, balance, msgs[0]

    async def start_shortage(self, uid: int, plan_key: str = "short_plan", first_name: str = "Ali"):
        await self.feed_callback(f"plan:{plan_key}", uid, first_name=first_name)
        confirm_cb = confirm_callback(self.last_edit_payload())
        await self.feed_callback(confirm_cb, uid, first_name=first_name)
        return self.last_edit_payload()

    async def apply_discount_from_screen(self, uid: int, payload: dict, code: str,
                                         first_name: str = "Ali"):
        buttons = kb_flat(payload)
        disc_btn = next(b for b in buttons if (b.get("callback_data") or "").startswith("disc_apply:"))
        await self.feed_callback(disc_btn["callback_data"], uid, first_name=first_name)
        self.assertEqual(await self.state_of(uid), PurchaseStates.waiting_discount_code.state)
        await self.feed_message(code, uid, first_name=first_name)
        return self.last_edit_payload()

    async def test_shortage_then_full_admin_topup_approval_and_resume_purchase(self):
        uid = 8101
        await self.make_user(uid, 10000)
        # صفحه عادی: فقط سه دکمه تأیید، کد تخفیف، انصراف (بدون شارژ کیف پول و بدون سفارش)
        await self.feed_callback("plan:short_plan", uid, first_name="Ali")
        normal_payload = self.last_edit_payload()
        self.assertIn("📦 پلن انتخابی: پلن صد هزار", normal_payload["text"])
        rows = kb_rows(normal_payload)
        self.assertEqual([r[0]["text"] for r in rows],
                         ["✅ تایید و پرداخت از کیف پول", "🏷 کد تخفیف", "🔙 انصراف"])
        self.assertTrue(all(len(r) == 1 for r in rows))
        self.assertRegex(rows[0][0]["callback_data"], r"^confirm_buy:[0-9a-f]{32}$")
        self.assertEqual(rows[1][0]["callback_data"], "disc_apply:short_plan")
        self.assertTrue(rows[2][0]["callback_data"].startswith("cancel_buy:"))
        self.assertNotIn("شارژ کیف پول", [b["text"] for b in kb_flat(normal_payload)])
        self.assertEqual(await db.get_user_transactions(uid), [])

        # موجودی کافی نیست → صفحه کمبود با مبلغ 90,000 تومان؛ هیچ سفارشی ساخته نمی‌شود
        before_panel = len(self.state.requests)
        mark = self.mark()
        await self.feed_callback(rows[0][0]["callback_data"], uid, first_name="Ali")
        shortage_payload = self.last_edit_payload()
        expected_shortage = await menu_service.text(
            "purchase_shortage_text",
            plan_title="پلن صد هزار",
            price=config.format_toman(100000),
            balance=config.format_toman(10000),
            shortage=config.format_toman(90000),
        )
        self.assertEqual(shortage_payload["text"], expected_shortage)
        self.assertIn(config.format_toman(90000), shortage_payload["text"])
        self.assertNotIn("لطفاً ابتدا کیف پول خود را شارژ کنید", shortage_payload["text"])
        rows = kb_rows(shortage_payload)
        self.assertEqual([r[0]["text"] for r in rows],
                         ["💳 شارژ کیف پول", "🏷 کد تخفیف", "🔙 انصراف"])
        topup_cb = rows[0][0]["callback_data"]
        self.assertRegex(topup_cb, r"^topup_buy:\d+$")
        self.assertEqual(rows[1][0]["callback_data"], "disc_apply:short_plan")
        self.assertTrue(rows[2][0]["callback_data"].startswith("cancel_buy:"))
        self.assertEqual([t for t in await db.get_user_transactions(uid) if t["type"] == "purchase"], [])
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 10000)
        self.assertEqual((await db.get_wallet_summary(uid))["held"], 0)
        self.assertEqual(len(self.state.requests), before_panel)
        pending = await db.get_pending_purchase(uid)
        self.assertIsNotNone(pending)
        self.assertEqual((pending["plan_key"], pending["shortage_amount"], pending["discount_code"]),
                         ("short_plan", 90000, None))

        # شارژ از دکمه کمبود: جریان موجود شارژ شروع می‌شود + پیشنهاد مبلغ 90,000 تومان
        await self.feed_callback(topup_cb, uid, first_name="Ali")
        self.assertEqual(await self.state_of(uid), WalletStates.waiting_receipt.state)
        suggestion = await menu_service.text(
            "charge_pending_suggestion_text",
            suggested_amount=config.format_toman(90000),
            plan_title="پلن صد هزار",
        )
        expected_charge_text = f"{await menu_service.text('charge_info_text')}\n\n{suggestion}"
        self.assertEqual(self.last_edit_payload()["text"], expected_charge_text)
        self.assertIsNotNone(await db.get_pending_purchase(uid))

        # ارسال فیش → فوروارد به ادمین → تایید و ثبت مبلغ توسط ادمین
        mark_photo = self.mark()
        await self.feed_photo(uid, username="alijon")
        user_after_photo = self.sends_to(mark_photo, uid)
        self.assertTrue(user_after_photo)
        self.assertEqual(user_after_photo[-1]["text"], await menu_service.text("charge_received_text"))
        self.assertIsNone(await self.state_of(uid))
        admin_photos = [
            m["payload"] for m in self.calls_since(mark_photo, "SendPhoto")
            if int(m["payload"].get("chat_id") or 0) == int(ADMIN_ID)
        ]
        self.assertEqual(len(admin_photos), 1, admin_photos)
        approve_btn = next(
            b for b in kb_flat(admin_photos[0])
            if "approve" in (b.get("callback_data") or "") and b["text"] == "✅ تایید"
        )
        charge_tx = next(
            t for t in await db.get_user_transactions(uid) if t["type"] == "charge"
        )
        self.assertEqual(charge_tx["status"], "pending")
        await self.feed_callback(approve_btn["callback_data"], ADMIN_ID, first_name="Admin")
        mark_amount = self.mark()
        await self.feed_message("90000", ADMIN_ID, first_name="Admin")
        self.assertEqual((await db.get_transaction(charge_tx["id"]))["status"], "approved")
        self.assertEqual((await db.get_transaction(charge_tx["id"]))["amount"], 90000)
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 100000)

        # پیام تایید شارژ برای خرید معلق: متن قابل ویرایش + دکمه «ادامه فرآیند خرید»
        user_msgs = self.sends_to(mark_amount, uid)
        self.assertEqual(len(user_msgs), 1, user_msgs)
        approved_payload = user_msgs[0]
        expected_pending_text = await menu_service.text(
            "charge_approved_pending_text",
            balance=config.format_toman(100000),
            new_balance=config.format_toman(100000),
            amount=config.format_toman(90000),
            tx_id=str(charge_tx["id"]),
            first_name="User",
            plan_title="پلن صد هزار",
            shortage=config.format_toman(90000),
        )
        self.assertEqual(approved_payload["text"], expected_pending_text)
        self.assertIn(config.format_toman(100000), approved_payload["text"])
        continue_btn = kb_flat(approved_payload)[0]
        self.assertEqual(continue_btn["text"], "🛒 ادامه فرآیند خرید")
        self.assertRegex(continue_btn["callback_data"], r"^resume_buy:\d+$")
        self.assertEqual(continue_btn["callback_data"], f"resume_buy:{pending['id']}")

        # کلیک ادامه خرید → بازگشت به صفحه تأیید همان پلن با موجودی جدید
        await self.feed_callback(continue_btn["callback_data"], uid, first_name="Ali",
                                 message_text=approved_payload["text"])
        resume_payload = self.last_edit_payload()
        self.assertIn("📦 پلن انتخابی: پلن صد هزار", resume_payload["text"])
        self.assertIn(config.format_toman(100000), resume_payload["text"])
        rows = kb_rows(resume_payload)
        self.assertEqual([r[0]["text"] for r in rows],
                         ["✅ تایید و پرداخت از کیف پول", "🏷 کد تخفیف", "🔙 انصراف"])
        self.assertNotIn("💳 شارژ کیف پول", [b["text"] for b in kb_flat(resume_payload)])

        # پرداخت نهایی: تحویل فوری و کسر فقط یک‌بار
        confirm_cb = confirm_callback(resume_payload)
        mark_buy = self.mark()
        await self.feed_callback(confirm_cb, uid, first_name="Ali")
        purchases = [t for t in await db.get_user_transactions(uid) if t["type"] == "purchase"]
        self.assertEqual(len(purchases), 1, purchases)
        purchase = purchases[0]
        self.assertEqual(purchase["status"], "provisioned")
        self.assertEqual(purchase["approval_mode"], "instant")
        self.assertEqual(purchase["amount"], 100000)
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 0)
        self.assertEqual((await db.get_wallet_summary(uid))["held"], 0)
        self.assertEqual(set(self.state.users.keys()), {self.panel_username(uid, purchase["id"])})
        self.assertEqual(len(self.user_create_requests()), 1)
        ledger = await self.ledger(uid)
        self.assertEqual(len([r for r in ledger if r["type"] == "purchase_charge"]), 1)
        self.assertIsNone(await db.get_pending_purchase(uid))
        # ضربه دوم روی همان دکمه قدیمی → سفارش/کسر دوباره ندارد
        await self.feed_callback(confirm_cb, uid, first_name="Ali")
        purchases2 = [t for t in await db.get_user_transactions(uid) if t["type"] == "purchase"]
        self.assertEqual(len(purchases2), 1)
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 0)
        self.assertEqual(len(self.user_create_requests()), 1)

    async def test_shortage_with_discount_uses_final_price_and_resume_completes(self):
        uid = 8102
        await self.make_user(uid, 10000)
        await db.create_discount_code("SHORT20", "SHORT20", 20, 1, 1, None, None, True)

        shortage = await self.start_shortage(uid)
        quote = await self.apply_discount_from_screen(uid, shortage, "SHORT20")
        self.assertIn("SHORT20", quote["text"])
        self.assertIn(config.format_toman(80000), quote["text"])
        rows = kb_rows(quote)
        self.assertEqual([r[0]["text"] for r in rows],
                         ["✅ تایید و پرداخت از کیف پول", "❌ حذف کد تخفیف", "🔙 انصراف"])
        self.assertEqual(rows[1][0]["callback_data"], "disc_remove:short_plan")
        data = await self.data_of(uid)
        self.assertTrue(data.get("discount"))
        code = await db.get_discount_code_by_norm("SHORT20")
        reds = await db.list_discount_redemptions(code["id"])
        self.assertEqual([r["status"] for r in reds], ["reserved"])

        # تایید با کد تخفیف و کمبود: قیمت نهایی 80,000، کمبود 70,000
        await self.feed_callback(confirm_callback(quote), uid, first_name="Ali")
        shortage2 = self.last_edit_payload()
        expected = await menu_service.text(
            "purchase_shortage_text",
            plan_title="پلن صد هزار",
            price=config.format_toman(80000),
            balance=config.format_toman(10000),
            shortage=config.format_toman(70000),
        )
        self.assertEqual(shortage2["text"], expected)
        rows = kb_rows(shortage2)
        self.assertEqual([r[0]["text"] for r in rows],
                         ["💳 شارژ کیف پول", "❌ حذف کد تخفیف", "🔙 انصراف"])
        self.assertEqual(rows[1][0]["callback_data"], "disc_remove:short_plan")
        pending = await db.get_pending_purchase(uid)
        self.assertEqual((pending["discount_code"], pending["shortage_amount"]), ("SHORT20", 70000))
        # رزرو کد در زمان کمبود آزاد شده و هیچ سفارشی ثبت نشده
        reds = await db.list_discount_redemptions(code["id"])
        self.assertEqual([r["status"] for r in reds], ["released"])
        self.assertEqual([t for t in await db.get_user_transactions(uid) if t["type"] == "purchase"], [])

        # تایید شارژ 100,000 → موجودی 110,000 → ادامه خرید با اعتبارسنجی و رزرو مجدد کد
        _, balance, approved = await self.approve_charge_service(uid, 100000)
        self.assertEqual(balance, 110000)
        continue_btn = kb_flat(approved)[0]
        self.assertEqual(continue_btn["text"], "🛒 ادامه فرآیند خرید")
        await self.feed_callback(continue_btn["callback_data"], uid, first_name="Ali",
                                 message_text=approved["text"])
        quote2 = self.last_edit_payload()
        self.assertIn("SHORT20", quote2["text"])
        self.assertIn(config.format_toman(80000), quote2["text"])
        rows = kb_rows(quote2)
        self.assertEqual([r[0]["text"] for r in rows],
                         ["✅ تایید و پرداخت از کیف پول", "❌ حذف کد تخفیف", "🔙 انصراف"])
        self.assertTrue(rows[0][0]["callback_data"].startswith("confirm_buy:"))
        reds = await db.list_discount_redemptions(code["id"])
        self.assertEqual(sorted(r["status"] for r in reds), ["released", "reserved"])
        self.assertTrue((await self.data_of(uid)).get("discount"))

        await self.feed_callback(rows[0][0]["callback_data"], uid, first_name="Ali")
        purchases = [t for t in await db.get_user_transactions(uid) if t["type"] == "purchase"]
        self.assertEqual(len(purchases), 1)
        purchase = purchases[0]
        self.assertEqual(purchase["status"], "provisioned")
        self.assertEqual(purchase["amount"], 80000)
        self.assertEqual(purchase["original_amount"], 100000)
        self.assertEqual(purchase["discount_code"], "SHORT20")
        self.assertEqual(purchase["discount_amount"], 20000)
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 30000)
        self.assertIsNone(await db.get_pending_purchase(uid))
        reds = await db.list_discount_redemptions(code["id"])
        self.assertEqual(sorted(r["status"] for r in reds), ["released", "used"])
        ledger = await self.ledger(uid)
        charges = [r for r in ledger if r["type"] == "purchase_charge"]
        self.assertEqual(len(charges), 1)
        self.assertEqual(abs(charges[0]["amount"]), 80000)

    async def test_resume_revalidates_exhausted_discount_and_shows_updated_shortage(self):
        code_id = await db.create_discount_code("ONCE20", "ONCE20", 20, 1, 1, None, None, True)
        uid_a, uid_b = 8103, 8104
        await self.make_user(uid_a, 10000)
        await self.make_user(uid_b, 100000)

        shortage = await self.start_shortage(uid_a)
        quote = await self.apply_discount_from_screen(uid_a, shortage, "ONCE20")
        await self.feed_callback(confirm_callback(quote), uid_a, first_name="Ali")
        pending = await db.get_pending_purchase(uid_a)
        self.assertEqual((pending["discount_code"], pending["shortage_amount"]), ("ONCE20", 70000))

        # کاربر دیگر تک‌ظرفیت کد را مصرف می‌کند (موجودی کافی دارد → صفحه عادی)
        await self.feed_callback("plan:short_plan", uid_b, first_name="B")
        quote_b = await self.apply_discount_from_screen(uid_b, self.last_edit_payload(), "ONCE20", first_name="B")
        await self.feed_callback(confirm_callback(quote_b), uid_b, first_name="B")
        purchases_b = [t for t in await db.get_user_transactions(uid_b) if t["type"] == "purchase"]
        self.assertEqual(len(purchases_b), 1)
        self.assertEqual(purchases_b[0]["amount"], 80000)
        used = await db.list_discount_redemptions(code_id)
        self.assertEqual(sorted(r["status"] for r in used), ["released", "used"])

        # شارژ کاربر اول: 10,000 + 80,000 = 90,000 (برای قیمت کامل کافی نیست، برای تخفیف‌دار کافی بود)
        _, balance, approved = await self.approve_charge_service(uid_a, 80000)
        self.assertEqual(balance, 90000)
        await self.feed_callback(kb_flat(approved)[0]["callback_data"], uid_a, first_name="Ali",
                                 message_text=approved["text"])
        # کد دوباره اعتبارسنجی شد، ظرفیت تمام بود → حذف کد، پیام کمبود با قیمت کامل
        alert = self.last_method("AnswerCallbackQuery")["payload"]
        self.assertEqual(alert.get("text"), await discounts.error_message("limit"))
        self.assertTrue(alert.get("show_alert"))
        payload = self.last_edit_payload()
        expected = await menu_service.text(
            "purchase_shortage_text",
            plan_title="پلن صد هزار",
            price=config.format_toman(100000),
            balance=config.format_toman(90000),
            shortage=config.format_toman(10000),
        )
        self.assertEqual(payload["text"], expected)
        rows = kb_rows(payload)
        self.assertEqual([r[0]["text"] for r in rows],
                         ["💳 شارژ کیف پول", "🏷 کد تخفیف", "🔙 انصراف"])
        pending = await db.get_pending_purchase(uid_a)
        self.assertEqual((pending["discount_code"], pending["shortage_amount"]), (None, 10000))
        self.assertEqual([t for t in await db.get_user_transactions(uid_a) if t["type"] == "purchase"], [])
        self.assertEqual(sorted(r["status"] for r in await db.list_discount_redemptions(code_id)),
                         ["released", "used"])

    async def test_resume_with_valid_discount_and_still_insufficient_updates_numbers(self):
        uid = 8105
        await self.make_user(uid, 10000)
        code_id = await db.create_discount_code("VALID10", "VALID10", 10, 5, 1, None, None, True)

        shortage = await self.start_shortage(uid)
        quote = await self.apply_discount_from_screen(uid, shortage, "VALID10")
        await self.feed_callback(confirm_callback(quote), uid, first_name="Ali")
        pending = await db.get_pending_purchase(uid)
        self.assertEqual((pending["discount_code"], pending["shortage_amount"]), ("VALID10", 80000))

        _, balance, approved = await self.approve_charge_service(uid, 50000)
        self.assertEqual(balance, 60000)
        await self.feed_callback(kb_flat(approved)[0]["callback_data"], uid, first_name="Ali",
                                 message_text=approved["text"])
        payload = self.last_edit_payload()
        expected = await menu_service.text(
            "purchase_shortage_text",
            plan_title="پلن صد هزار",
            price=config.format_toman(90000),
            balance=config.format_toman(60000),
            shortage=config.format_toman(30000),
        )
        self.assertEqual(payload["text"], expected)
        rows = kb_rows(payload)
        self.assertEqual([r[0]["text"] for r in rows],
                         ["💳 شارژ کیف پول", "❌ حذف کد تخفیف", "🔙 انصراف"])
        pending = await db.get_pending_purchase(uid)
        self.assertEqual((pending["discount_code"], pending["shortage_amount"]), ("VALID10", 30000))
        reds = await db.list_discount_redemptions(code_id)
        # رزرو دوباره هنگام ادامه انجام شد و چون هنوز کمبود وجود دارد، رزرو جدید هم آزاد می‌شود
        self.assertEqual([r["status"] for r in reds], ["released", "released"])
        self.assertTrue((await self.data_of(uid)).get("discount"))

    async def test_pending_expiry_cancel_new_plan_and_command_clear(self):
        # 1) انقضای خرید معلق پس از صدور دکمه ادامه → هشدار انقضا و حذف ردیف، بدون سفارش
        uid = 8106
        await self.make_user(uid, 10000)
        await self.start_shortage(uid)
        _, balance, approved = await self.approve_charge_service(uid, 90000)
        self.assertEqual(balance, 100000)
        pending = await db.get_pending_purchase(uid)
        async with aiosqlite.connect(db.DB_NAME) as conn:
            await conn.execute("UPDATE pending_purchases SET expires_at = 1 WHERE id = ?", (pending["id"],))
            await conn.commit()
        mark = self.mark()
        await self.feed_callback(kb_flat(approved)[0]["callback_data"], uid, first_name="Ali",
                                 message_text=approved["text"])
        alert = self.last_method("AnswerCallbackQuery")["payload"]
        self.assertEqual(alert.get("text"), await menu_service.text("pending_purchase_expired_text"))
        self.assertTrue(alert.get("show_alert"))
        self.assertIsNone(await db.get_pending_purchase(uid))
        self.assertEqual([t for t in await db.get_user_transactions(uid) if t["type"] == "purchase"], [])
        self.assertEqual((await db.get_user(uid))["wallet_balance"], 100000)
        self.assertEqual(self.calls_since(mark, "EditMessageText"), [])

        # 2) اگر خرید معلق منقضی باشد، پیام تایید شارژ به دکمه عادی «خرید» برمی‌گردد
        uid_exp = 8110
        await self.make_user(uid_exp, 10000)
        await self.start_shortage(uid_exp)
        pending_exp = await db.get_pending_purchase(uid_exp)
        async with aiosqlite.connect(db.DB_NAME) as conn:
            await conn.execute("UPDATE pending_purchases SET expires_at = 1 WHERE id = ?", (pending_exp["id"],))
            await conn.commit()
        tx_exp, bal_exp, normal_msg = await self.approve_charge_service(uid_exp, 90000)
        self.assertEqual(bal_exp, 100000)
        expected_normal = await menu_service.text(
            "charge_approved_text",
            amount=config.format_toman(90000),
            new_balance=config.format_toman(100000),
            balance=config.format_toman(100000),
            tx_id=str(tx_exp),
            first_name="User",
        )
        self.assertEqual(normal_msg["text"], expected_normal)
        self.assertEqual(kb_flat(normal_msg)[0]["text"], "🛒 خرید")
        self.assertIsNone(await db.get_pending_purchase(uid_exp))

        # 3) انصراف از صفحه کمبود: پاک‌شدن state و pending و بازگشت به منوی خرید
        uid_cancel = 8107
        await self.make_user(uid_cancel, 10000)
        shortage = await self.start_shortage(uid_cancel)
        self.assertIsNotNone(await db.get_pending_purchase(uid_cancel))
        cancel_btn = next(b for b in kb_flat(shortage) if (b.get("callback_data") or "").startswith("cancel_buy:"))
        mark_cancel = self.mark()
        await self.feed_callback(cancel_btn["callback_data"], uid_cancel, first_name="Ali")
        self.assertIsNone(await self.state_of(uid_cancel))
        self.assertIsNone(await db.get_pending_purchase(uid_cancel))
        buy_item = await db.get_menu_item_by_legacy_key("menu_buy")
        self.assertEqual(self.last_edit_payload()["text"], buy_item["response_text"])
        buy_callbacks = [b["callback_data"] for b in kb_flat(self.last_edit_payload())]
        self.assertTrue(any(cb.startswith("dm:") for cb in buy_callbacks), buy_callbacks)
        self.assertIn("db:0", buy_callbacks)

        # 4) انتخاب پلن جدید، خرید معلق قبلی را باطل می‌کند
        uid_new = 8108
        await self.make_user(uid_new, 10000)
        await self.start_shortage(uid_new)
        self.assertIsNotNone(await db.get_pending_purchase(uid_new))
        await self.feed_callback("plan:instant_rich", uid_new, first_name="Ali")
        self.assertIsNone(await db.get_pending_purchase(uid_new))
        self.assertEqual(await self.state_of(uid_new), PurchaseStates.confirm.state)
        self.assertEqual((await self.data_of(uid_new))["plan_key"], "instant_rich")

        # 5) /cancel خرید معلق و state را پاک می‌کند
        uid_cmd = 8109
        await self.make_user(uid_cmd, 10000)
        await self.start_shortage(uid_cmd)
        self.assertIsNotNone(await db.get_pending_purchase(uid_cmd))
        mark_cmd = self.mark()
        await self.feed_message("/cancel", uid_cmd, first_name="Ali")
        self.assertIsNone(await self.state_of(uid_cmd))
        self.assertIsNone(await db.get_pending_purchase(uid_cmd))
        sent = [m["payload"]["text"] for m in self.calls_since(mark_cmd, "SendMessage")]
        self.assertEqual(sent[0], await menu_service.text("cancel_done_text"))

    async def test_new_texts_and_button_labels_editable(self):
        uid = 8111
        await self.make_user(uid, 10000)
        await db.set_text("purchase_shortage_text",
                          "کمبود {shortage} | قیمت {price} | موجودی {balance} | {plan_title}")
        await db.set_text("charge_pending_suggestion_text",
                          "پیشنهاد: {suggested_amount} برای {plan_title}")
        await db.set_text("charge_approved_pending_text",
                          "APPROVED {balance} {plan_title} {shortage}")
        await db.set_text("btn_continue_purchase", "ادامه خرید سفارشی")
        await db.set_text("pending_purchase_expired_text", "منقضی سفارشی")

        shortage = await self.start_shortage(uid)
        self.assertEqual(
            shortage["text"],
            f"کمبود {config.format_toman(90000)} | قیمت {config.format_toman(100000)} | "
            f"موجودی {config.format_toman(10000)} | پلن صد هزار",
        )
        topup_cb = next(b["callback_data"] for b in kb_flat(shortage) if b["callback_data"].startswith("topup_buy:"))
        await self.feed_callback(topup_cb, uid, first_name="Ali")
        self.assertIn(
            f"پیشنهاد: {config.format_toman(90000)} برای پلن صد هزار",
            self.last_edit_payload()["text"],
        )

        _, _, approved = await self.approve_charge_service(uid, 90000)
        self.assertEqual(
            approved["text"],
            f"APPROVED {config.format_toman(100000)} پلن صد هزار {config.format_toman(90000)}",
        )
        cont = kb_flat(approved)[0]
        self.assertEqual(cont["text"], "ادامه خرید سفارشی")
        pending = await db.get_pending_purchase(uid)
        async with aiosqlite.connect(db.DB_NAME) as conn:
            await conn.execute("UPDATE pending_purchases SET expires_at = 1 WHERE id = ?", (pending["id"],))
            await conn.commit()
        await self.feed_callback(cont["callback_data"], uid, first_name="Ali", message_text=approved["text"])
        alert = self.last_method("AnswerCallbackQuery")["payload"]
        self.assertEqual(alert.get("text"), "منقضی سفارشی")


if __name__ == "__main__":
    unittest.main()

# -*- coding: utf-8 -*-
"""
تست‌های دستورات اسلش ربات:
/start, /buy, /services (+ /servics alias), /wallet, /support, /cancel
و ثبت منوی دستورات با set_my_commands

از همان Dispatcher و روترهای واقعی (با CaptureSession) استفاده می‌شود تا رفتار
دستورها با دکمه‌های منو مقایسه شود.
"""
from __future__ import annotations

import unittest
from datetime import datetime

from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.types import CallbackQuery, Chat, Message, MessageEntity, Update, User

import config
import database as db
import instant_delivery
import menu_service
from handlers import common_handlers
from states import AdminWalletManageStates, WalletStates

try:
    from .test_admin_panel import BasePanelTest, CaptureSession, get_shared_dispatcher
except ImportError:  # اجرای مستقیم
    from test_admin_panel import BasePanelTest, CaptureSession, get_shared_dispatcher

CALLBACK_QUERY_ID = 123456  # = bot.id در توکن تست


class CommandHandlerTests(BasePanelTest):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        await instant_delivery.save_settings({"enabled": False})
        self.session = CaptureSession()
        self.tg_bot = Bot(
            token="123456:TEST_TOKEN_FOR_UNIT_TESTS",
            session=self.session,
            default=DefaultBotProperties(parse_mode=ParseMode.HTML),
        )
        self.dp = get_shared_dispatcher()
        self.update_id = 7000

    async def asyncTearDown(self):
        await self.tg_bot.session.close()
        await super().asyncTearDown()

    # ---------- helpers ----------
    def mark(self) -> int:
        return len(self.session.methods)

    def calls_since(self, mark: int, name: str | None = None) -> list[dict]:
        return [
            m for m in self.session.methods[mark:]
            if name is None or m["name"] == name
        ]

    def sent_since(self, mark: int) -> list[dict]:
        return self.calls_since(mark, "SendMessage")

    def last_method(self, name: str | None = None):
        for entry in reversed(self.session.methods):
            if name is None or entry["name"] == name:
                return entry
        return None

    def kb_flat(self, payload: dict) -> list[dict]:
        markup = payload.get("reply_markup") or {}
        return [b for row in (markup.get("inline_keyboard") or []) for b in row]

    async def feed_message(self, text: str, user_id: int, first_name: str = "Test",
                           username: str = "testuser", chat_type: str = "private"):
        self.update_id += 1
        entities = None
        if text.startswith("/"):
            command_token = text.split()[0]
            entities = [MessageEntity(type="bot_command", offset=0, length=len(command_token))]
        update = Update(
            update_id=self.update_id,
            message=Message(
                message_id=self.update_id,
                date=datetime.now(),
                chat=Chat(id=user_id, type=chat_type),
                from_user=User(id=user_id, is_bot=False, first_name=first_name, username=username),
                text=text,
                entities=entities,
            ),
        )
        await self.dp.feed_update(self.tg_bot, update)

    async def feed_callback(self, data: str, user_id: int, first_name: str = "Test",
                            message_text: str = "منو"):
        self.update_id += 1
        update = Update(
            update_id=self.update_id,
            callback_query=CallbackQuery(
                id=f"cb{self.update_id}",
                from_user=User(id=user_id, is_bot=False, first_name=first_name, username="testuser"),
                chat_instance="test-chat-instance",
                data=data,
                message=Message(
                    message_id=10,
                    date=datetime.now(),
                    chat=Chat(id=user_id, type="private"),
                    from_user=User(id=CALLBACK_QUERY_ID, is_bot=True, first_name="VPN Bot"),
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

    # ---------- tests ----------
    async def test_new_user_commands_work_and_match_menu_buttons(self):
        uid = 6101
        self.assertIsNone(await db.get_user(uid))

        # /buy → همان نمای دکمه «خرید سرویس» منو
        buy_item = await db.get_menu_item_by_legacy_key("menu_buy")
        self.assertIsNotNone(buy_item)
        mark = self.mark()
        await self.feed_message("/buy", uid, first_name="Newbie", username="newbie")
        sent = self.sent_since(mark)
        self.assertEqual(len(sent), 1)
        buy_payload = sent[0]["payload"]
        self.assertEqual(buy_payload["text"], buy_item["response_text"])
        self.assertIsNotNone(await db.get_user(uid))  # کاربر تازه ثبت شد
        buy_buttons = self.kb_flat(buy_payload)
        self.assertIn("db:0", [b["callback_data"] for b in buy_buttons])
        buy_children = await db.get_menu_children(buy_item["id"], only_active=True)
        child_callbacks = {f"dm:{c['id']}" for c in buy_children if c["action_type"] == "plan_list"}
        self.assertTrue(child_callbacks.issubset({b["callback_data"] for b in buy_buttons}))

        mark = self.mark()
        await self.feed_callback(f"dm:{buy_item['id']}", uid, first_name="Newbie")
        edit = self.last_method("EditMessageText")
        self.assertEqual(edit["payload"]["text"], buy_payload["text"])
        self.assertEqual(
            [b["callback_data"] for b in self.kb_flat(edit["payload"])],
            [b["callback_data"] for b in buy_buttons],
        )

        # /wallet → موجودی ۰ برای کاربر تازه + گزینه شارژ + بازگشت
        mark = self.mark()
        await self.feed_message("/wallet", uid, first_name="Newbie", username="newbie")
        wallet_sent = self.sent_since(mark)
        self.assertEqual(len(wallet_sent), 1)
        wallet_payload = wallet_sent[0]["payload"]
        self.assertIn("💰 موجودی فعلی کیف پول شما:", wallet_payload["text"])
        self.assertIn(config.format_toman(0), wallet_payload["text"])
        wallet_buttons = self.kb_flat(wallet_payload)
        self.assertEqual([b["callback_data"] for b in wallet_buttons], ["start_charge", "db:0"])
        # مقایسه با دکمه منو (callback قدیمی و dm)
        mark = self.mark()
        await self.feed_callback("menu_wallet", uid, first_name="Newbie")
        edit = self.last_method("EditMessageText")
        self.assertEqual(edit["payload"]["text"], wallet_payload["text"])
        self.assertEqual(
            [b["callback_data"] for b in self.kb_flat(edit["payload"])],
            [b["callback_data"] for b in wallet_buttons],
        )

        # /services برای کاربر بدون سرویس + alias قدیمی /servics
        empty_text = await menu_service.text("my_services_empty_text")
        mark = self.mark()
        await self.feed_message("/services", uid, first_name="Newbie")
        sent = self.sent_since(mark)
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["payload"]["text"], empty_text)
        self.assertEqual([b["callback_data"] for b in self.kb_flat(sent[0]["payload"])], ["db:0"])

        mark = self.mark()
        await self.feed_message("/servics", uid, first_name="Newbie")
        sent_alias = self.sent_since(mark)
        self.assertEqual(len(sent_alias), 1)
        self.assertEqual(sent_alias[0]["payload"]["text"], empty_text)
        self.assertEqual(
            [b["callback_data"] for b in self.kb_flat(sent_alias[0]["payload"])],
            ["db:0"],
        )
        # همان خروجی دکمه منو
        mark = self.mark()
        await self.feed_callback("menu_my_services", uid, first_name="Newbie")
        self.assertEqual(self.last_method("EditMessageText")["payload"]["text"], empty_text)

        # /support → همان گزینه منوی اصلی؛ قابل تغییر از پنل
        support_item = await db.get_menu_item_by_legacy_key("menu_support")
        self.assertIsNotNone(support_item)
        mark = self.mark()
        await self.feed_message("/support", uid, first_name="Newbie")
        support_sent = self.sent_since(mark)
        self.assertEqual(len(support_sent), 1)
        support_payload = support_sent[0]["payload"]
        self.assertIn(config.SUPPORT_USERNAME, support_payload["text"])
        self.assertEqual([b["callback_data"] for b in self.kb_flat(support_payload)], ["db:0"])
        mark = self.mark()
        await self.feed_callback(f"dm:{support_item['id']}", uid, first_name="Newbie")
        edit = self.last_method("EditMessageText")
        self.assertEqual(edit["payload"]["text"], support_payload["text"])
        self.assertEqual(
            [b["callback_data"] for b in self.kb_flat(edit["payload"])],
            [b["callback_data"] for b in self.kb_flat(support_payload)],
        )

        # تغییر متن/عنوان گزینه پشتیبانی از پنل بلافاصله در /support اعمال می‌شود
        await db.update_menu_item(
            support_item["id"],
            {"label": "🆘 پشتیبانی ویژه", "response_text": "پشتیبانی ویژه برای {first_name}"},
        )
        mark = self.mark()
        await self.feed_message("/support", uid, first_name="Sara")
        self.assertEqual(self.sent_since(mark)[0]["payload"]["text"], "پشتیبانی ویژه برای Sara")

    async def test_existing_user_services_wallet_and_buy_flow(self):
        uid = 6102
        await db.get_or_create_user(uid, "ali", "Ali")
        await db.update_balance(uid, 120000)
        plan = await db.get_plan("vol_30")
        old_tx_id = await db.create_transaction(uid, 90000, "purchase", "delivered", plan_key="vol_30")
        old_tx = await db.get_transaction(old_tx_id)

        # /services → سرویس موجود کاربر (همان خروجی دکمه منو)
        mark = self.mark()
        await self.feed_message("/services", uid, first_name="Ali", username="ali")
        services_text = self.sent_since(mark)[0]["payload"]["text"]
        self.assertIn(plan["title"], services_text)
        self.assertIn(config.format_toman(90000), services_text)
        self.assertIn(old_tx["created_at"][:10], services_text)
        mark = self.mark()
        await self.feed_callback("menu_my_services", uid, first_name="Ali")
        self.assertEqual(self.last_method("EditMessageText")["payload"]["text"], services_text)

        # /wallet → موجودی واقعی + دکمه شارژ → شروع جریان شارژ (FSM)
        mark = self.mark()
        await self.feed_message("/wallet", uid, first_name="Ali")
        wallet_text = self.sent_since(mark)[0]["payload"]["text"]
        self.assertIn(config.format_toman(120000), wallet_text)
        await self.feed_callback("start_charge", uid, first_name="Ali")
        self.assertEqual(await self.state_of(uid), WalletStates.waiting_receipt.state)
        self.assertEqual(
            self.last_method("EditMessageText")["payload"]["text"],
            await menu_service.text("charge_info_text"),
        )

        # /buy از وسط حالت شارژ → حالت پاک و جریان خرید کامل تا ثبت سفارش
        mark = self.mark()
        await self.feed_message("/buy", uid, first_name="Ali", username="ali")
        self.assertIsNone(await self.state_of(uid))
        self.assertEqual(
            self.sent_since(mark)[0]["payload"]["text"],
            "دسته بندی سرویس مورد نظرت رو انتخاب کن.",
        )
        vol_cat = await db.get_menu_item_by_type_key("plan_list", "volume")
        mark = self.mark()
        await self.feed_callback(f"dm:{vol_cat['id']}", uid, first_name="Ali")
        plan_buttons = self.kb_flat(self.last_method("EditMessageText")["payload"])
        self.assertIn("plan:vol_30", [b["callback_data"] for b in plan_buttons])

        mark = self.mark()
        await self.feed_callback("plan:vol_30", uid, first_name="Ali")
        summary = self.last_method("EditMessageText")["payload"]["text"]
        self.assertIn(plan["title"], summary)
        self.assertIn(config.format_toman(120000), summary)

        mark = self.mark()
        confirm = self.kb_flat(self.last_method("EditMessageText")["payload"])[0]["callback_data"]
        self.assertRegex(confirm, r"^confirm_buy:[0-9a-f]{32}$")
        await self.feed_callback(confirm, uid, first_name="Ali")
        purchase_edit = self.last_method("EditMessageText")
        user = await db.get_user(uid)
        # موجودی تا زمان تحویل موفق کسر نمی‌شود؛ فقط رزرو (هولد) می‌شود
        self.assertEqual(user["wallet_balance"], 120000)
        summary = await db.get_wallet_summary(uid)
        self.assertEqual(summary["held"], plan["price"])
        self.assertEqual(summary["available"], 120000 - plan["price"])
        rows = await db.get_user_transactions(uid, limit=10)
        new_purchases = [t for t in rows if t["type"] == "purchase" and t["id"] != old_tx_id]
        self.assertEqual(len(new_purchases), 1)
        self.assertEqual(new_purchases[0]["plan_key"], "vol_30")
        self.assertEqual(new_purchases[0]["status"], "awaiting_delivery")
        self.assertEqual(new_purchases[0]["payment_state"], "held")
        self.assertEqual(
            purchase_edit["payload"]["text"],
            await menu_service.text("purchase_success_text", tx_id=new_purchases[0]["id"]),
        )

    async def test_cancel_clears_state_shows_menu_and_preserves_orders(self):
        uid = 6103
        await db.get_or_create_user(uid, "sara", "Sara")
        await db.update_balance(uid, 50000)
        charge_tx = await db.create_transaction(
            uid, 0, "charge", "pending", receipt_photo_id="receipt_photo_123"
        )
        purchase_tx = await db.create_transaction(
            uid, 50000, "purchase", "awaiting_delivery", plan_key="vol_30"
        )
        before_charge = await db.get_transaction(charge_tx)
        before_purchase = await db.get_transaction(purchase_tx)

        # ورود به حالت انتظار فیش
        await self.feed_message("/wallet", uid, first_name="Sara")
        await self.feed_callback("start_charge", uid, first_name="Sara")
        self.assertEqual(await self.state_of(uid), WalletStates.waiting_receipt.state)

        # /cancel در میانه عملیات: پاک شدن state، پیام تایید، نمایش منوی اصلی
        mark = self.mark()
        await self.feed_message("/cancel", uid, first_name="Sara")
        self.assertIsNone(await self.state_of(uid))
        self.assertEqual(await self.data_of(uid), {})
        sent = [m["payload"] for m in self.sent_since(mark)]
        self.assertEqual(len(sent), 2)
        self.assertEqual(sent[0]["text"], await menu_service.text("cancel_done_text"))
        menu_text, _menu_kb = await menu_service.main_menu_view("Sara")
        self.assertEqual(sent[1]["text"], menu_text)
        main_callbacks = [b["callback_data"] for b in self.kb_flat(sent[1])]
        buy_item = await db.get_menu_item_by_legacy_key("menu_buy")
        self.assertIn(f"dm:{buy_item['id']}", main_callbacks)
        self.assertIn("menu_my_services", main_callbacks)
        self.assertNotIn(
            await menu_service.text("charge_invalid_receipt_text"),
            [s["text"] for s in sent],
        )

        # سفارش‌ها و پرداخت‌های ثبت‌شده دست‌نخورده باقی می‌مانند
        self.assertEqual(await db.get_transaction(charge_tx), before_charge)
        self.assertEqual(await db.get_transaction(purchase_tx), before_purchase)
        self.assertEqual(before_charge["status"], "pending")
        self.assertEqual(before_charge["receipt_photo_id"], "receipt_photo_123")
        self.assertEqual(before_purchase["status"], "awaiting_delivery")

        # /cancel وقتی هیچ عملیاتی در جریان نیست
        mark = self.mark()
        await self.feed_message("/cancel", uid, first_name="Sara")
        sent = [m["payload"] for m in self.sent_since(mark)]
        self.assertEqual(len(sent), 2)
        self.assertEqual(sent[0]["text"], await menu_service.text("cancel_none_text"))
        self.assertEqual(sent[1]["text"], menu_text)
        self.assertIsNone(await self.state_of(uid))

        # متن‌های تایید/عدم عملیات از پنل قابل ویرایش هستند
        await db.set_text("cancel_done_text", "✅ لغو سفارشی")
        await db.set_text("cancel_none_text", "ℹ️ چیزی برای لغو نیست")
        mark = self.mark()
        await self.feed_message("/cancel", uid, first_name="Sara")
        self.assertEqual(self.sent_since(mark)[0]["payload"]["text"], "ℹ️ چیزی برای لغو نیست")
        await self.feed_message("/wallet", uid, first_name="Sara")
        await self.feed_callback("start_charge", uid, first_name="Sara")
        mark = self.mark()
        await self.feed_message("/cancel", uid, first_name="Sara")
        self.assertEqual(self.sent_since(mark)[0]["payload"]["text"], "✅ لغو سفارشی")
        self.assertIsNone(await self.state_of(uid))

        # الگوی خواسته‌شده: /buy → /cancel → /buy دوباره
        buy_item = await db.get_menu_item_by_legacy_key("menu_buy")
        mark = self.mark()
        await self.feed_message("/buy", uid, first_name="Sara")
        self.assertEqual(self.sent_since(mark)[0]["payload"]["text"], buy_item["response_text"])
        self.assertIsNone(await self.state_of(uid))
        await self.feed_message("/cancel", uid, first_name="Sara")
        self.assertIsNone(await self.state_of(uid))
        mark = self.mark()
        await self.feed_message("/buy", uid, first_name="Sara")
        sent = [m["payload"] for m in self.sent_since(mark)]
        self.assertEqual(sent[0]["text"], buy_item["response_text"])
        self.assertIsNone(await self.state_of(uid))

        # همه دستورها از وسط حالت انتظار فیش کار می‌کنند و state را قطع می‌کنند
        expected_by_command = {
            "/buy": buy_item["response_text"],
            "/services": await menu_service.text("my_services_empty_text"),
            "/servics": await menu_service.text("my_services_empty_text"),
            "/support": await menu_service.text("support_text"),
        }
        wallet_item = await db.get_menu_item_by_legacy_key("menu_wallet")
        for command, expected_start in expected_by_command.items():
            await self.feed_message("/wallet", uid, first_name="Sara")
            await self.feed_callback("start_charge", uid, first_name="Sara")
            self.assertEqual(await self.state_of(uid), WalletStates.waiting_receipt.state)
            mark = self.mark()
            await self.feed_message(command, uid, first_name="Sara")
            self.assertIsNone(await self.state_of(uid), command)
            texts = [m["payload"]["text"] for m in self.sent_since(mark)]
            self.assertTrue(texts, command)
            self.assertNotIn(await menu_service.text("charge_invalid_receipt_text"), texts)
            self.assertEqual(texts[0], expected_start, command)
        # /wallet نیز از وسط حالت انتظار فیش
        await self.feed_message("/wallet", uid, first_name="Sara")
        await self.feed_callback("start_charge", uid, first_name="Sara")
        mark = self.mark()
        await self.feed_message("/wallet", uid, first_name="Sara")
        self.assertIsNone(await self.state_of(uid))
        wallet_text = self.sent_since(mark)[0]["payload"]["text"]
        self.assertIn("💰 موجودی فعلی کیف پول شما:", wallet_text)
        self.assertIn(config.format_toman(50000), wallet_text)
        self.assertEqual(
            [b["callback_data"] for b in self.kb_flat(self.sent_since(mark)[0]["payload"])],
            ["start_charge", "db:0"],
        )
        self.assertEqual(wallet_item["response_text"], "💰 موجودی فعلی کیف پول شما:\n\n{balance}")

    async def test_cancel_clears_admin_state_and_data(self):
        admin_id = 6199
        old_admin_ids = config.ADMIN_IDS
        import filters
        old_filter_ids = filters.ADMIN_IDS
        filters.ADMIN_IDS = [admin_id]
        try:
            ctx = self.fsm_context(admin_id)
            await ctx.set_state(AdminWalletManageStates.waiting_amount)
            await ctx.update_data(action="add", target_user_id=6103)
            self.assertEqual(await self.state_of(admin_id), AdminWalletManageStates.waiting_amount.state)

            mark = self.mark()
            await self.feed_message("/cancel", admin_id, first_name="Boss")
            self.assertIsNone(await self.state_of(admin_id))
            self.assertEqual(await self.data_of(admin_id), {})
            sent = [m["payload"]["text"] for m in self.sent_since(mark)]
            self.assertEqual(sent[0], await menu_service.text("cancel_done_text"))
            # نباید به‌عنوان ورودی مبلغ برای ادمین تفسیر شود
            self.assertNotEqual(sent[0], "لطفاً فقط عدد (مبلغ به تومان) ارسال کنید.")
        finally:
            config.ADMIN_IDS = old_admin_ids
            filters.ADMIN_IDS = old_filter_ids

    async def test_start_works_from_any_state(self):
        uid = 6104
        await db.get_or_create_user(uid, "startu", "Start")
        await self.feed_message("/wallet", uid, first_name="Start")
        await self.feed_callback("start_charge", uid, first_name="Start")
        self.assertEqual(await self.state_of(uid), WalletStates.waiting_receipt.state)

        mark = self.mark()
        await self.feed_message("/start", uid, first_name="Start")
        self.assertIsNone(await self.state_of(uid))
        sent = self.sent_since(mark)
        self.assertEqual(len(sent), 1)
        payload = sent[0]["payload"]
        self.assertTrue(payload["text"].startswith("👋 سلام Start عزیز، به ربات فروش VPN خوش آمدید!"))
        self.assertTrue(self.kb_flat(payload))
        self.assertNotIn(
            await menu_service.text("charge_invalid_receipt_text"),
            [m["payload"]["text"] for m in sent],
        )
        # /start مجدد در حالت عادی هم کار می‌کند
        mark = self.mark()
        await self.feed_message("/start", uid, first_name="Start")
        self.assertEqual(len(self.sent_since(mark)), 1)

    async def test_bot_commands_registration_and_texts(self):
        expected = [
            ("start", "شروع"),
            ("buy", "خرید"),
            ("services", "سرویس های من"),
            ("wallet", "کیف پول"),
            ("support", "پشتیبانی"),
            ("cancel", "لغو عملیات در حال انجام"),
        ]
        commands = await common_handlers.get_bot_commands()
        self.assertEqual([(c.command, c.description) for c in commands], expected)
        self.assertNotIn("servics", [c.command for c in commands])

        # توضیحات از متن‌های قابل ویرایش پنل خوانده می‌شوند
        await db.set_text("bot_command_buy_description", "خرید سرویس ویژه")
        commands2 = await common_handlers.get_bot_commands()
        self.assertEqual(
            next(c.description for c in commands2 if c.command == "buy"),
            "خرید سرویس ویژه",
        )

        mark = self.mark()
        await common_handlers.register_bot_commands(self.tg_bot)
        set_cmds = self.last_method("SetMyCommands")
        self.assertIsNotNone(set_cmds)
        self.assertGreaterEqual(len(self.calls_since(mark, "SetMyCommands")), 1)
        registered = [(c.command, c.description) for c in set_cmds["method"].commands]
        self.assertEqual(registered[0], ("start", "شروع"))
        self.assertEqual(registered[1], ("buy", "خرید سرویس ویژه"))
        self.assertEqual([c for c, _ in registered], ["start", "buy", "services", "wallet", "support", "cancel"])

    async def test_migration_tags_existing_support_item(self):
        # شبیه‌سازی دیتابیس قدیمی که گزینه پشتیبانی legacy_key نداشت
        uid = 6105
        await db.get_or_create_user(uid, "old", "Old")
        support_item = await db.get_menu_item_by_legacy_key("menu_support")
        self.assertIsNotNone(support_item)
        self.assertEqual(support_item["legacy_key"], "menu_support")
        # حتی اگر legacy_key پاک شود، resolve بر اساس عنوان/متن پیدا می‌کند
        import aiosqlite
        async with aiosqlite.connect(db.DB_NAME) as conn:
            await conn.execute("UPDATE menu_items SET legacy_key = NULL WHERE id = ?", (support_item["id"],))
            await conn.commit()
        from handlers.dynamic_handlers import find_support_menu_item
        found = await find_support_menu_item()
        self.assertIsNotNone(found)
        self.assertEqual(found["id"], support_item["id"])
        # اجرای دوباره init_db دوباره برچسب می‌زند (idempotent)
        await db.init_db()
        tagged = await db.get_menu_item_by_legacy_key("menu_support")
        self.assertIsNotNone(tagged)
        self.assertEqual(tagged["id"], support_item["id"])
        mark = self.mark()
        await self.feed_message("/support", uid, first_name="Old")
        self.assertEqual(len(self.sent_since(mark)), 1)


if __name__ == "__main__":
    unittest.main()

"""Exercise the actual routers with mock Telegram updates, not direct calls."""
import asyncio
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch

from aiogram.types import Chat, Message, PhotoSize, Update, User

import broadcast
import config
import database as db
import instant_delivery
import menu_service
import services
from handlers import user_handlers, wallet_handlers
from tests.test_new_features import ADMIN_ID, FeatureBotTestBase


class TelegramRegressionTests(FeatureBotTestBase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        await instant_delivery.save_settings({'enabled': False})
        await self.fsm_context(ADMIN_ID).clear()
        self.uid = 30688
        await self.start_user(self.uid, balance=500000)

    async def asyncTearDown(self):
        await self.fsm_context(ADMIN_ID).clear()
        await self.fsm_context(self.uid).clear()
        await super().asyncTearDown()

    async def send_update(self, uid, **fields):
        self.update_id += 1
        msg = Message(message_id=self.update_id, date=datetime.now(), chat=Chat(id=uid, type='private'),
                      from_user=User(id=uid, first_name='Sender', is_bot=False), **fields)
        await self.dp.feed_update(self.tg_bot, Update(update_id=self.update_id, message=msg))

    async def reply(self, prompt, text):
        original = Message(message_id=prompt, date=datetime.now(), chat=Chat(id=ADMIN_ID, type='private'),
                           from_user=User(id=self.tg_bot.id, first_name='Bot', is_bot=True), text='prompt')
        await self.send_update(ADMIN_ID, text=text, reply_to_message=original)

    def number_prompts(self):
        original = self.session.make_request
        ids = iter(range(500, 600))

        async def send(bot, method, **kwargs):
            value = await original(bot, method, **kwargs)
            if type(method).__name__ == 'SendMessage' and method.chat_id == ADMIN_ID:
                return SimpleNamespace(message_id=next(ids))
            return value

        return patch.object(self.session, 'make_request', send)

    async def test_old_button_cancelled_wrong_message_and_restart(self):
        uid = self.uid
        await db.create_discount_code('HALF', 'HALF', 50, 1, 1, None, None)
        await self.feed_callback('plan:vol_30', uid)
        old = self.confirmation_button()
        await self.feed_message('HALF', uid)
        discounted = self.confirmation_button()
        self.assertNotEqual(discounted, old)
        await self.feed_callback(old, uid)
        await self.feed_callback(discounted, uid, message_id=11)
        await self.feed_message('/cancel', uid)
        await self.feed_callback(discounted, uid)
        await self.feed_callback('confirm_buy:vol_30', uid)
        self.assertEqual(await db.get_user_transactions(uid), [])
        self.assertEqual((await db.list_discount_codes_with_stats())[0]['reserved_count'], 0)
        await self.feed_callback('plan:vol_30', uid)
        token = self.confirmation_button()
        await self.feed_callback(discounted, uid)
        self.assertEqual(await db.get_user_transactions(uid), [])
        await self.feed_callback(token, uid)
        await self.fsm_context(uid).clear()
        await self.feed_callback(token, uid)
        self.assertEqual(len(await db.get_user_transactions(uid)), 1)
        self.assertEqual((await db.get_wallet_summary(uid))['held'], 90000)
        await self.feed_message('/wallet', uid)
        text = self.last_method('SendMessage')['payload']['text']
        self.assertIn(config.format_toman(410000), text)
        self.assertIn(config.format_toman(90000), text)

    async def test_both_renewal_and_new_order_reject_changed_terms(self):
        uid = self.uid
        tx = await db.create_transaction(uid, 90000, 'purchase', 'delivered', plan_key='vol_30')
        await self.feed_callback(f'renew:{tx}', uid)
        renew = self.confirmation_button()
        await db.update_plan('vol_30', 'Higher price', 100000)
        await self.feed_callback(renew, uid)
        await self.feed_callback('plan:vol_30', uid)
        confirm = self.confirmation_button()
        await db.update_plan_full('vol_30', 'Higher price', 100000, 'volume', 5, None, 2)
        await self.feed_callback(confirm, uid)
        self.assertEqual(len(await db.get_user_transactions(uid)), 1)
        self.assertEqual((await db.get_wallet_summary(uid))['held'], 0)

    async def test_commands_cannot_complete_admin_actions(self):
        tx = await services.buy_plan(None, self.uid, 'vol_30')
        receipt = await db.create_transaction(self.uid, 0, 'charge', 'pending')
        for callback in (f'cfg:{tx}', f'refund_dec:reason:{tx}', f'charge:reject:{receipt}'):
            await self.feed_callback(callback, ADMIN_ID)
            await self.feed_message('/other', ADMIN_ID)
            await self.feed_message('/help', ADMIN_ID)
            self.assertIsNone(await self.state_of(ADMIN_ID))
            self.assertEqual((await db.get_transaction(tx))['status'], 'awaiting_delivery')
            self.assertEqual((await db.get_transaction(receipt))['status'], 'pending')
        self.assertEqual((await db.get_wallet_summary(self.uid))['balance'], 500000)

    async def test_latest_prompt_required_after_switching_receipt(self):
        first = await db.create_transaction(self.uid, 0, 'charge', 'pending')
        second = await db.create_transaction(self.uid, 0, 'charge', 'pending')
        with self.number_prompts():
            await self.feed_callback(f'charge:approve:{first}', ADMIN_ID)
            await self.feed_callback(f'charge:approve:{second}', ADMIN_ID)
            await self.reply(500, '30000')
            await self.feed_message('40000', ADMIN_ID)
            self.assertEqual((await db.get_transaction(first))['status'], 'pending')
            self.assertEqual((await db.get_transaction(second))['status'], 'pending')
            await self.reply(501, '55000')
        self.assertEqual((await db.get_transaction(second))['amount'], 55000)
        self.assertEqual((await db.get_wallet_summary(self.uid))['balance'], 555000)

    async def test_manual_delivery_cannot_switch_customers_on_reply(self):
        a, b = self.uid, self.uid + 1
        await self.start_user(b, balance=200000)
        first = await services.buy_plan(None, a, 'vol_30')
        second = await services.buy_plan(None, b, 'vol_30')
        mark = self.mark()
        with self.number_prompts():
            await self.feed_callback(f'cfg:{first}', ADMIN_ID)
            await self.feed_callback(f'cfg:{second}', ADMIN_ID)
            await self.reply(500, 'Config A')
            await self.feed_message('Unmatched', ADMIN_ID)
            self.assertFalse(any(m['payload']['chat_id'] in (a, b) for m in self.calls_since(mark, 'SendMessage')))
            await self.reply(501, 'Config B')
        self.assertEqual((await db.get_transaction(first))['status'], 'awaiting_delivery')
        self.assertEqual((await db.get_transaction(second))['status'], 'delivered')
        customer_messages = [m['payload'] for m in self.calls_since(mark, 'SendMessage')
                             if m['payload']['chat_id'] in (a, b)]
        self.assertEqual([m['chat_id'] for m in customer_messages], [b])
        self.assertIn('Config B', customer_messages[0]['text'])

    async def test_switched_refund_reason_checks_edited_message_id(self):
        first = await services.buy_plan(None, self.uid, 'vol_30')
        second = await services.buy_plan(None, self.uid, 'vol_30')
        for order, message_id in ((first, 130), (second, 140)):
            await self.feed_callback(f'refund_buy:{order}', ADMIN_ID, message_id=message_id)
            await self.feed_callback(f'refund_dec:reason:{order}', ADMIN_ID, message_id=message_id)
        await self.reply(130, 'First prompt')
        await self.feed_message('Unmatched', ADMIN_ID)
        self.assertEqual((await db.get_transaction(second))['status'], 'awaiting_delivery')
        await self.reply(140, 'Second prompt')
        self.assertEqual((await db.get_transaction(second))['refund_reason'], 'Second prompt')
        self.assertEqual((await db.get_transaction(first))['status'], 'awaiting_delivery')

    async def test_leaving_receipt_collection_does_not_forward_photos(self):
        await self.feed_callback('start_charge', self.uid)
        await self.feed_callback('db:0', self.uid)
        self.assertIsNone(await self.state_of(self.uid))
        with patch.object(wallet_handlers, 'ADMIN_IDS', [ADMIN_ID]):
            await self.send_update(self.uid, photo=[PhotoSize(file_id='photo', file_unique_id='id', width=40, height=40)])
        self.assertEqual(self.calls_since(0, 'SendPhoto'), [])
        self.assertEqual(await db.get_user_transactions(self.uid), [])

    async def test_commands_not_queued_as_broadcast_text(self):
        await self.feed_message('/broadcast', ADMIN_ID)
        await self.feed_callback('bc_aud:all', ADMIN_ID)
        await self.feed_message('/unknown', ADMIN_ID)
        self.assertNotIn('preview', await self.data_of(ADMIN_ID))
        await self.feed_message('/help', ADMIN_ID)
        self.assertIsNone(await self.state_of(ADMIN_ID))
        self.assertEqual(await db.list_broadcasts(), [])

    async def test_renewal_uses_last_applied_plan_then_manual_orders(self):
        a, b = [await db.create_transaction(self.uid, price, 'purchase', 'provisioned', plan_key=key)
                for key, price in (('vol_30', 90000), ('vol_40', 120000))]
        manual = await db.create_transaction(self.uid, 90000, 'purchase', 'delivered', plan_key='vol_30')
        for tx in (a, b):
            await db.get_or_create_service_record(tx, self.uid, 'same_account')
        for tx in (b, a):
            await db.update_service_record(tx, status='provisioned', applied=1)
        await self.feed_callback('menu_renew', self.uid)
        buttons = self.kb_flat(self.last_method('EditMessageText'))
        self.assertEqual([x['callback_data'] for x in buttons], [f'renew:{a}', f'renew:{manual}', 'back_to_main'])
        self.assertIn(config.format_toman(90000), buttons[0]['text'])

    async def test_preview_identifies_only_its_own_draft(self):
        async def draft(audience, text):
            await self.feed_message('/broadcast', ADMIN_ID)
            await self.feed_callback('bc_aud:' + audience, ADMIN_ID)
            await self.feed_message(text, ADMIN_ID)
            return [b['callback_data'] for b in self.kb_flat(self.last_method('SendMessage'))]
        old = await draft('all', 'First')
        new = await draft('no_service', 'Second')
        for action in old:
            await self.feed_callback(action, ADMIN_ID)
        self.assertEqual(await db.list_broadcasts(), [])
        await self.feed_callback(new[0], ADMIN_ID)
        await broadcast.manager.wait_for_idle()
        row, = await db.list_broadcasts()
        self.assertEqual((row['text'], row['audience']), ('Second', 'no_service'))

    async def test_registration_and_referral_threshold_are_atomic(self):
        uid = self.uid
        await asyncio.gather(*(db.get_or_create_user(801) for _ in range(6)))
        with patch.object(user_handlers, 'REFERRAL_BONUS_COUNT', 5):
            await asyncio.gather(*(self.feed_message(f'/start ref_{uid}', i) for i in range(802, 808)))
        self.assertEqual((await db.get_user(uid))['invite_count'], 1)
        rewards = [b['callback_data'] for m in self.calls_since(0, 'SendMessage') for b in self.kb_flat(m)
                   if b.get('callback_data', '').startswith('refcfg:')]
        self.assertEqual(len(rewards), 1)
        for _ in range(2):
            await self.feed_callback(rewards[0], ADMIN_ID)
            await self.feed_message('Prize', ADMIN_ID)
        self.assertEqual(sum('Prize' in text for text in self.texts_since(0)), 1)

    async def test_failed_reward_notification_does_not_block_start(self):
        original = self.session.make_request
        async def send(bot, method, **kwargs):
            if type(method).__name__ == 'SendMessage' and method.chat_id == ADMIN_ID:
                raise OSError('simulated unavailable')
            return await original(bot, method, **kwargs)
        with patch.object(user_handlers, 'REFERRAL_BONUS_COUNT', 1), patch.object(self.session, 'make_request', send):
            await self.feed_message(f'/start ref_{self.uid}', 900)
        self.assertIn('خوش آمدید', self.last_method('SendMessage')['payload']['text'])
        self.assertEqual(len(await db.pending_referral_rewards(900)), 1)
        await self.feed_message('/admin', ADMIN_ID)
        self.assertEqual(await db.pending_referral_rewards(900), [])

    async def test_failed_approval_keeps_retry_and_pending_refund_only_refunds(self):
        tx = await services.buy_plan(None, self.uid, 'vol_30')
        with self.number_prompts():
            await self.feed_callback(f'approve_buy:{tx}', ADMIN_ID)
        expected = [f'retry_buy:{tx}', f'refund_buy:{tx}']
        edits = self.calls_since(0, 'EditMessageText')
        self.assertEqual([b['callback_data'] for b in self.kb_flat(edits[-1])], expected)
        self.assertFalse(any(m['payload'].get('message_id') == 500 and not self.kb_flat(m) for m in edits))
        await db.update_transaction_status(tx, 'refund_pending')
        await self.feed_callback(f'refund_dec:cancel:{tx}', ADMIN_ID)
        self.assertEqual([b['callback_data'] for b in self.kb_flat(self.last_method('EditMessageText'))], [expected[1]])

    async def test_auto_status_not_reported_as_manual_review(self):
        for status, key in [('provisioned', 'purchase_instant_success_text'), ('failed', 'purchase_instant_pending_text')]:
            await self.feed_callback('plan:vol_30', self.uid)
            with patch.object(services, 'buy_plan_detailed', return_value={'tx_id': 34, 'duplicate': False, 'status': status}):
                await self.feed_callback(self.confirmation_button(), self.uid)
            self.assertEqual(self.last_method('EditMessageText')['payload']['text'], await menu_service.text(key, tx_id=34))

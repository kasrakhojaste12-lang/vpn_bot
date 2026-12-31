"""Interruptions, duplicate requests and external cleanup during order cancellation."""
import asyncio
import io
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import config
import database as db
import provisioning
import services
from scripts import refund_orders
from tests.test_auto_approval_and_refund import AutoRefundBase


class RefundRecoveryTests(AutoRefundBase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.uid = 57002
        await self.make_user(self.uid, 100000)

    async def order(self):
        return await services.buy_plan(self.rbot, self.uid, 'aa_plan')

    async def created_account(self, tx):
        name = self.panel_username(self.uid, tx)
        self.assertTrue(await db.claim_panel_username_candidate(name, self.uid, tx, kind="paid"))
        client = await provisioning.get_client()
        account = await client.create_user(name, data_limit=1024, expire=0)
        await db.get_or_create_service_record(tx, self.uid, name)
        await db.update_service_record(tx, status='provisioned', applied=1,
                                       panel_user_id=account['id'], action='create')
        await db.claim_transaction(tx, 'purchase', 'awaiting_delivery', 'failed')
        return name

    async def cli(self, **args):
        flags = dict(manual_delivered=None, manual_not_delivered=None,
                     refund=None, refund_all=False, confirm=False)
        with redirect_stdout(io.StringIO()):
            return await refund_orders._run(SimpleNamespace(**(flags | args)))

    async def test_legacy_template_upgrade_does_not_replace_admin_customizations(self):
        previous = (
            '↩️ سفارش شما قابل انجام نبود و مبلغ {amount} به کیف پول شما بازگردانده شد.\n\n'
            '💰 موجودی جدید کیف پول: {new_balance}\n'
            '🔢 شناسه سفارش: {tx_id}\n{reason_text}'
            'در صورت تمایل می‌توانید دوباره خرید خود را ثبت کنید.'
        )
        await db.set_text('purchase_refunded_text', previous)
        await db.set_text('admin_refund_done_text', 'custom {notification_status}')
        await db.init_db()
        self.assertIn('{refund_result}', await db.get_text('purchase_refunded_text'))
        self.assertEqual(await db.get_text('admin_refund_done_text'), 'custom {notification_status}')

    async def test_timeout_does_not_reopen_delivery(self):
        tx = await self.order()
        bot = SimpleNamespace(send_message=AsyncMock(side_effect=TimeoutError()))
        with self.assertRaises(services.ServiceError):
            await services.deliver_config(bot, tx, 'config')
        self.assertEqual((await db.get_transaction(tx))['status'], 'delivery_uncertain')
        self.assertEqual((await db.get_wallet_summary(self.uid))['held'], 50000)

    async def test_cancelled_send_is_quarantined_then_reconciled_without_resend(self):
        tx = await self.order()
        bot = SimpleNamespace(send_message=AsyncMock(side_effect=asyncio.CancelledError()))
        with self.assertRaises(asyncio.CancelledError):
            await services.deliver_config(bot, tx, 'config')
        self.assertEqual((await db.get_transaction(tx))['status'], 'delivery_uncertain')
        self.assertEqual((await db.get_wallet_summary(self.uid))['held'], 50000)
        with self.assertRaises(services.RefundError):
            await services.refund_order_to_wallet(self.rbot, tx)
        with self.assertRaises(services.ServiceError):
            await services.deliver_config(bot, tx, 'duplicate')
        self.assertEqual(await self.cli(manual_delivered=tx), 2)
        self.assertEqual(await self.cli(manual_delivered=tx, confirm=True), 0)
        self.assertEqual(await self.cli(manual_delivered=tx, confirm=True), 1)
        self.assertEqual((await db.get_transaction(tx))['status'], 'delivered')
        self.assertEqual((await db.get_wallet_summary(self.uid))['balance'], 50000)
        self.assertEqual(bot.send_message.await_count, 1)

    async def test_restart_recovers_old_and_new_interruptions_not_paid_orders(self):
        old, new = await self.order(), await self.order()
        await db.claim_transaction(old, 'purchase', 'awaiting_delivery', 'delivered')
        self.assertTrue(await db.claim_manual_delivery(new))
        paid = await db.create_transaction(self.uid, 50000, 'purchase', 'delivered', plan_key='aa_plan')
        self.assertEqual(await db.recover_interrupted_manual_deliveries(), 2)
        self.assertEqual(await db.recover_interrupted_manual_deliveries(), 0)
        self.assertEqual((await db.get_transaction(paid))['status'], 'delivered')
        for tx in (old, new):
            self.assertEqual(await self.cli(manual_not_delivered=tx, confirm=True), 0)
            self.assertEqual((await db.get_transaction(tx))['status'], 'awaiting_delivery')
        self.assertEqual((await db.get_wallet_summary(self.uid))['held'], 100000)

    async def test_payment_error_after_send_never_reopens_a_send(self):
        tx = await self.order()
        with patch.object(db, 'finalize_order_payment', return_value={'ok': False}):
            with self.assertRaises(services.ServiceError):
                await services.deliver_config(self.rbot, tx, 'config')
        self.assertEqual((await db.get_transaction(tx))['status'], 'delivery_uncertain')
        self.assertTrue(await db.reconcile_manual_delivery(tx, True))
        self.assertEqual((await db.get_wallet_summary(self.uid))['balance'], 50000)

    async def test_all_refund_paths_refuse_processing_and_ambiguous_orders(self):
        for status in ('approved', 'delivering', 'delivery_uncertain', 'failed'):
            tx = await db.create_transaction(self.uid, 50000, 'purchase', status, plan_key='aa_plan')
            if status == 'failed':
                await db.get_or_create_service_record(tx, self.uid, self.panel_username(self.uid, tx))
                await db.update_service_record(tx, status='uncertain')
            self.assertNotIn(tx, [r['id'] for r in await db.find_refund_candidates()])
            self.assertFalse((await db.refund_purchase_order(tx))['ok'])
            self.assertFalse((await db.refund_order_to_wallet(tx))['ok'])
            self.assertEqual(await self.cli(refund=[tx], confirm=True), 1)
        self.assertEqual((await db.get_wallet_summary(self.uid))['balance'], 100000)

    async def test_shared_account_is_never_disabled_or_offered_for_refund(self):
        tx = await db.create_transaction(self.uid, 50000, 'purchase', 'awaiting_delivery', plan_key='aa_plan')
        name = await self.created_account(tx)
        later = await db.create_transaction(self.uid, 50000, 'purchase', 'provisioned', plan_key='aa_plan')
        await db.get_or_create_service_record(later, self.uid, name)
        await db.update_service_record(later, applied=1, action='extend', status='provisioned')
        self.assertNotIn(tx, [r['id'] for r in await db.find_refund_candidates()])
        with self.assertRaises(services.RefundError) as raised:
            await services.refund_order_to_wallet(self.rbot, tx)
        self.assertEqual(raised.exception.code, 'reconciliation_required')
        self.assertEqual(self.state.users[name]['status'], 'active')
        self.assertEqual((await db.get_wallet_summary(self.uid))['balance'], 100000)

    async def test_cleanup_interruption_blocks_processing_until_verified_retry(self):
        tx = await self.order()
        name = await self.created_account(tx)
        self.state.outage = True
        with self.assertRaises(services.RefundError) as raised:
            await services.refund_order_to_wallet(self.rbot, tx)
        self.assertEqual(raised.exception.code, 'panel_cleanup_failed')
        self.assertEqual((await db.get_transaction(tx))['status'], 'refund_pending')
        self.assertEqual((await db.get_wallet_summary(self.uid))['held'], 50000)
        self.assertFalse(await db.claim_manual_delivery(tx))
        self.assertFalse((await db.claim_purchase_for_approval(tx))['ok'])
        self.assertFalse((await db.refund_purchase_order(tx))['ok'])
        self.state.outage = False
        self.assertEqual(await self.cli(refund=[tx], confirm=True), 0)
        self.assertEqual(self.state.users[name]['status'], 'disabled')
        wallet = await db.get_wallet_summary(self.uid)
        self.assertEqual((wallet['held'], wallet['balance']), (0, 100000))

    async def test_no_refund_when_already_released_and_failed_notice_is_visible(self):
        tx = await self.order()
        self.assertTrue((await db.claim_purchase_for_approval(tx))['ok'])
        self.assertTrue(await db.fail_provisioning(tx, 'outage', 1, 0))
        result = await services.refund_order_to_wallet(self.rbot, tx)
        self.assertEqual((result['credited'], result['released_amount'], result['refunded_amount']), (0, 0, 0))
        self.assertNotIn(config.format_toman(50000), (await self.customer_messages(self.uid))[-1]['text'])
        self.assertNotIn('بازگردانده شد', (await self.customer_messages(self.uid))[-1]['text'])
        tx = await self.order()
        with patch.object(self.rbot, 'send_message', side_effect=RuntimeError('blocked')):
            result = await services.refund_order_to_wallet(self.rbot, tx)
        self.assertFalse(result['customer_notified'])
        self.assertIn('ارسال نشد', result['admin_text'])
        self.assertIn('ارسال نشد', self.rbot.edits[-1]['text'])
        self.assertEqual(result['credited'], 0)
        self.assertEqual(result['released_amount'], 50000)

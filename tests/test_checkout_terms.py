"""Checkout terms and database upgrades, without a real bot or panel."""
import asyncio
import os
import runpy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import aiosqlite

import config
import database as db
import discounts
import instant_delivery
import services


class CheckoutTermsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.object(db, 'DB_NAME', str(Path(tmp.name) / 'shop.db')))
        await db.init_db()
        await instant_delivery.save_settings({'enabled': False})
        await db.register_new_user(77)
        await db.credit_wallet(77, 500000)
        self.plan = await db.get_plan('vol_30')

    async def reserve(self):
        self.code = await db.create_discount_code('HALF', 'HALF', 50, 1, 1, None, ['vol_30'])
        return (await discounts.apply_discount(77, 'HALF', self.plan))['discount']

    async def test_cancel_racing_checkout_can_never_lose_a_committed_order(self):
        key = 'race'
        placed, cancelled = await asyncio.gather(
            db.create_purchase_order_with_hold(77, 'vol_30', 90000, idempotency_key=key),
            db.abandon_checkout(77, key),
        )
        if cancelled:
            self.assertEqual(placed['tx_id'], cancelled['id'])
            self.assertEqual(cancelled['status'], 'awaiting_delivery')
            self.assertEqual((await db.get_wallet_summary(77))['held'], 90000)
        else:
            self.assertEqual(placed['error'], 'cancelled')
            self.assertEqual((await db.get_wallet_summary(77))['held'], 0)

    async def test_abandoned_key_stays_cancelled_after_restart(self):
        token = 'abandon'
        self.assertIsNone(await db.abandon_checkout(77, token))
        await db.init_db()
        for coupon in (None, await self.reserve()):
            with self.assertRaisesRegex(services.ServiceError, 'لغو'):
                await services.buy_plan(None, 77, 'vol_30', discount=coupon, idempotency_key=token)
        self.assertEqual(await db.get_user_transactions(77), [])
        await db.register_new_user(78)
        await db.credit_wallet(78, 90000)
        tx_id = await services.buy_plan(None, 78, 'vol_30', idempotency_key=token)
        self.assertEqual((await db.abandon_checkout(78, token))['id'], tx_id)

    async def test_plain_price_change_requires_a_new_confirmation(self):
        await db.update_plan('vol_30', 'New price', 140000)
        with self.assertRaises(services.ServiceError):
            await services.buy_plan_detailed(None, 77, 'vol_30', expected_amount=90000)
        self.assertEqual(await db.get_user_transactions(77), [])
        self.assertEqual((await db.get_wallet_summary(77))['held'], 0)

    async def test_same_price_smaller_plan_requires_a_new_confirmation(self):
        await db.update_plan_full('vol_30', self.plan['title'], 90000, 'volume', 5, None, 2)
        with self.assertRaises(services.ServiceError):
            await services.buy_plan_detailed(None, 77, 'vol_30', expected_amount=90000,
                                              expected_plan=self.plan)
        self.assertEqual(await db.get_user_transactions(77), [])

    async def test_changed_discount_price_and_new_restrictions_rejected(self):
        discount = await self.reserve()
        for update, error in [({'percent': 10}, 'invalid_redemption'),
                              ({'allowed_plans': ['vol_40']}, 'plan')]:
            await db.update_discount_code(self.code, update)
            with self.assertRaises(services.DiscountError) as raised:
                await services.buy_plan_detailed(None, 77, 'vol_30', discount=discount,
                                                 expected_amount=discount['final_amount'])
            self.assertEqual(raised.exception.error_code, error)
            row = await db.get_discount_redemption(discount['redemption_id'])
            self.assertEqual(row['status'], 'released')
            if error == 'invalid_redemption':
                discount = (await discounts.apply_discount(77, 'HALF', self.plan))['discount']
        self.assertEqual(await db.get_user_transactions(77), [])

    async def test_preview_uses_checkout_policy_without_reserving(self):
        await db.create_discount_code('ONE', 'ONE', 35, 1, 1, None, ['vol_30'])
        for _ in range(2):
            self.assertEqual(await db.preview_discount('ONE', 77, 'vol_30', 1),
                             {'ok': True, 'percent': 35})
        self.assertEqual((await db.preview_discount('ONE', 77, 'vol_40', 1))['error'], 'plan')
        self.assertTrue((await discounts.apply_discount(77, 'ONE', self.plan))['ok'])
        self.assertEqual((await db.preview_discount('ONE', 78, 'vol_30', 1))['error'], 'limit')

    async def test_expired_discount_has_a_free_slot_and_gets_a_new_reservation(self):
        old = await self.reserve()
        async with aiosqlite.connect(db.DB_NAME) as conn:
            await conn.execute("UPDATE discount_redemptions SET created_at=datetime('now', '-31 minutes')")
            await conn.commit()
        stats, = await db.list_discount_codes_with_stats()
        self.assertEqual((stats['reserved_count'], stats['remaining_uses']), (0, 1))
        result = await discounts.apply_discount(77, 'HALF', self.plan, old)
        self.assertFalse(result['already'])
        self.assertNotEqual(old['redemption_id'], result['discount']['redemption_id'])
        await services.buy_plan_detailed(None, 77, 'vol_30', discount=result['discount'], expected_amount=45000)
        self.assertEqual((await db.get_wallet_summary(77))['held'], 45000)

    async def test_open_orders_survive_change_and_deletion_without_changing_terms(self):
        discount = await self.reserve()
        a = await services.buy_plan(None, 77, 'vol_30', idempotency_key='order-a')
        b = await services.buy_plan(None, 77, 'vol_30', discount=discount)
        await db.update_plan_full('vol_30', 'Not the original', 200, 'volume', 5, None, 2)
        with self.assertRaises(ValueError):
            await db.delete_plan('vol_30')
        await db.update_discount_code(self.code, {'allowed_plans': []})
        self.assertTrue(await db.delete_plan('vol_30'))
        await db.init_db()
        duplicate = await services.buy_plan_detailed(None, 77, 'vol_30', idempotency_key='order-a')
        self.assertTrue(duplicate['duplicate'])
        self.assertEqual(duplicate['tx_id'], a)
        for order in (a, b):
            self.assertEqual(await db.get_order_plan(await db.get_transaction(order)), self.plan)
        rows, _ = await db.list_transactions('purchase', None, 10, 0)
        self.assertEqual([r['plan_title'] for r in rows], [self.plan['title']] * 2)

    async def test_legacy_backfill_never_guesses_terms_from_reused_key(self):
        tx = await services.buy_plan(None, 77, 'vol_30')
        missing = await services.buy_plan(None, 77, 'vol_40')
        async with aiosqlite.connect(db.DB_NAME) as conn:
            await conn.execute('UPDATE transactions SET plan_snapshot=NULL')
            await conn.execute("DELETE FROM plans WHERE plan_key='vol_40'")
            await conn.commit()
        await db.init_db()
        await db.update_plan('vol_30', 'Replacement', 1)
        await db.create_plan('vol_40', 'Replacement', 1, 'volume', 1, None, 1)
        await db.init_db()
        self.assertEqual(await db.get_order_plan(await db.get_transaction(tx)), self.plan)
        self.assertIsNone(await db.get_order_plan(await db.get_transaction(missing)))

    async def test_restarts_respect_an_empty_catalog_and_trial_menu_edits(self):
        for plan in await db.list_plans():
            await db.delete_plan(plan['plan_key'])
        trial = await db.get_menu_item_by_type_key('builtin', 'get_trial')
        wallet = await db.get_menu_item_by_legacy_key('menu_wallet')
        await db.update_menu_item(trial['id'], {'parent_id': wallet['id']})
        await db.init_db()
        self.assertEqual(await db.list_plans(), [])
        self.assertEqual([i['parent_id'] for i in await db.get_all_menu_items()
                          if i['action_key'] == 'get_trial'], [wallet['id']])
        await db.delete_menu_item(trial['id'])
        await db.init_db()
        self.assertIsNone(await db.get_menu_item_by_type_key('builtin', 'get_trial'))


class StartupTests(unittest.IsolatedAsyncioTestCase):
    async def test_startup_keeps_offline_updates_and_recovers_before_polling(self):
        import main
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.object(db, 'DB_NAME', str(Path(tmp.name) / 'startup.db')))
        await db.init_db()
        await db.register_new_user(77)
        tx = await db.create_transaction(77, 90000, 'purchase', 'delivering', plan_key='vol_30')
        bot = AsyncMock()
        dispatcher = MagicMock()

        async def check_startup(_bot):
            self.assertEqual((await db.get_transaction(tx))['status'], 'delivery_uncertain')
            bot.delete_webhook.assert_awaited_once_with(drop_pending_updates=False)

        dispatcher.start_polling = AsyncMock(side_effect=check_startup)
        self.enterContext(patch.object(main, 'BOT_TOKEN', 'mock'))
        self.enterContext(patch.object(main, 'Bot', return_value=bot))
        self.enterContext(patch.object(main, 'Dispatcher', return_value=dispatcher))
        self.enterContext(patch.multiple(config, WEBAPP_URL='', ADMIN_PANEL_ENABLED=False,
                                         SERVICE_NOTIFY_INTERVAL_MINUTES=0, PANEL_RETRY_INTERVAL_SECONDS=0))
        await main.main()
        dispatcher.start_polling.assert_awaited_once_with(bot)


class ConfigurationTests(unittest.TestCase):
    def test_notification_overrides_include_zero(self):
        values = {'SERVICE_NOTIFY_INTERVAL_MINUTES': '0', 'SERVICE_NOTIFY_BATCH_SIZE': '13',
                  'SERVICE_NOTIFY_BATCH_DELAY_SECONDS': '0', 'SERVICE_NOTIFY_SEND_DELAY_SECONDS': '0.125'}
        with patch.dict(os.environ, values):
            settings = runpy.run_path(config.__file__)
        self.assertEqual([settings[k] for k in values], [0, 13, 0, 0.125])

"""Mini App quote, retry, receipt and service display regressions."""
import asyncio
import shutil
import subprocess
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiohttp import FormData

import config
import database as db
import instant_delivery
import services
import webapp
from tests.test_admin_panel import BasePanelTest


class MiniAppTests(BasePanelTest):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.uid = 71223
        self.enterContext(patch.object(webapp, 'validate_init_data', return_value={'id': self.uid}))
        await db.register_new_user(self.uid)
        await db.credit_wallet(self.uid, 200000)
        await instant_delivery.save_settings({'enabled': False})

    async def quote(self, key='web-buy:1', **values):
        body = {'idempotency_key': key, **values}
        response = await self.client.post('/api/quote', json=body)
        self.assertEqual(response.status, 200, await response.text())
        return {**body, **await response.json()}

    async def test_stale_and_missing_quotes_cannot_create_orders(self):
        body = await self.quote(plan_key='vol_30')
        await db.update_plan_full('vol_30', 'Another plan', 90000, 'volume', 1, None, 2)
        response = await self.client.post('/api/buy', json=body)
        self.assertEqual(response.status, 409)
        response = await self.client.post('/api/buy', json={'plan_key': 'vol_30', 'idempotency_key': 'test'})
        self.assertEqual(response.status, 409)
        self.assertEqual(await db.get_user_transactions(self.uid), [])

    async def test_coupon_preview_never_reserves_and_failed_checkout_releases(self):
        code = await db.create_discount_code('SAVE', 'SAVE', 50, 1, 1, None, None)
        body = await self.quote(plan_key='vol_30', discount_code='save')
        self.assertEqual(body['expected_amount'], 45000)
        self.assertEqual(await db.list_discount_redemptions(code), [])
        await db.update_discount_code(code, {'percent': 10})
        response = await self.client.post('/api/buy', json=body)
        self.assertEqual(response.status, 400)
        self.assertEqual((await db.get_wallet_summary(self.uid))['held'], 0)
        self.assertEqual((await db.list_discount_codes_with_stats())[0]['remaining_uses'], 1)

    async def test_abandonment_blocks_delayed_submits_but_never_refunds(self):
        original = await db.create_transaction(self.uid, 90000, 'purchase', 'delivered', plan_key='vol_30')
        body = await self.quote(key='web-renew:first', tx_id=original)
        self.assertFalse((await (await self.client.post('/api/order-status', json=body)).json())['ok'])
        self.assertTrue((await (await self.client.post('/api/abandon-order', json=body)).json())['abandoned'])
        self.assertEqual((await self.client.post('/api/renew', json=body)).status, 400)
        self.assertEqual((await db.get_wallet_summary(self.uid))['held'], 0)
        body['idempotency_key'] = 'web-renew:next'
        placed = await (await self.client.post('/api/renew', json=body)).json()
        await db.delete_plan('vol_30')
        for path in ('/api/abandon-order', '/api/order-status', '/api/renew'):
            recovered = await (await self.client.post(path, json=body)).json()
            self.assertTrue(recovered['duplicate'])
            self.assertEqual(recovered['tx_id'], placed['tx_id'])
            self.assertEqual(recovered['uid'], self.uid)
            self.assertEqual(recovered['idempotency_key'], body['idempotency_key'])
        wallet = await (await self.client.get('/api/me')).json()
        self.assertEqual((wallet['balance'], wallet['held'], wallet['total_balance']), (110000, 90000, 200000))

    async def test_renewal_key_is_bound_to_the_source_even_for_identical_manual_plans(self):
        first, second, other = [await db.create_transaction(
            self.uid, price, 'purchase', 'delivered', plan_key=plan)
            for plan, price in [('vol_30', 90000), ('vol_30', 90000), ('vol_40', 120000)]]
        original = await self.quote(key='web-renew:same', tx_id=first)
        placed = await (await self.client.post('/api/renew', json=original)).json()
        for source in (second, other, True):
            response = await self.client.post('/api/renew', json={**original, 'tx_id': source})
            self.assertEqual(response.status, 409)
            self.assertEqual((await response.json())['error'], 'invalid_intent')
        await db.update_plan('vol_30', 'Later offer', 5000)
        retry = await (await self.client.post('/api/renew', json=original)).json()
        self.assertTrue(retry['duplicate'])
        self.assertEqual(retry['tx_id'], placed['tx_id'])
        self.assertEqual((await db.get_wallet_summary(self.uid))['held'], 90000)

    async def test_mixed_intents_racing_for_one_key_reserve_only_once(self):
        first, second = [await db.create_transaction(self.uid, 90000, 'purchase', 'delivered',
                                                      plan_key='vol_30') for _ in range(2)]
        requests = [('/api/renew', await self.quote(tx_id=first)),
                    ('/api/renew', await self.quote(tx_id=second)),
                    ('/api/buy', await self.quote(plan_key='vol_30'))]
        # Force all contenders past the optimistic pre-check before any DB writer wins.
        barrier = asyncio.Barrier(len(requests))
        original = db.get_transaction_by_idempotency_key

        async def simultaneous_lookup(*args):
            row = await original(*args)
            await asyncio.wait_for(barrier.wait(), 5)
            return row

        with patch.object(db, 'get_transaction_by_idempotency_key', simultaneous_lookup):
            responses = await asyncio.gather(*(self.client.post(path, json=body) for path, body in requests))
        self.assertCountEqual([r.status for r in responses], [200, 409, 409])
        winner = next(i for i, r in enumerate(responses) if r.status == 200)
        row = await original(self.uid, 'web-buy:1')
        self.assertEqual(row['renewal_source_id'], requests[winner][1].get('tx_id'))
        self.assertEqual((await db.get_wallet_summary(self.uid))['held'], 90000)
        self.assertEqual(len(await db.get_user_transactions(self.uid)), 3)
        await services.deliver_config(self.fake_bot, row['id'], 'test delivery')
        for i, (path, body) in enumerate(requests):
            retry = await self.client.post(path, json=body)
            self.assertEqual(retry.status, 200 if i == winner else 409)
        ledger, _ = await db.list_wallet_ledger(self.uid)
        self.assertEqual([r['amount'] for r in ledger if r['type'] == 'purchase_charge'], [-90000])

    async def test_spent_coupon_fallback_does_not_return_an_unrelated_purchase(self):
        cid = await db.create_discount_code('HALF', 'HALF', 50, 1, 1, None, None)
        original = await self.quote(plan_key='vol_30', discount_code='half')
        placed = await (await self.client.post('/api/buy', json=original)).json()
        for changed in ('', 'another'):
            response = await self.client.post('/api/buy', json={**original, 'discount_code': changed})
            self.assertEqual(response.status, 409)
        lookup = db.get_transaction_by_idempotency_key
        existing = await lookup(self.uid, original['idempotency_key'])
        # Hide the first read to simulate a competing commit during discount validation.
        with patch.object(db, 'get_transaction_by_idempotency_key', side_effect=[None, existing]):
            response = await self.client.post('/api/buy', json={**original, 'discount_code': 'another'})
            self.assertEqual(response.status, 409)
        await db.delete_discount_code(cid)
        await db.delete_plan('vol_30')
        retry = await (await self.client.post('/api/buy', json={**original, 'discount_code': ' HALF '})).json()
        self.assertTrue(retry['duplicate'])
        self.assertEqual(retry['tx_id'], placed['tx_id'])
        self.assertEqual((await db.get_wallet_summary(self.uid))['held'], 45000)

    async def test_receipt_must_be_saved_before_acknowledgment(self):
        def upload():
            data = FormData()
            data.add_field('receipt', b'receipt', filename='image.jpg', content_type='image/jpeg')
            return self.client.post('/api/charge', data=data)

        self.enterContext(patch.object(config, 'ADMIN_IDS', [888]))
        self.fake_bot.send_photo = AsyncMock(side_effect=OSError('unavailable'))
        self.assertEqual((await upload()).status, 503)
        self.assertEqual(await db.get_user_transactions(self.uid), [])
        self.fake_bot.send_photo = AsyncMock(return_value=SimpleNamespace(
            message_id=15, photo=[SimpleNamespace(file_id='photo-id')]))
        self.fake_bot.edit_message_caption = AsyncMock()
        response = await upload()
        self.assertEqual(response.status, 200)
        receipt = await db.get_transaction((await response.json())['tx_id'])
        self.assertEqual((receipt['status'], receipt['receipt_photo_id']), ('pending', 'photo-id'))
        self.fake_bot.edit_message_caption.assert_awaited_once()

    async def test_topups_must_be_whole_positive_toman(self):
        self.enterContext(patch.object(webapp, 'ADMIN_IDS', [self.uid]))
        tx_id = await db.create_transaction(self.uid, 0, 'charge', 'pending', receipt_photo_id='photo')
        for amount in (True, 123.4, '123.4', 0, 10**12 + 1):
            response = await self.client.post('/api/admin/approve', json={'tx_id': tx_id, 'amount': amount})
            self.assertEqual(response.status, 400)
        self.assertEqual((await db.get_transaction(tx_id))['status'], 'pending')

    async def test_services_are_not_purchase_history(self):
        for status in ('provisioned', 'provisioned', 'failed'):
            tx = await db.create_transaction(self.uid, 0, 'purchase', status, plan_key='vol_30')
            await db.get_or_create_service_record(tx, self.uid, 'same-service')
            await db.update_service_record(tx, status='provisioned', applied=1, expire_at=int(time.time()) - 1)
        await db.create_transaction(self.uid, 0, 'purchase', 'delivered', plan_key='vol_40')
        await db.claim_trial_slot(self.uid, 1024, 5, 2)
        await db.mark_trial_active(self.uid, subscription_url='https://example.invalid/sub',
                                   config_links=[], expire_at=int(time.time()) + 600, delivered=True)
        services = (await (await self.client.get('/api/services')).json())['services']
        self.assertCountEqual([row['kind'] for row in services], ['manual', 'trial', 'paid'])
        self.assertEqual(next(row['status'] for row in services if row['kind'] == 'paid'), 'expired')
        self.assertFalse(next(row['renewable'] for row in services if row['kind'] == 'trial'))
        history = (await (await self.client.get('/api/transactions')).json())['transactions']
        self.assertTrue(all(row['amount_text'] == config.format_toman(0) for row in history))


class CheckoutClientTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'requires Node for the Mini App client test')
    def test_interrupted_renewal_reload_and_refresh_failure(self):
        subprocess.run(['node', str(Path(__file__).with_name('miniapp_checkout.js'))], check=True, timeout=15)

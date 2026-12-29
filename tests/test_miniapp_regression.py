"""Mini App quote, retry, receipt and service display regressions."""
import asyncio
import io
import re
import shutil
import subprocess
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiogram.exceptions import TelegramBadRequest
from aiohttp import FormData, web
from aiohttp.test_utils import TestServer

import client_apps
import config
import custom_volume
import database as db
import instant_delivery
import services
import trial
import webapp
from tests.mock_pasarguard import MockPasarguardServer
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

    async def test_custom_volume_price_and_range_come_from_the_server(self):
        order = {'plan_key': 'custom_volume', 'volume_gb': 40}
        for volume in (9, 501, 40.0, '40', True, None):
            response = await self.client.post('/api/quote', json={**order, 'volume_gb': volume})
            self.assertEqual(response.status, 400, volume)
        body = await self.quote(**order)
        self.assertEqual(body['expected_amount'], 40 * 3500)
        for change, status in (({'expected_amount': 1}, 400), ({'volume_gb': 41}, 409)):
            response = await self.client.post('/api/buy', json={**body, **change})
            self.assertEqual(response.status, status)
        self.assertEqual(await db.get_user_transactions(self.uid), [])
        placed = await (await self.client.post('/api/buy', json=body)).json()
        tx = await db.get_transaction(placed['tx_id'])
        self.assertEqual((tx['volume_gb'], tx['amount']), (40, 140000))
        replay = await self.client.post('/api/buy', json={**body, 'volume_gb': 41})
        self.assertEqual((replay.status, (await replay.json())['error']), (409, 'invalid_intent'))
        self.assertTrue((await (await self.client.post('/api/buy', json=body)).json())['duplicate'])
        await custom_volume.save_settings({'enabled': False})
        self.assertIsNone((await (await self.client.get('/api/plans')).json())['custom'])
        self.assertEqual((await self.client.post('/api/quote', json=order)).status, 400)

    async def test_trial_and_usage_reach_the_client(self):
        panel = await MockPasarguardServer().start()
        self.addAsyncCleanup(panel.stop)
        config.PANEL_URL, config.PANEL_API_KEY = panel.url, panel.state.api_key
        config.PANEL_GROUP_IDS = [1]
        data = await (await self.client.get('/api/services')).json()
        self.assertEqual((data['services'], data['preparing']), ([], 0))
        self.assertEqual(data['trial'], {'bytes': 2**30, 'hours': 5})
        self.assertEqual((await self.client.post('/api/trial')).status, 200)
        account = next(iter(panel.state.users.values()))
        account['used_traffic'] = 1000
        await db.create_transaction(self.uid, 0, 'purchase', 'awaiting_delivery', plan_key='vol_30')
        data = await (await self.client.get('/api/services')).json()
        service, = data['services']
        self.assertEqual((service['used'], service['total']), (1000, 2**30))
        self.assertTrue(service['url'].startswith('http'))
        self.assertEqual((data['trial'], data['preparing']), (None, 1))
        again = await self.client.post('/api/trial')
        self.assertEqual((again.status, (await again.json())['error']), (409, 'trial_already_used'))
        panel.state.users.clear()
        service, = (await (await self.client.get('/api/services')).json())['services']
        self.assertEqual((service['status'], service['url']), ('deleted', ''))
        await trial.save_settings({'enabled': False})
        self.assertIsNone((await (await self.client.get('/api/services')).json())['trial'])

    async def panel_with_services(self):
        panel = await MockPasarguardServer().start()
        self.addAsyncCleanup(panel.stop)
        config.PANEL_URL, config.PANEL_API_KEY = panel.url, panel.state.api_key
        config.PANEL_GROUP_IDS = [1]
        await instant_delivery.save_settings({'enabled': True})
        await db.credit_wallet(self.uid, 1000000)
        return panel.state.users

    async def buy(self, key, **values):
        body = {**await self.quote(key=key, plan_key='vol_30', discount_code=values.pop('discount_code', '')), **values}
        response = await self.client.post('/api/buy', json=body)
        return body, response.status, await response.json()

    async def test_a_purchase_goes_to_the_service_the_customer_chose(self):
        users = await self.panel_with_services()
        await db.create_discount_code('HALF', 'HALF', 50, None, 9, None, None)
        gb = lambda: {name: user['data_limit'] // 2**30 for name, user in users.items()}
        self.assertEqual((await self.buy('web-buy:1'))[2]['status'], 'provisioned')
        first, = users
        body, _, placed = await self.buy('web-buy:2', target='', discount_code='half')
        self.assertEqual(placed['status'], 'provisioned')
        second = next(name for name in users if name != first)
        self.assertEqual(gb(), {first: 30, second: 30})
        await self.buy('web-buy:3', target=first)
        self.assertEqual(gb(), {first: 60, second: 30})
        await self.buy('web-buy:4', target=second, discount_code='half')
        self.assertEqual(gb(), {first: 60, second: 60})
        # Without a choice the bot's own rule still applies: extend the latest service.
        await self.buy('web-buy:5')
        self.assertEqual(gb(), {first: 60, second: 90})
        orders = len(await db.get_user_transactions(self.uid))
        for target in ('tg1_1', 5, [], False):
            self.assertEqual((await self.buy('web-buy:6', target=target))[1], 400, target)
        for target in (first, None):
            replay = await self.client.post('/api/buy', json={**body, 'target': target})
            self.assertEqual(replay.status, 409)
        self.assertTrue((await (await self.client.post('/api/buy', json=body)).json())['duplicate'])
        self.assertEqual(len(await db.get_user_transactions(self.uid)), orders)
        self.assertEqual((await db.get_wallet_summary(self.uid))['held'], 0)

    async def test_each_service_is_managed_alone_and_only_by_its_owner(self):
        users = await self.panel_with_services()
        await self.buy('web-buy:1')
        await self.buy('web-buy:2', target='')
        first, second = users
        today = datetime.now(webapp.TEHRAN).replace(hour=0, minute=0, second=0, microsecond=0)
        users[first].update(online_at=today.isoformat(), usage=[
            {'period_start': (today - timedelta(days=2)).astimezone(timezone.utc).isoformat(), 'total_traffic': 700},
            {'period_start': today.isoformat(), 'total_traffic': 900}])

        async def ask(action, username=first, **body):
            response = await self.client.post(f'/api/service/{action}', json={'username': username, **body})
            return response.status, await response.json()

        async def shown():
            rows = (await (await self.client.get('/api/services')).json())['services']
            return {row['username']: row for row in rows}

        self.assertEqual((await ask('name', name='  گوشی   مامان '))[0], 200)
        self.assertEqual((await ask('name', name='x' * 31))[0], 400)
        before = await shown()
        self.assertEqual((before[first]['name'], before[second]['name']), ('گوشی مامان', ''))
        self.assertEqual(before[first]['online'], int(today.timestamp()))
        days = (await ask('usage'))[1]['days']
        self.assertEqual([day['bytes'] for day in days], [0, 0, 0, 0, 700, 0, 900])
        self.assertEqual(days[-1]['date'], today.date().isoformat())
        configs = (await ask('configs'))[1]['configs']
        self.assertEqual([c['name'] for c in configs], [f'{first}-vless', f'{first}-trojan'])
        self.assertEqual((await ask('new-link'))[0], 200)
        after = await shown()
        self.assertNotEqual(after[first]['url'], before[first]['url'])
        self.assertEqual(after[second]['url'], before[second]['url'])
        stored = {row['panel_username']: row['subscription_url'] for row in await db.list_provisioned_services(self.uid)}
        self.assertEqual(stored[first], after[first]['url'])
        await ask('name', name='')
        self.assertEqual((await shown())[first]['name'], '')
        with patch.object(webapp, 'validate_init_data', return_value={'id': 5}):
            await db.register_new_user(5)
            for action in ('name', 'usage', 'configs', 'new-link'):
                self.assertEqual((await ask(action, name='mine'))[0], 404, action)
        for username in (None, 5, [], 'tg5_1'):
            self.assertEqual((await ask('new-link', username))[0], 404, username)
        self.assertEqual((await shown())[first], {**after[first], 'name': ''})
        config.PANEL_URL = 'http://127.0.0.1:1'
        for action in ('usage', 'configs', 'new-link'):
            self.assertEqual((await ask(action))[0], 502, action)

    def test_config_names(self):
        for link, name in (('vless://a@b:1?x=y#%D8%A2%D9%84%D9%85%D8%A7%D9%86', 'آلمان'), ('ss://a@b:1', ''),
                           ('vmess://eyJwcyI6ICJERSJ9', 'DE'), ('vmess://eyJwcyI6ICJERTEifQ', 'DE1'),
                           ('vmess://W10=', ''), ('vmess://!', '')):
            self.assertEqual(webapp._config_name(link), name, link)

    async def test_account_shows_real_totals_and_the_profile_photo(self):
        for status, amount in (('delivered', 90000), ('provisioned', 50000), ('failed', 7), ('awaiting_delivery', 7)):
            await db.create_transaction(self.uid, amount, 'purchase', status, plan_key='vol_30')
        await db.create_transaction(self.uid, 200000, 'charge', 'approved')
        tg_user = {'id': self.uid, 'first_name': 'سارا', 'last_name': 'احمدی', 'username': 'sara'}
        with patch.object(webapp, 'validate_init_data', return_value=tg_user):
            account = await (await self.client.get('/api/account')).json()
        self.assertEqual((account['name'], account['username'], account['id']), ('سارا احمدی', 'sara', self.uid))
        self.assertEqual((account['orders'], account['spent']), (2, 140000))

    async def test_profile_photo_comes_from_the_bot_or_from_the_address_telegram_sends(self):
        async def picture(request):
            if request.path == '/page':
                return web.Response(text='<html>', content_type='text/html')
            return web.Response(body=b'<svg/>', content_type='image/svg+xml')
        t_me = web.Application()
        t_me.router.add_get('/{name}', picture)
        server = TestServer(t_me)
        await server.start_server()
        self.addAsyncCleanup(server.close)
        tg_user = {'id': self.uid, 'first_name': 'سارا'}
        for p in (patch.object(webapp, 'validate_init_data', return_value=tg_user),
                  patch.object(webapp, 'PHOTO_ORIGIN', str(server.make_url('/')))):
            p.start()
            self.addCleanup(p.stop)
        chat = AsyncMock(return_value=SimpleNamespace(photo=None))
        self.fake_bot.get_chat = chat
        # Privacy hides the photo from the bot, but Telegram gives its address to the Mini App.
        for name, status in (('me.svg', 200), ('page', 404)):
            tg_user['photo_url'] = str(server.make_url('/' + name))
            response = await self.client.get('/api/avatar')
            self.assertEqual(response.status, status, name)
            if status == 200:
                self.assertEqual((response.content_type, await response.read()), ('image/svg+xml', b'<svg/>'))
        for url in ('http://127.0.0.1:1/x', '', None):  # only Telegram's own address is opened
            tg_user['photo_url'] = url
            self.assertEqual((await self.client.get('/api/avatar')).status, 404)
        chat.return_value.photo = SimpleNamespace(big_file_id='320')
        self.fake_bot.get_file = AsyncMock(return_value=SimpleNamespace(file_path='p'))
        self.fake_bot.download_file = AsyncMock(return_value=io.BytesIO(b'jpeg'))
        self.assertEqual(await (await self.client.get('/api/avatar')).read(), b'jpeg')
        self.fake_bot.get_file.assert_awaited_once_with('320')
        chat.side_effect = TelegramBadRequest(method=None, message='user not found')
        self.assertEqual((await self.client.get('/api/avatar')).status, 404)
        tg_user['photo_url'] = str(server.make_url('/me.svg'))
        self.assertEqual((await self.client.get('/api/avatar')).status, 200)

    async def test_app_links_follow_new_releases_only_when_the_files_exist(self):
        latest = {'2dust/v2rayNG': '9.0.0', 'throneproj/Throne': '8.0.0', 'KaringX/karing': 'v7.0.0'}
        incomplete = '8.0.0'  # a release whose files are not uploaded yet

        async def github(request):
            path = request.path.strip('/')
            repo = '/'.join(path.split('/')[:2])
            if path.endswith('/releases/latest'):
                return web.Response(status=302, headers={'Location': f'/{repo}/releases/tag/{latest[repo]}'})
            return web.Response(status=404 if incomplete in path else 302)

        fake = web.Application()
        fake.router.add_route('*', '/{path:.*}', github)
        server = TestServer(fake)
        await server.start_server()
        self.addAsyncCleanup(server.close)
        self.enterContext(patch.object(client_apps, 'GITHUB', str(server.make_url('')).rstrip('/')))
        self.enterContext(patch.dict(client_apps._tags))
        self.enterContext(patch.object(client_apps, '_next_refresh', 0.0))
        apps = {a['id']: a for a in (await (await self.client.get('/api/apps')).json())['apps']}
        urls = {(i, p): [f['url'] for f in files] for i, a in apps.items() for p, files in a['files'].items()}
        self.assertTrue(urls['v2rayng', 'android'][0].endswith('/download/9.0.0/v2rayNG_9.0.0_universal.apk'))
        self.assertTrue(urls['karing', 'android'][0].endswith('/download/v7.0.0/karing_7.0.0_android_arm64-v8a.apk'))
        self.assertIn('/download/1.4.7/Throne-1.4.7-', urls['throne', 'windows'][0])
        self.assertFalse([u for group in urls.values() for u in group if '{' in u])
        self.assertFalse([i for i in apps if not (webapp.STATIC_DIR / 'apps' / f'{i}.webp').is_file()])
        page = (webapp.STATIC_DIR / 'open.html').read_text('utf-8')
        self.assertEqual({i for i, a in apps.items() if a['add']}, set(re.findall(r'^    (\w+): \["', page, re.M)))

    async def test_qr_accepts_only_links(self):
        response = await self.client.post('/api/qr', json={'url': 'https://example.invalid/sub/1'})
        self.assertEqual((response.status, (await response.read())[:4]), (200, b'\x89PNG'))
        for body in ({'url': 'javascript:alert(1)'}, {'url': 'https://' + 'a' * 1000}, {'url': 5}, {}, []):
            self.assertEqual((await self.client.post('/api/qr', json=body)).status, 400, body)


class CheckoutClientTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'requires Node for the Mini App client test')
    def test_interrupted_renewal_reload_and_refresh_failure(self):
        subprocess.run(['node', str(Path(__file__).with_name('miniapp_checkout.js'))], check=True, timeout=15)

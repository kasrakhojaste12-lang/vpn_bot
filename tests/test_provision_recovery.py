"""Order-level locks alone do not protect a shared PasarGuard subscription."""
import asyncio
import time
from unittest.mock import patch

import aiosqlite

import database as db
import instant_delivery
import pasarguard as pg
import provisioning as prov
import services
from tests.test_admin_panel import FakeBot
from tests.test_instant_delivery import InstantBase


class FailedDelivery(FakeBot):
    async def send_photo(self, *args, **kwargs):
        raise OSError('Telegram delivery interrupted')


class ProvisionRecoveryTests(InstantBase):
    uid = 80101

    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.make_user(self.uid, 900000)
        await instant_delivery.save_settings({'enabled': True})

    async def buy(self, plan='vol_30', bot=None):
        return await services.buy_plan(bot or self.rbot, self.uid, plan)

    async def check_wallet(self, held, balance):
        wallet = await db.get_wallet_summary(self.uid)
        self.assertEqual((wallet['held'], wallet['balance']), (held, balance))

    async def test_failure_notification_and_unmodified_template_migration(self):
        key = 'admin_instant_delivery_failed_text'
        expected = await db.get_text(key)
        self.assertIn('{payment_status}', expected)
        await db.set_text(key, expected.replace('{payment_status}', 'بدون کسر؛ رزرو آزاد شد'))
        await db.init_db()
        self.assertEqual(await db.get_text(key), expected)
        failure = FailedDelivery()
        await self.buy(bot=failure)
        self.assertIn('در رزرو است', failure.sent[-1]['text'])
        self.assertNotIn('رزرو آزاد شد', failure.sent[-1]['text'])
        self.state.outage = True
        await self.buy()
        self.assertIn('رزرو آزاد شد', self.rbot.sent[-1]['text'])
        await db.set_text(key, 'custom message')
        await db.init_db()
        self.assertEqual(await db.get_text(key), 'custom message')

    async def test_mutation_transport_does_not_repeat_a_lost_request(self):
        from aiohttp import web
        from aiohttp.test_utils import TestServer

        attempts = []

        async def disconnect(request):
            attempts.append(request.method)
            if len(attempts) == 1:
                request.transport.close()
            return web.Response(status=422)

        app = web.Application()
        app.router.add_put('/api/user/example', disconnect)
        async with TestServer(app) as server:
            client = pg.PasarGuardClient(pg.PanelConfig(url=str(server.make_url('/')), api_key='local'),
                                         retries=2, backoff_base=0)
            with self.assertRaises(pg.PasarGuardUnavailable):
                await client.modify_user('example', data_limit=100)
        self.assertEqual(attempts, ['PUT'])

    async def test_unpaid_account_is_not_displayed_or_reused(self):
        tx = await self.buy(bot=FailedDelivery())
        failed = await db.get_service_by_transaction(tx)
        self.assertEqual((await db.get_transaction(tx))['status'], 'failed')
        self.assertNotIn(failed['subscription_url'], await prov.build_my_services_text(self.uid))
        self.assertIsNone(await db.get_latest_provisioned_service(self.uid))
        await self.check_wallet(90000, 900000)
        paid = await self.buy('vol_40')
        latest = await db.get_latest_provisioned_service(self.uid)
        self.assertEqual(latest['transaction_id'], paid)
        self.assertNotEqual(latest['panel_username'], failed['panel_username'])
        await self.check_wallet(90000, 780000)
        await prov.retry_purchase(self.rbot, tx)
        await self.check_wallet(0, 690000)
        self.assertEqual(len(self.state.users), 2)

    async def test_overlapping_extensions_and_redelivery_do_not_lose_or_repeat_quota(self):
        first = await self.buy()
        user = self.state.users[self.panel_username(self.uid, first)]
        initial = prov.parse_panel_expire(user['expire'])
        await asyncio.gather(self.buy(), self.buy())
        self.assertEqual(user['data_limit'], 90 * prov.GB)
        self.assertEqual(prov.parse_panel_expire(user['expire']), initial + 60 * 86400)
        failed = await self.buy(bot=FailedDelivery())
        await self.check_wallet(90000, 630000)
        self.assertEqual(user['data_limit'], 120 * prov.GB)
        await prov.retry_purchase(self.rbot, failed)
        await self.check_wallet(0, 540000)
        self.assertEqual(user['data_limit'], 120 * prov.GB)

    async def test_unknown_put_blocks_new_changes_until_reconciled(self):
        first = await self.buy()
        user = self.state.users[self.panel_username(self.uid, first)]
        original = pg.PasarGuardClient.modify_user

        async def lost_reply(client, name, **updates):
            await original(client, name, **updates)
            raise pg.PasarGuardUnavailable('reply lost')

        with patch.object(pg.PasarGuardClient, 'modify_user', lost_reply):
            uncertain = await self.buy()
        self.assertEqual((await db.get_service_by_transaction(uncertain))['status'], 'uncertain')
        later = await self.buy('vol_40')
        self.assertEqual((await db.get_transaction(later))['status'], 'failed')
        await self.check_wallet(90000, 810000)
        self.assertEqual(user['data_limit'], 60 * prov.GB)
        user['data_limit'] += 10 * prov.GB
        self.assertFalse((await prov.retry_purchase(self.rbot, uncertain))['ok'])
        self.assertEqual(user['data_limit'], 70 * prov.GB)
        with patch.object(pg.PasarGuardClient, 'get_user', return_value={}):
            self.assertFalse((await prov.retry_purchase(self.rbot, uncertain))['ok'])
        self.assertEqual(len(self.state.users), 1)
        user['data_limit'] = 60 * prov.GB
        self.assertTrue((await prov.retry_purchase(self.rbot, uncertain))['ok'])
        self.assertTrue((await prov.retry_purchase(self.rbot, later))['ok'])
        self.assertEqual(user['data_limit'], 100 * prov.GB)
        await self.check_wallet(0, 600000)

    async def test_legacy_extension_target_survives_upgrade_without_double_grant(self):
        first = await self.buy()
        name = self.panel_username(self.uid, first)
        account = self.state.users[name]
        self.state.outage = True
        tx = await self.buy()
        self.state.outage = False
        expiry = prov.parse_panel_expire(account['expire']) + 30 * 86400
        await db.update_service_record(tx, action='extend', status='failed', panel_username=name,
                                       data_limit_bytes=60 * prov.GB, expire_at=expiry)
        async with aiosqlite.connect(db.DB_NAME) as conn:
            await conn.execute('ALTER TABLE provisioned_services DROP COLUMN prior_limit')
            await conn.commit()
        await db.init_db()
        await self.check_wallet(0, 810000)
        self.assertEqual((await db.get_service_by_transaction(tx))['status'], 'uncertain')
        # Unchanged pre-upgrade panel values are not proof of an unapplied write.
        self.assertFalse((await prov.retry_purchase(self.rbot, tx))['ok'])
        self.assertEqual(account['data_limit'], 30 * prov.GB)
        account.update(data_limit=60 * prov.GB, expire=expiry)
        self.assertTrue((await prov.retry_purchase(self.rbot, tx))['ok'])
        self.assertEqual(account['data_limit'], 60 * prov.GB)
        await self.check_wallet(0, 720000)
        self.assertFalse(any(r['method'] == 'PUT' for r in self.state.requests))

    async def test_definite_write_rejection_releases_hold(self):
        for status in (422, 403):
            error = pg.PasarGuardError('rejected', status=status)
            with patch.object(pg.PasarGuardClient, 'create_user', side_effect=error):
                tx = await self.buy()
            self.assertEqual((await db.get_service_by_transaction(tx))['status'], 'failed')
            await self.check_wallet(0, 900000)
        await self.buy()
        with patch.object(pg.PasarGuardClient, 'modify_user', side_effect=error):
            rejected = await self.buy()
        await db.init_db()
        self.assertEqual((await db.get_service_by_transaction(rejected))['status'], 'failed')
        await self.check_wallet(0, 810000)
        await self.buy()
        await self.check_wallet(0, 720000)

    async def test_unrelated_or_mismatched_created_account_never_delivered(self):
        client = await prov.get_client()
        # نام کاندید اول متعلق به حساب دیگری است؛ نباید تصادفاً تصاحب یا حذف شود.
        unrelated = self.panel_username(self.uid, 1)
        await client.create_user(unrelated, data_limit=100, expire=0)
        first = await self.buy()
        self.assertEqual((await db.get_transaction(first))['status'], 'provisioned')
        self.assertEqual(len(self.state.users), 2)
        self.assertIn(f"u{self.uid}_2", self.state.users)
        self.assertEqual(self.state.users[unrelated]['data_limit'], 100)
        await self.check_wallet(0, 810000)
        # سرویس فعلی غیرفعال است تا خرید بعدی ناچاراً نام جدید بسازد.
        self.state.users[f"u{self.uid}_2"]['status'] = 'disabled'
        original = pg.PasarGuardClient.create_user

        async def lost_reply(client, *args, **kwargs):
            await original(client, *args, **kwargs)
            raise pg.PasarGuardUnavailable('reply lost')

        with patch.object(pg.PasarGuardClient, 'create_user', lost_reply):
            tx = await self.buy()
        account = self.state.users[f"u{self.uid}_3"]
        for field, value in [('status', 'disabled'), ('data_limit', 1), ('note', 'someone else')]:
            with patch.dict(account, {field: value}):
                self.assertFalse((await prov.retry_purchase(self.rbot, tx))['ok'])
        await self.check_wallet(90000, 810000)
        self.assertEqual(len(self.rbot.photos), 1)
        self.assertTrue((await prov.retry_purchase(self.rbot, tx))['ok'])
        await self.check_wallet(0, 720000)

    async def test_manual_not_hidden_and_specific_renewal_targets_selected_account(self):
        manual = await db.create_transaction(self.uid, 150000, 'purchase', 'delivered', plan_key='vol_50')
        first = await self.buy()
        name1 = self.panel_username(self.uid, first)
        self.state.users[name1]['status'] = 'disabled'
        second = await self.buy('vol_40')
        name2 = f"u{self.uid}_2"
        self.state.users[name1]['status'] = 'active'
        await services.renew_plan(self.rbot, self.uid, first)
        self.assertEqual(self.state.users[name1]['data_limit'], 60 * prov.GB)
        self.assertEqual(self.state.users[name2]['data_limit'], 40 * prov.GB)
        self.assertIn('۵۰ گیگابایت', await prov.build_my_services_text(self.uid))
        renewed = await services.renew_plan(self.rbot, self.uid, manual)
        self.assertIn(self.panel_username(self.uid, renewed), self.state.users)

    async def test_zero_duration_purchase_does_not_inherit_past_expiry(self):
        first = await self.buy()
        user = self.state.users[self.panel_username(self.uid, first)]
        user.update(status='expired', expire='2020-01-01T00:00:00Z')
        await db.create_plan('forever', 'Forever', 50000, 'volume', 30, None, 0)
        tx = await self.buy('forever')
        self.assertEqual((await db.get_service_by_transaction(tx))['expire_at'], 0)
        self.assertEqual((await db.get_transaction(tx))['status'], 'provisioned')

    async def test_rejected_approval_and_competing_retries_leave_correct_hold(self):
        self.state.outage = True
        tx = await self.buy()
        self.state.outage = False
        with self.assertRaises(prov.ProvisioningError):
            await prov.approve_purchase(self.rbot, tx)
        await self.check_wallet(0, 900000)
        entered, resume = asyncio.Event(), asyncio.Event()
        original = prov._provision_claimed

        async def pause(*args):
            entered.set()
            await resume.wait()
            return await original(*args)

        with patch.object(prov, '_provision_claimed', pause):
            first = asyncio.create_task(prov.retry_purchase(self.rbot, tx))
            await asyncio.wait_for(entered.wait(), 4)
            second = asyncio.create_task(prov.retry_purchase(self.rbot, tx))
            try:
                self.assertEqual((await prov.auto_retry_failed(self.rbot, now=int(time.time())+500))['recovered'], 0)
                await self.check_wallet(90000, 900000)
                self.assertFalse((await db.manual_adjust_wallet(self.uid, -900000))['ok'])
            finally:
                resume.set()
            results = await asyncio.gather(first, second, return_exceptions=True)
        self.assertTrue(results[0]['ok'])
        self.assertIsInstance(results[1], prov.ProvisioningError)
        await self.check_wallet(0, 810000)

    async def test_atomic_claim_and_legacy_missing_row_recovery(self):
        await instant_delivery.save_settings({'enabled': False})
        tx = await self.buy()
        with patch.object(prov, '_notify_customer_pending', side_effect=asyncio.CancelledError):
            with self.assertRaises(asyncio.CancelledError):
                await prov.approve_purchase(self.rbot, tx)
        self.assertIsNotNone(await db.get_service_by_transaction(tx))
        # A previous release could stop before creating the service row.
        async with aiosqlite.connect(db.DB_NAME) as conn:
            await conn.execute('DELETE FROM provisioned_services WHERE transaction_id=?', (tx,))
            await conn.commit()
        recovered = await prov.auto_retry_failed(self.rbot, now=int(time.time())+500)
        self.assertEqual((recovered['recovered'], recovered['succeeded']), (1, 1))
        await self.check_wallet(0, 810000)

    async def test_late_apply_but_not_redelivery_changes_latest_and_resets_alerts(self):
        self.state.outage = True
        older = await self.buy()
        self.state.outage = False
        later = await self.buy('vol_40')
        self.assertTrue((await prov.retry_purchase(self.rbot, older))['ok'])
        self.assertEqual((await db.get_latest_provisioned_service(self.uid))['transaction_id'], older)
        failed = await self.buy(bot=FailedDelivery())
        newest = await self.buy('vol_40')
        name = self.panel_username(self.uid, later)
        await db.save_service_notification_state(name, self.uid, {'low_volume_sent': 1}, 500, 0)
        self.assertTrue((await prov.retry_purchase(self.rbot, failed))['ok'])
        self.assertEqual((await db.get_latest_provisioned_service(self.uid))['transaction_id'], newest)
        self.assertEqual((await db.list_provisioned_services(self.uid))[0]['transaction_id'], newest)
        self.assertEqual((await db.get_service_notification_state(name))['low_volume_sent'], 1)

    async def test_undelivered_trial_is_not_visible(self):
        await db.claim_trial_slot(self.uid, prov.GB, 5, 2)
        await db.mark_trial_active(self.uid, subscription_url='https://invalid.example/sub',
                                   config_links=[], expire_at=int(time.time())+600)
        self.assertIsNone(await prov.build_trial_service_block(self.uid))

    async def test_retry_ignores_unrelated_pending_refund(self):
        failed = await self.buy(bot=FailedDelivery())
        original = pg.PasarGuardClient.create_user

        async def lost_reply(client, *args, **kwargs):
            await original(client, *args, **kwargs)
            raise pg.PasarGuardUnavailable('reply lost')

        with patch.object(pg.PasarGuardClient, 'create_user', lost_reply):
            uncertain = await self.buy()
        refund = await db.create_transaction(self.uid, 1000, 'purchase', 'refund_pending', plan_key='vol_30')
        await db.get_or_create_service_record(refund, self.uid, f"tg{self.uid}_{refund}")
        self.assertTrue((await prov.retry_purchase(self.rbot, failed))['ok'])
        self.assertTrue((await prov.retry_purchase(self.rbot, uncertain))['ok'])
        with self.assertRaises(prov.ProvisioningError):
            await prov.approve_purchase(self.rbot, refund)
        await self.check_wallet(0, 720000)

    async def test_missing_legacy_plans_do_not_block_snapshot_retry(self):
        for _ in range(5):
            tx = await db.create_transaction(self.uid, 1000, 'purchase', 'failed', plan_key='missing')
            await db.get_or_create_service_record(tx, self.uid, f"tg{self.uid}_{tx}")
        self.state.outage = True
        tx = await self.buy()
        self.state.outage = False
        await db.delete_plan('vol_30')
        batch = await prov.auto_retry_failed(self.rbot, now=int(time.time())+1000)
        self.assertEqual(batch['succeeded'], 1)
        account = self.state.users[self.panel_username(self.uid, tx)]
        self.assertEqual(account['data_limit'], 30 * prov.GB)

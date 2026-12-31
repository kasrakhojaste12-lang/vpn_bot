"""Local integration checks for overlapping trial requests, jobs and interruptions."""
import asyncio
import time
from unittest.mock import AsyncMock, patch

import aiosqlite

import broadcast
import config
import database as db
import pasarguard
import service_notifications as sn
import trial
from tests.test_admin_panel import FakeBot
from tests.test_service_notifications import GB, ServiceNotificationTestBase


class BackgroundTests(ServiceNotificationTestBase):
    async def test_trial_claim_extends_through_sending_and_late_error_is_harmless(self):
        entered, resume = asyncio.Event(), asyncio.Event()
        bot = FakeBot()

        async def pause(*args, **kwargs):
            entered.set()
            await resume.wait()

        with patch.object(bot, 'send_photo', side_effect=pause) as photo:
            first = asyncio.create_task(trial.request_trial(bot, 501))
            try:
                await asyncio.wait_for(entered.wait(), 3)
                self.assertEqual((await db.get_trial(501))['status'], 'processing')
                self.assertEqual((await trial.request_trial(bot, 501))['status'], 'in_progress')
            finally:
                resume.set()
                completed = await first
            self.assertEqual(completed['status'], 'success')
            photo.assert_awaited_once()
        await db.mark_trial_failed(501, 'late error')
        self.assertEqual((await trial.request_trial(bot, 501))['status'], 'already_used')

    async def test_interrupted_redelivery_keeps_original_expiry_and_usage(self):
        bot = FakeBot()
        with patch.object(bot, 'send_photo', side_effect=OSError('offline')):
            self.assertEqual((await trial.request_trial(bot, 502))['status'], 'delivery_failed')
        stored = await db.get_trial(502)
        account = self.state.users[stored['panel_username']]
        account['used_traffic'] = 123456
        with patch.object(bot, 'send_photo', side_effect=asyncio.CancelledError()):
            with self.assertRaises(asyncio.CancelledError):
                await trial.request_trial(bot, 502)
        async with aiosqlite.connect(db.DB_NAME) as conn:
            await conn.execute("UPDATE trials SET updated_at=datetime('now', '-6 minutes')")
            await conn.commit()
        await trial.save_settings({'duration_hours': 99, 'data_gb': 10})
        before = len(self.state.requests)
        response = await trial.request_trial(bot, 502)
        self.assertEqual(response['status'], 'success')
        self.assertEqual(len(self.state.requests), before)
        self.assertEqual(account['used_traffic'], 123456)
        for field in ('data_limit_bytes', 'duration_hours', 'expire_at', 'subscription_url'):
            self.assertEqual(response['trial'][field], stored[field])

    async def test_undelivered_trial_does_not_get_ended_alert(self):
        bot = FakeBot()
        await db.register_new_user(512)
        with patch.object(bot, 'send_photo', side_effect=OSError('offline')):
            self.assertEqual((await trial.request_trial(bot, 512))['status'], 'delivery_failed')
        expiry = (await db.get_trial(512))['expire_at']
        self.assertEqual(await db.list_service_notification_targets(), [])
        self.assertEqual((await sn.check_services(bot, now=expiry + 10))['notified'], 0)
        self.assertEqual((await trial.request_trial(bot, 512))['status'], 'success')
        self.assertEqual((await sn.check_services(bot, now=expiry + 10))['notified'], 1)

    async def test_late_retry_wins_over_newer_row_and_delayed_redelivery(self):
        now = int(time.time())
        name = 'tg513_1'
        await db.register_new_user(513)
        first = await db.create_transaction(513, 90000, 'purchase', 'failed', plan_key='vol_30')
        await db.get_or_create_service_record(first, 513, name)
        # Later order B is actually applied first; A succeeds only on retry.
        second = await self.make_service(513, name, total_bytes=GB, used_bytes=0,
                                         expire_ts=now + 86400, plan_key='vol_40')
        await db.update_service_record(first, status='provisioned', applied=1,
                                       expire_at=now + 31 * 86400, mark_provisioned=True)
        await db.update_transaction_status(first, 'provisioned')
        # Re-recording an older delivery must not supersede the latest entitlement.
        await db.update_service_record(second, status='provisioned', applied=1,
                                       expire_at=now + 86400, mark_provisioned=True)
        target, = await db.list_service_notification_targets()
        self.assertEqual(target['transaction_id'], first)
        self.assertEqual(target['plan_key'], 'vol_30')
        self.assertEqual(target['expire_at'], now + 31 * 86400)
        self.assertEqual(await db.get_broadcast_recipient_ids('expiring', 3, now), [])
        self.assertEqual(await db.get_broadcast_recipient_ids('active', 3, now + 2 * 86400), [513])

    async def test_partial_trial_reset_failure_prevents_delivery(self):
        bot = FakeBot()
        await self.make_trial(503, total_bytes=GB, used_bytes=GB, expire_ts=int(time.time()))
        old_name = "tg503_test"
        self.state.users[old_name]["note"] = "free trial tg 503"
        # شبیه‌سازی کرش پس از ساخت کاربر در پنل: رکورد تست نام واقعی را حفظ می‌کند
        # ولی هنوز تحویل/فعال‌سازی کامل نشده است.
        async with aiosqlite.connect(db.DB_NAME) as conn:
            await conn.execute(
                """UPDATE trials SET panel_username = ?, status = 'failed', delivered = 0,
                       subscription_url = NULL, config_links = NULL, panel_user_id = NULL,
                       expire_at = NULL, provisioned_at = NULL
                   WHERE telegram_id = 503""",
                (old_name,),
            )
            await conn.commit()
        with patch.object(pasarguard.PasarGuardClient, 'reset_usage',
                          side_effect=pasarguard.PasarGuardUnavailable('reset failed')):
            self.assertEqual((await trial.request_trial(bot, 503))['status'], 'error')
        self.assertFalse(bot.photos)
        self.assertEqual((await db.get_trial(503))['delivered'], 0)
        self.assertEqual((await trial.request_trial(bot, 503))['status'], 'success')

    async def test_only_latest_paid_service_counts_for_audience_and_renew(self):
        now = int(time.time())
        name = 'tg504_1'
        for days in (-1, 29):
            paid = await self.make_service(504, name, total_bytes=GB, used_bytes=0,
                                           expire_ts=now + days * 86400)
        for status in ('failed', 'cancelled', 'approved'):
            tx = await db.create_transaction(504, 1, 'purchase', status, plan_key='vol_30')
            await db.get_or_create_service_record(tx, 504, name)
            await db.update_service_record(tx, applied=1, status='provisioned', expire_at=now - 10)
        self.assertEqual(await db.get_broadcast_recipient_ids('expiring', 3, now), [])
        self.assertEqual(await db.get_broadcast_recipient_ids('active', 3, now), [504])
        self.assertEqual(await db.get_broadcast_recipient_ids('no_service', 3, now), [])
        target, = await db.list_service_notification_targets()
        self.assertEqual(target['transaction_id'], paid)
        self.assertEqual((await sn._build_ended_markup(target)).inline_keyboard[0][0].callback_data,
                         f'endrev:paid:{paid}')

    async def test_usage_only_reset_rearms_ended_and_volume_alerts(self):
        now = int(time.time())
        name = 'tg505_1'
        await self.make_service(505, name, total_bytes=GB, used_bytes=GB, expire_ts=now + 10 * 86400)
        for usage, expected in [(GB, 1), (0, 0), (GB * 9 // 10, 1), (0, 0), (GB * 9 // 10, 1), (GB, 1)]:
            self.state.users[name]['used_traffic'] = usage
            self.assertEqual((await sn.check_services(self.tg_bot, now=now))['notified'], expected)

    async def test_shutdown_during_send_delay_does_not_repeat_notification(self):
        now = int(time.time())
        await self.make_service(506, 'tg506_1', total_bytes=GB, used_bytes=GB, expire_ts=now + 10 * 86400)
        delayed = asyncio.Event()
        sleep = asyncio.sleep

        async def pause(seconds):
            if seconds == 77:
                delayed.set()
            await sleep(seconds)

        with patch.object(config, 'SERVICE_NOTIFY_SEND_DELAY_SECONDS', 77), patch.object(asyncio, 'sleep', pause):
            job = asyncio.create_task(sn.check_services(self.tg_bot, now=now))
            try:
                await asyncio.wait_for(delayed.wait(), 3)
            finally:
                job.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await job
        self.assertEqual((await sn.check_services(self.tg_bot, now=now))['notified'], 0)

    async def test_partial_outage_does_not_report_deletions(self):
        now = int(time.time())
        for name in ('tg507_1', 'tg507_2'):
            await self.make_service(507, name, total_bytes=GB, used_bytes=0, expire_ts=now + 10 * 86400)
        client = AsyncMock()
        client.list_users.side_effect = pasarguard.PasarGuardNotFound('no listing', status=404)
        client.get_user.side_effect = [{'username': 'tg507_1'}, pasarguard.PasarGuardUnavailable('offline')]
        stats = await sn.check_services(self.tg_bot, now=now, client=client)
        self.assertFalse(stats['ok'])
        self.assertEqual((stats['deleted'], stats['errors']), (0, 1))

    async def test_blocked_during_notifications_skips_other_services(self):
        now = int(time.time())
        for name in ('tg508_1', 'tg508_2'):
            await self.make_service(508, name, total_bytes=GB, used_bytes=GB, expire_ts=now + 10 * 86400)
        bot = AsyncMock()
        bot.send_message.side_effect = RuntimeError('bot was blocked')
        stats = await sn.check_services(bot, now=now)
        bot.send_message.assert_awaited_once()
        self.assertEqual(stats['skipped_blocked'], 1)

    async def test_worker_initialization_failure_and_shared_rate_limit(self):
        await db.register_new_user(509)
        ids = [await db.create_broadcast(None, None, 'text', 'message', None, None, 'all', 1)
               for _ in range(3)]
        bot = FakeBot()
        manager = broadcast.BroadcastManager()
        self.addAsyncCleanup(manager.stop)
        with patch.object(db, 'start_broadcast_run', side_effect=RuntimeError('offline')):
            with self.assertLogs('broadcast', level='ERROR'):
                await manager.enqueue(bot, ids[0])
                await manager.wait_for_idle()
        self.assertEqual((await db.get_broadcast(ids[0]))['status'], 'failed')
        attempts = []

        async def record(**kwargs):
            attempts.append(time.monotonic())

        with patch.object(config, 'BROADCAST_MESSAGES_PER_SECOND', 5), patch.object(bot, 'send_message', record):
            for bid in ids[1:]:
                await manager.enqueue(bot, bid)
            await manager.wait_for_idle()
        self.assertEqual(len(attempts), 2)
        self.assertGreaterEqual(attempts[1] - attempts[0], 0.195)

    async def test_ban_mid_campaign_excludes_later_recipient(self):
        for uid in (510, 511):
            await db.register_new_user(uid)
        bid = await db.create_broadcast(None, None, 'text', 'hi', None, None, 'all', 2)
        bot = AsyncMock()

        async def ban(**kwargs):
            await db.set_ban_status(511, True)

        bot.send_message.side_effect = ban
        await broadcast.run_broadcast(bot, bid)
        bot.send_message.assert_awaited_once_with(chat_id=510, text='hi', parse_mode=None)
        row = await db.get_broadcast(bid)
        self.assertEqual((row['sent_count'], row['blocked_count']), (1, 1))

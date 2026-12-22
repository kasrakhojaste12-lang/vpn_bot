"""Admin regressions against an isolated SQLite database and a local aiohttp server."""
import asyncio
from unittest.mock import AsyncMock, patch

import config
import database as db
from admin_panel import routes
from tests.test_admin_panel import BasePanelTest


class AdminRegressionTests(BasePanelTest):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.setup_admin()

    async def test_complete_chunked_json_and_reject_oversized_body(self):
        async def chunks(tail):
            yield b'{"value":"'
            await asyncio.sleep(0.05)
            yield tail + b'"}'

        headers = {'Content-Type': 'application/json', 'X-CSRF-Token': self.csrf}
        path = '/admin/api/texts/welcome'
        response = await self.client.put(path, data=chunks('سلام'.encode()), headers=headers)
        self.assertEqual(response.status, 200, await response.text())
        response = await self.client.put(path, data=chunks(b'x' * routes.MAX_JSON_BYTES), headers=headers)
        self.assertEqual(response.status, 413)
        self.assertEqual(await db.get_text('welcome'), 'سلام')
        response = await self.req('GET', '/meta')
        self.assertEqual((await response.json())['preview_welcome'], 'سلام')

    async def test_menu_links_cannot_be_broken_by_edits_or_recursive_deletion(self):
        root = await db.create_menu_item(None, 'Root', 'default', 'submenu')
        dest = await db.create_menu_item(root, 'Destination', 'default', 'text', 'Hello')
        link = {'label': 'Link', 'action_type': 'goto', 'action_key': str(dest)}
        res = await self.req('POST', '/menu', link)
        self.assertEqual(res.status, 201)
        link_id = (await res.json())['item']['id']
        disabled = {'label': 'Destination', 'action_type': 'text', 'response_text': 'Hello',
                    'parent_id': root, 'is_active': False}
        res = await self.req('PUT', f'/menu/{dest}', disabled)
        self.assertEqual(res.status, 409)
        res = await self.req('PUT', f'/menu/{dest}', {'label': 'Test', 'action_type': 'builtin', 'action_key': 'start_charge'})
        self.assertEqual(res.status, 409)
        self.assertEqual((await self.req('DELETE', f'/menu/{root}')).status, 409)
        self.assertIsNotNone(await db.get_menu_item(dest))
        self.assertEqual((await self.req('DELETE', f'/menu/{link_id}')).status, 200)
        self.assertEqual((await self.req('PUT', f'/menu/{dest}', disabled)).status, 200)
        self.assertEqual((await self.req('POST', '/menu', link)).status, 400)
        await db.update_menu_item(dest, {'is_active': 1})
        self.assertEqual((await self.req('POST', '/menu', dict(link, parent_id=root))).status, 201)
        self.assertEqual((await self.req('DELETE', f'/menu/{root}')).status, 200)

    async def test_restricted_plan_deletion_is_a_conflict(self):
        await db.create_discount_code('SAVE', 'SAVE', 20, None, 1, None, ['vol_30'])
        response = await self.req('DELETE', '/plans/vol_30')
        self.assertEqual(response.status, 409, await response.text())
        self.assertIsNotNone(await db.get_plan('vol_30'))

    async def test_zero_amount_and_order_snapshot_visible_after_catalog_edit(self):
        await db.get_or_create_user(202)
        plan = await db.get_plan('vol_30')
        await db.create_transaction(202, 0, 'purchase', 'delivery_uncertain', plan_key='vol_30')
        await db.update_plan('vol_30', 'Other title', 5000)
        for path in ('/users/202', '/transactions?status=delivery_uncertain'):
            res = await self.req('GET', path)
            self.assertEqual(res.status, 200)
            row, = (await res.json())['transactions']
            self.assertEqual(row['plan_title'], plan['title'])
            self.assertEqual(row['amount_text'], config.format_toman(0))
        for status in ('refund_pending', 'delivering'):
            self.assertEqual((await self.req('GET', '/transactions?status=' + status)).status, 200)

    async def test_failed_approval_or_retry_preserves_recovery_buttons(self):
        with patch.object(routes.provisioning, 'edit_admin_order_messages', new_callable=AsyncMock) as edits:
            for path, method in [('approve', 'approve_purchase'), ('retry', 'retry_purchase')]:
                with patch.object(routes.provisioning, method, return_value={'ok': False, 'status': 'failed'}):
                    response = await self.req('POST', f'/orders/123/{path}', {})
                    self.assertFalse((await response.json())['ok'])
            edits.assert_not_awaited()

    async def test_refund_result_reports_real_credit_and_failure_to_notify(self):
        result = {'action': 'cancelled', 'credited': 0, 'released_amount': 0, 'amount': 90000,
                  'customer_notified': False}
        with patch.object(routes.services, 'refund_order_to_wallet', return_value=result):
            response = await self.req('POST', '/orders/1/refund', {})
            self.assertEqual(response.status, 200)
            text = (await response.json())['message']
            self.assertNotIn(config.format_toman(90000), text)
            self.assertIn('ناموفق', text)

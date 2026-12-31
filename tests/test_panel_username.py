# -*- coding: utf-8 -*-
"""Tests for generated PasarGuard usernames, reservation migration and profile refresh."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import time
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

import aiosqlite

import config
import database as db
import panel_username as naming
import pasarguard as pg
import provisioning
import services
import trial
import webapp
from tests.test_instant_delivery import InstantBase


class PanelUsernameNamingTests(unittest.TestCase):
    def test_sanitization_normalization_and_fallbacks(self):
        self.assertEqual(naming.build_base("Kasra", 1), "kasra")
        self.assertEqual(naming.build_base("@Kasra__X!", 1), "kasra_x")
        self.assertEqual(naming.build_base("__Ka.S_Ra--", 1), "kas_ra")
        self.assertEqual(naming.build_base("ab", 2), "tg2")
        self.assertEqual(naming.build_base("a_b", 2), "a_b")
        self.assertEqual(naming.build_base(None, 3), "tg3")
        self.assertEqual(naming.build_base("   @!!!", 3), "tg3")
        for reserved in ("admin", "ADMIN", "root", "support", "test", "my_admin", "shop_root"):
            self.assertEqual(naming.build_base(reserved, 7), "tg7", reserved)

    def test_counter_is_never_truncated_and_trial_limit_respected(self):
        long_base = naming.build_base("A" * 200, 5)
        self.assertEqual(len(long_base), 123)
        candidate = naming.build_candidate(long_base, 9999)
        self.assertEqual(len(candidate), 128)
        self.assertTrue(candidate.endswith("_9999"))

        trial_base = naming.build_base("A" * 200, 5, naming.TRIAL_MARKER)
        self.assertEqual(len(trial_base), 118)
        trial_candidate = naming.build_candidate(trial_base, 9999, naming.TRIAL_MARKER)
        self.assertEqual(len(trial_candidate), 128)
        self.assertTrue(trial_candidate.endswith("_test_9999"))
        self.assertGreaterEqual(len("tg12345_1"), 3)


class PanelUsernameProvisioningTests(InstantBase):
    async def _register(self, uid: int, username: str | None, balance: int = 100000) -> None:
        await db.get_or_create_user(uid, username, f"User{uid}")
        if balance:
            await db.update_balance(uid, balance)

    async def _buy(self, uid: int, plan: str = "instant_plan") -> int:
        return await services.buy_plan(self.rbot, uid, plan)

    async def test_telegram_username_counter_skips_panel_and_db_collisions(self):
        uid = 9101
        await self._register(uid, "Kasra", 300000)
        client = await provisioning.get_client()
        await client.create_user("kasra_1", data_limit=1, expire=0, note="external")

        first = await self._buy(uid)
        record = await db.get_service_by_transaction(first)
        self.assertEqual(record["panel_username"], "kasra_2")
        self.assertEqual(self.state.users["kasra_1"]["note"], "external")
        self.assertEqual(self.state.users["kasra_2"]["note"], f"order #{first} tg {uid}")

        # Panel account disabled → next purchase needs a fresh name; counter continues.
        self.state.users["kasra_2"]["status"] = "disabled"
        second = await self._buy(uid)
        record2 = await db.get_service_by_transaction(second)
        self.assertEqual(record2["panel_username"], "kasra_3")
        self.assertEqual(record2["action"], "create")

        # DB-only reservation also blocks a candidate even when the panel is empty.
        self.assertTrue(await db.claim_panel_username_candidate("bob_1", 999001, None, kind="paid"))
        bob = 9102
        await self._register(bob, "Bob", 100000)
        bob_tx = await self._buy(bob)
        self.assertEqual((await db.get_service_by_transaction(bob_tx))["panel_username"], "bob_2")

    async def test_similar_names_long_special_short_and_missing_usernames(self):
        cases = [
            (9111, "Kasra__Store!", "kasra_store_1"),
            (9112, "Kasra_Store", "kasra_store_2"),
            (9113, None, "tg9113_1"),
            (9114, "ab", "tg9114_1"),
            (9115, "support", "tg9115_1"),
            (9116, "A" * 200, None),
        ]
        for uid, tg_username, expected in cases:
            await self._register(uid, tg_username)
        for uid, _tg_username, expected in cases:
            tx = await self._buy(uid)
            name = (await db.get_service_by_transaction(tx))["panel_username"]
            self.assertIn(name, self.state.users)
            if expected is not None:
                self.assertEqual(name, expected)
        long_tx = (await db.get_latest_provisioned_service(9116))["transaction_id"]
        long_name = (await db.get_service_by_transaction(long_tx))["panel_username"]
        self.assertTrue(long_name.endswith("_1"))
        self.assertEqual(len(long_name), 125)
        self.assertTrue(long_name.startswith("a" * 123))

    async def test_simultaneous_purchases_for_similar_sanitized_names_never_collide(self):
        uid_a, uid_b = 9121, 9122
        await self._register(uid_a, "Same.Name", 100000)
        await self._register(uid_b, "samename", 100000)
        tx_a, tx_b = await asyncio.gather(self._buy(uid_a), self._buy(uid_b))
        name_a = (await db.get_service_by_transaction(tx_a))["panel_username"]
        name_b = (await db.get_service_by_transaction(tx_b))["panel_username"]
        self.assertEqual({name_a, name_b}, {"samename_1", "samename_2"})
        self.assertEqual(set(self.state.users), {"samename_1", "samename_2"})

    async def test_create_409_race_retries_next_counter(self):
        uid = 9131
        await self._register(uid, "raceuser", 100000)
        original = pg.PasarGuardClient.create_user
        raced = {"done": False}

        async def racing_create(client, username, **kwargs):
            if username == "raceuser_1" and not raced["done"]:
                raced["done"] = True
                # Another actor takes the name between our lookup and POST.
                await original(client, username, data_limit=1, expire=0, note="external")
                return await original(client, username, **kwargs)
            return await original(client, username, **kwargs)

        with patch.object(pg.PasarGuardClient, "create_user", racing_create):
            tx = await self._buy(uid)
        record = await db.get_service_by_transaction(tx)
        self.assertEqual(record["panel_username"], "raceuser_2")
        self.assertEqual(self.state.users["raceuser_1"]["note"], "external")
        self.assertEqual(self.state.users["raceuser_2"]["note"], f"order #{tx} tg {uid}")

    async def test_trial_uses_marker_counter_and_skips_external_panel_user(self):
        uid = 9141
        await self._register(uid, "Trial.Kasra", 0)
        client = await provisioning.get_client()
        await client.create_user("trialkasra_test_1", data_limit=1, expire=0, note="external")
        res = await trial.request_trial(self.fake_bot, uid, "Trial")
        self.assertEqual(res["status"], "success", res)
        row = await db.get_trial(uid)
        self.assertEqual(row["panel_username"], "trialkasra_test_2")
        self.assertEqual(self.state.users["trialkasra_test_1"]["note"], "external")
        self.assertEqual(self.state.users["trialkasra_test_2"]["note"], f"free trial tg {uid}")

        # No Telegram username → tg<id>_test_<n>
        uid2 = 9142
        await self._register(uid2, None, 0)
        res2 = await trial.request_trial(self.fake_bot, uid2, "NoUser")
        self.assertEqual(res2["status"], "success", res2)
        self.assertEqual((await db.get_trial(uid2))["panel_username"], "tg9142_test_1")

    async def test_trial_create_409_race_retries_next_counter(self):
        uid = 9143
        await self._register(uid, "racetrial", 0)
        original = pg.PasarGuardClient.create_user
        raced = {"done": False}

        async def racing_create(client, username, **kwargs):
            if username.startswith("racetrial_test_") and not raced["done"]:
                raced["done"] = True
                await original(client, username, data_limit=1, expire=0, note="external")
                return await original(client, username, **kwargs)
            return await original(client, username, **kwargs)

        with patch.object(pg.PasarGuardClient, "create_user", racing_create):
            res = await trial.request_trial(self.fake_bot, uid, "Race")
        self.assertEqual(res["status"], "success", res)
        row = await db.get_trial(uid)
        self.assertEqual(row["panel_username"], "racetrial_test_2")
        self.assertEqual(self.state.users["racetrial_test_1"]["note"], "external")
        self.assertEqual(self.state.users["racetrial_test_2"]["note"], f"free trial tg {uid}")

    async def test_renewal_of_legacy_old_format_service_keeps_same_panel_username(self):
        uid = 9151
        await self._register(uid, "kasra", 100000)
        old_name = f"tg{uid}_777"
        expire = int(time.time()) + 15 * 86400
        old_tx = await db.create_transaction(
            uid, 50000, "purchase", "provisioned", plan_key="instant_plan",
            payment_state="legacy_charged",
        )
        client = await provisioning.get_client()
        account = await client.create_user(
            old_name, data_limit=12 * provisioning.GB, expire=expire,
            note=f"order #{old_tx} tg {uid}",
        )
        await db.get_or_create_service_record(old_tx, uid, old_name)
        await db.update_service_record(
            old_tx, status="provisioned", applied=1, action="create",
            panel_username=old_name, panel_user_id=account["id"],
            data_limit_bytes=12 * provisioning.GB, expire_at=expire,
            subscription_url=f"{self.state.base_url}/sub/{self.state.users[old_name]['sub_token']}",
        )
        new_tx = await services.renew_plan(self.rbot, uid, old_tx)
        record = await db.get_service_by_transaction(new_tx)
        self.assertEqual(record["action"], "extend")
        self.assertEqual(record["panel_username"], old_name)
        self.assertEqual(set(self.state.users), {old_name})
        self.assertEqual(self.state.users[old_name]["data_limit"], 24 * provisioning.GB)
        # No generated username was reserved/created for this renewal.
        self.assertNotIn(f"kasra_1", self.state.users)

    async def test_migration_backfills_existing_usernames_without_renaming(self):
        legacy_uid = 9161
        await self._register(legacy_uid, "legacy", 0)
        tx = await db.create_transaction(
            legacy_uid, 1000, "purchase", "failed", plan_key="instant_plan",
        )
        await db.get_or_create_service_record(tx, legacy_uid, "kasra_1")
        await db.update_service_record(tx, status="failed", panel_username="kasra_1")

        trial_uid = 9162
        await self._register(trial_uid, "trialfixture", 0)
        slot = await db.claim_trial_slot(trial_uid, provisioning.GB, 5, 2)
        self.assertEqual(slot["action"], "create")
        await db.set_trial_panel_username(trial_uid, "legacytrial_test")

        async with aiosqlite.connect(db.DB_NAME) as conn:
            await conn.execute(
                "DELETE FROM app_settings WHERE key = 'migration_panel_username_reservations_v1'"
            )
            await conn.execute("DELETE FROM panel_username_reservations")
            await conn.commit()
        await db.init_db()

        async with aiosqlite.connect(db.DB_NAME) as conn:
            conn.row_factory = aiosqlite.Row
            reservations = {
                r["username"]: dict(r)
                for r in await (await conn.execute(
                    "SELECT * FROM panel_username_reservations"
                )).fetchall()
            }
            service_name = (await (await conn.execute(
                "SELECT panel_username FROM provisioned_services WHERE transaction_id=?", (tx,)
            )).fetchone())["panel_username"]
            trial_name = (await (await conn.execute(
                "SELECT panel_username FROM trials WHERE telegram_id=?", (trial_uid,)
            )).fetchone())["panel_username"]
        self.assertEqual(service_name, "kasra_1")
        self.assertEqual(trial_name, "legacytrial_test")
        self.assertEqual(reservations["kasra_1"]["kind"], "paid")
        self.assertEqual(reservations["kasra_1"]["transaction_id"], tx)
        self.assertEqual(reservations["legacytrial_test"]["kind"], "trial")

        # A new user with base "kasra" must not receive the old reserved name.
        new_uid = 9163
        await self._register(new_uid, "Kasra", 100000)
        new_tx = await self._buy(new_uid)
        self.assertEqual(
            (await db.get_service_by_transaction(new_tx))["panel_username"], "kasra_2"
        )

    async def test_bot_and_miniapp_refresh_latest_telegram_username(self):
        # Bot middleware + /start update an existing user's stored username.
        bot_uid = 9171
        await self._register(bot_uid, "oldname", 0)
        await self.feed_message("/start", bot_uid, username="NewName")
        self.assertEqual((await db.get_user(bot_uid))["username"], "NewName")
        await db.update_balance(bot_uid, 100000)
        tx = await self._buy(bot_uid)
        self.assertEqual(
            (await db.get_service_by_transaction(tx))["panel_username"], "newname_1"
        )

        # Mini App initData also refreshes the username (and clears it when removed).
        old_token = config.BOT_TOKEN
        old_webapp_token = webapp.BOT_TOKEN
        token = "123456:TEST_TOKEN_FOR_PANEL_NAMING"
        config.BOT_TOKEN = token
        webapp.BOT_TOKEN = token
        try:
            def headers(uid: int, username: str | None) -> dict:
                user = {"id": uid, "first_name": "Mini"}
                if username is not None:
                    user["username"] = username
                pairs = {
                    "auth_date": str(int(time.time())),
                    "query_id": "AAE-naming",
                    "user": json.dumps(user),
                }
                check = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
                secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
                pairs["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
                return {"X-Telegram-Init-Data": urlencode(pairs)}

            mini_uid = 9172
            await self._register(mini_uid, "oldmini", 0)
            res = await self.client.get("/api/me", headers=headers(mini_uid, "NewMini"))
            self.assertEqual(res.status, 200, await res.text())
            self.assertEqual((await db.get_user(mini_uid))["username"], "NewMini")
            await db.update_balance(mini_uid, 100000)
            mini_tx = await self._buy(mini_uid)
            self.assertEqual(
                (await db.get_service_by_transaction(mini_tx))["panel_username"],
                "newmini_1",
            )

            removed_uid = 9173
            await self._register(removed_uid, "removedname", 100000)
            res2 = await self.client.get("/api/me", headers=headers(removed_uid, None))
            self.assertEqual(res2.status, 200, await res2.text())
            self.assertIsNone((await db.get_user(removed_uid))["username"])
            removed_tx = await self._buy(removed_uid)
            self.assertEqual(
                (await db.get_service_by_transaction(removed_tx))["panel_username"],
                f"tg{removed_uid}_1",
            )
        finally:
            config.BOT_TOKEN = old_token
            webapp.BOT_TOKEN = old_webapp_token


if __name__ == "__main__":
    unittest.main()

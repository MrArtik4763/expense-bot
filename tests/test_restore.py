import asyncio
import json
import unittest
import uuid
from unittest.mock import AsyncMock, patch

import asyncpg

import bot
from restore_backup import InvalidBackup, restore
import test_bot
import test_delivery


class BackupAccessTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_owner_can_request_and_delivery_failure_is_visible(self):
        message = test_bot.FakeMessage()
        message.bot = AsyncMock()
        with patch.object(bot, "BACKUP_CHAT_ID", "202"), patch.object(
                bot, "build_postgres_backup", new_callable=AsyncMock) as build:
            await bot.cmd_backup(message)
            build.assert_not_awaited()
            message.bot.send_document.assert_not_awaited()
        with patch.object(bot, "BACKUP_CHAT_ID", "101"), patch.object(bot, "USE_POSTGRES", True), patch.object(
                bot, "build_postgres_backup", return_value=b"test"):
            message.bot.send_document.side_effect = RuntimeError("private data")
            with self.assertLogs("expense_bot", "ERROR") as logs:
                await bot.cmd_backup(message)
            self.assertNotIn("private data", str(logs.output))
            self.assertIn("Не удалось", message.answers[-1][0])
            self.assertEqual(message.bot.send_document.call_args.args[0], 101)


@unittest.skipUnless(test_delivery.DSN, "Requires TEST_DATABASE_URL")
class RestoreTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        fixture = test_delivery.InboxTests("test_worker_and_savings")
        await fixture.asyncSetUp()
        self.addAsyncCleanup(fixture.cleanup_db)
        await fixture.send(1, 1, "Батон 2,20\nКофе 4")
        await fixture.q.step()
        await bot.ensure_user(202)
        await fixture.pool.execute("""
            UPDATE users SET initial_balance_minor=-202,salary_amount_minor=5000 WHERE user_id=101;
            INSERT INTO rules(user_id, keyword, category_id)
                SELECT 101,'manual:expense:кофе',category_id FROM transactions LIMIT 1;
            INSERT INTO budgets(user_id,category_id,amount_minor,currency)
                SELECT 101,category_id,2000,'BYN' FROM transactions LIMIT 1;
            INSERT INTO recurring(user_id,amount_minor,currency,period,next_date)
                VALUES(101,250,'BYN','month','2028-03-31');
            INSERT INTO recurring_anchors SELECT id,31 FROM recurring;
            INSERT INTO recurring_runs SELECT id,'2028-02-29','pending' FROM recurring;
            INSERT INTO savings_goals(user_id,name,currency) VALUES(202,'Поездка','USD');
            INSERT INTO savings_transactions(user_id,amount_minor,currency,kind,goal_id)
                SELECT 202,101,'USD','add',id FROM savings_goals;
        """)
        self.content = await bot.build_postgres_backup()
        self.schema = "restore_test_" + uuid.uuid4().hex
        await fixture.admin.execute(f"CREATE SCHEMA {self.schema}")
        self.addAsyncCleanup(fixture.admin.execute, f"DROP SCHEMA {self.schema} CASCADE")
        self.db = await asyncpg.connect(test_delivery.DSN, server_settings={"search_path": self.schema})
        self.addAsyncCleanup(self.db.close)

    async def test_backup_survives_restart_and_parallel_workers(self):
        pool = await bot.get_pg_pool()
        await pool.execute(bot.BACKUP_SCHEDULE_SCHEMA)
        tg = AsyncMock()
        with patch.object(bot, "BACKUP_CHAT_ID", "101"), patch.object(bot, "send_backup", return_value=True) as send:
            await bot.backup_if_due(tg, pool)
            send.assert_not_awaited()
            await pool.execute("UPDATE backup_schedule SET due_at=now()-interval '3 days'")
            await pool.execute(bot.BACKUP_SCHEDULE_SCHEMA)
            await asyncio.gather(bot.backup_if_due(tg, pool), bot.backup_if_due(tg, pool))
            send.assert_awaited_once_with(tg)
            self.assertTrue(await pool.fetchval("""SELECT last_success IS NOT NULL AND attempt IS NULL
                AND due_at=last_success+interval '24 hours' FROM backup_schedule"""))
            await pool.execute(bot.BACKUP_SCHEDULE_SCHEMA)
            await bot.backup_if_due(tg, pool)
            send.assert_awaited_once()

    async def test_backup_retry_after_interruption(self):
        pool = await bot.get_pg_pool()
        await pool.execute(bot.BACKUP_SCHEDULE_SCHEMA)
        await pool.execute("UPDATE backup_schedule SET due_at=now()-interval '1 minute', attempt='old'")
        tg = AsyncMock()
        with patch.object(bot, "send_backup", return_value=False) as send:
            with patch.object(bot, "BACKUP_CHAT_ID", ""):
                await bot.backup_if_due(tg, pool)
                send.assert_not_awaited()
            with patch.object(bot, "BACKUP_CHAT_ID", "101"):
                self.assertFalse(await bot.backup_if_due(tg, pool))
                self.assertTrue(await pool.fetchval("""SELECT last_success IS NULL AND attempt IS NULL
                    AND due_at BETWEEN now()+interval '14 minutes' AND now()+interval '15 minutes'
                    FROM backup_schedule"""))
                await bot.backup_if_due(tg, pool)
                send.assert_awaited_once()
                await pool.execute("UPDATE backup_schedule SET due_at=now()-interval '1 minute'")
                send.return_value = True
                self.assertTrue(await bot.backup_if_due(tg, pool))

    async def test_rehearsal_commit_and_reuse(self):
        counts = await restore(self.db, self.content)
        self.assertTrue(all(counts.values()))
        self.assertIsNone(await self.db.fetchval("SELECT to_regclass('users')"))
        self.assertEqual(await restore(self.db, self.content, apply=True), counts)
        with self.assertRaises(InvalidBackup):
            await restore(self.db, self.content, apply=True)
        self.assertEqual(await self.db.fetchval("SELECT sum(amount_minor) FROM transactions"), 620)
        self.assertEqual(await self.db.fetchval("SELECT status FROM recurring_runs"), "pending")
        self.assertEqual(await self.db.fetchval("SELECT amount_minor FROM savings_transactions"), 101)
        self.assertIsNone(await self.db.fetchval("SELECT to_regclass('bot_jobs')"))
        new_id = await self.db.fetchval("""INSERT INTO transactions(user_id,amount_minor,currency,type)
                                         VALUES(101,125,'BYN','expense') RETURNING id""")
        self.assertGreater(new_id, max(r["id"] for r in json.loads(self.content)["tables"]["transactions"]))

    async def test_bad_amount_owner_and_late_error_leave_schema_empty(self):
        truncated = json.loads(self.content)
        truncated["tables"]["budgets"].clear()
        with self.assertRaisesRegex(InvalidBackup, "Контрольная сумма"):
            await restore(self.db, json.dumps(truncated), apply=True)
        for table, field, value, error in (
                ("transactions", "amount_minor", 999, InvalidBackup),
                ("savings_transactions", "user_id", 101, InvalidBackup),
                ("recurring_anchors", "rule_id", 999, asyncpg.ForeignKeyViolationError)):
            snapshot = json.loads(self.content)
            snapshot.pop("tables_sha256")  # Earlier v2 files have no checksum.
            snapshot["tables"][table][0][field] = value
            with self.assertRaises(error):
                await restore(self.db, json.dumps(snapshot), apply=True)
            self.assertIsNone(await self.db.fetchval("SELECT to_regclass('users')"))

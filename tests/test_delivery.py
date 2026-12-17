"""Integration tests create an isolated schema and never use DATABASE_URL."""
import asyncio
import os
import tempfile
import unittest
import uuid
from unittest.mock import AsyncMock, patch

import asyncpg
import bot
import delivery

DSN = os.getenv("TEST_DATABASE_URL", "")


@unittest.skipUnless(DSN, "Set TEST_DATABASE_URL to an isolated PostgreSQL")
class InboxTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.schema = "expense_test_" + uuid.uuid4().hex
        self.admin = await asyncpg.connect(DSN)
        await self.admin.execute(f"CREATE SCHEMA {self.schema}")
        self.pool = await asyncpg.create_pool(DSN, min_size=1, max_size=5,
            server_settings={"search_path": self.schema}, statement_cache_size=0)
        self.temp = tempfile.TemporaryDirectory()
        self.conf = patch.multiple(bot, USE_POSTGRES=True, _pg_pool=self.pool,
                                   DB_PATH=self.temp.name + "/unused.db",
                                   YANDEX_API_KEY="", GROQ_API_KEY="")
        self.conf.start()
        self.addAsyncCleanup(self.cleanup_db)
        await bot.init_db()
        await self.pool.execute(delivery.SCHEMA)
        self.tg = bot.Bot("123456:test")
        self.tg.session = AsyncMock()
        self.dp = self.dispatcher()
        self.q = delivery.Inbox(self.pool, self.tg, self.dp)

    def dispatcher(self):
        dp = bot.Dispatcher(storage=delivery.DialogStorage())
        dp.include_router(bot.build_router())
        return dp

    async def cleanup_db(self):
        self.conf.stop()
        self.temp.cleanup()
        await self.pool.close()
        await self.admin.execute(f"DROP SCHEMA {self.schema} CASCADE")
        await self.admin.close()

    async def send(self, uid, mid, text="Батон 2,20"):
        data = {"update_id": uid, "message": {"message_id": mid, "date": 1780000000,
                "chat": {"id": 101, "type": "private"}, "text": text,
                "from": {"id": 101, "is_bot": False, "first_name": "Test"}}}
        update = bot.Update.model_validate(data, context={"bot": self.tg})
        await self.q.accept(data, update, bot.now())

    async def count(self):
        return await self.pool.fetchval("SELECT count(*) FROM transactions")

    async def test_parallel_replay_and_second_purchase(self):
        await asyncio.gather(*(self.send(10, 10) for _ in range(5)))
        await self.send(11, 10)
        await self.send(12, 12)
        await asyncio.gather(self.q.step(), self.q.step())
        while await self.q.step():
            pass
        self.assertEqual(await self.count(), 2)
        self.assertEqual(self.tg.session.await_count, 2)
        self.assertEqual(await self.pool.fetchval("SELECT count(*) FROM bot_jobs"), 0)

    async def test_interrupted_transaction_and_receipt(self):
        await self.send(1, 1)
        real = self.dp.feed_update

        async def stop(*args):
            await real(*args)
            raise asyncio.CancelledError()

        with patch.object(self.dp, "feed_update", new=stop):
            with self.assertRaises(asyncio.CancelledError):
                await self.q.step()
        self.assertEqual(await self.count(), 0)
        recovered = delivery.Inbox(self.pool, self.tg, self.dispatcher())
        await recovered.step()
        self.assertEqual(await self.count(), 1)
        self.tg.session.assert_not_awaited()
        self.tg.session.side_effect = TimeoutError()
        await recovered.step()
        self.assertEqual(await self.pool.fetchval("SELECT phase FROM bot_jobs"), "output")
        self.tg.session.side_effect = None
        await self.pool.execute("UPDATE bot_jobs SET ready_at=now()")
        await recovered.step()
        self.assertEqual(await self.count(), 1)
        self.assertEqual(await self.pool.fetchval("SELECT count(*) FROM bot_jobs"), 0)

    async def test_persistent_income_dialog(self):
        await self.send(1, 1, "💰 Доход")
        await self.q.step()
        self.q.dp = self.dispatcher()
        await self.send(2, 2, "Зарплата 100")
        while await self.q.step():
            pass
        self.assertEqual(await self.pool.fetchval("SELECT type FROM transactions"), "income")

    async def test_batch_and_budget(self):
        await self.send(1, 1, "Батон 2,20\nБатон 2,20")
        while await self.q.step():
            pass
        self.assertEqual(await self.count(), 2)
        await self.pool.execute("""INSERT INTO budgets(user_id,category_id,amount,currency)
            SELECT user_id,category_id,10,currency FROM transactions LIMIT 1""")
        text, _ = await bot.budgets_view(101)
        self.assertIn("4,40", text)

    async def test_disconnect_before_commit(self):
        await self.send(44, 44)
        real = self.dp.feed_update

        async def disconnect(*args):
            await real(*args)
            delivery.connection.get().terminate()

        with patch.object(self.dp, "feed_update", new=disconnect):
            with self.assertRaises((asyncpg.InterfaceError, asyncpg.PostgresConnectionError)):
                await self.q.step()
        self.assertEqual(await self.count(), 0)
        while await self.q.step():
            pass
        self.assertEqual(await self.count(), 1)
        self.tg.session.assert_awaited_once()

    async def test_expired_income_not_recorded_as_expense(self):
        await self.send(1, 1, "💰 Доход")
        await self.q.step()
        await self.pool.execute("UPDATE bot_dialogs SET expires=now()-interval '1 day'")
        await self.send(2, 2, "Зарплата 100")
        while await self.q.step():
            pass
        self.assertEqual(await self.count(), 0)
        self.assertIn("истёк", self.tg.session.call_args.args[1].text)

    async def test_money_upgrade_rollback_and_reconciliation(self):
        # Reconstruct a pre-upgrade schema inside this disposable test namespace.
        for table, fields in bot.money.FIELDS.items():
            for field in fields:
                await self.pool.execute(f"ALTER TABLE {table} DROP COLUMN {field}_minor")
        await self.pool.execute("""DROP TABLE bot_pre_minor;
            DELETE FROM bot_migrations;
            INSERT INTO users(user_id,initial_balance,salary_amount) VALUES(3,10.05,NULL);
            INSERT INTO transactions(user_id,amount,currency,type)
            VALUES(3,0.10,'BYN','expense'),(3,0.20,'BYN','expense'),(4,1.005,'EUR','income')""")
        with self.assertRaises(ValueError):
            await bot.money.migrate_pg(self.pool)
        self.assertEqual(await self.pool.fetchval("SELECT amount FROM transactions WHERE user_id=4"), 1.005)
        await self.pool.execute("UPDATE transactions SET amount=1.01 WHERE user_id=4")
        await bot.money.migrate_pg(self.pool)
        await bot.money.migrate_pg(self.pool)
        self.assertEqual((await bot.balance_totals(3))[0][2], .30)
        self.assertEqual(await self.pool.fetchval("SELECT initial_balance_minor FROM users"), 1005)
        self.assertEqual(await self.pool.fetchval("SELECT count(*) FROM bot_pre_minor"), 5)
        await self.pool.execute("UPDATE transactions SET amount=4.75 WHERE user_id=4")
        self.assertEqual(await self.pool.fetchval("SELECT amount_minor FROM transactions WHERE user_id=4"), 475)
        await self.pool.execute("""UPDATE transactions t SET amount=b.old_value FROM bot_pre_minor b
            WHERE b.source='transactions' AND b.row_id=t.id""")
        self.assertEqual(await self.pool.fetchval("SELECT amount_minor FROM transactions WHERE user_id=4"), 101)

    async def test_worker_and_savings(self):
        worker = asyncio.create_task(self.q.run())
        try:
            await self.send(7, 7)
            for _ in range(100):
                if not await self.pool.fetchval("SELECT count(*) FROM bot_jobs"):
                    break
                await asyncio.sleep(.05)
            self.assertEqual(await self.count(), 1)
            self.tg.session.assert_awaited_once()
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
        gid = await bot.create_savings_goal(101, "test", "!", "BYN")
        for kind, amount in [("add", .1), ("add", .2), ("take", .3)]:
            _, error = await bot.record_savings(101, gid, kind, amount)
            self.assertIsNone(error)
        self.assertEqual(await bot.goal_balance(101, gid), 0)
        _, error = await bot.record_savings(101, gid, "take", .01)
        self.assertIsNotNone(error)

    async def test_confirmation_twice_after_restart(self):
        await self.send(1, 1, "Батон 1 200")
        while await self.q.step():
            pass
        self.assertEqual(await self.count(), 0)
        keyboard = self.tg.session.call_args.args[1].reply_markup.inline_keyboard
        self.assertIn("1 200,00", keyboard[0][0].text)
        self.q.dp = self.dispatcher()
        for uid in [2, 3]:
            data = {"update_id": uid, "callback_query": {
                "id": str(uid), "chat_instance": "test", "data": keyboard[0][0].callback_data,
                "from": {"id": 101, "first_name": "Test", "is_bot": False},
                "message": {"chat": {"type": "private", "id": 101}, "message_id": 41,
                            "date": 1780000000, "from": {"id": 123456, "first_name": "Test", "is_bot": True}}}}
            await self.q.accept(data, bot.Update.model_validate(data, context={"bot": self.tg}), bot.now())
            while await self.q.step():
                pass
        self.assertEqual(await self.count(), 1)
        self.assertEqual(tuple(await self.pool.fetchrow(
            "SELECT user_id,amount_minor,description FROM transactions")), (101, 120000, "Батон"))
        self.assertEqual(await self.pool.fetchval("SELECT count(*) FROM bot_jobs"), 0)

    async def test_failed_input_informs_without_saving(self):
        await self.send(4, 4)
        with patch.object(self.dp, "feed_update", side_effect=ValueError("test")):
            for _ in range(4):
                await self.pool.execute("UPDATE bot_jobs SET ready_at=now()")
                await self.q.step()
        self.assertEqual(await self.count(), 0)
        await self.q.step()
        self.assertIn("историю", self.tg.session.call_args.args[1].text)
        self.assertEqual(await self.pool.fetchval("SELECT count(*) FROM bot_jobs"), 0)

    async def test_private_rule_and_batch_without_ai(self):
        cats = await bot.get_categories(101)
        target = next(c["id"] for c in cats if c["name"] == "Продукты")
        txid = await bot.save_transaction(101, 2, "BYN", target, "Кофе")
        tx = await bot.tx_full(101, txid)
        self.assertFalse(await bot.remember_category(202, txid, bot.rule_tag(tx)))
        self.assertTrue(await bot.remember_category(101, txid, bot.rule_tag(tx)))
        self.assertFalse(await bot.rule_rows(101, "income"))
        self.assertFalse(await bot.rule_rows(202, "expense"))
        rid, name, category = (await bot.rule_rows(101, "expense"))[0]
        self.assertIsNone(bot.quick_category("кофемашина", cats, "expense", {name: category}))
        with patch.object(bot, "ai_llm", side_effect=AssertionError("unexpected AI")):
            await self.send(1, 1, "КОФЕ 4")
            await self.send(2, 2, "кофе 4\nБатон 2,20")
            while await self.q.step():
                pass
        self.assertEqual(await self.pool.fetchval(
            "SELECT count(*) FROM transactions WHERE category_id=$1", target), 4)
        text, kb = await bot.rules_view(101, "expense")
        self.assertIn("кофе → Продукты", text)
        cb = AsyncMock()
        cb.from_user.id = 101
        cb.data = kb.inline_keyboard[0][0].callback_data
        await bot.callback_handler(cb, AsyncMock())
        self.assertFalse(await bot.rule_rows(101, "expense"))
        self.assertEqual(await self.count(), 4)

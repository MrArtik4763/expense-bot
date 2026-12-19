"""Integration tests create an isolated schema and never use DATABASE_URL."""
import asyncio
import json
import os
import tempfile
import unittest
import uuid
from unittest.mock import AsyncMock, patch

import asyncpg
import bot
import delivery
import early_chat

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
        if self._testMethodName == "test_money_upgrade_rollback_and_reconciliation":
            await bot.init_postgres()
            await bot.money.migrate_pg(self.pool)
        else:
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

    async def test_webhook_retry(self):
        client = AsyncMock()
        client.set_webhook.side_effect = [TimeoutError(), True]
        info = client.get_webhook_info.return_value
        info.last_error_message = None
        info.url, info.pending_update_count = "https://example.org/webhook", 1
        with patch.object(bot, "WEBHOOK_URL", "https://example.org/"), patch("asyncio.sleep", new_callable=AsyncMock):
            await asyncio.wait_for(bot.configure_webhook(client), 2)
        self.assertEqual(client.set_webhook.await_count, 2)
        for call in client.set_webhook.await_args_list:
            self.assertFalse(call.kwargs["drop_pending_updates"])
            self.assertIn("message", call.kwargs["allowed_updates"])

    async def test_startup_first_start(self):
        for i, key in enumerate(["inline_keyboard", "keyboard"], 1):
            await self.send(i, i, "/start")
            payload = await early_chat.prepare(self.q.ingress, bot, i)
            send = AsyncMock()
            await early_chat.deliver(self.pool, i, payload, send)
            self.assertIn(key, send.await_args.args[0]["reply_markup"])
            self.assertFalse(await self.q.step())

    async def test_startup_purchase_and_interrupted_reply(self):
        await self.send(1, 1)
        intake = self.q.ingress
        self.assertEqual(await intake.startup.get(), 1)
        prepared = await asyncio.gather(*(early_chat.prepare(intake, bot, 1) for _ in range(3)))
        self.assertEqual(sum(bool(x) for x in prepared), 1)
        payload = next(x for x in prepared if x)
        self.assertEqual(await self.count(), 1)
        self.assertEqual(await self.pool.fetchval("SELECT amount_minor FROM transactions"), 220)
        with self.assertRaises(TimeoutError):
            await early_chat.deliver(self.pool, 1, payload, AsyncMock(side_effect=TimeoutError))
        await self.send(1, 1)
        await self.send(2, 1)
        self.assertTrue(await self.q.step())
        self.tg.session.assert_awaited_once()
        message = self.tg.session.call_args.args[1]
        self.assertIn("2,20", message.text)
        self.assertIn("Продукты", message.text)
        self.assertTrue(message.reply_markup.inline_keyboard[0][0].callback_data.startswith("edit_"))
        self.assertFalse(await self.q.step())
        self.assertEqual(await self.count(), 1)

    async def test_startup_respects_dialogs_and_queue_order(self):
        intake = self.q.ingress
        await self.send(1, 1, "💰 Доход")
        await self.send(2, 2, "Кофе 4")
        self.assertIsNone(await early_chat.prepare(intake, bot, 2))
        await self.q.step()
        self.assertIsNone(await early_chat.prepare(intake, bot, 2))
        await self.pool.execute("UPDATE bot_dialogs SET expires=now()-interval '1 minute'")
        self.assertIsNone(await early_chat.prepare(intake, bot, 2))
        while await self.q.step():
            pass
        self.assertEqual(await self.count(), 0)
        await self.send(3, 3, "чехол 15 100")
        self.assertIsNone(await early_chat.prepare(intake, bot, 3))
        self.assertEqual(await self.count(), 0)

    async def test_startup_menu_balance_and_keyboard(self):
        await bot.ensure_user(101)
        intake = self.q.ingress
        send = AsyncMock()
        with patch.multiple(bot, MINI_READY=True, WEBHOOK_URL="https://example.org"):
            for i, text in enumerate(["/menu", "/app", "/keyboard", "💳 Баланс", "Кофе 4"], 1):
                await self.send(i, i, text)
                payload = await early_chat.prepare(intake, bot, i)
                self.assertIsNotNone(payload)
                await asyncio.gather(*(early_chat.deliver(self.pool, i, payload, send) for _ in range(2)))
        self.assertEqual(send.await_count, 5)
        results = [call.args[0] for call in send.await_args_list]
        self.assertEqual(results[0]["reply_markup"]["inline_keyboard"][-1],
                         results[1]["reply_markup"]["inline_keyboard"][0])
        self.assertTrue(results[2]["reply_markup"]["is_persistent"])
        self.assertIn("Баланс", results[3]["text"])
        self.assertIn("Кафе и рестораны", results[4]["text"])
        self.assertFalse(await self.q.step())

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
        await self.confirm_twice(keyboard)
        self.assertEqual(await self.count(), 1)
        self.assertEqual(tuple(await self.pool.fetchrow(
            "SELECT user_id,amount_minor,description FROM transactions")), (101, 120000, "Батон"))
        self.assertEqual(await self.pool.fetchval("SELECT count(*) FROM bot_jobs"), 0)

    async def test_voice_review_after_restart(self):
        data = {"update_id": 1, "message": {"message_id": 1, "date": 1780000000,
                "chat": {"id": 101, "type": "private"},
                "voice": {"file_id": "test", "file_unique_id": "test", "duration": 3},
                "from": {"id": 101, "is_bot": False, "first_name": "Test"}}}
        await self.q.accept(data, bot.Update.model_validate(data, context={"bot": self.tg}), bot.now())
        with patch.object(bot, "transcribe_voice", return_value=("Кофе 3 75", None)):
            while await self.q.step():
                pass
        self.assertEqual(await self.count(), 0)
        keyboard = self.tg.session.call_args.args[1].reply_markup.inline_keyboard
        self.assertIn("3,75", keyboard[0][0].text)
        self.assertIn("75,00", keyboard[1][0].text)
        await self.confirm_twice(keyboard)
        self.assertEqual(await self.count(), 1)
        self.assertEqual(await self.pool.fetchval("SELECT amount_minor FROM transactions"), 375)

    async def confirm_twice(self, keyboard):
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

    async def test_v2_writes_legacy_compatibility_and_reopen(self):
        await bot.ensure_user(101)
        async with bot.db_connect() as db:
            await db.write_price("UPDATE users SET {price}=? WHERE user_id=?",
                                 (1234.56, 101), pos=0, field="initial_balance")
            await db.write_price("UPDATE users SET salary_day=?,{price}=? WHERE user_id=?",
                                 (25, 2100.01, 101), field="salary_amount")
        await bot.init_db()
        values = await self.pool.fetchrow("""SELECT initial_balance_minor,initial_balance,
            salary_amount_minor,salary_amount FROM users WHERE user_id=101""")
        self.assertEqual(tuple(values), (123456, 1234.56, 210001, 2100.01))
        await self.pool.execute("UPDATE users SET initial_balance=1.99 WHERE user_id=101")
        self.assertEqual(await self.pool.fetchval("SELECT initial_balance_minor FROM users"), 199)
        with self.assertRaises(asyncpg.CheckViolationError):
            await self.pool.execute("UPDATE users SET initial_balance=1.999 WHERE user_id=101")

    async def test_group_cancel_checks_owner_and_current_amount(self):
        await self.send(10, 10, "Кофе 4\nБатон 2,20")
        while await self.q.step():
            pass
        await bot.save_transaction(101, 9, "BYN", None, "outside")
        data = self.tg.session.call_args.args[1].reply_markup.inline_keyboard[1][0].callback_data
        cb = AsyncMock()
        cb.data = data
        await bot.batch_action(cb, 202)
        self.assertEqual(await self.count(), 3)
        await bot.batch_action(cb, 101)
        preview = cb.message.answer.call_args
        self.assertIn("6,20", preview.args[0])
        cb.data = preview.kwargs["reply_markup"].inline_keyboard[0][0].callback_data
        await self.pool.execute("UPDATE transactions SET amount_minor=500 WHERE amount_minor=400")
        await bot.batch_action(cb, 101)
        self.assertEqual(await self.count(), 3)
        current = cb.message.edit_text.call_args
        self.assertIn("7,20", current.args[0])
        cb.data = current.kwargs["reply_markup"].inline_keyboard[0][0].callback_data
        await bot.batch_action(cb, 101)
        await bot.batch_action(cb, 101)
        self.assertEqual(await self.count(), 1)
        self.assertEqual(await self.pool.fetchval("SELECT description FROM transactions"), "outside")

    async def test_missed_dates_and_double_approval(self):
        rid = await self.pool.fetchval("""INSERT INTO recurring
            (user_id,amount_minor,currency,description,period,next_date)
            VALUES(101,250,'BYN','test','month','2028-01-31') RETURNING id""")
        tg = AsyncMock()
        with patch.object(bot, "today", return_value="2028-03-31"):
            await asyncio.gather(bot.process_recurring(tg), bot.process_recurring(tg))
        self.assertEqual(await self.count(), 1)
        self.assertEqual(await self.pool.fetchval("SELECT next_date FROM recurring"), "2028-04-30")
        tg.send_message.assert_awaited_once()
        cb = AsyncMock()
        cb.data = f"miss_{rid}_view_0"
        await bot.review_recurring(cb, 101)
        args = cb.message.answer.call_args
        self.assertIn("2028-02-29", args.args[0])
        cb.data = args.kwargs["reply_markup"].inline_keyboard[0][0].callback_data
        await bot.review_recurring(cb, 202)
        self.assertEqual(await self.count(), 1)
        await asyncio.gather(bot.review_recurring(cb, 101), bot.review_recurring(cb, 101))
        self.assertEqual(await self.count(), 3)
        self.assertEqual(await self.pool.fetchval("SELECT SUM(amount_minor) FROM transactions"), 750)
        self.assertIn("2028-04-30", (await bot.recurring_view(101))[0])

    async def test_rates_and_excel_reconcile(self):
        from openpyxl import load_workbook
        cid = (await bot.get_categories(101))[0]["id"]
        for code, amount in [("USD", .01), ("USD", .01), ("BYN", 1.01)]:
            await bot.save_transaction(101, amount, code, cid, "=test")
        with patch.object(bot, "get_rates", return_value={"USD": 2}):
            report = await bot.stats_text(101, bot.today(), "Test")
            self.assertIn("1,03", report)
            self.assertIn("1 BYN = 2 USD", report)
            book = load_workbook(await bot.build_excel(101))
            self.assertEqual(book["По категориям"]["B2"].value, 1.03)
            self.assertEqual(book["Операции"]["D2"].data_type, "s")
            self.assertIn("Курсы", book.sheetnames)
        with patch.object(bot, "get_rates", side_effect=TimeoutError()):
            report = await bot.stats_text(101, bot.today(), "Test")
            self.assertIn("0,02", report)
            self.assertIn("1,01", report)
            self.assertIn("Нет курса", await bot.comparison_text(101))
            self.assertIn("Нет курса", await bot.top_text(101))
            book = load_workbook(await bot.build_excel(101))
            self.assertEqual(book["По категориям"].max_row, 3)

    async def test_v2_snapshot_excludes_queue(self):
        await self.send(1, 1, "Батон 2,20\nКофе 4")
        await self.q.step()
        data = json.loads(await bot.build_postgres_backup())
        self.assertEqual(data["version"], 2)
        tables = data["tables"]
        self.assertEqual(sum(r["amount_minor"] for r in tables["transactions"]), 620)
        self.assertEqual(len(tables["expense_batches"]), 2)
        self.assertIn("recurring_runs", tables)
        self.assertNotIn("bot_jobs", tables)
        self.assertNotIn("bot_dialogs", tables)

    async def test_mobile_controls(self):
        async def drain():
            while await self.q.step():
                pass
            return self.tg.session.call_args.args[1]

        await self.send(1, 1, "Кофе 4")
        await drain()
        await self.send(2, 2, "💰 Доход")
        await drain()
        with patch.multiple(bot, MINI_READY=True, WEBHOOK_URL="https://example.org"):
            await self.send(3, 3, "⚙ Меню")
            menu = (await drain()).reply_markup.inline_keyboard
            self.assertEqual(menu[-1][0].web_app.url, "https://example.org/app/")
            self.assertFalse(any(b.web_app for row in bot.main_menu_kb().inline_keyboard for b in row))
        for i, action in enumerate(("balance", "recent", "stats", "income", "expense", "keyboard"), 4):
            self.assertTrue(any(b.callback_data == "menu_"+action for row in menu for b in row))
            data = {"update_id":i, "callback_query":{
                "id":str(i), "chat_instance":"test", "data":"menu_"+action,
                "from":{"id":101,"first_name":"User","is_bot":False},
                "message":{"chat":{"type":"private","id":101},"message_id":50,
                           "date":1780000000,"from":{"id":123456,"first_name":"Test","is_bot":True}}}}
            await self.q.accept(data, bot.Update.model_validate(data,context={"bot":self.tg}), bot.now())
            response = await drain()
            if action == "balance":
                self.assertIn("4,00",response.text)
            if action == "recent":
                self.assertIn("Кофе",response.text)
            if action == "keyboard":
                self.assertTrue(response.reply_markup.is_persistent)
        await self.send(10, 10, "/menu")
        self.assertTrue((await drain()).reply_markup.inline_keyboard)
        await self.send(11, 11, "/keyboard")
        self.assertTrue((await drain()).reply_markup.is_persistent)
        self.assertEqual(await self.count(), 1)

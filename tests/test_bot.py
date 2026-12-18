import os
import asyncio
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import bot


class FakeSentMessage:
    async def delete(self):
        return None


class FakeMessage:
    def __init__(self, uid=101):
        self.from_user = SimpleNamespace(id=uid)
        self.answers = []
        self.documents = []
        self.edits = []

    async def answer(self, text, **kwargs):
        self.answers.append((text, kwargs))
        return FakeSentMessage()

    async def answer_document(self, document, **kwargs):
        self.documents.append((document, kwargs))
        return FakeSentMessage()

    async def edit_text(self, text, **kwargs):
        self.edits.append((text, kwargs))
        return FakeSentMessage()


class FakeCallback:
    def __init__(self, data, answer_error=None):
        self.data = data
        self.from_user = SimpleNamespace(id=101)
        self.message = FakeMessage()
        self.answer = AsyncMock(side_effect=answer_error)


class FakeState:
    def __init__(self):
        self.clear = AsyncMock()
        self.set_state = AsyncMock()
        self.update_data = AsyncMock()
        self.get_data = AsyncMock(return_value={})


class ExpenseParserTests(unittest.TestCase):
    def test_user_example_is_three_positions(self):
        items, errors = bot.parse_expense_batch("Кола 5\nпицца 10\nшорты 89")
        self.assertEqual(errors, [])
        self.assertEqual([item["description"] for item in items], ["Кола", "пицца", "шорты"])
        self.assertEqual([item["amount"] for item in items], [5.0, 10.0, 89.0])

    def test_decimals_blank_lines_and_duplicates(self):
        items, errors = bot.parse_expense_batch("кофе 5,50\r\n\r\ncoffee 2.25\r\nкофе 5,50")
        self.assertEqual(errors, [])
        self.assertEqual(len(items), 3)
        self.assertEqual(items[0]["amount"], 5.5)
        self.assertEqual(items[1]["amount"], 2.25)

    def test_number_in_description_and_last_amount(self):
        items, errors = bot.parse_expense_batch("iPhone 15 чехол 100")
        self.assertEqual(errors, [])
        self.assertEqual(items[0]["description"], "iPhone 15 чехол")
        self.assertEqual(items[0]["amount"], 100)

    def test_invalid_line_is_reported_with_number(self):
        items, errors = bot.parse_expense_batch("Кола 5\nпицца\nшорты 89")
        self.assertEqual(items, [{"description": "Кола", "amount": 5.0, "line": 1},
                                 {"description": "шорты", "amount": 89.0, "line": 3}])
        self.assertEqual(len(errors), 1)
        self.assertIn("Строка 2", errors[0])

    def test_batch_limit(self):
        items, errors = bot.parse_expense_batch("\n".join(f"Товар {i}" for i in range(1, 22)))
        self.assertEqual(items, [])
        self.assertIn("не больше 20", errors[0])

    def test_voice_amount_with_kopecks(self):
        normalized = bot.normalize_voice_amount("Читос 3 75")
        self.assertEqual(normalized, "Читос 3,75")
        self.assertEqual(bot.parse_amount(normalized), 3.75)

    def test_voice_amount_keeps_integers_and_decimals(self):
        self.assertEqual(bot.normalize_voice_amount("Кола 5"), "Кола 5")
        self.assertEqual(bot.normalize_voice_amount("кофе 5,50"), "кофе 5,50")
        self.assertEqual(bot.normalize_voice_amount("зарплата 2500"), "зарплата 2500")

    def test_page_boundaries(self):
        rows = list(range(13))
        visible, page, pages = bot.page_parts(rows, 1)
        self.assertEqual((visible, page, pages), (rows[6:12], 1, 3))
        visible, page, pages = bot.page_parts(rows, 99)
        self.assertEqual((visible, page, pages), ([12], 2, 3))

    def test_recurring_dates_handle_month_and_leap_year(self):
        self.assertEqual(bot.next_recurring_date("2026-01-31", "month"), "2026-02-28")
        self.assertEqual(bot.next_recurring_date("2024-02-29", "year"), "2025-02-28")

    def test_router_can_be_built(self):
        self.assertIsNotNone(bot.build_router())


class ExpenseDatabaseTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.old_path = bot.DB_PATH
        self.old_postgres = bot.USE_POSTGRES
        bot.DB_PATH = os.path.join(self.tempdir.name, "expenses.db")
        bot.USE_POSTGRES = False
        await bot.init_db()

    async def asyncTearDown(self):
        bot.DB_PATH = self.old_path
        bot.USE_POSTGRES = self.old_postgres
        self.tempdir.cleanup()

    def test_spoken_prices(self):
        for phrase, price in [("Кофе четыре рубля.", 4), ("батон два рубля двадцать копеек", 2.2),
                              ("такси двадцать один рубль пять копеек", 21.05),
                              ("пакет 50 копеек", .5), ("чай 3 75", 3.75), ("чашка сто двадцать рублей", 120),
                              ("батон 2 руб. 20 коп.", 2.20)]:
            self.assertEqual(bot.operation_amount(bot.normalize_voice_amount(phrase)), price, phrase)

    def test_incomplete_voice_price(self):
        for phrase in ("четыре рубля пятьдесят", "чашка сто сто двадцать рублей", "кофе два 20 копеек"):
            self.assertIsNone(bot.operation_amount(bot.normalize_voice_amount(phrase)))

    async def test_ambiguous_prices_do_not_save(self):
        message = FakeMessage()
        for text in ["чехол iPhone 15 100", "чай 2,345", "батон 4 кофе 5", "кофе 1.2.3"]:
            await bot.process_operation(message, text, "expense")
            self.assertIn("Ничего не записано", message.answers[-1][0])
        self.assertIsNone(await bot.get_user(101))

    async def test_voice_does_not_interrupt_edit(self):
        state = AsyncMock()
        state.get_state.return_value = bot.EditState.text.state
        message = FakeMessage()
        await bot.voice_handler(message, state)
        state.clear.assert_not_awaited()
        self.assertIn("/cancel", message.answers[0][0])

    async def test_edit_amount_and_category(self):
        cats = await bot.get_categories(101)
        other = (await bot.get_categories(202))[0]
        income = (await bot.get_categories(101, "income"))[0]
        txid = await bot.save_transaction(101, 2, "BYN", cats[0]["id"], "Батон")
        state = AsyncMock()
        state.get_data.return_value = {"txid": txid, "edit_version": (await bot.tx_full(101, txid))[7]}
        state.get_state.return_value = bot.EditState.text.state
        msg = FakeMessage()
        msg.text = "2,20"
        await bot.edit_text(msg, state)
        self.assertEqual(tuple((await bot.tx_full(101, txid))[1:4]), (2.2, "BYN", "Батон"))
        cb = SimpleNamespace(message=msg, from_user=msg.from_user, answer=AsyncMock(), data=f"edit_{txid}")
        await bot.callback_handler(cb, state)
        old = state.update_data.call_args.kwargs
        await bot.callback_handler(cb, state)
        state.get_data.return_value = state.update_data.call_args.kwargs
        ticket = state.get_data.return_value["edit_ticket"]
        self.assertNotEqual(ticket, old["edit_ticket"])
        for action in (f"recategorize_{txid}_{cats[1]['id']}_{old['edit_ticket']}",
                       f"closeedit_{old['edit_ticket']}", f"recategorize_{txid}_{cats[1]['id']}"):
            cb.data = action
            state.clear.reset_mock()
            await bot.callback_handler(cb, state)
            state.clear.assert_not_awaited()
            self.assertEqual((await bot.tx_full(101, txid))[5], cats[0]["name"])
        for cat in (other, income, cats[1]):
            cb.data = f"recategorize_{txid}_{cat['id']}_{ticket}"
            await bot.callback_handler(cb, state)
            expected = cats[1] if cat == cats[1] else cats[0]
            self.assertEqual((await bot.tx_full(101, txid))[5], expected["name"])
        state.get_state.return_value = None
        cb.data = f"recategorize_{txid}_{cats[0]['id']}_{ticket}"
        await bot.callback_handler(cb, state)
        self.assertEqual((await bot.tx_full(101, txid))[5], cats[1]["name"])

    async def test_health_revision(self):
        with patch.dict(os.environ, RENDER_GIT_COMMIT="ab" * 20):
            response = await bot.health(None)
            self.assertEqual(response.text, "OK")
            self.assertEqual(response.headers["X-Revision"], "ab" * 6)
        with patch.dict(os.environ, RENDER_GIT_COMMIT="invalid"):
            self.assertNotIn("X-Revision", (await bot.health(None)).headers)

    async def test_repeated_delivery(self):
        dp = AsyncMock()
        req = SimpleNamespace(app={"bot": MagicMock(), "dp": dp}, headers={},
                              json=AsyncMock(return_value={"update_id": 25}))
        self.assertEqual((await bot.telegram_webhook(req)).status, 403)
        req.headers["X-Telegram-Bot-Api-Secret-Token"] = bot.WEBHOOK_SECRET
        await asyncio.gather(bot.telegram_webhook(req), bot.telegram_webhook(req))
        dp.feed_update.assert_awaited_once()
        req.json.return_value = {"update_id": 26}
        await bot.telegram_webhook(req)
        self.assertEqual(dp.feed_update.await_count, 2)

    async def test_quick_expenses(self):
        with patch.object(bot, "ai_llm", new=AsyncMock()) as llm:
            for text, category in [("Батон 2,20", "Продукты"), ("Кофе 4", "Кафе и рестораны")]:
                message = FakeMessage()
                await bot.process_operation(message, text, "expense")
                self.assertEqual(len(message.answers), 1)
                self.assertIn(category, message.answers[0][0])
            llm.assert_not_awaited()

    async def test_empty_speechkit_fallback(self):
        tg = AsyncMock()
        tg.download_file.side_effect = lambda path, buf: buf.write(b"OggS")
        with patch.multiple(bot, YANDEX_API_KEY="test", YANDEX_FOLDER_ID="", GROQ_API_KEY="test"), \
                patch.object(bot.aiohttp, "ClientSession") as sessions:
            client = MagicMock()
            sessions.return_value.__aenter__.return_value = client
            response = client.post.return_value.__aenter__.return_value
            response.status = 200
            response.text = AsyncMock(side_effect=['{"result":" "}', "Кофе 4"])
            self.assertEqual(await bot.transcribe_voice(tg, "id"), ("Кофе 4", None))
            self.assertNotIn("folderId", client.post.call_args_list[0].kwargs["params"])

    async def test_example_creates_exactly_three_transactions(self):
        message = FakeMessage()
        with patch.object(bot, "ai_category", new=AsyncMock(
                side_effect=lambda text, categories, typ: bot.heuristic_category(
                    text, [c["name"] for c in categories], typ))):
            await bot.process_expense_input(message, "Кола 5\nпицца 10\nшорты 89")
        async with bot.db_connect() as db:
            cur = await db.execute(
                "SELECT amount,description FROM transactions WHERE user_id=? ORDER BY id", (101,))
            rows = await cur.fetchall()
        self.assertEqual(len(rows), 3)
        self.assertEqual([row[0] for row in rows], [5, 10, 89])
        self.assertEqual(sum(row[0] for row in rows), 104)
        self.assertEqual([row[1] for row in rows], ["Кола", "пицца", "шорты"])
        self.assertIn("Добавлено расходов: 3", message.answers[-1][0])

    async def test_voice_handler_passes_normalized_amount(self):
        message = FakeMessage()
        message.bot = SimpleNamespace()
        message.voice = SimpleNamespace(file_id="voice")
        state = SimpleNamespace(get_state=AsyncMock(return_value=None), clear=AsyncMock())
        process = AsyncMock()
        with patch.object(bot, "transcribe_voice", new=AsyncMock(return_value=("Читос три рубля семьдесят пять копеек", None))), \
             patch.object(bot, "process_expense_input", new=process):
            await bot.voice_handler(message, state)
        process.assert_awaited_once_with(message, "Читос 3,75", state)

    async def test_voice_review_before_recording(self):
        message = FakeMessage()
        message.bot = AsyncMock()
        message.voice = SimpleNamespace(file_id="voice")
        state = AsyncMock()
        state.get_state.return_value = bot.IncomeState.text.state
        for phrase, prices in [("Читос 3 75", [3.75, 75]), ("чехол iPhone 15 50", [15.50, 50]),
                               ("пакет 50 к", [.5]), ("кофе четыре такси семь", [7])]:
            with patch.object(bot, "transcribe_voice", return_value=(phrase, None)), patch.object(
                    bot, "process_operation") as process:
                await bot.voice_handler(message, state)
                process.assert_not_awaited()
            draft = state.update_data.call_args.kwargs
            self.assertEqual(draft["typ"], "income")
            self.assertEqual([opt[1] for opt in draft["options"]], prices)
            self.assertIn(phrase, message.answers[-1][0])
        state.get_data.return_value = draft
        state.get_state.return_value = bot.PriceState.choosing.state
        state.clear.reset_mock()
        await bot.choose_price(FakeCallback(f"price_{draft['ticket']}_-1"), state)
        state.clear.assert_not_awaited()
        await bot.choose_price(FakeCallback(f"price_{draft['ticket']}_edit"), state)
        state.set_state.assert_awaited_with(bot.IncomeState.text)

    async def test_large_voice_and_unsupported_prices_keep_income_mode(self):
        tg = AsyncMock()
        tg.get_file.return_value = SimpleNamespace(file_size=1_000_001)
        text, error = await bot.transcribe_voice(tg, "id")
        tg.download_file.assert_not_awaited()
        self.assertIsNone(text)
        self.assertIn("1 МБ", error)
        message = FakeMessage()
        message.bot = tg
        message.voice = SimpleNamespace(file_id="voice")
        state = AsyncMock()
        state.get_state.return_value = bot.IncomeState.text.state
        for phrase in ("зарплата 10 долларов", "зарплата 2 тысячи", "премия минус пять рублей"):
            with patch.object(bot, "transcribe_voice", return_value=(phrase, None)):
                await bot.voice_handler(message, state)
            self.assertIn("Ничего не записано", message.answers[-1][0])
        with patch.object(bot, "get_user", return_value={"currency": "USD"}), patch.object(
                bot, "transcribe_voice", return_value=("премия сто рублей", None)):
            await bot.voice_handler(message, state)
            self.assertIn("Ничего не записано", message.answers[-1][0])
        state.clear.assert_not_awaited()

    async def test_invalid_batch_saves_nothing(self):
        message = FakeMessage()
        await bot.process_expense_input(message, "Кола 5\nпицца\nшорты 89")
        async with bot.db_connect() as db:
            cur = await db.execute("SELECT COUNT(*) FROM transactions WHERE user_id=?", (101,))
            count = (await cur.fetchone())[0]
        self.assertEqual(count, 0)
        self.assertIn("Ничего не сохранено", message.answers[-1][0])

    async def test_saved_data_survives_new_process(self):
        await bot.ensure_user(101)
        categories = await bot.get_categories(101)
        txid = await bot.save_transaction(101, 89, "BYN", categories[0]["id"], "шорты")
        self.assertIsNotNone(txid)
        code = (
            "import sqlite3,sys; "
            "con=sqlite3.connect(sys.argv[1]); "
            "row=con.execute('SELECT amount,description FROM transactions WHERE user_id=101').fetchone(); "
            "assert row == (89.0, 'шорты'), row; "
            "con.close()"
        )
        result = await __import__("asyncio").to_thread(
            subprocess.run, [sys.executable, "-c", code, bot.DB_PATH],
            capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        await bot.init_db()
        self.assertIsNotNone(await bot.tx_full(101, txid))

    async def test_new_category_keeps_operation_in_state(self):
        message = FakeMessage()
        state = SimpleNamespace(set_state=AsyncMock(), update_data=AsyncMock())
        with patch.object(bot, "ai_category", new=AsyncMock(return_value="Новая категория")), \
             patch.object(bot, "ai_description", new=AsyncMock(return_value="Покупка")):
            await bot.process_operation(message, "покупка 12", "expense", state)
        state.update_data.assert_awaited_once_with(
            amount=12, currency="BYN", description="Покупка", typ="expense")
        async with bot.db_connect() as db:
            cur = await db.execute("SELECT COUNT(*) FROM transactions WHERE user_id=?", (101,))
            self.assertEqual((await cur.fetchone())[0], 0)

    async def test_salary_uses_second_number_as_amount(self):
        await bot.ensure_user(101)
        message = FakeMessage()
        message.text = "25 2500"
        state = SimpleNamespace(
            get_data=AsyncMock(return_value={"salary": True}), clear=AsyncMock())
        await bot.recur_text(message, state)
        user = await bot.get_user(101)
        self.assertEqual(user["salary_day"], 25)
        self.assertEqual(user["salary_amount"], 2500)

    async def test_recurring_is_saved_only_once(self):
        await bot.ensure_user(101)
        categories = await bot.get_categories(101)
        async with bot.db_connect() as db:
            cur = await db.execute("""INSERT INTO recurring
                (user_id,amount,currency,category_id,description,period,next_date)
                VALUES(?,?,?,?,?,?,?)""",
                (101, 30, "BYN", categories[0]["id"], "интернет", "day", bot.today()))
            rid = cur.lastrowid
            await db.commit()
        telegram = SimpleNamespace(send_message=AsyncMock())
        await bot.process_recurring(telegram)
        await bot.process_recurring(telegram)
        async with bot.db_connect() as db:
            cur = await db.execute("SELECT COUNT(*) FROM transactions WHERE user_id=?", (101,))
            self.assertEqual((await cur.fetchone())[0], 1)
            cur = await db.execute("SELECT next_date FROM recurring WHERE id=?", (rid,))
            self.assertNotEqual((await cur.fetchone())[0], bot.today())
        telegram.send_message.assert_awaited_once()

    async def test_legacy_savings_without_goal_can_be_undone(self):
        async with bot.db_connect() as db:
            cur = await db.execute("""INSERT INTO savings_transactions
                (user_id,amount,currency,kind,note,created_at,goal_id)
                VALUES(?,?,?,?,?,?,NULL)""", (101, 10, "BYN", "add", "Старое", bot.now()))
            txid = cur.lastrowid
            await db.commit()
        message = FakeMessage()
        await bot.undo_savings_id(message, txid)
        async with bot.db_connect() as db:
            cur = await db.execute("SELECT COUNT(*) FROM savings_transactions WHERE id=?", (txid,))
            self.assertEqual((await cur.fetchone())[0], 0)

    async def test_expired_callback_still_returns_report(self):
        await bot.ensure_user(101)
        error = bot.TelegramBadRequest(
            method="answerCallbackQuery",
            message="Bad Request: query is too old and response timeout expired or query ID is invalid")
        callback = FakeCallback("stats_day", answer_error=error)
        await bot.callback_handler(callback, FakeState())
        callback.answer.assert_awaited_once()
        self.assertIn("Сегодня", callback.message.answers[-1][0])

    async def test_every_stats_button_works_with_empty_history(self):
        await bot.ensure_user(101)
        actions = ["day", "week", "month", "compare", "top", "charts", "search", "excel"]
        for action in actions:
            with self.subTest(action=action):
                callback = FakeCallback(f"stats_{action}")
                await bot.callback_handler(callback, FakeState())
                self.assertTrue(callback.message.answers or callback.message.documents)
                if action == "excel":
                    self.assertEqual(len(callback.message.documents), 1)

    async def test_old_stats_menu_restarts_onboarding_after_reset(self):
        self.assertIsNone(await bot.get_user(101))
        callback = FakeCallback("stats_day")
        state = FakeState()
        await bot.callback_handler(callback, state)
        self.assertIn("Выбери основную валюту", callback.message.answers[-1][0])
        self.assertIsNone(await bot.get_user(101))

        callback = FakeCallback("curr_BYN")
        await bot.callback_handler(callback, state)
        user = await bot.get_user(101)
        self.assertIsNotNone(user)
        self.assertEqual(user["currency"], "BYN")
        state.set_state.assert_awaited_once_with(bot.OnboardState.balance)
        self.assertIn("начальный баланс", callback.message.answers[-1][0])


if __name__ == "__main__":
    unittest.main()

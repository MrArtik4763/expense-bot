"""Private chat shortcuts available while Telegram models are loading."""
import asyncio
import json
import logging
import re

import aiohttp

import ingress

log = logging.getLogger(__name__)

KEYBOARD_TEXT = "Клавиатура включена. Если она скрыта, нажми значок клавиатуры у поля ввода или /menu."
REPLY_MARKUP = {
    "keyboard": [[{"text": label} for label in pair] for pair in (
        ("💸 Расход", "💰 Доход"), ("💳 Баланс", "📊 Статистика"), ("📋 Операции", "⚙️ Меню"))],
    "resize_keyboard": True, "is_persistent": True, "one_time_keyboard": False,
}
MENU = [
    ("💸 Расход", "menu_expense"), ("💰 Доход", "menu_income"),
    ("💳 Баланс", "menu_balance"), ("📊 Статистика", "menu_stats"),
    ("📋 Операции", "menu_recent"), ("⌨️ Клавиатура", "menu_keyboard"),
    ("🏦 Накопления", "menu_savings"), ("🎯 Бюджеты", "menu_budgets"),
    ("🔁 Регулярные", "menu_recurring"), ("📂 Категории", "menu_categories"),
    ("🔍 Поиск", "menu_search"), ("📥 Excel", "menu_excel"),
    ("🔔 Напоминания", "menu_reminders"), ("⚙️ Настройки", "menu_settings"),
    ("❓ Помощь", "menu_help"),
]


def launch_markup(url):
    return {"inline_keyboard": [[{"text": "Открыть приложение", "web_app": {"url": url.rstrip("/") + "/app/"}}]]}


def menu_markup(url):
    buttons = [{"text": text, "callback_data": data} for text, data in MENU]
    rows = [buttons[i:i+2] for i in range(0, len(buttons), 2)]
    if url and url.startswith("https://"):
        rows.extend(launch_markup(url)["inline_keyboard"])
    return {"inline_keyboard": rows}


def transaction_markup(txid, remember=None):
    rows = [[{"text": "✏️ Изменить", "callback_data": f"edit_{txid}"},
             {"text": "↩️ Отменить", "callback_data": f"undo_{txid}"}]]
    if remember:
        rows.append([{"text": "📌 Запомнить для этого названия",
                      "callback_data": f"remember_{txid}_{remember}"}])
    return {"inline_keyboard": rows}


async def reply(core, db, bot_id, uid, message):
    sender = message.get("from") or {}
    text = message.get("text")
    if (message["chat"].get("type") != "private" or uid <= 0 or type(sender.get("id")) is not int
            or sender.get("id") != uid or message.get("message_id", 0) <= 0
            or sender.get("is_bot") is not False or not sender.get("first_name")
            or type(message.get("date")) is not int or not isinstance(text, str)
            or message.get("business_connection_id") or message.get("message_thread_id")):
        return
    url = core.WEBHOOK_URL if core.MINI_READY else None
    if text == "/app" and url and url.startswith("https://"):
        return "Money Wealth", launch_markup(url)
    ident = f"{bot_id}/{uid}/{uid}/None/default"
    # Defer even expired states to the dispatcher. It warns instead of saving an expense.
    if await db.fetchval("SELECT 1 FROM bot_dialogs WHERE ident=$1 AND state IS NOT NULL", ident):
        return
    if text == "/start":
        if not await core.get_user(uid):
            await core.ensure_user(uid)
            buttons = [{"text": c, "callback_data": f"curr_{c}"} for c in core.CURRENCIES]
            return ("👋 Привет! Я помогу вести доходы и расходы.\n\nВыбери основную валюту:",
                    {"inline_keyboard": [buttons[i:i+3] for i in range(0, len(buttons), 3)]})
        return ("Главное меню. Напиши трату или список трат — каждая строка станет отдельной операцией.",
                REPLY_MARKUP)
    if text in ("/menu", "⚙ Меню", "⚙️ Меню"):
        return "⚙️ <b>Меню</b>", menu_markup(url)
    if text == "/keyboard":
        return KEYBOARD_TEXT, REPLY_MARKUP
    if text == "💳 Баланс":
        summary = await core.balance_text(uid)
        if summary:
            return summary, REPLY_MARKUP
        return
    if not re.fullmatch(r"[а-яёa-z]{2,40} [0-9]{1,12}(?:[.,][0-9]{1,2})?", text, re.I):
        return
    amount = core.operation_amount(text)
    if not amount:
        return
    description = core.heuristic_description(text, amount, "expense")
    currency, categories, category = await core.operation_context(uid, description, "expense")
    cat = next((c for c in categories if c["name"] == category), None)
    if not cat:
        return
    txid, summary = await core.store_operation(uid, amount, currency, cat, description, "expense")
    return summary, transaction_markup(txid)


async def prepare(intake, core, update_id):
    async with intake.pool.acquire() as db, db.transaction():
        job = await db.fetchrow("""SELECT peer,payload FROM bot_jobs j
            WHERE update_id=$1 AND phase='input' AND attempts=0 AND ready_at<=now()
            AND NOT EXISTS (SELECT 1 FROM bot_jobs older WHERE older.peer=j.peer
                AND older.phase!='failed' AND older.update_id<j.update_id)
            FOR UPDATE OF j SKIP LOCKED""", update_id)
        if not job:
            return
        message = json.loads(job["payload"]).get("message")
        if not message:
            return
        token = ingress.connection.set(db)
        try:
            result = await reply(core, db, intake.bot_id, job["peer"], message)
        finally:
            ingress.connection.reset(token)
        if not result:
            return
        text, markup = result
        request = {"chat_id": job["peer"], "text": text, "parse_mode": "HTML", "reply_markup": markup}
        # Same outbox format as delivery.Inbox, including after a crash or network error.
        payload = json.dumps([[False, json.dumps(request)]])
        await db.execute("UPDATE telegram_updates SET processed_at=clock_timestamp()::text WHERE update_id=$1",
                         update_id)
        await db.execute("UPDATE bot_jobs SET phase='output',payload=$2,ready_at=now() WHERE update_id=$1",
                         update_id, payload)
        return payload


async def deliver(pool, update_id, payload, send):
    async with pool.acquire() as db, db.transaction():
        claimed = await db.fetchval("""SELECT 1 FROM bot_jobs WHERE update_id=$1 AND phase='output'
            AND attempts=0 AND payload=$2 FOR UPDATE SKIP LOCKED""", update_id, payload)
        if not claimed:
            return
        await send(json.loads(json.loads(payload)[0][1]))
        await db.execute("DELETE FROM bot_jobs WHERE update_id=$1", update_id)
        log.info("job=%s phase=startup result=sent", update_id)


async def run(intake, core):
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=7)) as session:
        async def send(body):
            async with session.post(f"https://api.telegram.org/bot{core.TOKEN}/sendMessage",
                                    json=body, ssl=core.SSL_CTX, allow_redirects=False) as response:
                if response.status != 200 or not (await response.json()).get("ok"):
                    raise RuntimeError("Telegram did not confirm delivery")

        while not intake.ready.is_set():
            try:
                update_id = await asyncio.wait_for(intake.startup.get(), 1)
            except asyncio.TimeoutError:
                continue
            if intake.ready.is_set():
                break
            try:
                payload = await prepare(intake, core, update_id)
                if payload:
                    await deliver(intake.pool, update_id, payload, send)
            except Exception as exc:
                log.warning("job=%s phase=startup fallback=%s", update_id, type(exc).__name__)

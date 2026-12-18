"""PostgreSQL webhook inbox. One row lock owns an attempt until commit or disconnect."""
import asyncio
import json
import logging
import time
from contextvars import ContextVar

from aiogram.fsm.storage.base import BaseStorage, StorageKey
from aiogram.methods import SendMessage, EditMessageText
from aiogram.types import Update
from aiogram.exceptions import TelegramBadRequest

log = logging.getLogger(__name__)
connection = ContextVar("update_connection", default=None)
responses = ContextVar("update_responses", default=None)
SCHEMA = """
CREATE TABLE IF NOT EXISTS bot_jobs (
    update_id BIGINT PRIMARY KEY, peer BIGINT NOT NULL, payload TEXT,
    phase TEXT NOT NULL DEFAULT 'input', attempts INTEGER NOT NULL DEFAULT 0,
    ready_at TIMESTAMPTZ NOT NULL DEFAULT now(), created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    error_code TEXT);
CREATE INDEX IF NOT EXISTS bot_jobs_peer ON bot_jobs(peer, update_id);
CREATE TABLE IF NOT EXISTS bot_dialogs (
    ident TEXT PRIMARY KEY, state TEXT, data TEXT NOT NULL DEFAULT '{}',
    expires TIMESTAMPTZ NOT NULL DEFAULT now() + interval '24 hours');
CREATE TABLE IF NOT EXISTS bot_message_keys (
    bot_id BIGINT, chat_id BIGINT, message_id BIGINT, update_id BIGINT NOT NULL,
    PRIMARY KEY(bot_id,chat_id,message_id));
"""


class DialogStorage(BaseStorage):
    """Used only by the webhook dispatcher, on the same connection as the ledger."""
    @staticmethod
    def key(key):
        return f"{key.bot_id}/{key.chat_id}/{key.user_id}/{key.thread_id}/{key.destiny}"

    async def read(self, key):
        return await connection.get().fetchrow(
            "SELECT state,data FROM bot_dialogs WHERE ident=$1 AND expires>now()", self.key(key))

    async def get_state(self, key):
        row = await self.read(key)
        return row["state"] if row else None

    async def get_data(self, key):
        row = await self.read(key)
        return json.loads(row["data"]) if row else {}

    async def set_state(self, key, state=None):
        await connection.get().execute("""
            INSERT INTO bot_dialogs(ident,state) VALUES($1,$2)
            ON CONFLICT(ident) DO UPDATE SET state=excluded.state, expires=excluded.expires,
            data=CASE WHEN bot_dialogs.expires<=now() THEN '{}' ELSE bot_dialogs.data END
        """, self.key(key), getattr(state, "state", state))

    async def set_data(self, key, data):
        await connection.get().execute("""
            INSERT INTO bot_dialogs(ident,data) VALUES($1,$2)
            ON CONFLICT(ident) DO UPDATE SET data=excluded.data,expires=excluded.expires,
            state=CASE WHEN bot_dialogs.expires<=now() THEN NULL ELSE bot_dialogs.state END
        """, self.key(key), json.dumps(data, ensure_ascii=False))

    async def close(self):
        pass


async def receipt(message, text, *, reply_markup=None, edit=False):
    """Defer financial confirmations until after the database commit."""
    send = message.edit_text if edit else message.answer
    if responses.get() is None:
        return await send(text, reply_markup=reply_markup)
    method = send(text, reply_markup=reply_markup)
    responses.get().append([edit, method.model_dump_json(exclude_defaults=True)])


class Inbox:
    def __init__(self, pool, bot, dp):
        self.pool, self.bot, self.dp = pool, bot, dp
        self.wake = asyncio.Event()
        self.next_cleanup = 0

    async def accept(self, data, update, stamp):
        msg = update.message
        if update.callback_query:
            msg = update.callback_query.message
        peer = msg.chat.id if msg else update.update_id
        async with self.pool.acquire() as db, db.transaction():
            claimed = await db.fetchval("""INSERT INTO telegram_updates(update_id,received_at)
                VALUES($1,$2) ON CONFLICT DO NOTHING RETURNING update_id""", update.update_id, stamp)
            if claimed is None:
                return
            if update.message and msg.message_id:
                key = await db.fetchval("""INSERT INTO bot_message_keys VALUES($1,$2,$3,$4)
                    ON CONFLICT DO NOTHING RETURNING update_id""",
                    self.bot.id, peer, msg.message_id, claimed)
                if key is None:
                    await db.execute("UPDATE telegram_updates SET processed_at=$2 WHERE update_id=$1", claimed, stamp)
                    return
            await db.execute("INSERT INTO bot_jobs(update_id,peer,payload) VALUES($1,$2,$3)",
                             claimed, peer, json.dumps(data, ensure_ascii=False))
        self.wake.set()

    async def dispatch(self, db, job):
        uid = job["update_id"]
        if job["phase"] == "output":
            pending = json.loads(job["payload"])
            edit, payload = pending.pop(0)
            method = (EditMessageText if edit else SendMessage).model_validate_json(payload)
            try:
                await self.bot(method)
            except TelegramBadRequest as exc:
                if not edit or "message is not modified" not in str(exc):
                    raise
        else:
            pending = []
            token = connection.set(db)
            out = responses.set(pending)
            try:
                update = Update.model_validate_json(job["payload"], context={"bot": self.bot})
                msg = update.message
                expired = False
                if msg and msg.from_user:
                    key = StorageKey(bot_id=self.bot.id, chat_id=msg.chat.id, user_id=msg.from_user.id)
                    expired = await db.fetchval("""DELETE FROM bot_dialogs WHERE ident=$1
                        AND expires<=now() AND state IS NOT NULL RETURNING state""", DialogStorage.key(key))
                if expired and not (msg.text or "").startswith("/"):
                    await receipt(msg, "Предыдущий диалог истёк. Ничего не записано. Выбери действие заново.")
                else:
                    await self.dp.feed_update(self.bot, update)
                await db.execute("""UPDATE telegram_updates SET processed_at=clock_timestamp()::text
                                    WHERE update_id=$1""", uid)
            finally:
                responses.reset(out)
                connection.reset(token)
        if pending:
            await db.execute("""UPDATE bot_jobs SET phase='output',payload=$2,attempts=0,
                              ready_at=now(),error_code=NULL WHERE update_id=$1""", uid, json.dumps(pending))
        else:
            await db.execute("DELETE FROM bot_jobs WHERE update_id=$1", uid)

    async def step(self):
        async with self.pool.acquire() as db, db.transaction():
            job = await db.fetchrow("""SELECT j.* FROM bot_jobs j
                WHERE phase!='failed' AND ready_at<=now() AND NOT EXISTS (
                    SELECT 1 FROM bot_jobs older WHERE older.peer=j.peer AND older.phase!='failed'
                    AND older.update_id<j.update_id)
                ORDER BY ready_at,update_id LIMIT 1 FOR UPDATE OF j SKIP LOCKED""")
            if not job:
                return False
            started = time.monotonic()
            try:
                async with db.transaction():
                    await asyncio.wait_for(self.dispatch(db, job), timeout=120)
                log.info("job=%s phase=%s result=ok elapsed_ms=%d", job["update_id"], job["phase"],
                         (time.monotonic() - started) * 1000)
            except Exception as exc:
                tries = job["attempts"] + 1
                code = type(exc).__name__
                log.warning("job=%s phase=%s attempt=%s error=%s", job["update_id"], job["phase"], tries, code)
                if tries >= 4:
                    original = json.loads(job["payload"]) if job["phase"] == "input" else {}
                    source = original.get("message") or original.get("callback_query", {}).get("message", {})
                    if source.get("chat", {}).get("type") == "private":
                        # The savepoint was rolled back. Tell the owner without replaying the input.
                        msg = SendMessage(chat_id=job["peer"], text=(
                            "Не удалось завершить действие. Проверь историю операций перед повтором. "
                            f"Номер события: {job['update_id']}"))
                        payload = json.dumps([[False, msg.model_dump_json(exclude_defaults=True)]])
                        await db.execute("""UPDATE bot_jobs SET phase='output',payload=$2,attempts=0,
                            error_code=$3,ready_at=now() WHERE update_id=$1""", job["update_id"], payload, code)
                    else:
                        await db.execute("""UPDATE bot_jobs SET phase='failed',payload=NULL,
                            attempts=$2,error_code=$3 WHERE update_id=$1""", job["update_id"], tries, code)
                else:
                    await db.execute("""UPDATE bot_jobs SET attempts=$2,error_code=$3,
                        ready_at=clock_timestamp()+$4 * interval '1 second' WHERE update_id=$1""",
                        job["update_id"], tries, code, float(max(2**tries, getattr(exc, "retry_after", 0))))
            return True

    async def run(self):
        while True:
            try:
                self.wake.clear()
                if time.monotonic() >= self.next_cleanup:
                    await self.pool.execute("""
                        DELETE FROM bot_dialogs WHERE expires<=now() AND state IS NULL;
                        UPDATE bot_dialogs SET data='{}' WHERE expires<=now() AND data!='{}';
                        DELETE FROM bot_jobs WHERE phase='failed' AND created_at<now()-interval '7 days';
                        UPDATE bot_jobs SET payload=NULL,phase='failed',error_code='Expired'
                        WHERE phase!='failed' AND created_at<now()-interval '24 hours';
                    """)
                    self.next_cleanup = time.monotonic() + 1800
                if await self.step():
                    continue
                async with self.pool.acquire() as db:
                    delay = await db.fetchval("""SELECT EXTRACT(epoch FROM min(ready_at)-now())
                        FROM bot_jobs WHERE phase!='failed'""")
                try:
                    await asyncio.wait_for(self.wake.wait(), 60 if delay is None else min(60, max(.5, float(delay))))
                except asyncio.TimeoutError:
                    pass
            except Exception as exc:
                log.error("Inbox worker: %s", type(exc).__name__)
                await asyncio.sleep(3)

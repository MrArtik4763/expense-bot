"""Durable webhook intake, independent of Telegram UI/model imports."""
import asyncio
from contextvars import ContextVar
import json

connection = ContextVar("update_connection", default=None)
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


class InvalidEnvelope(ValueError):
    pass


def identifier(value):
    if type(value) is not int or not -(2**63) <= value < 2**63:
        raise InvalidEnvelope()
    return value


def envelope(data):
    """Read routing keys only. The worker validates the complete Update before dispatch."""
    if not isinstance(data, dict):
        raise InvalidEnvelope()
    update_id = identifier(data.get("update_id"))
    message = data.get("message")
    callback = data.get("callback_query")
    if callback is not None:
        if message is not None or not isinstance(callback, dict):
            raise InvalidEnvelope()
        message = callback.get("message")
    if message is None:
        return update_id, update_id, None
    if not isinstance(message, dict) or not isinstance(message.get("chat"), dict):
        raise InvalidEnvelope()
    peer = identifier(message["chat"].get("id"))
    # Different button presses on the same Telegram message are independent events.
    message_id = identifier(message.get("message_id")) if callback is None else None
    return update_id, peer, message_id


class Ingress:
    def __init__(self, pool, bot_id):
        self.pool = pool
        self.bot_id = bot_id
        self.wake = asyncio.Event()
        self.ready = asyncio.Event()
        # A bounded hint only. PostgreSQL remains the source of truth.
        self.startup = asyncio.Queue(maxsize=128)

    async def accept(self, data, stamp):
        update_id, peer, message_id = envelope(data)
        async with self.pool.acquire() as db, db.transaction():
            claimed = await db.fetchval("""INSERT INTO telegram_updates(update_id,received_at)
                VALUES($1,$2) ON CONFLICT DO NOTHING RETURNING update_id""", update_id, stamp)
            if claimed is None:
                return
            if message_id:
                key = await db.fetchval("""INSERT INTO bot_message_keys VALUES($1,$2,$3,$4)
                    ON CONFLICT DO NOTHING RETURNING update_id""",
                    self.bot_id, peer, message_id, claimed)
                if key is None:
                    await db.execute("UPDATE telegram_updates SET processed_at=$2 WHERE update_id=$1", claimed, stamp)
                    return
            await db.execute("INSERT INTO bot_jobs(update_id,peer,payload) VALUES($1,$2,$3)",
                             claimed, peer, json.dumps(data, ensure_ascii=False))
        self.wake.set()
        if not self.ready.is_set() and message_id and not self.startup.full():
            self.startup.put_nowait(update_id)
            if data["message"]["chat"].get("type") == "private":
                return peer

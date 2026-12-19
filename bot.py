from __future__ import annotations

import os
import sys
import miniapp
import ingress
import early_chat
import money
from decimal import Decimal, ROUND_HALF_UP
import re
import io
import ssl
import csv
import json
import html
import time
from calendar import monthrange
import asyncio
import hmac
import hashlib
import secrets
import logging
import aiosqlite
import asyncpg
import aiohttp
import certifi
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from datetime import datetime, timedelta, timezone
from collections import defaultdict

from aiohttp import web


def load_chat():
    """Import Telegram models off the HTTP event loop during a PostgreSQL cold start."""
    global delivery, receipt, Bot, Dispatcher, F, Router, DefaultBotProperties, Command, CommandStart
    global TelegramBadRequest, Message, InlineKeyboardButton, BufferedInputFile, CallbackQuery, Update
    global BotCommand, InlineKeyboardBuilder, FSMContext, MemoryStorage, MAIN_KB, SAVINGS_KB
    global BatchState, PriceState, CatState, CustomCatState, OnboardState, IncomeState, ExpenseState
    global EditState, BudgetState, RecurState, SavingsState, SearchState, MenuMiddleware

    import delivery
    from delivery import receipt
    from aiogram import Bot, Dispatcher, F, Router
    from aiogram.client.default import DefaultBotProperties
    from aiogram.filters import Command, CommandStart
    from aiogram.exceptions import TelegramBadRequest
    from aiogram.types import (Message, InlineKeyboardButton, BufferedInputFile,
                               CallbackQuery, Update, BotCommand)
    from aiogram.utils.keyboard import InlineKeyboardBuilder
    from aiogram.fsm.context import FSMContext
    from aiogram.fsm.storage.memory import MemoryStorage
    from chat_ui import (MAIN_KB, SAVINGS_KB, BatchState, PriceState, CatState, CustomCatState,
                         OnboardState, IncomeState, ExpenseState, EditState, BudgetState,
                         RecurState, SavingsState, SearchState, MenuMiddleware)


logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("expense_bot")

TOKEN = os.getenv("BOT_TOKEN", "")
WEBHOOK_SECRET = hmac.new(TOKEN.encode(), b"expense-bot/webhook", "sha256").hexdigest()
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")
YANDEX_API_KEY = os.getenv("YANDEX_API_KEY", "")
YANDEX_FOLDER_ID = os.getenv("YANDEX_FOLDER_ID", "")
YANDEX_MODEL = os.getenv("YANDEX_MODEL", "aliceai-llm-flash")
GROQ_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-20b")
GROQ_TRANSCRIPTION_MODEL = os.getenv(
    "GROQ_TRANSCRIPTION_MODEL", os.getenv("GROQ_WHISPER_MODEL", "whisper-large-v3"))
DEFAULT_DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "expenses.db")
DB_PATH = os.getenv("DATABASE_PATH", DEFAULT_DB_PATH)
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
USE_POSTGRES = bool(DATABASE_URL)
REQUIRE_POSTGRES = os.getenv("REQUIRE_POSTGRES", "").lower() in {"1", "true", "yes"}
BACKUP_CHAT_ID = os.getenv("BACKUP_CHAT_ID", "")
MINI_READY = False
WEBHOOK_URL = os.getenv("WEBHOOK_URL", "")
PORT = int(os.getenv("PORT", 10000))
SSL_CTX = ssl.create_default_context(cafile=certifi.where())
PAGE_SIZE = 6
MAX_BATCH_ITEMS = 20

CURRENCIES = ["BYN", "RUB", "USD", "EUR", "PLN", "UAH"]
SYMBOLS = {"BYN": "Br", "RUB": "₽", "USD": "$", "EUR": "€", "PLN": "zł", "UAH": "₴"}
DEFAULT_CATS = {
    "expense": ["Продукты", "Кафе и рестораны", "Транспорт", "Жильё и ЖКХ",
                "Здоровье", "Развлечения", "Одежда", "Связь и подписки",
                "Образование", "Подарки", "Другое"],
    "income": ["Зарплата", "Подработка", "Подарок", "Возврат", "Другой доход"],
}
CAT_EMOJI = {"Продукты": "🛒", "Кафе и рестораны": "☕", "Транспорт": "🚌",
             "Жильё и ЖКХ": "🏠", "Здоровье": "💊", "Развлечения": "🎮",
             "Одежда": "👕", "Связь и подписки": "📱", "Образование": "📚",
             "Подарки": "🎁", "Другое": "📦", "Зарплата": "💼",
             "Подработка": "🛠", "Подарок": "🎁", "Возврат": "↩️", "Другой доход": "💵"}
MONTHS_RU = ["январь", "февраль", "март", "апрель", "май", "июнь",
             "июль", "август", "сентябрь", "октябрь", "ноябрь", "декабрь"]
MONTHS_GEN = ["января", "февраля", "марта", "апреля", "мая", "июня",
              "июля", "августа", "сентября", "октября", "ноября", "декабря"]
RECUR_PERIODS = {"day": "каждый день", "week": "раз в неделю",
                 "month": "раз в месяц", "year": "раз в год"}
FX_CACHE = {}

def local_now():
    return datetime.now(timezone(timedelta(hours=3))).replace(tzinfo=None)


def now():
    return local_now().strftime("%Y-%m-%d %H:%M:%S")


def today():
    return local_now().strftime("%Y-%m-%d")


def month_start(offset=0):
    d = local_now().replace(day=1)
    y, m = d.year, d.month + offset
    while m < 1:
        m += 12
        y -= 1
    while m > 12:
        m -= 12
        y += 1
    return f"{y:04d}-{m:02d}-01"


def prev_month_same_day():
    d = local_now()
    first = d.replace(day=1)
    prev_last = first - timedelta(days=1)
    return prev_last.replace(day=min(d.day, prev_last.day)).strftime("%Y-%m-%d")


def fmt(amount, currency=None):
    s = f"{amount:,.2f}".replace(",", " ").replace(".", ",")
    return f"{s} {SYMBOLS.get(currency, currency)}" if currency else s


def parse_amount(text):
    return operation_amount(text)


_SPOKEN = dict(zip(
    "ноль один два три четыре пять шесть семь восемь девять десять одиннадцать двенадцать тринадцать четырнадцать пятнадцать шестнадцать семнадцать восемнадцать девятнадцать".split(),
    range(20)))
_SPOKEN.update(одна=1, две=2)
_TENS = dict(zip("двадцать тридцать сорок пятьдесят шестьдесят семьдесят восемьдесят девяносто".split(), range(20, 100, 10)))


_HUNDREDS = dict(zip("сто двести триста четыреста пятьсот шестьсот семьсот восемьсот девятьсот".split(), range(100, 1000, 100)))


def normalize_voice_amount(text):
    """Normalize a trailing spoken price, including explicit rubles and kopecks."""
    text = text.strip().rstrip(".!?").strip()
    # SpeechKit v1 emits "2 р 20 к" and "50 к" in normalized Russian text.
    text = re.sub(r"(?<=\d)\s*р\.?(?=\s|$|\d)", " руб ", text, flags=re.I)
    text = re.sub(r"(?<=\d)\s*к\.?$", " коп", text, flags=re.I)
    text = re.sub(r"(?<=\d)(?=руб|коп)", " ", text, flags=re.I)
    text = re.sub(r"\b(руб(?:ль|ля|лей)?|коп(?:ейка|ейки|еек)?)\b[.,]?", r" \1 ", text, flags=re.I)
    text = re.sub(r"(?<=\d)₽", " руб ", text)
    text = re.sub(r"(?<=\d)\s+(?=руб)", " ", text, flags=re.I)
    text = re.sub(r"\bруб(?:ль|ля|лей)?\s+и\s+", "руб ", text, flags=re.I)
    text = " ".join(text.split())
    tokens = text.split()
    if not tokens:
        return ""
    if re.search(r"\b(?:рубль|рубля|рублей|руб)\s+\S", text, re.I) and not re.search(
            r"\b(?:копейка|копейки|копеек|коп)$", text, re.I):
        return ""
    kopecks = None
    if re.fullmatch(r"копе(?:йка|йки|ек)|коп", tokens[-1], re.I):
        tokens.pop()
        kopecks = _pop_number(tokens)
        if kopecks is None or kopecks > 99:
            return ""
    if tokens and re.fullmatch(r"руб(?:ль|ля|лей)?", tokens[-1], re.I):
        tokens.pop()
        if not tokens:
            return ""
    elif kopecks is not None:
        if tokens and (tokens[-1].isdigit() or tokens[-1].lower() in {*_SPOKEN, *_TENS, *_HUNDREDS}):
            return ""
        return " ".join(tokens + [f"0,{kopecks:02}"])
    elif re.search(r"\d+\s+\d{2}$", text):
        return re.sub(r"(\d+)\s+(\d{2})$", r"\1,\2", text)
    if tokens and re.fullmatch(r"\d+[.,]\d{1,2}", tokens[-1]) and kopecks is None:
        return " ".join(tokens)
    value = _pop_number(tokens)
    if value is None:
        return text if kopecks is None else ""
    if tokens and re.fullmatch(r"руб(?:ль|ля|лей)?", tokens[-1], re.I):
        return ""
    if tokens and tokens[-1].lower() in {*_SPOKEN, *_TENS, "сто", "двести", "триста",
            "четыреста", "пятьсот", "шестьсот", "семьсот", "восемьсот", "девятьсот",
            "тысяча", "тысячи", "тысяч"}:
        return ""
    price = str(value) if kopecks is None else f"{value},{kopecks:02}"
    return " ".join(tokens + [price])


def _pop_number(tokens):
    if not tokens:
        return None
    word = tokens[-1].lower()
    if word.isdecimal() and len(word) <= 12:
        tokens.pop()
        return int(word)
    if word in _HUNDREDS:
        tokens.pop()
        return _HUNDREDS[word]
    if word not in _SPOKEN and word not in _TENS:
        return None
    tokens.pop()
    value = _SPOKEN.get(word, _TENS.get(word))
    if 0 < value < 10 and tokens and tokens[-1].lower() in _TENS:
        value += _TENS[tokens.pop().lower()]
    if value and tokens and tokens[-1].lower() in _HUNDREDS:
        value += _HUNDREDS[tokens.pop().lower()]
    return value


def operation_amount(text):
    """Never concatenate independent numbers or truncate fractional digits."""
    if re.search(r"(?:^|\s)[−-]\s*\d|(?:^|\s)[.,]\d", text):
        return None
    if re.search(r"\d\s*к\.?\s*$", text, re.I):
        return None  # Typed "к" can also mean thousands. Require an explicit unit.
    if re.search(r"(?:\d|\s)коп(?:ейка|ейки|еек)?\.?\s*$", text, re.I):
        text = normalize_voice_amount(text)
    amounts = re.findall(r"\d+(?:[.,]\d+)*", text)
    if len(amounts) != 1 or not re.fullmatch(r"\d{1,12}(?:[.,]\d{1,2})?", amounts[0]):
        return None
    return float(amounts[0].replace(",", "."))


def strip_amount(text):
    return re.sub(r"\d+(?:[.,]\d{1,2})?", "", text.replace(" ", ""), count=1).strip(" +-—₽$€")


def parse_expense_batch(text):
    """Разбирает многострочный ввод: каждая строка — описание и сумма в конце."""
    items, errors = [], []
    lines = [(number, line.strip()) for number, line in enumerate(text.splitlines(), 1) if line.strip()]
    if len(lines) > MAX_BATCH_ITEMS:
        return [], [f"За одно сообщение можно добавить не больше {MAX_BATCH_ITEMS} позиций."]
    pattern = re.compile(r"^(?P<description>.+?)\s+(?P<amount>\d+(?:[.,]\d{1,2})?)$")
    for number, line in lines:
        match = pattern.fullmatch(line)
        if not match:
            errors.append(f"Строка {number}: нужен формат «название сумма», например «Кола 5».")
            continue
        description = match.group("description").strip()
        amount = operation_amount(match.group("amount"))
        if not description or amount is None or amount <= 0:
            errors.append(f"Строка {number}: укажи название и сумму больше нуля.")
            continue
        items.append({"description": description[:100], "amount": amount, "line": number})
    return items, errors


def parse_dt(s):
    return datetime.strptime(s[:19], "%Y-%m-%d %H:%M:%S")


def month_label(yyyy_mm):
    y, m = yyyy_mm.split("-")
    return f"{MONTHS_RU[int(m)-1].capitalize()} {y}"


def bar(value, maximum, width=10):
    if maximum <= 0:
        return "░" * width
    filled = max(1, round(value / maximum * width)) if value > 0 else 0
    return "█" * filled + "░" * (width - filled)


def sparkline(values):
    blocks = "▁▂▃▄▅▆▇█"
    if not values:
        return ""
    lo, hi = min(values), max(values)
    if hi == lo:
        return blocks[3] * len(values)
    return "".join(blocks[round((v - lo) / (hi - lo) * 7)] for v in values)


_pg_pool = None
_pg_pool_lock = asyncio.Lock()
_ID_TABLES = {"categories", "rules", "transactions", "budgets", "recurring",
              "savings_goals", "savings_transactions"}
TABLE_COLUMNS = {
    "users": ("user_id", "currency", "created_at", "initial_balance", "initial_currency",
              "salary_day", "salary_amount", "digest", "digest_time", "last_digest"),
    "categories": ("id", "user_id", "name", "type"),
    "rules": ("id", "user_id", "keyword", "category_id"),
    "transactions": ("id", "user_id", "amount", "currency", "category_id",
                     "description", "type", "created_at"),
    "budgets": ("id", "user_id", "category_id", "amount", "currency"),
    "recurring": ("id", "user_id", "amount", "currency", "category_id",
                  "description", "period", "next_date", "active"),
    "savings_goals": ("id", "user_id", "name", "emoji", "currency", "created_at"),
    "savings_transactions": ("id", "user_id", "amount", "currency", "kind",
                             "note", "created_at", "goal_id"),
}


def normalized_pg_dsn():
    """asyncpg не принимает libpq-параметр channel_binding из стандартного Neon DSN."""
    parts = urlsplit(DATABASE_URL)
    query = [(key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True)
             if key != "channel_binding"]
    return urlunsplit(parts._replace(query=urlencode(query)))


async def get_pg_pool():
    global _pg_pool
    if _pg_pool is None:
        async with _pg_pool_lock:
            if _pg_pool is None:
                try:
                    _pg_pool = await asyncpg.create_pool(
                        dsn=normalized_pg_dsn(), min_size=0, max_size=5,
                        max_inactive_connection_lifetime=120,
                        statement_cache_size=0, command_timeout=60)
                except Exception as e:
                    raise RuntimeError(
                        "Не удалось подключиться к PostgreSQL. Проверь DATABASE_URL. "
                        "Бот остановлен, чтобы не сохранять данные во временный SQLite.") from e
    return _pg_pool


class DBCursor:
    def __init__(self, rows=None, lastrowid=None, rowcount=-1):
        self._rows = rows or []
        self.lastrowid = lastrowid
        self.rowcount = rowcount

    async def fetchone(self):
        return self._rows[0] if self._rows else None

    async def fetchall(self):
        return self._rows


def prepare_pg_query(query):
    parts = query.split("?")
    if len(parts) == 1:
        return query
    out = parts[0]
    for i, part in enumerate(parts[1:], 1):
        out += f"${i}" + part
    return out


class Database:
    def __init__(self):
        self._conn = None
        self._pool = None
        self._shared = False
        self._nested = None

    async def __aenter__(self):
        if USE_POSTGRES and ingress.connection.get() is not None:
            self._shared = True
            self._conn = ingress.connection.get()
        elif USE_POSTGRES:
            self._pool = await get_pg_pool()
            self._conn = await self._pool.acquire()
        else:
            self._conn = await aiosqlite.connect(DB_PATH)
            self._conn.row_factory = aiosqlite.Row
            await self._conn.execute("PRAGMA foreign_keys=ON")
        return self

    async def __aexit__(self, exc_type, exc, tb):
        try:
            if self._shared:
                if self._nested:
                    await self.rollback()
            elif USE_POSTGRES:
                await self._pool.release(self._conn)
            else:
                await self._conn.close()
        finally:
            self._conn = None

    async def execute(self, query, params=()):
        if not USE_POSTGRES:
            return await self._conn.execute(query, params)
        stripped = query.strip()
        begin = re.fullmatch(r"BEGIN(?:\s+IMMEDIATE)?", stripped, re.I)
        if begin:
            if self._shared:
                self._nested = self._conn.transaction()
                await self._nested.start()
            else:
                await self._conn.execute("BEGIN")
            if stripped.upper() != "BEGIN":
                await self._conn.execute("LOCK TABLE savings_transactions IN SHARE ROW EXCLUSIVE MODE")
            return DBCursor()
        if re.fullmatch(r"(?:COMMIT|ROLLBACK)", stripped, re.I):
            await self._conn.execute(stripped)
            return DBCursor()
        insert = re.match(r"INSERT\s+INTO\s+(\w+)", stripped, re.I)
        is_insert_with_id = bool(insert and insert.group(1).lower() in _ID_TABLES)
        if is_insert_with_id and not re.search(r"\bRETURNING\b", stripped, re.I):
            stripped = stripped.rstrip().rstrip(";") + " RETURNING id"
        prepared = prepare_pg_query(stripped)
        if re.match(r"(?:SELECT|INSERT\s+INTO.*RETURNING)\b", prepared, re.I | re.S):
            records = await self._conn.fetch(prepared, *params)
            rows = [tuple(record) for record in records]
            lastrowid = records[0]["id"] if is_insert_with_id and records else None
            return DBCursor(rows, lastrowid)
        status = await self._conn.execute(prepared, *params)
        try:
            rowcount = int(status.rsplit(" ", 1)[1])
        except (IndexError, ValueError):
            rowcount = -1
        return DBCursor(rowcount=rowcount)

    async def write_price(self, sql, params, pos=1, field="amount"):
        # PostgreSQL writes integer cents. SQLite uses its generated mirror.
        if USE_POSTGRES:
            params = list(params)
            params[pos] = money.minor(params[pos])
            field += "_minor"
        return await self.execute(sql.replace("{price}", field), params)

    async def executescript(self, script):
        if not USE_POSTGRES:
            await self._conn.executescript(script)
            return
        # Static schema only. asyncpg accepts multiple commands without parameters.
        await self._conn.execute(script)

    async def commit(self):
        if self._shared:
            if self._nested:
                await self._nested.commit()
                self._nested = None
            return
        if not USE_POSTGRES:
            await self._conn.commit()
        elif self._conn.is_in_transaction():
            await self._conn.execute("COMMIT")

    async def rollback(self):
        if self._shared:
            if self._nested:
                await self._nested.rollback()
                self._nested = None
            return
        if not USE_POSTGRES:
            await self._conn.rollback()
        elif self._conn.is_in_transaction():
            await self._conn.execute("ROLLBACK")


def db_connect():
    return Database()


LEDGER_SCHEMA = """
CREATE TABLE IF NOT EXISTS expense_batches(
    txid BIGINT PRIMARY KEY REFERENCES transactions(id) ON DELETE CASCADE,
    batch TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS expense_batches_group ON expense_batches(batch);
CREATE TABLE IF NOT EXISTS recurring_runs(
    rule_id BIGINT NOT NULL REFERENCES recurring(id) ON DELETE CASCADE,
    due TEXT NOT NULL, status TEXT NOT NULL, PRIMARY KEY(rule_id,due));
CREATE TABLE IF NOT EXISTS recurring_anchors(
    rule_id BIGINT PRIMARY KEY REFERENCES recurring(id) ON DELETE CASCADE, day_no INTEGER NOT NULL);
"""


async def init_db():
    if USE_POSTGRES:
        await init_postgres()
        await import_sqlite_if_empty()
        await money.migrate_pg(await get_pg_pool())
        await money.activate_minor(await get_pg_pool())
        await (await get_pg_pool()).execute(LEDGER_SCHEMA)
        log.info("PostgreSQL подключён: постоянное хранилище активно")
        return
    async with db_connect() as db:
        await db.executescript("""
        CREATE TABLE IF NOT EXISTS telegram_updates(
            update_id BIGINT PRIMARY KEY, received_at TEXT, processed_at TEXT);
        CREATE TABLE IF NOT EXISTS users(
            user_id INTEGER PRIMARY KEY, currency TEXT DEFAULT 'BYN',
            created_at TEXT, initial_balance REAL DEFAULT 0,
            initial_currency TEXT DEFAULT 'BYN', salary_day INTEGER,
            salary_amount REAL, digest TEXT DEFAULT 'off',
            digest_time TEXT DEFAULT '21:00', last_digest TEXT);
        CREATE TABLE IF NOT EXISTS categories(
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER,
            name TEXT, type TEXT DEFAULT 'expense');
        CREATE TABLE IF NOT EXISTS rules(
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER,
            keyword TEXT, category_id INTEGER);
        CREATE TABLE IF NOT EXISTS transactions(
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER,
            amount REAL, currency TEXT, category_id INTEGER, description TEXT,
            type TEXT DEFAULT 'expense', created_at TEXT);
        CREATE TABLE IF NOT EXISTS budgets(
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER,
            category_id INTEGER, amount REAL, currency TEXT);
        CREATE TABLE IF NOT EXISTS recurring(
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER,
            amount REAL, currency TEXT, category_id INTEGER, description TEXT,
            period TEXT, next_date TEXT, active INTEGER DEFAULT 1);
        CREATE TABLE IF NOT EXISTS savings_transactions(
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER,
            amount REAL, currency TEXT, kind TEXT, note TEXT, created_at TEXT);
        CREATE TABLE IF NOT EXISTS savings_goals(
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER,
            name TEXT, emoji TEXT DEFAULT '🎯', currency TEXT, created_at TEXT);
        CREATE INDEX IF NOT EXISTS idx_savings_user ON savings_transactions(user_id, id);
        CREATE INDEX IF NOT EXISTS idx_goals_user ON savings_goals(user_id, id);
        """)
        for col, definition in [("initial_balance", "REAL DEFAULT 0"),
                                ("initial_currency", "TEXT DEFAULT 'BYN'"),
                                ("salary_day", "INTEGER"), ("salary_amount", "REAL"),
                                ("digest", "TEXT DEFAULT 'off'"),
                                ("digest_time", "TEXT DEFAULT '21:00'"),
                                ("last_digest", "TEXT")]:
            try:
                await db.execute(f"ALTER TABLE users ADD COLUMN {col} {definition}")
            except Exception:
                pass
        try:
            await db.execute("ALTER TABLE savings_transactions ADD COLUMN goal_id INTEGER")
        except Exception:
            pass
        await money.migrate_sqlite(db)
        await db.executescript(LEDGER_SCHEMA)
        await db.commit()


POSTGRES_SCHEMA = """
        CREATE TABLE IF NOT EXISTS telegram_updates(
            update_id BIGINT PRIMARY KEY, received_at TEXT, processed_at TEXT);
        CREATE TABLE IF NOT EXISTS users(
            user_id BIGINT PRIMARY KEY, currency TEXT DEFAULT 'BYN',
            created_at TEXT, initial_balance DOUBLE PRECISION DEFAULT 0,
            initial_currency TEXT DEFAULT 'BYN', salary_day INTEGER,
            salary_amount DOUBLE PRECISION, digest TEXT DEFAULT 'off',
            digest_time TEXT DEFAULT '21:00', last_digest TEXT);
        CREATE TABLE IF NOT EXISTS categories(
            id INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY, user_id BIGINT,
            name TEXT, type TEXT DEFAULT 'expense');
        CREATE TABLE IF NOT EXISTS rules(
            id INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY, user_id BIGINT,
            keyword TEXT, category_id INTEGER);
        CREATE TABLE IF NOT EXISTS transactions(
            id INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY, user_id BIGINT,
            amount DOUBLE PRECISION, currency TEXT, category_id INTEGER, description TEXT,
            type TEXT DEFAULT 'expense', created_at TEXT);
        CREATE TABLE IF NOT EXISTS budgets(
            id INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY, user_id BIGINT,
            category_id INTEGER, amount DOUBLE PRECISION, currency TEXT);
        CREATE TABLE IF NOT EXISTS recurring(
            id INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY, user_id BIGINT,
            amount DOUBLE PRECISION, currency TEXT, category_id INTEGER, description TEXT,
            period TEXT, next_date TEXT, active INTEGER DEFAULT 1);
        CREATE TABLE IF NOT EXISTS savings_goals(
            id INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY, user_id BIGINT,
            name TEXT, emoji TEXT DEFAULT '🎯', currency TEXT, created_at TEXT);
        CREATE TABLE IF NOT EXISTS savings_transactions(
            id INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY, user_id BIGINT,
            amount DOUBLE PRECISION, currency TEXT, kind TEXT, note TEXT,
            created_at TEXT, goal_id INTEGER);
        CREATE INDEX IF NOT EXISTS idx_savings_user ON savings_transactions(user_id, id);
        CREATE INDEX IF NOT EXISTS idx_goals_user ON savings_goals(user_id, id);
        CREATE INDEX IF NOT EXISTS idx_tx_user ON transactions(user_id, id);
        ALTER TABLE users
            ADD COLUMN IF NOT EXISTS initial_balance DOUBLE PRECISION DEFAULT 0,
            ADD COLUMN IF NOT EXISTS initial_currency TEXT DEFAULT 'BYN',
            ADD COLUMN IF NOT EXISTS salary_day INTEGER,
            ADD COLUMN IF NOT EXISTS salary_amount DOUBLE PRECISION,
            ADD COLUMN IF NOT EXISTS digest TEXT DEFAULT 'off',
            ADD COLUMN IF NOT EXISTS digest_time TEXT DEFAULT '21:00',
            ADD COLUMN IF NOT EXISTS last_digest TEXT;
        ALTER TABLE savings_transactions ADD COLUMN IF NOT EXISTS goal_id INTEGER;
        """


async def init_postgres():
    async with db_connect() as db:
        await db.executescript(POSTGRES_SCHEMA)


async def import_sqlite_if_empty():
    """Однократно переносит существующий expenses.db в пустой PostgreSQL."""
    if not os.path.exists(DB_PATH):
        return
    async with db_connect() as db:
        cur = await db.execute("SELECT COUNT(*) FROM users")
        if (await cur.fetchone())[0]:
            return
        source = await aiosqlite.connect(DB_PATH)
        source.row_factory = aiosqlite.Row
        imported = 0
        try:
            await db.execute("BEGIN")
            for table, known_columns in TABLE_COLUMNS.items():
                cur = await source.execute(f"PRAGMA table_info({table})")
                info = await cur.fetchall()
                if not info:
                    continue
                sqlite_columns = {row[1] for row in info}
                columns = [col for col in known_columns if col in sqlite_columns]
                if not columns:
                    continue
                cur = await source.execute(f"SELECT {','.join(columns)} FROM {table}")
                rows = await cur.fetchall()
                for row in rows:
                    placeholders = ",".join("?" for _ in columns)
                    await db.execute(f"INSERT INTO {table}({','.join(columns)}) VALUES({placeholders})",
                                     tuple(row))
                    imported += 1
            for table in _ID_TABLES:
                await db.execute(f"""SELECT setval(pg_get_serial_sequence('{table}', 'id'),
                    COALESCE((SELECT MAX(id) FROM {table}), 1),
                    EXISTS(SELECT 1 FROM {table}))""")
            await db.commit()
            if imported:
                log.info("SQLite импортирован в PostgreSQL: %s записей", imported)
        except Exception:
            await db.rollback()
            raise
        finally:
            await source.close()


async def get_user(uid):
    async with db_connect() as db:
        cur = await db.execute("SELECT * FROM users WHERE user_id=?", (uid,))
        row = await cur.fetchone()
    if not row:
        return None
    return {"user_id": row[0], "currency": row[1], "created_at": row[2],
            "initial_balance": row[3] or 0, "initial_currency": row[4] or row[1],
            "salary_day": row[5], "salary_amount": row[6], "digest": row[7],
            "digest_time": row[8], "last_digest": row[9]}


async def ensure_user(uid):
    async with db_connect() as db:
        cur = await db.execute("SELECT user_id FROM users WHERE user_id=?", (uid,))
        if not await cur.fetchone():
            await db.execute("INSERT INTO users(user_id,currency,created_at) VALUES(?,?,?)",
                             (uid, "BYN", now()))
            await db.commit()


async def get_categories(uid, typ="expense"):
    await ensure_user(uid)
    async with db_connect() as db:
        cur = await db.execute("SELECT id,name FROM categories WHERE user_id=? AND type=? ORDER BY name",
                               (uid, typ))
        cats = await cur.fetchall()
        if not cats:
            for name in DEFAULT_CATS[typ]:
                await db.execute("INSERT INTO categories(user_id,name,type) VALUES(?,?,?)",
                                 (uid, name, typ))
            await db.commit()
            cur = await db.execute("SELECT id,name FROM categories WHERE user_id=? AND type=? ORDER BY name",
                                   (uid, typ))
            cats = await cur.fetchall()
    return [{"id": c[0], "name": c[1]} for c in cats]


async def add_category(uid, name, typ="expense"):
    async with db_connect() as db:
        cur = await db.execute("SELECT id FROM categories WHERE user_id=? AND name=? AND type=?",
                               (uid, name, typ))
        row = await cur.fetchone()
        if row:
            return row[0]
        cur = await db.execute("INSERT INTO categories(user_id,name,type) VALUES(?,?,?)",
                               (uid, name, typ))
        cid = cur.lastrowid
        await db.commit()
    return cid


async def save_transaction(uid, amount, currency, category_id, description, typ="expense"):
    async with db_connect() as db:
        cur = await db.write_price("""INSERT INTO transactions
            (user_id,{price},currency,category_id,description,type,created_at)
            VALUES(?,?,?,?,?,?,?)""", (uid, amount, currency, category_id, description, typ, now()))
        txid = cur.lastrowid
        await db.commit()
    return txid


async def save_expense_batch(uid, items, currency):
    """Атомарно сохраняет позиции и создаёт отсутствующие категории."""
    saved = []
    batch = secrets.token_hex(10)
    async with db_connect() as db:
        await db.execute("BEGIN")
        try:
            cur = await db.execute("SELECT id,name FROM categories WHERE user_id=? AND type='expense'", (uid,))
            category_ids = {name.casefold(): cid for cid, name in await cur.fetchall()}
            created_at = now()
            for item in items:
                category = item["category"]
                if category.casefold() not in category_ids:
                    category = clean_ai_category(category) or "Другое"
                key = category.casefold()
                if key not in category_ids:
                    cur = await db.execute(
                        "INSERT INTO categories(user_id,name,type) VALUES(?,?,'expense')",
                        (uid, category))
                    category_ids[key] = cur.lastrowid
                cur = await db.write_price("""INSERT INTO transactions
                    (user_id,{price},currency,category_id,description,type,created_at)
                    VALUES(?,?,?,?,?,'expense',?)""",
                    (uid, item["amount"], currency, category_ids[key],
                     item["description"], created_at))
                await db.execute("INSERT INTO expense_batches(txid,batch) VALUES(?,?)", (cur.lastrowid, batch))
                saved.append({**item, "id": cur.lastrowid, "category": category, "batch": batch})
            await db.commit()
        except Exception:
            await db.rollback()
            raise
    return saved


def edit_version_sql(alias="transactions"):
    # Match the Mini App's PostgreSQL row version. SQLite has no xmin.
    if USE_POSTGRES:
        return f"{alias}.xmin::text"
    fields = ("amount_minor", "currency", "description", "category_id", "type", "created_at")
    return "json_array(" + ",".join(f"{alias}.{field}" for field in fields) + ")"


async def edit_conflict(message, state, uid, txid):
    await state.clear()
    if not await tx_full(uid, txid):
        return await receipt(message, "Операция уже удалена.")
    kb = InlineKeyboardBuilder()
    kb.button(text="Открыть заново", callback_data=f"edit_{txid}")
    await receipt(message, "Операция изменилась. Твои правки не записаны.", reply_markup=kb.as_markup())


async def tx_full(uid, txid):
    async with db_connect() as db:
        cur = await db.execute(f"""SELECT t.id,t.amount,t.currency,t.description,t.type,
            COALESCE(c.name,'Без категории'),t.created_at,{edit_version_sql("t")}
            FROM transactions t LEFT JOIN categories c ON c.id=t.category_id
            WHERE t.id=? AND t.user_id=?""", (txid, uid))
        return await cur.fetchone()


async def balance_totals(uid):
    async with db_connect() as db:
        cur = await db.execute("""SELECT type,currency,CAST(SUM(amount_minor) AS DOUBLE PRECISION)/100 FROM transactions
                                  WHERE user_id=? GROUP BY type,currency""", (uid,))
        return await cur.fetchall()


async def get_rates(base):
    base = base.upper()
    cached = FX_CACHE.get(base)
    if cached and cached[0] > local_now():
        return cached[1]
    url = f"https://open.er-api.com/v6/latest/{base}"
    async with aiohttp.ClientSession() as session:
        async with session.get(url, ssl=SSL_CTX, timeout=aiohttp.ClientTimeout(total=5)) as resp:
            data = await resp.json()
    if data.get("result") != "success":
        raise RuntimeError("Не удалось получить курсы валют")
    rates = data["rates"]
    stamp = data.get("time_last_update_unix")
    date = datetime.fromtimestamp(stamp, timezone.utc).date().isoformat() if stamp else None
    FX_CACHE[base] = (local_now() + timedelta(hours=6), rates, date)
    return rates


class RateMissing(Exception):
    pass


class FxReport:
    """One exchange-rate snapshot per base. Round once per operation."""
    def __init__(self):
        self.snapshots = {}
        self.used = {}

    async def cents(self, amount, source, target):
        if source == target:
            return money.minor(amount)
        if target not in self.snapshots:
            try:
                self.snapshots[target] = await get_rates(target)
            except Exception:
                self.snapshots[target] = {}
        factor = self.snapshots[target].get(source)
        if not isinstance(factor, (float, int)) or not 0 < factor < 1e12:
            raise RateMissing(f"Нет курса {source} → {target}. Итог не рассчитан.")
        stamp = FX_CACHE.get(target, (None, None, None))[2]
        date = stamp or f"запрос {today()}"
        self.used[source, target] = f"1 {target} = {factor} {source} · {date}"
        return int((Decimal(money.minor(amount)) / Decimal(str(factor))).quantize(
            Decimal("1"), rounding=ROUND_HALF_UP))

    async def value(self, amount, source, target):
        return await self.cents(amount, source, target) / 100

    def note(self):
        return "\n\nКурс ExchangeRate-API\n" + "\n".join(self.used.values()) if self.used else ""


async def get_goal(uid, goal_id):
    async with db_connect() as db:
        cur = await db.execute("""SELECT id,name,emoji,currency FROM savings_goals
                                  WHERE id=? AND user_id=?""", (goal_id, uid))
        row = await cur.fetchone()
    return dict(zip(["id", "name", "emoji", "currency"], row)) if row else None


async def savings_goals(uid):
    async with db_connect() as db:
        cur = await db.execute("""SELECT id,name,emoji,currency FROM savings_goals
                                  WHERE user_id=? ORDER BY id""", (uid,))
        rows = await cur.fetchall()
    return [{"id": r[0], "name": r[1], "emoji": r[2], "currency": r[3]} for r in rows]


async def create_savings_goal(uid, name, emoji, currency):
    async with db_connect() as db:
        cur = await db.execute("""INSERT INTO savings_goals(user_id,name,emoji,currency,created_at)
                                  VALUES(?,?,?,?,?)""", (uid, name, emoji, currency, now()))
        goal_id = cur.lastrowid
        await db.commit()
    return goal_id


async def goal_balance(uid, goal_id):
    async with db_connect() as db:
        cur = await db.execute("""SELECT kind,COALESCE(CAST(SUM(amount_minor) AS DOUBLE PRECISION)/100,0) FROM savings_transactions
                                  WHERE user_id=? AND goal_id=? GROUP BY kind""", (uid, goal_id))
        rows = await cur.fetchall()
    d = defaultdict(float)
    for kind, amount in rows:
        d[kind] += amount
    return money.total([d["add"], -d["take"]])


async def savings_totals(uid):
    async with db_connect() as db:
        cur = await db.execute("""SELECT currency,kind,CAST(SUM(amount_minor) AS DOUBLE PRECISION)/100 FROM savings_transactions
                                  WHERE user_id=? GROUP BY currency,kind""", (uid,))
        rows = await cur.fetchall()
    result = defaultdict(float)
    for currency, kind, amount in rows:
        result[currency] = money.total([result[currency], amount if kind == "add" else -amount])
    return {cur: amount for cur, amount in result.items() if abs(amount) > 0.005}


async def savings_by_goals(uid):
    async with db_connect() as db:
        cur = await db.execute("""SELECT g.id,g.name,g.emoji,g.currency,
            COALESCE(CAST(SUM(CASE WHEN s.kind='add' THEN s.amount_minor ELSE -s.amount_minor END) AS DOUBLE PRECISION)/100,0)
            FROM savings_goals g LEFT JOIN savings_transactions s ON s.goal_id=g.id
            WHERE g.user_id=? GROUP BY g.id,g.name,g.emoji,g.currency ORDER BY g.id""", (uid,))
        goals = await cur.fetchall()
        cur = await db.execute("""SELECT currency,
            CAST(SUM(CASE WHEN kind='add' THEN amount_minor ELSE -amount_minor END) AS DOUBLE PRECISION)/100
            FROM savings_transactions WHERE user_id=? AND goal_id IS NULL
            GROUP BY currency""", (uid,))
        legacy = await cur.fetchall()
    return goals, [(c, a) for c, a in legacy if abs(a) > 0.005]


async def record_savings(uid, goal_id, kind, amount):
    async with db_connect() as db:
        await db.execute("BEGIN IMMEDIATE")
        try:
            cur = await db.execute("SELECT name,emoji,currency FROM savings_goals WHERE id=? AND user_id=?",
                                   (goal_id, uid))
            goal = await cur.fetchone()
            if not goal:
                await db.rollback()
                return None, "Цель не найдена."
            cur = await db.execute("""SELECT COALESCE(CAST(SUM(CASE WHEN kind='add' THEN amount_minor ELSE -amount_minor END) AS DOUBLE PRECISION)/100,0)
                FROM savings_transactions WHERE user_id=? AND goal_id=?""", (uid, goal_id))
            old = (await cur.fetchone())[0]
            if kind == "take" and money.minor(amount) > money.minor(old):
                await db.rollback()
                return None, f"Нельзя снять больше, чем есть: {fmt(old, goal[2])}."
            cur = await db.write_price("""INSERT INTO savings_transactions
                (user_id,{price},currency,kind,note,created_at,goal_id) VALUES(?,?,?,?,?,?,?)""",
                (uid, amount, goal[2], kind, f"{goal[1]} {goal[0]}", now(), goal_id))
            txid = cur.lastrowid
            await db.commit()
            return (txid, goal[2], money.total([old, amount if kind == "add" else -amount])), None
        except Exception:
            await db.rollback()
            raise


def parse_goal_text(text):
    raw = text.strip()
    currency = next((c for c in CURRENCIES if re.search(rf"\b{c}\b", raw, re.I)), None)
    match = re.match(r"^(\S+)\s+(.+)$", raw)
    emoji, name = (match.group(1), match.group(2)) if match and not match.group(1).isalnum() else ("🎯", raw)
    name = re.sub(r"\b(?:" + "|".join(CURRENCIES) + r")\b", "", name, flags=re.I).strip()
    return name[:60], emoji[:8], (currency or "USD").upper()


# ---------------- Yandex AI Studio + SpeechKit (основной провайдер) ----------------

YANDEX_CHAT_URL = "https://ai.api.cloud.yandex.net/v1/chat/completions"
YANDEX_STT_URL = "https://stt.api.cloud.yandex.net/speech/v1/stt:recognize"

# Предохранитель: после сбоя провайдер пропускается 5 минут,
# чтобы каждое сообщение не ждало полного таймаута заново.
_LLM_DOWN = {}
LLM_DOWN_TTL = 300
LLM_TIMEOUT = 5


def _llm_available(name):
    return time.monotonic() >= _LLM_DOWN.get(name, 0.0)


def _llm_mark_down(name):
    _LLM_DOWN[name] = time.monotonic() + LLM_DOWN_TTL


def yandex_model_uri():
    return f"gpt://{YANDEX_FOLDER_ID}/{YANDEX_MODEL}/latest"


async def yandex_llm(prompt, system="Ты помощник финансового Telegram-бота."):
    if not YANDEX_API_KEY or not YANDEX_FOLDER_ID or not _llm_available("yandex"):
        return None
    payload = {
        "model": yandex_model_uri(), "temperature": 0.2, "max_tokens": 500,
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": prompt}],
    }
    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(YANDEX_CHAT_URL, json=payload, ssl=SSL_CTX,
                headers={"Authorization": f"Api-Key {YANDEX_API_KEY}"},
                timeout=aiohttp.ClientTimeout(total=LLM_TIMEOUT)) as resp:
                body = await resp.text()
                if resp.status != 200:
                    log.warning("Yandex LLM %s: %s", resp.status, body[:300])
                    _llm_mark_down("yandex")
                    return None
                data = json.loads(body)
                return data["choices"][0]["message"]["content"].strip()
    except Exception as e:
        log.warning("Yandex LLM недоступен: %s", e)
        _llm_mark_down("yandex")
        return None


async def groq_llm(prompt, system="Ты помощник финансового Telegram-бота."):
    """Необязательный резерв, если настроен GROQ_API_KEY."""
    if not GROQ_API_KEY or not _llm_available("groq"):
        return None
    payload = {
        "model": GROQ_MODEL, "temperature": 0.2, "max_tokens": 500,
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": prompt}],
    }
    try:
        async with aiohttp.ClientSession() as session:
            async with session.post("https://api.groq.com/openai/v1/chat/completions",
                json=payload, ssl=SSL_CTX, headers={"Authorization": f"Bearer {GROQ_API_KEY}"},
                timeout=aiohttp.ClientTimeout(total=LLM_TIMEOUT)) as resp:
                data = await resp.json()
                if resp.status != 200:
                    log.warning("Groq LLM %s: %s", resp.status, data)
                    _llm_mark_down("groq")
                    return None
                return data["choices"][0]["message"]["content"].strip()
    except Exception as e:
        log.warning("Groq LLM недоступен: %s", e)
        _llm_mark_down("groq")
        return None


async def ai_llm(prompt, system="Ты помощник финансового Telegram-бота."):
    result = await yandex_llm(prompt, system)
    return result if result is not None else await groq_llm(prompt, system)


def clean_ai_category(text):
    return re.sub(r"[^a-zA-Zа-яА-ЯёЁ0-9 &\-]", "", text or "").strip()[:40]


async def ai_category(text, categories, typ, *, fallback=True):
    names = [c["name"] for c in categories]
    prompt = (f"Операция: {text}\nТип: {typ}\nСуществующие категории: {', '.join(names)}\n"
              "Выбери самую подходящую категорию. Если ни одна не подходит, придумай новую "
              "короткую понятную категорию. Ответь ТОЛЬКО названием, без пояснений.")
    answer = clean_ai_category(await ai_llm(prompt))
    if answer:
        exact = next((n for n in names if n.lower() == answer.lower()), None)
        return exact or answer
    return heuristic_category(text, names, typ) if fallback else None


def heuristic_category(text, names, typ):
    t = text.lower()
    if typ == "income":
        return "Зарплата" if any(w in t for w in ["зарплат", "зп", "аванс"]) else "Другой доход"
    rules = [
        ("Кафе и рестораны", ["кофе", "кафе", "ресторан", "пицц", "бургер", "суши", "обед", "завтрак", "ужин", "чай", "мак", "kfc"]),
        ("Продукты", ["продукт", "магазин", "евроопт", "гиппо", "соседи", "молок", "хлеб", "батон", "булоч", "овощ", "фрукт", "мясо", "кола", "сода", "напит"]),
        ("Транспорт", ["такси", "яндекс", "uber", "бензин", "заправ", "автобус", "метро", "маршрут", "поезд", "билет"]),
        ("Здоровье", ["аптек", "лекарств", "врач", "стоматолог", "анализ", "больниц"]),
        ("Одежда", ["одежд", "обувь", "кроссов", "куртк", "джинс", "футболк", "шорт", "брюк", "рубашк"]),
        ("Связь и подписки", ["интернет", "телефон", "связь", "mts", "мтс", "a1", "life", "netflix", "spotify", "подписк"]),
        ("Развлечения", ["кино", "игр", "steam", "концерт", "боулинг", "развлеч"]),
        ("Жильё и ЖКХ", ["жкх", "коммунал", "аренд", "квартплат", "электрич", "квартир"]),
        ("Образование", ["курс", "книг", "учеб", "обучен", "школ", "университет"]),
        ("Подарки", ["подар", "цветы", "букет"]),
    ]
    for cat, words in rules:
        if any(w in t for w in words):
            if cat in names:
                return cat
    return "Другое" if "Другое" in names else (names[0] if names else "Другое")


def heuristic_description(text, amount, typ):
    words = [w for w in re.sub(r"[+]", "", text).split() if not re.fullmatch(r"\d+[.,]?\d*", w)]
    desc = " ".join(words).strip(" -")
    return desc.capitalize() if desc else ("Доход" if typ == "income" else "Расход")


async def ai_description(text, typ):
    prompt = (f"Сделай короткое подробное описание финансовой операции по тексту: «{text}». "
              f"Тип: {'доход' if typ == 'income' else 'расход'}. "
              "До 7 слов, без суммы, без категории, без пояснений.")
    result = await ai_llm(prompt)
    if result:
        return result.strip('"').split("\n")[0][:100]
    return heuristic_description(text, None, typ)


# ---------------- Распознавание голоса: Yandex SpeechKit + резерв Groq ----------------

async def transcribe_voice(bot, file_id):
    try:
        file = await bot.get_file(file_id)
        size = getattr(file, "file_size", None)
        if isinstance(size, int) and size > 1_000_000:
            return None, "Запись больше 1 МБ. Запиши короче или введи сумму текстом."
        buffer = io.BytesIO()
        await bot.download_file(file.file_path, buffer)
        audio = buffer.getvalue()
    except Exception as exc:
        log.warning("Telegram voice download failed: %s", type(exc).__name__)
        return None, "Не удалось скачать голосовое. Отправь его ещё раз."
    return await transcribe_audio(audio)


async def transcribe_audio(audio, *, fallback=True):
    if not audio:
        return None, "Пустая запись. Запиши голосовое ещё раз."
    if len(audio) > 1_000_000:
        return None, "Голосовое слишком длинное. Запиши до 30 секунд и не больше 1 МБ."

    # Синхронный SpeechKit v1 принимает Telegram OGG/Opus напрямую.
    if YANDEX_API_KEY:
        params = {"format": "oggopus", "lang": "ru-RU"}
        try:
            async with aiohttp.ClientSession() as session:
                async with session.post(YANDEX_STT_URL, params=params, data=audio, allow_redirects=False,
                    headers={"Authorization": f"Api-Key {YANDEX_API_KEY}",
                             "Content-Type": "application/octet-stream"},
                    ssl=SSL_CTX, timeout=aiohttp.ClientTimeout(total=12)) as resp:
                    body = await resp.text()
                    if resp.status == 200:
                        result = (json.loads(body).get("result") or "").strip()
                        if result:
                            return result, None

                    log.warning("Yandex STT no transcript, HTTP %s", resp.status)
        except Exception as e:
            log.warning("Yandex STT ошибка: %s", type(e).__name__)

    if fallback and GROQ_API_KEY:
        form = aiohttp.FormData()
        form.add_field("file", audio, filename="voice.ogg", content_type="audio/ogg")
        form.add_field("model", GROQ_TRANSCRIPTION_MODEL)
        form.add_field("language", "ru")
        form.add_field("response_format", "text")
        try:
            async with aiohttp.ClientSession() as session:
                async with session.post("https://api.groq.com/openai/v1/audio/transcriptions",
                    data=form, ssl=SSL_CTX, headers={"Authorization": f"Bearer {GROQ_API_KEY}"},
                    timeout=aiohttp.ClientTimeout(total=18)) as resp:
                    body = await resp.text()
                    if resp.status == 200 and body.strip():
                        return body.strip(), None
                    log.warning("Groq STT no transcript, HTTP %s", resp.status)
        except Exception as e:
            log.warning("Groq STT ошибка: %s", type(e).__name__)
    if not YANDEX_API_KEY and not GROQ_API_KEY:
        return None, "Голосовые временно отключены. Напиши сумму текстом."
    return None, "Не удалось распознать голос. Попробуй ещё раз или введи текстом."


def label_key(name):
    return " ".join((name or "").casefold().split())


def rule_tag(tx):
    value = json.dumps([tx[0], tx[3], tx[4], tx[5]], ensure_ascii=False)
    return hmac.new(TOKEN.encode(), value.encode(), "sha256").hexdigest()[:14]


async def rule_rows(uid, typ):
    prefix = f"manual:{typ}:"
    async with db_connect() as db:
        cur = await db.execute("""SELECT r.id,r.keyword,c.name FROM rules r
            JOIN categories c ON r.category_id=c.id AND c.user_id=r.user_id
            WHERE r.user_id=? AND c.type=? AND r.keyword LIKE ? ORDER BY r.id""",
            (uid, typ, prefix + "%"))
        return [(rid, keyword[len(prefix):], cat) for rid, keyword, cat in await cur.fetchall()]


async def remember_category(uid, txid, tag):
    tx = await tx_full(uid, txid)
    if not tx or not hmac.compare_digest(rule_tag(tx), tag) or not label_key(tx[3]):
        return False
    key = f"manual:{tx[4]}:{label_key(tx[3])}"
    async with db_connect() as db:
        await db.execute("BEGIN")
        try:
            cur = await db.execute("""SELECT c.id FROM transactions t JOIN categories c
                ON c.id=t.category_id AND c.user_id=t.user_id AND c.type=t.type
                WHERE t.user_id=? AND t.id=? AND c.name=? AND t.description=?""",
                (uid, txid, tx[5], tx[3]))
            category = await cur.fetchone()
            if not category:
                await db.rollback()
                return False
            await db.execute("DELETE FROM rules WHERE user_id=? AND keyword=?", (uid, key))
            await db.execute("INSERT INTO rules(user_id,keyword,category_id) VALUES(?,?,?)",
                             (uid, key, category[0]))
            await db.commit()
        except Exception:
            await db.rollback()
            raise
    return True


def quick_category(description, categories, typ, rules):
    name = label_key(description)
    if name in rules:
        return rules[name]
    if typ == "expense" and name in {
        "батон", "хлеб", "молоко", "продукты", "кофе", "чай", "пицца",
        "такси", "метро", "автобус", "бензин", "аптека", "обед", "ужин",
    }:
        cat = heuristic_category(name, [c["name"] for c in categories] + ["Другое"], typ)
        if cat != "Другое":
            return cat
    return None


def price_choices(text):
    """Offer explicit alternatives. Nothing is written until the owner selects one."""
    if "\n" in text or len(text) > 120 or re.search(r"[-−]\s*\d", text):
        return []
    last = re.fullmatch(r"(.+?)\s+(\d{1,12}(?:[.,]\d{1,2})?)", text.strip())
    if not last or not re.search(r"\d", last[1]) or not re.search(r"[^\W\d_]", last[1]):
        return []
    options = []
    grouped = re.fullmatch(r"(.+?)\s+(\d{1,3}(?:\s\d{3}){1,3}(?:[.,]\d{1,2})?)", text.strip())
    if grouped and not re.search(r"\d", grouped[1]):
        options.append([grouped[1], operation_amount(re.sub(r"\s", "", grouped[2]))])
    options.append([last[1], operation_amount(last[2])])
    return [[name, amount] for name, amount in options if amount and len(name) <= 100]


async def ask_price(m, typ, state, choices, *, transcript=None):
    uid = m.from_user.id
    user = await get_user(uid)
    currency = user["currency"] if user else "BYN"
    ticket = secrets.token_hex(6)
    await state.clear()
    await state.set_state(PriceState.choosing)
    await state.update_data(ticket=ticket, options=choices, typ=typ, currency=currency)
    kb = InlineKeyboardBuilder()
    for i, (name, amount) in enumerate(choices):
        kb.button(text=f"{fmt(amount, currency)} · {name[:32]}", callback_data=f"price_{ticket}_{i}")
    kb.button(text="✏️ Ввести заново", callback_data=f"price_{ticket}_edit")
    kb.button(text="Отмена", callback_data=f"price_{ticket}_cancel")
    kb.adjust(1)
    label = "Доход" if typ == "income" else "Расход"
    reason = f"Распознано: «{html.escape(transcript)}»\n" if transcript else "Вижу несколько чисел. "
    await receipt(m, f"{label} · {reason}Выбери верную сумму. Пока ничего не записано.",
                  reply_markup=kb.as_markup())


async def choose_price(c, state):
    draft = await state.get_data()
    parts = c.data.split("_")
    if len(parts) != 3:
        return await c.message.answer("Этот выбор недоступен.")
    _, ticket, choice = parts
    if await state.get_state() != PriceState.choosing.state or draft.get("ticket") != ticket:
        return await c.message.answer("Этот выбор уже закрыт.")
    if choice not in ("cancel", "edit") and choice not in {str(i) for i in range(len(draft["options"]))}:
        return await c.message.answer("Выбери сумму кнопкой под сообщением.")
    await state.clear()
    if choice == "cancel":
        return await receipt(c.message, "Отменено. Ничего не записано.", edit=True)
    typ = draft["typ"]
    user = await get_user(c.from_user.id)
    if choice == "edit" or (user and user["currency"] != draft["currency"]):
        await state.set_state(IncomeState.text if typ == "income" else ExpenseState.text)
        return await receipt(c.message, "Введи название и одну сумму заново. Для отмены — /cancel.", edit=True)
    name, amount = draft["options"][int(choice)]
    await receipt(c.message, f"Выбрано: {html.escape(name)} · {fmt(amount, draft['currency'])}", edit=True)
    await process_operation(c.message, name, typ, state, confirmed=(c.from_user.id, name, amount))


async def operation_context(uid, description, typ):
    key = f"manual:{typ}:{label_key(description)}"
    async with db_connect() as db:
        cur = await db.execute("""SELECT u.currency, c.id, c.name, r.id FROM users u
            JOIN categories c ON c.user_id=u.user_id
            LEFT JOIN rules r ON r.category_id=c.id AND r.user_id=u.user_id AND r.keyword=?
            WHERE u.user_id=? AND c.type=? ORDER BY c.name""", (key, uid, typ))
        rows = await cur.fetchall()
    if rows:
        currency = rows[0][0]
        categories = [{"id": row[1], "name": row[2]} for row in rows]
        match = max((row for row in rows if row[3] is not None), key=lambda row: row[3], default=None)
        category = match[2] if match else quick_category(description, categories, typ, {})
    else:
        categories = await get_categories(uid, typ)
        currency = (await get_user(uid))["currency"]
        category = quick_category(description, categories, typ, {})
    return currency, categories, category


async def store_operation(uid, amount, currency, cat, description, typ):
    txid = await save_transaction(uid, amount, currency, cat["id"], description, typ)
    message = (f"✅ {'Доход' if typ == 'income' else 'Расход'}: {fmt(amount, currency)}\n"
               f"📝 {html.escape(description)}\n{CAT_EMOJI.get(cat['name'], '📂')} "
               f"Категория: {html.escape(cat['name'])}")
    return txid, message


async def process_operation(m, text, typ, state=None, *, confirmed=None):
    if confirmed:
        uid, name, amount = confirmed
    else:
        uid = m.from_user.id
        if re.search(r"(?:\d|\s)коп(?:ейка|ейки|еек)?\.?\s*$", text, re.I):
            text = normalize_voice_amount(text)
        amount = operation_amount(text)
    if amount is None and re.search(r"\d", text):
        options = price_choices(text)
        if state and options:
            return await ask_price(m, typ, state, options)
        return await m.answer("Ничего не записано. Укажи одну сумму без пробелов, до двух знаков после запятой. Например «чехол 100».")
    if amount is None or amount <= 0:
        await m.answer("Не нашёл сумму. Пример: «кофе 5,50»" if typ == "expense"
                       else "Не нашёл сумму. Пример: «зарплата 2500»")
        return
    description = name if confirmed else heuristic_description(text, amount, typ)
    currency, categories, category = await operation_context(uid, description, typ)
    if not category:
        if confirmed:
            category = await ai_category(text, categories, typ)
        else:
            category, description = await asyncio.gather(
                ai_category(text, categories, typ),
                ai_description(text, typ))
    cat = next((c for c in categories if c["name"].lower() == category.lower()), None)
    if cat:
        txid, message = await store_operation(uid, amount, currency, cat, description, typ)
        await receipt(m, message, reply_markup=tx_actions(txid))
    else:
        if state is None:
            cid = await add_category(uid, category, typ)
            txid = await save_transaction(uid, amount, currency, cid, description, typ)
            return await receipt(m, f"✅ Сохранено: {fmt(amount, currency)}\n📝 {html.escape(description)}",
                                  reply_markup=tx_actions(txid))
        await state.set_state(CatState.choosing)
        await state.update_data(amount=amount, currency=currency, description=description, typ=typ)
        kb = InlineKeyboardBuilder()
        for c in categories:
            kb.button(text=f"{CAT_EMOJI.get(c['name'], '📂')} {c['name']}", callback_data=f"cat_{typ}_{c['id']}")
        kb.button(text=f"➕ Создать «{category}»", callback_data=f"catnew_{typ}")
        kb.button(text="❌ Отмена", callback_data="cancel_fsm")
        kb.adjust(2)
        await m.answer(f"Сумма: {fmt(amount, currency)}\n📝 {html.escape(description)}\n"
                       f"Предложена новая категория: «{html.escape(category)}». Выбери категорию:",
                       reply_markup=kb.as_markup())


async def process_expense_input(m, text, state=None):
    nonempty_lines = [line for line in text.splitlines() if line.strip()]
    if len(nonempty_lines) < 2:
        return await process_operation(m, text, "expense", state)
    items, errors = parse_expense_batch(text)
    if errors:
        return await m.answer("Не удалось разобрать список. Ничего не сохранено.\n\n" + "\n".join(errors))
    uid = m.from_user.id
    await ensure_user(uid)
    user = await get_user(uid)
    categories = await get_categories(uid, "expense")
    rules = {key: cat for _, key, cat in await rule_rows(uid, "expense")}
    semaphore = asyncio.Semaphore(3)

    async def classify(item):
        category = quick_category(item["description"], categories, "expense", rules)
        unsure = False
        if not category:
            async with semaphore:
                if state is None:
                    category = await ai_category(item["description"], categories, "expense")
                else:
                    category = await ai_category(item["description"], categories, "expense", fallback=False)
                if not category:
                    category = heuristic_category(item["description"], [c["name"] for c in categories], "expense")
                    unsure = True
        return {**item, "category": category, "unsure": unsure}

    classified = await asyncio.gather(*(classify(item) for item in items))
    if state is not None and any(x["unsure"] for x in classified):
        ticket = secrets.token_hex(8)
        await state.clear()
        await state.set_state(BatchState.review)
        await state.update_data(batch_items=classified, ticket=ticket, currency=user["currency"])
        kb = InlineKeyboardBuilder()
        kb.button(text="Сохранить список", callback_data=f"review_{ticket}_yes")
        kb.button(text="Отмена", callback_data=f"review_{ticket}_no")
        lines = ["Проверь категории. Пока ничего не записано."]
        for item in classified:
            lines.append(f"{html.escape(item['description'][:45])} · {fmt(item['amount'], user['currency'])} · {html.escape(item['category'])}")
        return await receipt(m, "\n".join(lines), reply_markup=kb.as_markup())
    await commit_list(m, uid, classified, user["currency"])


async def commit_list(m, uid, classified, currency):
    saved = await save_expense_batch(uid, classified, currency)
    total = money.total(item["amount"] for item in saved)
    lines = [f"✅ <b>Добавлено расходов: {len(saved)}</b>",
             f"Всего: <b>{fmt(total, currency)}</b>", ""]
    for item in saved:
        lines.append(f"• {html.escape(item['description'])} — {fmt(item['amount'], currency)} "
                     f"· {html.escape(item['category'])}")
    kb = InlineKeyboardBuilder()
    kb.button(text="📋 Изменить или удалить", callback_data="page_recent_0")
    kb.button(text="↩️ Отменить список", callback_data=f"batch_{saved[0]['batch']}_preview")
    kb.button(text="⚙️ Меню", callback_data="menu_main")
    kb.adjust(1)
    await receipt(m, "\n".join(lines), reply_markup=kb.as_markup())


async def batch_action(c, uid):
    _, batch, action = c.data.split("_")
    if action == "keep":
        return await receipt(c.message, "Список сохранён без изменений.", edit=True)
    async with db_connect() as db:
        await db.execute("BEGIN")
        try:
            sql = """SELECT t.id,t.amount_minor,t.currency,t.description,t.category_id
                FROM transactions t JOIN expense_batches b ON b.txid=t.id
                WHERE t.user_id=? AND b.batch=? AND t.type='expense' ORDER BY t.id"""
            cur = await db.execute(sql + (" FOR UPDATE OF t" if USE_POSTGRES else ""), (uid, batch))
            rows = [tuple(row) for row in await cur.fetchall()]
            if not rows or len({r[2] for r in rows}) != 1:
                await db.rollback()
                return await c.message.answer("Список уже отменён или недоступен.")
            tag = hmac.new(TOKEN.encode(), json.dumps([uid, batch, rows]).encode(), "sha256").hexdigest()[:16]
            summary = f"{len(rows)} шт. на {fmt(sum(r[1] for r in rows)/100, rows[0][2])}"
            confirmed = action == tag
            if confirmed:
                await db.execute("""DELETE FROM transactions WHERE user_id=? AND type='expense'
                    AND id IN (SELECT txid FROM expense_batches WHERE batch=?)""", (uid, batch))
            await db.commit()
        except Exception:
            await db.rollback()
            raise
    if confirmed:
        return await receipt(c.message, f"↩️ Отменены расходы из списка · {summary}", edit=True)
    kb = InlineKeyboardBuilder()
    kb.button(text="Да, отменить", callback_data=f"batch_{batch}_{tag}")
    kb.button(text="Оставить", callback_data=f"batch_{batch}_keep")
    prefix = "" if action == "preview" else "Список изменился. Проверь новый итог.\n"
    await receipt(c.message, f"{prefix}Отменить расходы из этого списка? {summary}",
                  reply_markup=kb.as_markup(), edit=action != "preview")


def tx_actions(txid, remember=None):
    from aiogram.types import InlineKeyboardMarkup
    return InlineKeyboardMarkup(**early_chat.transaction_markup(txid, remember))


def stats_kb():
    kb = InlineKeyboardBuilder()
    for text, data in [("📅 Сегодня", "stats_day"), ("🗓 Неделя", "stats_week"),
                       ("📆 Месяц", "stats_month"), ("📊 Сравнение", "stats_compare"),
                       ("🏆 Топ трат", "stats_top"), ("📈 Графики", "stats_charts"),
                       ("🔍 Поиск", "stats_search"), ("📥 Excel", "stats_excel")]:
        kb.button(text=text, callback_data=data)
    kb.adjust(2)
    return kb.as_markup()


async def get_stats(uid, start, end=None):
    async with db_connect() as db:
        params = [uid, start]
        sql = """SELECT t.id,t.amount,t.currency,t.description,t.type,t.created_at,c.name
                 FROM transactions t LEFT JOIN categories c ON c.id=t.category_id
                 WHERE t.user_id=? AND t.created_at>=?"""
        if end:
            sql += " AND t.created_at<?"
            params.append(end)
        sql += " ORDER BY t.id DESC"
        cur = await db.execute(sql, params)
        return await cur.fetchall()


def week_start(current):
    return (current - timedelta(days=6)).date().isoformat()


async def stats_text(uid, start, title):
    current = local_now().date()
    rows = await get_stats(uid, start, (current + timedelta(days=1)).isoformat())
    base = (await get_user(uid))["currency"]
    fx = FxReport()
    sums, cats, daily, original = [defaultdict(int) for _ in range(4)]
    missing = set()
    for _, amount, cur, desc, typ, created, cat in rows:
        original[typ, cur] += money.minor(amount)
        try:
            cents = await fx.cents(amount, cur, base)
        except RateMissing:
            missing.add(cur)
            continue
        sums[typ] += cents
        if typ == "expense":
            cats[cat or "Без категории"] += cents
            daily[created[:10]] += cents
    text = f"📊 <b>{html.escape(title)}</b>\n{start} — {current.isoformat()}\n\n"
    if missing:
        text += "Нет курса для " + ", ".join(sorted(missing)) + ". Показываю суммы отдельно.\n"
        for (typ, cur), cents in sorted(original.items()):
            text += f"{'Расходы' if typ == 'expense' else 'Доходы'} · {fmt(cents/100, cur)}\n"
        return text
    exp, inc = sums["expense"], sums["income"]
    text += (f"💸 Расходы: <b>{fmt(exp/100, base)}</b>\n"
             f"💰 Доходы: <b>{fmt(inc/100, base)}</b>\n"
             f"📈 Итог: <b>{fmt((inc-exp)/100, base)}</b>\n\n")
    if cats:
        text += "<b>По категориям:</b>\n"
        maximum = max(cats.values())
        for cat, value in sorted(cats.items(), key=lambda x: -x[1]):
            pct = value / exp * 100 if exp else 0
            text += f"{CAT_EMOJI.get(cat,'📂')} {html.escape(cat)}: {fmt(value/100,base)} ({pct:.0f}%)\n{bar(value,maximum)}\n"
    if daily:
        text += f"\nДинамика: {sparkline([daily[d] for d in sorted(daily)])}"
        if len(daily) > 1:
            text += f"\nСредний расход в активный день: {fmt(exp/100/len(daily),base)}"
    return text + fx.note()


async def comparison_text(uid):
    current = await get_stats(uid, month_start())
    previous = await get_stats(uid, month_start(-1), month_start())
    user = await get_user(uid)
    base = user["currency"]
    fx = FxReport()
    async def sums(rows):
        exp = inc = 0
        for r in rows:
            val = await fx.cents(r[1], r[2], base)
            if r[4] == "expense":
                exp += val
            else:
                inc += val
        return exp / 100, inc / 100
    try:
        ce, ci = await sums(current)
        pe, pi = await sums(previous)
    except RateMissing as exc:
        return str(exc)
    def change(a, b):
        if b == 0:
            return "новые данные" if a else "без изменений"
        return f"{(a-b)/b*100:+.1f}%"
    text = (f"📊 <b>{month_label(month_start()[:7])} vs {month_label(month_start(-1)[:7])}</b>\n\n"
            f"💸 Расходы: {fmt(ce,base)} / было {fmt(pe,base)} ({change(ce,pe)})\n"
            f"💰 Доходы: {fmt(ci,base)} / было {fmt(pi,base)} ({change(ci,pi)})\n\n")
    days_now = max(1, local_now().day)
    days_prev = max(1, (datetime.strptime(month_start(), "%Y-%m-%d")-timedelta(days=1)).day)
    text += (f"Средний расход в день:\n• сейчас: {fmt(ce/days_now,base)}\n"
             f"• прошлый месяц: {fmt(pe/days_prev,base)}")
    return text + fx.note()


async def top_text(uid):
    rows = await get_stats(uid, month_start())
    user = await get_user(uid)
    base = user["currency"]
    fx = FxReport()
    expenses = []
    for r in rows:
        if r[4] == "expense":
            try:
                val = await fx.value(r[1], r[2], base)
            except RateMissing as exc:
                return str(exc)
            expenses.append((val, r))
    expenses.sort(reverse=True, key=lambda x: x[0])
    text = "🏆 <b>Топ-10 трат месяца</b>\n\n"
    for i, (val, r) in enumerate(expenses[:10], 1):
        text += f"{i}. {fmt(val,base)} — {html.escape(r[3] or '')}\n   {html.escape(r[6] or 'Без категории')}, {r[5][8:10]}.{r[5][5:7]}\n"
    return text + fx.note() if expenses else text + "Пока нет расходов."


async def build_chart(uid, start, title):
    fx = FxReport()
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    rows = await get_stats(uid, start)
    user = await get_user(uid)
    base = user["currency"]
    cats = defaultdict(float)
    daily = defaultdict(float)
    for r in rows:
        if r[4] != "expense":
            continue
        val = await fx.value(r[1], r[2], base)
        key = r[6] or "Без категории"
        cats[key] = money.total((cats[key], val))
        daily[r[5][:10]] = money.total((daily[r[5][:10]], val))
    if not cats or not any(cats.values()):
        return None
    fig, axes = plt.subplots(1, 2, figsize=(13, 6))
    labels = list(cats.keys())
    vals = list(cats.values())
    axes[0].pie(vals, labels=labels, autopct="%1.0f%%", startangle=90)
    axes[0].set_title("Расходы по категориям")
    days = sorted(daily)
    axes[1].plot(days, [daily[d] for d in days], marker="o", color="#4285f4")
    axes[1].set_title("Расходы по дням")
    axes[1].set_ylabel(base)
    axes[1].tick_params(axis="x", rotation=45)
    axes[1].grid(alpha=.25)
    fig.suptitle(title + fx.note())
    fig.tight_layout()
    out = io.BytesIO()
    fig.savefig(out, format="png", dpi=150)
    plt.close(fig)
    out.seek(0)
    return out


async def build_savings_charts(uid):
    fx = FxReport()
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    goals, legacy = await savings_by_goals(uid)
    async with db_connect() as db:
        cur = await db.execute("""SELECT amount,kind,created_at,currency FROM savings_transactions
            WHERE user_id=? ORDER BY created_at,id""", (uid,))
        operations = await cur.fetchall()
        cur = await db.execute("SELECT currency FROM users WHERE user_id=?", (uid,))
        row = await cur.fetchone()
    base = row[0] if row else "BYN"
    goal_values = {}
    for gid, name, emoji, currency, amount in goals:
        goal_values[f"{emoji} {name}"] = await fx.value(amount, currency, base)
    for i, (currency, amount) in enumerate(legacy):
        goal_values["📦 Без цели" if i == 0 else f"📦 Без цели {i+1}"] = await fx.value(amount, currency, base)
    goal_values = {name: amount for name, amount in goal_values.items() if abs(amount) > .005}
    daily = defaultdict(float)
    running = 0.0
    for amount, kind, created, currency in operations:
        val = await fx.value(amount, currency, base)
        running = money.total((running, val if kind == "add" else -val))
        daily[created[:10]] = running
    if not goal_values and not daily:
        return None
    fig, axes = plt.subplots(1, 2, figsize=(13, 6))
    if goal_values:
        names = list(goal_values)
        values = list(goal_values.values())
        if all(value >= 0 for value in values):
            axes[0].pie(values, labels=names, autopct="%1.0f%%", startangle=90)
            axes[0].set_title("Распределение по целям")
        else:
            axes[0].barh(names, values, color="#34a853")
            axes[0].set_title("Остатки целей")
            axes[0].grid(alpha=.2)
    else:
        axes[0].text(.5, .5, "Нет целей", ha="center", va="center")
        axes[0].axis("off")
    if daily:
        dates = sorted(daily)
        values = [daily[d] for d in dates]
        axes[1].plot(dates, values, marker="o", color="#34a853")
        axes[1].fill_between(dates, values, alpha=.15, color="#34a853")
        axes[1].set_title(f"Динамика накоплений, {base}")
        axes[1].tick_params(axis="x", rotation=45)
        axes[1].grid(alpha=.25)
    else:
        axes[1].text(.5, .5, "Нет операций", ha="center", va="center")
        axes[1].axis("off")
    fig.suptitle("Накопления · " + base + fx.note())
    fig.tight_layout()
    out = io.BytesIO()
    fig.savefig(out, format="png", dpi=150)
    plt.close(fig)
    out.seek(0)
    return out


async def build_excel(uid, savings_only=False):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment
    from openpyxl.chart import PieChart, BarChart, Reference
    wb = Workbook()
    fx = FxReport()
    missing = set()

    async def equivalent(amount, currency):
        try:
            return await fx.value(amount, currency, base)
        except RateMissing as exc:
            missing.add(str(exc))
            return None
    ws = wb.active
    ws.title = "Операции" if not savings_only else "Накопления"
    user = await get_user(uid)
    base = user["currency"]
    async with db_connect() as db:
        if savings_only:
            cur = await db.execute("""SELECT s.id,s.amount,s.currency,s.kind,s.note,s.created_at,
                COALESCE(g.emoji || ' ' || g.name, '📦 Без цели')
                FROM savings_transactions s LEFT JOIN savings_goals g ON g.id=s.goal_id
                WHERE s.user_id=? ORDER BY s.id""", (uid,))
            rows = await cur.fetchall()
            ws.append(["ID", "Дата", "Тип", "Описание", "Цель", "Сумма", "Валюта"])
            for r in rows:
                ws.append([r[0], r[5], "Пополнение" if r[3] == "add" else "Снятие",
                           r[4] or "", r[6], r[1], r[2]])
            goals, legacy = await savings_by_goals(uid)
            goal_sheet = wb.create_sheet("По целям")
            goal_sheet.append(["Цель", "Валюта", "Остаток", f"Эквивалент, {base}"])
            for gid, name, emoji, currency, amount in goals:
                goal_sheet.append([f"{emoji} {name}", currency, amount,
                                   await equivalent(amount, currency)])
            for currency, amount in legacy:
                goal_sheet.append(["📦 Без цели", currency, amount,
                                   await equivalent(amount, currency)])
            totals = wb.create_sheet("Остатки по валютам")
            totals.append(["Валюта", "Остаток"])
            for currency, amount in (await savings_totals(uid)).items():
                totals.append([currency, amount])
            sheets_to_style = [ws, goal_sheet, totals]
        else:
            cur = await db.execute("""SELECT t.id,t.created_at,t.type,t.description,c.name,
                t.amount,t.currency FROM transactions t LEFT JOIN categories c ON c.id=t.category_id
                WHERE t.user_id=? ORDER BY t.id""", (uid,))
            rows = await cur.fetchall()
            ws.append(["ID", "Дата", "Тип", "Описание", "Категория", "Сумма", "Валюта"])
            for r in rows:
                ws.append([r[0], r[1], "Доход" if r[2] == "income" else "Расход", r[3], r[4], r[5], r[6]])
            cats, by_currency = defaultdict(int), defaultdict(int)
            for r in rows:
                if r[2] == "expense":
                    name = r[4] or "Без категории"
                    by_currency[name, r[6]] += money.minor(r[5])
                    val = await equivalent(r[5], r[6])
                    if val is not None:
                        cats[name] += money.minor(val)
            summary = wb.create_sheet("По категориям")
            if missing:
                summary.append(["Категория", "Сумма", "Валюта"])
                for (name, code), cents in sorted(by_currency.items()):
                    summary.append([name, cents / 100, code])
            else:
                summary.append(["Категория", f"Сумма, {base}"])
                for name, cents in sorted(cats.items(), key=lambda x: -x[1]):
                    summary.append([name, cents / 100])
            if not missing and any(cats.values()):
                chart = PieChart()
                chart.title = "Расходы по категориям"
                chart.add_data(Reference(summary, min_col=2, min_row=1, max_row=summary.max_row), titles_from_data=True)
                chart.set_categories(Reference(summary, min_col=1, min_row=2, max_row=summary.max_row))
                summary.add_chart(chart, "D2")
            balances = wb.create_sheet("Баланс")
            balances.append(["Валюта", "Начальный баланс", "Доходы", "Расходы", "Остаток"])
            all_totals = await balance_totals(uid)
            currencies = {r[1] for r in all_totals}
            currencies.add(user["initial_currency"])
            for cur_name in sorted(currencies):
                inc = sum(r[2] for r in all_totals if r[0] == "income" and r[1] == cur_name)
                exp = sum(r[2] for r in all_totals if r[0] == "expense" and r[1] == cur_name)
                initial = user["initial_balance"] if cur_name == user["initial_currency"] else 0
                balances.append([cur_name, initial, inc, exp, money.total([initial, inc, -exp])])
            sheets_to_style = [ws, summary, balances]
    if fx.used or missing:
        rates = wb.create_sheet("Курсы")
        rates.append(["ExchangeRate-API · курс на дату расчёта"])
        for note in [*fx.used.values(), *sorted(missing)]:
            rates.append([note])
        sheets_to_style.append(rates)
    for sheet in sheets_to_style:
        for row in sheet.iter_rows():
            for value in row:
                if value.data_type == "f":
                    value.data_type = "s"
        for cell in sheet[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="4285F4")
            cell.alignment = Alignment(horizontal="center")
        sheet.freeze_panes = "A2"
        for col in sheet.columns:
            width = min(50, max(len(str(c.value or "")) for c in col) + 2)
            sheet.column_dimensions[col[0].column_letter].width = width
        if sheet.max_row > 1:
            sheet.auto_filter.ref = sheet.dimensions
    out = io.BytesIO()
    wb.save(out)
    out.seek(0)
    return out


# ---------------- Кнопочное меню и страницы ----------------


def main_menu_kb(private=False):
    from aiogram.types import InlineKeyboardMarkup
    url = WEBHOOK_URL if private and MINI_READY else None
    return InlineKeyboardMarkup(**early_chat.menu_markup(url))


def savings_inline_kb():
    kb = InlineKeyboardBuilder()
    for text, data in [
        ("➕ Пополнить", "savings_add"), ("➖ Снять", "savings_take"),
        ("🎯 Цели", "page_goals_0"), ("📈 Диаграммы", "savings_charts"),
        ("📋 История", "page_savings_0"), ("📥 Excel", "savings_excel"),
        ("⚙️ Меню", "menu_main"),
    ]:
        kb.button(text=text, callback_data=data)
    kb.adjust(2)
    return kb.as_markup()


def page_parts(rows, page):
    pages = max(1, (len(rows) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(0, min(page, pages - 1))
    return rows[page * PAGE_SIZE:(page + 1) * PAGE_SIZE], page, pages


def add_pager(kb, kind, page, pages, back="menu_main"):
    if pages > 1:
        buttons = []
        if page > 0:
            buttons.append(InlineKeyboardButton(text="← Назад", callback_data=f"page_{kind}_{page-1}"))
        buttons.append(InlineKeyboardButton(text=f"{page+1}/{pages}", callback_data="noop"))
        if page + 1 < pages:
            buttons.append(InlineKeyboardButton(text="Вперёд →", callback_data=f"page_{kind}_{page+1}"))
        kb.row(*buttons)
    kb.row(InlineKeyboardButton(text="⚙️ Меню", callback_data=back))


async def recent_view(uid, page=0):
    async with db_connect() as db:
        cur = await db.execute("""SELECT t.id,t.amount,t.currency,t.description,t.type,c.name,t.created_at
            FROM transactions t LEFT JOIN categories c ON c.id=t.category_id
            WHERE t.user_id=? ORDER BY t.id DESC""", (uid,))
        rows = await cur.fetchall()
    visible, page, pages = page_parts(rows, page)
    text = f"📋 <b>Последние операции · {page+1}/{pages}</b>\n\n"
    kb = InlineKeyboardBuilder()
    for txid, amount, cur, desc, typ, cat, created in visible:
        text += (f"{'💰' if typ == 'income' else '💸'} <b>{fmt(amount,cur)}</b> — {html.escape(desc or '')}\n"
                 f"{html.escape(cat or 'Без категории')} · {created[:10]}\n\n")
        kb.row(InlineKeyboardButton(text=f"✏️ Изменить #{txid}", callback_data=f"edit_{txid}"),
               InlineKeyboardButton(text=f"↩️ Удалить #{txid}", callback_data=f"undo_{txid}"))
    if not rows:
        text += "Операций пока нет."
    add_pager(kb, "recent", page, pages)
    return text, kb.as_markup()


async def savings_history_view(uid, page=0):
    async with db_connect() as db:
        cur = await db.execute("""SELECT s.id,s.amount,s.currency,s.kind,s.created_at,
            COALESCE(g.emoji || ' ' || g.name,'📦 Без цели') FROM savings_transactions s
            LEFT JOIN savings_goals g ON g.id=s.goal_id WHERE s.user_id=? ORDER BY s.id DESC""", (uid,))
        rows = await cur.fetchall()
    visible, page, pages = page_parts(rows, page)
    text = f"📋 <b>История накоплений · {page+1}/{pages}</b>\n\n"
    kb = InlineKeyboardBuilder()
    for txid, amount, cur, kind, created, goal in visible:
        sign = "+" if kind == "add" else "−"
        text += f"{created[:10]} {sign}{fmt(amount,cur)} · {html.escape(goal)}\n\n"
        kb.row(InlineKeyboardButton(text=f"↩️ Отменить #{txid}", callback_data=f"sundo_{txid}"))
    if not rows:
        text += "Операций с накоплениями пока нет."
    add_pager(kb, "savings", page, pages, "menu_savings")
    return text, kb.as_markup()


async def recurring_view(uid, page=0):
    async with db_connect() as db:
        cur = await db.execute("""SELECT id,amount,currency,description,period,next_date,active,
            (SELECT COUNT(*) FROM recurring_runs WHERE rule_id=recurring.id AND status='pending')
            FROM recurring WHERE user_id=? ORDER BY id DESC""", (uid,))
        rows = await cur.fetchall()
    visible, page, pages = page_parts(rows, page)
    text = f"🔁 <b>Регулярные расходы · {page+1}/{pages}</b>\n\n"
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(text="➕ Добавить", callback_data="recur_add"))
    for rid, amount, cur, desc, period, next_date, active, pending in visible:
        text += (f"{html.escape(desc)} — {fmt(amount,cur)}\n{RECUR_PERIODS.get(period,period)}, "
                 f"следующий {next_date}\n\n")
        if pending:
            kb.row(InlineKeyboardButton(text=f"Проверить #{rid} · {pending} дат", callback_data=f"miss_{rid}_view_0"))
        kb.row(InlineKeyboardButton(text=f"🗑 Удалить #{rid}", callback_data=f"delrecur_{rid}"))
    if not rows:
        text += "Список пуст."
    add_pager(kb, "recur", page, pages)
    return text, kb.as_markup()


async def categories_view(uid, typ, page=0):
    cats = await get_categories(uid, typ)
    visible, page, pages = page_parts(cats, page)
    text = f"📂 <b>Категории {'расходов' if typ == 'expense' else 'доходов'} · {page+1}/{pages}</b>\n\n"
    text += "\n".join(f"{CAT_EMOJI.get(c['name'],'📂')} {html.escape(c['name'])}" for c in visible)
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(text="💸 Расходы", callback_data="page_cats_expense_0"),
           InlineKeyboardButton(text="💰 Доходы", callback_data="page_cats_income_0"))
    kb.row(InlineKeyboardButton(text="➕ Своя категория", callback_data="cats_new"))
    kb.row(InlineKeyboardButton(text="📌 Мои правила", callback_data=f"page_rules_{typ}_0"))
    add_pager(kb, f"cats_{typ}", page, pages)
    return text, kb.as_markup()


async def rules_view(uid, typ, page=0):
    rows = await rule_rows(uid, typ)
    visible, page, pages = page_parts(rows, page)
    kb = InlineKeyboardBuilder()
    kind = "расходов" if typ == "expense" else "доходов"
    lines = [f"📌 Правила {kind} · {page+1}/{pages}"]
    for rid, name, category in visible:
        lines.append(f"{html.escape(name)} → {html.escape(category)}")
        kb.row(InlineKeyboardButton(text=f"Удалить · {name[:32]}", callback_data=f"forget_{rid}_{typ}_{page}"))
    lines.append("Чтобы добавить или заменить правило, измени категорию операции и нажми «Запомнить для этого названия».")
    add_pager(kb, f"rules_{typ}", page, pages, back=f"page_cats_{typ}_0")
    return "\n\n".join(lines), kb.as_markup()


async def goals_view(uid, page=0):
    goals, legacy = await savings_by_goals(uid)
    visible, page, pages = page_parts(goals, page)
    text = f"🎯 <b>Цели накоплений · {page+1}/{pages}</b>\n\n"
    kb = InlineKeyboardBuilder()
    for gid, name, emoji, currency, amount in visible:
        text += f"{emoji} <b>{html.escape(name)}</b>: {fmt(amount,currency) if abs(amount) > .005 else '0'}\n\n"
        kb.row(InlineKeyboardButton(text=f"➕ {name[:20]}", callback_data=f"sgoal_add_{gid}"),
               InlineKeyboardButton(text=f"➖ {name[:20]}", callback_data=f"sgoal_take_{gid}"))
    if legacy:
        text += "📦 Старые операции без цели: " + ", ".join(fmt(a,c) for c,a in legacy) + "\n"
    if not goals and not legacy:
        text += "Целей пока нет."
    kb.row(InlineKeyboardButton(text="➕ Новая цель", callback_data="snewgoal_add"))
    add_pager(kb, "goals", page, pages, "menu_savings")
    return text, kb.as_markup()


async def search_view(uid, query, page=0):
    q = query.casefold()
    async with db_connect() as db:
        cur = await db.execute("""SELECT t.id,t.amount,t.currency,t.description,t.created_at,c.name,t.type
            FROM transactions t LEFT JOIN categories c ON c.id=t.category_id
            WHERE t.user_id=? ORDER BY t.id DESC""", (uid,))
        rows = [row for row in await cur.fetchall() if q in (row[3] or "").casefold()]
    visible, page, pages = page_parts(rows, page)
    text = f"🔍 <b>Поиск: {html.escape(query)} · {page+1}/{pages}</b>\n\n"
    kb = InlineKeyboardBuilder()
    for txid, amount, cur, desc, created, cat, typ in visible:
        text += (f"{'💰' if typ == 'income' else '💸'} {fmt(amount,cur)} — {html.escape(desc or '')}\n"
                 f"{created[:10]}, {html.escape(cat or 'Без категории')}\n\n")
        kb.row(InlineKeyboardButton(text=f"✏️ #{txid}", callback_data=f"edit_{txid}"),
               InlineKeyboardButton(text=f"↩️ #{txid}", callback_data=f"undo_{txid}"))
    if not rows:
        text += "Ничего не найдено."
    add_pager(kb, "search", page, pages)
    return text, kb.as_markup()


async def budgets_view(uid, page=0):
    async with db_connect() as db:
        cur = await db.execute("""SELECT b.id,b.amount,b.currency,c.name FROM budgets b
            LEFT JOIN categories c ON c.id=b.category_id WHERE b.user_id=? ORDER BY b.id DESC""", (uid,))
        budgets = await cur.fetchall()
    stats = await get_stats(uid, month_start())
    visible, page, pages = page_parts(budgets, page)
    text = f"🎯 <b>Бюджеты на месяц · {page+1}/{pages}</b>\n\n"
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(text="➕ Установить или изменить", callback_data="budget_cats_0"))
    fx = FxReport()
    for bid, amount, cur, name in visible:
        text += f"{html.escape(name or 'Без категории')} · лимит {fmt(amount,cur)}\n"
        try:
            spent = sum([await fx.cents(r[1], r[2], cur) for r in stats
                         if r[4] == "expense" and r[6] == name]) / 100
            text += f"Потрачено {fmt(spent,cur)}\n"
            if amount > 0:
                text += f"{bar(spent,amount)} ({spent/amount*100:.0f}%)\n\n"
        except RateMissing as exc:
            text += f"{exc}\n\n"
        kb.row(InlineKeyboardButton(text=f"🗑 Удалить #{bid}", callback_data=f"delbudget_{bid}"))
    if not budgets:
        text += "Бюджеты пока не установлены."
    add_pager(kb, "budgets", page, pages)
    return text + fx.note(), kb.as_markup()


async def budget_categories_view(uid, page=0):
    cats = await get_categories(uid, "expense")
    visible, page, pages = page_parts(cats, page)
    text = "Выбери категорию для месячного бюджета:"
    kb = InlineKeyboardBuilder()
    for cat in visible:
        kb.row(InlineKeyboardButton(text=f"{CAT_EMOJI.get(cat['name'],'📂')} {cat['name']}",
                                    callback_data=f"budget_{cat['id']}"))
    add_pager(kb, "budgetcats", page, pages, "page_budgets_0")
    return text, kb.as_markup()


async def show_page(c, text, keyboard):
    try:
        await c.message.edit_text(text, reply_markup=keyboard)
    except Exception:
        await c.message.answer(text, reply_markup=keyboard)
    await c.answer()


async def page_handler(c: CallbackQuery, state: FSMContext):
    data = c.data
    uid = c.from_user.id
    page = int(data.rsplit("_", 1)[1])
    if data.startswith("page_recent_"):
        text, kb = await recent_view(uid, page)
    elif data.startswith("page_savings_"):
        text, kb = await savings_history_view(uid, page)
    elif data.startswith("page_recur_"):
        text, kb = await recurring_view(uid, page)
    elif data.startswith(("page_rules_income_", "page_rules_expense_")):
        text, kb = await rules_view(uid, data.split("_")[2], page)
    elif data.startswith("page_cats_expense_"):
        text, kb = await categories_view(uid, "expense", page)
    elif data.startswith("page_cats_income_"):
        text, kb = await categories_view(uid, "income", page)
    elif data.startswith("page_goals_"):
        text, kb = await goals_view(uid, page)
    elif data.startswith("page_search_"):
        query = (await state.get_data()).get("search_query", "")
        if not query:
            return await c.answer("Повтори поиск через меню.", show_alert=True)
        text, kb = await search_view(uid, query, page)
    elif data.startswith("page_budgets_"):
        text, kb = await budgets_view(uid, page)
    elif data.startswith("page_budgetcats_"):
        text, kb = await budget_categories_view(uid, page)
    else:
        return await c.answer()
    await show_page(c, text, kb)


# ---------------- Команды ----------------

async def cmd_app(m: Message):
    if not MINI_READY or not WEBHOOK_URL.startswith("https://") or m.chat.type != "private":
        return await m.answer("Открой приложение в личном чате с ботом на сервере.")
    await m.answer("Money Wealth", reply_markup=miniapp.launch_keyboard(WEBHOOK_URL))


async def cmd_start(m: Message, state: FSMContext):
    if state is not None:
        await state.clear()
    user = await get_user(m.from_user.id)
    if not user:
        await ensure_user(m.from_user.id)
        kb = InlineKeyboardBuilder()
        for c in CURRENCIES:
            kb.button(text=c, callback_data=f"curr_{c}")
        kb.adjust(3)
        await m.answer("👋 Привет! Я помогу вести доходы и расходы.\n\nВыбери основную валюту:",
                       reply_markup=kb.as_markup())
        return
    await m.answer("Главное меню. Напиши трату или список трат — каждая строка станет отдельной операцией.",
                   reply_markup=MAIN_KB)


async def cmd_help(m: Message):
    await m.answer("""<b>Как пользоваться</b>

• Одна трата: <code>кофе 5,50</code>
• Несколько трат — каждая с новой строки:
<code>Кола 5
пицца 10
шорты 89</code>
Это три отдельные операции на 104.
• Доход: «💰 Доход», затем <code>зарплата 2500</code>
• Голосом: отправь voice с суммой и описанием
• «📋 Операции» — изменение и удаление без команд
• «⚙️ Меню» — поиск, Excel, накопления, бюджеты и настройки
• /menu — кнопки прямо под сообщением
• /keyboard — вернуть клавиатуру
• /app — открыть приложение
• /cancel — отменить текущий ввод

Если в одной строке списка ошибка, бот не сохранит весь список и покажет, что исправить.""",
                   reply_markup=main_menu_kb(m.chat.type == "private"))


async def cmd_keyboard(m: Message, state: FSMContext):
    await state.clear()
    await m.answer(early_chat.KEYBOARD_TEXT,
                   reply_markup=MAIN_KB)


async def cmd_menu(m: Message, state: FSMContext = None):
    if state:
        await state.clear()
    await m.answer("⚙️ <b>Меню</b>", reply_markup=main_menu_kb(m.chat.type == "private"))


async def cmd_search(m: Message, state: FSMContext):
    await state.clear()
    await state.set_state(SearchState.query)
    kb = InlineKeyboardBuilder()
    kb.button(text="❌ Отмена", callback_data="cancel_fsm")
    await m.answer("🔍 Введи слово или часть описания операции:", reply_markup=kb.as_markup())


async def balance_text(uid):
    user = await get_user(uid)
    if not user:
        return None
    totals = await balance_totals(uid)
    data = defaultdict(lambda: {"income": 0, "expense": 0})
    for typ, cur, amount in totals:
        data[cur][typ] += amount
    currencies = set(data)
    currencies.add(user["initial_currency"])
    text = "💳 <b>Баланс</b>\n\n"
    for cur in sorted(currencies):
        initial = user["initial_balance"] if cur == user["initial_currency"] else 0
        inc, exp = data[cur]["income"], data[cur]["expense"]
        text += (f"<b>{cur}</b>: {fmt(money.total([initial, inc, -exp]),cur)}\n"
                 f"   начальный {fmt(initial,cur)} + доходы {fmt(inc,cur)} − расходы {fmt(exp,cur)}\n")
    return text


async def cmd_balance(m: Message, uid=None):
    text = await balance_text(uid or m.from_user.id)
    if not text:
        return await m.answer("Для начала нажми /start.")
    await m.answer(text, reply_markup=MAIN_KB)


async def cmd_savings(m: Message, uid=None):
    uid = uid or m.from_user.id
    totals = await savings_totals(uid)
    goals, legacy = await savings_by_goals(uid)
    if not totals:
        text = "🏦 <b>Накопления</b>\n\nОбщий остаток: <b>0</b>"
    else:
        text = "🏦 <b>Накопления</b>\n\n<b>Общий остаток по валютам:</b>\n"
        text += "\n".join(f"• {fmt(amount, currency)}" for currency, amount in sorted(totals.items()))
    if goals:
        text += "\n\n<b>По целям:</b>"
        for gid, name, emoji, currency, amount in goals[:PAGE_SIZE]:
            text += f"\n{emoji} {html.escape(name)}: <b>{fmt(amount,currency) if abs(amount) > .005 else '0'}</b>"
        if len(goals) > PAGE_SIZE:
            text += "\nВсе цели — на странице «🎯 Цели»."
    if legacy:
        text += "\n\n<b>Ранее без цели:</b>"
        for currency, amount in legacy:
            text += f"\n📦 {fmt(amount,currency)}"
    text += "\n\nНакопления хранятся отдельно и <b>не меняют основной баланс</b>."
    await m.answer(text, reply_markup=savings_inline_kb())


async def cmd_savings_add(m: Message, state: FSMContext, uid=None):
    uid = uid or m.from_user.id
    await state.clear()
    await state.set_state(SavingsState.mode)
    await state.update_data(kind="add")
    text, kb = await goals_view(uid, 0)
    await m.answer("Куда добавить накопления? Выбери цель или создай новую:\n\n" + text, reply_markup=kb)


async def cmd_savings_take(m: Message, state: FSMContext, uid=None):
    uid = uid or m.from_user.id
    await state.clear()
    goals = await savings_goals(uid)
    if not goals:
        return await m.answer("Сначала создай цель через «➕ Пополнить».", reply_markup=savings_inline_kb())
    await state.set_state(SavingsState.mode)
    await state.update_data(kind="take")
    text, kb = await goals_view(uid, 0)
    await m.answer("Откуда снять накопления?\n\n" + text, reply_markup=kb)


async def savings_goal_chosen(c: CallbackQuery, state: FSMContext):
    _, kind, gid = c.data.split("_")
    goal = await get_goal(c.from_user.id, int(gid))
    if not goal:
        return await c.answer("Цель не найдена", show_alert=True)
    await state.update_data(goal_id=goal["id"], kind=kind)
    await state.set_state(SavingsState.amount)
    await c.message.edit_text(f"{goal['emoji']} <b>{goal['name']}</b>\nВалюта: {goal['currency']}")
    await c.message.answer("Введи сумму пополнения:" if kind == "add" else "Введи сумму снятия:")
    await c.answer()


async def savings_new_goal(c: CallbackQuery, state: FSMContext):
    kind = c.data.rsplit("_", 1)[-1]
    await state.update_data(kind=kind)
    await state.set_state(SavingsState.new_goal)
    await c.message.edit_text("Новая цель")
    await c.message.answer("Напиши: <b>эмодзи название валюта</b>\nНапример: <code>🚗 На машину BYN</code>\n"
                           "Если валюту не указать, будет USD.")
    await c.answer()


async def savings_goal_text(m: Message, state: FSMContext):
    data = await state.get_data()
    name, emoji, currency = parse_goal_text(m.text)
    if not name:
        return await m.answer("Напиши название цели, например: 🚗 На машину BYN")
    gid = await create_savings_goal(m.from_user.id, name, emoji, currency)
    await state.update_data(goal_id=gid)
    await state.set_state(SavingsState.amount)
    await m.answer(f"Создана цель {emoji} <b>{name}</b> ({currency}).\n"
                   + ("Теперь введи сумму пополнения:" if data.get("kind") == "add" else "Теперь введи сумму снятия:"))


async def savings_amount(m: Message, state: FSMContext):
    amount = operation_amount(m.text)
    if amount is None or amount <= 0:
        return await m.answer("Введи положительную сумму, например 100 или 25,50")
    data = await state.get_data()
    result, error = await record_savings(m.from_user.id, data["goal_id"], data["kind"], amount)
    await state.clear()
    if error:
        return await m.answer(error, reply_markup=SAVINGS_KB)
    txid, currency, remaining = result
    goal = await get_goal(m.from_user.id, data["goal_id"])
    action = "Пополнено" if data["kind"] == "add" else "Снято"
    kb = InlineKeyboardBuilder()
    kb.button(text="↩️ Отменить операцию", callback_data=f"sundo_{txid}")
    await receipt(m, f"✅ {action}: {fmt(amount,currency)}\n{goal['emoji']} {goal['name']}\n"
                   f"Остаток цели: {fmt(remaining,currency)}", reply_markup=kb.as_markup())
    await receipt(m, "Накопления обновлены.", reply_markup=SAVINGS_KB)


async def savings_goals_list(m: Message):
    text, kb = await goals_view(m.from_user.id, 0)
    await m.answer(text, reply_markup=kb)


async def savings_history(m: Message):
    text, kb = await savings_history_view(m.from_user.id, 0)
    await m.answer(text, reply_markup=kb)


async def savings_charts(m: Message, uid=None):
    uid = uid or m.from_user.id
    wait = await m.answer("📈 Строю диаграммы…")
    try:
        chart = await build_savings_charts(uid)
    except RateMissing as exc:
        return await m.answer(str(exc))
    finally:
        await wait.delete()
    if not chart:
        return await m.answer("Пока нет накоплений для диаграммы.", reply_markup=savings_inline_kb())
    await m.answer_photo(BufferedInputFile(chart.read(), filename="savings.png"),
                         caption="Диаграммы по целям и динамика. Разные валюты приведены к основной по актуальному курсу.")


async def savings_excel(m: Message, uid=None):
    uid = uid or m.from_user.id
    wait = await m.answer("📥 Формирую Excel накоплений…")
    try:
        file = await build_excel(uid, savings_only=True)
        await m.answer_document(BufferedInputFile(file.read(), filename=f"savings_{today()}.xlsx"),
                                caption="Накопления: операции, остатки по валютам и целям.")
    except Exception as e:
        log.exception("savings excel")
        await m.answer(f"Не удалось создать файл: {e}")
    await wait.delete()


async def cmd_stats(m: Message):
    await m.answer("📊 Выбери период и отчёт:", reply_markup=stats_kb())


async def cmd_income(m: Message, state: FSMContext):
    await state.clear()
    await state.set_state(IncomeState.text)
    kb = InlineKeyboardBuilder()
    kb.button(text="❌ Отмена", callback_data="cancel_fsm")
    await m.answer("💰 Введи доход текстом или голосом. Например: «зарплата 2500».",
                   reply_markup=kb.as_markup())


async def cmd_expense(m: Message, state: FSMContext):
    await state.clear()
    await state.set_state(ExpenseState.text)
    kb = InlineKeyboardBuilder()
    kb.button(text="❌ Отмена", callback_data="cancel_fsm")
    await m.answer("💸 Введи одну трату или список — каждая строка с названием и суммой станет отдельной операцией.",
                   reply_markup=kb.as_markup())


async def cmd_cancel(m: Message, state: FSMContext):
    args = m.text.split()
    if len(args) == 1:
        await state.clear()
        return await m.answer("Действие отменено.", reply_markup=MAIN_KB)
    try:
        txid = int(args[1])
    except ValueError:
        return await m.answer("Удалять операции можно кнопками в «📋 Операции».")
    async with db_connect() as db:
        cur = await db.execute("SELECT id FROM transactions WHERE id=? AND user_id=?", (txid, m.from_user.id))
        if not await cur.fetchone():
            return await m.answer("Операция не найдена.")
        await db.execute("DELETE FROM transactions WHERE id=? AND user_id=?", (txid, m.from_user.id))
        await db.commit()
    await receipt(m, f"Операция #{txid} удалена.")


async def cmd_savings_cancel(m: Message):
    parts = m.text.split()
    if len(parts) != 2 or not parts[1].isdigit():
        return await m.answer("Отменять операции накоплений можно кнопками в истории.")
    await undo_savings_id(m, int(parts[1]))


async def undo_savings_id(m, txid, uid=None):
    uid = uid or m.from_user.id
    async with db_connect() as db:
        await db.execute("BEGIN IMMEDIATE")
        try:
            cur = await db.execute("""SELECT amount,kind,goal_id FROM savings_transactions
                                      WHERE id=? AND user_id=?""", (txid, uid))
            row = await cur.fetchone()
            if not row:
                await db.rollback()
                return await m.answer("Операция накопления не найдена.")
            amount, kind, goal_id = row
            balance_sql = """SELECT COALESCE(CAST(SUM(CASE WHEN kind='add' THEN amount_minor ELSE -amount_minor END) AS DOUBLE PRECISION)/100,0)
                FROM savings_transactions WHERE user_id=? AND """
            if goal_id is None:
                cur = await db.execute(balance_sql + "goal_id IS NULL", (uid,))
            else:
                cur = await db.execute(balance_sql + "goal_id=?", (uid, goal_id))
            balance = (await cur.fetchone())[0]
            if kind == "add" and money.minor(balance) < money.minor(amount):
                await db.rollback()
                return await m.answer("Нельзя отменить пополнение: часть денег уже снята.")
            await db.execute("DELETE FROM savings_transactions WHERE id=? AND user_id=?", (txid, uid))
            await db.commit()
            await receipt(m, f"↩️ Операция накопления #{txid} отменена.")
        except Exception:
            await db.rollback()
            raise


async def cmd_export(m: Message, uid=None):
    uid = uid or m.from_user.id
    wait = await m.answer("📥 Формирую Excel…")
    try:
        file = await build_excel(uid)
        await m.answer_document(BufferedInputFile(file.read(), filename=f"expenses_{today()}.xlsx"),
                                caption="Твои операции, баланс и расходы по категориям.")
    except Exception as e:
        log.exception("excel")
        await m.answer(f"Не удалось создать файл: {e}")
    await wait.delete()


async def cmd_find(m: Message, state: FSMContext):
    query = m.text.split(maxsplit=1)
    if len(query) < 2:
        return await m.answer("Поиск доступен кнопкой «🔍 Поиск» в меню.")
    await state.clear()
    await state.set_state(SearchState.query)
    await state.update_data(search_query=query[1])
    text, kb = await search_view(m.from_user.id, query[1], 0)
    await m.answer(text, reply_markup=kb)


async def cmd_categories(m: Message, uid=None):
    uid = uid or m.from_user.id
    text, kb = await categories_view(uid, "expense", 0)
    await m.answer(text, reply_markup=kb)


async def cmd_budgets(m: Message, uid=None):
    uid = uid or m.from_user.id
    text, kb = await budgets_view(uid, 0)
    await m.answer(text, reply_markup=kb)


async def cmd_recurring(m: Message, state: FSMContext = None, uid=None):
    uid = uid or m.from_user.id
    text, kb = await recurring_view(uid, 0)
    await m.answer(text, reply_markup=kb)


async def cmd_settings(m: Message, uid=None):
    uid = uid or m.from_user.id
    user = await get_user(uid)
    kb = InlineKeyboardBuilder()
    kb.button(text="💱 Валюта", callback_data="settings_currency")
    kb.button(text="🏦 Начальный баланс", callback_data="settings_initial")
    kb.button(text="📂 Категории", callback_data="settings_cats")
    kb.button(text="💼 Зарплата", callback_data="settings_salary")
    kb.button(text="🔔 Дайджест", callback_data="settings_digest")
    kb.button(text="📋 Последние операции", callback_data="settings_recent")
    kb.button(text="⚙️ Меню", callback_data="menu_main")
    kb.adjust(2)
    await m.answer(f"⚙️ <b>Настройки</b>\nОсновная валюта: {user['currency']}\n"
                   f"Начальный баланс: {fmt(user['initial_balance'],user['initial_currency'])}\n"
                   f"Дайджест: {user['digest'] or 'off'}", reply_markup=kb.as_markup())


async def cmd_reminders(m: Message, uid=None):
    uid = uid or m.from_user.id
    user = await get_user(uid)
    kb = InlineKeyboardBuilder()
    for text, data in [("Ежедневно 21:00", "digest_daily"), ("Еженедельно", "digest_weekly"),
                       ("Выключить", "digest_off"), ("💼 День зарплаты", "remind_salary"),
                       ("⚙️ Меню", "menu_main")]:
        kb.button(text=text, callback_data=data)
    kb.adjust(1)
    salary = f"{user['salary_day']} числа" if user["salary_day"] else "не настроена"
    await m.answer(f"🔔 Напоминания\nЗарплата: {salary}\nДайджест: {user['digest'] or 'off'}",
                   reply_markup=kb.as_markup())


async def cmd_backup(m: Message):
    if not BACKUP_CHAT_ID or str(m.from_user.id) != str(BACKUP_CHAT_ID):
        return await m.answer("Резервные копии доступны владельцу после настройки BACKUP_CHAT_ID.")
    if not await send_backup(m.bot):
        await m.answer("Не удалось отправить резервную копию. Проверь настройки и повтори позже.")


# ---------------- Callbacks ----------------

async def answer_callback(c):
    """Не прерывает обработку кнопки, если сервер проснулся позже срока Telegram."""
    try:
        await c.answer()
    except TelegramBadRequest as e:
        if "query is too old" not in str(e) and "query ID is invalid" not in str(e):
            raise
        log.warning("Callback уже устарел, продолжаю выполнение: %s", c.data)


async def callback_handler(c: CallbackQuery, state: FSMContext):
    data = c.data
    uid = c.from_user.id
    await answer_callback(c)
    if data.startswith("review_"):
        _, ticket, decision = data.split("_")
        draft = await state.get_data()
        if await state.get_state() != BatchState.review.state or ticket != draft.get("ticket"):
            return await c.message.answer("Этот список уже закрыт.")
        await state.clear()
        if decision != "yes":
            return await receipt(c.message, "Список отменён.", edit=True)
        return await commit_list(c.message, uid, draft["batch_items"], draft["currency"])
    if data.startswith("miss_"):
        return await review_recurring(c, uid)
    if data.startswith("batch_"):
        return await batch_action(c, uid)
    if data.startswith("remember_"):
        _, txid, tag = data.split("_")
        if not await remember_category(uid, int(txid), tag):
            return await c.message.answer("Операция изменилась. Выбери категорию заново.")
        return await receipt(c.message, "📌 Правило сохранено. Управление — «Категории» → «Мои правила».")
    if data.startswith("forget_"):
        _, rid, typ, page = data.split("_")
        if typ not in ("expense", "income"):
            return
        async with db_connect() as db:
            await db.execute("DELETE FROM rules WHERE id=? AND user_id=? AND keyword LIKE ?",
                             (int(rid), uid, f"manual:{typ}:%"))
            await db.commit()
        text, kb = await rules_view(uid, typ, int(page))
        return await receipt(c.message, text, reply_markup=kb, edit=True)
    if data.startswith("price_"):
        return await choose_price(c, state)
    if data == "noop":
        return
    if data == "cancel_fsm":
        await state.clear()
        return await c.message.answer("Действие отменено.", reply_markup=MAIN_KB)
    if data.startswith("menu_"):
        await state.clear()
    if data == "menu_main":
        return await cmd_menu(c.message)
    if data == "menu_keyboard":
        return await cmd_keyboard(c.message, state)
    if data == "menu_income":
        return await cmd_income(c.message, state)
    if data == "menu_expense":
        return await cmd_expense(c.message, state)
    if data == "menu_stats":
        return await cmd_stats(c.message)
    if data == "menu_balance":
        return await cmd_balance(c.message, uid)
    if data == "menu_recent":
        text, kb = await recent_view(uid, 0)
        return await c.message.answer(text, reply_markup=kb)
    if data == "menu_savings":
        return await cmd_savings(c.message, uid)
    if data == "menu_budgets":
        return await cmd_budgets(c.message, uid)
    if data == "menu_recurring":
        return await cmd_recurring(c.message, uid=uid)
    if data == "menu_categories":
        return await cmd_categories(c.message, uid)
    if data == "menu_search":
        return await cmd_search(c.message, state)
    if data == "menu_excel":
        return await cmd_export(c.message, uid)
    if data == "menu_reminders":
        return await cmd_reminders(c.message, uid)
    if data == "menu_settings":
        return await cmd_settings(c.message, uid)
    if data == "menu_help":
        return await cmd_help(c.message)
    if data == "savings_add":
        return await cmd_savings_add(c.message, state, uid)
    if data == "savings_take":
        return await cmd_savings_take(c.message, state, uid)
    if data == "savings_charts":
        return await savings_charts(c.message, uid)
    if data == "savings_excel":
        return await savings_excel(c.message, uid)
    if data.startswith("curr_"):
        currency = data.split("_")[1]
        await ensure_user(uid)
        async with db_connect() as db:
            cur = await db.execute("SELECT initial_balance FROM users WHERE user_id=?", (uid,))
            row = await cur.fetchone()
            if row and row[0] is not None and row[0] != 0:
                await db.execute("UPDATE users SET currency=? WHERE user_id=?", (currency, uid))
                await db.commit()
                await c.message.edit_text(f"Основная валюта изменена на {currency}.")
                return await c.message.answer("Готово.", reply_markup=MAIN_KB)
            await db.execute("UPDATE users SET currency=?,initial_currency=? WHERE user_id=?", (currency, currency, uid))
            await db.commit()
        await state.set_state(OnboardState.balance)
        await c.message.edit_text(f"Валюта: {currency}")
        return await c.message.answer(f"Сколько денег у тебя сейчас? Введи начальный баланс в {currency}.\nЕсли начинаешь с нуля — напиши 0.")
    if data.startswith("cat_") and not data.startswith("catnew_"):
        _, typ, cid = data.split("_")
        fsm = await state.get_data()
        amount, description = fsm.get("amount"), fsm.get("description")
        if not amount:
            return await c.message.answer("Данные устарели, повтори операцию.")
        async with db_connect() as db:
            cur = await db.execute("SELECT id FROM categories WHERE id=? AND user_id=? AND type=?",
                                   (int(cid), uid, typ))
            if not await cur.fetchone():
                return await c.message.answer("Категория не найдена.")
        txid = await save_transaction(uid, amount, fsm["currency"], int(cid), description, typ)
        await state.clear()
        return await receipt(c.message,
            f"✅ Сохранено: {fmt(amount,fsm['currency'])}\n{html.escape(description)}",
            edit=True, reply_markup=tx_actions(txid))
    if data.startswith("catnew_"):
        typ = data.split("_")[1]
        await state.set_state(CustomCatState.text)
        await state.update_data(typ=typ)
        return await c.message.answer("Введи название новой категории:")
    if data.startswith(("recategorize_", "closeedit_")):
        parts = data.split("_")
        fsm = await state.get_data()
        ticket = fsm.get("edit_ticket")
        if (not ticket or parts[-1] != ticket or await state.get_state() != EditState.text.state
                or len(parts) != (2 if parts[0] == "closeedit" else 4)):
            return await c.message.answer("Этот экран закрыт. Используй последнее сообщение для редактирования.")
        if parts[0] == "closeedit":
            await state.clear()
            return await c.message.answer("Редактирование закрыто.")
        txid = fsm["txid"]
        if parts[1] != str(txid) or not re.fullmatch(r"[0-9]{1,10}", parts[2]):
            return await c.message.answer("Проверь выбранную операцию.")
        cid = int(parts[2])
        async with db_connect() as db:
            cur = await db.execute(f"""UPDATE transactions SET category_id=?
                WHERE id=? AND user_id=? AND {edit_version_sql()}=? AND EXISTS (
                    SELECT 1 FROM categories c WHERE c.id=? AND c.user_id=?
                    AND c.type=transactions.type)""", (cid, txid, uid, fsm["edit_version"], cid, uid))
            await db.commit()
        if cur.rowcount != 1:
            current = await tx_full(uid, txid)
            if not current or current[7] != fsm["edit_version"]:
                return await edit_conflict(c.message, state, uid, txid)
            return await c.message.answer("Категория недоступна.")
        await state.clear()
        tx = await tx_full(uid, txid)
        if tx:
            return await receipt(c.message,
                f"✅ #{txid} · {html.escape(tx[3] or '')} · {fmt(tx[1], tx[2])}\n"
                f"Категория: {html.escape(tx[5])}", edit=True, reply_markup=tx_actions(txid, rule_tag(tx)))
        return
    if data.startswith("edit_"):
        txid = int(data.split("_")[1])
        tx = await tx_full(uid, txid)
        if not tx:
            return await c.message.answer("Операция не найдена.")
        kb = InlineKeyboardBuilder()
        ticket = secrets.token_hex(6)
        for cat in await get_categories(uid, tx[4]):
            kb.button(text=cat["name"], callback_data=f"recategorize_{txid}_{cat['id']}_{ticket}")
        kb.button(text="Закрыть", callback_data=f"closeedit_{ticket}")
        kb.adjust(2)
        await state.set_state(EditState.text)
        await state.update_data(txid=txid, edit_ticket=ticket, edit_version=tx[7])
        return await c.message.answer(
            f"#{txid} · {html.escape(tx[3] or '')} · {fmt(tx[1], tx[2])}\n"
            f"Сейчас: {html.escape(tx[5])}. Выбери категорию или введи новую сумму и описание. "
            "Если отправишь только сумму, описание сохранится.", reply_markup=kb.as_markup())
    if data.startswith("undo_"):
        txid = int(data.split("_")[1])
        if not await tx_full(uid, txid):
            return await c.message.answer("Операция не найдена или уже удалена.")
        async with db_connect() as db:
            await db.execute("DELETE FROM transactions WHERE id=? AND user_id=?", (txid, uid))
            await db.commit()
        return await receipt(c.message, f"↩️ Операция #{txid} отменена.", edit=True)
    if data.startswith("sundo_"):
        return await undo_savings_id(c.message, int(data.split("_")[1]), uid)
    if data.startswith("stats_"):
        action = data.split("_")[1]
        if action != "search" and not await get_user(uid):
            kb = InlineKeyboardBuilder()
            for currency in CURRENCIES:
                kb.button(text=currency, callback_data=f"curr_{currency}")
            kb.adjust(3)
            return await c.message.answer(
                "После сброса нужно заново настроить бота. Выбери основную валюту:",
                reply_markup=kb.as_markup())
        if action == "day":
            return await c.message.answer(await stats_text(uid, today(), "Сегодня"))
        if action == "week":
            start = week_start(local_now())
            return await c.message.answer(await stats_text(uid, start, "Последние 7 дней"))
        if action == "month":
            return await c.message.answer(await stats_text(uid, month_start(), month_label(month_start()[:7])))
        if action == "compare":
            return await c.message.answer(await comparison_text(uid))
        if action == "top":
            return await c.message.answer(await top_text(uid))
        if action == "search":
            return await cmd_search(c.message, state)
        if action == "excel":
            return await cmd_export(c.message, uid)
        if action == "charts":
            wait = await c.message.answer("📈 Строю графики…")
            try:
                chart = await build_chart(uid, month_start(), month_label(month_start()[:7]))
            except RateMissing as exc:
                return await c.message.answer(str(exc))
            finally:
                await wait.delete()
            if chart:
                return await c.message.answer_photo(BufferedInputFile(chart.read(), filename="stats.png"))
            return await c.message.answer("Пока нет расходов для графика.")
    if data.startswith("budget_cats_"):
        text, kb = await budget_categories_view(uid, int(data.rsplit("_", 1)[1]))
        return await c.message.answer(text, reply_markup=kb)
    if data.startswith("budget_"):
        cid = int(data.split("_")[1])
        await state.set_state(BudgetState.amount)
        await state.update_data(category_id=cid)
        return await c.message.answer("Введи лимит на месяц в основной валюте:")
    if data.startswith("delbudget_"):
        bid = int(data.split("_")[1])
        async with db_connect() as db:
            await db.execute("DELETE FROM budgets WHERE id=? AND user_id=?", (bid, uid))
            await db.commit()
        text, kb = await budgets_view(uid, 0)
        return await c.message.answer("🗑 Бюджет удалён.\n\n" + text, reply_markup=kb)
    if data.startswith("delrecur_"):
        rid = int(data.split("_")[1])
        async with db_connect() as db:
            await db.execute("DELETE FROM recurring WHERE id=? AND user_id=?", (rid, uid))
            await db.commit()
        text, kb = await recurring_view(uid, 0)
        return await c.message.answer("🗑 Регулярный расход удалён.\n\n" + text, reply_markup=kb)
    if data.startswith("cats_"):
        action = data.split("_")[1]
        if action == "new":
            kb = InlineKeyboardBuilder()
            kb.button(text="Расход", callback_data="catnew_expense")
            kb.button(text="Доход", callback_data="catnew_income")
            kb.adjust(2)
            return await c.message.answer("Тип категории:", reply_markup=kb.as_markup())
        text, kb = await categories_view(uid, action, 0)
        return await c.message.answer(text, reply_markup=kb)
    if data == "settings_currency":
        kb = InlineKeyboardBuilder()
        for cur in CURRENCIES:
            kb.button(text=cur, callback_data=f"curr_{cur}")
        kb.adjust(3)
        return await c.message.answer("Выбери валюту:", reply_markup=kb.as_markup())
    if data == "settings_initial":
        await state.set_state(OnboardState.balance)
        return await c.message.answer("Введи новый начальный баланс. Операции не удалятся.")
    if data == "settings_cats":
        return await cmd_categories(c.message, uid)
    if data == "settings_recent":
        text, kb = await recent_view(uid, 0)
        return await c.message.answer(text, reply_markup=kb)
    if data in ("settings_salary", "remind_salary"):
        await state.set_state(RecurState.text)
        await state.update_data(salary=True)
        return await c.message.answer("Введи день зарплаты и сумму, например: «25 2500».\nНапоминание придёт 25 числа.")
    if data == "settings_digest":
        return await cmd_reminders(c.message, uid)
    if data.startswith("digest_"):
        mode = data.split("_")[1]
        async with db_connect() as db:
            await db.execute("UPDATE users SET digest=? WHERE user_id=?", (mode, uid))
            await db.commit()
        return await c.message.answer(f"Дайджест: {mode}")
    if data == "recur_add":
        await state.set_state(RecurState.text)
        return await c.message.answer("Введи регулярный расход: «интернет 30»")
    if data == "recur_list":
        text, kb = await recurring_view(uid, 0)
        return await c.message.answer(text, reply_markup=kb)
    if data.startswith("recurperiod_"):
        period = data.split("_")[1]
        fsm = await state.get_data()
        amount, desc = fsm.get("amount"), fsm.get("description")
        if not amount or period not in RECUR_PERIODS:
            return await c.message.answer("Данные устарели. Добавь регулярный расход ещё раз.")
        cats = await get_categories(uid, "expense")
        cat = await ai_category(desc, cats, "expense")
        cid = next((x["id"] for x in cats if x["name"].casefold() == cat.casefold()), None)
        if cid is None:
            cid = await add_category(uid, cat, "expense")
        async with db_connect() as db:
            await db.write_price("""INSERT INTO recurring(user_id,{price},currency,category_id,description,period,next_date)
                VALUES(?,?,?,?,?,?,?)""", (uid, amount, fsm["currency"], cid, desc, period, today()))
            await db.commit()
        await state.clear()
        return await receipt(c.message, f"✅ {html.escape(desc)}: {fmt(amount,fsm['currency'])}, {RECUR_PERIODS[period]}.")


# ---------------- FSM ввод ----------------

async def onboard_balance(m: Message, state: FSMContext):
    amount = operation_amount(m.text)
    if amount is None or amount < 0:
        return await m.answer("Введи число, например 1500 или 0")
    user = await get_user(m.from_user.id)
    async with db_connect() as db:
        await db.write_price("UPDATE users SET {price}=?,initial_currency=? WHERE user_id=?",
                         (amount, user["currency"], m.from_user.id), pos=0, field="initial_balance")
        await db.commit()
    await state.clear()
    await receipt(m, f"✅ Начальный баланс: {fmt(amount,user['currency'])}\nТеперь можно добавлять операции.",
                   reply_markup=MAIN_KB)


async def income_text(m: Message, state: FSMContext):
    await state.clear()
    await process_operation(m, m.text, "income", state)


async def expense_text(m: Message, state: FSMContext):
    await state.clear()
    await process_expense_input(m, m.text, state)


async def custom_cat_text(m: Message, state: FSMContext):
    fsm = await state.get_data()
    name = m.text.strip()[:40]
    if not name:
        return await m.answer("Название категории не должно быть пустым.")
    typ = fsm.get("typ", "expense")
    cid = await add_category(m.from_user.id, name, typ)
    amount = fsm.get("amount")
    await state.clear()
    if amount:
        txid = await save_transaction(m.from_user.id, amount, fsm["currency"], cid,
                                      fsm.get("description") or heuristic_description(name, amount, typ), typ)
        await receipt(m, f"✅ Категория «{html.escape(name)}» создана, операция сохранена.",
                       reply_markup=tx_actions(txid))
    else:
        await receipt(m, f"✅ Категория «{html.escape(name)}» создана.")


async def search_text(m: Message, state: FSMContext):
    query = m.text.strip()
    if not query:
        return await m.answer("Введи слово для поиска.")
    await state.update_data(search_query=query)
    text, kb = await search_view(m.from_user.id, query, 0)
    await m.answer(text, reply_markup=kb)


async def edit_text(m: Message, state: FSMContext):
    fsm = await state.get_data()
    txid = fsm.get("txid")
    amount = operation_amount(m.text)
    if amount is None or amount <= 0:
        return await m.answer("Укажи одну сумму, например «такси 15».")
    tx = await tx_full(m.from_user.id, txid)
    if not tx:
        await state.clear()
        return await m.answer("Операция уже удалена.")
    desc = tx[3] if not re.search(r"[а-яёa-z]", m.text, re.I) else heuristic_description(m.text, amount, tx[4])
    async with db_connect() as db:
        cur = await db.write_price(
            "UPDATE transactions SET {price}=?,description=? WHERE id=? AND user_id=? AND "
            + edit_version_sql() + "=?", (amount, desc, txid, m.from_user.id, fsm.get("edit_version")), pos=0)
        await db.commit()
    if cur.rowcount != 1:
        return await edit_conflict(m, state, m.from_user.id, txid)
    await state.clear()
    await receipt(m, f"✏️ Операция #{txid} изменена: {fmt(amount, tx[2])} — {html.escape(desc or '')}",
                   reply_markup=tx_actions(txid))


async def budget_amount(m: Message, state: FSMContext):
    amount = operation_amount(m.text)
    if amount is None or amount <= 0:
        return await m.answer("Введи положительную сумму.")
    fsm = await state.get_data()
    user = await get_user(m.from_user.id)
    async with db_connect() as db:
        cur = await db.execute("SELECT id FROM budgets WHERE user_id=? AND category_id=?",
                               (m.from_user.id, fsm["category_id"]))
        row = await cur.fetchone()
        if row:
            await db.write_price("UPDATE budgets SET {price}=?,currency=? WHERE id=?", (amount, user["currency"], row[0]), pos=0, field="amount")
        else:
            await db.write_price("INSERT INTO budgets(user_id,category_id,{price},currency) VALUES(?,?,?,?)",
                             (m.from_user.id, fsm["category_id"], amount, user["currency"]), pos=2)
        await db.commit()
    await state.clear()
    await receipt(m, f"🎯 Бюджет установлен: {fmt(amount,user['currency'])} в месяц.")


async def recur_text(m: Message, state: FSMContext):
    fsm = await state.get_data()
    if fsm.get("salary"):
        parts = m.text.split()
        try:
            day = int(parts[0])
            if len(parts) != 2:
                raise ValueError
            amount = operation_amount(parts[1])
            if not 1 <= day <= 31 or amount is None or amount <= 0:
                raise ValueError
        except (ValueError, IndexError):
            return await m.answer("Пример: «25 2500» — день и сумма.")
        async with db_connect() as db:
            await db.write_price("UPDATE users SET salary_day=?,{price}=? WHERE user_id=?",
                             (day, amount, m.from_user.id), pos=1, field="salary_amount")
            await db.commit()
        await state.clear()
        return await receipt(m, f"💼 Зарплата: {day} числа, {fmt(amount, (await get_user(m.from_user.id))['currency'])}. Напомню в этот день.")
    amount = operation_amount(m.text)
    if amount is None or amount <= 0:
        return await m.answer("Пример: «интернет 30»")
    desc = heuristic_description(m.text, amount, "expense")
    user = await get_user(m.from_user.id)
    await state.update_data(amount=amount, description=desc, currency=user["currency"])
    await state.set_state(RecurState.period)
    kb = InlineKeyboardBuilder()
    for period, label in RECUR_PERIODS.items():
        kb.button(text=label, callback_data=f"recurperiod_{period}")
    kb.adjust(2)
    await m.answer("Как часто повторять?", reply_markup=kb.as_markup())


# ---------------- Голос ----------------

async def voice_handler(m: Message, state: FSMContext):
    current = await state.get_state()
    if current not in (None, IncomeState.text.state, ExpenseState.text.state):
        return await m.answer("Сначала заверши текущее действие или нажми /cancel. Голосовое не записано.")
    typ = "income" if current == IncomeState.text.state else "expense"
    wait = await m.answer("🎙 Распознаю голос…")
    started = time.monotonic()
    text, error = await transcribe_voice(m.bot, m.voice.file_id)
    log.info("Speech result=%s elapsed_ms=%d", "ok" if text else "empty_or_error",
             (time.monotonic()-started)*1000)
    try:
        await wait.delete()
    except Exception as exc:
        log.info("Voice status cleanup: %s", type(exc).__name__)
    if error:
        return await m.answer(error)
    text = " ".join(text.split()).rstrip(".!?")
    if len(text) > 250 or re.search(r"\b(?:минус|тысяч\w*|миллион\w*|миллиард\w*)\b", text, re.I):
        return await m.answer("Ничего не записано. Введи одну положительную сумму цифрами, например «зарплата 2500».")
    if re.search(r"[$€₴₽]|\b(?:USD|EUR|RUB|BYN|UAH|PLN|доллар\w*|евро|злот\w*|грив\w*|российск\w*|белорусск\w*)\b", text, re.I):
        return await m.answer("В записи указана валюта. Ничего не записано. Выбери валюту в /app или введи сумму в основной валюте без её названия.")
    if re.search(r"(?<![а-яё])(?:руб(?:ль|ля|лей)?|коп(?:ейка|ейки|еек)?)(?![а-яё])|\d\s*[рк](?![а-яё])", text, re.I):
        user = await get_user(m.from_user.id)
        if user and user["currency"] not in ("BYN", "RUB"):
            return await m.answer("Основная валюта не в рублях. Ничего не записано. Выбери валюту в /app.")
    operation_text = normalize_voice_amount(text)
    amount = operation_amount(operation_text)
    options = price_choices(text)
    # A model number and a price can sound like rubles and kopecks.
    split_price = re.fullmatch(r"(.+?)\s+(\d{1,12})\s+(\d{2})", text)
    if amount and split_price:
        options.insert(0, [split_price[1], amount])
    if amount and re.search(r"\d\s*к\.?$", text, re.I) and not re.search(r"\d\s*р\.?\s*\d", text, re.I):
        options = [[heuristic_description(operation_text, amount, typ), amount]]
    if amount and not options:
        description = heuristic_description(operation_text, amount, typ)
        words = re.findall(r"[а-яё]+", description.lower())
        if any(w in _SPOKEN or w in _TENS or w in _HUNDREDS for w in words):
            options = [[description, amount]]
    if options:
        return await ask_price(m, typ, state, options, transcript=text)
    await m.answer(f"🎙 Распознано: «{html.escape(text)}»")
    if not amount:
        return await m.answer("Не удалось однозначно определить сумму. Ничего не записано. Пример «кофе 4,50».")
    await state.clear()
    if typ == "income":
        await process_operation(m, operation_text, typ, state)
    else:
        await process_expense_input(m, operation_text, state)


async def text_handler(m: Message, state: FSMContext, raw_state: str | None):
    if m.text.startswith("/"):
        return
    if raw_state == BatchState.review.state:
        return await m.answer("Сначала сохрани список или отмени его через /cancel.")
    if raw_state == PriceState.choosing.state:
        typ = (await state.get_data())["typ"]
        await state.clear()
        return await process_operation(m, m.text, typ, state)
    await process_expense_input(m, m.text, state)


async def delete_command(m: Message):
    parts = m.text.split()
    if len(parts) != 2 or not parts[1].isdigit():
        return await m.answer("Укажи ID.")
    table, field = ("/delbudget", "budgets") if m.text.startswith("/delbudget") else ("/delrecur", "recurring")
    async with db_connect() as db:
        await db.execute(f"DELETE FROM {field} WHERE id=? AND user_id=?", (int(parts[1]), m.from_user.id))
        await db.commit()
    await m.answer("Удалено.")


# ---------------- Фоновые задачи ----------------

async def scheduler(bot):
    last_minute = None
    while True:
        try:
            current = local_now()
            minute = current.strftime("%Y-%m-%d %H:%M")
            if minute != last_minute:
                last_minute = minute
                await process_recurring(bot)
                await process_reminders(bot, current)
        except Exception:
            log.exception("scheduler")
        await asyncio.sleep(20)


def next_recurring_date(value, period, anchor=None):
    d = datetime.strptime(value, "%Y-%m-%d")
    if period == "day":
        d += timedelta(days=1)
    elif period == "week":
        d += timedelta(days=7)
    elif period == "month":
        month = d.month + 1
        year = d.year + (month - 1) // 12
        month = (month - 1) % 12 + 1
        d = d.replace(year=year, month=month, day=min(anchor or d.day, monthrange(year, month)[1]))
    elif period == "year":
        year = d.year + 1
        d = d.replace(year=year, day=min(anchor or d.day, monthrange(year, d.month)[1]))
    else:
        raise ValueError(f"Неизвестный период: {period}")
    return d.strftime("%Y-%m-%d")


async def review_recurring(c, uid):
    _, rid, choice, tag = c.data.split("_")
    rid = int(rid)
    async with db_connect() as db:
        await db.execute("BEGIN")
        try:
            sql = """SELECT amount_minor,currency,category_id,description FROM recurring
                     WHERE id=? AND user_id=? AND active=1"""
            row = await (await db.execute(sql + (" FOR UPDATE" if USE_POSTGRES else ""), (rid, uid))).fetchone()
            dates = [r[0] for r in await (await db.execute("""SELECT due FROM recurring_runs
                WHERE rule_id=? AND status='pending' ORDER BY due LIMIT 20""", (rid,))).fetchall()]
            if not row or not dates:
                await db.rollback()
                return await c.message.answer("Неподтверждённых дат нет.")
            cents, currency, cid, desc = row
            key = hmac.new(TOKEN.encode(), json.dumps([uid, rid, list(row), dates]).encode(),
                           "sha256").hexdigest()[:16]
            apply = choice in ("save", "skip") and tag == key
            if apply:
                for date in dates:
                    result = await db.execute("""UPDATE recurring_runs SET status=?
                        WHERE rule_id=? AND due=? AND status='pending'""",
                        ("posted" if choice == "save" else "skipped", rid, date))
                    if result.rowcount != 1:
                        raise RuntimeError("Concurrent recurring review")
                    if choice == "save":
                        await db.write_price("""INSERT INTO transactions
                            (user_id,{price},currency,category_id,description,type,created_at)
                            VALUES(?,?,?,?,?,'expense',?)""", (uid, cents/100, currency, cid, desc, date+" 12:00:00"))
            await db.commit()
        except Exception:
            await db.rollback()
            raise
    label = f"{html.escape(desc)} · {len(dates)} шт. · {fmt(cents*len(dates)/100, currency)}"
    kb = InlineKeyboardBuilder()
    if apply:
        verb = "Добавлено" if choice == "save" else "Пропущено"
        kb.button(text="К расписанию", callback_data="page_recur_0")
        return await receipt(c.message, f"{verb} · {label}", edit=True, reply_markup=kb.as_markup())
    kb.button(text="Добавить за эти даты", callback_data=f"miss_{rid}_save_{key}")
    kb.button(text="Пропустить эти даты", callback_data=f"miss_{rid}_skip_{key}")
    kb.adjust(1)
    await receipt(c.message, f"Пропущенные расходы · {label}\n{', '.join(dates)}\n"
                  "Показано до 20 дат. Остальные доступны в расписании.",
                  reply_markup=kb.as_markup(), edit=choice != "view")


async def process_recurring(bot):
    day = today()
    async with db_connect() as db:
        rows = await (await db.execute("""SELECT id,user_id,amount_minor,currency,category_id,
            description,period,next_date FROM recurring WHERE active=1 AND next_date<=? ORDER BY id""",
            (day,))).fetchall()
    for rid, uid, cents, currency, cid, desc, period, first in rows:
        async with db_connect() as db:
            await db.execute("BEGIN")
            try:
                # The conditional update claims this schedule even with overlapping deployments.
                cur = await db.execute("""UPDATE recurring SET next_date=next_date
                    WHERE id=? AND next_date=? AND active=1""", (rid, first))
                if cur.rowcount != 1:
                    await db.rollback()
                    continue
                await db.execute("""INSERT INTO recurring_anchors(rule_id,day_no) VALUES(?,?)
                    ON CONFLICT(rule_id) DO NOTHING""", (rid, int(first[-2:])))
                anchor = (await (await db.execute("SELECT day_no FROM recurring_anchors WHERE rule_id=?",
                                                (rid,))).fetchone())[0]
                due, missed, posted = first, 0, False
                while due <= day:
                    stamp = await db.execute("""INSERT INTO recurring_runs(rule_id,due,status)
                        VALUES(?,?,?) ON CONFLICT(rule_id,due) DO NOTHING""",
                        (rid, due, "posted" if due == day else "pending"))
                    if stamp.rowcount == 1:
                        if due == day:
                            await db.write_price("""INSERT INTO transactions
                                (user_id,{price},currency,category_id,description,type,created_at)
                                VALUES(?,?,?,?,?,'expense',?)""", (uid, cents/100, currency, cid, desc, now()))
                            posted = True
                        else:
                            missed += 1
                    due = next_recurring_date(due, period, anchor)
                await db.execute("UPDATE recurring SET next_date=? WHERE id=?", (due, rid))
                await db.commit()
            except Exception:
                await db.rollback()
                log.exception("Регулярный расход #%s", rid)
                continue
        if not posted and not missed:
            continue
        note = f"🔁 {html.escape(desc)} · {fmt(cents/100,currency)}"
        if posted:
            note += "\nСегодняшний расход добавлен."
        kb = InlineKeyboardBuilder()
        if missed:
            note += f"\nПропущено дат: {missed}. За них пока ничего не записано."
            kb.button(text="Проверить даты", callback_data=f"miss_{rid}_view_0")
        try:
            await bot.send_message(uid, note, reply_markup=kb.as_markup() if missed else None)
        except Exception as exc:
            log.warning("Recurring notification %s: %s", rid, type(exc).__name__)


async def process_reminders(bot, current):
    if current.hour == 9 and current.minute < 2:
        async with db_connect() as db:
            cur = await db.execute("SELECT user_id,salary_amount,currency FROM users WHERE salary_day=?", (current.day,))
            rows = await cur.fetchall()
        for uid, amount, cur_name in rows:
            try:
                await bot.send_message(uid, f"💼 Сегодня день зарплаты! Ожидается {fmt(amount or 0,cur_name)}. Не забудь внести доход.")
            except Exception:
                pass
    if current.strftime("%H:%M") == "21:00" and current.minute < 2:
        async with db_connect() as db:
            cur = await db.execute("SELECT user_id,digest,last_digest FROM users WHERE digest IN ('daily','weekly')")
            rows = await cur.fetchall()
        for uid, mode, last in rows:
            should = mode == "daily" or current.weekday() == 0
            if not should or last == today():
                continue
            try:
                text = await stats_text(uid, today() if mode == "daily" else week_start(current),
                                        "Дневной дайджест" if mode == "daily" else "Недельный дайджест")
                await bot.send_message(uid, text)
                async with db_connect() as db:
                    await db.execute("UPDATE users SET last_digest=? WHERE user_id=?", (today(), uid))
                    await db.commit()
            except Exception:
                log.exception("digest")


BACKUP_SCHEDULE_SCHEMA = """
CREATE TABLE IF NOT EXISTS backup_schedule(
    singleton BOOLEAN PRIMARY KEY DEFAULT TRUE CHECK (singleton),
    due_at TIMESTAMPTZ NOT NULL DEFAULT (now() + interval '24 hours'),
    last_success TIMESTAMPTZ,
    attempt TEXT
);
INSERT INTO backup_schedule(singleton) VALUES(TRUE) ON CONFLICT DO NOTHING;
"""


async def backup_if_due(bot, pool):
    if not BACKUP_CHAT_ID:
        return
    # Reserve one run across workers. An interrupted attempt expires after ten minutes.
    token = secrets.token_hex(16)
    claimed = await pool.fetchval("""UPDATE backup_schedule
        SET due_at=now()+interval '10 minutes', attempt=$1
        WHERE singleton AND due_at<=now() RETURNING singleton""", token)
    if not claimed:
        return
    try:
        sent = bool(await asyncio.wait_for(send_backup(bot), timeout=300))
    except asyncio.TimeoutError:
        sent = False
    await pool.execute("""UPDATE backup_schedule SET attempt=NULL,
        last_success=CASE WHEN $2::boolean THEN now() ELSE last_success END,
        due_at=now()+CASE WHEN $2 THEN interval '24 hours' ELSE interval '15 minutes' END
        WHERE singleton AND attempt=$1""", token, sent)
    log.info("Scheduled backup result=%s", "sent" if sent else "retry")
    return sent


async def backup_loop(bot):
    if not BACKUP_CHAT_ID:
        return
    if not USE_POSTGRES:
        while True:
            await asyncio.sleep(24 * 3600)
            await send_backup(bot)
    initialized = False
    while True:
        try:
            pool = await get_pg_pool()
            if not initialized:
                await pool.execute(BACKUP_SCHEDULE_SCHEMA)
                initialized = True
            await backup_if_due(bot, pool)
        except Exception as exc:
            log.error("Backup scheduler failed: %s", type(exc).__name__)
        await asyncio.sleep(60)


def backup_columns():
    fields = {table: columns + tuple(f + "_minor" for f in money.FIELDS.get(table, ()))
              for table, columns in TABLE_COLUMNS.items()}
    fields.update(expense_batches=("txid", "batch"), recurring_runs=("rule_id", "due", "status"),
                  recurring_anchors=("rule_id", "day_no"))
    return fields


def snapshot_checksum(tables):
    payload = json.dumps(tables, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


async def build_postgres_backup():
    """Consistent business snapshot. Never export Telegram payloads or dialog drafts."""
    result = {"version": 2, "database": "postgresql", "exported_at": now(), "tables": {}}
    fields = backup_columns()
    pool = await get_pg_pool()
    async with pool.acquire() as db, db.transaction(isolation="repeatable_read", readonly=True):
        for table, columns in fields.items():
            rows = await db.fetch(f"SELECT {','.join(columns)} FROM {table}")
            result["tables"][table] = [dict(row) for row in rows]
    result["tables_sha256"] = snapshot_checksum(result["tables"])
    return json.dumps(result, ensure_ascii=False, indent=2).encode("utf-8")


async def send_backup(bot):
    if not BACKUP_CHAT_ID:
        return
    try:
        if USE_POSTGRES:
            content = await build_postgres_backup()
            filename = f"expenses_backup_{today()}.json"
        else:
            if not os.path.exists(DB_PATH):
                return
            async with db_connect() as db:
                await db.commit()
            with open(DB_PATH, "rb") as f:
                content = f.read()
            filename = f"expenses_backup_{today()}.db"
        await bot.send_document(int(BACKUP_CHAT_ID), BufferedInputFile(content, filename=filename),
                                caption=f"Резервная копия {now()}")
    except Exception as exc:
        log.error("Backup failed: %s", type(exc).__name__)
        return False
    return True


# ---------------- Webhook ----------------

async def health(request):
    revision = os.getenv("RENDER_GIT_COMMIT", "")
    headers = {"Cache-Control": "no-store"}
    if re.fullmatch(r"[a-f0-9]{40}", revision):
        headers["X-Revision"] = revision[:12]
    intake = request.app.get("ingress") if request is not None else None
    if intake:
        headers["X-Chat-Ready"] = "1" if intake.ready.is_set() else "0"
    return web.Response(text="OK", headers=headers)


async def telegram_webhook(request):
    supplied = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
    if not hmac.compare_digest(supplied.encode(), WEBHOOK_SECRET.encode()):
        return web.Response(status=403)
    if "ingress" in request.app:
        try:
            data = await request.json()
            peer = await request.app["ingress"].accept(data, now())
            stamp = (data.get("message") or {}).get("date")
            if type(stamp) is int:
                log.info("Telegram input job=%s age_s=%d startup=%s", data["update_id"],
                         max(0, int(time.time()) - stamp), bool(peer))
            headers = {"X-Inbox-Accepted": "1"}
            if peer:
                return web.json_response({"method": "sendChatAction", "chat_id": peer, "action": "typing"},
                                         headers=headers)
        except (json.JSONDecodeError, UnicodeDecodeError, ingress.InvalidEnvelope):
            return web.Response(status=400)
        return web.Response(text="OK", headers=headers)
    bot = request.app["bot"]
    dp = request.app["dp"]
    data = await request.json()
    update = Update.model_validate(data, context={"bot": bot})
    # Claim before dispatch, including simultaneous retries on different workers.
    async with db_connect() as db:
        cur = await db.execute("""INSERT INTO telegram_updates(update_id, received_at)
            VALUES(?, ?) ON CONFLICT(update_id) DO NOTHING RETURNING update_id""",
            (update.update_id, now()))
        claimed = await cur.fetchone()
        await db.commit()
    if claimed is None:
        log.info("Duplicate Telegram update %s skipped", update.update_id)
        return web.Response(text="OK")
    await dp.feed_update(bot, update)
    async with db_connect() as db:
        await db.execute("UPDATE telegram_updates SET processed_at=? WHERE update_id=?",
                         (now(), update.update_id))
        await db.commit()
    return web.Response(text="OK")


def build_router():
    router = Router()
    router.message.outer_middleware(MenuMiddleware())
    router.message.register(cmd_start, CommandStart())
    router.message.register(cmd_menu, Command("menu"))
    router.message.register(cmd_keyboard, Command("keyboard"))
    router.message.register(cmd_app, Command("app"))
    router.message.register(cmd_help, Command("help"))
    router.message.register(cmd_balance, F.text == "💳 Баланс")
    router.message.register(cmd_savings, F.text == "🏦 Накопления")
    router.message.register(cmd_savings_add, F.text == "➕ Пополнить")
    router.message.register(cmd_savings_take, F.text == "➖ Снять")
    router.message.register(savings_goals_list, F.text == "🎯 Цели")
    router.message.register(savings_history, F.text == "📋 История")
    router.message.register(savings_charts, F.text == "📈 Диаграммы")
    router.message.register(savings_excel, F.text == "📥 Excel накоплений")
    router.message.register(cmd_stats, F.text == "📊 Статистика")
    router.message.register(cmd_income, F.text == "💰 Доход")
    router.message.register(cmd_expense, F.text == "💸 Расход")
    router.message.register(cmd_budgets, F.text == "🎯 Бюджеты")
    router.message.register(cmd_recurring, F.text == "🔁 Регулярные")
    router.message.register(cmd_export, F.text == "📥 Excel")
    router.message.register(cmd_reminders, F.text == "🔔 Напоминания")
    router.message.register(cmd_settings, F.text == "⚙️ Настройки")
    router.message.register(cmd_menu, F.text == "⚙️ Меню")
    router.message.register(recent_view_message, F.text == "📋 Операции")
    router.message.register(cmd_start, F.text == "⬅️ Главное меню")
    # Старые команды оставлены как скрытые alias для обратной совместимости.
    router.message.register(cmd_export, Command("export"))
    router.message.register(cmd_find, Command("find"))
    router.message.register(cmd_cancel, Command("cancel"))
    router.message.register(cmd_savings_cancel, Command("scancel"))
    router.message.register(cmd_categories, Command("categories"))
    router.message.register(cmd_backup, Command("backup"))
    router.message.register(delete_command, Command("delbudget", "delrecur"))
    router.message.register(onboard_balance, OnboardState.balance, F.text)
    router.message.register(income_text, IncomeState.text, F.text)
    router.message.register(expense_text, ExpenseState.text, F.text)
    router.message.register(custom_cat_text, CustomCatState.text, F.text)
    router.message.register(search_text, SearchState.query, F.text)
    router.message.register(edit_text, EditState.text, F.text)
    router.message.register(budget_amount, BudgetState.amount, F.text)
    router.message.register(recur_text, RecurState.text, F.text)
    router.message.register(savings_goal_text, SavingsState.new_goal, F.text)
    router.message.register(savings_amount, SavingsState.amount, F.text)
    router.message.register(voice_handler, F.voice)
    router.message.register(text_handler, F.text)
    router.callback_query.register(page_handler, F.data.startswith("page_"))
    router.callback_query.register(savings_goal_chosen, F.data.regexp(r"^sgoal_(add|take)_\d+$"))
    router.callback_query.register(savings_new_goal, F.data.startswith("snewgoal_"))
    router.callback_query.register(callback_handler)
    return router


async def recent_view_message(m: Message):
    text, kb = await recent_view(m.from_user.id, 0)
    await m.answer(text, reply_markup=kb)


async def register_commands(bot):
    commands = [
        BotCommand(command="menu", description="Все кнопки в чате"),
        BotCommand(command="keyboard", description="Вернуть клавиатуру"),
        BotCommand(command="start", description="Начать"),
        BotCommand(command="app", description="Открыть Money Wealth"),
        BotCommand(command="help", description="Как пользоваться"),
        BotCommand(command="cancel", description="Отменить текущий ввод"),
    ]
    try:
        await bot.set_my_commands(commands)
    except Exception as exc:
        log.warning("Command registration failed: %s", type(exc).__name__)


async def build_http_app(*, intake=None, bot=None, dp=None):
    global MINI_READY
    app = web.Application()
    if intake is not None:
        app["ingress"] = intake
        if os.getenv("MINI_APP_ENABLED", "1").lower() not in ("0", "false", "off"):
            try:
                await asyncio.wait_for(miniapp.install(app, sys.modules[__name__]), timeout=20)
                MINI_READY = True
            except Exception as exc:
                log.error("Mini App unavailable: %s", type(exc).__name__)
    else:
        app["bot"] = bot
        app["dp"] = dp
    app.router.add_get("/", health)
    app.router.add_get("/health", health)
    app.router.add_post("/webhook", telegram_webhook)
    return app


async def start_http(started, **kwargs):
    app = await build_http_app(**kwargs)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", PORT)
    await site.start()
    log.info("Webhook server started on port %s main_ms=%d", PORT, (time.monotonic() - started) * 1000)
    return runner


async def configure_webhook(bot):
    relay = os.getenv("TELEGRAM_RELAY_URL", "").strip()
    url = WEBHOOK_URL.rstrip("/") + "/webhook"
    if relay and USE_POSTGRES and re.fullmatch(
            r"https://(?:[a-z0-9-]+[.][a-z0-9-]+[.]workers[.]dev/webhook|"
            r"[a-z0-9]+[.]supabase[.]co/functions/v1/money-wealth-wake)", relay):
        url = relay
    log.info("Telegram route=%s", "relay" if url == relay else "direct")
    if USE_POSTGRES and not relay:
        log.info("Relay verifier SHA256=%s", hashlib.sha256(WEBHOOK_SECRET.encode()).hexdigest())
    delay = 2
    while True:
        try:
            await bot.set_webhook(url, drop_pending_updates=False, secret_token=WEBHOOK_SECRET,
                                  allowed_updates=["message", "callback_query"], request_timeout=10,
                                  max_connections=1 if url == relay else 40)
            info = await bot.get_webhook_info(request_timeout=10)
            if info.url != url:
                raise RuntimeError("Unexpected webhook URL")
            error = (info.last_error_message or "").lower()
            reason = next((key for key in ("timeout", "timed out", "503", "502", "403", "ssl", "refused")
                           if key in error), "other" if error else "none")
            log.info("Telegram webhook verified pending=%d last_error_date=%s reason=%s",
                     info.pending_update_count, info.last_error_date, reason)
            return
        except Exception as exc:
            wait = max(delay, getattr(exc, "retry_after", 0))
            log.warning("Webhook registration failed: %s retry_in=%s", type(exc).__name__, wait)
            await asyncio.sleep(wait)
            delay = min(60, delay * 2)


async def main():
    if not TOKEN:
        raise RuntimeError("Не задан BOT_TOKEN")
    if REQUIRE_POSTGRES and not USE_POSTGRES:
        raise RuntimeError("На сервере обязателен DATABASE_URL: временный SQLite отключён для защиты данных.")
    started = time.monotonic()
    await init_db()
    log.info("Startup database_ms=%d", (time.monotonic() - started) * 1000)
    intake = runner = None
    tasks = []
    if WEBHOOK_URL and USE_POSTGRES:
        pool = await get_pg_pool()
        await pool.execute(ingress.SCHEMA)
        intake = ingress.Ingress(pool, int(TOKEN.split(":", 1)[0]))
        runner = await start_http(started, intake=intake)
        log.info("PostgreSQL webhook inbox ready")
    try:
        if intake:
            tasks.append(asyncio.create_task(early_chat.run(intake, sys.modules[__name__])))
            await asyncio.to_thread(load_chat)
        else:
            load_chat()
        bot = Bot(TOKEN, default=DefaultBotProperties(parse_mode="HTML"))
        dp = Dispatcher(storage=delivery.DialogStorage() if intake else MemoryStorage())
        dp.include_router(build_router())
        tasks.extend([asyncio.create_task(scheduler(bot)), asyncio.create_task(backup_loop(bot))])
        if not WEBHOOK_URL:
            await register_commands(bot)
            await bot.delete_webhook(drop_pending_updates=False)
            return await dp.start_polling(bot)

        if intake:
            inbox = delivery.Inbox(pool, bot, dp, intake)
            tasks.extend(asyncio.create_task(inbox.run()) for _ in range(2))
            intake.ready.set()
            log.info("Chat workers ready main_ms=%d", (time.monotonic() - started) * 1000)
        else:
            runner = await start_http(started, bot=bot, dp=dp)
        tasks.append(asyncio.create_task(configure_webhook(bot)))
        await register_commands(bot)
        if intake and WEBHOOK_URL.startswith("https://"):
            try:
                from aiogram.types import MenuButtonCommands
                await bot.set_chat_menu_button(menu_button=MenuButtonCommands())
                log.info("Chat commands enabled, Mini App ready=%s", MINI_READY)
            except Exception as exc:
                log.warning("Chat commands unavailable: %s", type(exc).__name__)
        await asyncio.Event().wait()
    finally:
        if runner:
            await runner.cleanup()
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


if __name__ == "__main__":
    asyncio.run(main())
else:
    load_chat()

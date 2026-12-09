import os
import re
import io
import ssl
import csv
import json
import asyncio
import logging
import aiosqlite
import asyncpg
import aiohttp
import certifi
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from datetime import datetime, timedelta
from collections import defaultdict

from aiohttp import web
from aiogram import Bot, Dispatcher, F, BaseMiddleware
from aiogram.client.default import DefaultBotProperties
from aiogram.filters import Command, CommandStart
from aiogram.types import (Message, ReplyKeyboardMarkup, KeyboardButton,
                           InlineKeyboardButton, BufferedInputFile, CallbackQuery,
                           FSInputFile, Update)
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.memory import MemoryStorage

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("expense_bot")

TOKEN = os.getenv("BOT_TOKEN", "")
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")
YANDEX_API_KEY = os.getenv("YANDEX_API_KEY", "")
YANDEX_FOLDER_ID = os.getenv("YANDEX_FOLDER_ID", "")
YANDEX_MODEL = os.getenv("YANDEX_MODEL", "aliceai-llm-flash")
GROQ_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-20b")
GROQ_TRANSCRIPTION_MODEL = os.getenv("GROQ_TRANSCRIPTION_MODEL", "whisper-large-v3")
DB_PATH = os.getenv("DATABASE_PATH", "expenses.db")
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
USE_POSTGRES = bool(DATABASE_URL)
BACKUP_CHAT_ID = os.getenv("BACKUP_CHAT_ID", "")
WEBHOOK_URL = os.getenv("WEBHOOK_URL", "")
PORT = int(os.getenv("PORT", 10000))
SSL_CTX = ssl.create_default_context(cafile=certifi.where())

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

MAIN_KB = ReplyKeyboardMarkup(keyboard=[
    [KeyboardButton(text="💸 Расход"), KeyboardButton(text="💰 Доход")],
    [KeyboardButton(text="💳 Баланс"), KeyboardButton(text="📊 Статистика")],
    [KeyboardButton(text="🏦 Накопления"), KeyboardButton(text="🎯 Бюджеты")],
    [KeyboardButton(text="🔁 Регулярные"), KeyboardButton(text="📥 Excel")],
    [KeyboardButton(text="🔔 Напоминания"), KeyboardButton(text="⚙️ Настройки")],
], resize_keyboard=True)

SAVINGS_KB = ReplyKeyboardMarkup(keyboard=[
    [KeyboardButton(text="➕ Пополнить"), KeyboardButton(text="➖ Снять")],
    [KeyboardButton(text="🎯 Цели"), KeyboardButton(text="📈 Диаграммы")],
    [KeyboardButton(text="📋 История"), KeyboardButton(text="📥 Excel накоплений")],
    [KeyboardButton(text="⬅️ Главное меню")],
], resize_keyboard=True)


def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def today():
    return datetime.now().strftime("%Y-%m-%d")


def month_start(offset=0):
    d = datetime.now().replace(day=1)
    y, m = d.year, d.month + offset
    while m < 1:
        m += 12
        y -= 1
    while m > 12:
        m -= 12
        y += 1
    return f"{y:04d}-{m:02d}-01"


def prev_month_same_day():
    d = datetime.now()
    first = d.replace(day=1)
    prev_last = first - timedelta(days=1)
    return prev_last.replace(day=min(d.day, prev_last.day)).strftime("%Y-%m-%d")


def fmt(amount, currency=None):
    s = f"{amount:,.2f}".replace(",", " ").replace(".", ",")
    return f"{s} {SYMBOLS.get(currency, currency)}" if currency else s


def parse_amount(text):
    m = re.search(r"\d+(?:[.,]\d{1,2})?", text.replace(" ", ""))
    return float(m.group().replace(",", ".")) if m else None


def strip_amount(text):
    return re.sub(r"\d+(?:[.,]\d{1,2})?", "", text.replace(" ", ""), count=1).strip(" +-—₽$€")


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


class CatState(StatesGroup):
    choosing = State()
    custom = State()


class CustomCatState(StatesGroup):
    text = State()


class OnboardState(StatesGroup):
    balance = State()


class IncomeState(StatesGroup):
    text = State()


class ExpenseState(StatesGroup):
    text = State()


class EditState(StatesGroup):
    text = State()


class BudgetState(StatesGroup):
    amount = State()


class RecurState(StatesGroup):
    text = State()
    period = State()


class SavingsState(StatesGroup):
    mode = State()
    goal_id = State()
    amount = State()
    new_goal = State()


class MenuMiddleware(BaseMiddleware):
    async def __call__(self, handler, event, data):
        if isinstance(event, Message) and event.text:
            menu = {"💸 Расход", "💰 Доход", "💳 Баланс", "📊 Статистика",
                    "🏦 Накопления", "🎯 Бюджеты", "🔁 Регулярные", "📥 Excel",
                    "🔔 Напоминания", "⚙️ Настройки", "⬅️ Главное меню",
                    "➕ Пополнить", "➖ Снять", "🎯 Цели", "📈 Диаграммы",
                    "📋 История", "📥 Excel накоплений", "❌ Отмена"}
            if event.text in menu:
                await data["state"].clear()
        return await handler(event, data)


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
    def __init__(self, rows=None, lastrowid=None):
        self._rows = rows or []
        self.lastrowid = lastrowid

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

    async def __aenter__(self):
        if USE_POSTGRES:
            self._pool = await get_pg_pool()
            self._conn = await self._pool.acquire()
        else:
            self._conn = await aiosqlite.connect(DB_PATH)
            self._conn.row_factory = aiosqlite.Row
        return self

    async def __aexit__(self, exc_type, exc, tb):
        try:
            if USE_POSTGRES:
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
        await self._conn.execute(prepared, *params)
        return DBCursor()

    async def executescript(self, script):
        if not USE_POSTGRES:
            await self._conn.executescript(script)
            return
        for statement in script.split(";"):
            if statement.strip():
                await self._conn.execute(statement)

    async def commit(self):
        if not USE_POSTGRES:
            await self._conn.commit()
        elif self._conn.is_in_transaction():
            await self._conn.execute("COMMIT")

    async def rollback(self):
        if not USE_POSTGRES:
            await self._conn.rollback()
        elif self._conn.is_in_transaction():
            await self._conn.execute("ROLLBACK")


def db_connect():
    return Database()


async def init_db():
    if USE_POSTGRES:
        await init_postgres()
        await import_sqlite_if_empty()
        log.info("PostgreSQL подключён: постоянное хранилище активно")
        return
    async with db_connect() as db:
        await db.executescript("""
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
        await db.commit()


async def init_postgres():
    async with db_connect() as db:
        await db.executescript("""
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
        """)
        for col, definition in [("initial_balance", "DOUBLE PRECISION DEFAULT 0"),
                                ("initial_currency", "TEXT DEFAULT 'BYN'"),
                                ("salary_day", "INTEGER"),
                                ("salary_amount", "DOUBLE PRECISION"),
                                ("digest", "TEXT DEFAULT 'off'"),
                                ("digest_time", "TEXT DEFAULT '21:00'"),
                                ("last_digest", "TEXT")]:
            await db.execute(f"ALTER TABLE users ADD COLUMN IF NOT EXISTS {col} {definition}")
        await db.execute("ALTER TABLE savings_transactions ADD COLUMN IF NOT EXISTS goal_id INTEGER")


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
        cur = await db.execute("""INSERT INTO transactions
            (user_id,amount,currency,category_id,description,type,created_at)
            VALUES(?,?,?,?,?,?,?)""", (uid, amount, currency, category_id, description, typ, now()))
        txid = cur.lastrowid
        await db.commit()
    return txid


async def tx_full(uid, txid):
    async with db_connect() as db:
        cur = await db.execute("""SELECT t.id,t.amount,t.currency,t.description,t.type,
            COALESCE(c.name,'Без категории'),t.created_at
            FROM transactions t LEFT JOIN categories c ON c.id=t.category_id
            WHERE t.id=? AND t.user_id=?""", (txid, uid))
        return await cur.fetchone()


async def balance_totals(uid):
    async with db_connect() as db:
        cur = await db.execute("""SELECT type,currency,SUM(amount) FROM transactions
                                  WHERE user_id=? GROUP BY type,currency""", (uid,))
        return await cur.fetchall()


async def get_rates(base):
    base = base.upper()
    cached = FX_CACHE.get(base)
    if cached and cached[0] > datetime.now():
        return cached[1]
    url = f"https://open.er-api.com/v6/latest/{base}"
    async with aiohttp.ClientSession() as session:
        async with session.get(url, ssl=SSL_CTX, timeout=aiohttp.ClientTimeout(total=20)) as resp:
            data = await resp.json()
    if data.get("result") != "success":
        raise RuntimeError("Не удалось получить курсы валют")
    rates = data["rates"]
    FX_CACHE[base] = (datetime.now() + timedelta(hours=6), rates)
    return rates


async def convert(amount, source, target):
    if source == target:
        return amount
    rates = await get_rates(target)
    if source not in rates:
        raise ValueError(f"Нет курса {source}")
    return amount / rates[source]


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
        cur = await db.execute("""SELECT kind,COALESCE(SUM(amount),0) FROM savings_transactions
                                  WHERE user_id=? AND goal_id=? GROUP BY kind""", (uid, goal_id))
        rows = await cur.fetchall()
    d = defaultdict(float)
    for kind, amount in rows:
        d[kind] += amount
    return d["add"] - d["take"]


async def savings_totals(uid):
    async with db_connect() as db:
        cur = await db.execute("""SELECT currency,kind,SUM(amount) FROM savings_transactions
                                  WHERE user_id=? GROUP BY currency,kind""", (uid,))
        rows = await cur.fetchall()
    result = defaultdict(float)
    for currency, kind, amount in rows:
        result[currency] += amount if kind == "add" else -amount
    return {cur: amount for cur, amount in result.items() if abs(amount) > 0.005}


async def savings_by_goals(uid):
    async with db_connect() as db:
        cur = await db.execute("""SELECT g.id,g.name,g.emoji,g.currency,
            COALESCE(SUM(CASE WHEN s.kind='add' THEN s.amount ELSE -s.amount END),0)
            FROM savings_goals g LEFT JOIN savings_transactions s ON s.goal_id=g.id
            WHERE g.user_id=? GROUP BY g.id,g.name,g.emoji,g.currency ORDER BY g.id""", (uid,))
        goals = await cur.fetchall()
        cur = await db.execute("""SELECT currency,
            SUM(CASE WHEN kind='add' THEN amount ELSE -amount END)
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
            cur = await db.execute("""SELECT COALESCE(SUM(CASE WHEN kind='add' THEN amount ELSE -amount END),0)
                FROM savings_transactions WHERE user_id=? AND goal_id=?""", (uid, goal_id))
            old = (await cur.fetchone())[0]
            if kind == "take" and amount > old + 0.0001:
                await db.rollback()
                return None, f"Нельзя снять больше, чем есть: {fmt(old, goal[2])}."
            cur = await db.execute("""INSERT INTO savings_transactions
                (user_id,amount,currency,kind,note,created_at,goal_id) VALUES(?,?,?,?,?,?,?)""",
                (uid, amount, goal[2], kind, f"{goal[1]} {goal[0]}", now(), goal_id))
            txid = cur.lastrowid
            await db.commit()
            return (txid, goal[2], old + amount if kind == "add" else old - amount), None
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


def yandex_model_uri():
    return f"gpt://{YANDEX_FOLDER_ID}/{YANDEX_MODEL}/latest"


async def yandex_llm(prompt, system="Ты помощник финансового Telegram-бота."):
    if not YANDEX_API_KEY or not YANDEX_FOLDER_ID:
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
                timeout=aiohttp.ClientTimeout(total=35)) as resp:
                body = await resp.text()
                if resp.status != 200:
                    log.warning("Yandex LLM %s: %s", resp.status, body[:300])
                    return None
                data = json.loads(body)
                return data["choices"][0]["message"]["content"].strip()
    except Exception as e:
        log.warning("Yandex LLM недоступен: %s", e)
        return None


async def groq_llm(prompt, system="Ты помощник финансового Telegram-бота."):
    """Необязательный резерв, если настроен GROQ_API_KEY."""
    if not GROQ_API_KEY:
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
                timeout=aiohttp.ClientTimeout(total=35)) as resp:
                data = await resp.json()
                if resp.status != 200:
                    log.warning("Groq LLM %s: %s", resp.status, data)
                    return None
                return data["choices"][0]["message"]["content"].strip()
    except Exception as e:
        log.warning("Groq LLM недоступен: %s", e)
        return None


async def ai_llm(prompt, system="Ты помощник финансового Telegram-бота."):
    result = await yandex_llm(prompt, system)
    return result if result is not None else await groq_llm(prompt, system)


def clean_ai_category(text):
    return re.sub(r"[^a-zA-Zа-яА-ЯёЁ0-9 &\-]", "", text or "").strip()[:40]


async def ai_category(text, categories, typ):
    names = [c["name"] for c in categories]
    prompt = (f"Операция: {text}\nТип: {typ}\nСуществующие категории: {', '.join(names)}\n"
              "Выбери самую подходящую категорию. Если ни одна не подходит, придумай новую "
              "короткую понятную категорию. Ответь ТОЛЬКО названием, без пояснений.")
    answer = clean_ai_category(await ai_llm(prompt))
    if answer:
        exact = next((n for n in names if n.lower() == answer.lower()), None)
        return exact or answer
    return heuristic_category(text, names, typ)


def heuristic_category(text, names, typ):
    t = text.lower()
    if typ == "income":
        return "Зарплата" if any(w in t for w in ["зарплат", "зп", "аванс"]) else "Другой доход"
    rules = [
        ("Кафе и рестораны", ["кофе", "кафе", "ресторан", "пицц", "бургер", "суши", "обед", "завтрак", "ужин", "чай", "мак", "kfc"]),
        ("Продукты", ["продукт", "магазин", "евроопт", "гиппо", "соседи", "молок", "хлеб", "овощ", "фрукт", "мясо"]),
        ("Транспорт", ["такси", "яндекс", "uber", "бензин", "заправ", "автобус", "метро", "маршрут", "поезд", "билет"]),
        ("Здоровье", ["аптек", "лекарств", "врач", "стоматолог", "анализ", "больниц"]),
        ("Одежда", ["одежд", "обувь", "кроссов", "куртк", "джинс", "футболк"]),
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
    file = await bot.get_file(file_id)
    buffer = io.BytesIO()
    await bot.download_file(file.file_path, buffer)
    audio = buffer.getvalue()
    if len(audio) > 1_000_000:
        return None, "Голосовое слишком длинное. Запиши до 30 секунд и не больше 1 МБ."

    # Синхронный SpeechKit v3 принимает Telegram OGG/Opus напрямую.
    if YANDEX_API_KEY and YANDEX_FOLDER_ID:
        params = {"folderId": YANDEX_FOLDER_ID, "format": "oggopus", "lang": "ru-RU"}
        try:
            async with aiohttp.ClientSession() as session:
                async with session.post(YANDEX_STT_URL, params=params, data=audio,
                    headers={"Authorization": f"Api-Key {YANDEX_API_KEY}",
                             "Content-Type": "application/octet-stream"},
                    ssl=SSL_CTX, timeout=aiohttp.ClientTimeout(total=35)) as resp:
                    body = await resp.text()
                    if resp.status == 200:
                        result = json.loads(body).get("result", "")
                        if result:
                            return result, None
                        return None, "Речь не распознана. Попробуй записать чётче."
                    log.warning("Yandex STT %s: %s", resp.status, body[:300])
        except Exception as e:
            log.warning("Yandex STT ошибка: %s", e)

    if GROQ_API_KEY:
        form = aiohttp.FormData()
        form.add_field("file", audio, filename="voice.ogg", content_type="audio/ogg")
        form.add_field("model", GROQ_TRANSCRIPTION_MODEL)
        form.add_field("language", "ru")
        form.add_field("response_format", "text")
        try:
            async with aiohttp.ClientSession() as session:
                async with session.post("https://api.groq.com/openai/v1/audio/transcriptions",
                    data=form, ssl=SSL_CTX, headers={"Authorization": f"Bearer {GROQ_API_KEY}"},
                    timeout=aiohttp.ClientTimeout(total=60)) as resp:
                    body = await resp.text()
                    if resp.status == 200:
                        return body.strip(), None
                    log.warning("Groq STT %s: %s", resp.status, body[:300])
        except Exception as e:
            log.warning("Groq STT ошибка: %s", e)
    if not YANDEX_API_KEY or not YANDEX_FOLDER_ID:
        if not GROQ_API_KEY:
            return None, ("Голосовые пока выключены: добавь YANDEX_API_KEY и YANDEX_FOLDER_ID "
                          "в переменные Render. Как резерв можно указать GROQ_API_KEY.")
    return None, "Не удалось распознать голос. Попробуй ещё раз или введи текстом."


async def process_operation(m, text, typ):
    amount = parse_amount(text)
    if amount is None or amount <= 0:
        await m.answer("Не нашёл сумму. Пример: «кофе 5,50»" if typ == "expense"
                       else "Не нашёл сумму. Пример: «зарплата 2500»")
        return
    user = await get_user(m.from_user.id)
    currency = user["currency"]
    categories = await get_categories(m.from_user.id, typ)
    wait = await m.answer("🤖 Определяю категорию и описание…")
    category = await ai_category(text, categories, typ)
    description = await ai_description(text, typ)
    await wait.delete()
    cat = next((c for c in categories if c["name"].lower() == category.lower()), None)
    if cat:
        txid = await save_transaction(m.from_user.id, amount, currency, cat["id"], description, typ)
        await m.answer(f"✅ {'Доход' if typ == 'income' else 'Расход'}: {fmt(amount, currency)}\n"
                       f"📝 {description}\n{CAT_EMOJI.get(cat['name'], '📂')} Категория: {cat['name']}",
                       reply_markup=tx_actions(txid))
    else:
        kb = InlineKeyboardBuilder()
        for c in categories:
            kb.button(text=f"{CAT_EMOJI.get(c['name'], '📂')} {c['name']}", callback_data=f"cat_{typ}_{c['id']}")
        kb.button(text="➕ Создать новую категорию", callback_data=f"catnew_{typ}")
        kb.adjust(2)
        await m.answer(f"Сумма: {fmt(amount, currency)}\n📝 {description}\n"
                       f"Предложена новая категория: «{category}». Выбери категорию:",
                       reply_markup=kb.as_markup())


def tx_actions(txid):
    kb = InlineKeyboardBuilder()
    kb.button(text="✏️ Изменить", callback_data=f"edit_{txid}")
    kb.button(text="↩️ Отменить", callback_data=f"undo_{txid}")
    kb.adjust(2)
    return kb.as_markup()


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


async def stats_text(uid, start, title):
    rows = await get_stats(uid, start)
    user = await get_user(uid)
    base = user["currency"]
    expenses = defaultdict(float)
    income = defaultdict(float)
    cats = defaultdict(float)
    daily = defaultdict(float)
    for row in rows:
        _, amount, cur, desc, typ, created, cat = row
        try:
            converted = await convert(amount, cur, base)
        except Exception:
            continue
        if typ == "expense":
            expenses[cur] += amount
            cats[cat or "Без категории"] += converted
            daily[created[:10]] += converted
        else:
            income[cur] += amount
    total_exp = sum(await convert_safe(v, c, base) for c, v in expenses.items())
    total_inc = sum(await convert_safe(v, c, base) for c, v in income.items())
    text = f"📊 <b>{title}</b>\n\n"
    text += f"💸 Расходы: <b>{fmt(total_exp, base)}</b>\n"
    text += f"💰 Доходы: <b>{fmt(total_inc, base)}</b>\n"
    text += f"📈 Итог: <b>{fmt(total_inc-total_exp, base)}</b>\n\n"
    if cats:
        text += "<b>По категориям:</b>\n"
        maximum = max(cats.values())
        for cat, value in sorted(cats.items(), key=lambda x: x[1], reverse=True):
            pct = value / total_exp * 100 if total_exp else 0
            text += f"{CAT_EMOJI.get(cat,'📂')} {cat}: {fmt(value,base)} ({pct:.0f}%)\n{bar(value,maximum)}\n"
    if daily:
        text += f"\nДинамика: {sparkline([daily[d] for d in sorted(daily)])}"
        if len(daily) > 1:
            avg = total_exp / len(daily)
            text += f"\nСредний расход в активный день: {fmt(avg,base)}"
    return text


async def convert_safe(amount, source, target):
    try:
        return await convert(amount, source, target)
    except Exception:
        return 0


async def comparison_text(uid):
    current = await get_stats(uid, month_start())
    previous = await get_stats(uid, month_start(-1), month_start())
    user = await get_user(uid)
    base = user["currency"]
    async def sums(rows):
        exp = inc = 0
        for r in rows:
            val = await convert_safe(r[1], r[2], base)
            if r[4] == "expense":
                exp += val
            else:
                inc += val
        return exp, inc
    ce, ci = await sums(current)
    pe, pi = await sums(previous)
    def change(a, b):
        if b == 0:
            return "новые данные" if a else "без изменений"
        return f"{(a-b)/b*100:+.1f}%"
    text = (f"📊 <b>{month_label(month_start()[:7])} vs {month_label(month_start(-1)[:7])}</b>\n\n"
            f"💸 Расходы: {fmt(ce,base)} / было {fmt(pe,base)} ({change(ce,pe)})\n"
            f"💰 Доходы: {fmt(ci,base)} / было {fmt(pi,base)} ({change(ci,pi)})\n\n")
    days_now = max(1, datetime.now().day)
    days_prev = max(1, (datetime.strptime(month_start(), "%Y-%m-%d")-timedelta(days=1)).day)
    text += (f"Средний расход в день:\n• сейчас: {fmt(ce/days_now,base)}\n"
             f"• прошлый месяц: {fmt(pe/days_prev,base)}")
    return text


async def top_text(uid):
    rows = await get_stats(uid, month_start())
    user = await get_user(uid)
    base = user["currency"]
    expenses = []
    for r in rows:
        if r[4] == "expense":
            val = await convert_safe(r[1], r[2], base)
            expenses.append((val, r))
    expenses.sort(reverse=True, key=lambda x: x[0])
    text = "🏆 <b>Топ-10 трат месяца</b>\n\n"
    for i, (val, r) in enumerate(expenses[:10], 1):
        text += f"{i}. {fmt(val,base)} — {r[3]}\n   {r[6] or 'Без категории'}, {r[5][8:10]}.{r[5][5:7]}\n"
    return text if expenses else text + "Пока нет расходов."


async def build_chart(uid, start, title):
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
        val = await convert_safe(r[1], r[2], base)
        cats[r[6] or "Без категории"] += val
        daily[r[5][:10]] += val
    if not cats:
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
    fig.suptitle(title)
    fig.tight_layout()
    out = io.BytesIO()
    fig.savefig(out, format="png", dpi=150)
    plt.close(fig)
    out.seek(0)
    return out


async def build_savings_charts(uid):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    goals, legacy = await savings_by_goals(uid)
    async with db_connect() as db:
        cur = await db.execute("""SELECT amount,kind,created_at FROM savings_transactions
            WHERE user_id=? ORDER BY id""", (uid,))
        operations = await cur.fetchall()
        cur = await db.execute("SELECT currency FROM users WHERE user_id=?", (uid,))
        row = await cur.fetchone()
    base = row[0] if row else "BYN"
    goal_values = {}
    for gid, name, emoji, currency, amount in goals:
        goal_values[f"{emoji} {name}"] = await convert_safe(amount, currency, base)
    for i, (currency, amount) in enumerate(legacy):
        goal_values["📦 Без цели" if i == 0 else f"📦 Без цели {i+1}"] = await convert_safe(amount, currency, base)
    goal_values = {name: amount for name, amount in goal_values.items() if abs(amount) > .005}
    daily = defaultdict(float)
    running = 0.0
    for amount, kind, created in operations:
        running += amount if kind == "add" else -amount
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
    fig.suptitle("Накопления: разные валюты в основной валюте по актуальному курсу")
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
                                   await convert_safe(amount, currency, base)])
            for currency, amount in legacy:
                goal_sheet.append(["📦 Без цели", currency, amount,
                                   await convert_safe(amount, currency, base)])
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
            cats = defaultdict(float)
            for r in rows:
                if r[2] == "expense":
                    cats[r[4] or "Без категории"] += await convert_safe(r[5], r[6], base)
            summary = wb.create_sheet("По категориям")
            summary.append(["Категория", f"Сумма, {base}"])
            for name, amount in sorted(cats.items(), key=lambda x: x[1], reverse=True):
                summary.append([name, amount])
            if cats:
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
                balances.append([cur_name, initial, inc, exp, initial + inc - exp])
            sheets_to_style = [ws, summary, balances]
    for sheet in sheets_to_style:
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


# ---------------- Команды ----------------

async def cmd_start(m: Message, state: FSMContext):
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
    await m.answer("Главное меню. Просто напиши трату, например «кофе 5,50», или используй кнопки.",
                   reply_markup=MAIN_KB)


async def cmd_help(m: Message):
    await m.answer("""<b>Как пользоваться</b>

• Расход: «кофе 5,50» или кнопка «💸 Расход»
• Доход: кнопка «💰 Доход», затем «зарплата 2500» — «+» не нужен
• Голосом: отправь voice с суммой и описанием
• Баланс = начальная сумма + доходы − расходы
• Статистика: день, неделя, месяц, сравнение, топ, графики
• Накопления: цели с эмодзи, разные валюты, диаграммы и Excel
• /find слово — поиск операций
• /cancel id — отмена операции
• /export — Excel
• /backup — резервная копия базы (нужен BACKUP_CHAT_ID)

Категории определяются Yandex AI; если нужной нет — бот предложит создать новую.""")


async def cmd_balance(m: Message):
    user = await get_user(m.from_user.id)
    if not user:
        return await cmd_start(m, None)
    totals = await balance_totals(m.from_user.id)
    data = defaultdict(lambda: {"income": 0, "expense": 0})
    for typ, cur, amount in totals:
        data[cur][typ] += amount
    currencies = set(data)
    currencies.add(user["initial_currency"])
    text = "💳 <b>Баланс</b>\n\n"
    for cur in sorted(currencies):
        initial = user["initial_balance"] if cur == user["initial_currency"] else 0
        inc, exp = data[cur]["income"], data[cur]["expense"]
        text += (f"<b>{cur}</b>: {fmt(initial+inc-exp,cur)}\n"
                 f"   начальный {fmt(initial,cur)} + доходы {fmt(inc,cur)} − расходы {fmt(exp,cur)}\n")
    await m.answer(text, reply_markup=MAIN_KB)


async def cmd_savings(m: Message):
    totals = await savings_totals(m.from_user.id)
    goals, legacy = await savings_by_goals(m.from_user.id)
    if not totals:
        text = "🏦 <b>Накопления</b>\n\nОбщий остаток: <b>0</b>"
    else:
        text = "🏦 <b>Накопления</b>\n\n<b>Общий остаток по валютам:</b>\n"
        text += "\n".join(f"• {fmt(amount, currency)}" for currency, amount in sorted(totals.items()))
    if goals:
        text += "\n\n<b>По целям:</b>"
        for gid, name, emoji, currency, amount in goals:
            text += f"\n{emoji} {name}: <b>{fmt(amount,currency) if abs(amount) > .005 else '0'}</b>"
    if legacy:
        text += "\n\n<b>Ранее без цели:</b>"
        for currency, amount in legacy:
            text += f"\n📦 {fmt(amount,currency)}"
    text += "\n\nНакопления хранятся отдельно и <b>не меняют основной баланс</b>."
    await m.answer(text, reply_markup=SAVINGS_KB)
    charts = await build_savings_charts(m.from_user.id)
    if charts:
        await m.answer_photo(BufferedInputFile(charts.read(), filename="savings.png"),
                             caption="Диаграммы по целям и динамика накоплений")


async def cmd_savings_add(m: Message, state: FSMContext):
    await state.clear()
    goals = await savings_goals(m.from_user.id)
    kb = InlineKeyboardBuilder()
    for g in goals:
        kb.button(text=f"{g['emoji']} {g['name']} · {g['currency']}", callback_data=f"sgoal_add_{g['id']}")
    kb.button(text="➕ Новая цель", callback_data="snewgoal_add")
    kb.button(text="❌ Отмена", callback_data="cancel_fsm")
    kb.adjust(1)
    await state.set_state(SavingsState.mode)
    await state.update_data(kind="add")
    await m.answer("Куда добавить накопления? Выбери цель или создай новую:", reply_markup=kb.as_markup())


async def cmd_savings_take(m: Message, state: FSMContext):
    await state.clear()
    goals = await savings_goals(m.from_user.id)
    if not goals:
        return await m.answer("Сначала создай цель через «➕ Пополнить».", reply_markup=SAVINGS_KB)
    kb = InlineKeyboardBuilder()
    for g in goals:
        balance = await goal_balance(m.from_user.id, g["id"])
        kb.button(text=f"{g['emoji']} {g['name']} · {fmt(balance,g['currency'])}",
                  callback_data=f"sgoal_take_{g['id']}")
    kb.button(text="❌ Отмена", callback_data="cancel_fsm")
    kb.adjust(1)
    await state.set_state(SavingsState.mode)
    await state.update_data(kind="take")
    await m.answer("Откуда снять накопления?", reply_markup=kb.as_markup())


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
    amount = parse_amount(m.text)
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
    await m.answer(f"✅ {action}: {fmt(amount,currency)}\n{goal['emoji']} {goal['name']}\n"
                   f"Остаток цели: {fmt(remaining,currency)}", reply_markup=kb.as_markup())
    await m.answer("Накопления обновлены.", reply_markup=SAVINGS_KB)


async def savings_goals_list(m: Message):
    goals, legacy = await savings_by_goals(m.from_user.id)
    if not goals and not legacy:
        return await m.answer("Целей пока нет. Нажми «➕ Пополнить», чтобы создать первую.")
    text = "🎯 <b>Цели накоплений</b>\n\n"
    for gid, name, emoji, currency, amount in goals:
        text += f"{emoji} <b>{name}</b>\nОстаток: {fmt(amount,currency) if abs(amount) > .005 else '0'} · валюта {currency}\n\n"
    for currency, amount in legacy:
        text += f"📦 Без цели (старые операции): {fmt(amount,currency)}\n"
    await m.answer(text, reply_markup=SAVINGS_KB)


async def savings_history(m: Message):
    async with db_connect() as db:
        cur = await db.execute("""SELECT s.id,s.amount,s.currency,s.kind,s.note,s.created_at,
            COALESCE(g.emoji || ' ' || g.name,'📦 Без цели') FROM savings_transactions s
            LEFT JOIN savings_goals g ON g.id=s.goal_id WHERE s.user_id=? ORDER BY s.id DESC LIMIT 20""",
            (m.from_user.id,))
        rows = await cur.fetchall()
    if not rows:
        return await m.answer("Операций с накоплениями пока нет.", reply_markup=SAVINGS_KB)
    text = "📋 <b>Последние операции накоплений</b>\n\n"
    for r in rows:
        sign = "+" if r[3] == "add" else "−"
        text += f"{r[5][8:10]}.{r[5][5:7]} {sign}{fmt(r[1],r[2])} · {r[6]}\n"
        text += f"<code>/scancel {r[0]}</code>\n"
    await m.answer(text, reply_markup=SAVINGS_KB)


async def savings_charts(m: Message):
    wait = await m.answer("📈 Строю диаграммы…")
    chart = await build_savings_charts(m.from_user.id)
    await wait.delete()
    if not chart:
        return await m.answer("Пока нет накоплений для диаграммы.", reply_markup=SAVINGS_KB)
    await m.answer_photo(BufferedInputFile(chart.read(), filename="savings.png"),
                         caption="Диаграммы по целям и динамика. Разные валюты приведены к основной по актуальному курсу.")


async def savings_excel(m: Message):
    wait = await m.answer("📥 Формирую Excel накоплений…")
    try:
        file = await build_excel(m.from_user.id, savings_only=True)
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
    await m.answer("💰 Введи доход текстом или голосом. Например: «зарплата 2500».\nЗнак «+» не обязателен.\n/cancel — отмена")


async def cmd_expense(m: Message, state: FSMContext):
    await state.clear()
    await state.set_state(ExpenseState.text)
    await m.answer("💸 Введи расход текстом или голосом. Например: «кофе 5,50».\n/cancel — отмена")


async def cmd_cancel(m: Message, state: FSMContext):
    args = m.text.split()
    if len(args) == 1:
        await state.clear()
        return await m.answer("Действие отменено.", reply_markup=MAIN_KB)
    try:
        txid = int(args[1])
    except ValueError:
        return await m.answer("Используй /cancel ID")
    async with db_connect() as db:
        cur = await db.execute("SELECT id FROM transactions WHERE id=? AND user_id=?", (txid, m.from_user.id))
        if not await cur.fetchone():
            return await m.answer("Операция не найдена.")
        await db.execute("DELETE FROM transactions WHERE id=? AND user_id=?", (txid, m.from_user.id))
        await db.commit()
    await m.answer(f"Операция #{txid} удалена.")


async def cmd_savings_cancel(m: Message):
    parts = m.text.split()
    if len(parts) != 2 or not parts[1].isdigit():
        return await m.answer("Используй /scancel ID")
    await undo_savings_id(m, int(parts[1]))


async def undo_savings_id(m, txid):
    async with db_connect() as db:
        await db.execute("BEGIN IMMEDIATE")
        try:
            cur = await db.execute("""SELECT amount,kind,goal_id FROM savings_transactions
                                      WHERE id=? AND user_id=?""", (txid, m.from_user.id))
            row = await cur.fetchone()
            if not row:
                await db.rollback()
                return await m.answer("Операция накопления не найдена.")
            amount, kind, goal_id = row
            cur = await db.execute("""SELECT COALESCE(SUM(CASE WHEN kind='add' THEN amount ELSE -amount END),0)
                                      FROM savings_transactions WHERE user_id=? AND goal_id=?""",
                                   (m.from_user.id, goal_id))
            balance = (await cur.fetchone())[0]
            if kind == "add" and balance - amount < -0.0001:
                await db.rollback()
                return await m.answer("Нельзя отменить пополнение: часть денег уже снята.")
            await db.execute("DELETE FROM savings_transactions WHERE id=? AND user_id=?", (txid, m.from_user.id))
            await db.commit()
            await m.answer(f"↩️ Операция накопления #{txid} отменена.")
        except Exception:
            await db.rollback()
            raise


async def cmd_export(m: Message):
    wait = await m.answer("📥 Формирую Excel…")
    try:
        file = await build_excel(m.from_user.id)
        await m.answer_document(BufferedInputFile(file.read(), filename=f"expenses_{today()}.xlsx"),
                                caption="Твои операции, баланс и расходы по категориям.")
    except Exception as e:
        log.exception("excel")
        await m.answer(f"Не удалось создать файл: {e}")
    await wait.delete()


async def cmd_find(m: Message):
    query = m.text.split(maxsplit=1)
    if len(query) < 2:
        return await m.answer("Используй: /find кофе")
    q = query[1].casefold()
    async with db_connect() as db:
        cur = await db.execute("""SELECT t.amount,t.currency,t.description,t.created_at,c.name,t.type
                                  FROM transactions t LEFT JOIN categories c ON c.id=t.category_id
                                  WHERE t.user_id=? ORDER BY t.id DESC""", (m.from_user.id,))
        rows = [row for row in await cur.fetchall()
                if q in (row[2] or "").casefold()][:15]
    if not rows:
        return await m.answer("Ничего не найдено.")
    text = f"🔍 <b>Найдено: {query[1]}</b>\n\n"
    for amount, cur, desc, created, cat, typ in rows:
        text += f"{'💰' if typ == 'income' else '💸'} {fmt(amount,cur)} — {desc}\n{created[:10]}, {cat or 'Без категории'}\n\n"
    await m.answer(text)


async def cmd_categories(m: Message):
    kb = InlineKeyboardBuilder()
    kb.button(text="💸 Расходы", callback_data="cats_expense")
    kb.button(text="💰 Доходы", callback_data="cats_income")
    kb.button(text="➕ Своя категория", callback_data="cats_new")
    kb.adjust(2)
    await m.answer("📂 Категории:", reply_markup=kb.as_markup())


async def cmd_budgets(m: Message):
    cats = await get_categories(m.from_user.id, "expense")
    kb = InlineKeyboardBuilder()
    for c in cats:
        kb.button(text=f"{CAT_EMOJI.get(c['name'],'📂')} {c['name']}", callback_data=f"budget_{c['id']}")
    kb.adjust(2)
    async with db_connect() as db:
        cur = await db.execute("""SELECT b.id,b.amount,b.currency,c.name FROM budgets b
            LEFT JOIN categories c ON c.id=b.category_id WHERE b.user_id=?""", (m.from_user.id,))
        budgets = await cur.fetchall()
    text = "🎯 <b>Бюджеты на месяц</b>\n\n"
    for bid, amount, cur, name in budgets:
        rows = await get_stats(m.from_user.id, month_start())
        spent = sum(await convert_safe(r[1], r[2], cur) for r in rows if r[4] == "expense" and r[6] == name)
        text += f"{name}: {fmt(spent,cur)} / {fmt(amount,cur)}\n{bar(spent,amount)} "
        text += f"({spent/amount*100:.0f}%)\n<code>/delbudget {bid}</code>\n\n"
    text += "Выбери категорию, чтобы установить или изменить бюджет:"
    await m.answer(text, reply_markup=kb.as_markup())


async def cmd_recurring(m: Message, state: FSMContext):
    kb = InlineKeyboardBuilder()
    kb.button(text="➕ Добавить", callback_data="recur_add")
    kb.button(text="📋 Список", callback_data="recur_list")
    kb.adjust(2)
    await m.answer("🔁 Регулярные расходы: аренда, подписки, интернет и т. д.", reply_markup=kb.as_markup())


async def cmd_settings(m: Message):
    user = await get_user(m.from_user.id)
    kb = InlineKeyboardBuilder()
    kb.button(text="💱 Валюта", callback_data="settings_currency")
    kb.button(text="🏦 Начальный баланс", callback_data="settings_initial")
    kb.button(text="📂 Категории", callback_data="settings_cats")
    kb.button(text="💼 Зарплата", callback_data="settings_salary")
    kb.button(text="🔔 Дайджест", callback_data="settings_digest")
    kb.button(text="📋 Последние операции", callback_data="settings_recent")
    kb.adjust(2)
    await m.answer(f"⚙️ <b>Настройки</b>\nОсновная валюта: {user['currency']}\n"
                   f"Начальный баланс: {fmt(user['initial_balance'],user['initial_currency'])}\n"
                   f"Дайджест: {user['digest'] or 'off'}", reply_markup=kb.as_markup())


async def cmd_reminders(m: Message):
    user = await get_user(m.from_user.id)
    kb = InlineKeyboardBuilder()
    for text, data in [("Ежедневно 21:00", "digest_daily"), ("Еженедельно", "digest_weekly"),
                       ("Выключить", "digest_off"), ("💼 День зарплаты", "remind_salary")]:
        kb.button(text=text, callback_data=data)
    kb.adjust(1)
    salary = f"{user['salary_day']} числа" if user["salary_day"] else "не настроена"
    await m.answer(f"🔔 Напоминания\nЗарплата: {salary}\nДайджест: {user['digest'] or 'off'}",
                   reply_markup=kb.as_markup())


async def cmd_backup(m: Message):
    if not BACKUP_CHAT_ID or str(m.from_user.id) != str(BACKUP_CHAT_ID):
        return await m.answer("Резервные копии доступны владельцу после настройки BACKUP_CHAT_ID.")
    await send_backup(m.bot)


# ---------------- Callbacks ----------------

async def callback_handler(c: CallbackQuery, state: FSMContext):
    data = c.data
    uid = c.from_user.id
    if data.startswith("curr_"):
        currency = data.split("_")[1]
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
            return await c.answer("Данные устарели, повтори операцию.", show_alert=True)
        txid = await save_transaction(uid, amount, fsm["currency"], int(cid), description, typ)
        await state.clear()
        await c.message.edit_text(f"✅ Сохранено: {fmt(amount,fsm['currency'])}\n{description}", reply_markup=tx_actions(txid))
    elif data.startswith("catnew_"):
        typ = data.split("_")[1]
        await state.set_state(CustomCatState.text)
        await state.update_data(typ=typ)
        await c.message.answer("Введи название новой категории:")
    elif data.startswith("edit_"):
        txid = int(data.split("_")[1])
        await state.set_state(EditState.text)
        await state.update_data(txid=txid)
        await c.message.answer("Введи новую сумму и описание, например «такси 15»:")
    elif data.startswith("undo_"):
        txid = int(data.split("_")[1])
        async with db_connect() as db:
            await db.execute("DELETE FROM transactions WHERE id=? AND user_id=?", (txid, uid))
            await db.commit()
        await c.message.edit_text(f"↩️ Операция #{txid} отменена.")
    elif data.startswith("stats_"):
        action = data.split("_")[1]
        if action == "day":
            text = await stats_text(uid, today(), "Сегодня")
            return await c.message.answer(text)
        if action == "week":
            text = await stats_text(uid, (datetime.now()-timedelta(days=7)).strftime("%Y-%m-%d"), "Последние 7 дней")
            return await c.message.answer(text)
        if action == "month":
            text = await stats_text(uid, month_start(), month_label(month_start()[:7]))
            return await c.message.answer(text)
        if action == "compare":
            return await c.message.answer(await comparison_text(uid))
        if action == "top":
            return await c.message.answer(await top_text(uid))
        if action == "search":
            return await c.message.answer("Введи /find и слово, например: /find кофе")
        if action == "excel":
            return await cmd_export(c.message)
        if action == "charts":
            wait = await c.message.answer("📈 Строю графики…")
            chart = await build_chart(uid, month_start(), month_label(month_start()[:7]))
            await wait.delete()
            if chart:
                return await c.message.answer_photo(BufferedInputFile(chart.read(), filename="stats.png"))
            return await c.message.answer("Пока нет расходов для графика.")
    elif data.startswith("budget_"):
        cid = int(data.split("_")[1])
        await state.set_state(BudgetState.amount)
        await state.update_data(category_id=cid)
        await c.message.answer("Введи лимит на месяц в основной валюте:")
    elif data.startswith("delbudget_"):
        pass
    elif data.startswith("cats_"):
        action = data.split("_")[1]
        if action == "new":
            kb = InlineKeyboardBuilder()
            kb.button(text="Расход", callback_data="catnew_expense")
            kb.button(text="Доход", callback_data="catnew_income")
            return await c.message.answer("Тип категории:", reply_markup=kb.as_markup())
        cats = await get_categories(uid, action)
        text = f"📂 Категории {'расходов' if action == 'expense' else 'доходов'}:\n"
        text += "\n".join(f"{CAT_EMOJI.get(x['name'],'📂')} {x['name']}" for x in cats)
        return await c.message.answer(text)
    elif data == "settings_currency":
        kb = InlineKeyboardBuilder()
        for cur in CURRENCIES:
            kb.button(text=cur, callback_data=f"curr_{cur}")
        kb.adjust(3)
        return await c.message.answer("Выбери валюту:", reply_markup=kb.as_markup())
    elif data == "settings_initial":
        await state.set_state(OnboardState.balance)
        return await c.message.answer("Введи новый начальный баланс. Операции не удалятся.")
    elif data == "settings_cats":
        return await cmd_categories(c.message)
    elif data == "settings_recent":
        async with db_connect() as db:
            cur = await db.execute("""SELECT t.id,t.amount,t.currency,t.description,t.type,c.name
                FROM transactions t LEFT JOIN categories c ON c.id=t.category_id
                WHERE t.user_id=? ORDER BY t.id DESC LIMIT 15""", (uid,))
            rows = await cur.fetchall()
        text = "📋 <b>Последние операции</b>\n\n"
        for r in rows:
            text += f"{'💰' if r[4]=='income' else '💸'} {fmt(r[1],r[2])} — {r[3]}\n{r[5] or ''} · <code>/cancel {r[0]}</code>\n"
        return await c.message.answer(text if rows else "Операций пока нет.")
    elif data in ("settings_salary", "remind_salary"):
        await state.set_state(RecurState.text)
        await state.update_data(salary=True)
        return await c.message.answer("Введи день зарплаты и сумму, например: «25 2500».\nНапоминание придёт 25 числа.")
    elif data == "settings_digest":
        return await cmd_reminders(c.message)
    elif data.startswith("digest_"):
        mode = data.split("_")[1]
        async with db_connect() as db:
            await db.execute("UPDATE users SET digest=? WHERE user_id=?", (mode, uid))
            await db.commit()
        return await c.message.answer(f"Дайджест: {mode}")
    elif data == "recur_add":
        await state.set_state(RecurState.text)
        return await c.message.answer("Введи регулярный расход: «интернет 30»")
    elif data == "recur_list":
        async with db_connect() as db:
            cur = await db.execute("SELECT id,amount,currency,description,period,next_date,active FROM recurring WHERE user_id=?", (uid,))
            rows = await cur.fetchall()
        text = "🔁 <b>Регулярные расходы</b>\n\n"
        for r in rows:
            text += f"{r[3]} — {fmt(r[1],r[2])}, {RECUR_PERIODS.get(r[4],r[4])}, следующий {r[5]}\n<code>/delrecur {r[0]}</code>\n\n"
        return await c.message.answer(text if rows else text + "Список пуст.")
    elif data.startswith("recurperiod_"):
        period = data.split("_")[1]
        fsm = await state.get_data()
        amount, desc = fsm.get("amount"), fsm.get("description")
        cats = await get_categories(uid, "expense")
        cat = await ai_category(desc, cats, "expense")
        cid = next((x["id"] for x in cats if x["name"] == cat), cats[0]["id"])
        next_date = today()
        async with db_connect() as db:
            await db.execute("""INSERT INTO recurring(user_id,amount,currency,category_id,description,period,next_date)
                VALUES(?,?,?,?,?,?,?)""", (uid, amount, fsm["currency"], cid, desc, period, next_date))
            await db.commit()
        await state.clear()
        return await c.message.answer(f"✅ {desc}: {fmt(amount,fsm['currency'])}, {RECUR_PERIODS[period]}.")
    await c.answer()


# ---------------- FSM ввод ----------------

async def onboard_balance(m: Message, state: FSMContext):
    amount = parse_amount(m.text)
    if amount is None or amount < 0:
        return await m.answer("Введи число, например 1500 или 0")
    user = await get_user(m.from_user.id)
    async with db_connect() as db:
        await db.execute("UPDATE users SET initial_balance=?,initial_currency=? WHERE user_id=?",
                         (amount, user["currency"], m.from_user.id))
        await db.commit()
    await state.clear()
    await m.answer(f"✅ Начальный баланс: {fmt(amount,user['currency'])}\nТеперь можно добавлять операции.",
                   reply_markup=MAIN_KB)


async def income_text(m: Message, state: FSMContext):
    await state.clear()
    await process_operation(m, m.text, "income")


async def expense_text(m: Message, state: FSMContext):
    await state.clear()
    await process_operation(m, m.text, "expense")


async def custom_cat_text(m: Message, state: FSMContext):
    fsm = await state.get_data()
    name = m.text.strip()[:40]
    typ = fsm.get("typ", "expense")
    cid = await add_category(m.from_user.id, name, typ)
    amount = fsm.get("amount")
    if amount:
        txid = await save_transaction(m.from_user.id, amount, fsm["currency"], cid,
                                      fsm.get("description") or heuristic_description(name, amount, typ), typ)
        await state.clear()
        await m.answer(f"✅ Категория «{name}» создана, операция сохранена.", reply_markup=tx_actions(txid))
    else:
        await state.clear()
        await m.answer(f"✅ Категория «{name}» создана.")


async def edit_text(m: Message, state: FSMContext):
    fsm = await state.get_data()
    txid = fsm.get("txid")
    amount = parse_amount(m.text)
    if amount is None or amount <= 0:
        return await m.answer("Не нашёл сумму. Попробуй ещё раз.")
    desc = heuristic_description(m.text, amount, "expense")
    async with db_connect() as db:
        await db.execute("UPDATE transactions SET amount=?,description=? WHERE id=? AND user_id=?",
                         (amount, desc, txid, m.from_user.id))
        await db.commit()
    await state.clear()
    await m.answer(f"✏️ Операция #{txid} изменена: {fmt(amount)} — {desc}")


async def budget_amount(m: Message, state: FSMContext):
    amount = parse_amount(m.text)
    if amount is None or amount <= 0:
        return await m.answer("Введи положительную сумму.")
    fsm = await state.get_data()
    user = await get_user(m.from_user.id)
    async with db_connect() as db:
        cur = await db.execute("SELECT id FROM budgets WHERE user_id=? AND category_id=?",
                               (m.from_user.id, fsm["category_id"]))
        row = await cur.fetchone()
        if row:
            await db.execute("UPDATE budgets SET amount=?,currency=? WHERE id=?", (amount, user["currency"], row[0]))
        else:
            await db.execute("INSERT INTO budgets(user_id,category_id,amount,currency) VALUES(?,?,?,?)",
                             (m.from_user.id, fsm["category_id"], amount, user["currency"]))
        await db.commit()
    await state.clear()
    await m.answer(f"🎯 Бюджет установлен: {fmt(amount,user['currency'])} в месяц.")


async def recur_text(m: Message, state: FSMContext):
    fsm = await state.get_data()
    if fsm.get("salary"):
        parts = m.text.split()
        try:
            day = int(parts[0])
            amount = parse_amount(m.text)
            if not 1 <= day <= 31 or amount is None:
                raise ValueError
        except ValueError:
            return await m.answer("Пример: «25 2500» — день и сумма.")
        async with db_connect() as db:
            await db.execute("UPDATE users SET salary_day=?,salary_amount=? WHERE user_id=?",
                             (day, amount, m.from_user.id))
            await db.commit()
        await state.clear()
        return await m.answer(f"💼 Зарплата: {day} числа, {fmt(amount, (await get_user(m.from_user.id))['currency'])}. Напомню в этот день.")
    amount = parse_amount(m.text)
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
    typ = "income" if current == IncomeState.text.state else "expense"
    wait = await m.answer("🎙 Распознаю голос…")
    text, error = await transcribe_voice(m.bot, m.voice.file_id)
    await wait.delete()
    if error:
        return await m.answer(error)
    await m.answer(f"🎙 Распознано: «{text}»")
    await state.clear()
    await process_operation(m, text, typ)


async def text_handler(m: Message, state: FSMContext):
    if m.text.startswith("/"):
        return
    await process_operation(m, m.text, "expense")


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
            current = datetime.now()
            minute = current.strftime("%Y-%m-%d %H:%M")
            if minute != last_minute:
                last_minute = minute
                await process_recurring(bot)
                await process_reminders(bot, current)
        except Exception:
            log.exception("scheduler")
        await asyncio.sleep(20)


async def process_recurring(bot):
    async with db_connect() as db:
        cur = await db.execute("SELECT id,user_id,amount,currency,category_id,description,period,next_date FROM recurring WHERE active=1 AND next_date<=?", (today(),))
        rows = await cur.fetchall()
        for r in rows:
            rid, uid, amount, cur_name, cid, desc, period, next_date = r
            await save_transaction(uid, amount, cur_name, cid, desc, "expense")
            d = datetime.strptime(next_date, "%Y-%m-%d")
            if period == "day":
                d += timedelta(days=1)
            elif period == "week":
                d += timedelta(days=7)
            elif period == "month":
                month = d.month + 1
                year = d.year + (month-1)//12
                month = (month-1)%12 + 1
                d = d.replace(year=year, month=month)
            else:
                d = d.replace(year=d.year+1)
            await db.execute("UPDATE recurring SET next_date=? WHERE id=?", (d.strftime("%Y-%m-%d"), rid))
            await db.commit()
            try:
                await bot.send_message(uid, f"🔁 Добавлен регулярный расход: {desc} — {fmt(amount,cur_name)}")
            except Exception:
                pass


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
                text = await stats_text(uid, today() if mode == "daily" else (current-timedelta(days=7)).strftime("%Y-%m-%d"),
                                        "Дневной дайджест" if mode == "daily" else "Недельный дайджест")
                await bot.send_message(uid, text)
                async with db_connect() as db:
                    await db.execute("UPDATE users SET last_digest=? WHERE user_id=?", (today(), uid))
                    await db.commit()
            except Exception:
                log.exception("digest")


async def backup_loop(bot):
    while True:
        await asyncio.sleep(24 * 3600)
        await send_backup(bot)


async def build_postgres_backup():
    """JSON-копия всех данных для ежедневного бэкапа в Telegram."""
    result = {"version": 1, "database": "postgresql", "exported_at": now(), "tables": {}}
    async with db_connect() as db:
        for table, columns in TABLE_COLUMNS.items():
            cur = await db.execute(f"SELECT {','.join(columns)} FROM {table}")
            result["tables"][table] = [dict(zip(columns, row)) for row in await cur.fetchall()]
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
    except Exception:
        log.exception("backup")


# ---------------- Webhook ----------------

async def health(request):
    return web.Response(text="OK")


async def telegram_webhook(request):
    bot = request.app["bot"]
    dp = request.app["dp"]
    data = await request.json()
    update = Update.model_validate(data, context={"bot": bot})
    await dp.feed_update(bot, update)
    return web.Response(text="OK")


async def main():
    if not TOKEN:
        raise RuntimeError("Не задан BOT_TOKEN")
    await init_db()
    bot = Bot(TOKEN, default=DefaultBotProperties(parse_mode="HTML"))
    dp = Dispatcher(storage=MemoryStorage())
    router = Router()
    router.message.middleware(MenuMiddleware())
    router.message.register(cmd_start, CommandStart())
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
    router.message.register(cmd_start, F.text == "⬅️ Главное меню")
    router.message.register(cmd_export, Command("export"))
    router.message.register(cmd_find, Command("find"))
    router.message.register(cmd_cancel, Command("cancel"))
    router.message.register(cmd_savings_cancel, Command("scancel"))
    router.message.register(cmd_categories, Command("categories"))
    router.message.register(cmd_backup, Command("backup"))
    router.message.register(delete_command, Command("delbudget", "delrecur"))
    router.message.register(onboard_balance, OnboardState.balance)
    router.message.register(income_text, IncomeState.text, F.text)
    router.message.register(expense_text, ExpenseState.text, F.text)
    router.message.register(custom_cat_text, CustomCatState.text)
    router.message.register(edit_text, EditState.text)
    router.message.register(budget_amount, BudgetState.amount)
    router.message.register(recur_text, RecurState.text)
    router.message.register(savings_goal_text, SavingsState.new_goal)
    router.message.register(savings_amount, SavingsState.amount)
    router.message.register(voice_handler, F.voice)
    router.message.register(text_handler, F.text)
    router.callback_query.register(savings_goal_chosen, F.data.regexp(r"^sgoal_(add|take)_\d+$"))
    router.callback_query.register(savings_new_goal, F.data.startswith("snewgoal_"))
    router.callback_query.register(callback_handler)
    dp.include_router(router)
    asyncio.create_task(scheduler(bot))
    asyncio.create_task(backup_loop(bot))

    if WEBHOOK_URL:
        await bot.set_webhook(f"{WEBHOOK_URL.rstrip('/')}/webhook", drop_pending_updates=True)
        app = web.Application()
        app["bot"] = bot
        app["dp"] = dp
        app.router.add_get("/", health)
        app.router.add_get("/health", health)
        app.router.add_post("/webhook", telegram_webhook)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "0.0.0.0", PORT)
        await site.start()
        log.info("Webhook server started on port %s", PORT)
        await asyncio.Event().wait()
    else:
        await bot.delete_webhook(drop_pending_updates=True)
        await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())

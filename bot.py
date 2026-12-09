"""
Телеграм-бот учёта расходов и доходов.
Запуск: BOT_TOKEN=... python bot.py  (polling, локально)
На Render: задать BOT_TOKEN и WEBHOOK_URL=https://<сервис>.onrender.com/webhook
"""
import asyncio
import io
import json
import logging
import os
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import aiohttp
import aiosqlite
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (BufferedInputFile, CallbackQuery, InlineKeyboardButton,
                           InlineKeyboardMarkup, KeyboardButton, Message,
                           ReplyKeyboardMarkup)
from aiogram.utils.keyboard import InlineKeyboardBuilder
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("expense_bot")

BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
DB_PATH = os.getenv("DATABASE_PATH", "expenses.db")
YANDEX_API_KEY = os.getenv("YANDEX_API_KEY", "")
YANDEX_FOLDER_ID = os.getenv("YANDEX_FOLDER_ID", "")
YANDEX_MODEL = os.getenv("YANDEX_MODEL", "aliceai-llm-flash")
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")
GROQ_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-20b")
GROQ_WHISPER_MODEL = os.getenv("GROQ_WHISPER_MODEL", "whisper-large-v3")
WEBHOOK_URL = os.getenv("WEBHOOK_URL", "")          # пусто = polling
BACKUP_CHAT_ID = os.getenv("BACKUP_CHAT_ID", "")    # куда слать ежедневный бэкап базы
PORT = int(os.getenv("PORT", "10000"))
DEFAULT_TZ = os.getenv("DEFAULT_TZ", "Europe/Minsk")

CURRENCIES = ["BYN", "RUB", "USD", "EUR", "PLN", "UAH"]
CUR_SYMBOLS = {"BYN": "Br", "RUB": "₽", "USD": "$", "EUR": "€", "PLN": "zł", "UAH": "₴"}

DEFAULT_CATEGORIES = {
    "Еда и продукты": ("🛒", ["продукт", "магазин", "евроопт", "гиппо", "корона", "соседи",
                              "молоко", "хлеб", "овощи", "фрукты", "мясо", "супермаркет", "алми", "виталюр"]),
    "Еда вне дома": ("☕", ["кофе", "кафе", "ресторан", "обед", "ужин", "бургер", "пицца",
                           "мак", "kfc", "доставка еды", "суши", "шаурма", "столовая", "бар"]),
    "Транспорт": ("🚗", ["такси", "бензин", "заправк", "топливо", "автобус", "метро", "поезд",
                         "парковк", "штраф", "uber", "яндекс go", "мойка", "автозапчаст", "шины"]),
    "Жильё и коммуналка": ("🏠", ["аренда", "квартир", "коммуналк", "электричеств", "отоплен", "жкх", "ипотек"]),
    "Связь и подписки": ("📱", ["телефон", "связь", "интернет", "подписк", "netflix", "spotify",
                               "youtube", "музыка", "icloud", "a1", "мтс", "life"]),
    "Здоровье": ("💊", ["аптек", "лекарств", "врач", "стоматолог", "анализ", "таблетки", "витамины"]),
    "Одежда и обувь": ("👕", ["одежд", "обувь", "кроссовки", "куртка", "джинсы", "футболка", "zara", "wildberries", "ozon"]),
    "Развлечения": ("🎬", ["кино", "игр", "steam", "концерт", "боулинг", "квест", "театр", "подписка на игры"]),
    "Подарки": ("🎁", ["подарок", "цветы", "букет"]),
    "Прочее": ("📦", []),
}
INCOME_CATEGORY = ("Доход", "💰")
INCOME_WORDS = ["зарплата", "аванс", "доход", "кэшбэк", "кешбэк", "вернули", "премия", "подработка"]

# ---------------------------------------------------------------- база данных

async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.executescript("""
        CREATE TABLE IF NOT EXISTS users(
            user_id INTEGER PRIMARY KEY, username TEXT, base_currency TEXT,
            tz TEXT DEFAULT 'Europe/Minsk', created_at TEXT);
        CREATE TABLE IF NOT EXISTS categories(
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, name TEXT, emoji TEXT);
        CREATE TABLE IF NOT EXISTS rules(
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, keyword TEXT, category_id INTEGER);
        CREATE TABLE IF NOT EXISTS transactions(
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, type TEXT,
            amount REAL, currency TEXT, amount_base REAL, base_currency TEXT,
            category_id INTEGER, description TEXT, created_at TEXT, source TEXT DEFAULT 'text');
        CREATE TABLE IF NOT EXISTS budgets(
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, category_id INTEGER, limit_amount REAL);
        CREATE TABLE IF NOT EXISTS recurring(
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, amount REAL, currency TEXT,
            description TEXT, category_id INTEGER, day INTEGER, last_posted TEXT);
        CREATE TABLE IF NOT EXISTS savings_goals(
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, name TEXT,
            emoji TEXT, currency TEXT, created_at TEXT);
        CREATE TABLE IF NOT EXISTS savings_transactions(
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, type TEXT,
            amount REAL, currency TEXT, description TEXT, created_at TEXT);
        CREATE INDEX IF NOT EXISTS idx_savings_user_currency
            ON savings_transactions(user_id, currency);
        """)
        try:
            await db.execute("ALTER TABLE savings_transactions ADD COLUMN goal_id INTEGER")
        except Exception:
            pass  # колонка уже есть
        await db.execute("""CREATE INDEX IF NOT EXISTS idx_savings_user_goal
                            ON savings_transactions(user_id, goal_id)""")
        for col, ddl in [("digest", "INTEGER DEFAULT 0"), ("digest_last", "TEXT"),
                         ("salary_amount", "REAL"), ("salary_day", "INTEGER"),
                         ("salary_last", "TEXT"), ("report_last", "TEXT"),
                         ("initial_balance", "REAL")]:
            try:
                await db.execute(f"ALTER TABLE users ADD COLUMN {col} {ddl}")
            except Exception:
                pass  # колонка уже есть
        await db.commit()

async def get_user(user_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT user_id, base_currency, tz, initial_balance FROM users WHERE user_id=?", (user_id,))
        return await cur.fetchone()

async def ensure_user(user_id: int, username: str):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT user_id FROM users WHERE user_id=?", (user_id,))
        if not await cur.fetchone():
            await db.execute("INSERT INTO users(user_id, username, base_currency, tz, created_at) VALUES(?,?,?,?,?)",
                             (user_id, username or "", None, DEFAULT_TZ, datetime.now(timezone.utc).isoformat()))
            for name, (emoji, keywords) in DEFAULT_CATEGORIES.items():
                cur = await db.execute("INSERT INTO categories(user_id, name, emoji) VALUES(?,?,?)",
                                       (user_id, name, emoji))
                cat_id = cur.lastrowid
                for kw in keywords:
                    await db.execute("INSERT INTO rules(user_id, keyword, category_id) VALUES(?,?,?)",
                                     (user_id, kw, cat_id))
            await db.commit()

async def get_categories(user_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT id, name, emoji FROM categories WHERE user_id=? ORDER BY id", (user_id,))
        return await cur.fetchall()

async def set_currency(user_id: int, currency: str):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE users SET base_currency=? WHERE user_id=?", (currency, user_id))
        await db.commit()

# ---------------------------------------------------------------- курсы валют

_rates_cache = {}  # base -> (timestamp, {currency: rate})

async def get_rates(base: str):
    ts, rates = _rates_cache.get(base, (0, None))
    if rates and datetime.now().timestamp() - ts < 6 * 3600:
        return rates
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as s:
            async with s.get(f"https://open.er-api.com/v6/latest/{base}") as r:
                data = await r.json()
                rates = data.get("rates")
                if rates:
                    _rates_cache[base] = (datetime.now().timestamp(), rates)
                    return rates
    except Exception as e:
        log.warning("rates error: %s", e)
    return rates or {}

async def convert(amount: float, currency: str, base: str):
    """Возвращает (сумма_в_базе, курс_или_None)."""
    if currency == base:
        return amount, 1.0
    rates = await get_rates(currency)
    if base in rates and rates.get(currency):
        rate = rates[base] / rates[currency]
        return round(amount * rate, 2), rate
    return amount, None  # нет сети — сохраняем как есть

# ---------------------------------------------------------------- парсер текста

AMOUNT_RE = re.compile(r"\d+(?:[.,]\d{1,2})?")
CURRENCY_HINTS = [
    ("USD", ["$", "usd", "доллар", "долл", "бакс"]),
    ("EUR", ["€", "eur", "евро"]),
    ("RUB", ["₽", "рос", "rub", "рф"]),
    ("PLN", ["pln", "злот"]),
    ("UAH", ["₴", "uah", "гривн"]),
    ("BYN", ["byn", "бел"]),
]

def parse_operation(text: str, base_currency: str):
    """Возвращает dict(type, amount, currency, description) или None."""
    raw = text.strip()
    low = raw.lower()
    m = AMOUNT_RE.search(low)
    if not m:
        return None
    amount = float(m.group(0).replace(",", "."))
    if amount <= 0:
        return None

    currency = base_currency
    for cur, hints in CURRENCY_HINTS:
        if any(h in low for h in hints):
            currency = cur
            break

    is_income = raw.startswith("+") or any(w in low for w in INCOME_WORDS)

    desc = (low[:m.start()] + " " + low[m.end():])
    desc = re.sub(r"[$€₽₴+]", " ", desc)
    for _, hints in CURRENCY_HINTS:
        for h in hints:
            if len(h) > 1:
                desc = re.sub(rf"\b{re.escape(h)}\w*", " ", desc)
    desc = re.sub(r"\b(руб\w*|рублей|рубля|бр)\b", " ", desc)
    desc = re.sub(r"\s+", " ", desc).strip(" -–—")
    desc = desc.capitalize() if desc else ("Поступление" if is_income else "Без описания")
    return {"type": "income" if is_income else "expense",
            "amount": amount, "currency": currency, "description": desc}

def ai_configured():
    return bool((YANDEX_API_KEY and YANDEX_FOLDER_ID) or GROQ_API_KEY)

async def categorize(user_id: int, description: str):
    """(category_id, source): правила -> Yandex/Groq с созданием категории -> Прочее."""
    cats = await get_categories(user_id)
    low = description.lower()
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("""SELECT r.keyword, r.category_id FROM rules r
                                  JOIN categories c ON c.id=r.category_id
                                  WHERE r.user_id=? ORDER BY r.id DESC""", (user_id,))
        rules = await cur.fetchall()
    for kw, cat_id in rules:
        if kw in low:
            return cat_id, "rules"

    fallback = next((c[0] for c in cats if c[1] == "Прочее"), cats[0][0])
    if ai_configured():
        suggestion = await ai_categorize(description, cats)
        if suggestion:
            name = suggestion["category"]
            existing = next((c for c in cats if c[1].casefold() == name.casefold()), None)
            if existing:
                return existing[0], "ai"
            # Категории не подошли: создаём новую и сразу запоминаем слово.
            async with aiosqlite.connect(DB_PATH) as db:
                cur = await db.execute("INSERT INTO categories(user_id, name, emoji) VALUES(?,?,?)",
                                       (user_id, name, suggestion["emoji"]))
                cat_id = cur.lastrowid
                keyword = re.sub(r"[^\w-]", "", low.split()[0], flags=re.UNICODE) if low.split() else ""
                if len(keyword) >= 3:
                    await db.execute("INSERT INTO rules(user_id, keyword, category_id) VALUES(?,?,?)",
                                     (user_id, keyword, cat_id))
                await db.commit()
            log.info("User %s: created category %s", user_id, name)
            return cat_id, "ai_new"
    return fallback, "fallback"

def category_prompt(description: str, cats):
    names = [c[1] for c in cats]
    return (
        "Ты распределяешь расходы личного финансового бота по категориям.\n"
        f"Трата: «{description}»\nСуществующие категории: {', '.join(names)}\n"
        "Сначала попробуй выбрать одну из существующих категорий. Если ни одна реально не подходит, "
        "создай новую широкую понятную категорию из 1–3 слов. Не делай категорию из конкретного товара, "
        "бренда или магазина: например, для учебников подойдёт «Образование», для ветеринара — «Питомцы».\n"
        "Верни строго JSON: {\"category\": \"название\", \"emoji\": \"один подходящий эмодзи\"}."
    )

def parse_category_suggestion(content: str):
    try:
        obj = json.loads(re.search(r"\{.*\}", content, re.S).group(0))
        name = re.sub(r"\s+", " ", str(obj.get("category", ""))).strip()
        name = re.sub(r"[<>]", "", name).strip()
        if not name or len(name) > 40:
            return None
        emoji = str(obj.get("emoji", "🏷")).strip()
        if not emoji or len(emoji) > 8 or any(ch.isalnum() for ch in emoji):
            emoji = "🏷"
        return {"category": name, "emoji": emoji}
    except (AttributeError, ValueError, TypeError, json.JSONDecodeError):
        return None

async def yandex_categorize(description: str, cats):
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as s:
            async with s.post(
                    "https://ai.api.cloud.yandex.net/v1/chat/completions",
                    headers={"Authorization": f"Api-Key {YANDEX_API_KEY}",
                             "x-folder-id": YANDEX_FOLDER_ID},
                    json={"model": f"gpt://{YANDEX_FOLDER_ID}/{YANDEX_MODEL}",
                          "temperature": 0, "max_tokens": 200,
                          "messages": [{"role": "user",
                                        "content": category_prompt(description, cats)}]}) as r:
                data = await r.json(content_type=None)
                if r.status != 200:
                    log.warning("yandex categorize HTTP %s: %s", r.status, data)
                    return None
        return parse_category_suggestion(data["choices"][0]["message"]["content"])
    except Exception as e:
        log.warning("yandex categorize error: %s", e)
        return None

async def groq_categorize(description: str, cats):
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as s:
            async with s.post("https://api.groq.com/openai/v1/chat/completions",
                              headers={"Authorization": f"Bearer {GROQ_API_KEY}"},
                              json={"model": GROQ_MODEL, "temperature": 0,
                                    "response_format": {"type": "json_object"},
                                    "messages": [{"role": "user",
                                                  "content": category_prompt(description, cats)}]}) as r:
                data = await r.json(content_type=None)
                if r.status != 200:
                    log.warning("groq categorize HTTP %s: %s", r.status, data)
                    return None
        return parse_category_suggestion(data["choices"][0]["message"]["content"])
    except Exception as e:
        log.warning("groq categorize error: %s", e)
        return None

async def ai_categorize(description: str, cats):
    """Сначала доступный в РБ Yandex AI, затем Groq как резерв."""
    if YANDEX_API_KEY and YANDEX_FOLDER_ID:
        suggestion = await yandex_categorize(description, cats)
        if suggestion:
            return suggestion
    if GROQ_API_KEY:
        return await groq_categorize(description, cats)
    return None

async def yandex_transcribe(audio: bytes):
    """Короткое Telegram OGG/Opus -> текст через Yandex SpeechKit."""
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as s:
            async with s.post(
                    "https://stt.api.cloud.yandex.net/speech/v1/stt:recognize",
                    headers={"Authorization": f"Api-Key {YANDEX_API_KEY}"},
                    params={"lang": "ru-RU", "format": "oggopus", "rawResults": "false"},
                    data=audio) as r:
                data = await r.json(content_type=None)
                if r.status != 200:
                    log.warning("yandex voice HTTP %s: %s", r.status, data)
                    return None
        return str(data.get("result", "")).strip() or None
    except Exception as e:
        log.warning("yandex voice error: %s", e)
        return None

async def groq_transcribe(audio: bytes):
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as s:
            form = aiohttp.FormData()
            form.add_field("file", audio, filename="voice.ogg", content_type="audio/ogg")
            form.add_field("model", GROQ_WHISPER_MODEL)
            form.add_field("language", "ru")
            form.add_field("prompt", "Русская диктовка расходов и доходов. Примеры: «кофе 5,50», «продукты 34», «зарплата 2000», «кэшбэк 50».")
            async with s.post("https://api.groq.com/openai/v1/audio/transcriptions",
                              headers={"Authorization": f"Bearer {GROQ_API_KEY}"}, data=form) as r:
                data = await r.json(content_type=None)
                if r.status != 200:
                    log.warning("groq voice HTTP %s: %s", r.status, data)
                    return None
        return str(data.get("text", "")).strip() or None
    except Exception as e:
        log.warning("groq voice error: %s", e)
        return None

async def transcribe_voice(audio: bytes, yandex_allowed: bool = True):
    """Yandex SpeechKit -> Groq Whisper; None, если распознать не удалось."""
    if yandex_allowed and YANDEX_API_KEY and YANDEX_FOLDER_ID:
        text = await yandex_transcribe(audio)
        if text:
            return text
    if GROQ_API_KEY:
        return await groq_transcribe(audio)
    return None

# ---------------------------------------------------------------- клавиатуры

def main_menu_kb():
    return ReplyKeyboardMarkup(keyboard=[
        [KeyboardButton(text="➕ Трата"), KeyboardButton(text="💰 Доход")],
        [KeyboardButton(text="💳 Баланс"), KeyboardButton(text="📊 Статистика")],
        [KeyboardButton(text="🏦 Накопления"), KeyboardButton(text="🎯 Бюджеты")],
        [KeyboardButton(text="📑 Excel"), KeyboardButton(text="⚙️ Ещё")],
    ], resize_keyboard=True)

def extra_kb(digest_on: bool):
    b = InlineKeyboardBuilder()
    b.button(text="💼 Настроить зарплату", callback_data="salary:start")
    b.button(text=("🔔 Дайджест: вкл" if digest_on else "🔕 Дайджест: выкл"),
             callback_data="digest:toggle")
    b.button(text="💱 Сменить валюту", callback_data="more:currency")
    b.adjust(1)
    return b.as_markup()

def balance_kb():
    b = InlineKeyboardBuilder()
    b.button(text="💰 Внести поступление", callback_data="income:add")
    b.button(text="✏️ Изменить начальный баланс", callback_data="balance:set")
    b.button(text="📊 Статистика за месяц", callback_data="stats:month")
    b.adjust(1)
    return b.as_markup()

def savings_home_kb():
    b = InlineKeyboardBuilder()
    b.button(text="➕ Пополнить", callback_data="savings:add")
    b.button(text="➖ Снять", callback_data="savings:withdraw")
    b.button(text="🎯 Мои цели", callback_data="savings:goals")
    b.button(text="✨ Новая цель", callback_data="savings:goal_new")
    b.button(text="📊 Графики по валютам", callback_data="savings:charts")
    b.button(text="📑 Excel по накоплениям", callback_data="savings:excel")
    b.button(text="🕓 История операций", callback_data="savings:history")
    b.button(text="🔄 Обновить", callback_data="savings:home")
    b.adjust(2, 2, 2, 2)
    return b.as_markup()

def savings_goal_selection_kb(action: str, goals):
    b = InlineKeyboardBuilder()
    for goal in goals:
        amount = "0" if abs(goal["balance"]) < 1e-9 else f"{fmt(goal['balance'])} {CUR_SYMBOLS.get(goal['currency'], goal['currency'])}"
        b.button(text=f"{goal['emoji']} {goal['name']} · {amount}",
                 callback_data=f"savgoal:{action}:{goal['id']}")
    b.button(text="📦 Без цели", callback_data=f"savgoal:{action}:0")
    b.button(text="✨ Создать новую цель", callback_data="savings:goal_new")
    b.button(text="↩️ Назад", callback_data="savings:home")
    b.adjust(1)
    return b.as_markup()

def savings_goal_currency_kb():
    b = InlineKeyboardBuilder()
    for cur in CURRENCIES:
        b.button(text=f"{cur} {CUR_SYMBOLS[cur]}", callback_data=f"savgoalnew:{cur}")
    b.button(text="↩️ Назад", callback_data="savings:home")
    b.adjust(3)
    return b.as_markup()

def savings_goal_actions_kb(goal_id: int):
    b = InlineKeyboardBuilder()
    b.button(text="➕ Пополнить", callback_data=f"savgoal:deposit:{goal_id}")
    b.button(text="➖ Снять", callback_data=f"savgoal:withdraw:{goal_id}")
    b.button(text="↩️ К накоплениям", callback_data="savings:home")
    b.adjust(2, 1)
    return b.as_markup()

def savings_currency_kb(action: str):
    b = InlineKeyboardBuilder()
    for cur in CURRENCIES:
        b.button(text=f"{cur} {CUR_SYMBOLS[cur]}", callback_data=f"savcur:{action}:{cur}")
    b.button(text="↩️ Назад", callback_data="savings:home")
    b.adjust(3)
    return b.as_markup()

def initial_balance_skip_kb():
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="Пропустить, начать с 0", callback_data="balance:skip")]])

def stats_nav_kb(code: str):
    b = InlineKeyboardBuilder()
    b.button(text="📑 Excel за этот период", callback_data=f"excel:{code}")
    b.button(text="🔄 Другой период", callback_data="periods")
    b.adjust(1)
    return b.as_markup()

def currency_kb():
    b = InlineKeyboardBuilder()
    for c in CURRENCIES:
        b.button(text=f"{c} {CUR_SYMBOLS[c]}", callback_data=f"cur:{c}")
    b.adjust(3)
    return b.as_markup()

def period_kb(prefix: str):
    b = InlineKeyboardBuilder()
    for text, code in [("Сегодня", "today"), ("Неделя", "week"), ("Этот месяц", "month"),
                       ("Прошлый месяц", "prevmonth"), ("Год", "year"), ("Всё время", "all")]:
        b.button(text=text, callback_data=f"{prefix}:{code}")
    b.adjust(3)
    return b.as_markup()

def categories_kb(prefix: str, cats, extra=None):
    b = InlineKeyboardBuilder()
    for cat_id, name, emoji in cats:
        b.button(text=f"{emoji} {name}", callback_data=f"{prefix}:{cat_id}")
    if extra:
        for text, data in extra:
            b.button(text=text, callback_data=data)
    b.adjust(2)
    return b.as_markup()

def confirm_kb(tx_id: int):
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Верно", callback_data=f"txok:{tx_id}"),
        InlineKeyboardButton(text="🔁 Категория", callback_data=f"txcat:{tx_id}"),
        InlineKeyboardButton(text="🗑 Удалить", callback_data=f"txdel:{tx_id}")]])

RU_MONTHS = ["", "Январь", "Февраль", "Март", "Апрель", "Май", "Июнь", "Июль",
             "Август", "Сентябрь", "Октябрь", "Ноябрь", "Декабрь"]

def period_range(code: str, tz: ZoneInfo):
    """(start_utc, end_utc, days, title) в UTC ISO."""
    now = datetime.now(tz)
    start_day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if code == "today":
        start, end, title = start_day, start_day + timedelta(days=1), "сегодня"
    elif code == "week":
        start, end, title = start_day - timedelta(days=now.weekday()), start_day + timedelta(days=1), "эту неделю"
    elif code == "month":
        start = start_day.replace(day=1)
        end = (start + timedelta(days=32)).replace(day=1)
        title = f"{RU_MONTHS[now.month]} {now.year}"
    elif code == "prevmonth":
        end = start_day.replace(day=1)
        start = (end - timedelta(days=1)).replace(day=1)
        title = f"{RU_MONTHS[(end - timedelta(days=1)).month]} {(end - timedelta(days=1)).year}"
    elif code == "year":
        start, end, title = start_day.replace(month=1, day=1), start_day + timedelta(days=1), f"{now.year} год"
    else:
        start, end, title = datetime(2000, 1, 1, tzinfo=tz), start_day + timedelta(days=1), "всё время"
    days = max(1, (min(end, start_day + timedelta(days=1)) - start).days)
    return start.astimezone(timezone.utc).isoformat(), end.astimezone(timezone.utc).isoformat(), days, title

# ---------------------------------------------------------------- статистика (данные)

async def fetch_tx(user_id, start, end, tx_type="expense"):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("""SELECT t.id, t.amount, t.currency, t.amount_base, t.base_currency,
                                         t.description, t.created_at, c.name, c.emoji, t.source, t.type
                                  FROM transactions t LEFT JOIN categories c ON c.id=t.category_id
                                  WHERE t.user_id=? AND t.type=? AND t.created_at>=? AND t.created_at<?
                                  ORDER BY t.created_at DESC""", (user_id, tx_type, start, end))
        return await cur.fetchall()

def by_category(rows):
    agg = {}
    for r in rows:
        key = (r[7] or "Прочее", r[8] or "📦")
        agg[key] = agg.get(key, 0) + r[3]
    return sorted(agg.items(), key=lambda kv: kv[1], reverse=True)

def fmt(n):
    return f"{n:,.2f}".replace(",", " ").replace(".00", "")

async def stats_text(user_id, code):
    user = await get_user(user_id)
    tz = ZoneInfo(user[2] or DEFAULT_TZ)
    start, end, days, title = period_range(code, tz)
    base = user[1]
    sym = CUR_SYMBOLS.get(base, base)
    rows = await fetch_tx(user_id, start, end)
    incomes = await fetch_tx(user_id, start, end, "income")
    total = sum(r[3] for r in rows)
    inc_total = sum(r[3] for r in incomes)
    lines = [f"📊 <b>Статистика за {title}</b>", ""]
    if not rows and not incomes:
        return "Пока нет операций за этот период.", None, rows
    lines.append(f"💸 Расходы: <b>{fmt(total)} {sym}</b>")
    if incomes:
        lines.append(f"💰 Доходы: <b>{fmt(inc_total)} {sym}</b>")
        lines.append(f"⚖️ Баланс: <b>{fmt(inc_total - total)} {sym}</b>")
    if rows:
        lines.append(f"📅 В среднем в день: {fmt(total / days)} {sym}")
        lines.append("")
        for (name, emoji), s in by_category(rows):
            lines.append(f"{emoji} {name}: {fmt(s)} {sym} ({s / total * 100:.0f}%)")
        lines.append("")
        lines.append("🔝 Крупные траты:")
        for r in sorted(rows, key=lambda r: r[3], reverse=True)[:5]:
            d = datetime.fromisoformat(r[6]).astimezone(tz).strftime("%d.%m")
            lines.append(f"• {d} — {r[5]}: {fmt(r[3])} {sym}")
    # сравнение с прошлым периодом
    if code in ("month", "week"):
        prev = "prevmonth" if code == "month" else None
        if prev:
            ps, pe, _, _ = period_range(prev, tz)
        else:
            ps = (datetime.fromisoformat(start) - timedelta(days=7)).isoformat()
            pe = start
        prev_total = sum(r[3] for r in await fetch_tx(user_id, ps, pe))
        if prev_total > 0:
            diff = (total - prev_total) / prev_total * 100
            arrow = "📈" if diff > 0 else "📉"
            lines.append("")
            lines.append(f"{arrow} К прошлому периоду: {diff:+.0f}%")
    return "\n".join(lines), rows, rows

def pie_chart(rows, title):
    data = by_category(rows)
    if not data:
        return None
    top, rest = data[:8], data[8:]
    labels = [n for (n, e), _ in top]
    values = [v for _, v in top]
    if rest:
        labels.append("Остальное")
        values.append(sum(v for _, v in rest))
    fig, ax = plt.subplots(figsize=(7, 7))
    ax.pie(values, labels=labels, autopct="%1.0f%%", startangle=140,
           textprops={"fontsize": 11})
    ax.set_title(f"Расходы по категориям — {title}", fontsize=14)
    buf = io.BytesIO()
    fig.savefig(buf, format="png", bbox_inches="tight", dpi=130)
    plt.close(fig)
    buf.seek(0)
    return buf.read()

def daily_chart(rows, tz):
    if not rows:
        return None
    per_day = {}
    for r in rows:
        d = datetime.fromisoformat(r[6]).astimezone(tz).strftime("%d.%m")
        per_day[d] = per_day.get(d, 0) + r[3]
    days = sorted(per_day, key=lambda d: datetime.strptime(d, "%d.%m"))
    fig, ax = plt.subplots(figsize=(9, 4.5))
    ax.bar(days, [per_day[d] for d in days], color="#4C9AFF")
    ax.set_title("Расходы по дням")
    ax.tick_params(axis="x", rotation=60, labelsize=8)
    ax.grid(axis="y", alpha=0.3)
    buf = io.BytesIO()
    fig.savefig(buf, format="png", bbox_inches="tight", dpi=130)
    plt.close(fig)
    buf.seek(0)
    return buf.read()

# ---------------------------------------------------------------- текущий баланс

async def get_balance(user_id: int):
    """Стартовая сумма + все доходы - все расходы, в основной валюте."""
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT base_currency, COALESCE(initial_balance, 0) FROM users WHERE user_id=?",
                               (user_id,))
        row = await cur.fetchone()
        base, initial = row if row else (None, 0)
        cur = await db.execute("""SELECT type, COALESCE(SUM(amount_base), 0)
                                  FROM transactions WHERE user_id=? GROUP BY type""", (user_id,))
        totals = dict(await cur.fetchall())
    income = totals.get("income", 0)
    expense = totals.get("expense", 0)
    return {"base": base, "initial": initial, "income": income,
            "expense": expense, "current": initial + income - expense}

async def balance_text(user_id: int):
    b = await get_balance(user_id)
    sym = CUR_SYMBOLS.get(b["base"], b["base"] or "")
    return (f"💳 <b>Сейчас у тебя: {fmt(b['current'])} {sym}</b>\n\n"
            f"🏁 Начальный баланс: {fmt(b['initial'])} {sym}\n"
            f"💰 Всего поступлений: +{fmt(b['income'])} {sym}\n"
            f"💸 Всего расходов: −{fmt(b['expense'])} {sym}\n\n"
            "Остаток = начальный баланс + доходы − расходы.")

# ---------------------------------------------------------------- накопления

async def fetch_savings(user_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("""SELECT id, type, amount, currency, description, created_at
                                  FROM savings_transactions WHERE user_id=?
                                  ORDER BY created_at, id""", (user_id,))
        return await cur.fetchall()

async def fetch_savings_detailed(user_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("""SELECT t.id, t.type, t.amount, t.currency, t.description,
                                         t.created_at, t.goal_id,
                                         COALESCE(g.name, 'Без цели'), COALESCE(g.emoji, '📦')
                                  FROM savings_transactions t
                                  LEFT JOIN savings_goals g ON g.id=t.goal_id AND g.user_id=t.user_id
                                  WHERE t.user_id=? ORDER BY t.created_at, t.id""", (user_id,))
        return await cur.fetchall()

async def get_savings_balances(user_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("""SELECT currency,
                                         COALESCE(SUM(CASE WHEN type='deposit' THEN amount ELSE 0 END), 0),
                                         COALESCE(SUM(CASE WHEN type='withdraw' THEN amount ELSE 0 END), 0)
                                  FROM savings_transactions WHERE user_id=?
                                  GROUP BY currency ORDER BY currency""", (user_id,))
        rows = await cur.fetchall()
    return [{"currency": cur, "deposited": deposited, "withdrawn": withdrawn,
             "balance": deposited - withdrawn} for cur, deposited, withdrawn in rows]

async def get_savings_goals(user_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("""SELECT g.id, g.name, g.emoji, g.currency,
                                         COALESCE(SUM(CASE WHEN t.type='deposit' THEN t.amount ELSE 0 END), 0),
                                         COALESCE(SUM(CASE WHEN t.type='withdraw' THEN t.amount ELSE 0 END), 0)
                                  FROM savings_goals g
                                  LEFT JOIN savings_transactions t
                                    ON t.goal_id=g.id AND t.user_id=g.user_id
                                  WHERE g.user_id=? GROUP BY g.id ORDER BY g.id""", (user_id,))
        rows = await cur.fetchall()
    return [{"id": goal_id, "name": name, "emoji": emoji, "currency": currency,
             "deposited": deposited, "withdrawn": withdrawn,
             "balance": deposited - withdrawn}
            for goal_id, name, emoji, currency, deposited, withdrawn in rows]

async def get_savings_goal(user_id: int, goal_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("""SELECT id, name, emoji, currency FROM savings_goals
                                  WHERE id=? AND user_id=?""", (goal_id, user_id))
        return await cur.fetchone()

async def create_savings_goal(user_id: int, name: str, emoji: str, currency: str):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("""INSERT INTO savings_goals(user_id,name,emoji,currency,created_at)
                                  VALUES(?,?,?,?,?)""",
                               (user_id, name, emoji, currency,
                                datetime.now(timezone.utc).isoformat()))
        await db.commit()
        return cur.lastrowid

async def savings_text(user_id: int):
    balances = await get_savings_balances(user_id)
    nonzero = [item for item in balances if abs(item["balance"]) > 1e-9]
    lines = ["🏦 <b>Мои накопления</b>", ""]
    if not nonzero:
        lines.append("<b>0</b>")
    else:
        lines.append("<b>Всего по валютам:</b>")
        for item in nonzero:
            cur = item["currency"]
            sym = CUR_SYMBOLS.get(cur, cur)
            lines.append(f"<b>{cur}: {fmt(item['balance'])} {sym}</b>")
        goals = await get_savings_goals(user_id)
        if goals:
            lines.extend(["", "🎯 <b>По целям:</b>"])
            for goal in goals:
                if abs(goal["balance"]) < 1e-9:
                    amount = "0"
                else:
                    sym = CUR_SYMBOLS.get(goal["currency"], goal["currency"])
                    amount = f"{fmt(goal['balance'])} {sym}"
                lines.append(f"{goal['emoji']} {goal['name']}: <b>{amount}</b>")
    lines.extend(["", "Нажми «➕ Пополнить» — я спрошу, к какой цели добавить деньги.",
                  "Пополнения и снятия не меняют основной баланс."])
    return "\n".join(lines)

def parse_savings_entry(text: str):
    match = re.fullmatch(r"\s*(\d+(?:[.,]\d{1,2})?)(?:\s+(.+?))?\s*", text or "")
    if not match:
        return None
    amount = float(match.group(1).replace(",", "."))
    if amount <= 0:
        return None
    return amount, (match.group(2) or "").strip()[:120]

async def save_savings(user_id: int, action: str, amount: float,
                       currency: str, description: str, goal_id: int | None = None):
    """Атомарно меняет остаток конкретной цели либо накоплений без цели."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("BEGIN IMMEDIATE")
        if goal_id is not None:
            cur = await db.execute("""SELECT currency FROM savings_goals
                                      WHERE id=? AND user_id=?""", (goal_id, user_id))
            goal = await cur.fetchone()
            if not goal or goal[0] != currency:
                await db.rollback()
                raise ValueError("Цель накоплений не найдена или валюта не совпадает")
            goal_where, goal_params = "goal_id=?", (goal_id,)
        else:
            goal_where, goal_params = "goal_id IS NULL", ()
        cur = await db.execute(f"""SELECT COALESCE(SUM(CASE WHEN type='deposit' THEN amount
                                                                  ELSE -amount END), 0)
                                  FROM savings_transactions
                                  WHERE user_id=? AND currency=? AND {goal_where}""",
                               (user_id, currency, *goal_params))
        balance = (await cur.fetchone())[0]
        if action == "withdraw" and amount > balance + 1e-9:
            await db.rollback()
            return None, balance
        cur = await db.execute("""INSERT INTO savings_transactions(user_id,type,amount,currency,
                                                                     description,created_at,goal_id)
                                  VALUES(?,?,?,?,?,?,?)""",
                               (user_id, action, amount, currency, description,
                                datetime.now(timezone.utc).isoformat(), goal_id))
        savings_id = cur.lastrowid
        new_balance = balance + amount if action == "deposit" else balance - amount
        await db.commit()
    return savings_id, new_balance

async def savings_currency_chart(balances, base: str):
    values, labels, missing = [], [], set()
    for item in balances:
        original = item["balance"]
        if original <= 0:
            continue
        cur = item["currency"]
        converted, rate = await convert(original, cur, base)
        if rate is None:
            missing.add(cur)
            continue
        values.append(converted)
        labels.append(f"{cur}: {fmt(original)} {CUR_SYMBOLS.get(cur, cur)}")
    if not values or sum(values) <= 0:
        return None, missing
    fig, ax = plt.subplots(figsize=(7, 7))
    ax.pie(values, labels=labels, autopct="%1.0f%%", startangle=140,
           textprops={"fontsize": 11})
    ax.set_title(f"Структура накоплений (эквивалент в {base})", fontsize=14)
    buf = io.BytesIO()
    fig.savefig(buf, format="png", bbox_inches="tight", dpi=130)
    plt.close(fig)
    buf.seek(0)
    return buf.read(), missing

async def savings_dynamics_chart(rows, tz: ZoneInfo, base: str):
    converted, missing = [], set()
    rate_cache = {}
    for row in rows:
        cur = row[3]
        if cur not in rate_cache:
            _, rate_cache[cur] = await convert(1, cur, base)
        rate = rate_cache[cur]
        if rate is None:
            missing.add(cur)
            continue
        converted.append((row[1], row[2] * rate, row[5]))
    if not converted:
        return None, missing
    per_day = {}
    for action, amount, created in converted:
        day = datetime.fromisoformat(created).astimezone(tz).date()
        per_day[day] = per_day.get(day, 0) + (amount if action == "deposit" else -amount)
    days = sorted(per_day)
    totals, running = [], 0
    for day in days:
        running += per_day[day]
        totals.append(running)
    fig, ax = plt.subplots(figsize=(9, 4.5))
    ax.plot(days, totals, color="#2E9D67", marker="o", linewidth=2)
    ax.fill_between(days, totals, color="#2E9D67", alpha=0.12)
    ax.axhline(0, color="#777777", linewidth=0.8)
    ax.set_title(f"Динамика накоплений (эквивалент в {base})")
    ax.set_ylabel(base)
    ax.grid(alpha=0.25)
    fig.autofmt_xdate()
    buf = io.BytesIO()
    fig.savefig(buf, format="png", bbox_inches="tight", dpi=130)
    plt.close(fig)
    buf.seek(0)
    return buf.read(), missing

# ---------------------------------------------------------------- Excel

async def build_excel(user_id, start, end, title):
    user = await get_user(user_id)
    base = user[1]
    tz = ZoneInfo(user[2] or DEFAULT_TZ)
    expenses = await fetch_tx(user_id, start, end)
    incomes = await fetch_tx(user_id, start, end, "income")
    wb = Workbook()
    head_fill = PatternFill("solid", fgColor="DDEBF7")

    ws = wb.active
    ws.title = "Операции"
    ws.append(["Дата", "Время", "Тип", "Описание", "Категория", "Сумма", "Валюта",
               f"Сумма в {base}", "Источник"])
    for c in ws[1]:
        c.font = Font(bold=True)
        c.fill = head_fill
    for r in incomes + expenses:
        dt = datetime.fromisoformat(r[6]).astimezone(tz)
        ws.append([dt.strftime("%d.%m.%Y"), dt.strftime("%H:%M"),
                   "Доход" if r[10] == "income" else "Расход", r[5], r[7] or "Прочее",
                   r[1], r[2], r[3], {"voice": "Голос", "recurring": "Авто"}.get(r[9], "Текст")])
    for col, w in zip("ABCDEFGHI", [12, 8, 8, 40, 22, 10, 8, 14, 10]):
        ws.column_dimensions[col].width = w

    ws2 = wb.create_sheet("Сводка по категориям")
    ws2.append(["Категория", "Сумма", "% от расходов"])
    for c in ws2[1]:
        c.font = Font(bold=True)
        c.fill = head_fill
    total = sum(r[3] for r in expenses)
    for (name, emoji), s in by_category(expenses):
        ws2.append([f"{emoji} {name}", round(s, 2), round(s / total * 100, 1) if total else 0])
    ws2.append(["ИТОГО расходы", round(total, 2), 100 if total else 0])
    ws2.append(["ИТОГО доходы", round(sum(r[3] for r in incomes), 2), ""])
    ws2.column_dimensions["A"].width = 28
    ws2.column_dimensions["B"].width = 14
    ws2.column_dimensions["C"].width = 14

    ws3 = wb.create_sheet("По месяцам")
    ws3.append(["Месяц", "Расходы", "Доходы", "Баланс"])
    for c in ws3[1]:
        c.font = Font(bold=True)
        c.fill = head_fill
    monthly = {}
    for r in expenses + incomes:
        key = datetime.fromisoformat(r[6]).astimezone(tz).strftime("%Y-%m")
        slot = monthly.setdefault(key, [0.0, 0.0])
        slot[0 if r[10] == "expense" else 1] += r[3]
    for key in sorted(monthly):
        e, i = monthly[key]
        ws3.append([key, round(e, 2), round(i, 2), round(i - e, 2)])
    for col in "ABCD":
        ws3.column_dimensions[col].width = 14

    balance = await get_balance(user_id)
    ws4 = wb.create_sheet("Баланс")
    ws4.append(["Показатель", f"Сумма в {base}"])
    for c in ws4[1]:
        c.font = Font(bold=True)
        c.fill = head_fill
    ws4.append(["Начальный баланс", round(balance["initial"], 2)])
    ws4.append(["Все поступления", round(balance["income"], 2)])
    ws4.append(["Все расходы", round(balance["expense"], 2)])
    ws4.append(["Текущий остаток", round(balance["current"], 2)])
    ws4.column_dimensions["A"].width = 28
    ws4.column_dimensions["B"].width = 18

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf.read(), f"expenses_{title}.xlsx".replace(" ", "_")

async def build_savings_excel(user_id: int):
    user = await get_user(user_id)
    tz = ZoneInfo(user[2] or DEFAULT_TZ)
    rows = await fetch_savings_detailed(user_id)
    balances = await get_savings_balances(user_id)
    wb = Workbook()
    head_fill = PatternFill("solid", fgColor="E2F0D9")

    ws = wb.active
    ws.title = "Операции накоплений"
    ws.append(["№", "Дата", "Время", "Тип", "Цель", "Описание", "Сумма", "Валюта",
               "Остаток после операции"])
    for cell in ws[1]:
        cell.font = Font(bold=True)
        cell.fill = head_fill
    running = {}
    for row in rows:
        savings_id, action, amount, cur, description, created, goal_id, goal_name, goal_emoji = row
        key = (goal_id, cur)
        running[key] = running.get(key, 0) + (amount if action == "deposit" else -amount)
        dt = datetime.fromisoformat(created).astimezone(tz)
        ws.append([savings_id, dt.strftime("%d.%m.%Y"), dt.strftime("%H:%M"),
                   "Пополнение" if action == "deposit" else "Снятие",
                   f"{goal_emoji} {goal_name}", description,
                   round(amount, 2), cur, round(running[key], 2)])
    for col, width in zip("ABCDEFGHI", [8, 12, 9, 14, 24, 36, 14, 10, 24]):
        ws.column_dimensions[col].width = width
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions

    ws2 = wb.create_sheet("По валютам")
    ws2.append(["Валюта", "Всего пополнено", "Всего снято", "Текущий остаток"])
    for cell in ws2[1]:
        cell.font = Font(bold=True)
        cell.fill = head_fill
    for item in balances:
        ws2.append([item["currency"], round(item["deposited"], 2),
                    round(item["withdrawn"], 2), round(item["balance"], 2)])
    for col, width in zip("ABCD", [12, 20, 18, 20]):
        ws2.column_dimensions[col].width = width

    ws3 = wb.create_sheet("По месяцам")
    ws3.append(["Месяц", "Валюта", "Пополнено", "Снято", "Изменение"])
    for cell in ws3[1]:
        cell.font = Font(bold=True)
        cell.fill = head_fill
    monthly = {}
    for _, action, amount, cur, _, created, *_ in rows:
        month = datetime.fromisoformat(created).astimezone(tz).strftime("%Y-%m")
        slot = monthly.setdefault((month, cur), [0.0, 0.0])
        slot[0 if action == "deposit" else 1] += amount
    for (month, cur), (deposited, withdrawn) in sorted(monthly.items()):
        ws3.append([month, cur, round(deposited, 2), round(withdrawn, 2),
                    round(deposited - withdrawn, 2)])
    for col, width in zip("ABCDE", [12, 12, 16, 16, 16]):
        ws3.column_dimensions[col].width = width

    ws4 = wb.create_sheet("По целям")
    ws4.append(["Цель", "Валюта", "Пополнено", "Снято", "Текущий остаток"])
    for cell in ws4[1]:
        cell.font = Font(bold=True)
        cell.fill = head_fill
    by_goal = {}
    for _, action, amount, cur, _, _, goal_id, goal_name, goal_emoji in rows:
        key = (goal_id, goal_name, goal_emoji, cur)
        slot = by_goal.setdefault(key, [0.0, 0.0])
        slot[0 if action == "deposit" else 1] += amount
    for (_, goal_name, goal_emoji, cur), (deposited, withdrawn) in sorted(
            by_goal.items(), key=lambda item: (item[0][1], item[0][3])):
        ws4.append([f"{goal_emoji} {goal_name}", cur, round(deposited, 2),
                    round(withdrawn, 2), round(deposited - withdrawn, 2)])
    for col, width in zip("ABCDE", [28, 12, 16, 16, 20]):
        ws4.column_dimensions[col].width = width

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    filename = f"savings_{datetime.now(tz).strftime('%Y-%m-%d')}.xlsx"
    return buf.read(), filename

# ---------------------------------------------------------------- хендлеры

router = Router()
bot = Bot(BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML)) if BOT_TOKEN else None

class Form(StatesGroup):
    edit_amount = State()
    budget_amount = State()
    add_category = State()
    salary_amount = State()
    salary_day = State()
    salary_custom = State()
    initial_balance = State()
    quick_income = State()
    savings_amount = State()
    savings_goal_name = State()

HELP = (
    "💵 <b>Просто напиши трату</b>: «кофе 5,50», «заправка 60», «такси 12$».\n"
    "Доход — кнопкой «💰 Доход» или сообщением: «+2000 зарплата».\n"
    "Голосовые тоже понимаю (если настроен Yandex SpeechKit или Groq).\n\n"
    "Кнопки внизу экрана — главное меню.\n\n"
    "💳 /balance — текущий остаток и стартовый баланс\n"
    "🏦 /savings — накопления: валюты, пополнение, снятие, графики и Excel\n"
    "💰 /income — внести поступление денег\n"
    "📊 /stats — статистика и диаграммы\n"
    "📑 /excel — выгрузка в Excel\n"
    "🕓 /last — последние операции (изменить/удалить)\n"
    "↩️ /undo — отменить последнюю операцию\n"
    "🔎 /find кофе — поиск трат по слову\n"
    "🗂 /categories — категории\n"
    "🎯 /budget — лимиты на месяц\n"
    "🔁 /recurring — регулярные траты\n"
    "💼 /salary — зарплата: спрошу каждый месяц\n"
    "💱 /currency — сменить валюту\n"
    "❓ /help — эта справка")

async def ask_initial_balance(m: Message):
    await m.answer("Сколько денег у тебя сейчас? 💵\n\n"
                   "Введи общую сумму одним числом, например: <b>350</b> или <b>1250,50</b>.\n"
                   "Это будет начальный баланс. Дальше я сам буду прибавлять доходы и вычитать траты.",
                   reply_markup=initial_balance_skip_kb())

@router.message(CommandStart())
async def cmd_start(m: Message, state: FSMContext):
    await ensure_user(m.from_user.id, m.from_user.username)
    user = await get_user(m.from_user.id)
    if not user[1]:
        await m.answer("Привет! Я буду вести твои расходы и доходы 💸\n\nСначала выбери основную валюту — "
                       "я её запомню, сменить можно в любой момент командой /currency.",
                       reply_markup=currency_kb())
    elif user[3] is None:
        await state.set_state(Form.initial_balance)
        await ask_initial_balance(m)
    else:
        await m.answer(f"С возвращением! Валюта: <b>{user[1]}</b>.\n\n{HELP}",
                       reply_markup=main_menu_kb())

@router.message(Command("menu"))
async def cmd_menu(m: Message):
    await m.answer("Главное меню 👇", reply_markup=main_menu_kb())

@router.message(Command("help"))
async def cmd_help(m: Message):
    await m.answer(HELP)

@router.message(Command("currency"))
async def cmd_currency(m: Message):
    await ensure_user(m.from_user.id, m.from_user.username)
    await m.answer("Выбери основную валюту:", reply_markup=currency_kb())

@router.callback_query(F.data.startswith("cur:"))
async def cb_currency(cq: CallbackQuery, state: FSMContext):
    cur = cq.data.split(":")[1]
    await set_currency(cq.from_user.id, cur)
    await cq.message.edit_text(f"Готово! Основная валюта: <b>{cur} {CUR_SYMBOLS[cur]}</b> ✅")
    user = await get_user(cq.from_user.id)
    if user[3] is None:
        await state.set_state(Form.initial_balance)
        await ask_initial_balance(cq.message)
    else:
        await cq.message.answer(HELP, reply_markup=main_menu_kb())
    await cq.answer()

# ---------------- начальный и текущий баланс

@router.message(Form.initial_balance)
async def on_initial_balance(m: Message, state: FSMContext):
    try:
        amount = float(m.text.strip().replace(",", "."))
        if amount < 0:
            raise ValueError
    except (ValueError, AttributeError):
        await m.answer("Введи сумму одним числом, например 350 или 1250,50. Можно ввести 0.")
        return
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE users SET initial_balance=? WHERE user_id=?",
                         (amount, m.from_user.id))
        await db.commit()
    await state.clear()
    await m.answer(f"✅ Начальный баланс сохранён: <b>{fmt(amount)}</b>.\n"
                   "Теперь вноси траты и поступления — остаток будет считаться автоматически.",
                   reply_markup=main_menu_kb())
    await m.answer(await balance_text(m.from_user.id), reply_markup=balance_kb())

@router.callback_query(F.data == "balance:skip")
async def cb_balance_skip(cq: CallbackQuery, state: FSMContext):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE users SET initial_balance=0 WHERE user_id=?", (cq.from_user.id,))
        await db.commit()
    await state.clear()
    await cq.message.edit_text("Начальный баланс установлен: 0. Его можно изменить в разделе «💳 Баланс».")
    await cq.message.answer(HELP, reply_markup=main_menu_kb())
    await cq.answer()

@router.message(Command("balance"))
@router.message(F.text == "💳 Баланс")
async def menu_balance(m: Message, state: FSMContext):
    await ensure_user(m.from_user.id, m.from_user.username)
    user = await get_user(m.from_user.id)
    if not user[1]:
        await m.answer("Сначала выбери валюту:", reply_markup=currency_kb())
        return
    if user[3] is None:
        await state.set_state(Form.initial_balance)
        await ask_initial_balance(m)
        return
    await m.answer(await balance_text(m.from_user.id), reply_markup=balance_kb())

@router.callback_query(F.data == "balance:set")
async def cb_balance_set(cq: CallbackQuery, state: FSMContext):
    await state.set_state(Form.initial_balance)
    await cq.message.answer("Введи новый начальный баланс одним числом.\n"
                            "Уже записанные доходы и расходы останутся без изменений.")
    await cq.answer()

# ---------------- накопления

async def send_savings_charts(m: Message, user_id: int):
    """Сразу показывает обе диаграммы; валюты объединяются по текущему эквиваленту."""
    user = await get_user(user_id)
    if not user or not user[1]:
        return
    rows = await fetch_savings(user_id)
    balances = await get_savings_balances(user_id)
    if not rows or not any(item["balance"] > 0 for item in balances):
        return
    base, tz = user[1], ZoneInfo(user[2] or DEFAULT_TZ)
    pie, missing_pie = await savings_currency_chart(balances, base)
    dynamics, missing_dynamics = await savings_dynamics_chart(rows, tz, base)
    await m.answer(
        f"📊 <b>Накопления по валютам</b>\nВсе валюты уже на диаграммах. Для совмещения "
        f"используется эквивалент в {base} по текущим курсам; подписи и остатки — в исходных валютах.")
    if pie:
        await m.answer_photo(BufferedInputFile(pie, "savings_currencies.png"),
                             caption="Распределение накоплений по валютам")
    if dynamics:
        await m.answer_photo(BufferedInputFile(dynamics, "savings_dynamics.png"),
                             caption="Динамика накоплений с учётом пополнений и снятий")
    missing = missing_pie | missing_dynamics
    if missing:
        await m.answer("Не удалось получить курс для: " + ", ".join(sorted(missing)) +
                       ". Эти валюты не включены в диаграммы, но их остатки сохранены.")

async def show_savings_home(m: Message, user_id: int):
    await m.answer(await savings_text(user_id), reply_markup=savings_home_kb())
    await send_savings_charts(m, user_id)

@router.message(Command("savings"))
@router.message(F.text == "🏦 Накопления")
async def cmd_savings(m: Message, state: FSMContext):
    await state.clear()
    await ensure_user(m.from_user.id, m.from_user.username)
    await show_savings_home(m, m.from_user.id)

@router.callback_query(F.data == "savings:home")
async def cb_savings_home(cq: CallbackQuery, state: FSMContext):
    await state.clear()
    await cq.answer()
    await show_savings_home(cq.message, cq.from_user.id)

@router.callback_query(F.data.in_({"savings:add", "savings:withdraw"}))
async def cb_savings_action(cq: CallbackQuery, state: FSMContext):
    await state.clear()
    action = "deposit" if cq.data == "savings:add" else "withdraw"
    goals = await get_savings_goals(cq.from_user.id)
    title = "Куда добавить накопления?" if action == "deposit" else "Откуда снять накопления?"
    await cq.message.edit_text(f"🏦 <b>{title}</b>\nВыбери цель или «Без цели»:",
                               reply_markup=savings_goal_selection_kb(action, goals))
    await cq.answer()

@router.callback_query(F.data.startswith("savgoal:"))
async def cb_savings_goal_selected(cq: CallbackQuery, state: FSMContext):
    _, action, goal_raw = cq.data.split(":")
    goal_id = int(goal_raw)
    if action not in ("deposit", "withdraw"):
        await cq.answer("Неизвестное действие", show_alert=True)
        return
    if goal_id == 0:
        await state.clear()
        title = "пополнить" if action == "deposit" else "снять"
        await cq.message.edit_text(f"🏦 В какой валюте хочешь {title} накопления без цели?",
                                   reply_markup=savings_currency_kb(action))
        await cq.answer()
        return
    goal = await get_savings_goal(cq.from_user.id, goal_id)
    if not goal:
        await cq.answer("Цель не найдена", show_alert=True)
        return
    _, name, emoji, currency = goal
    await state.clear()
    await state.update_data(savings_action=action, savings_currency=currency,
                            savings_goal_id=goal_id, savings_goal_name=name,
                            savings_goal_emoji=emoji)
    await state.set_state(Form.savings_amount)
    example = "100 На отпуск" if action == "deposit" else "30 Снял на покупки"
    verb = "пополнения" if action == "deposit" else "снятия"
    await cq.message.edit_text(
        f"{emoji} <b>{name}</b> · {currency}\nВведи сумму {verb} и, если хочешь, комментарий.\n"
        f"Например: <code>{example}</code>")
    await cq.answer()

@router.callback_query(F.data == "savings:goals")
async def cb_savings_goals(cq: CallbackQuery):
    await cq.answer()
    goals = await get_savings_goals(cq.from_user.id)
    if not goals:
        b = InlineKeyboardBuilder()
        b.button(text="✨ Создать первую цель", callback_data="savings:goal_new")
        b.button(text="↩️ Назад", callback_data="savings:home")
        b.adjust(1)
        await cq.message.answer("Целей пока нет. Создай причину копить: «Отпуск», «Машина», "
                                "«Подушка безопасности» — любую свою.", reply_markup=b.as_markup())
    else:
        for goal in goals:
            amount = "0" if abs(goal["balance"]) < 1e-9 else f"{fmt(goal['balance'])} {CUR_SYMBOLS.get(goal['currency'], goal['currency'])}"
            await cq.message.answer(
                f"{goal['emoji']} <b>{goal['name']}</b>\nОстаток: <b>{amount}</b>\n"
                f"Пополнено: {fmt(goal['deposited'])} · Снято: {fmt(goal['withdrawn'])}",
                reply_markup=savings_goal_actions_kb(goal["id"]))

@router.callback_query(F.data == "savings:goal_new")
async def cb_savings_goal_new(cq: CallbackQuery, state: FSMContext):
    await state.clear()
    await state.set_state(Form.savings_goal_name)
    await cq.message.edit_text("✨ <b>Новая цель накоплений</b>\n\n"
                               "Напиши, для чего копишь. Например: <code>🏖 Отпуск</code>, "
                               "<code>🚗 Машина</code> или просто <code>Подушка безопасности</code>.")
    await cq.answer()

@router.message(Form.savings_goal_name, F.text)
async def on_savings_goal_name(m: Message, state: FSMContext):
    raw = re.sub(r"[<>]", "", m.text.strip())
    parts = raw.split(maxsplit=1)
    if len(parts) == 2 and not parts[0].isalnum():
        emoji, name = parts[0], parts[1]
    else:
        emoji, name = "🎯", raw
    name = name.strip()[:60]
    if not name:
        await m.answer("Напиши название цели, например: «Отпуск».")
        return
    await state.update_data(goal_name=name, goal_emoji=emoji)
    await m.answer(f"{emoji} <b>{name}</b>\nТеперь выбери валюту этой цели:",
                   reply_markup=savings_goal_currency_kb())

@router.callback_query(F.data.startswith("savgoalnew:"))
async def cb_savings_goal_new_currency(cq: CallbackQuery, state: FSMContext):
    currency = cq.data.split(":")[1]
    data = await state.get_data()
    if currency not in CURRENCIES or not data.get("goal_name"):
        await state.clear()
        await cq.answer("Не удалось создать цель, попробуй ещё раз", show_alert=True)
        return
    goal_id = await create_savings_goal(cq.from_user.id, data["goal_name"],
                                        data["goal_emoji"], currency)
    await state.clear()
    await cq.message.edit_text(
        f"✅ Цель создана: {data['goal_emoji']} <b>{data['goal_name']}</b> · {currency}\n"
        "Можешь сразу пополнить её.", reply_markup=savings_goal_actions_kb(goal_id))
    await cq.answer()

@router.callback_query(F.data.startswith("savcur:"))
async def cb_savings_currency(cq: CallbackQuery, state: FSMContext):
    _, action, currency = cq.data.split(":")
    if action not in ("deposit", "withdraw") or currency not in CURRENCIES:
        await cq.answer("Неизвестная валюта", show_alert=True)
        return
    await state.update_data(savings_action=action, savings_currency=currency,
                            savings_goal_id=None, savings_goal_name="Без цели",
                            savings_goal_emoji="📦")
    await state.set_state(Form.savings_amount)
    example = "100 На отпуск" if action == "deposit" else "30 Снял на покупки"
    verb = "пополнения" if action == "deposit" else "снятия"
    await cq.message.edit_text(
        f"🏦 Валюта: <b>{currency}</b>.\nВведи сумму {verb} и, если хочешь, комментарий.\n"
        f"Например: <code>{example}</code>")
    await cq.answer()

@router.message(Form.savings_amount, F.text)
async def on_savings_amount(m: Message, state: FSMContext):
    data = await state.get_data()
    parsed = parse_savings_entry(m.text)
    if not parsed:
        await m.answer("Введи положительную сумму, например: <code>100</code> "
                       "или <code>100,50 На отпуск</code>.")
        return
    action = data.get("savings_action")
    currency = data.get("savings_currency")
    goal_id = data.get("savings_goal_id")
    if action not in ("deposit", "withdraw") or currency not in CURRENCIES:
        await state.clear()
        await m.answer("Не удалось восстановить операцию. Открой «🏦 Накопления» и попробуй ещё раз.")
        return
    goal_name = data.get("savings_goal_name", "Без цели")
    goal_emoji = data.get("savings_goal_emoji", "📦")
    if goal_id is not None:
        goal = await get_savings_goal(m.from_user.id, goal_id)
        if not goal or goal[3] != currency:
            await state.clear()
            await m.answer("Цель не найдена. Открой «🏦 Накопления» и выбери её ещё раз.")
            return
    amount, description = parsed
    description = description or ("Пополнение" if action == "deposit" else "Снятие")
    savings_id, balance = await save_savings(m.from_user.id, action, amount,
                                             currency, description, goal_id=goal_id)
    sym = CUR_SYMBOLS.get(currency, currency)
    if savings_id is None:
        available = "0" if abs(balance) < 1e-9 else f"{fmt(balance)} {sym}"
        await m.answer(f"Недостаточно средств в цели «{goal_name}»: доступно <b>{available}</b>.\n"
                       "Введи меньшую сумму или вернись через /savings.")
        return
    await state.clear()
    if action == "deposit":
        text = f"✅ Добавлено <b>{fmt(amount)} {sym}</b>"
    else:
        text = f"✅ Снято <b>{fmt(amount)} {sym}</b>"
    remaining = "0" if abs(balance) < 1e-9 else f"{fmt(balance)} {sym}"
    await m.answer(f"{text}\n{goal_emoji} Цель: <b>{goal_name}</b>\n📝 {description}\n"
                   f"🏦 Остаток цели: <b>{remaining}</b>", reply_markup=savings_home_kb())

@router.callback_query(F.data == "savings:history")
async def cb_savings_history(cq: CallbackQuery):
    rows = await fetch_savings_detailed(cq.from_user.id)
    if not rows:
        await cq.answer("Операций с накоплениями пока нет", show_alert=True)
        return
    user = await get_user(cq.from_user.id)
    tz = ZoneInfo((user[2] if user else None) or DEFAULT_TZ)
    lines = ["🕓 <b>Последние операции с накоплениями</b>", ""]
    for _, action, amount, cur, description, created, _, goal_name, goal_emoji in reversed(rows[-10:]):
        dt = datetime.fromisoformat(created).astimezone(tz).strftime("%d.%m.%Y %H:%M")
        sign = "+" if action == "deposit" else "−"
        lines.append(f"{dt} · {goal_emoji} {goal_name}\n{description}\n"
                     f"{sign}{fmt(amount)} {CUR_SYMBOLS.get(cur, cur)} ({cur})")
    await cq.message.answer("\n".join(lines), reply_markup=savings_home_kb())
    await cq.answer()

@router.callback_query(F.data == "savings:charts")
async def cb_savings_charts(cq: CallbackQuery):
    user = await get_user(cq.from_user.id)
    if not user or not user[1]:
        await cq.answer("Сначала выбери основную валюту через /currency", show_alert=True)
        return
    if not await fetch_savings(cq.from_user.id):
        await cq.answer("Сначала добавь хотя бы одно пополнение", show_alert=True)
        return
    await cq.answer("Готовлю графики…")
    await send_savings_charts(cq.message, cq.from_user.id)
    await cq.message.answer(await savings_text(cq.from_user.id), reply_markup=savings_home_kb())

@router.callback_query(F.data == "savings:excel")
async def cb_savings_excel(cq: CallbackQuery):
    if not await fetch_savings(cq.from_user.id):
        await cq.answer("Операций с накоплениями пока нет", show_alert=True)
        return
    await cq.answer("Готовлю Excel…")
    data, filename = await build_savings_excel(cq.from_user.id)
    await cq.message.answer_document(
        BufferedInputFile(data, filename),
        caption="📑 Накопления за всё время. Листы: Операции накоплений, По валютам, По месяцам, По целям.")

# ---------------- добавление операции

async def save_tx(user_id, op, source="text"):
    user = await get_user(user_id)
    base = user[1]
    amount_base, rate = await convert(op["amount"], op["currency"], base)
    if op["type"] == "income":
        cat_source = "income"
        async with aiosqlite.connect(DB_PATH) as db:
            cur = await db.execute("SELECT id FROM categories WHERE user_id=? AND name=?", (user_id, "Доход"))
            row = await cur.fetchone()
            if not row:
                cur = await db.execute("INSERT INTO categories(user_id, name, emoji) VALUES(?,?,?)",
                                       (user_id, *INCOME_CATEGORY))
                cat_id = cur.lastrowid
            else:
                cat_id = row[0]
            await db.commit()
    else:
        cat_id, cat_source = await categorize(user_id, op["description"])
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("""INSERT INTO transactions(user_id,type,amount,currency,amount_base,
                                  base_currency,category_id,description,created_at,source)
                                  VALUES(?,?,?,?,?,?,?,?,?,?)""",
                               (user_id, op["type"], op["amount"], op["currency"], amount_base,
                                base, cat_id, op["description"],
                                datetime.now(timezone.utc).isoformat(), source))
        tx_id = cur.lastrowid
        await db.commit()
    return tx_id, cat_id, amount_base, rate, cat_source

async def check_budget(m: Message, user_id, cat_id):
    user = await get_user(user_id)
    tz = ZoneInfo(user[2] or DEFAULT_TZ)
    start, end, _, _ = period_range("month", tz)
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT category_id, limit_amount FROM budgets WHERE user_id=?", (user_id,))
        budgets = await cur.fetchall()
        cur = await db.execute("SELECT name, emoji FROM categories WHERE id=?", (cat_id,))
        cat = await cur.fetchone()
    spent_all = sum(r[3] for r in await fetch_tx(user_id, start, end))
    spent_cat = sum(r[3] for r in await fetch_tx(user_id, start, end) if r[7] == (cat[0] if cat else ""))
    sym = CUR_SYMBOLS.get(user[1], user[1])
    for budget_cat, limit in budgets:
        spent = spent_all if budget_cat is None else spent_cat
        if budget_cat is not None and budget_cat != cat_id:
            continue
        ratio = spent / limit if limit else 0
        name = "общий бюджет" if budget_cat is None else f"«{cat[0]}»"
        if ratio >= 1:
            await m.answer(f"🚨 Лимит на {name} превышен: {fmt(spent)} из {fmt(limit)} {sym} за месяц!")
        elif ratio >= 0.8:
            await m.answer(f"⚠️ Израсходовано {ratio * 100:.0f}% лимита на {name}: "
                           f"{fmt(spent)} из {fmt(limit)} {sym}.")

async def handle_operation(m: Message, text: str, source="text"):
    await ensure_user(m.from_user.id, m.from_user.username)
    user = await get_user(m.from_user.id)
    if not user[1]:
        await m.answer("Сначала выбери валюту:", reply_markup=currency_kb())
        return
    op = parse_operation(text, user[1])
    if not op:
        await m.answer("Не нашёл сумму 🤔 Напиши, например: «кофе 5,50» или «+2000 зарплата».")
        return
    tx_id, cat_id, amount_base, rate, cat_source = await save_tx(m.from_user.id, op, source)
    cats = await get_categories(m.from_user.id)
    cat = next((c for c in cats if c[0] == cat_id), (cat_id, "Прочее", "📦"))
    sym = CUR_SYMBOLS.get(op["currency"], op["currency"])
    base_sym = CUR_SYMBOLS.get(user[1], user[1])
    line = f"{fmt(op['amount'])} {sym}"
    if rate and rate != 1.0:
        line += f" ≈ {fmt(amount_base)} {base_sym}"
    elif rate is None and op["currency"] != user[1]:
        line += " (курс недоступен, записал без конвертации)"
    icon = "💰 Доход" if op["type"] == "income" else "💸 Трата"
    category_line = f"{cat[2]} {cat[1]}"
    if cat_source == "ai_new":
        category_line += " — создал автоматически ✨"
    balance = await get_balance(m.from_user.id)
    await m.answer(f"{icon}: <b>{line}</b>\n{category_line}\n📝 {op['description']}\n"
                   f"💳 Остаток: <b>{fmt(balance['current'])} {base_sym}</b>",
                   reply_markup=confirm_kb(tx_id))
    if op["type"] == "expense":
        await check_budget(m, m.from_user.id, cat_id)

# ---------------- главное меню (кнопки)

@router.message(F.text == "➕ Трата")
async def menu_expense(m: Message):
    await m.answer("Напиши трату сообщением, например:\n«кофе 5,50» · «продукты 34» · «такси 12$»\n\nИли продиктуй голосовое 🎙")

@router.message(Command("income"))
@router.message(F.text == "💰 Доход")
async def menu_income(m: Message, state: FSMContext):
    await state.set_state(Form.quick_income)
    await m.answer("💰 <b>Что поступило?</b>\n\n"
                   "Напиши сумму и источник, например:\n"
                   "«2000 зарплата» · «50 кэшбэк» · «300 вернули долг»\n\n"
                   "Можно ввести просто сумму — запишу как «Поступление». Плюс ставить не нужно.\n"
                   "Или отправь голосовое 🎙")

@router.message(Form.quick_income, F.text)
async def on_quick_income(m: Message, state: FSMContext):
    await state.clear()
    text = m.text.strip()
    await handle_operation(m, "+" + text.lstrip("+"), source="text")

@router.callback_query(F.data == "income:add")
async def cb_income_add(cq: CallbackQuery, state: FSMContext):
    await state.set_state(Form.quick_income)
    await cq.message.answer("💰 Введи сумму и источник поступления, например: «2000 зарплата».\n"
                            "Плюс ставить не нужно.")
    await cq.answer()

@router.message(F.text == "📊 Статистика")
async def menu_stats(m: Message):
    await cmd_stats(m)

@router.message(F.text == "📑 Excel")
async def menu_excel(m: Message):
    await cmd_excel(m)

@router.message(F.text == "🎯 Бюджеты")
async def menu_budget(m: Message):
    await cmd_budget(m)

@router.message(F.text == "⚙️ Ещё")
async def menu_more(m: Message):
    await ensure_user(m.from_user.id, m.from_user.username)
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT digest FROM users WHERE user_id=?", (m.from_user.id,))
        row = await cur.fetchone()
    await m.answer("⚙️ <b>Дополнительно</b>\n\n"
                   "🗂 /categories — категории\n"
                   "🔁 /recurring — регулярные траты\n"
                   "🕓 /last — изменить или удалить операции\n"
                   "↩️ /undo — отменить последнюю\n"
                   "🔎 /find слово — поиск трат\n"
                   "❓ /help — справка",
                   reply_markup=extra_kb(bool(row and row[0])))

@router.callback_query(F.data == "more:currency")
async def cb_more_currency(cq: CallbackQuery):
    await cq.message.answer("Выбери основную валюту:", reply_markup=currency_kb())
    await cq.answer()

@router.callback_query(F.data == "periods")
async def cb_periods(cq: CallbackQuery):
    await cq.message.answer("За какой период?", reply_markup=period_kb("stats"))
    await cq.answer()

# ---------------- зарплата

@router.message(Command("salary"))
async def cmd_salary(m: Message, state: FSMContext):
    await ensure_user(m.from_user.id, m.from_user.username)
    await state.set_state(Form.salary_amount)
    await m.answer("💼 Какая у тебя зарплата? Введи сумму (в твоей валюте).\n"
                   "0 — отключить напоминания.")

@router.callback_query(F.data == "salary:start")
async def cb_salary_start(cq: CallbackQuery, state: FSMContext):
    await state.set_state(Form.salary_amount)
    await cq.message.answer("💼 Введи сумму зарплаты (в твоей валюте). 0 — отключить.")
    await cq.answer()

@router.message(Form.salary_amount)
async def on_salary_amount(m: Message, state: FSMContext):
    try:
        amount = float(m.text.replace(",", "."))
    except ValueError:
        await m.answer("Это не число, попробуй ещё раз:")
        return
    if amount <= 0:
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("UPDATE users SET salary_amount=NULL, salary_day=NULL WHERE user_id=?",
                             (m.from_user.id,))
            await db.commit()
        await state.clear()
        await m.answer("🔕 Напоминания о зарплате отключены.")
        return
    await state.update_data(salary=amount)
    await state.set_state(Form.salary_day)
    await m.answer("Какого числа обычно приходит зарплата? Введи день месяца (1–28):")

@router.message(Form.salary_day)
async def on_salary_day(m: Message, state: FSMContext):
    try:
        day = int(m.text)
        assert 1 <= day <= 28
    except (ValueError, AssertionError):
        await m.answer("Введи число от 1 до 28:")
        return
    data = await state.get_data()
    await state.clear()
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE users SET salary_amount=?, salary_day=?, salary_last=NULL WHERE user_id=?",
                         (data["salary"], day, m.from_user.id))
        await db.commit()
    await m.answer(f"✅ Готово! Каждого {day}-го числа буду спрашивать, пришла ли зарплата "
                   f"{fmt(data['salary'])}, и вносить доход одной кнопкой.")

@router.callback_query(F.data == "salary_yes")
async def cb_salary_yes(cq: CallbackQuery):
    uid = cq.from_user.id
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT salary_amount FROM users WHERE user_id=?", (uid,))
        amount = (await cur.fetchone())[0]
        marker = datetime.now(ZoneInfo(DEFAULT_TZ)).strftime("%Y-%m")
        await db.execute("UPDATE users SET salary_last=? WHERE user_id=?", (marker, uid))
        await db.commit()
    user = await get_user(uid)
    await save_tx(uid, {"type": "income", "amount": amount, "currency": user[1],
                        "description": "Зарплата"})
    await cq.message.edit_text(f"✅ Зарплата {fmt(amount)} {user[1]} внесена в доходы. Молодец, что ведёшь учёт! 💪")
    await cq.answer()

@router.callback_query(F.data == "salary_other")
async def cb_salary_other(cq: CallbackQuery, state: FSMContext):
    await state.set_state(Form.salary_custom)
    await cq.message.answer("Введи фактическую сумму:")
    await cq.answer()

@router.message(Form.salary_custom)
async def on_salary_custom(m: Message, state: FSMContext):
    await state.clear()
    try:
        amount = float(m.text.replace(",", "."))
    except ValueError:
        await m.answer("Это не число. Если передумаешь — просто напиши «+сумма зарплата».")
        return
    uid = m.from_user.id
    user = await get_user(uid)
    await save_tx(uid, {"type": "income", "amount": amount, "currency": user[1],
                        "description": "Зарплата"})
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE users SET salary_last=? WHERE user_id=?",
                         (datetime.now(ZoneInfo(DEFAULT_TZ)).strftime("%Y-%m"), uid))
        await db.commit()
    await m.answer(f"✅ Доход {fmt(amount)} {user[1]} записан.")

@router.callback_query(F.data == "salary_later")
async def cb_salary_later(cq: CallbackQuery):
    uid = cq.from_user.id
    today = datetime.now(ZoneInfo(DEFAULT_TZ)).strftime("%Y-%m-%d")
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE users SET salary_last=? WHERE user_id=?", (today, uid))
        await db.commit()
    await cq.message.edit_text("Ок, напомню завтра 👌")
    await cq.answer()

# ---------------- дайджест

@router.callback_query(F.data == "digest:toggle")
async def cb_digest(cq: CallbackQuery):
    uid = cq.from_user.id
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT digest FROM users WHERE user_id=?", (uid,))
        row = await cur.fetchone()
        new = 0 if (row and row[0]) else 1
        await db.execute("UPDATE users SET digest=? WHERE user_id=?", (new, uid))
        await db.commit()
    await cq.message.edit_reply_markup(reply_markup=extra_kb(bool(new)))
    await cq.answer("Дайджест включён: каждый день в 21:00 итоги дня 🔔" if new
                    else "Дайджест выключен 🔕")

# ---------------- поиск и отмена

@router.message(Command("find"))
async def cmd_find(m: Message):
    query = m.text.split(maxsplit=1)
    if len(query) < 2:
        await m.answer("Напиши, что искать: /find кофе")
        return
    q = f"%{query[1].lower()}%"
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("""SELECT t.amount,t.currency,t.description,t.created_at,c.name,t.type
                                  FROM transactions t LEFT JOIN categories c ON c.id=t.category_id
                                  WHERE t.user_id=? AND LOWER(t.description) LIKE ?
                                  ORDER BY t.id DESC LIMIT 15""", (m.from_user.id, q))
        rows = await cur.fetchall()
    if not rows:
        await m.answer("Ничего не нашёл 🤷")
        return
    user = await get_user(m.from_user.id)
    tz = ZoneInfo(user[2] or DEFAULT_TZ)
    lines = [f"🔎 Нашёл {len(rows)} операций:"]
    for amount, cur_, desc, created, cat, typ in rows:
        d = datetime.fromisoformat(created).astimezone(tz).strftime("%d.%m.%Y")
        icon = "💰" if typ == "income" else "💸"
        lines.append(f"{icon} {d} — {desc} ({cat or 'Прочее'}): {fmt(amount)} {cur_}")
    await m.answer("\n".join(lines))

@router.message(Command("undo"))
async def cmd_undo(m: Message):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("""SELECT id, amount, currency, description FROM transactions
                                  WHERE user_id=? ORDER BY id DESC LIMIT 1""", (m.from_user.id,))
        row = await cur.fetchone()
        if not row:
            await m.answer("Отменять нечего — операций нет.")
            return
        await db.execute("DELETE FROM transactions WHERE id=?", (row[0],))
        await db.commit()
    await m.answer(f"↩️ Удалена последняя операция: {row[3]} — {fmt(row[1])} {row[2]}")

@router.message(F.text & ~F.text.startswith("/"))
async def on_text(m: Message):
    await handle_operation(m, m.text)

@router.message(F.voice)
async def on_voice(m: Message, state: FSMContext):
    yandex_ready = bool(YANDEX_API_KEY and YANDEX_FOLDER_ID)
    if not yandex_ready and not GROQ_API_KEY:
        await m.answer("Голосовые пока выключены: добавь YANDEX_API_KEY и YANDEX_FOLDER_ID "
                       "в переменные Render. Как резерв можно указать GROQ_API_KEY.")
        return
    try:
        await ensure_user(m.from_user.id, m.from_user.username)
        file = await bot.get_file(m.voice.file_id)
        buf = io.BytesIO()
        await bot.download_file(file.file_path, buf)
        audio = buf.getvalue()
        yandex_allowed = (m.voice.duration or 0) <= 30 and len(audio) <= 1_000_000
        if not yandex_allowed and not GROQ_API_KEY:
            await m.answer("Yandex SpeechKit принимает голосовые до 30 секунд и 1 МБ. "
                           "Запиши покороче или отправь трату текстом.")
            return
        text = await transcribe_voice(audio, yandex_allowed=yandex_allowed)
        if not text:
            await m.answer("Не расслышал или сервис распознавания недоступен. Попробуй ещё раз 🎙")
            return
        await m.answer(f"🎙 Расшифровал: «{text}»")
        if await state.get_state() == Form.quick_income.state:
            await state.clear()
            text = "+" + text.lstrip("+")
        await handle_operation(m, text, source="voice")
    except Exception as e:
        log.warning("voice error: %s", e)
        await m.answer("Не получилось распознать голосовое, напиши текстом.")

# ---------------- подтверждение / правка операции

@router.callback_query(F.data.startswith("txok:"))
async def cb_txok(cq: CallbackQuery):
    await cq.message.edit_reply_markup(reply_markup=None)
    await cq.answer("Записано ✅")

@router.callback_query(F.data.startswith("txdel:"))
async def cb_txdel(cq: CallbackQuery):
    tx_id = int(cq.data.split(":")[1])
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("DELETE FROM transactions WHERE id=? AND user_id=?", (tx_id, cq.from_user.id))
        await db.commit()
    await cq.message.edit_text("🗑 Операция удалена.")
    await cq.answer()

@router.callback_query(F.data.startswith("txcat:"))
async def cb_txcat(cq: CallbackQuery):
    tx_id = cq.data.split(":")[1]
    cats = await get_categories(cq.from_user.id)
    await cq.message.edit_reply_markup(reply_markup=categories_kb(f"setcat:{tx_id}", cats))
    await cq.answer()

@router.callback_query(F.data.startswith("setcat:"))
async def cb_setcat(cq: CallbackQuery):
    _, tx_id, cat_id = cq.data.split(":")
    tx_id, cat_id = int(tx_id), int(cat_id)
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT description FROM transactions WHERE id=? AND user_id=?",
                               (tx_id, cq.from_user.id))
        row = await cur.fetchone()
        await db.execute("UPDATE transactions SET category_id=? WHERE id=?", (cat_id, tx_id))
        if row:  # запоминаем правило на будущее
            keyword = row[0].lower().split()[0]
            if len(keyword) >= 3:
                await db.execute("INSERT INTO rules(user_id, keyword, category_id) VALUES(?,?,?)",
                                 (cq.from_user.id, keyword, cat_id))
        cur = await db.execute("SELECT name, emoji FROM categories WHERE id=?", (cat_id,))
        cat = await cur.fetchone()
        await db.commit()
    await cq.message.edit_text(f"✅ Категория изменена: {cat[1]} {cat[0]}\nЗапомнил на будущее.")
    await cq.answer()

@router.message(Command("last"))
async def cmd_last(m: Message):
    await ensure_user(m.from_user.id, m.from_user.username)
    user = await get_user(m.from_user.id)
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("""SELECT t.id,t.amount,t.currency,t.description,t.created_at,c.name,c.emoji,t.type
                                  FROM transactions t LEFT JOIN categories c ON c.id=t.category_id
                                  WHERE t.user_id=? ORDER BY t.id DESC LIMIT 10""", (m.from_user.id,))
        rows = await cur.fetchall()
    if not rows:
        await m.answer("Операций пока нет.")
        return
    for r in rows:
        d = datetime.fromisoformat(r[4]).strftime("%d.%m %H:%M")
        sym = CUR_SYMBOLS.get(r[2], r[2])
        icon = "💰" if r[7] == "income" else "💸"
        b = InlineKeyboardBuilder()
        b.button(text="✏️ Сумма", callback_data=f"editsum:{r[0]}")
        b.button(text="🔁 Категория", callback_data=f"txcat:{r[0]}")
        b.button(text="🗑", callback_data=f"txdel:{r[0]}")
        b.adjust(3)
        await m.answer(f"{icon} {d} — {r[3]}\n{r[6] or ''} {r[5] or ''}: <b>{fmt(r[1])} {sym}</b>",
                       reply_markup=b.as_markup())

@router.callback_query(F.data.startswith("editsum:"))
async def cb_editsum(cq: CallbackQuery, state: FSMContext):
    await state.update_data(edit_tx=int(cq.data.split(":")[1]))
    await state.set_state(Form.edit_amount)
    await cq.message.answer("Введи новую сумму:")
    await cq.answer()

@router.message(Form.edit_amount)
async def on_edit_amount(m: Message, state: FSMContext):
    data = await state.get_data()
    await state.clear()
    try:
        amount = float(m.text.replace(",", "."))
    except ValueError:
        await m.answer("Это не число, попробуй ещё раз через /last.")
        return
    user = await get_user(m.from_user.id)
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT currency FROM transactions WHERE id=?", (data["edit_tx"],))
        row = await cur.fetchone()
        await db.commit()
    amount_base, _ = await convert(amount, row[0], user[1])
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE transactions SET amount=?, amount_base=? WHERE id=? AND user_id=?",
                         (amount, amount_base, data["edit_tx"], m.from_user.id))
        await db.commit()
    await m.answer(f"✅ Сумма обновлена: {fmt(amount)}")

# ---------------- статистика и Excel

@router.message(Command("stats"))
async def cmd_stats(m: Message):
    await ensure_user(m.from_user.id, m.from_user.username)
    await m.answer("За какой период показать статистику?", reply_markup=period_kb("stats"))

@router.callback_query(F.data.startswith("stats:"))
async def cb_stats(cq: CallbackQuery):
    code = cq.data.split(":")[1]
    user = await get_user(cq.from_user.id)
    tz = ZoneInfo(user[2] or DEFAULT_TZ)
    text, rows, _ = await stats_text(cq.from_user.id, code)
    await cq.message.answer(text)
    if rows:
        _, _, _, title = period_range(code, tz)
        pie = pie_chart(rows, title)
        if pie:
            await cq.message.answer_photo(BufferedInputFile(pie, "pie.png"))
        daily = daily_chart(rows, tz)
        if daily:
            await cq.message.answer_photo(BufferedInputFile(daily, "daily.png"))
        await cq.message.answer("Что дальше?", reply_markup=stats_nav_kb(code))
    await cq.answer()

@router.message(Command("excel"))
async def cmd_excel(m: Message):
    await ensure_user(m.from_user.id, m.from_user.username)
    await m.answer("За какой период выгрузить Excel?", reply_markup=period_kb("excel"))

@router.callback_query(F.data.startswith("excel:"))
async def cb_excel(cq: CallbackQuery):
    code = cq.data.split(":")[1]
    user = await get_user(cq.from_user.id)
    tz = ZoneInfo(user[2] or DEFAULT_TZ)
    start, end, _, title = period_range(code, tz)
    await cq.answer("Готовлю файл…")
    data, filename = await build_excel(cq.from_user.id, start, end, title)
    await cq.message.answer_document(BufferedInputFile(data, filename),
                                     caption=f"📑 Выгрузка: {title}. Листы: Операции, Сводка по категориям, По месяцам, Баланс.")

# ---------------- категории

@router.message(Command("categories"))
async def cmd_categories(m: Message):
    await ensure_user(m.from_user.id, m.from_user.username)
    cats = await get_categories(m.from_user.id)
    text = "🗂 <b>Твои категории:</b>\n" + "\n".join(f"{e} {n}" for _, n, e in cats)
    b = InlineKeyboardBuilder()
    b.button(text="➕ Добавить категорию", callback_data="addcat")
    await m.answer(text, reply_markup=b.as_markup())

@router.callback_query(F.data == "addcat")
async def cb_addcat(cq: CallbackQuery, state: FSMContext):
    await state.set_state(Form.add_category)
    await cq.message.answer("Напиши название новой категории (можно с эмодзи):")
    await cq.answer()

@router.message(Form.add_category)
async def on_add_category(m: Message, state: FSMContext):
    await state.clear()
    parts = m.text.strip().split(maxsplit=1)
    if len(parts) == 2 and not parts[0].isalnum():
        emoji, name = parts[0], parts[1]
    else:
        emoji, name = "🏷", m.text.strip()
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("INSERT INTO categories(user_id, name, emoji) VALUES(?,?,?)",
                         (m.from_user.id, name, emoji))
        await db.commit()
    await m.answer(f"✅ Добавлена категория {emoji} {name}")

# ---------------- бюджеты

@router.message(Command("budget"))
async def cmd_budget(m: Message):
    await ensure_user(m.from_user.id, m.from_user.username)
    cats = await get_categories(m.from_user.id)
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("""SELECT b.id, b.limit_amount, c.name FROM budgets b
                                  LEFT JOIN categories c ON c.id=b.category_id
                                  WHERE b.user_id=?""", (m.from_user.id,))
        rows = await cur.fetchall()
    text = "🎯 <b>Лимиты на месяц</b>\n"
    text += ("\n".join(f"• {n or 'Общий бюджет'}: {fmt(l)}" for _, l, n in rows)
             if rows else "Лимитов пока нет.")
    await m.answer(text + "\n\nВыбери категорию для лимита:",
                   reply_markup=categories_kb("budcat", cats, [("💵 Общий бюджет", "budcat:0")]))

@router.callback_query(F.data.startswith("budcat:"))
async def cb_budcat(cq: CallbackQuery, state: FSMContext):
    cat_id = int(cq.data.split(":")[1])
    await state.update_data(budget_cat=cat_id)
    await state.set_state(Form.budget_amount)
    await cq.message.answer("Введи лимит на месяц (числом, в твоей валюте). 0 — убрать лимит:")
    await cq.answer()

@router.message(Form.budget_amount)
async def on_budget_amount(m: Message, state: FSMContext):
    data = await state.get_data()
    await state.clear()
    try:
        limit = float(m.text.replace(",", "."))
    except ValueError:
        await m.answer("Это не число, попробуй через /budget.")
        return
    cat_id = data["budget_cat"] or None
    async with aiosqlite.connect(DB_PATH) as db:
        if cat_id is None:
            await db.execute("DELETE FROM budgets WHERE user_id=? AND category_id IS NULL", (m.from_user.id,))
        else:
            await db.execute("DELETE FROM budgets WHERE user_id=? AND category_id=?", (m.from_user.id, cat_id))
        if limit > 0:
            await db.execute("INSERT INTO budgets(user_id, category_id, limit_amount) VALUES(?,?,?)",
                             (m.from_user.id, cat_id, limit))
        await db.commit()
    await m.answer("✅ Лимит сохранён." if limit > 0 else "🗑 Лимит убран.")

# ---------------- регулярные траты

@router.message(Command("recurring"))
async def cmd_recurring(m: Message):
    await ensure_user(m.from_user.id, m.from_user.username)
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT id, amount, currency, description, day FROM recurring WHERE user_id=?",
                               (m.from_user.id,))
        rows = await cur.fetchall()
    text = "🔁 <b>Регулярные траты</b>\n\n"
    text += ("\n".join(f"#{r[0]} — {r[3]}: {fmt(r[1])} {r[2]}, каждый месяц {r[4]}-го" for r in rows)
             if rows else "Пока пусто.")
    text += ("\n\nДобавить: <code>/recurring add 15 Подписка 5</code>\n"
             "(сумма, описание, день месяца)\nУдалить: <code>/recurring del 1</code>")
    args = m.text.split(maxsplit=1)
    if len(args) == 1:
        await m.answer(text)
        return
    parts = args[1].split()
    if parts[0] == "add" and len(parts) >= 4:
        amount = float(parts[1].replace(",", "."))
        day = min(28, max(1, int(parts[-1])))
        desc = " ".join(parts[2:-1]).capitalize()
        op = {"type": "expense", "amount": amount, "currency": (await get_user(m.from_user.id))[1],
              "description": desc}
        cat_id, _ = await categorize(m.from_user.id, desc)
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("INSERT INTO recurring(user_id,amount,currency,description,category_id,day) VALUES(?,?,?,?,?,?)",
                             (m.from_user.id, amount, op["currency"], desc, cat_id, day))
            await db.commit()
        await m.answer(f"✅ Добавлено: {desc}, {fmt(amount)} {op['currency']} каждый месяц {day}-го.")
    elif parts[0] == "del" and len(parts) == 2:
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("DELETE FROM recurring WHERE id=? AND user_id=?", (int(parts[1]), m.from_user.id))
            await db.commit()
        await m.answer("🗑 Удалено.")
    else:
        await m.answer(text)

async def recurring_loop():
    """Раз в час проверяет, не пора ли внести регулярную трату."""
    while True:
        try:
            async with aiosqlite.connect(DB_PATH) as db:
                cur = await db.execute("""SELECT r.id, r.user_id, r.amount, r.currency, r.description,
                                                 r.category_id, r.day, u.tz
                                          FROM recurring r JOIN users u ON u.user_id=r.user_id""")
                rows = await cur.fetchall()
            for rid, uid, amount, cur_, desc, cat_id, day, tz_name in rows:
                tz = ZoneInfo(tz_name or DEFAULT_TZ)
                now = datetime.now(tz)
                marker = now.strftime("%Y-%m")
                if now.day < day:
                    continue
                async with aiosqlite.connect(DB_PATH) as db:
                    cur = await db.execute("SELECT last_posted FROM recurring WHERE id=?", (rid,))
                    if (await cur.fetchone())[0] == marker:
                        continue
                user = await get_user(uid)
                if not user or not user[1]:
                    continue
                amount_base, _ = await convert(amount, cur_, user[1])
                async with aiosqlite.connect(DB_PATH) as db:
                    await db.execute("""INSERT INTO transactions(user_id,type,amount,currency,amount_base,
                                        base_currency,category_id,description,created_at,source)
                                        VALUES(?,?,?,?,?,?,?,?,?,?)""",
                                     (uid, "expense", amount, cur_, amount_base, user[1], cat_id, desc,
                                      datetime.now(timezone.utc).isoformat(), "recurring"))
                    await db.execute("UPDATE recurring SET last_posted=? WHERE id=?", (marker, rid))
                    await db.commit()
                if bot:
                    await bot.send_message(uid, f"🔁 Внёс регулярную трату: {desc} — {fmt(amount)} {cur_}")
        except Exception as e:
            log.warning("recurring loop: %s", e)
        await asyncio.sleep(3600)

async def personal_scheduler():
    """Зарплата, дайджест в 21:00, автоотчёт 1-го числа."""
    while True:
        try:
            async with aiosqlite.connect(DB_PATH) as db:
                cur = await db.execute("""SELECT user_id, base_currency, tz, salary_amount, salary_day,
                                                 salary_last, digest, digest_last, report_last
                                          FROM users WHERE base_currency IS NOT NULL""")
                users = await cur.fetchall()
            for uid, base, tz_name, sal, sal_day, sal_last, digest, dig_last, rep_last in users:
                tz = ZoneInfo(tz_name or DEFAULT_TZ)
                now = datetime.now(tz)
                today = now.strftime("%Y-%m-%d")
                marker = now.strftime("%Y-%m")
                # зарплата
                if sal and sal_day and now.day >= sal_day and sal_last != marker and sal_last != today:
                    kb = InlineKeyboardMarkup(inline_keyboard=[[
                        InlineKeyboardButton(text=f"✅ Да, внести {fmt(sal)} {base}", callback_data="salary_yes")],
                        [InlineKeyboardButton(text="✏️ Другая сумма", callback_data="salary_other"),
                         InlineKeyboardButton(text="⏰ Позже", callback_data="salary_later")]])
                    await bot.send_message(uid, f"💼 Зарплата пришла? Обычно это {fmt(sal)} {base}. "
                                                "Внести в доходы?", reply_markup=kb)
                    async with aiosqlite.connect(DB_PATH) as db:
                        await db.execute("UPDATE users SET salary_last=? WHERE user_id=?", (today, uid))
                        await db.commit()
                # дайджест в 21:00
                if digest and now.hour == 21 and now.minute < 15 and dig_last != today:
                    start, end, _, _ = period_range("today", tz)
                    rows = await fetch_tx(uid, start, end)
                    total = sum(r[3] for r in rows)
                    text = f"🌙 <b>Итоги дня</b>\n💸 Потрачено: {fmt(total)} {base}"
                    if rows:
                        top = by_category(rows)[:3]
                        text += "\n" + "\n".join(f"{e} {n}: {fmt(s)}" for (n, e), s in top)
                    else:
                        text += "\nСегодня без трат — отличный день! 🎉"
                    await bot.send_message(uid, text)
                    async with aiosqlite.connect(DB_PATH) as db:
                        await db.execute("UPDATE users SET digest_last=? WHERE user_id=?", (today, uid))
                        await db.commit()
                # автоотчёт 1-го числа в 10:00
                if now.day == 1 and now.hour == 10 and now.minute < 15 and rep_last != marker:
                    text, rows, _ = await stats_text(uid, "prevmonth")
                    await bot.send_message(uid, "📅 Автоотчёт за прошлый месяц:\n\n" + text)
                    if rows:
                        _, _, _, title = period_range("prevmonth", tz)
                        pie = pie_chart(rows, title)
                        if pie:
                            await bot.send_photo(uid, BufferedInputFile(pie, "pie.png"))
                    async with aiosqlite.connect(DB_PATH) as db:
                        await db.execute("UPDATE users SET report_last=? WHERE user_id=?", (marker, uid))
                        await db.commit()
        except Exception as e:
            log.warning("personal scheduler: %s", e)
        await asyncio.sleep(900)

async def backup_loop():
    """Ежедневно шлёт файл базы в BACKUP_CHAT_ID (если задан)."""
    while True:
        await asyncio.sleep(24 * 3600)
        if BACKUP_CHAT_ID and bot and os.path.exists(DB_PATH):
            try:
                with open(DB_PATH, "rb") as f:
                    await bot.send_document(int(BACKUP_CHAT_ID),
                                            BufferedInputFile(f.read(), "expenses_backup.db"),
                                            caption="🗄 Ежедневный бэкап базы.")
            except Exception as e:
                log.warning("backup: %s", e)

# ---------------------------------------------------------------- запуск

async def on_startup():
    await init_db()

async def main():
    global bot
    if not BOT_TOKEN:
        raise RuntimeError("Задай BOT_TOKEN в переменных окружения!")
    await on_startup()
    dp = Dispatcher(storage=MemoryStorage())
    dp.include_router(router)
    asyncio.create_task(recurring_loop())
    asyncio.create_task(personal_scheduler())
    asyncio.create_task(backup_loop())
    if WEBHOOK_URL:
        from aiohttp import web
        from aiogram.webhook.aiohttp_server import SimpleRequestHandler, setup_application
        await bot.set_webhook(WEBHOOK_URL)
        app = web.Application()
        app.router.add_get("/", lambda r: web.Response(text="ok"))  # health-check для cron-job.org
        SimpleRequestHandler(dp, bot).register(app, path="/webhook")
        setup_application(app, dp, bot=bot)
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, "0.0.0.0", PORT).start()
        log.info("Webhook режим, порт %s", PORT)
        await asyncio.Event().wait()
    else:
        log.info("Polling режим")
        await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())

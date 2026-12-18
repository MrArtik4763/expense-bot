"""Telegram-specific controls and dialog states, loaded by the chat worker."""
from aiogram import BaseMiddleware
from aiogram.types import Message, ReplyKeyboardMarkup, KeyboardButton
from aiogram.fsm.state import State, StatesGroup


MAIN_KB = ReplyKeyboardMarkup(keyboard=[
    [KeyboardButton(text="💸 Расход"), KeyboardButton(text="💰 Доход")],
    [KeyboardButton(text="💳 Баланс"), KeyboardButton(text="📊 Статистика")],
    [KeyboardButton(text="📋 Операции"), KeyboardButton(text="⚙️ Меню")],
], resize_keyboard=True, is_persistent=True, one_time_keyboard=False)

# Старая клавиатура оставлена для совместимости с уже открытыми чатами.
SAVINGS_KB = ReplyKeyboardMarkup(keyboard=[
    [KeyboardButton(text="➕ Пополнить"), KeyboardButton(text="➖ Снять")],
    [KeyboardButton(text="🎯 Цели"), KeyboardButton(text="📈 Диаграммы")],
    [KeyboardButton(text="📋 История"), KeyboardButton(text="📥 Excel накоплений")],
    [KeyboardButton(text="⬅️ Главное меню")],
], resize_keyboard=True)


class BatchState(StatesGroup):
    review = State()


class PriceState(StatesGroup):
    choosing = State()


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


class SearchState(StatesGroup):
    query = State()


class MenuMiddleware(BaseMiddleware):
    async def __call__(self, handler, event, data):
        if isinstance(event, Message) and event.text:
            menu = {"💸 Расход", "💰 Доход", "💳 Баланс", "📊 Статистика",
                    "🏦 Накопления", "🎯 Бюджеты", "🔁 Регулярные", "📥 Excel",
                    "🔔 Напоминания", "⚙️ Настройки", "⬅️ Главное меню",
                    "➕ Пополнить", "➖ Снять", "🎯 Цели", "📈 Диаграммы",
                    "📋 История", "📥 Excel накоплений", "❌ Отмена",
                    "📋 Операции", "⚙️ Меню"}
            labels = {v.replace("\ufe0f", ""): v for v in menu}
            label = labels.get(event.text.strip().replace("\ufe0f", ""))
            if label:
                event = event.model_copy(update={"text": label}).as_(event.bot)
                await data["state"].clear()
        return await handler(event, data)

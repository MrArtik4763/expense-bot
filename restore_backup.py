"""Offline recovery of a Money Wealth v2 business snapshot into an empty PostgreSQL schema."""
import argparse
import asyncio
from collections import Counter
from contextlib import nullcontext
from decimal import Decimal
import json
import os
from pathlib import Path
import sys

import asyncpg

import bot
import money


class InvalidBackup(ValueError):
    pass


def unique_keys(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise InvalidBackup("Повторяющийся ключ в JSON.")
    return result


def read_tables(content):
    data = json.loads(content, object_pairs_hook=unique_keys)
    if not isinstance(data, dict) or data.get("version") != 2 or data.get("database") != "postgresql":
        raise InvalidBackup("Нужна выгрузка PostgreSQL версии 2.")
    tables = data.get("tables")
    fields = bot.backup_columns()
    if not isinstance(tables, dict) or tables.keys() != fields.keys():
        raise InvalidBackup("Неверный состав таблиц.")
    if "tables_sha256" in data and data["tables_sha256"] != bot.snapshot_checksum(tables):
        raise InvalidBackup("Контрольная сумма таблиц не совпадает.")
    for name, columns in fields.items():
        if not isinstance(tables[name], list):
            raise InvalidBackup(f"Ожидался список в {name}.")
        for index, row in enumerate(tables[name], 1):
            if not isinstance(row, dict) or row.keys() != set(columns):
                raise InvalidBackup(f"Неверные поля в {name}, строка {index}.")
            for field in money.FIELDS.get(name, ()):
                amount, cents = row[field], row[field + "_minor"]
                if name == "users" and amount is None and cents is None:
                    continue
                if (type(cents) is not int or type(amount) not in (int, float)
                        or Decimal(str(amount)) != Decimal(cents) / 100):
                    raise InvalidBackup(f"Расхождение суммы в {name}, строка {index}.")
    users = {u["user_id"] for u in tables["users"]}
    categories = {c["id"]: c for c in tables["categories"]}
    goals = {g["id"]: g for g in tables["savings_goals"]}
    for name, rows in tables.items():
        for row in rows:
            if "user_id" in row and row["user_id"] not in users:
                raise InvalidBackup(f"Нет владельца записи в {name}.")
            if row.get("category_id") is not None:
                cat = categories.get(row["category_id"])
                if not cat or cat["user_id"] != row["user_id"] or (
                    name != "rules" and cat["type"] != row.get("type", "expense")
                ):
                    raise InvalidBackup(f"Неверная связь с категорией в {name}.")
            if row.get("goal_id") is not None:
                goal = goals.get(row["goal_id"])
                if not goal or (goal["user_id"], goal["currency"]) != (row["user_id"], row["currency"]):
                    raise InvalidBackup("Неверная связь с целью накопления.")
    return tables


class MigrationConnection:
    """Keep both migrations on the restore transaction, including all DDL."""
    def __init__(self, db):
        self.db = db

    def acquire(self):
        return nullcontext(self.db)


async def restore(db, content, *, apply=False):
    tables = read_tables(content)
    tx = db.transaction()
    await tx.start()
    try:
        await db.execute("SET LOCAL lock_timeout='5s'")
        await db.execute("SELECT pg_advisory_xact_lock(726542841)")
        if not await db.fetchval("SELECT current_schema()") or await db.fetchval("""
                SELECT EXISTS (SELECT FROM pg_class WHERE relnamespace=current_schema()::regnamespace)
                    OR EXISTS (SELECT FROM pg_proc WHERE pronamespace=current_schema()::regnamespace)
                """):
            raise InvalidBackup("Нужна пустая схема в отдельной базе.")
        await db.execute(bot.POSTGRES_SCHEMA)
        conn = MigrationConnection(db)
        await money.migrate_pg(conn)
        await money.activate_minor(conn)
        await db.execute(bot.LEDGER_SCHEMA)
        # Only the application's fixed column list supplies SQL identifiers.
        for name, columns in bot.backup_columns().items():
            rows = [tuple(row[c] for c in columns) for row in tables[name]]
            if not rows:
                continue
            await db.copy_records_to_table(name, columns=columns, records=rows)
            actual = await db.fetch(f"SELECT {','.join(columns)} FROM {name}")
            if Counter(map(tuple, actual)) != Counter(rows):
                raise InvalidBackup(f"Ошибка сверки таблицы {name}.")
            if "id" in columns:
                await db.execute(f"""SELECT setval(pg_get_serial_sequence('{name}','id'),
                                     max(id),true) FROM {name}""")
    except BaseException:
        await tx.rollback()
        raise
    if apply:
        await tx.commit()
    else:
        await tx.rollback()
    return {name: len(rows) for name, rows in tables.items()}


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("--apply", action="store_true", help="Сохранить проверенный импорт в пустой базе")
    args = parser.parse_args()
    dsn = os.getenv("RESTORE_DATABASE_URL", "").strip()
    if not dsn or dsn == os.getenv("DATABASE_URL", "").strip():
        raise InvalidBackup("Укажи RESTORE_DATABASE_URL отдельной пустой базы.")
    content = args.snapshot.read_bytes()
    db = await asyncpg.connect(dsn, server_settings={"search_path": "public"}, timeout=15)
    try:
        counts = await restore(db, content, apply=args.apply)
    finally:
        await db.close()
    print("Импорт сохранён." if args.apply else "Проверка пройдена. Транзакция отменена.")
    print(json.dumps(counts))


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except InvalidBackup as exc:
        sys.exit(str(exc))
    except Exception as exc:
        # Database exceptions can include the original row, user text or connection details.
        sys.exit(f"Восстановление не подтверждено ({type(exc).__name__}). Проверь целевую базу.")

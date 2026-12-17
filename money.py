"""Two-decimal currencies. Keep legacy amounts readable during the transition."""
from decimal import Decimal, ROUND_HALF_UP
import logging

FIELDS = {"users": ("initial_balance", "salary_amount"), "transactions": ("amount",),
          "budgets": ("amount",), "recurring": ("amount",), "savings_transactions": ("amount",)}
log = logging.getLogger(__name__)


def minor(value):
    return int((Decimal(str(value)) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def total(values):
    return sum(minor(value) for value in values) / 100


async def migrate_pg(pool):
    """Atomic additive migration. Reject discrepancies before publishing the columns."""
    async with pool.acquire() as db, db.transaction():
        await db.execute("SET LOCAL lock_timeout='5s'")
        await db.execute("SELECT pg_advisory_xact_lock(726542841)")
        await db.execute("""CREATE TABLE IF NOT EXISTS bot_migrations (
            name TEXT PRIMARY KEY, applied TIMESTAMPTZ NOT NULL DEFAULT now())""")
        if await db.fetchval("SELECT 1 FROM bot_migrations WHERE name='minor_v1'"):
            return
        await db.execute("LOCK TABLE " + ",".join(FIELDS) + " IN ACCESS EXCLUSIVE MODE")
        # A compact restore point for monetary values. No messages, names or descriptions.
        await db.execute("""CREATE TABLE bot_pre_minor (
            source TEXT, row_id BIGINT, field TEXT, old_value DOUBLE PRECISION,
            PRIMARY KEY(source,row_id,field))""")
        await db.execute("REVOKE ALL ON bot_pre_minor FROM PUBLIC")
        for table, fields in FIELDS.items():
            pk = "user_id" if table == "users" else "id"
            for field in fields:
                await db.execute(f"""INSERT INTO bot_pre_minor
                    SELECT '{table}',{pk},'{field}',{field} FROM {table};
                    ALTER TABLE {table} ADD COLUMN {field}_minor BIGINT
                    GENERATED ALWAYS AS (round({field}::numeric * 100)::bigint) STORED""")
                # Per-row equality is stronger than matching group totals alone.
                rows = await db.fetch(f"""SELECT b.old_value,t.{field}_minor AS cents
                    FROM bot_pre_minor b JOIN {table} t ON t.{pk}=b.row_id
                    WHERE b.source='{table}' AND b.field='{field}'""")
                for old, cents in rows:
                    if old is None and cents is None:
                        continue
                    if old is None or minor(old) != cents or Decimal(str(old)) != Decimal(cents) / 100:
                        raise ValueError(f"Reconciliation failed: {table}.{field}")
        await db.execute("INSERT INTO bot_migrations(name) VALUES('minor_v1')")
    log.info("minor_v1: monetary values verified")


async def migrate_sqlite(db):
    for table, fields in FIELDS.items():
        columns = {r[1] for r in await (await db.execute(f"PRAGMA table_xinfo({table})")).fetchall()}
        for field in fields:
            if field + "_minor" not in columns:
                await db.execute(f"""ALTER TABLE {table} ADD COLUMN {field}_minor INTEGER
                    GENERATED ALWAYS AS (CAST(ROUND({field} * 100) AS INTEGER)) VIRTUAL""")


async def activate_minor(pool):
    """Make cents writable. Mirror old columns for existing readers and rolling deploys."""
    async with pool.acquire() as db, db.transaction():
        await db.execute("SET LOCAL lock_timeout='5s'")
        await db.execute("SELECT pg_advisory_xact_lock(726542841)")
        if await db.fetchval("SELECT 1 FROM bot_migrations WHERE name='minor_v2'"):
            return
        await db.execute("LOCK TABLE " + ",".join(FIELDS) + " IN ACCESS EXCLUSIVE MODE")
        statements = []
        for table, fields in FIELDS.items():
            body = []
            for field in fields:
                cents = field + "_minor"
                statements.append(f"""
                    ALTER TABLE {table} ALTER COLUMN {cents} DROP EXPRESSION;
                    ALTER TABLE {table} ADD CONSTRAINT {cents}_consistent CHECK (
                        {field}::numeric IS NOT DISTINCT FROM {cents}::numeric / 100);
                """)
                body.append(f"""
                    IF (TG_OP='INSERT' AND NEW.{cents} IS NOT NULL)
                       OR (TG_OP='UPDATE' AND NEW.{cents} IS DISTINCT FROM OLD.{cents}) THEN
                        NEW.{field} := NEW.{cents}::numeric / 100;
                    ELSIF TG_OP='INSERT' OR NEW.{field} IS DISTINCT FROM OLD.{field} THEN
                        NEW.{cents} := round(NEW.{field}::numeric * 100)::bigint;
                    END IF;
                """)
            statements.append(f"""
                CREATE FUNCTION bot_money_{table}() RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN
                    {''.join(body)}
                    RETURN NEW;
                END; $$;
                CREATE TRIGGER bot_money_sync BEFORE INSERT OR UPDATE ON {table}
                    FOR EACH ROW EXECUTE FUNCTION bot_money_{table}();
            """)
        await db.execute("".join(statements))
        await db.execute("INSERT INTO bot_migrations(name) VALUES('minor_v2')")
    log.info("minor_v2: integer writes active, compatibility checks passed")

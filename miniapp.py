"""Signed Telegram Mini App served by the existing aiohttp webhook process."""
import hashlib
import json
import logging
import re
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from aiohttp import web
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo

import delivery
from mini_auth import InitDataError, validate_init_data

ROOT = Path(__file__).with_name("mini")
log = logging.getLogger(__name__)
SCHEMA = """
CREATE TABLE IF NOT EXISTS mini_requests(
    user_id bigint, request_id text, fingerprint text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY(user_id,request_id));
CREATE INDEX IF NOT EXISTS mini_history ON transactions(user_id,currency,created_at DESC,id DESC);
"""
HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"}


def launch_keyboard(url):
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(
        text="Открыть приложение", web_app=WebAppInfo(url=url.rstrip("/") + "/app/"))]])


class Invalid(Exception):
    def __init__(self, message, status=400):
        self.status = status
        super().__init__(message)


def require(ok, message="Проверь введённые данные.", status=400):
    if not ok:
        raise Invalid(message, status)


def number(n):
    require(type(n) is int and 0 < n < 10**14)
    return n


def label(value, limit=100):
    require(isinstance(value, str))
    name = " ".join(value.split())
    require(0 < len(name) <= limit and not any(ch in name for ch in "\0<>"))
    return name


def period(value):
    require(isinstance(value, str) and re.fullmatch(r"20\d\d-(0[1-9]|1[012])", value))
    start = date.fromisoformat(value + "-01")
    return tuple(str(d) for d in ((start-timedelta(days=1)).replace(day=1), start,
                                  (start+timedelta(days=32)).replace(day=1)))


async def overview(db, core, uid, body, profile):
    currency = body.get("currency") or profile["currency"]
    require(currency in core.CURRENCIES)
    month = body.get("month") or core.today()[:7]
    prev, start, end = period(month)
    # No mixed-currency totals. The available balances stay independent.
    totals = await db.fetch("""SELECT currency, SUM(CASE WHEN type='income' THEN amount_minor
            ELSE -amount_minor END) AS delta FROM transactions WHERE user_id=$1 GROUP BY currency""", uid)
    balances = {r["currency"]:int(r["delta"]) for r in totals}
    initial = profile["initial_currency"] or profile["currency"]
    balances[initial] = balances.get(initial, 0) + (profile["initial_balance_minor"] or 0)
    balances.setdefault(profile["currency"], 0)
    cats = await db.fetch("SELECT id,name,type FROM categories WHERE user_id=$1 ORDER BY name,id", uid)
    daily, groups = {}, {}
    amounts = {"income":0, "expense":0, "previous_income":0, "previous_expense":0}
    rows = await db.fetch("""SELECT left(created_at,10) AS day, type,category_id,sum(amount_minor) AS cents
        FROM transactions WHERE user_id=$1 AND currency=$2 AND created_at>=$3 AND created_at<$4
        GROUP BY 1,2,3 ORDER BY 1""", uid,currency,prev,end)
    for day, kind, cid, value in rows:
        cents = int(value)
        amounts[("previous_" if day < start else "") + kind] += cents
        if day >= start:
            daily.setdefault(day, {"expense":0,"income":0})[kind] += cents
            if kind == "expense":
                groups[cid or 0] = groups.get(cid or 0, 0) + cents
    budgets = await db.fetch("""SELECT id,category_id,amount_minor AS cents FROM budgets
        WHERE user_id=$1 AND currency=$2 ORDER BY id""", uid,currency)
    goals = await db.fetch("""SELECT g.id,g.name,g.emoji,g.currency,
        COALESCE(SUM(CASE WHEN t.kind='add' THEN t.amount_minor ELSE -t.amount_minor END),0) AS cents
        FROM savings_goals g LEFT JOIN savings_transactions t ON t.goal_id=g.id AND t.user_id=g.user_id
        WHERE g.user_id=$1 GROUP BY g.id ORDER BY g.id""", uid)
    schedules = await db.fetch("""SELECT r.id,r.description,r.amount_minor AS cents,r.currency,
        r.period,r.next_date,r.active,(SELECT count(*) FROM recurring_runs s
        WHERE s.rule_id=r.id AND s.status='pending') AS pending
        FROM recurring r WHERE r.user_id=$1 ORDER BY r.next_date,r.id""", uid)
    top = await db.fetch("""SELECT id,description,amount_minor AS cents,category_id,type,currency,created_at,
        xmin::text AS version FROM transactions WHERE user_id=$1 AND currency=$2 AND type='expense'
        AND created_at>=$3 AND created_at<$4 ORDER BY amount_minor DESC,id DESC LIMIT 5""",uid,currency,start,end)
    return dict(currency=currency, base=profile["currency"], currencies=core.CURRENCIES,
        today=core.today(), month=month, balances=balances, digest=profile["digest"] or "off",
        categories=[dict(r) for r in cats], amounts=amounts, daily=daily, groups=groups,
        budgets=[dict(r) for r in budgets], goals=[dict(r,cents=int(r["cents"])) for r in goals],
        recurring=[dict(r) for r in schedules], top=[dict(r) for r in top],
        recent=await history(db,uid,dict(currency=currency,month=month),5))


async def conversion_inputs(db, uid, month):
    prev, start, end = period(month)
    # Group equal amounts first, then round each amount before multiplying its
    # count, just as the Telegram reports round each individual operation.
    rows = await db.fetch("""SELECT left(created_at,10) AS day,type,category_id,
        currency,amount_minor,count(*) AS copies FROM transactions
        WHERE user_id=$1 AND created_at>=$2 AND created_at<$3
        GROUP BY 1,2,3,4,5""", uid, prev, end)
    top = await db.fetch("""SELECT id,description,cents,category_id,type,currency,created_at,version
        FROM (SELECT id,description,amount_minor AS cents,category_id,type,currency,created_at,
            xmin::text AS version, row_number() OVER (
                PARTITION BY currency ORDER BY amount_minor DESC,id DESC) AS position
            FROM transactions WHERE user_id=$1 AND type='expense' AND created_at>=$2 AND created_at<$3
        ) ranked WHERE position<=5""", uid, start, end)
    recent = await history(db, uid, dict(month=month), 5)
    return start, rows, top, recent


async def project_currency(core, snapshot, inputs):
    start, rows, top, recent = inputs
    currency = snapshot["currency"]
    fx = core.FxReport()
    missing = set()

    async def convert(cents, source):
        if not cents:
            return 0
        try:
            return await fx.cents(Decimal(cents) / 100, source, currency)
        except core.RateMissing:
            missing.add(source)
            return None

    def add(a, b):
        return None if a is None or b is None else a+b

    amounts = dict.fromkeys(snapshot["amounts"], 0)
    daily, groups = {}, {}
    for row in rows:
        day, kind, cid, source, cents, copies = row
        each = await convert(cents, source)
        value = None if each is None else each*copies
        key = ("previous_" if day < start else "") + kind
        amounts[key] = add(amounts[key], value)
        if day >= start:
            bucket = daily.setdefault(day, {"expense":0, "income":0})
            bucket[kind] = add(bucket[kind], value)
            if kind == "expense":
                groups[cid or 0] = add(groups.get(cid or 0, 0), value)

    balance = 0
    for source, cents in snapshot["balances"].items():
        balance = add(balance, await convert(cents, source))
    goals = {g["id"]: await convert(g["cents"], g["currency"]) for g in snapshot["goals"]}

    async def show(row):
        return dict(row, equivalent=await convert(row["cents"], row["currency"]))

    ranked = [await show(row) for row in top]
    ranked = [] if amounts["expense"] is None else sorted(
        ranked, key=lambda row: (row["equivalent"], row["id"]), reverse=True)[:5]
    return dict(balance=balance, amounts=amounts, daily=daily, groups=groups,
                goals=goals, top=ranked, recent=[await show(row) for row in recent["items"]],
                missing=sorted(missing), rates=list(fx.used.values()))


async def history(db, uid, body, size=30):
    args = [uid]
    where = ["user_id=$1"]

    def add(expr, value):
        args.append(value)
        where.append(expr.replace("?", f"${len(args)}"))

    if body.get("month"):
        _, start, end = period(body["month"])
        add("created_at>=?",start)
        add("created_at<?",end)
    if body.get("day"):
        day = label(body["day"], 10)
        require(date.fromisoformat(day).isoformat() == day and day[:7] == body.get("month"))
        add("created_at>=?", day)
        add("created_at<?", str(date.fromisoformat(day) + timedelta(days=1)))
    for column in ("type","currency","category_id"):
        if body.get(column):
            add(f"{column}=?", number(body[column]) if column=="category_id" else label(body[column],12))
    if body.get("search"):
        add("strpos(lower(COALESCE(description,'')),lower(?))>0",label(body["search"]))
    if body.get("after"):
        cursor = body["after"]
        require(isinstance(cursor, list) and len(cursor)==2)
        args.extend([label(cursor[0],32),number(cursor[1])])
        where.append(f"(created_at,id)<(${len(args)-1},${len(args)})")
    rows = await db.fetch(f"""SELECT id,description,amount_minor AS cents,category_id,type,currency,
        created_at,xmin::text AS version FROM transactions WHERE {' AND '.join(where)}
        ORDER BY created_at DESC,id DESC LIMIT {size+1}""",*args)
    return {"items":[dict(r) for r in rows[:size]],"more":len(rows)>size}


async def mutate(db, core, uid, body, profile):
    action = body["action"]
    kind = body.get("type","expense")
    cur = body.get("currency",profile["currency"])
    require(kind in ("expense","income") and cur in core.CURRENCIES)
    if action in ("edit","delete"):
        tx = await db.fetchrow("""SELECT xmin::text AS version,type,currency FROM transactions
                WHERE user_id=$1 AND id=$2 FOR UPDATE""",uid,number(body.get("id")))
        require(tx, "Операция недоступна.",404)
        require(tx["version"]==body.get("version"),"Запись изменилась. Обнови данные и открой её снова.",409)
        if action=="delete":
            await db.execute("DELETE FROM transactions WHERE user_id=$1 AND id=$2",uid,body["id"])
            return
        require(kind==tx["type"] and cur==tx["currency"],"Тип и валюту нельзя менять.")
    if action in ("add","edit","limit"):
        cid = number(body.get("category_id"))
        require(await db.fetchval("""SELECT id FROM categories WHERE user_id=$1 AND id=$2
            AND type=$3 FOR SHARE""",uid,cid,kind), "Выбери доступную категорию.")
        cents = number(body.get("cents"))
        if action=="limit":
            require(kind=="expense")
            budget = await db.fetchrow("""SELECT id,currency FROM budgets
                WHERE user_id=$1 AND category_id=$2 FOR UPDATE""",uid,cid)
            if budget:
                require(budget["currency"]==cur,"Для этой категории уже есть бюджет в другой валюте.")
                await db.execute("UPDATE budgets SET amount_minor=$1 WHERE id=$2 AND user_id=$3",
                                 cents,budget["id"],uid)
            else:
                await db.execute("""INSERT INTO budgets(user_id,category_id,currency,amount_minor)
                    VALUES($1,$2,$3,$4)""",uid,cid,cur,cents)
            return
        desc = label(body.get("description"))
        if action=="add":
            await core.save_transaction(uid,cents/100,cur,cid,desc,kind)
        else:
            await db.execute("""UPDATE transactions SET category_id=$1, description=$2,amount_minor=$3
                WHERE user_id=$4 AND id=$5""",cid,desc,cents,uid,body["id"])
    elif action=="unlimit":
        await db.execute("DELETE FROM budgets WHERE user_id=$1 AND id=$2",uid,number(body.get("id")))
    elif action in ("newCategory","rename","removeCategory"):
        if action!="newCategory":
            cid=number(body.get("id"))
            require(await db.fetchval("""SELECT id FROM categories WHERE user_id=$1 AND id=$2
                        AND type=$3 FOR UPDATE""",uid,cid,kind),"Категория недоступна.",404)
        if action=="removeCategory":
            for table in ("transactions","rules","budgets","recurring"):
                require(not await db.fetchval(f"SELECT 1 FROM {table} WHERE user_id=$1 AND category_id=$2 LIMIT 1",
                        uid,cid),"Категория используется. Сначала перенеси связанные записи.",409)
            require(await db.fetchval("SELECT count(*) FROM categories WHERE user_id=$1 AND type=$2",uid,kind)>1,
                    "Нужна хотя бы одна категория.")
            await db.execute("DELETE FROM categories WHERE id=$1 AND user_id=$2",cid,uid)
        else:
            name=label(body.get("name"),40)
            entries=await db.fetch("SELECT id,name FROM categories WHERE user_id=$1 AND type=$2",uid,kind)
            require(not any(r["name"].casefold()==name.casefold() and
                            (action=="newCategory" or r["id"]!=cid) for r in entries),"Это название уже занято.")
            if action=="newCategory":
                await core.add_category(uid,name,kind)
            else:
                await db.execute("UPDATE categories SET name=$1 WHERE user_id=$2 AND id=$3",name,uid,cid)
    elif action=="goal":
        await core.create_savings_goal(uid,label(body.get("name"),40),"🎯",cur)
    elif action=="save":
        mode=body.get("mode")
        require(mode in ("add","take"))
        _,error=await core.record_savings(uid,number(body.get("id")),mode,number(body.get("cents"))/100)
        require(not error,error)
    elif action=="settings":
        digest=body.get("digest")
        require(digest in ("off","daily","weekly"))
        await db.execute("UPDATE users SET currency=$1,digest=$2 WHERE user_id=$3",cur,digest,uid)
    else:
        raise Invalid("Неизвестное действие.")


async def handle(request, core):
    auth = request.headers.get("Authorization","")
    require(auth.startswith("tma ") and len(auth)<8192,"Открой приложение из Telegram.",401)
    uid = validate_init_data(auth[4:],core.TOKEN,3600)["user"]["id"]
    require(request.content_type=="application/json" and (request.content_length or 0)<=8192)
    body = await request.json()
    require(isinstance(body,dict) and isinstance(body.get("action"),str))
    pool = await core.get_pg_pool()
    async with pool.acquire() as db, db.transaction():
        token = delivery.connection.set(db)
        try:
            await db.execute("SELECT pg_advisory_xact_lock($1::bigint)",uid)
            profile = await db.fetchrow("SELECT * FROM users WHERE user_id=$1",uid)
            if not profile:
                await core.ensure_user(uid)
                profile = await db.fetchrow("SELECT * FROM users WHERE user_id=$1",uid)
            if body["action"]=="overview":
                mode = body.get("mode", "native")
                require(mode in ("native", "converted"))
                for kind in ("expense","income"):
                    await core.get_categories(uid,kind)
                snapshot = await overview(db,core,uid,body,profile)
                inputs = await conversion_inputs(db,uid,snapshot["month"]) if mode=="converted" else None
            elif body["action"]=="history":
                return await history(db,uid,body)
            elif body["action"]=="export":
                return await core.build_excel(uid)
            else:
                key=body.get("request_id")
                require(isinstance(key,str) and re.fullmatch("[a-f0-9-]{32,36}",key))
                fingerprint=hashlib.sha256(json.dumps(body,sort_keys=True).encode()).hexdigest()
                saved=await db.fetchval("""INSERT INTO mini_requests(user_id,request_id,fingerprint)
                    VALUES($1,$2,$3) ON CONFLICT DO NOTHING RETURNING request_id""",uid,key,fingerprint)
                if saved:
                    await mutate(db,core,uid,body,profile)
                else:
                    old=await db.fetchval("SELECT fingerprint FROM mini_requests WHERE user_id=$1 AND request_id=$2",uid,key)
                    require(old==fingerprint,"Запрос уже обработан. Обнови данные.",409)
                return {"ok":True}
        finally:
            delivery.connection.reset(token)
    # External rate lookups must not hold a DB transaction or the user's lock.
    if inputs is not None:
        snapshot["converted"] = await project_currency(core,snapshot,inputs)
    return snapshot


async def install(app,core):
    await (await core.get_pg_pool()).execute(SCHEMA)

    async def api(request):
        try:
            result = await handle(request,core)
            if hasattr(result,"getvalue"):
                return web.Response(body=result.getvalue(),headers={**HEADERS,
                    "Content-Disposition":'attachment; filename="money-wealth.xlsx"'},
                    content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
            return web.json_response(result,headers=HEADERS)
        except InitDataError:
            status, text = 401, "Вход истёк. Закрой приложение и открой заново в Telegram."
        except Invalid as exc:
            status,text=exc.status,str(exc)
        except (ValueError,TypeError):
            status,text=400,"Проверь формат запроса."
        except Exception as exc:
            log.error("Mini API failure: %s",type(exc).__name__)
            status,text=503,"Не удалось получить ответ. Обнови данные."
        return web.json_response({"error":text},status=status,headers=HEADERS)

    async def asset(request):
        name=request.match_info.get("file") or "index.html"
        return web.FileResponse(ROOT / name,headers={**HEADERS,"Content-Security-Policy":
            "default-src 'self'; script-src 'self' https://telegram.org; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data:; connect-src 'self'; base-uri 'none'; object-src 'none'; form-action 'none'"})

    app.router.add_get("/app/",asset)
    app.router.add_get(r"/app/{file:app\.js|styles\.css}",asset)
    app.router.add_post("/api/mini",api)

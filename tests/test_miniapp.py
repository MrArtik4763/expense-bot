import hashlib
import hmac
import json
import time
import unittest
import uuid
from urllib.parse import urlencode
from unittest.mock import patch

from aiohttp.test_utils import TestClient, TestServer
from aiohttp import web
import test_delivery
import bot
import miniapp

TEST_KEY = "1000:local-not-a-token"


def signed(uid, stamp=None):
    data = {"auth_date": str(stamp or int(time.time())), "user": json.dumps({"id":uid,"first_name":"Demo"})}
    check = "\n".join(f"{key}={value}" for key,value in sorted(data.items()))
    secret = hmac.digest(b"WebAppData", TEST_KEY.encode(), "sha256")
    return urlencode(dict(data, hash=hmac.new(secret,check.encode(),hashlib.sha256).hexdigest()))


@unittest.skipUnless(test_delivery.DSN, "Requires TEST_DATABASE_URL")
class MiniAppTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        fixture = test_delivery.InboxTests("test_worker_and_savings")
        await fixture.asyncSetUp()
        self.fixture = fixture
        self.addAsyncCleanup(fixture.cleanup_db)
        self.pool = fixture.pool
        token = patch.object(bot, "TOKEN", TEST_KEY)
        token.start()
        self.addCleanup(token.stop)
        app = web.Application()
        await miniapp.install(app,bot)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def call(self,action,uid=101,status=200,**body):
        req = dict(action=action,request_id=uuid.uuid4().hex)
        req.update(body)
        response = await self.client.post("/api/mini",json=req,headers={"Authorization":"tma "+signed(uid)})
        result = await response.json()
        self.assertEqual(response.status,status,result)
        return result

    async def test_auth(self):
        for raw in ["",signed(101,1),signed(101,int(time.time())+500),signed(101).replace("101","202"),
                    signed(101)+"&user=bad",signed(-1)]:
            response=await self.client.post("/api/mini",json={"action":"overview"},headers={"Authorization":"tma "+raw})
            self.assertEqual(response.status,401)
        self.assertEqual(await self.pool.fetchval("SELECT count(*) FROM users"),0)
        for file in ("","app.js","styles.css"):
            self.assertEqual((await self.client.get("/app/"+file)).status,200)

    async def test_transactions(self):
        overview=await self.call("overview")
        cid=next(c["id"] for c in overview["categories"] if c["name"]=="Продукты")
        payload=dict(category_id=cid,cents=220,description="Батон",currency="BYN",type="expense")
        key=uuid.uuid4().hex
        for _ in range(2):
            await self.call("add",request_id=key,**payload)
        await self.call("add",request_id=key,status=409,**dict(payload,cents=3))
        await self.call("add",uid=202,status=400,**payload)
        await self.call("add",status=400,**dict(payload,cents=3.1))
        self.assertEqual(await self.fixture.count(),1)
        overview=await self.call("overview")
        self.assertEqual(overview["balances"]["BYN"],-220)
        self.assertEqual(overview["amounts"]["expense"],220)
        tx=overview["recent"]["items"][0]
        self.assertEqual((await bot.tx_full(101,tx["id"]))[1],2.20)
        await self.call("delete",uid=202,id=tx["id"],version=tx["version"],status=404)
        await self.call("edit",**dict(tx,cents=301))
        await self.call("edit",status=409,**dict(tx,cents=302))
        current=(await self.call("history",search="Бат",category_id=cid))["items"][0]
        self.assertEqual(current["cents"],301)
        await self.call("delete",id=current["id"],version=current["version"])
        self.assertEqual(await self.fixture.count(),0)
        await bot.save_transaction(101,4,"BYN",cid,"Кофе")
        self.assertEqual((await self.call("history"))["items"][0]["cents"],400)

    async def test_planning(self):
        await self.call("overview")
        await self.call("newCategory",name="Покупки")
        cid=next(c["id"] for c in (await self.call("overview"))["categories"] if c["name"]=="Покупки")
        await self.call("rename",id=cid,name="Хозтовары")
        await self.call("limit",category_id=cid,cents=2000)
        await self.call("removeCategory",id=cid,status=409)
        await self.call("goal",name="Отпуск")
        snap=await self.call("overview")
        self.assertEqual(snap["budgets"][0]["cents"],2000)
        await self.call("unlimit",id=snap["budgets"][0]["id"])
        await self.call("removeCategory",id=cid)
        gid=snap["goals"][0]["id"]
        await self.call("save",mode="add",id=gid,cents=123)
        await self.call("save",mode="take",id=gid,cents=124,status=400)
        await self.call("save",mode="add",id=gid,cents=20,uid=202,status=400)
        self.assertEqual((await self.call("overview"))["goals"][0]["cents"],123)
        await self.call("settings",currency="USD",digest="weekly")
        self.assertEqual((await bot.get_user(101))["currency"],"USD")

    async def test_budget_totals_match_chat_for_selected_currency_and_month(self):
        with patch.object(bot, "local_now", return_value=bot.datetime(2026, 12, 18)):
            snapshot = await self.call("overview", currency="BYN")
            cid = next(c["id"] for c in snapshot["categories"] if c["type"] == "expense")
            await self.call("limit", category_id=cid, cents=2000, currency="BYN")
            # Only the 325-minor-unit December BYN expense belongs in the budget.
            for cents, currency, kind, created_at in (
                (325, "BYN", "expense", "2026-12-01 00:00:00"),
                (1000, "EUR", "expense", "2026-12-15 12:00:00"),
                (980, "BYN", "income", "2026-12-15 12:00:00"),
                (777, "BYN", "expense", "2026-11-30 23:59:59"),
                (888, "BYN", "expense", "2027-01-01 00:00:00"),
            ):
                await self.pool.execute("""INSERT INTO transactions
                    (user_id,amount_minor,currency,category_id,type,created_at)
                    VALUES(101,$1,$2,$3,$4,$5)""", cents, currency, cid, kind, created_at)
            snapshot = await self.call("overview", currency="BYN")
            self.assertEqual(snapshot["groups"][str(cid)], 325)
            with patch.object(bot, "get_rates", return_value={"EUR": 1}) as rates:
                text, _ = await bot.budgets_view(101)
            self.assertIn(f"Потрачено {bot.fmt(3.25, 'BYN')}", text)
            rates.assert_not_called()

    async def test_pages(self):
        await self.call("overview")
        await self.pool.execute("""INSERT INTO transactions(user_id,amount_minor,currency,type,created_at)
            SELECT 101,i,'BYN','expense','2026-03-05 10:00:00' FROM generate_series(1,33) i""")
        first=await self.call("history",month="2026-03")
        self.assertTrue(first["more"])
        daily=await self.call("history",month="2026-03",day="2026-03-05")
        self.assertEqual(len(daily["items"]),30)
        self.assertFalse((await self.call("history",month="2026-03",day="2026-03-06"))["items"])
        await self.call("history",month="2026-03",day="2026-04-04",status=400)
        last=first["items"][-1]
        second=await self.call("history",month="2026-03",after=[last["created_at"],last["id"]])
        self.assertEqual(len(second["items"]),3)
        self.assertFalse((await self.call("history",uid=202))["items"])

    async def test_uncertain_list(self):
        await self.fixture.send(1,1,"Кофе 4\nНеизвестныйтовар 5")
        while await self.fixture.q.step():
            pass
        self.assertEqual(await self.fixture.count(),0)
        self.assertIn("Проверь категории",self.fixture.tg.session.call_args.args[1].text)

import asyncio
import hashlib
import hmac
import json
import time
import unittest
import uuid
from urllib.parse import urlencode
from unittest.mock import patch

from aiohttp.test_utils import TestClient, TestServer
import test_delivery
import test_bot
from unittest.mock import AsyncMock
import bot
import ingress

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
        self.intake = ingress.Ingress(self.pool, fixture.tg.id)
        with patch.dict(bot.os.environ, MINI_APP_ENABLED="1"), patch.object(bot, "MINI_READY", False):
            app = await bot.build_http_app(intake=self.intake)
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

    async def test_http_during_chat_startup(self):
        response = await self.client.get("/health")
        self.assertEqual(response.headers["X-Chat-Ready"], "0")
        self.assertEqual((await self.call("overview"))["amounts"]["expense"], 0)
        headers = {"X-Telegram-Bot-Api-Secret-Token": bot.WEBHOOK_SECRET}
        self.assertEqual((await self.client.post("/webhook", data="bad")).status, 403)
        for invalid in [{"update_id": True}, {"update_id": 41, "message": {}}]:
            response = await self.client.post("/webhook", json=invalid, headers=headers)
            self.assertEqual(response.status, 400)
        data = {"update_id": 41, "message": {"message_id": 22, "date": 1780000000,
                "chat": {"id": 101, "type": "private"}, "text": "Кофе 4",
                "from": {"id": 101, "is_bot": False, "first_name": "Test"}}}
        replies = await asyncio.gather(*(self.client.post("/webhook", json=data, headers=headers)
                                         for _ in range(5)))
        self.assertTrue(all(r.status == 200 for r in replies))
        self.assertTrue(all(r.headers.get("X-Inbox-Accepted") == "1" for r in replies))
        actions = [await r.json() for r in replies if r.content_type == "application/json"]
        self.assertEqual(actions, [{"method": "sendChatAction", "chat_id": 101, "action": "typing"}])
        self.assertEqual(await self.pool.fetchval("SELECT count(*) FROM bot_jobs"), 1)
        self.assertEqual(await self.fixture.count(), 0)
        worker = bot.delivery.Inbox(self.pool, self.fixture.tg, self.fixture.dp, self.intake)
        self.intake.ready.set()
        while await worker.step():
            pass
        self.assertEqual((await self.client.get("/health")).headers["X-Chat-Ready"], "1")
        self.assertEqual(await self.fixture.count(), 1)
        self.assertEqual((await self.call("overview"))["amounts"]["expense"], 400)
        self.fixture.tg.session.assert_awaited_once()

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

    async def test_chat_and_miniapp_edit_conflicts(self):
        cats = [c["id"] for c in (await self.call("overview"))["categories"] if c["type"]=="expense"]
        txid = await bot.save_transaction(101, 2, "BYN", cats[0], "Батон")
        cb = test_bot.FakeCallback("")
        state = AsyncMock()
        state.get_state.return_value = bot.EditState.text.state

        async def open_editor():
            cb.data = f"edit_{txid}"
            await bot.callback_handler(cb, state)
            state.get_data.return_value = state.update_data.call_args.kwargs
            return state.get_data.return_value["edit_ticket"]

        for mode, cents in (("text", 350), ("category", 450)):
            ticket = await open_editor()
            tx = (await self.call("history"))["items"][0]
            await self.call("edit", **dict(tx, cents=cents, description="Хлеб"))
            if mode == "text":
                cb.message.text = "Булка 9"
                await bot.edit_text(cb.message, state)
            else:
                cb.data = f"recategorize_{txid}_{cats[1]}_{ticket}"
                await bot.callback_handler(cb, state)
            self.assertIn("изменилась", cb.message.answers[-1][0])
            updated = (await self.call("history"))["items"][0]
            self.assertEqual((updated["cents"], updated["description"], updated["category_id"]),
                             (cents, "Хлеб", cats[0]))
        await open_editor()
        cb.message.text = "5,25"
        await bot.edit_text(cb.message, state)
        await self.call("edit", status=409, **updated)
        ticket = await open_editor()
        cb.data = f"recategorize_{txid}_{cats[1]}_{ticket}"
        await bot.callback_handler(cb, state)
        saved = (await self.call("history"))["items"][0]
        self.assertEqual((saved["cents"], saved["description"], saved["category_id"]), (525, "Хлеб", cats[1]))

    async def test_week_includes_seven_calendar_dates(self):
        await self.call("overview")
        await self.pool.execute("""INSERT INTO transactions(user_id,amount_minor,currency,type,created_at)
            VALUES (101,900,'BYN','expense','2024-02-23 23:59:59'),
                   (101,100,'BYN','expense','2024-02-24 00:00:00'),
                   (101,200,'BYN','expense','2024-02-29 23:59:59'),
                   (101,400,'BYN','expense','2024-03-01 00:00:00'),
                   (101,800,'BYN','expense','2024-03-02 00:00:00')""")
        cb = test_bot.FakeCallback("")
        cb.data = "stats_week"
        with patch.object(bot, "local_now", return_value=bot.datetime(2024, 3, 1, 21)):
            await bot.callback_handler(cb, AsyncMock())
        report = cb.message.answers[-1][0]
        self.assertIn("2024-02-24 — 2024-03-01", report)
        self.assertIn(bot.fmt(7, "BYN"), report)

    async def test_uncategorized_expenses(self):
        snap = await self.call("overview")
        cid = next(c["id"] for c in snap["categories"] if c["type"] == "expense")
        await bot.save_transaction(101, 4, "BYN", cid, "Кофе")
        await bot.save_transaction(101, 5, "BYN", cid, "Вода")
        await self.pool.execute("UPDATE transactions SET category_id=NULL WHERE description='Вода'")
        args = dict(category_id="none", type="expense", month=snap["month"], currency="BYN")
        items = (await self.call("history", **args))["items"]
        self.assertEqual([x["description"] for x in items], ["Вода"])
        self.assertFalse((await self.call("history", uid=202, **args))["items"])
        self.assertFalse((await self.call("history", **dict(args, currency="USD")))["items"])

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

"""Offline pricing and startup checks. No external credentials required."""
import os
import json
import unittest
from unittest.mock import patch
from types import SimpleNamespace
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
with patch.dict(os.environ, dict(CASES_ONLY="true",CASES_BOT_TOKEN="123456:fixture",
        PUBLIC_BASE_URL="https://example.test", DATABASE_URL="postgresql://localhost/unused",
        CASES_WEBHOOK_SECRET="test",ADMIN_IDS=""),clear=True):
    import bot


class Pricing(unittest.TestCase):
    def test_rub_feed(self):
        data = dict(success=True, time=10000, currency="RUB", items=[
            dict(market_hash_name="A",price=x) for x in ("-1","0","NaN","1.111","12.34","15")
        ])
        snap = bot.parse_rub_snapshot(json.dumps(data),10001)
        self.assertEqual(snap[2], {"A":1234})
        with patch.object(bot, "RUB_SNAPSHOT", snap):
            self.assertEqual(bot.market_quote("A", now=10001)["market_price_minor"],1234)
            self.assertIsNone(bot.market_quote("StatTrak™ A", now=10001)["market_price_minor"])
            self.assertIsNone(bot.market_quote("A", now=14000)["market_price_minor"])
            row = dict(fetched_at=bot.datetime.fromtimestamp(10000,bot.timezone.utc),
                       lowest_price="19,60 ₽",price_source="fixture")
            self.assertEqual(bot.market_quote("A",row,14000)["market_price_minor"],1960)
            self.assertIsNone(bot.market_quote("A",row,100000)["market_price_minor"])
        for bad in (dict(currency="USD"), dict(time=5000), dict(success=False), dict(items=[])):
            with self.assertRaises(ValueError):
                bot.parse_rub_snapshot(json.dumps({**data,**bad}),10001)

    def test_upgrade_rounding(self):
        self.assertEqual(bot.upgrade_basis_points(5000,12000),3125)
        self.assertEqual(bot.upgrade_basis_points(1500,80000),141)
        self.assertEqual(bot.upgrade_basis_points(30000,80000),2813)
        with self.assertRaises(ValueError):
            bot.upgrade_basis_points(12000,12000)

    def test_case_response_sizes_and_identity(self):
        data={"items":[{"id":7,"items":list(range(703))}]}
        def fetch(query):
            return json.loads(bot.case_response(data,SimpleNamespace(query=query)).text)
        self.assertEqual(fetch({"view":"shelf"})["items"][0]["items"],[0])
        self.assertEqual(len(fetch({"view":"compact"})["items"][0]["items"]),4)
        self.assertEqual(len(fetch({})["items"][0]["items"]),48)
        self.assertEqual(fetch({"case":"7"})["case"]["items"][-1],702)
        with self.assertRaises(bot.web.HTTPNotFound):
            fetch({"case":"8"})

    def test_reference(self):
        case = dict(reference_price_minor=0, price_minor=0, currency="RUB")
        pool = [dict(weight=3,value_minor=5000),dict(weight=1,value_minor=12000)]
        self.assertEqual(bot.reference_amount(case,pool),(6750,"RUB","estimate"))
        case.update(reference_price_minor=2900,currency="EUR")
        self.assertEqual(bot.reference_amount(case,pool),(2900,"EUR","configured"))

    def test_quotes(self):
        for price in ["1 234,56 ₽","1234.56","1,234.56 ₽"]:
            self.assertEqual(bot.steam_price_to_minor(price),123456)
        for price in [None,"",0,"-9","нет"]:
            self.assertIsNone(bot.steam_price_to_minor(price))


class Startup(unittest.IsolatedAsyncioTestCase):
    async def test_catalog_does_not_wait_for_import(self):
        import asyncio
        release = asyncio.Event()
        async def upstream():
            await release.wait()
            return True
        with patch.object(bot, "CASE_IMPORT_AFTER", 0), patch.object(bot, "CASE_IMPORT_TASK", None), \
                patch.object(bot, "CASES_RESPONSE_CACHE", None), patch.object(bot, "sync_case_catalog", upstream), \
                patch.object(bot, "build_cases_response", return_value={"items": [{"id": 1}]}):
            response = await asyncio.wait_for(bot.get_cases(None), timeout=1)
            self.assertEqual(response.status, 200)
            task = bot.CASE_IMPORT_TASK
            self.assertFalse(task.done())
            bot.schedule_case_import()
            self.assertIs(bot.CASE_IMPORT_TASK, task)
            release.set()
            await task
            self.assertIsNone(bot.CASES_RESPONSE_CACHE)
            bot.schedule_case_import()
            self.assertIs(bot.CASE_IMPORT_TASK, task)

    async def test_standalone(self):
        app=bot.create_app()
        paths={r.canonical for r in app.router.resources()}
        self.assertIn(bot.CASES_WEBHOOK_PATH, paths)
        self.assertNotIn(bot.WEBHOOK_PATH, paths)
        with patch.object(bot,"init_db"),patch.object(bot.Bot,"get_me",
                return_value=SimpleNamespace(username="fixture",id=123456)),patch.object(
                bot.Bot,"set_chat_menu_button"),patch.object(bot.Bot,"set_webhook") as hook:
            try:
                await bot.on_startup(app)
                hook.assert_awaited_once()
                self.assertEqual(hook.await_args.kwargs["url"],"https://example.test/telegram-webhook-cases")
            finally:
                await bot.on_cleanup(app)


if __name__=="__main__":
    unittest.main()

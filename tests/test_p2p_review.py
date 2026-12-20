import unittest
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import aiohttp
from aiohttp import web
from p2p_review import CARD_PREFIX, P2PSandbox, PREFIX, minor, reconcile, valid_link

ORDER = PREFIX + "sample"
ROW = {
    "deal_id": "91234", "operator_id": 70001, "amount_minor": 20800,
    "provider_order_id": ORDER, "provider_payment_id": "pay_test_example",
    "status": "pending", "pay_url": "https://pay.rollypay.io/pay/sandbox-example",
}
PAID = {
    "order_id": ORDER, "payment_id": ROW["provider_payment_id"], "test": True,
    "currency": "RUB", "amount": "208.00", "status": "paid", "event_type": "payment.paid",
}


class PaymentReviewTests(unittest.TestCase):
    def test_exact_fiat_and_official_link(self):
        self.assertEqual(minor("208,00"), 20800)
        for value in ("208.001", "-208", "Infinity", "", 208, "1e2"):
            with self.assertRaises(ValueError):
                minor(value)
        self.assertTrue(valid_link(ROW["pay_url"]))
        self.assertFalse(valid_link("https://pay.rollypay.io.example/pay/a"))
        self.assertFalse(valid_link("https://pay.rollypay.io@elsewhere.net/pay/a"))

    def test_only_exact_sandbox_payment_reaches_review(self):
        self.assertEqual(reconcile(ROW, PAID), "paid_review")
        for key, value in (("test", False), ("amount", "200.00"), ("currency", "EUR"),
                           ("payment_id", "not-this-one"), ("order_id", "shop-topup-364")):
            with self.subTest(key=key):
                with self.assertRaises(ValueError):
                    reconcile(ROW, {**PAID, key: value})
        self.assertEqual(reconcile(ROW, {**PAID, "event_type": "payment.underpaid", "status": "processing"}), "pending")
        self.assertEqual(reconcile({**ROW, "status": "expired"}, PAID), "late_paid_review")
        refund = {**PAID, "event_type": "payment.refunded", "status": "refunded"}
        self.assertEqual(reconcile({**ROW, "status": "paid_review"}, refund), "refunded")
        self.assertEqual(reconcile({**ROW, "status": "refunded"}, PAID), "refunded")


class FakeDB:
    def __init__(self):
        self.row = None
    @asynccontextmanager
    async def acquire(self):
        yield self
    @asynccontextmanager
    async def transaction(self):
        yield
    async def fetchval(self, sql, deal, owner, cents, order):
        if self.row:
            return None
        self.row = {**ROW, "deal_id": deal, "operator_id": owner, "amount_minor": cents,
                    "provider_order_id": order, "status": "creating", "provider_payment_id": None, "pay_url": None}
        return deal
    async def fetchrow(self, sql, *args):
        if len(args)==2 and (self.row["deal_id"],self.row["operator_id"])!=args:
            return None
        if len(args)==1 and self.row["provider_order_id"]!=args[0]:
            return None
        return dict(self.row)
    async def execute(self, sql, *args):
        self.assert_only_sandbox(sql)
        if "provider_payment_id=$2" in sql:
            self.row.update(provider_payment_id=args[1],pay_url=args[2],status="pending")
        elif "status=$2" in sql:
            self.row["status"]=args[1]
    @staticmethod
    def assert_only_sandbox(sql):
        if "wallet_" in sql:
            raise AssertionError("Must not touch the live balance")


class SandboxFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_private_panel_opens_only_own_card_and_hides_paid_link(self):
        db = FakeDB()
        db.row = dict(ROW)
        db.fetch = AsyncMock(return_value=[dict(ROW)])
        service = P2PSandbox(db, SimpleNamespace(), "mock-key", "https://rollypay.io")
        owner = SimpleNamespace(id=ROW["operator_id"])
        message = SimpleNamespace(text="/p2p@NEXORA", from_user=owner, answer=AsyncMock())
        await service.command(message)
        self.assertIn("личная панель", message.answer.call_args.args[0])
        self.assertEqual(db.fetch.call_args.args[1], owner.id)
        data = message.answer.call_args.kwargs["reply_markup"].inline_keyboard[0][0].callback_data
        self.assertEqual(data, CARD_PREFIX + ROW["deal_id"])
        message.answer.reset_mock()
        query = SimpleNamespace(data=data, message=message, from_user=SimpleNamespace(id=999), answer=AsyncMock())
        await service.callback(query)
        self.assertTrue(query.answer.call_args.kwargs["show_alert"])
        message.answer.assert_not_awaited()
        query.from_user = owner
        await service.callback(query)
        self.assertIn(ROW["pay_url"], message.answer.call_args.args[0])
        db.row["status"] = "paid_review"
        await service.callback(query)
        self.assertNotIn(ROW["pay_url"], message.answer.call_args.args[0])
        self.assertIn("В xRocket ничего не отправлено", message.answer.call_args.args[0])

    async def test_shortcut_creates_one_sandbox_invoice(self):
        service = P2PSandbox(None, None, "mock-key", "https://rollypay.io")
        service.create = AsyncMock(return_value=ROW)
        owner = SimpleNamespace(id=ROW["operator_id"])
        message = SimpleNamespace(text="/p2p 91234 208,00", from_user=owner, answer=AsyncMock())
        await service.command(message)
        service.create.assert_awaited_once_with("91234", owner.id, 20800)
        self.assertIn("ТЕСТ", message.answer.call_args.args[0])

    async def test_mock_create_duplicate_and_signed_handler_input(self):
        db=FakeDB()
        bot=SimpleNamespace(send_message=AsyncMock())
        calls=[]
        class HTTP:
            def __init__(self, **kw):pass
            async def __aenter__(self):return self
            async def __aexit__(self,*args):pass
            @asynccontextmanager
            async def post(self,url,**kw):
                request=kw["json"]
                calls.append(request)
                if request["test"] is not True:
                    raise AssertionError("No live payment calls allowed")
                assert kw["allow_redirects"] is False
                yield SimpleNamespace(
                    raise_for_status=lambda:None,
                    json=AsyncMock(return_value={
                        "test": True, "payment_currency":"RUB", "amount": "208.00",
                        "order_id":request["order_id"], "payment_id":ROW["provider_payment_id"],
                        "pay_url":ROW["pay_url"],
                    }),
                )
        service=P2PSandbox(db,bot,"mock-key","https://rollypay.io")
        with patch.object(aiohttp,"ClientSession",HTTP):
            row=await service.create("91234",70001,20800)
            self.assertEqual(row["status"],"pending")
            self.assertEqual(await service.create("91234",70001,20800),row)
            self.assertEqual(len(calls),1)
            with self.assertRaises(ValueError):
                await service.create("91234",70001,20000)
        payload={**PAID,"order_id":row["provider_order_id"]}
        with self.assertRaises(web.HTTPConflict):
            await service.webhook({**payload,"amount":"200.00"})
        await service.webhook(payload)
        await service.webhook(payload)
        self.assertEqual(db.row["status"],"paid_review")
        bot.send_message.assert_awaited_once()
        self.assertIn("В xRocket ничего не отправлено",bot.send_message.call_args.args[1])

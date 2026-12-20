import unittest
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import aiohttp

from p2p_payment_check import check_topup, parse_check, reconcile_payment

ROW = {"id": 362, "amount_minor": 20800, "currency": "RUB", "provider_payment_id": "pay_mock_362",
       "livemode": True, "status": "credited", "credited_at": object()}
PAID = {"payment_id": ROW["provider_payment_id"], "order_id": "362",
        "payment_currency": "RUB", "amount": "208.00", "status": "paid"}


class CheckTests(unittest.TestCase):
    def test_exact_value(self):
        self.assertEqual(parse_check("#362 208,00"), (362, 20800))
        for bad in ("362 208.001", "362 NaN", "362 2e2", "362 -208", "362", "0 208"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse_check(bad)

    def test_cannot_treat_other_test_or_refunded_payment_as_success(self):
        self.assertIn("NEXORA подтверждает зачисление", reconcile_payment(ROW, PAID))
        for field, rejected in (("order_id", "363"), ("payment_id", "pay_old"), ("test", True),
                                ("amount", "200.00"), ("payment_currency", "EUR")):
            with self.subTest(field=field):
                self.assertIn("не совпали", reconcile_payment(ROW, {**PAID, field: rejected}))
        self.assertNotIn("NEXORA подтверждает зачисление", reconcile_payment(ROW, {**PAID, "status": "refunded"}))
        self.assertIn("пока не подтверждено", reconcile_payment({**ROW, "credited_at": None}, PAID))


class ReadOnlyTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_reads_owned_invoice_and_official_status(self):
        store = SimpleNamespace(fetchrow=AsyncMock(return_value=ROW))
        @asynccontextmanager
        async def acquire():
            yield store
        calls = []
        class HTTP:
            def __init__(self, **kwargs):
                pass
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass
            @asynccontextmanager
            async def get(self, url, **kwargs):
                calls.append((url, kwargs))
                yield SimpleNamespace(status=200, json=AsyncMock(return_value=PAID))
        pool = SimpleNamespace(acquire=acquire)
        with patch.object(aiohttp, "ClientSession", HTTP):
            good = await check_topup(pool, 70001, "362 208", "mock-key", "https://rollypay.io")
            self.assertIn("подтверждает зачисление", good)
            self.assertIn("не подтверждает личность", good)
            query, invoice, owner = store.fetchrow.call_args.args
            self.assertIn("user_id=$2", query)
            self.assertEqual((invoice, owner), (362, 70001))
            self.assertIn("не совпадает", await check_topup(pool, 70001, "362 200", "mock-key", "https://rollypay.io"))
            store.fetchrow.return_value = None
            self.assertIn("не найден", await check_topup(pool, 71000, "362 208", "mock-key", "https://rollypay.io"))
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], "https://rollypay.io/api/v1/payments/pay_mock_362")
        self.assertIs(calls[0][1]["allow_redirects"], False)

"""Private operator-only RollyPay sandbox. Does not credit balances or release crypto."""
import asyncio
import logging
import re
import secrets
from decimal import Decimal
from html import escape
from urllib.parse import urlsplit

import aiohttp
from aiohttp import web
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, LinkPreviewOptions

logger = logging.getLogger(__name__)
PREFIX = "nexora-p2p-test-"
CARD_PREFIX = "nxp:card:"
DEAL = re.compile(r"[0-9]{1,14}\Z", re.ASCII)
AMOUNT = re.compile(r"[0-9]{1,6}(?:[.,][0-9]{1,2})?\Z", re.ASCII)
SCHEMA = """
CREATE TABLE IF NOT EXISTS p2p_sandbox_invoices (
    deal_id TEXT PRIMARY KEY, operator_id BIGINT NOT NULL,
    amount_minor BIGINT NOT NULL CHECK (amount_minor BETWEEN 1000 AND 10000000),
    provider_order_id TEXT NOT NULL UNIQUE,
    provider_payment_id TEXT UNIQUE, pay_url TEXT,
    status TEXT NOT NULL DEFAULT 'creating',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
"""


def minor(value):
    if not isinstance(value, str) or not AMOUNT.fullmatch(value):
        raise ValueError("Invalid ruble amount")
    cents = int(Decimal(value.replace(",", ".")) * 100)
    if not 1000 <= cents <= 10_000_000:
        raise ValueError("Expected 10–100 000 RUB")
    return cents


def money(cents):
    return f"{cents // 100}.{cents % 100:02d} ₽"


def valid_link(url):
    if not isinstance(url, str):
        return False
    try:
        p = urlsplit(url)
        return p.scheme == "https" and p.netloc == "pay.rollypay.io" and p.path.startswith("/pay/") and len(p.path) > 5
    except ValueError:
        return False


def reconcile(row, event):
    """Only call after authenticating the original webhook body."""
    if (
        event.get("test") is not True
        or event.get("order_id") != row["provider_order_id"]
        or event.get("payment_id") != row["provider_payment_id"]
        or event.get("currency") != "RUB"
    ):
        raise ValueError("Sandbox payment reference or currency mismatch")
    if minor(event.get("amount")) != row["amount_minor"]:
        raise ValueError("Sandbox payment amount mismatch")
    status = event.get("status")
    if status not in {"created", "processing", "paid", "canceled", "expired", "refunded", "chargeback"}:
        return row["status"]
    if event.get("event_type") != "payment." + status:
        return row["status"]
    current = row["status"]
    if current in {"refunded", "chargeback"}:
        return current
    if status in {"refunded", "chargeback"}:
        return status
    if status == "paid":
        return "late_paid_review" if current in {"expired", "canceled", "late_paid_review"} else "paid_review"
    if status in {"expired", "canceled"} and current not in {"paid_review", "late_paid_review"}:
        return status
    if status == "processing" and current == "pending":
        return "processing"
    return current


TEXT = {
    "creating": "Создаётся; не повторяй запрос, пока не проверишь его в RollyPay.",
    "needs_review": "Нет уверенного ответа RollyPay. Сверь запись в кабинете; второй счёт не создан.",
    "pending": "Ожидает тестовой оплаты.",
    "processing": "Тестовый платёж обрабатывается.",
    "paid_review": "RollyPay подтвердил тестовую оплату. В xRocket ничего не отправлено.",
    "late_paid_review": "Тестовая оплата поступила после отмены или истечения срока — нужна проверка.",
    "expired": "Тестовый счёт истёк.",
    "canceled": "Тестовый счёт отменён.",
    "refunded": "RollyPay сообщил о тестовом возврате.",
    "chargeback": "RollyPay сообщил об отмене тестовой оплаты после подтверждения.",
}
LABEL = {
    "creating": "Создаётся", "needs_review": "Нужна проверка",
    "pending": "Ожидает оплаты", "processing": "Обрабатывается",
    "paid_review": "Оплата подтверждена", "late_paid_review": "Оплачено поздно",
    "expired": "Истёк", "canceled": "Отменён",
    "refunded": "Возврат", "chargeback": "Отозван",
}


def card_button(deal_id, title):
    return InlineKeyboardButton(text=title, callback_data=CARD_PREFIX + deal_id)


class P2PSandbox:
    def __init__(self, pool, bot, api_key, api_base):
        self.pool, self.bot, self.api_key = pool, bot, api_key
        self.api_base = api_base.rstrip("/")

    async def setup(self):
        async with self.pool.acquire() as conn:
            await conn.execute(SCHEMA)

    async def lookup(self, deal_id, owner):
        async with self.pool.acquire() as conn:
            return await conn.fetchrow(
                "SELECT * FROM p2p_sandbox_invoices WHERE deal_id=$1 AND operator_id=$2", deal_id, owner
            )

    async def panel(self, message):
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                """SELECT deal_id, amount_minor, status FROM p2p_sandbox_invoices
                WHERE operator_id=$1 ORDER BY updated_at DESC, deal_id DESC LIMIT 8""",
                message.from_user.id,
            )
        buttons = [[card_button(row["deal_id"], (
            f"#{row['deal_id']} · {money(row['amount_minor'])} · {LABEL.get(row['status'], 'Проверить')}"
        ))] for row in rows]
        await message.answer(
            "🧪 NEXORA · личная панель P2P (тест)\n"
            "Создать счёт: /p2p номер_сделки сумма\nНапример: /p2p 123456 208\n\n"
            + ("Последние сделки:" if buttons else "Тестовых сделок пока нет."),
            reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons) if buttons else None,
        )

    async def show_card(self, message, row):
        state = row["status"]
        deal = row["deal_id"]
        caption = escape(
            f"🧪 ТЕСТ · NEXORA / xRocket #{deal}\n"
            f"Сумма: {money(row['amount_minor'])}\n{TEXT.get(state, 'Нужна проверка.')}"
        )
        buttons = []
        if state in {"pending", "processing"} and valid_link(row["pay_url"]):
            caption += "\n\nТестовая ссылка (без списания):\n<code>" + escape(row["pay_url"]) + "</code>"
            buttons.append([InlineKeyboardButton(text="Открыть тестовую форму RollyPay", url=row["pay_url"])])
        buttons.append([card_button(deal, "Проверить статус")])
        await message.answer(caption, parse_mode="HTML", link_preview_options=LinkPreviewOptions(is_disabled=True),
                             reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons))

    async def callback(self, query):
        data = query.data or ""
        deal = data.removeprefix(CARD_PREFIX)
        if not data.startswith(CARD_PREFIX) or not DEAL.fullmatch(deal):
            await query.answer()
            return
        row = await self.lookup(deal, query.from_user.id)
        if not row:
            await query.answer("Тестовый счёт не найден.", show_alert=True)
            return
        await query.answer()
        await self.show_card(query.message, row)

    async def create(self, deal_id, owner, cents):
        order_id = PREFIX + secrets.token_hex(16)
        async with self.pool.acquire() as conn:
            inserted = await conn.fetchval(
                """INSERT INTO p2p_sandbox_invoices(deal_id,operator_id,amount_minor,provider_order_id)
                VALUES($1,$2,$3,$4) ON CONFLICT(deal_id) DO NOTHING RETURNING deal_id""",
                deal_id, owner, cents, order_id,
            )
        if not inserted:
            row = await self.lookup(deal_id, owner)
            if not row or row["amount_minor"] != cents:
                raise ValueError("Номер сделки уже связан с другим счётом.")
            return row
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=18)) as session:
                async with session.post(
                    self.api_base + "/api/v1/payments",
                    headers={"X-API-Key": self.api_key, "X-Nonce": secrets.token_hex(18)},
                    json={
                        "test": True, "payment_method": "sbp", "payment_currency": "RUB",
                        "amount": f"{cents // 100}.{cents % 100:02d}", "order_id": order_id,
                        "description": f"ТЕСТ NEXORA: расчёт по сделке xRocket #{deal_id}",
                    },
                    allow_redirects=False,
                ) as response:
                    response.raise_for_status()
                    payload = await response.json()
            payment_id, url = payload.get("payment_id"), payload.get("pay_url")
            if (
                payload.get("test") is not True or payload.get("order_id") != order_id
                or not isinstance(payment_id, str) or not payment_id
                or not valid_link(url) or payload.get("payment_currency") != "RUB"
                or minor(payload.get("amount")) != cents
            ):
                raise ValueError("Unverified sandbox invoice response")
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, AttributeError):
            async with self.pool.acquire() as conn:
                await conn.execute(
                    "UPDATE p2p_sandbox_invoices SET status='needs_review',updated_at=NOW() WHERE deal_id=$1",
                    deal_id,
                )
            return await self.lookup(deal_id, owner)
        async with self.pool.acquire() as conn:
            await conn.execute(
                """UPDATE p2p_sandbox_invoices SET provider_payment_id=$2,pay_url=$3,
                status='pending',updated_at=NOW() WHERE deal_id=$1""",
                deal_id, payment_id, url,
            )
        return await self.lookup(deal_id, owner)

    async def webhook(self, event):
        notice = None
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                row = await conn.fetchrow(
                    "SELECT * FROM p2p_sandbox_invoices WHERE provider_order_id=$1 FOR UPDATE",
                    event.get("order_id"),
                )
                if not row:
                    raise web.HTTPNotFound(text="Unknown sandbox order")
                if not row["provider_payment_id"]:
                    raise web.HTTPServiceUnavailable(text="Sandbox payment reference not persisted yet")
                try:
                    state = reconcile(row, event)
                except ValueError as e:
                    raise web.HTTPConflict(text=str(e)) from e
                if state != row["status"]:
                    await conn.execute(
                        "UPDATE p2p_sandbox_invoices SET status=$2,updated_at=NOW() WHERE deal_id=$1",
                        row["deal_id"], state,
                    )
                    if state in {"paid_review", "late_paid_review", "chargeback", "refunded"}:
                        notice = (row["operator_id"], row["deal_id"], row["amount_minor"], state)
        if notice:
            operator, deal, cents, state = notice
            try:
                await self.bot.send_message(
                    operator, f"🧪 NEXORA · тест · xRocket #{deal}\n{money(cents)}\n{TEXT[state]}",
                    reply_markup=InlineKeyboardMarkup(inline_keyboard=[[card_button(deal, "Проверить статус")]]),
                )
            except Exception:
                logger.warning("P2P sandbox: Telegram notification did not send; status is stored")
        return web.json_response({"ok": True, "test": True})

    async def command(self, message):
        args = (message.text or "").split()
        command = args[0].split("@")[0].lower() if args else ""
        if command == "/p2p" and len(args) == 1:
            await self.panel(message)
            return
        status_only = command == "/p2p_status"
        owner = message.from_user.id
        if len(args) != (2 if status_only else 3) or not DEAL.fullmatch(args[1]):
            await message.answer("Панель: /p2p\nНовый тестовый счёт: /p2p НОМЕР_ОРДЕРА СУММА")
            return
        try:
            row = await (self.lookup(args[1], owner) if status_only else self.create(args[1], owner, minor(args[2])))
        except ValueError:
            await message.answer("Сверь номер сделки и сумму. Повторный счёт не создан.")
            return
        if not row:
            await message.answer("Такой тестовый счёт не найден.")
            return
        await self.show_card(message, row)

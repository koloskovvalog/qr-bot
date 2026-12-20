"""Read-only cross-check of the operator's own existing NEXORA top-ups."""
import asyncio
import re
import secrets
from decimal import Decimal

import aiohttp

API = "https://rollypay.io"
PAYMENT_ID = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")
TOPUP_ID = re.compile(r"#?([1-9][0-9]{0,17})\Z")
AMOUNT = re.compile(r"[0-9]{1,6}(?:[.,][0-9]{1,2})?\Z")
LABELS = {
    "created": "Счёт ожидает оплаты.",
    "processing": "Оплата пока обрабатывается.",
    "expired": "Срок счёта истёк.",
    "canceled": "Счёт отменён.",
    "refunded": "RollyPay сообщает о возврате.",
    "chargeback": "RollyPay сообщает об отмене после оплаты.",
}
BOUNDARY = "Эта сверка не подтверждает личность плательщика или связь с ордером xRocket."


def minor(text):
    if not isinstance(text, str) or not AMOUNT.fullmatch(text):
        raise ValueError("Invalid money")
    value = int(Decimal(text.replace(",", ".")) * 100)
    if not 1000 <= value <= 10000000:
        raise ValueError("Amount outside NEXORA limits")
    return value


def parse_check(arguments):
    parts = (arguments or "").split()
    if len(parts) != 2 or not (topup := TOPUP_ID.fullmatch(parts[0])):
        raise ValueError("Expected invoice and amount")
    return int(topup.group(1)), minor(parts[1])


def reconcile_payment(row, payment):
    if not isinstance(payment, dict):
        return "Не удалось сверить ответ RollyPay."
    try:
        if (payment.get("payment_id") != row["provider_payment_id"]
                or str(payment.get("order_id")) != str(row["id"])
                or payment.get("payment_currency") != "RUB"
                or minor(payment.get("amount")) != row["amount_minor"]
                or payment.get("test", False) is not False):
            return "Данные RollyPay не совпали со счётом NEXORA. Нужна ручная проверка."
    except ValueError:
        return "RollyPay вернул некорректную сумму. Нужна ручная проверка."
    status = payment.get("status")
    if not isinstance(status, str):
        return "Статус RollyPay неизвестен. Нужна ручная проверка."
    if row["status"] in {"refunded", "chargeback"}:
        return LABELS[row["status"]] + " Нужна ручная проверка."
    if status == "paid":
        if row["status"] == "credited" and row["credited_at"] is not None:
            return "RollyPay подтверждает оплату, а NEXORA подтверждает зачисление."
        return "RollyPay подтверждает оплату, но зачисление в NEXORA пока не подтверждено."
    if row["status"] == "credited" and status not in {"refunded", "chargeback"}:
        return "Текущий статус RollyPay и зачисление NEXORA расходятся. Нужна ручная проверка."
    return LABELS.get(status, "Статус RollyPay неизвестен. Нужна ручная проверка.")


async def check_topup(pool, operator, arguments, api_key, api_base):
    try:
        topup_id, expected = parse_check(arguments)
    except ValueError:
        return "Пример: /p2p_check 362 208.00. Укажи номер счёта NEXORA и ожидаемую сумму в рублях."
    if not api_key or api_base.rstrip("/") != API:
        return "Проверка недоступна: не настроен официальный API RollyPay."
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """SELECT id, amount_minor, currency, provider_payment_id, livemode, status, credited_at
               FROM wallet_topups WHERE id=$1 AND user_id=$2 AND idempotency_key LIKE 'rollypay-%'""",
            topup_id, operator,
        )
    if not row:
        return "Такой счёт RollyPay в твоём NEXORA не найден."
    if row["livemode"] is not True:
        return "Это тестовый счёт, он не подтверждает поступление денег."
    if row["currency"] != "RUB" or row["amount_minor"] != expected:
        return "Указанная сумма или валюта не совпадает со счётом NEXORA."
    payment_id = row["provider_payment_id"]
    text = f"Счёт NEXORA #{topup_id} · {expected // 100}.{expected % 100:02d} ₽\n"
    if not isinstance(payment_id, str) or not PAYMENT_ID.fullmatch(payment_id):
        return text + "У счёта пока нет подтверждённого ID RollyPay."
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
            async with session.get(
                f"{API}/api/v1/payments/{payment_id}",
                headers={"X-API-Key": api_key, "X-Nonce": secrets.token_hex(18)},
                allow_redirects=False,
            ) as response:
                if response.status != 200:
                    return text + "RollyPay пока не подтвердил статус. Сверь в кабинете."
                payment = await response.json(content_type=None)
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
        return text + "RollyPay недоступен. Проверь счёт в кабинете."
    return text + reconcile_payment(row, payment) + "\n" + BOUNDARY

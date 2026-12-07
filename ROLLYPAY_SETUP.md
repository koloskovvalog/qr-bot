# NEXORA — RollyPay setup

## Render environment

Set these variables on the NEXORA web service:

- `ROLLYPAY_API_KEY` — API key issued for the RollyPay terminal.
- `ROLLYPAY_SIGNING_SECRET` — signing secret issued for the same terminal.
- `ROLLYPAY_TEST_MODE` — `true` only while testing with RollyPay Sandbox; set to `false` for live payments.
- `ROLLYPAY_API_BASE` — optional; defaults to `https://rollypay.io`.

Do not commit credentials to GitHub or send them in chat.

## RollyPay callback

Configure the terminal callback URL as:

```
https://<your-public-domain>/api/webhooks/rollypay
```

The endpoint verifies `X-Signature` as HMAC-SHA256 over `<X-Timestamp>.<raw request body>` using `ROLLYPAY_SIGNING_SECRET`. It accepts signed `payment.paid`, `payment.canceled`, `payment.expired`, `payment.refunded`, and `payment.chargeback` events.

## Telegram commands

- `/balance` — view the user's NEXORA internal purchase balance.
- `/topup 500` — create a payment for 500 RUB.
- `/topup` — show preset top-up buttons.

Top-ups are limited to 500–100,000 RUB. The bot sends a RollyPay payment link directly in Telegram. The balance is credited only after a valid signed `payment.paid` callback with matching order ID, payment ID, amount, currency, and test/live mode.

The internal balance is for NEXORA purchases only; no user cash-out is implemented.

## Deployment note

The GitHub branch `feature/rollypay-nexora` is intentionally separate from `main`. Review and test it before merging or deploying to the production service.

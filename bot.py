import asyncio
from pathlib import Path
import hashlib
import html
import hmac
import json
import logging
import os
import time
import secrets
import re
from decimal import Decimal, InvalidOperation
from datetime import datetime, timezone, timedelta
from urllib.parse import parse_qsl, urlencode

import asyncpg
import aiohttp
from aiohttp import web
from aiogram import Bot, Dispatcher, types, F
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.filters import Command
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo, MenuButtonWebApp
from aiogram.webhook.aiohttp_server import SimpleRequestHandler, setup_application
from p2p_review import CARD_PREFIX as P2P_CARD_PREFIX, P2PSandbox, PREFIX as P2P_TEST_ORDER_PREFIX


# ============================================================
# CONFIG
# ============================================================

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("qr_bot_pro")

STATIC_DIR = Path(__file__).resolve().parent / "static"
NEXORA_P2P_SANDBOX = os.getenv("NEXORA_P2P_SANDBOX", "").strip() == "1"
p2p_sandbox = None
CASES_ONLY = os.getenv("CASES_ONLY", "").strip().lower() in {"1", "true", "yes"}
CASES_BOT_TOKEN = os.getenv("CASES_BOT_TOKEN", "").strip()
if CASES_ONLY and not CASES_BOT_TOKEN:
    raise RuntimeError("Укажите CASES_BOT_TOKEN для ShirpDrop")
BOT_TOKEN = "" if CASES_ONLY else os.environ["BOT_TOKEN"].strip()
DATABASE_URL = os.environ["DATABASE_URL"]
PUBLIC_BASE_URL = (os.getenv("PUBLIC_BASE_URL") or os.getenv("RENDER_EXTERNAL_URL", "")).strip().rstrip("/")
CASES_APP_URL = os.getenv("CASES_APP_URL", f"{PUBLIC_BASE_URL}/cases").rstrip("/")
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "")
CASES_WEBHOOK_SECRET = os.getenv("CASES_WEBHOOK_SECRET", "").strip()
APISKINS_API_KEY = os.getenv("APISKINS_API_KEY", "").strip()
CS2SELL_API_KEY = os.getenv("CS2SELL_API_KEY", "").strip()
TELEBOTLY_PAY_KEY = os.getenv("TELEBOTLY_PAY_KEY", "").strip()
TELEBOTLY_WEBHOOK_SECRET = os.getenv("TELEBOTLY_WEBHOOK_SECRET", "").strip()
TELEBOTLY_API_BASE = "https://api.telebotly.app/v1"
ROLLYPAY_API_KEY = os.getenv("ROLLYPAY_API_KEY", "").strip()
ROLLYPAY_SIGNING_SECRET = os.getenv("ROLLYPAY_SIGNING_SECRET", "").strip()
ROLLYPAY_API_BASE = os.getenv("ROLLYPAY_API_BASE", "https://rollypay.io").rstrip("/")
ROLLYPAY_TEST_MODE = os.getenv("ROLLYPAY_TEST_MODE", "false").strip().lower() in {"1", "true", "yes", "on"}
PLATEGA_MERCHANT_ID = os.getenv("PLATEGA_MERCHANT_ID", "").strip()
PLATEGA_SECRET = (os.getenv("PLATEGA_SECRET") or os.getenv("PLATEGA_API_SECRET") or os.getenv("PLATEGA_API_KEY") or "").strip()
PLATEGA_API_BASE = os.getenv("PLATEGA_API_BASE", "https://api.payplatform.cc").rstrip("/")
logger.info("Platega configuration: merchant_id=%s secret_configured=%s api_base=%s", bool(PLATEGA_MERCHANT_ID), bool(PLATEGA_SECRET), PLATEGA_API_BASE)
CS2SELL_WEBHOOK_SECRET = os.getenv("CS2SELL_WEBHOOK_SECRET", "").strip()
SKINSNODE_CLIENT_ID = os.getenv("SKINSNODE_CLIENT_ID", "").strip()
SKINSNODE_CLIENT_SECRET = os.getenv("SKINSNODE_CLIENT_SECRET", "").strip()
CS2SELL_PARTNER_DEPOSITS_CONFIRMED = os.getenv("CS2SELL_PARTNER_DEPOSITS_CONFIRMED", "").lower() == "true"
SKINSNODE_DEPOSITS_CONFIRMED = os.getenv("SKINSNODE_DEPOSITS_CONFIRMED", "").lower() == "true"
SKINSNODE_WITHDRAWALS_CONFIRMED = os.getenv("SKINSNODE_WITHDRAWALS_CONFIRMED", "").lower() == "true"
APISKINS_COOLDOWN_UNTIL = 0
OPENSKIN_RETRY_AT = 0.0
USD_RUB_RATE = None
USD_RUB_RATE_AT = 0
CS2_PRICE_USABLE_TTL_SECONDS = 24 * 60 * 60
CS2_PRICE_REFRESH_TTL_SECONDS = 6 * 60 * 60
PORT = int(os.getenv("PORT", "10000"))
WEBHOOK_PATH = "/telegram-webhook"
CASES_WEBHOOK_PATH = "/telegram-webhook-cases"

ADMIN_IDS = {
    int(value.strip())
    for value in os.getenv("ADMIN_IDS", "").split(",")
    if value.strip()
}
NEXORA_VERIFICATION_CODE = os.getenv("NEXORA_VERIFICATION_CODE", "").strip()

bot = Bot(token=BOT_TOKEN) if BOT_TOKEN else None
dp = Dispatcher()
cases_bot = Bot(token=CASES_BOT_TOKEN) if CASES_BOT_TOKEN else None
cases_dp = Dispatcher()

db: asyncpg.Pool | None = None
CS2_CATALOG_CACHE = {}
CS2_CATALOG_CACHE_AT = {}
CASES_RESPONSE_CACHE = None
CASES_RESPONSE_CACHE_AT = 0
CASES_RESPONSE_CACHE_TTL = 90
CASE_IMPORT_TASK = None
CASE_IMPORT_AFTER = 0.0
CASE_SKIN_IMAGES = {}
CASE_FALLBACK_IMAGE = None
CASES_RESPONSE_LOCK = asyncio.Lock()
CS2_PRICE_QUEUE = asyncio.Queue()
CS2_PRICE_QUEUED = set()
CS2_PRICE_WORKER_TASK = None
CS2_PRICE_WORKER_TASK_2 = None
CS2_PRICE_WARMUP_TASK = None


# ============================================================
# DATABASE
# ============================================================


async def init_db():
    global db

    db = await asyncpg.create_pool(
        DATABASE_URL,
        min_size=1,
        max_size=5,
        ssl="require",
    )

    async with db.acquire() as conn:
        async with conn.transaction():
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS products (
                    id BIGSERIAL PRIMARY KEY,
                    title TEXT NOT NULL DEFAULT '',
                    description TEXT NOT NULL DEFAULT '',
                    price_minor BIGINT NOT NULL DEFAULT 100,
                    currency TEXT NOT NULL DEFAULT 'RUB',
                    active BOOLEAN NOT NULL DEFAULT TRUE,
                    stock_quantity INTEGER NOT NULL DEFAULT -1,
                    category TEXT NOT NULL DEFAULT '',
                    image_url TEXT,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );

                CREATE TABLE IF NOT EXISTS orders (
                    id BIGSERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL,
                    username TEXT,
                    product_id BIGINT REFERENCES products(id),
                    product_title TEXT NOT NULL DEFAULT '',
                    amount_minor BIGINT NOT NULL DEFAULT 100,
                    currency TEXT NOT NULL DEFAULT 'RUB',
                    status TEXT NOT NULL DEFAULT 'new',
                    payment_group_id TEXT,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );

                CREATE TABLE IF NOT EXISTS audit_log (
                    id BIGSERIAL PRIMARY KEY,
                    actor_id BIGINT,
                    action TEXT NOT NULL,
                    details JSONB NOT NULL DEFAULT '{}'::jsonb,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );

                CREATE TABLE IF NOT EXISTS verified_payment_users (
                    user_id BIGINT PRIMARY KEY,
                    verified_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                CREATE TABLE IF NOT EXISTS payment_verification_pending (
                    user_id BIGINT PRIMARY KEY,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    blocked_until TIMESTAMPTZ
                );

                ALTER TABLE products
                    ADD COLUMN IF NOT EXISTS title TEXT NOT NULL DEFAULT '',
                    ADD COLUMN IF NOT EXISTS description TEXT NOT NULL DEFAULT '',
                    ADD COLUMN IF NOT EXISTS price_minor BIGINT NOT NULL DEFAULT 100,
                    ADD COLUMN IF NOT EXISTS currency TEXT NOT NULL DEFAULT 'RUB',
                    ADD COLUMN IF NOT EXISTS active BOOLEAN NOT NULL DEFAULT TRUE,
                    ADD COLUMN IF NOT EXISTS stock_quantity INTEGER NOT NULL DEFAULT -1,
                    ADD COLUMN IF NOT EXISTS category TEXT NOT NULL DEFAULT '',
                    ADD COLUMN IF NOT EXISTS image_url TEXT,
                    ADD COLUMN IF NOT EXISTS created_at TIMESTAMPTZ NOT NULL DEFAULT NOW();

                ALTER TABLE orders
    ADD COLUMN IF NOT EXISTS product_id BIGINT,
    ADD COLUMN IF NOT EXISTS username TEXT,
    ADD COLUMN IF NOT EXISTS product_title TEXT NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS amount_minor BIGINT NOT NULL DEFAULT 100,
    ADD COLUMN IF NOT EXISTS currency TEXT NOT NULL DEFAULT 'RUB',
    ADD COLUMN IF NOT EXISTS status TEXT NOT NULL DEFAULT 'new',
    ADD COLUMN IF NOT EXISTS payment_group_id TEXT,
    ADD COLUMN IF NOT EXISTS created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW();
    
                DO $$
                BEGIN
                    IF EXISTS (
                        SELECT 1 FROM information_schema.columns
                        WHERE table_name = 'products'
                        AND column_name = 'name'
                    ) THEN
                        EXECUTE '
                            UPDATE products
                            SET title = name
                            WHERE title = ''''
                        ';
                    END IF;
                END $$;

                UPDATE orders o
                SET product_title = p.title
                FROM products p
                WHERE o.product_id = p.id
                  AND o.product_title = '';

                CREATE TABLE IF NOT EXISTS payment_providers (
                    code TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    mode TEXT NOT NULL DEFAULT 'demo',
                    enabled BOOLEAN NOT NULL DEFAULT FALSE,
                    public_config JSONB NOT NULL DEFAULT '{}'::jsonb,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );

                CREATE TABLE IF NOT EXISTS payment_transactions (
                    id BIGSERIAL PRIMARY KEY,
                    order_id BIGINT NOT NULL REFERENCES orders(id),
                    user_id BIGINT NOT NULL,
                    provider_code TEXT NOT NULL REFERENCES payment_providers(code),
                    amount_minor BIGINT NOT NULL,
                    currency TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'demo_pending',
                    external_reference TEXT NOT NULL UNIQUE,
                    provider_transaction_id TEXT UNIQUE,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );

                ALTER TABLE payment_transactions
                    ADD COLUMN IF NOT EXISTS provider_transaction_id TEXT,
                    ADD COLUMN IF NOT EXISTS payment_url TEXT,
                    ADD COLUMN IF NOT EXISTS expires_at TIMESTAMPTZ;
                CREATE UNIQUE INDEX IF NOT EXISTS payment_provider_transaction_unique
                    ON payment_transactions(provider_transaction_id)
                    WHERE provider_transaction_id IS NOT NULL;

                CREATE INDEX IF NOT EXISTS orders_payment_group_idx
                    ON orders(payment_group_id);

                INSERT INTO payment_providers(code, title, mode, enabled, public_config)
                VALUES('platega', 'Platega', 'live', FALSE, '{"method":"SBP"}'::jsonb)
                ON CONFLICT(code) DO NOTHING;

                CREATE TABLE IF NOT EXISTS customer_profiles (
                    user_id BIGINT PRIMARY KEY,
                    referral_code TEXT NOT NULL UNIQUE,
                    referred_by BIGINT,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                CREATE TABLE IF NOT EXISTS loyalty_ledger (
                    id BIGSERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL,
                    order_id BIGINT REFERENCES orders(id),
                    points_delta INTEGER NOT NULL,
                    reason TEXT NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                CREATE UNIQUE INDEX IF NOT EXISTS loyalty_order_reward_unique
                    ON loyalty_ledger(user_id, order_id, reason)
                    WHERE order_id IS NOT NULL;

                CREATE TABLE IF NOT EXISTS wallet_accounts (
                    user_id BIGINT PRIMARY KEY,
                    balance_minor BIGINT NOT NULL DEFAULT 0 CHECK (balance_minor >= 0),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                CREATE TABLE IF NOT EXISTS wallet_ledger (
                    id BIGSERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL,
                    inventory_id BIGINT NOT NULL UNIQUE,
                    amount_minor BIGINT NOT NULL CHECK (amount_minor > 0),
                    currency TEXT NOT NULL DEFAULT 'RUB',
                    reason TEXT NOT NULL DEFAULT 'virtual_skin_sale',
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                CREATE INDEX IF NOT EXISTS idx_wallet_ledger_user
                    ON wallet_ledger(user_id, created_at DESC);



                CREATE TABLE IF NOT EXISTS steam_identities (
                    user_id BIGINT PRIMARY KEY,
                    steam_id64 TEXT NOT NULL UNIQUE,
                    trade_url TEXT,
                    verified_at TIMESTAMPTZ,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );

                CREATE TABLE IF NOT EXISTS steam_auth_states (
                    state TEXT PRIMARY KEY,
                    user_id BIGINT NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    consumed_at TIMESTAMPTZ
                );
                CREATE INDEX IF NOT EXISTS idx_steam_auth_states_created
                    ON steam_auth_states(created_at);

                CREATE TABLE IF NOT EXISTS cs2_skin_deposits (
                    id BIGSERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL,
                    provider TEXT NOT NULL,
                    external_id TEXT NOT NULL UNIQUE,
                    provider_deposit_id TEXT,
                    steam_id64 TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'created',
                    amount_usd_cents BIGINT,
                    amount_rub_minor BIGINT,
                    provider_payload JSONB NOT NULL DEFAULT '{}'::jsonb,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                CREATE INDEX IF NOT EXISTS idx_cs2_skin_deposits_user
                    ON cs2_skin_deposits(user_id, created_at DESC);

                CREATE TABLE IF NOT EXISTS cs2_skin_withdrawals (
                    id BIGSERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL,
                    provider TEXT NOT NULL,
                    external_id TEXT NOT NULL UNIQUE,
                    provider_order_id TEXT,
                    steam_id64 TEXT NOT NULL,
                    market_hash_name TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'created',
                    amount_usd_cents BIGINT,
                    amount_rub_minor BIGINT,
                    provider_payload JSONB NOT NULL DEFAULT '{}'::jsonb,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                CREATE INDEX IF NOT EXISTS idx_cs2_skin_withdrawals_user
                    ON cs2_skin_withdrawals(user_id, created_at DESC);

                CREATE TABLE IF NOT EXISTS cs2_provider_webhook_events (
                    provider TEXT NOT NULL,
                    event_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    payload JSONB NOT NULL,
                    received_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    processed_at TIMESTAMPTZ,
                    PRIMARY KEY(provider, event_id)
                );

                CREATE TABLE IF NOT EXISTS wallet_external_ledger (
                    id BIGSERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL,
                    operation_id TEXT NOT NULL UNIQUE,
                    delta_minor BIGINT NOT NULL CHECK (delta_minor <> 0),
                    currency TEXT NOT NULL DEFAULT 'RUB',
                    reason TEXT NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                CREATE INDEX IF NOT EXISTS idx_wallet_external_ledger_user
                    ON wallet_external_ledger(user_id, created_at DESC);

                -- Separate cash balance: never mix real deposits with legacy demo credits.
                CREATE TABLE IF NOT EXISTS cash_wallet_accounts (
                    user_id BIGINT PRIMARY KEY,
                    balance_minor BIGINT NOT NULL DEFAULT 0 CHECK (balance_minor >= 0),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                CREATE TABLE IF NOT EXISTS cash_wallet_ledger (
                    id BIGSERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL,
                    operation_id TEXT NOT NULL UNIQUE,
                    amount_minor BIGINT NOT NULL CHECK (amount_minor > 0),
                    currency TEXT NOT NULL DEFAULT 'RUB',
                    reason TEXT NOT NULL DEFAULT 'telebotly_topup',
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                CREATE INDEX IF NOT EXISTS idx_cash_wallet_ledger_user
                    ON cash_wallet_ledger(user_id, created_at DESC);

                -- Allow negative ledger entries for purchases while keeping zero-value entries invalid.
                ALTER TABLE cash_wallet_ledger
                    DROP CONSTRAINT IF EXISTS cash_wallet_ledger_amount_minor_check;
                ALTER TABLE cash_wallet_ledger
                    DROP CONSTRAINT IF EXISTS cash_wallet_ledger_nonzero_amount;
                ALTER TABLE cash_wallet_ledger
                    ADD CONSTRAINT cash_wallet_ledger_nonzero_amount CHECK (amount_minor <> 0);
                CREATE TABLE IF NOT EXISTS wallet_topups (
                    id BIGSERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL,
                    amount_minor BIGINT NOT NULL CHECK (amount_minor >= 1000),
                    currency TEXT NOT NULL DEFAULT 'RUB',
                    status TEXT NOT NULL DEFAULT 'creating',
                    provider_payment_id TEXT UNIQUE,
                    payment_url TEXT,
                    idempotency_key TEXT NOT NULL UNIQUE,
                    livemode BOOLEAN NOT NULL DEFAULT FALSE,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    credited_at TIMESTAMPTZ
                );
                CREATE INDEX IF NOT EXISTS idx_wallet_topups_user
                    ON wallet_topups(user_id, created_at DESC);
                CREATE TABLE IF NOT EXISTS telebotly_webhook_events (
                    event_id TEXT PRIMARY KEY,
                    event_type TEXT NOT NULL,
                    payload JSONB NOT NULL DEFAULT '{}'::jsonb,
                    received_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    processed_at TIMESTAMPTZ
                );

                CREATE TABLE IF NOT EXISTS rollypay_webhook_events (
                    event_id TEXT PRIMARY KEY,
                    event_type TEXT NOT NULL,
                    payload JSONB NOT NULL DEFAULT '{}'::jsonb,
                    received_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    processed_at TIMESTAMPTZ
                );

                CREATE TABLE IF NOT EXISTS admin_wallet_adjustments (
                    id BIGSERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL,
                    admin_id BIGINT NOT NULL,
                    delta_minor BIGINT NOT NULL,
                    balance_after_minor BIGINT NOT NULL,
                    reason TEXT NOT NULL DEFAULT '',
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                CREATE INDEX IF NOT EXISTS idx_admin_wallet_adjustments_user
                    ON admin_wallet_adjustments(user_id, created_at DESC);

                CREATE TABLE IF NOT EXISTS cs2_steam_prices (
                    market_hash_name TEXT PRIMARY KEY,
                    lowest_price TEXT,
                    median_price TEXT,
                    volume TEXT,
                    currency TEXT NOT NULL DEFAULT 'RUB',
                    fetched_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                ALTER TABLE cs2_steam_prices
                    ADD COLUMN IF NOT EXISTS price_source TEXT NOT NULL DEFAULT 'steam',
                    ADD COLUMN IF NOT EXISTS image_url TEXT;
                CREATE INDEX IF NOT EXISTS idx_cs2_steam_prices_fetched
                    ON cs2_steam_prices(fetched_at);

                -- Persistent canonical CS2 catalog; additive and independent from user data.
                CREATE TABLE IF NOT EXISTS cs2_skin_catalog (
                    market_hash_name TEXT PRIMARY KEY,
                    base_name TEXT NOT NULL DEFAULT '',
                    weapon TEXT NOT NULL DEFAULT '',
                    wear TEXT NOT NULL DEFAULT '',
                    rarity TEXT NOT NULL DEFAULT '',
                    phase TEXT NOT NULL DEFAULT '',
                    stattrak BOOLEAN NOT NULL DEFAULT FALSE,
                    souvenir BOOLEAN NOT NULL DEFAULT FALSE,
                    image_url TEXT,
                    value_minor BIGINT NOT NULL DEFAULT 0,
                    catalog_updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                CREATE INDEX IF NOT EXISTS idx_cs2_skin_catalog_weapon
                    ON cs2_skin_catalog(weapon);
                CREATE INDEX IF NOT EXISTS idx_cs2_skin_catalog_rarity
                    ON cs2_skin_catalog(rarity);
                CREATE INDEX IF NOT EXISTS idx_cs2_skin_catalog_wear
                    ON cs2_skin_catalog(wear);

                -- Records successful and empty quote lookups, preventing endless retries
                -- for skins that currently have no marketplace listing.
                CREATE TABLE IF NOT EXISTS cs2_price_checks (
                    market_hash_name TEXT PRIMARY KEY,
                    last_checked_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    has_quote BOOLEAN NOT NULL DEFAULT FALSE,
                    price_source TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_cs2_price_checks_checked
                    ON cs2_price_checks(last_checked_at);

                UPDATE payment_providers
                SET enabled=FALSE, mode='disabled'
                WHERE code='demo';

                CREATE TABLE IF NOT EXISTS cases (
                    id BIGSERIAL PRIMARY KEY,
                    title TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    price_minor BIGINT NOT NULL DEFAULT 0,
                    currency TEXT NOT NULL DEFAULT 'RUB',
                    active BOOLEAN NOT NULL DEFAULT TRUE,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );

                ALTER TABLE cases ADD COLUMN IF NOT EXISTS image_url TEXT;
                ALTER TABLE cases ADD COLUMN IF NOT EXISTS reference_price_minor BIGINT NOT NULL DEFAULT 0;

                CREATE TABLE IF NOT EXISTS case_items (
                    id BIGSERIAL PRIMARY KEY,
                    case_id BIGINT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
                    name TEXT NOT NULL,
                    rarity TEXT NOT NULL DEFAULT 'Обычный',
                    weight INTEGER NOT NULL CHECK (weight > 0),
                    image_url TEXT,
                    value_minor BIGINT NOT NULL DEFAULT 1000,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );

                CREATE TABLE IF NOT EXISTS case_openings (
                    id BIGSERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL,
                    case_id BIGINT NOT NULL REFERENCES cases(id),
                    item_id BIGINT NOT NULL REFERENCES case_items(id),
                    item_name TEXT NOT NULL,
                    rarity TEXT NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );

                ALTER TABLE case_items ADD COLUMN IF NOT EXISTS image_url TEXT;
                ALTER TABLE case_items ADD COLUMN IF NOT EXISTS value_minor BIGINT NOT NULL DEFAULT 1000;
                ALTER TABLE case_items ADD COLUMN IF NOT EXISTS market_hash_name TEXT;
                ALTER TABLE case_items ADD COLUMN IF NOT EXISTS wear TEXT;
                ALTER TABLE case_items ADD COLUMN IF NOT EXISTS stattrak BOOLEAN NOT NULL DEFAULT FALSE;
                ALTER TABLE case_items ADD COLUMN IF NOT EXISTS souvenir BOOLEAN NOT NULL DEFAULT FALSE;
                ALTER TABLE case_items ADD COLUMN IF NOT EXISTS phase TEXT;
                ALTER TABLE case_items ADD COLUMN IF NOT EXISTS is_active BOOLEAN NOT NULL DEFAULT TRUE;
                CREATE UNIQUE INDEX IF NOT EXISTS case_items_market_hash_unique
                    ON case_items(case_id, market_hash_name)
                    WHERE market_hash_name IS NOT NULL;

                CREATE TABLE IF NOT EXISTS user_inventory (
                    id BIGSERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL,
                    item_type TEXT NOT NULL DEFAULT 'skin',
                    item_name TEXT NOT NULL,
                    rarity TEXT NOT NULL DEFAULT 'Обычный',
                    image_url TEXT,
                    value_minor BIGINT NOT NULL DEFAULT 1000,
                    source TEXT NOT NULL DEFAULT 'case',
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    consumed_at TIMESTAMPTZ
                );
                ALTER TABLE user_inventory ADD COLUMN IF NOT EXISTS market_hash_name TEXT;
                ALTER TABLE user_inventory ADD COLUMN IF NOT EXISTS wear TEXT;
                ALTER TABLE user_inventory ADD COLUMN IF NOT EXISTS stattrak BOOLEAN NOT NULL DEFAULT FALSE;
                ALTER TABLE user_inventory ADD COLUMN IF NOT EXISTS souvenir BOOLEAN NOT NULL DEFAULT FALSE;
                ALTER TABLE user_inventory ADD COLUMN IF NOT EXISTS phase TEXT;
                CREATE INDEX IF NOT EXISTS idx_user_inventory_active
                    ON user_inventory(user_id, item_type, created_at DESC)
                    WHERE consumed_at IS NULL;

                CREATE TABLE IF NOT EXISTS upgrade_attempts (
                    id BIGSERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL,
                    item_type TEXT NOT NULL DEFAULT 'skin',
                    source_inventory_id BIGINT NOT NULL,
                    source_name TEXT NOT NULL,
                    target_name TEXT NOT NULL,
                    target_image_url TEXT,
                    source_value_minor BIGINT NOT NULL,
                    target_value_minor BIGINT NOT NULL,
                    chance_percent NUMERIC(6,2) NOT NULL,
                    roll_value INTEGER NOT NULL,
                    success BOOLEAN NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                CREATE INDEX IF NOT EXISTS idx_upgrade_history_user
                    ON upgrade_attempts(user_id, id DESC);
                CREATE TABLE IF NOT EXISTS demo_case_claims (
                    user_id BIGINT NOT NULL,
                    claim_date DATE NOT NULL DEFAULT CURRENT_DATE,
                    PRIMARY KEY(user_id, claim_date)
                );

                CREATE TABLE IF NOT EXISTS creator_cases (
                    id BIGSERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL,
                    title TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    image_url TEXT,
                    active BOOLEAN NOT NULL DEFAULT TRUE,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                CREATE INDEX IF NOT EXISTS idx_creator_cases_active
                    ON creator_cases(active, created_at DESC);
                CREATE TABLE IF NOT EXISTS creator_case_items (
                    id BIGSERIAL PRIMARY KEY,
                    creator_case_id BIGINT NOT NULL REFERENCES creator_cases(id) ON DELETE CASCADE,
                    market_hash_name TEXT NOT NULL,
                    item_name TEXT NOT NULL,
                    rarity TEXT NOT NULL DEFAULT 'Обычный',
                    chance_bp INTEGER NOT NULL CHECK (chance_bp BETWEEN 1 AND 10000),
                    image_url TEXT,
                    value_minor BIGINT NOT NULL DEFAULT 0,
                    wear TEXT,
                    stattrak BOOLEAN NOT NULL DEFAULT FALSE,
                    souvenir BOOLEAN NOT NULL DEFAULT FALSE,
                    phase TEXT,
                    UNIQUE(creator_case_id, market_hash_name)
                );
                CREATE TABLE IF NOT EXISTS creator_case_openings (
                    id BIGSERIAL PRIMARY KEY,
                    creator_case_id BIGINT NOT NULL REFERENCES creator_cases(id),
                    user_id BIGINT NOT NULL,
                    item_id BIGINT NOT NULL REFERENCES creator_case_items(id),
                    item_name TEXT NOT NULL,
                    rarity TEXT NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                CREATE INDEX IF NOT EXISTS idx_creator_case_openings_created
                    ON creator_case_openings(created_at DESC);
                CREATE TABLE IF NOT EXISTS creator_case_favorites (
                    user_id BIGINT NOT NULL,
                    creator_case_id BIGINT NOT NULL REFERENCES creator_cases(id) ON DELETE CASCADE,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    PRIMARY KEY(user_id, creator_case_id)
                );
                CREATE TABLE IF NOT EXISTS user_inventory_favorites (
                    user_id BIGINT NOT NULL,
                    inventory_id BIGINT NOT NULL REFERENCES user_inventory(id) ON DELETE CASCADE,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    PRIMARY KEY(user_id, inventory_id)
                );
                CREATE TABLE IF NOT EXISTS user_reward_points (
                    user_id BIGINT PRIMARY KEY,
                    points BIGINT NOT NULL DEFAULT 0,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                CREATE TABLE IF NOT EXISTS weekly_reward_claims (
                    id BIGSERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL,
                    points INTEGER NOT NULL DEFAULT 100,
                    claimed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                CREATE INDEX IF NOT EXISTS idx_weekly_reward_claims_user
                    ON weekly_reward_claims(user_id, claimed_at DESC);

                INSERT INTO user_inventory(user_id, item_type, item_name, rarity, value_minor, source, created_at)
                SELECT co.user_id, 'skin', co.item_name, co.rarity,
                    CASE
                      WHEN lower(co.rarity) LIKE '%тайн%' OR lower(co.rarity) LIKE '%covert%' THEN 80000
                      WHEN lower(co.rarity) LIKE '%засекр%' OR lower(co.rarity) LIKE '%classified%' THEN 30000
                      WHEN lower(co.rarity) LIKE '%запрещ%' OR lower(co.rarity) LIKE '%restricted%' THEN 12000
                      ELSE 3000
                    END,
                    'case', co.created_at
                FROM case_openings co
                WHERE NOT EXISTS (
                    SELECT 1 FROM user_inventory ui
                    WHERE ui.user_id = co.user_id AND ui.item_name = co.item_name
                      AND ui.created_at = co.created_at
                );

                INSERT INTO cases(title, description, price_minor, currency, active)
                SELECT 'Премиум кейс', 'Демонстрационное открытие CS2 — только виртуальные предметы', 0, 'RUB', TRUE
                WHERE NOT EXISTS (SELECT 1 FROM cases);

                INSERT INTO case_items(case_id, name, rarity, weight, value_minor)
                SELECT c.id, v.name, v.rarity, v.weight, v.amount
                FROM cases c
                CROSS JOIN (VALUES
                    ('AK-47 | Slate', 'Армейское качество', 6000, 5000),
                    ('AWP | Atheris', 'Запрещённое', 2500, 12000),
                    ('USP-S | Cortex', 'Засекреченное', 1200, 30000),
                    ('Karambit | Doppler', 'Тайное', 300, 80000)
                ) AS v(name, rarity, weight, amount)
                WHERE c.title = 'Премиум кейс'
                  AND NOT EXISTS (SELECT 1 FROM case_items ci WHERE ci.case_id = c.id);
            """)

    logger.info("Database initialized and migrated")


# ============================================================
# HELPERS
# ============================================================

def is_admin(user_id: int) -> bool:
    return user_id in ADMIN_IDS


def format_price(amount_minor: int, currency: str) -> str:
    return f"{amount_minor / 100:.2f} {currency}"


def price_to_minor(value) -> int:
    try:
        amount = Decimal(str(value).replace(",", "."))
        minor = int(amount * 100)
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError("Некорректная цена")

    if minor <= 0:
        raise ValueError("Цена должна быть больше нуля")

    return minor


async def write_audit(actor_id: int, action: str, details: dict):
    async with db.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO audit_log(actor_id, action, details)
            VALUES($1, $2, $3::jsonb)
            """,
            actor_id,
            action,
            json.dumps(details, ensure_ascii=False),
        )


# ============================================================
# TELEGRAM MINI APP AUTH
# ============================================================

def verify_telegram_user(request: web.Request) -> dict:
    """
    Проверяет подпись Telegram Web App initData.
    Нельзя доверять user_id, переданному браузером отдельно.
    """

    raw_data = request.headers.get("X-Telegram-Init-Data", "")

    if not raw_data:
        raise web.HTTPUnauthorized(
            text="Откройте приложение через Telegram"
        )

    values = dict(parse_qsl(raw_data, keep_blank_values=True))
    received_hash = values.pop("hash", None)

    if not received_hash:
        raise web.HTTPUnauthorized(text="Подпись Telegram отсутствует")

    data_check_string = "\n".join(
        f"{key}={value}"
        for key, value in sorted(values.items())
    )

    store_mode = request.headers.get("X-Store-Mode", "digital").strip().lower()
    if store_mode not in {"digital", "cases"}:
        raise web.HTTPBadRequest(text="Неизвестный магазин")
    auth_token = CASES_BOT_TOKEN if store_mode == "cases" else BOT_TOKEN
    if not auth_token:
        raise web.HTTPServiceUnavailable(text="Telegram-бот кейсов ещё не подключён")

    secret_key = hmac.new(
        key=b"WebAppData",
        msg=auth_token.encode(),
        digestmod=hashlib.sha256,
    ).digest()

    calculated_hash = hmac.new(
        key=secret_key,
        msg=data_check_string.encode(),
        digestmod=hashlib.sha256,
    ).hexdigest()

    if not hmac.compare_digest(calculated_hash, received_hash):
        raise web.HTTPUnauthorized(text="Неверная подпись Telegram")

    try:
        auth_date = int(values.get("auth_date", "0"))

        if time.time() - auth_date > 86400:
            raise ValueError("Срок авторизации истёк")

        if auth_date > time.time() + 60:
            raise ValueError("Некорректное время авторизации")

        user = json.loads(values["user"])

        if not isinstance(user.get("id"), int):
            raise ValueError("Некорректный пользователь")

        return user

    except (ValueError, KeyError, json.JSONDecodeError):
        raise web.HTTPUnauthorized(text="Сессия Telegram недействительна")


def require_admin(request: web.Request) -> dict:
    user = verify_telegram_user(request)

    if not is_admin(user["id"]):
        raise web.HTTPForbidden(text="Доступ запрещён")

    return user



async def admin_get_cs2_provider_status(request):
    """Read-only connectivity check for candidate CS2 skin providers."""
    require_admin(request)
    timeout = aiohttp.ClientTimeout(total=12)
    result = {
        "providers": {
            "cs2sell": {
                "name": "CS2Sell",
                "credentials_configured": bool(CS2SELL_API_KEY),
                "partner_deposits_confirmed": CS2SELL_PARTNER_DEPOSITS_CONFIRMED,
                "connected": False,
                "scopes": [],
                "deposit_ready": False,
                "withdrawal_ready": False,
                "message": "Нужен API key с нужными scopes и подтверждённый доступ к partner deposits.",
            },
            "skinsnode": {
                "name": "SkinsNode",
                "credentials_configured": bool(SKINSNODE_CLIENT_ID and SKINSNODE_CLIENT_SECRET),
                "deposits_confirmed": SKINSNODE_DEPOSITS_CONFIRMED,
                "withdrawals_confirmed": SKINSNODE_WITHDRAWALS_CONFIRMED,
                "connected": False,
                "deposit_ready": False,
                "withdrawal_ready": False,
                "message": "Нужны client credentials и включённые поставщиком функции deposits/withdrawals.",
            },
        }
    }

    async with aiohttp.ClientSession(timeout=timeout) as session:
        cs2sell = result["providers"]["cs2sell"]
        if CS2SELL_API_KEY:
            try:
                async with session.get(
                    "https://api.cs2sell.com/v1/public/me",
                    headers={"Authorization": f"Bearer {CS2SELL_API_KEY}"},
                ) as response:
                    body = await response.json(content_type=None)
                    if response.status == 200:
                        scopes = body.get("scopes", []) if isinstance(body, dict) else []
                        cs2sell["connected"] = True
                        cs2sell["scopes"] = scopes
                        cs2sell["deposit_ready"] = (
                            CS2SELL_PARTNER_DEPOSITS_CONFIRMED
                            and "deposits:read" in scopes
                            and "deposits:write" in scopes
                        )
                        cs2sell["withdrawal_ready"] = (
                            "orders:read" in scopes and "orders:write" in scopes
                        )
                        cs2sell["message"] = "API key проверен. Доступность partner deposits требует отдельного подтверждения CS2Sell."
                    else:
                        cs2sell["message"] = f"Проверка API не пройдена (HTTP {response.status})."
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
                logger.warning("CS2Sell provider connectivity check failed", exc_info=True)
                cs2sell["message"] = "Не удалось связаться с CS2Sell API."

        skinsnode = result["providers"]["skinsnode"]
        if SKINSNODE_CLIENT_ID and SKINSNODE_CLIENT_SECRET:
            try:
                async with session.get(
                    "https://api.skinsnode.com/v1/wallet",
                    headers={
                        "x-client-id": SKINSNODE_CLIENT_ID,
                        "x-client-secret": SKINSNODE_CLIENT_SECRET,
                    },
                ) as response:
                    body = await response.json(content_type=None)
                    if response.status == 200:
                        skinsnode["connected"] = True
                        skinsnode["deposit_ready"] = SKINSNODE_DEPOSITS_CONFIRMED
                        skinsnode["withdrawal_ready"] = SKINSNODE_WITHDRAWALS_CONFIRMED
                        # Do not expose provider balances or account identifiers in this status endpoint.
                        skinsnode["message"] = "Credentials проверены. Коммерческий доступ к операциям должен быть подтверждён при onboarding."
                    else:
                        skinsnode["message"] = f"Проверка API не пройдена (HTTP {response.status})."
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
                logger.warning("SkinsNode provider connectivity check failed", exc_info=True)
                skinsnode["message"] = "Не удалось связаться с SkinsNode API."

    return web.json_response(result)




# ============================================================
# HTTP MIDDLEWARE
# ============================================================

@web.middleware
async def error_middleware(request, handler):
    try:
        return await handler(request)

    except web.HTTPException:
        raise

    except Exception:
        logger.exception("Unhandled HTTP error")
        return web.json_response(
            {"error": "Внутренняя ошибка сервера"},
            status=500,
        )


# ============================================================
# PUBLIC API
# ============================================================

async def health(request):
    return web.json_response({
        "ok": True,
        "service": "QR BOT PRO",
    })


async def get_products(request):
    async with db.acquire() as conn:
        rows = await conn.fetch("""
            SELECT id, title, description, price_minor, currency, category, image_url, stock_quantity
            FROM products
            WHERE active = TRUE
            ORDER BY id DESC
        """)

    return web.json_response({
        "items": [dict(row) for row in rows]
    })


async def create_order(request):
    user = verify_telegram_user(request)

    try:
        data = await request.json()
        product_id = int(data.get("product_id"))
    except (ValueError, TypeError, json.JSONDecodeError):
        raise web.HTTPBadRequest(text="Некорректные данные заказа")

    async with db.acquire() as conn:
        async with conn.transaction():
            product = await conn.fetchrow(
                """
                SELECT *
                FROM products
                WHERE id = $1 AND active = TRUE
                FOR SHARE
                """,
                product_id,
            )

            if not product:
                raise web.HTTPNotFound(text="Товар не найден")

            order_id = await conn.fetchval(
                """
                INSERT INTO orders(
                    user_id,
                    username,
                    product_id,
                    product_title,
                    amount_minor,
                    currency
                )
                VALUES($1, $2, $3, $4, $5, $6)
                RETURNING id
                """,
                user["id"],
                user.get("username"),
                product["id"],
                product["title"],
                product["price_minor"],
                product["currency"],
            )

            await conn.execute(
                """
                INSERT INTO audit_log(actor_id, action, details)
                VALUES($1, $2, $3::jsonb)
                """,
                user["id"],
                "order_created",
                json.dumps({
                    "order_id": order_id,
                    "product_id": product_id,
                }),
            )

    # Уведомляем администраторов
    for admin_id in ADMIN_IDS:
        try:
            await bot.send_message(
                admin_id,
                (
                    f"🛒 Новый заказ #{order_id}\n\n"
                    f"Товар: {product['title']}\n"
                    f"Сумма: {format_price(product['price_minor'], product['currency'])}\n"
                    f"Покупатель: {user.get('first_name', '')}\n"
                    f"Username: @{user.get('username') or 'не указан'}\n"
                    f"Telegram ID: {user['id']}"
                ),
            )
        except Exception:
            logger.exception("Could not notify admin %s", admin_id)

    return web.json_response({
        "ok": True,
        "order_id": order_id,
        "status": "new",
    })


def reference_amount(case, contents):
    """Use a configured amount, or the weighted virtual value of the full pool in RUB."""
    configured = case["reference_price_minor"] or case["price_minor"]
    if configured > 0:
        return configured, case["currency"], "configured"
    total = sum(x["weight"] for x in contents)
    if not total:
        return None, "RUB", "missing"
    weighted = sum(x["weight"] * x["value_minor"] for x in contents)
    return (weighted + total // 2) // total, "RUB", "estimate"


def invalidate_cases():
    global CASES_RESPONSE_CACHE
    CASES_RESPONSE_CACHE = None


async def sync_case_catalog():
    global CASE_SKIN_IMAGES, CASE_FALLBACK_IMAGE
    try:
        catalog_skins = await load_cs2_catalog("skins")
        skin_images = {}
        for catalog_skin in catalog_skins:
            for image_key in {
                catalog_skin.get("name"), catalog_skin.get("base_name"),
                catalog_skin.get("market_hash_name")
            }:
                if image_key:
                    skin_images[str(image_key).strip().casefold()] = catalog_skin["image_url"]
        catalog_cases = await load_cs2_catalog("cases")
        fallback_case_image = next(
            (item["image_url"] for item in catalog_cases if "case" in item["name"].lower()),
            catalog_cases[0]["image_url"] if catalog_cases else None,
        )
    except Exception:
        logger.warning("Keeping stored cases because the upstream catalog is unavailable", exc_info=True)
        return False
    skins_by_crate = {}
    skins_by_id = {}
    for skin in catalog_skins:
        crate_keys = set(skin.get("crate_ids", []))
        crate_keys.update(skin.get("crate_names", []))
        for crate_key in crate_keys:
            skins_by_crate.setdefault(str(crate_key).strip().casefold(), []).append(skin)
        for skin_key in {skin.get("id"), skin.get("skin_id")}:
            if skin_key:
                skins_by_id.setdefault(str(skin_key).strip().casefold(), []).append(skin)

    async with db.acquire() as conn:
        async with conn.transaction():
            # Import a broad set of real CS2 cases from the public catalog.
            # Existing case rows and opening history are never deleted or rewritten.
            for catalog_case in [
                item for item in catalog_cases
                if "case" in item["name"].lower()
            ][:24]:
                catalog_case_id = await conn.fetchval("""
                    INSERT INTO cases(title, description, price_minor, currency, active, image_url)
                    SELECT $1, 'Демонстрационный кейс CS2 — виртуальные предметы',
                           0, 'RUB', TRUE, $2
                    WHERE NOT EXISTS (SELECT 1 FROM cases WHERE title=$1)
                    RETURNING id
                """, catalog_case["name"], catalog_case["image_url"])
                if not catalog_case_id:
                    catalog_case_id = await conn.fetchval(
                        "SELECT id FROM cases WHERE title=$1 ORDER BY id LIMIT 1",
                        catalog_case["name"],
                    )
                await conn.execute("""
                    UPDATE cases SET image_url=COALESCE(image_url, $2)
                    WHERE id=$1
                """, catalog_case_id, catalog_case["image_url"])

                # Match source crate relationships by stable ID and display name.
                # Earlier builds copied Premium items into crates with missing relationships;
                # deactivate those incorrect rows without deleting opening history.
                case_keys = {
                    str(catalog_case.get("id") or "").strip().casefold(),
                    str(catalog_case.get("name") or "").strip().casefold(),
                }
                crate_skins_by_key = [
                    skins_by_crate.get(key, []) for key in case_keys if key
                ]
                crate_skins_map = {}
                for group in crate_skins_by_key:
                    for skin in group:
                        crate_skins_map[skin["market_hash_name"]] = skin
                # crates.json is the authoritative membership source: its contains
                # and contains_rare entries reference base skin IDs. Expand each
                # base item into all wear/StatTrak/Souvenir variants in skins_not_grouped.
                for contained_id in catalog_case.get("contains_ids", []):
                    for skin in skins_by_id.get(str(contained_id).strip().casefold(), []):
                        crate_skins_map[skin["market_hash_name"]] = skin
                crate_skins = list(crate_skins_map.values())
                if catalog_case["name"].casefold() != "премиум кейс":
                    await conn.execute("""
                        UPDATE case_items ci
                        SET is_active=FALSE
                        WHERE ci.case_id=$1
                          AND ci.market_hash_name IS NULL
                          AND EXISTS (
                              SELECT 1 FROM cases premium
                              JOIN case_items pi ON pi.case_id=premium.id
                              WHERE premium.title='Премиум кейс'
                                AND pi.name=ci.name
                          )
                    """, catalog_case_id)
                already_seeded = await conn.fetchval("""
                    SELECT EXISTS(
                        SELECT 1 FROM case_items
                        WHERE case_id=$1 AND market_hash_name IS NOT NULL
                    )
                """, catalog_case_id)
                if crate_skins and not already_seeded:
                    market_names = [skin["market_hash_name"] for skin in crate_skins]
                    cached_rows = await conn.fetch("""
                        SELECT market_hash_name, lowest_price
                        FROM cs2_steam_prices
                        WHERE market_hash_name = ANY($1::text[])
                          
                    """, market_names)
                    cached_prices = {
                        row["market_hash_name"]: steam_price_to_minor(row["lowest_price"])
                        for row in cached_rows
                    }
                    records = []
                    for skin in crate_skins:
                        value_minor = cached_prices.get(skin["market_hash_name"]) or int(skin["value_minor"])
                        records.append((
                            catalog_case_id, skin["name"], skin["rarity"],
                            cs2_case_weight(skin["rarity"]), skin["image_url"],
                            value_minor, skin["market_hash_name"], skin["wear"],
                            skin["stattrak"], skin["souvenir"], skin["phase"],
                        ))
                    await conn.executemany("""
                        INSERT INTO case_items(
                            case_id, name, rarity, weight, image_url, value_minor,
                            market_hash_name, wear, stattrak, souvenir, phase
                        )
                        VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)
                        ON CONFLICT (case_id, market_hash_name)
                        WHERE market_hash_name IS NOT NULL DO NOTHING
                    """, records)
                elif not crate_skins:
                    # Never borrow Premium contents: an empty source mapping must stay empty
                    # until the real crate-to-skin relationship is resolved.
                    logger.warning(
                        "No source skin membership found for CS2 crate %s (%s)",
                        catalog_case.get("name"), catalog_case.get("id")
                    )
        # Previous generic weapon-by-weapon shelf is retired. Preserve its rows and history.
        legacy_shirpdrop_case_titles = [
            "АК-47: КАЛИБР", "AWP: ОДИН ВЫСТРЕЛ", "M4: ТАКТИЧЕСКИЙ ОТРЯД",
            "ПИСТОЛЕТНЫЙ КАЛИБР", "НОЖЕВОЙ: КОЛЛЕКЦИЯ КЛИНКОВ",
            "ПЕРЧАТОЧНЫЙ: BLACK GOLD", "НЕОНОВАЯ НОЧЬ", "ТАЙНЫЙ УРОВЕНЬ",
            "ЗОЛОТОЙ ЧАС",
        ]
        themed_case_specs = [
            (
                "GTA VI: VICE CITY",
                "Вайс-Сити уже ждёт: неон, скорость, яркие цвета и редкие ножи. Авторская подборка ShirpDrop по мотивам GTA VI.",
                lambda x: any(k in str(x.get("name", "")).casefold() for k in (
                    "ultra violet", "vice", "doppler", "player two", "neon rider",
                    "neon revolution", "berries and cherries", "marble fade", "fade",
                    "decimator", "sugar rush", "crime scene", "momentum", "ocean drive",
                    "the oligarch", "wasteland princess", "full throttle", "starcade",
                    "frontside misty", "crimson web", "phosphor", "target acquired",
                    "amber fade", "nightwish", "neo-noir"
                )),
            ),
            (
                "CYBERPUNK 2077",
                "Ночной город, неоновые улицы и футуристичные раскраски. Подборка ярких технологичных скинов.",
                lambda x: any(k in str(x.get("name", "")).casefold() for k in (
                    "neon", "neo-noir", "printstream", "cyber", "mecha industries",
                    "phosphor", "decimator", "nightwish", "ocean drive", "hyper beast",
                    "pulse", "momentum", "asiimov", "blue phosphor"
                )),
            ),
            (
                "МИНЬОНЫ: ЖЁЛТЫЙ ХАОС",
                "Жёлтая коллекция с солнечными, золотыми и контрастными раскрасками.",
                lambda x: any(k in str(x.get("name", "")).casefold() for k in (
                    "banana", "yellow", "bulldozer", "tiger tooth", "saffron",
                    "sand dune", "nuclear", "hazard", "sundown", "gold"
                )),
            ),
            (
                "МАЛИБУ: BEACH PARTY",
                "Розовый закат, бирюзовый океан и летний вайб. Яркие скины и редкие градиенты.",
                lambda x: any(k in str(x.get("name", "")).casefold() for k in (
                    "vice", "fade", "doppler", "marble fade", "ocean drive",
                    "berries and cherries", "neon rider", "neo-noir", "pink",
                    "sugar rush", "vogue", "starlight protector"
                )),
            ),
            (
                "МОРФЕЙ: СОН НАЯВУ",
                "Фиолетовые и синие оттенки, космические эффекты и загадочные раскраски.",
                lambda x: any(k in str(x.get("name", "")).casefold() for k in (
                    "doppler", "sapphire", "blue", "night", "nightmare",
                    "cobalt", "lunar", "phosphor", "nebula", "purple",
                    "blue steel", "ultraviolet"
                )),
            ),
            (
                "КРАСНЫЙ КОД",
                "Красная тревога: кровавые узоры, огонь и агрессивные красные раскраски.",
                lambda x: any(k in str(x.get("name", "")).casefold() for k in (
                    "crimson", "bloodsport", "redline", "slaughter", "cardiac",
                    "hot rod", "ruby", "the empress", "燃", "sang"
                )),
            ),
            (
                "БОГИ И ЧУДОВИЩА",
                "Мифы, древние боги и легендарные существа. Подборка редких тематических скинов.",
                lambda x: any(k in str(x.get("name", "")).casefold() for k in (
                    "medusa", "poseidon", "hades", "zeus", "hydra", "cerberus",
                    "dragon lore", "eye of horus", "anubis", "mjolnir", "gungnir",
                    "icarus", "myth", "gods"
                )),
            ),
            (
                "ОПЕРАЦИЯ: ПОСЛЕДНИЙ РУБЕЖ",
                "Постапокалипсис, опасные зоны и выживание. Контрастные военные и токсичные расцветки.",
                lambda x: any(k in str(x.get("name", "")).casefold() for k in (
                    "wasteland", "containment", "toxic", "radiation", "fallout",
                    "nuclear", "hazard", "jungle", "survival", "outbreak",
                    "scavenger", "green"
                )),
            ),
            (
                "НОЖЕВОЙ РЕЙД",
                "Отдельная охота за ножами и перчатками: в пуле только ножевые и перчаточные предметы.",
                lambda x: any(k in str(x.get("weapon", "")).casefold() for k in (
                    "knife", "karambit", "bayonet", "daggers", "talon", "stiletto",
                    "kukri", "ursus", "navaja", "nomad", "paracord", "skeleton",
                    "survival", "falchion", "bowie", "flip", "gut", "gloves"
                )),
            ),
            (
                "ЗОЛОТОЙ БИЛЕТ",
                "Золотые покрытия, градиенты и драгоценные фазы. Премиальная тематическая подборка.",
                lambda x: any(k in str(x.get("name", "")).casefold() for k in (
                    "fade", "doppler", "tiger tooth", "marble fade", "gamma doppler",
                    "gold", "lore", "ruby", "sapphire", "emerald", "black pearl",
                    "case hardened", "the prince", "medusa"
                )),
            ),
        ]
        async with conn.transaction():
            await conn.execute("""
                UPDATE cases SET active=FALSE
                WHERE title = ANY($1::text[]) AND active
            """, legacy_shirpdrop_case_titles)
            # Restore the starter case on installations left empty by a failed import.
            await conn.execute("""
                UPDATE cases SET active=TRUE WHERE title='Премиум кейс'
                AND NOT EXISTS (SELECT 1 FROM cases c JOIN case_items i ON i.case_id=c.id
                                WHERE c.active AND i.is_active)
            """)
            for title, description, predicate in themed_case_specs:
                selected = [
                    skin for skin in catalog_skins
                    if skin.get("market_hash_name") and predicate(skin)
                ]
                unique = {skin["market_hash_name"]: skin for skin in selected}
                selected = list(unique.values())
                selected.sort(key=lambda x: (
                    cs2_case_weight(x.get("rarity")),
                    -int(x.get("value_minor") or 0),
                    str(x.get("name") or "")
                ))
                selected = selected[:160]
                if len(selected) < 8:
                    logger.warning("Skipping themed case %s: only %s matching catalog items", title, len(selected))
                    continue
                cover_url = selected[0].get("image_url")
                case_id = await conn.fetchval(
                    "SELECT id FROM cases WHERE title=$1 ORDER BY id LIMIT 1",
                    title
                )
                if not case_id:
                    case_id = await conn.fetchval("""
                        INSERT INTO cases(title, description, price_minor, currency, image_url, active)
                        VALUES($1,$2,0,'RUB',$3,TRUE) RETURNING id
                    """, title, description + " Демо-режим: виртуальные предметы, без денежных ставок.", cover_url)
                has_items = await conn.fetchval(
                    "SELECT EXISTS(SELECT 1 FROM case_items WHERE case_id=$1)",
                    case_id
                )
                if not has_items:
                    records = []
                    for skin in selected:
                        try:
                            value_minor = int(skin.get("value_minor") or 0)
                        except (TypeError, ValueError):
                            value_minor = 0
                        records.append((
                            case_id, skin.get("name") or skin["market_hash_name"],
                            skin.get("rarity") or "Неизвестно",
                            cs2_case_weight(skin.get("rarity")),
                            skin.get("image_url"), value_minor,
                            skin["market_hash_name"], skin.get("wear") or "",
                            bool(skin.get("stattrak")), bool(skin.get("souvenir")),
                            skin.get("phase") or ""
                        ))
                    await conn.executemany("""
                        INSERT INTO case_items(
                            case_id,name,rarity,weight,image_url,value_minor,
                            market_hash_name,wear,stattrak,souvenir,phase
                        )
                        VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)
                        ON CONFLICT (case_id, market_hash_name)
                        WHERE market_hash_name IS NOT NULL DO NOTHING
                    """, records)

        # Public Caser price points are stored separately from the playable price.
        # The app remains demo-only: no money is charged and no paid opening is enabled.
        caser_case_prices = {
            "snakebite case": 18000,
            "revolution case": 20000,
            "clutch case": 21000,
            "recoil case": 21900,
            "fracture case": 23500,
            "falchion case": 24000,
            "danger zone case": 26000,
            "gallery case": 29500,
            "prisma case": 32000,
            "prisma 2 case": 33300,
            "horizon case": 33500,
            "dreams nightmares case": 35000,
            "dreams and nightmares case": 35000,
            "operation riptide case": 58000,
            "kilowatt case": 35000,
            "cs20 case": 38000,
            "shadow case": 39000,
            "shattered web case": 45000,
            "operation phoenix weapon case": 55000,
            "revolver case": 65000,
            "spectrum 2 case": 69000,
            "operation wildfire case": 69000,
            "spectrum case": 80000,
            "operation broken fang case": 105000,
            "operation hydra case": 300000,
        }
        caser_style_specs = [
            ("MAJOR", 2900, lambda x: "mil-spec" in str(x.get("rarity") or "").casefold()),
            ("CLEAVER", 2900, lambda x: "mil-spec" in str(x.get("rarity") or "").casefold() and 0 < int(x.get("value_minor") or 0) <= 10000),
            ("BLOWBACK", 3500, lambda x: "mil-spec" in str(x.get("rarity") or "").casefold() or ("restricted" in str(x.get("rarity") or "").casefold() and int(x.get("value_minor") or 0) <= 20000)),
            ("GENESIS", 8900, lambda x: any(k in str(x.get("rarity") or "").casefold() for k in ("restricted", "classified"))),
            ("SIGMA 2", 5500, lambda x: "mil-spec" in str(x.get("rarity") or "").casefold() and int(x.get("value_minor") or 0) <= 25000),
            ("SIGMA", 5900, lambda x: "restricted" in str(x.get("rarity") or "").casefold()),
            ("ECLIPSE", 7900, lambda x: any(k in str(x.get("rarity") or "").casefold() for k in ("mil-spec", "restricted"))),
            ("MIL-SPEC", 3900, lambda x: "mil-spec" in str(x.get("rarity") or "").casefold()),
            ("RESTRICTED", 15900, lambda x: "restricted" in str(x.get("rarity") or "").casefold()),
            ("CLASSIFIED", 64900, lambda x: "classified" in str(x.get("rarity") or "").casefold()),
            ("COVERT", 589900, lambda x: "covert" in str(x.get("rarity") or "").casefold()),
            ("KNIFE", 1249900, lambda x: any(k in str(x.get("weapon") or x.get("name") or "").casefold() for k in ("knife", "karambit", "bayonet", "daggers", "talon", "stiletto", "kukri", "ursus", "navaja", "nomad", "paracord", "skeleton", "survival", "falchion", "bowie", "flip", "gut", "gloves"))),
            ("PREMIUM 1", 499900, lambda x: any(k in str(x.get("rarity") or "").casefold() for k in ("classified", "covert"))),
        ]
        for title, reference_price, predicate in caser_style_specs:
            selected = [skin for skin in catalog_skins if skin.get("market_hash_name") and predicate(skin)]
            unique = {skin["market_hash_name"]: skin for skin in selected}
            selected = list(unique.values())
            selected.sort(key=lambda x: (int(x.get("value_minor") or 0), str(x.get("name") or "")))
            selected = selected[:160]
            if len(selected) < 8:
                logger.info("Skipping Caser-inspired demo case %s: only %s matching catalog items", title, len(selected))
                continue
            cover_url = selected[0].get("image_url")
            case_id = await conn.fetchval("SELECT id FROM cases WHERE title=$1 ORDER BY id LIMIT 1", title)
            description = "Авторская подборка ShirpDrop по мотивам публичных категорий кейсов. Ориентир цены взят из открытого каталога Caser; открытие бесплатное и демо."
            if not case_id:
                case_id = await conn.fetchval("""
                    INSERT INTO cases(title,description,price_minor,reference_price_minor,currency,image_url,active)
                    VALUES($1,$2,0,$3,'RUB',$4,TRUE) RETURNING id
                """, title, description, reference_price, cover_url)
            has_items = await conn.fetchval("SELECT EXISTS(SELECT 1 FROM case_items WHERE case_id=$1)", case_id)
            if not has_items:
                records = []
                for skin in selected:
                    records.append((
                        case_id, skin.get("name") or skin["market_hash_name"],
                        skin.get("rarity") or "Неизвестно", cs2_case_weight(skin.get("rarity")),
                        skin.get("image_url"), int(skin.get("value_minor") or 0),
                        skin["market_hash_name"], skin.get("wear") or "",
                        bool(skin.get("stattrak")), bool(skin.get("souvenir")), skin.get("phase") or ""
                    ))
                await conn.executemany("""
                    INSERT INTO case_items(case_id,name,rarity,weight,image_url,value_minor,market_hash_name,wear,stattrak,souvenir,phase)
                    VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)
                    ON CONFLICT (case_id, market_hash_name) WHERE market_hash_name IS NOT NULL DO NOTHING
                """, records)

        for catalog_case in catalog_cases:
            normalized_title = re.sub(r"[^a-z0-9]+", " ", str(catalog_case.get("name") or "").casefold()).strip()
            reference_price = caser_case_prices.get(normalized_title)
            if not reference_price:
                continue
            existing_case = await conn.fetchrow("""
                SELECT c.id, EXISTS(
                    SELECT 1 FROM case_items ci
                    WHERE ci.case_id=c.id AND ci.is_active=TRUE
                ) AS has_items
                FROM cases c WHERE c.title=$1 ORDER BY c.id LIMIT 1
            """, catalog_case["name"])
            if existing_case and existing_case["has_items"]:
                await conn.execute("""
                    UPDATE cases
                    SET reference_price_minor=$2
                    WHERE id=$1 AND reference_price_minor=0 AND currency='RUB'
                """, existing_case["id"], reference_price)

    CASE_SKIN_IMAGES = skin_images
    CASE_FALLBACK_IMAGE = fallback_case_image
    return bool(catalog_skins and catalog_cases)


async def refresh_case_catalog():
    global CASE_IMPORT_AFTER
    ok = False
    try:
        ok = await sync_case_catalog()
    except Exception:
        logger.exception("Case catalog refresh failed")
    finally:
        CASE_IMPORT_AFTER = time.monotonic() + (21600 if ok else 300)
        invalidate_cases()


def schedule_case_import():
    global CASE_IMPORT_TASK
    if time.monotonic() >= CASE_IMPORT_AFTER and (CASE_IMPORT_TASK is None or CASE_IMPORT_TASK.done()):
        CASE_IMPORT_TASK = asyncio.create_task(refresh_case_catalog())


RUB_FEED_URL = "https://market.csgo.com/api/v2/prices/RUB.json"
RUB_SNAPSHOT = (0, None, {})
RUB_TASK = None
SHELF_TASK = None


def parse_rub_snapshot(body, now):
    data = json.loads(body)
    if data.get("success") is not True or data.get("currency") != "RUB":
        raise ValueError("Unexpected market response")
    stamp = int(data["time"])
    if not -300 <= now - stamp <= 3600:
        raise ValueError("Invalid snapshot time")
    prices = {}
    for entry in data["items"]:
        name = entry.get("market_hash_name")
        raw = str(entry.get("price"))
        if not isinstance(name, str) or not name or not re.fullmatch(r"[0-9]{1,9}(?:[.][0-9]{1,2})?", raw):
            continue
        minor = int(Decimal(raw) * 100)
        if minor > 0 and entry.get("volume") not in (0, "0"):
            prices[name] = min(prices.get(name, minor), minor)
    if not prices:
        raise ValueError("Empty market response")
    return stamp, datetime.fromtimestamp(stamp, timezone.utc).isoformat(), prices


def market_quote(name, row=None, now=None):
    now = time.time() if now is None else now
    stamp, updated, prices = RUB_SNAPSHOT
    if name in prices and -300 <= now - stamp <= 3600:
        return dict(market_price_minor=prices[name], market_price_source="market_csgo_rub",
                    market_price_updated_at=updated)
    if name and row and row["fetched_at"] and 0 <= now - row["fetched_at"].timestamp() <= CS2_PRICE_USABLE_TTL_SECONDS:
        minor = steam_price_to_minor(row["lowest_price"])
        if minor:
            return dict(market_price_minor=minor, market_price_source=row["price_source"],
                        market_price_updated_at=row["fetched_at"].isoformat())
    return dict(market_price_minor=None, market_price_source=None, market_price_updated_at=None)


async def refresh_rub_prices():
    global RUB_SNAPSHOT, CASES_RESPONSE_CACHE_AT
    retry = 30
    await asyncio.sleep(.2)
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=25)) as session:
        while True:
            try:
                async with session.get(RUB_FEED_URL) as response:
                    response.raise_for_status()
                    body = bytearray()
                    async for chunk in response.content.iter_chunked(65536):
                        body.extend(chunk)
                        if len(body) > 10_000_000:
                            raise ValueError("Oversized market response")
                snapshot = await asyncio.to_thread(parse_rub_snapshot, body, time.time())
                del body
                if len(snapshot[2]) < 1000 or snapshot[0] < RUB_SNAPSHOT[0]:
                    raise ValueError("Incomplete market response")
                if snapshot[0] != RUB_SNAPSHOT[0]:
                    RUB_SNAPSHOT = snapshot
                    CASES_RESPONSE_CACHE_AT = 0
                    logger.info("Market RUB quotes=%d age=%ds", len(snapshot[2]), int(time.time()-snapshot[0]))
                retry = 30
                await asyncio.sleep(300)
            except Exception as exc:
                logger.warning("Market RUB refresh failed: %s", type(exc).__name__)
                await asyncio.sleep(retry)
                retry = min(600, retry * 2)


async def warm_shelf():
    await asyncio.sleep(2)
    while True:
        try:
            await cached_catalog(None)
        except Exception:
            logger.exception("Catalog refresh failed")
        await asyncio.sleep(10)


async def build_cases_response(request):
    # The storefront reads only persisted records, even on a cold start.
    skin_images = CASE_SKIN_IMAGES
    fallback_case_image = CASE_FALLBACK_IMAGE
    async with db.acquire() as conn:
        cases = await conn.fetch("""
            SELECT id, title, description, price_minor, reference_price_minor, currency, image_url
            FROM cases
            WHERE active = TRUE
            ORDER BY id
        """)
        items = await conn.fetch("""
            SELECT ci.case_id, ci.id, ci.name, ci.rarity, ci.weight,
                   ci.image_url, ci.value_minor, ci.market_hash_name, ci.wear,
                   ci.stattrak, ci.souvenir, ci.phase,
                   p.lowest_price, p.fetched_at, p.price_source, p.image_url AS price_image_url, checks.last_checked_at
            FROM case_items ci
            LEFT JOIN cs2_price_checks checks ON checks.market_hash_name=ci.market_hash_name
            JOIN cases c ON c.id = ci.case_id
            LEFT JOIN cs2_steam_prices p ON p.market_hash_name=ci.market_hash_name
                AND p.price_source <> 'steam' AND p.currency='RUB'
            WHERE c.active = TRUE AND ci.is_active = TRUE
            ORDER BY ci.case_id, ci.weight DESC
        """)
    # Allow missing quotes later in the catalog to reach the bounded queue.
    now_utc = datetime.now(timezone.utc)
    queue_cs2_price_refresh([
        {"market_hash_name": item["market_hash_name"]}
        for item in items
        if item["market_hash_name"]
        and (not item["last_checked_at"] or now_utc - item["last_checked_at"] >= timedelta(minutes=10))
        and (not item["fetched_at"] or
             (now_utc - item["fetched_at"]).total_seconds() > CS2_PRICE_REFRESH_TTL_SECONDS)
    ])

    demo_claimable_case_ids = {
        item["case_id"] for item in items
        if item["market_hash_name"] and int(item["value_minor"] or 0) > 0
    }
    grouped = {}
    for item in items:
        quote = market_quote(item["market_hash_name"], item, now_utc.timestamp())
        market_minor = quote["market_price_minor"]
        grouped.setdefault(item["case_id"], []).append({
            # Only fields consumed by the Mini App's case preview and reel.
            # Keep the full weighted item pool in PostgreSQL for server-side rolls.
            "name": item["name"],
            "rarity": item["rarity"],
            "weight": item["weight"],
            "image_url": item["image_url"] or item.get("price_image_url") or
                         skin_images.get(str(item["name"] or "").strip().casefold()) or
                         skin_images.get(str(item["market_hash_name"] or "").strip().casefold()),
            **quote,
            "value_minor": market_minor or item["value_minor"] or cs2_virtual_value(item["rarity"]),
            "wear": item["wear"], "stattrak": item["stattrak"],
            "souvenir": item["souvenir"], "phase": item["phase"],
        })
    result = []
    for case in cases:
        contents = grouped.get(case["id"], [])
        total = sum(x["weight"] for x in contents)
        if not contents:
            continue
        amount, currency, source = reference_amount(case, contents)
        case_quote = market_quote(case["title"]) if case["title"].endswith(" Case") else market_quote(None)
        quoted = [x["market_price_minor"] for x in contents if x["market_price_minor"]]
        result.append({
            "id": case["id"], "title": case["title"],
            "description": case["description"],
            "price_minor": case["price_minor"],
            **case_quote,
            "quoted_count": len(quoted),
            "min_skin_minor": min(quoted, default=None),
            "reference_price_minor": amount,
            "reference_currency": currency,
            "reference_source": source,
            "estimated_return_minor": None,
            "estimated_rtp_percent": None,
            "currency": case["currency"],
            "image_url": case["image_url"] or fallback_case_image,
            "demo_only": True,
            "catalog_only": case["price_minor"] != 0 or not contents,
            "opening_enabled": case["price_minor"] == 0 and bool(contents),
            "items_total": len(contents),
            "demo_claim_available": case["id"] in demo_claimable_case_ids,
            "items": [{
                "name": item["name"],
                "rarity": item["rarity"],
                "image_url": item["image_url"],
                "market_price_minor": item["market_price_minor"],
                "market_price_updated_at": item["market_price_updated_at"],
                "market_price_source": item["market_price_source"],
                "value_minor": item["value_minor"],
                "wear": item["wear"],
                "stattrak": item["stattrak"],
                "souvenir": item["souvenir"],
                "phase": item["phase"],
                "chance_percent": round(item["weight"] * 100 / total, 8) if total else 0
            } for item in contents],
        })
    return {"items": result}


def case_response(payload, request):
    """Serve the complete pool on demand and a small preview for the shelf."""
    query = getattr(request, "query", {})
    if "case" in query:
        case = next((c for c in payload["items"] if str(c["id"]) == query["case"]), None)
        if not case:
            raise web.HTTPNotFound(text="Кейс больше не доступен")
        data = {"case": case}
    elif query.get("view") == "shelf":
        fields = ("id", "title", "image_url", "description", "items_total", "opening_enabled",
                  "demo_claim_available", "catalog_only", "market_price_minor", "market_price_updated_at",
                  "market_price_source", "min_skin_minor", "quoted_count")
        data = {"items": [dict({k: c.get(k) for k in fields}, items=c["items"][:1]) for c in payload["items"]]}
    else:
        limit = 4 if query.get("view") == "compact" else 48
        data = {"items": [dict(c, items=c.get("items", [])[:limit]) for c in payload["items"]]}
    response = web.json_response(data, headers={"Cache-Control": "private, max-age=15"})
    response.enable_compression()
    return response


async def cached_catalog(request):
    global CASES_RESPONSE_CACHE, CASES_RESPONSE_CACHE_AT
    async with CASES_RESPONSE_LOCK:
        if CASES_RESPONSE_CACHE is None or time.monotonic() - CASES_RESPONSE_CACHE_AT >= CASES_RESPONSE_CACHE_TTL:
            CASES_RESPONSE_CACHE = await build_cases_response(request)
            CASES_RESPONSE_CACHE_AT = time.monotonic()
            schedule_case_import()
        return CASES_RESPONSE_CACHE


async def get_cases(request):
    start = time.monotonic()
    response = case_response(await cached_catalog(request), request)
    response.headers["Server-Timing"] = f"catalog;dur={(time.monotonic()-start)*1000:.2f}"
    return response


async def open_case(request):
    user = verify_telegram_user(request)
    try:
        case_id = int(request.match_info["case_id"])
    except (ValueError, TypeError):
        raise web.HTTPBadRequest(text="Некорректный ID кейса")

    try:
        payload = await request.json()
    except Exception:
        payload = {}
    try:
        count = int(payload.get("count", 1)) if isinstance(payload, dict) else 1
    except (TypeError, ValueError):
        raise web.HTTPBadRequest(text="Некорректное количество кейсов")
    if count < 1 or count > 5:
        raise web.HTTPBadRequest(text="За одно открытие можно выбрать от 1 до 5 кейсов")

    opened_items = []
    async with db.acquire() as conn:
        async with conn.transaction():
            case = await conn.fetchrow("""
                SELECT id, title, price_minor, active
                FROM cases WHERE id = $1 FOR SHARE
            """, case_id)
            if not case or not case["active"]:
                raise web.HTTPNotFound(text="Кейс не найден")
            if case["price_minor"] != 0:
                raise web.HTTPForbidden(text="Этот кейс пока недоступен для открытия")
            contents = await conn.fetch("""
                SELECT id, name, rarity, weight, image_url, value_minor,
                       market_hash_name, wear, stattrak, souvenir, phase
                FROM case_items WHERE case_id = $1 AND is_active = TRUE ORDER BY id
            """, case_id)
            total = sum(row["weight"] for row in contents)
            if total <= 0:
                raise web.HTTPConflict(text="В кейсе пока нет предметов")

            for _ in range(count):
                roll = secrets.randbelow(total)
                cursor = 0
                selected = contents[-1]
                for item in contents:
                    cursor += item["weight"]
                    if roll < cursor:
                        selected = item
                        break
                selected = dict(selected)
                selected["value_minor"] = selected["value_minor"] or cs2_virtual_value(selected["rarity"])
                if not selected["image_url"]:
                    cached_skins = CS2_CATALOG_CACHE.get("skins", [])
                    selected_name = str(selected.get("name") or "").strip().casefold()
                    selected_market = str(selected.get("market_hash_name") or "").strip().casefold()
                    selected["image_url"] = next(
                        (item["image_url"] for item in cached_skins
                         if item["market_hash_name"].casefold() == selected_market
                         or item["name"].casefold() == selected_name
                         or item.get("base_name", "").casefold() == selected_name),
                        None,
                    )

                market_minor = None
                quote = market_quote(selected.get("market_hash_name"))
                if selected.get("market_hash_name"):
                    if not quote["market_price_minor"]:
                        price_row = await conn.fetchrow("""
                            SELECT lowest_price, fetched_at, price_source FROM cs2_steam_prices
                            WHERE market_hash_name=$1 AND price_source <> 'steam' AND currency='RUB'
                        """, selected["market_hash_name"])
                        quote = market_quote(selected["market_hash_name"], price_row)
                    market_minor = quote["market_price_minor"]
                    if market_minor:
                        selected["value_minor"] = market_minor
                    else:
                        queue_cs2_price_refresh([{"market_hash_name": selected["market_hash_name"]}])

                inventory_id = await conn.fetchval("""
                    INSERT INTO user_inventory(
                        user_id, item_type, item_name, rarity, image_url,
                        value_minor, source, market_hash_name, wear,
                        stattrak, souvenir, phase
                    )
                    VALUES($1, 'skin', $2, $3, $4, $5, 'case', $6, $7, $8, $9, $10)
                    RETURNING id
                """, user["id"], selected["name"], selected["rarity"],
                     selected["image_url"], selected["value_minor"],
                     selected.get("market_hash_name"), selected.get("wear"),
                     selected.get("stattrak", False), selected.get("souvenir", False),
                     selected.get("phase"))

                opening_id = await conn.fetchval("""
                    INSERT INTO case_openings(user_id, case_id, item_id, item_name, rarity)
                    VALUES($1, $2, $3, $4, $5) RETURNING id
                """, user["id"], case_id, selected["id"], selected["name"], selected["rarity"])
                await conn.execute("""
                    INSERT INTO audit_log(actor_id, action, details)
                    VALUES($1, 'case_opened', $2::jsonb)
                """, user["id"], json.dumps({
                    "opening_id": opening_id, "case_id": case_id,
                    "item_id": selected["id"], "roll": roll,
                    "total_weight": total, "batch_count": count
                }))
                opened_items.append({
                    "id": selected["id"], "name": selected["name"],
                    "rarity": selected["rarity"],
                    "wear": selected.get("wear"),
                    "stattrak": selected.get("stattrak", False),
                    "souvenir": selected.get("souvenir", False),
                    "phase": selected.get("phase"),
                    "image_url": selected.get("image_url"),
                    "value_minor": selected["value_minor"],
                    **quote,
                    "sell_value_minor": ((market_minor or int(selected["value_minor"] or 0)) * 90 // 100),
                    "inventory_id": inventory_id,
                    "opening_id": opening_id,
                    "chance_percent": round(selected["weight"] * 100 / total, 8),
                })

    return web.json_response({
        "ok": True, "opening_id": opened_items[0]["opening_id"],
        "case_id": case_id, "case_title": case["title"],
        "count": count, "items": opened_items, "item": opened_items[0],
        "demo_only": True,
        "message": "Виртуальные предметы симуляции; не являются предметами Steam."
    })



async def get_wallet(request):
    user = verify_telegram_user(request)
    async with db.acquire() as conn:
        await conn.execute("""
            INSERT INTO wallet_accounts(user_id) VALUES($1)
            ON CONFLICT (user_id) DO NOTHING
        """, user["id"])
        row = await conn.fetchrow("""
            SELECT balance_minor, updated_at FROM wallet_accounts WHERE user_id=$1
        """, user["id"])
        ledger = await conn.fetch("""
            SELECT amount_minor, reason, created_at FROM wallet_ledger
            WHERE user_id=$1 ORDER BY id DESC LIMIT 20
        """, user["id"])
    return web.json_response({
        "balance_minor": row["balance_minor"], "currency": "RUB",
        "virtual_only": True, "updated_at": row["updated_at"].isoformat(),
        "ledger": [{
            "amount_minor": item["amount_minor"], "reason": item["reason"],
            "created_at": item["created_at"].isoformat()
        } for item in ledger]
    })




async def get_cash_wallet(request):
    user = verify_telegram_user(request)
    async with db.acquire() as conn:
        await conn.execute("""
            INSERT INTO cash_wallet_accounts(user_id) VALUES($1)
            ON CONFLICT (user_id) DO NOTHING
        """, user["id"])
        account = await conn.fetchrow("""
            SELECT balance_minor, updated_at FROM cash_wallet_accounts WHERE user_id=$1
        """, user["id"])
        rows = await conn.fetch("""
            SELECT amount_minor, reason, created_at FROM cash_wallet_ledger
            WHERE user_id=$1 ORDER BY id DESC LIMIT 20
        """, user["id"])
        topups = await conn.fetch("""
            SELECT id, amount_minor, status, created_at, credited_at
            FROM wallet_topups WHERE user_id=$1 ORDER BY id DESC LIMIT 10
        """, user["id"])
    return web.json_response({
        "balance_minor": account["balance_minor"], "currency": "RUB",
        "updated_at": account["updated_at"].isoformat(),
        "ledger": [{
            "amount_minor": row["amount_minor"], "reason": row["reason"],
            "created_at": row["created_at"].isoformat()
        } for row in rows],
        "topups": [{
            "id": row["id"], "amount_minor": row["amount_minor"],
            "status": row["status"], "created_at": row["created_at"].isoformat(),
            "credited_at": row["credited_at"].isoformat() if row["credited_at"] else None
        } for row in topups]
    })


async def create_telebotly_topup(request):
    user = verify_telegram_user(request)
    if not TELEBOTLY_PAY_KEY:
        raise web.HTTPServiceUnavailable(text="TELEBOTLY_PAY_KEY не задан в Render")
    # TeleBotly Pay project keys may be issued with tbp_* or the newer
    # account API tbk_* prefix. Do not reject locally by prefix: let /project
    # validate the credential and its permissions.
    if not TELEBOTLY_WEBHOOK_SECRET or not TELEBOTLY_WEBHOOK_SECRET.startswith("whsec_"):
        raise web.HTTPServiceUnavailable(text="TELEBOTLY_WEBHOOK_SECRET отсутствует или имеет неверный формат (ожидается whsec_)")
    try:
        data = await request.json()
        amount_minor = int(data.get("amount_minor"))
    except (ValueError, TypeError, json.JSONDecodeError):
        raise web.HTTPBadRequest(text="Укажи сумму пополнения")
    if amount_minor < 1000 or amount_minor > 10000000:
        raise web.HTTPBadRequest(text="Сумма пополнения должна быть от 10 до 100 000 ₽")

    idempotency_key = "shirpd-topup-" + secrets.token_urlsafe(24)
    async with db.acquire() as conn:
        topup_id = await conn.fetchval("""
            INSERT INTO wallet_topups(user_id, amount_minor, idempotency_key)
            VALUES($1, $2, $3) RETURNING id
        """, user["id"], amount_minor, idempotency_key)

    amount = f"{Decimal(amount_minor) / Decimal(100):.2f}"
    payload = {
        "amount": amount,
        "currency": "RUB",
        "methods": ["sbp"],
        "description": f"Пополнение баланса ShirpDrop #{topup_id}",
        "order_id": str(topup_id),
        "customer": {"id": str(user["id"]), "telegram_id": user["id"]},
        "metadata": {
            "wallet_topup_id": str(topup_id),
            "user_id": str(user["id"]),
            "purpose": "cash_wallet_topup"
        }
    }
    timeout = aiohttp.ClientTimeout(total=20)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(
                f"{TELEBOTLY_API_BASE}/project",
                headers={"Authorization": f"Bearer {TELEBOTLY_PAY_KEY}"}
            ) as project_response:
                project_result = await project_response.json(content_type=None)
                if project_response.status != 200:
                    err = project_result.get("error") if isinstance(project_result, dict) else None
                    if not isinstance(err, dict):
                        err = {}
                    logger.warning(
                        "TeleBotly project check failed: status=%s code=%s message=%s request_id=%s",
                        project_response.status, err.get("code"), err.get("message"), err.get("request_id")
                    )
                    raise web.HTTPBadGateway(
                        text=f"TeleBotly не подтвердил Pay API Key (HTTP {project_response.status}, {err.get('code') or 'ошибка ключа'})"
                    )
                project = project_result.get("data") or project_result
                is_live_key = TELEBOTLY_PAY_KEY.startswith(("tbp_live_", "tbk_live_"))
                is_live_project = project.get("livemode") is True
                if (is_live_key or is_live_project) and not project.get("accepts_live_payments"):
                    raise web.HTTPServiceUnavailable(text="TeleBotly пока не разрешил проекту принимать реальные платежи")
            async with session.post(
                f"{TELEBOTLY_API_BASE}/payments",
                json=payload,
                headers={
                    "Authorization": f"Bearer {TELEBOTLY_PAY_KEY}",
                    "Content-Type": "application/json",
                    "Idempotency-Key": idempotency_key
                }
            ) as response:
                result = await response.json(content_type=None)
                if response.status not in {200, 201}:
                    err = result.get("error") if isinstance(result, dict) else None
                    if not isinstance(err, dict):
                        err = {}
                    logger.warning(
                        "TeleBotly create payment rejected: status=%s code=%s message=%s request_id=%s",
                        response.status, err.get("code"), err.get("message"), err.get("request_id")
                    )
                    raise web.HTTPBadGateway(
                        text=f"TeleBotly отклонил создание платежа (HTTP {response.status}, {err.get('code') or 'ошибка API'}). Проверь статус проекта и доступность СБП."
                    )
    except web.HTTPException:
        async with db.acquire() as conn:
            await conn.execute("UPDATE wallet_topups SET status='failed', updated_at=NOW() WHERE id=$1", topup_id)
        raise
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
        async with db.acquire() as conn:
            await conn.execute("UPDATE wallet_topups SET status='failed', updated_at=NOW() WHERE id=$1", topup_id)
        raise web.HTTPBadGateway(text="Не удалось связаться с TeleBotly Pay")

    payment = result.get("data") or result.get("payment") or {}
    payment_id = payment.get("id")
    payment_url = payment.get("url")
    if not payment_id or not payment_url or not str(payment_url).startswith("https://pay.telebotly.app/") or payment.get("status") != "pending":
        async with db.acquire() as conn:
            await conn.execute("UPDATE wallet_topups SET status='failed', updated_at=NOW() WHERE id=$1", topup_id)
        raise web.HTTPBadGateway(text="TeleBotly вернул неполные данные платежа")
    returned_minor = payment.get("amount_minor")
    if returned_minor is not None and int(returned_minor) != amount_minor:
        raise web.HTTPBadGateway(text="Сумма платежа в ответе TeleBotly не совпала")
    livemode = bool(payment.get("livemode", False))
    async with db.acquire() as conn:
        await conn.execute("""
            UPDATE wallet_topups SET status='pending', provider_payment_id=$2,
                payment_url=$3, livemode=$4, updated_at=NOW()
            WHERE id=$1
        """, topup_id, str(payment_id), str(payment_url), livemode)
    return web.json_response({
        "ok": True, "topup_id": topup_id, "payment_url": payment_url,
        "amount_minor": amount_minor, "currency": "RUB",
        "livemode": livemode, "status": "pending"
    })


def verify_telebotly_signature(secret: str, headers, body: bytes) -> bool:
    if not secret or not secret.startswith("whsec_"):
        return False
    event_id = headers.get("webhook-id", "")
    timestamp = headers.get("webhook-timestamp", "")
    signatures = headers.get("webhook-signature", "")
    try:
        if not event_id or not timestamp or abs(time.time() - int(timestamp)) > 300:
            return False
        key = __import__("base64").b64decode(secret.removeprefix("whsec_"), validate=True)
        expected = hmac.new(
            key, f"{event_id}.{timestamp}.".encode("utf-8") + body, hashlib.sha256
        ).digest()
        for part in signatures.split():
            if not part.startswith("v1,"):
                continue
            supplied = __import__("base64").b64decode(part[3:], validate=True)
            if hmac.compare_digest(expected, supplied):
                return True
    except (ValueError, TypeError):
        return False
    return False


async def telebotly_webhook(request):
    if not TELEBOTLY_WEBHOOK_SECRET:
        raise web.HTTPServiceUnavailable(text="Webhook secret is not configured")
    raw_body = await request.read()
    if not verify_telebotly_signature(TELEBOTLY_WEBHOOK_SECRET, request.headers, raw_body):
        raise web.HTTPUnauthorized(text="Invalid webhook signature")
    try:
        event = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise web.HTTPBadRequest(text="Invalid event JSON")
    event_id = str(event.get("id") or request.headers.get("webhook-id") or "")
    event_type = str(event.get("type") or "")
    if not event_id:
        raise web.HTTPBadRequest(text="Missing event ID")
    if event_type == "test.ping":
        return web.json_response({"ok": True, "received": True})
    payment = (event.get("data") or {}).get("payment") or {}
    if event_type != "payment.paid":
        async with db.acquire() as conn:
            await conn.execute("""
                INSERT INTO telebotly_webhook_events(event_id, event_type, payload, processed_at)
                VALUES($1, $2, $3::jsonb, NOW()) ON CONFLICT(event_id) DO NOTHING
            """, event_id, event_type, json.dumps(event))
        return web.json_response({"ok": True, "ignored": True})

    try:
        topup_id = int(payment.get("order_id"))
        payment_minor = int(payment.get("amount_minor"))
    except (ValueError, TypeError):
        raise web.HTTPBadRequest(text="Payment is missing order or amount")
    if payment.get("status") != "paid" or payment.get("currency") != "RUB":
        raise web.HTTPBadRequest(text="Payment is not confirmed in RUB")
    if not payment.get("id"):
        raise web.HTTPBadRequest(text="Payment ID is missing")

    async with db.acquire() as conn:
        async with conn.transaction():
            inserted = await conn.fetchval("""
                INSERT INTO telebotly_webhook_events(event_id, event_type, payload)
                VALUES($1, $2, $3::jsonb)
                ON CONFLICT(event_id) DO NOTHING RETURNING event_id
            """, event_id, event_type, json.dumps(event))
            if not inserted:
                return web.json_response({"ok": True, "duplicate": True})
            topup = await conn.fetchrow("""
                SELECT id, user_id, amount_minor, currency, status,
                       provider_payment_id, livemode
                FROM wallet_topups WHERE id=$1 FOR UPDATE
            """, topup_id)
            if not topup or topup["provider_payment_id"] != str(payment["id"]):
                raise web.HTTPBadRequest(text="Top-up reference does not match")
            if topup["amount_minor"] != payment_minor or topup["currency"] != payment["currency"]:
                raise web.HTTPBadRequest(text="Payment amount does not match top-up")
            if bool(event.get("livemode", False)) != bool(topup["livemode"]):
                raise web.HTTPBadRequest(text="Payment mode does not match top-up")
            if topup["status"] == "credited":
                await conn.execute("""
                    UPDATE telebotly_webhook_events SET processed_at=NOW() WHERE event_id=$1
                """, event_id)
                return web.json_response({"ok": True, "already_credited": True})
            await conn.execute("""
                INSERT INTO cash_wallet_accounts(user_id) VALUES($1)
                ON CONFLICT(user_id) DO NOTHING
            """, topup["user_id"])
            ledger_id = await conn.fetchval("""
                INSERT INTO cash_wallet_ledger(user_id, operation_id, amount_minor, currency, reason)
                VALUES($1, $2, $3, 'RUB', 'telebotly_topup')
                ON CONFLICT(operation_id) DO NOTHING RETURNING id
            """, topup["user_id"], "telebotly:" + str(payment["id"]), payment_minor)
            if ledger_id:
                await conn.execute("""
                    UPDATE cash_wallet_accounts SET balance_minor=balance_minor+$2, updated_at=NOW()
                    WHERE user_id=$1
                """, topup["user_id"], payment_minor)
            await conn.execute("""
                UPDATE wallet_topups SET status='credited', credited_at=NOW(), updated_at=NOW()
                WHERE id=$1
            """, topup_id)
            await conn.execute("""
                UPDATE telebotly_webhook_events SET processed_at=NOW() WHERE event_id=$1
            """, event_id)
    return web.json_response({"ok": True, "credited": True})





# ============================================================
# ROLLYPAY — NEXORA INTERNAL WALLET TOP-UPS
# ============================================================

ROLLYPAY_MIN_TOPUP_MINOR = 1000        # 10 RUB
ROLLYPAY_MAX_TOPUP_MINOR = 10000000    # 100,000 RUB


async def create_rollypay_topup_for_user(user_id: int, amount_minor: int, description: str | None = None):
    """Create one RollyPay payment and persist its reference before returning pay_url."""
    if not ROLLYPAY_API_KEY or not ROLLYPAY_SIGNING_SECRET:
        raise web.HTTPServiceUnavailable(
            text="Пополнение временно недоступно: администратор не настроил RollyPay API."
        )
    if amount_minor < ROLLYPAY_MIN_TOPUP_MINOR or amount_minor > ROLLYPAY_MAX_TOPUP_MINOR:
        raise web.HTTPBadRequest(text="Сумма пополнения должна быть от 10 до 100 000 ₽")

    nonce = secrets.token_urlsafe(24)
    async with db.acquire() as conn:
        topup_id = await conn.fetchval("""
            INSERT INTO wallet_topups(user_id, amount_minor, idempotency_key, livemode)
            VALUES($1, $2, $3, $4) RETURNING id
        """, user_id, amount_minor, "rollypay-" + secrets.token_urlsafe(24), not ROLLYPAY_TEST_MODE)

    amount = f"{Decimal(amount_minor) / Decimal(100):.2f}"
    payload = {
        "amount": amount,
        "payment_currency": "RUB",
        "payment_method": "sbp",
        "order_id": str(topup_id),
        "description": (description or f"Пополнение баланса NEXORA #{topup_id}")[:200],
        "customer_id": str(user_id),
        "metadata": {
            "wallet_topup_id": str(topup_id),
            "user_id": str(user_id),
            "purpose": "nexora_internal_wallet"
        }
    }
    if ROLLYPAY_TEST_MODE:
        payload["test"] = True

    timeout = aiohttp.ClientTimeout(total=25)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(
                f"{ROLLYPAY_API_BASE}/api/v1/payments",
                json=payload,
                headers={
                    "X-API-Key": ROLLYPAY_API_KEY,
                    "X-Nonce": nonce,
                    "Content-Type": "application/json",
                },
            ) as response:
                result = await response.json(content_type=None)
                if response.status not in {200, 201}:
                    logger.warning(
                        "RollyPay create payment rejected: HTTP %s response=%s",
                        response.status, str(result)[:1000]
                    )
                    raise web.HTTPBadGateway(
                        text=f"RollyPay отклонил создание платежа (HTTP {response.status}). Проверь API Key, кассу и доступность СБП."
                    )
    except web.HTTPException:
        async with db.acquire() as conn:
            await conn.execute(
                "UPDATE wallet_topups SET status='failed', updated_at=NOW() WHERE id=$1",
                topup_id,
            )
        raise
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
        logger.warning("RollyPay API request failed: %s", exc)
        async with db.acquire() as conn:
            await conn.execute(
                "UPDATE wallet_topups SET status='failed', updated_at=NOW() WHERE id=$1",
                topup_id,
            )
        raise web.HTTPBadGateway(text="Не удалось связаться с RollyPay")

    payment_id = result.get("payment_id") or result.get("id")
    payment_url = result.get("pay_url")
    response_status = str(result.get("status") or "").lower()
    if (
        not payment_id
        or not payment_url
        or not str(payment_url).startswith("https://pay.rollypay.io/")
        or response_status not in {"created", "pending", "processing"}
    ):
        logger.warning("RollyPay returned incomplete payment response: %s", str(result)[:1000])
        async with db.acquire() as conn:
            await conn.execute(
                "UPDATE wallet_topups SET status='failed', updated_at=NOW() WHERE id=$1",
                topup_id,
            )
        raise web.HTTPBadGateway(text="RollyPay вернул неполные данные платежа")

    returned_amount = result.get("amount")
    if returned_amount is not None:
        try:
            returned_minor = int((Decimal(str(returned_amount)) * 100).quantize(Decimal("1")))
        except (InvalidOperation, ValueError, TypeError):
            raise web.HTTPBadGateway(text="RollyPay вернул некорректную сумму платежа")
        if returned_minor != amount_minor:
            raise web.HTTPBadGateway(text="Сумма платежа в ответе RollyPay не совпала с суммой пополнения")
    returned_currency = str(result.get("payment_currency") or result.get("currency") or "RUB").upper()
    if returned_currency != "RUB":
        raise web.HTTPBadGateway(text="RollyPay вернул неожиданную валюту платежа")

    async with db.acquire() as conn:
        await conn.execute("""
            UPDATE wallet_topups
            SET status='pending', provider_payment_id=$2, payment_url=$3, updated_at=NOW()
            WHERE id=$1
        """, topup_id, str(payment_id), str(payment_url))

    return {
        "ok": True,
        "topup_id": topup_id,
        "payment_id": str(payment_id),
        "payment_url": str(payment_url),
        "amount_minor": amount_minor,
        "currency": "RUB",
        "livemode": not ROLLYPAY_TEST_MODE,
        "status": "pending",
    }


async def create_rollypay_topup(request):
    user = verify_telegram_user(request)
    try:
        data = await request.json()
        amount_minor = int(data.get("amount_minor"))
    except (ValueError, TypeError, json.JSONDecodeError):
        raise web.HTTPBadRequest(text="Укажи сумму пополнения в копейках")
    result = await create_rollypay_topup_for_user(int(user["id"]), amount_minor)
    return web.json_response(result)


def verify_rollypay_signature(secret: str, headers, body: bytes) -> bool:
    """RollyPay signs '<unix_timestamp>.<raw_body>' using HMAC-SHA256 hex."""
    if not secret:
        return False
    timestamp = headers.get("X-Timestamp", "")
    signature = headers.get("X-Signature", "")
    try:
        timestamp_int = int(timestamp)
        if abs(time.time() - timestamp_int) > 300 or not signature:
            return False
        expected = hmac.new(
            secret.encode("utf-8"),
            timestamp.encode("ascii") + b"." + body,
            hashlib.sha256,
        ).hexdigest()
        return hmac.compare_digest(expected, signature.strip().lower())
    except (ValueError, TypeError, UnicodeEncodeError):
        return False


async def rollypay_webhook(request):
    if not ROLLYPAY_SIGNING_SECRET:
        raise web.HTTPServiceUnavailable(text="RollyPay webhook secret is not configured")
    raw_body = await request.read()
    if not verify_rollypay_signature(ROLLYPAY_SIGNING_SECRET, request.headers, raw_body):
        raise web.HTTPUnauthorized(text="Invalid RollyPay signature")
    try:
        event = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise web.HTTPBadRequest(text="Invalid RollyPay event JSON")

    event_type = str(event.get("event_type") or "").strip()
    # The dashboard's signed test-notification ping is not a payment and
    # intentionally has no payment_id/order_id. Acknowledge it only when
    # both the documented event type and test-mode header are present.
    if (
        event_type == "webhook.test"
        and request.headers.get("X-Test-Mode", "").strip().lower() == "true"
    ):
        logger.info("RollyPay signed webhook test notification received")
        return web.json_response({"ok": True, "test": True})

    payment_id = str(event.get("payment_id") or "").strip()
    order_id_raw = str(event.get("order_id") or "").strip()
    status = str(event.get("status") or "").lower()
    if not event_type or not payment_id or not order_id_raw:
        raise web.HTTPBadRequest(text="RollyPay event is missing event_type, payment_id or order_id")
    if order_id_raw.startswith(P2P_TEST_ORDER_PREFIX):
        if p2p_sandbox is None:
            raise web.HTTPNotFound(text="P2P sandbox is not enabled")
        return await p2p_sandbox.webhook(event)
    try:
        topup_id = int(order_id_raw)
    except ValueError:
        raise web.HTTPBadRequest(text="Invalid RollyPay order_id")

    # RollyPay's documented callback has no event UUID. A body hash is stable
    # across retries and prevents the same callback from being credited twice.
    event_id = hashlib.sha256(raw_body).hexdigest()
    payment_minor = None
    if status == "paid" and event_type == "payment.paid":
        try:
            payment_minor = int(
                (Decimal(str(event.get("amount"))) * Decimal(100)).quantize(Decimal("1"))
            )
        except (InvalidOperation, TypeError, ValueError):
            raise web.HTTPBadRequest(text="Invalid RollyPay payment amount")
        if str(event.get("currency") or "").upper() != "RUB":
            raise web.HTTPBadRequest(text="Unexpected RollyPay payment currency")

    user_id = None
    credited_amount = None
    async with db.acquire() as conn:
        async with conn.transaction():
            inserted = await conn.fetchval("""
                INSERT INTO rollypay_webhook_events(event_id, event_type, payload)
                VALUES($1, $2, $3::jsonb)
                ON CONFLICT(event_id) DO NOTHING RETURNING event_id
            """, event_id, event_type, json.dumps(event))
            if not inserted:
                return web.json_response({"ok": True, "duplicate": True})

            topup = await conn.fetchrow("""
                SELECT id, user_id, amount_minor, currency, status,
                       provider_payment_id, livemode
                FROM wallet_topups WHERE id=$1 FOR UPDATE
            """, topup_id)
            if not topup or topup["provider_payment_id"] != payment_id:
                raise web.HTTPBadRequest(text="RollyPay top-up reference does not match")
            if bool(event.get("test", False)) == bool(topup["livemode"]):
                raise web.HTTPBadRequest(text="RollyPay payment mode does not match top-up")

            if status == "paid" and event_type == "payment.paid":
                if payment_minor != int(topup["amount_minor"]) or topup["currency"] != "RUB":
                    raise web.HTTPConflict(text="RollyPay payment amount does not match top-up")
                if topup["status"] != "credited":
                    await conn.execute("""
                        INSERT INTO cash_wallet_accounts(user_id) VALUES($1)
                        ON CONFLICT(user_id) DO NOTHING
                    """, topup["user_id"])
                    ledger_id = await conn.fetchval("""
                        INSERT INTO cash_wallet_ledger(user_id, operation_id, amount_minor, currency, reason)
                        VALUES($1, $2, $3, 'RUB', 'rollypay_topup')
                        ON CONFLICT(operation_id) DO NOTHING RETURNING id
                    """, topup["user_id"], "rollypay:" + payment_id, payment_minor)
                    if ledger_id:
                        await conn.execute("""
                            UPDATE cash_wallet_accounts
                            SET balance_minor=balance_minor+$2, updated_at=NOW()
                            WHERE user_id=$1
                        """, topup["user_id"], payment_minor)
                    await conn.execute("""
                        UPDATE wallet_topups SET status='credited', credited_at=NOW(), updated_at=NOW()
                        WHERE id=$1
                    """, topup_id)
                    user_id = int(topup["user_id"])
                    credited_amount = payment_minor
            elif status in {"canceled", "expired", "refunded", "chargeback"}:
                await conn.execute("""
                    UPDATE wallet_topups SET status=$2, updated_at=NOW()
                    WHERE id=$1 AND status <> 'credited'
                """, topup_id, status)
                if status in {"refunded", "chargeback"} and topup["status"] == "credited":
                    logger.error(
                        "RollyPay reported %s for already credited top-up %s; manual balance reconciliation required",
                        status, topup_id
                    )
                    await conn.execute("""
                        UPDATE wallet_topups SET status=$2, updated_at=NOW() WHERE id=$1
                    """, topup_id, status)

            await conn.execute("""
                UPDATE rollypay_webhook_events SET processed_at=NOW() WHERE event_id=$1
            """, event_id)

    if user_id and credited_amount:
        try:
            await bot.send_message(
                user_id,
                "✅ Пополнение NEXORA успешно!\n"
                f"На внутренний баланс зачислено {format_price(credited_amount, 'RUB')}.\n"
                "Теперь баланс можно использовать для покупок в магазине."
            )
        except Exception:
            logger.exception("Could not notify NEXORA customer about RollyPay top-up")

    return web.json_response({"ok": True, "credited": bool(user_id)})


async def get_rollypay_balance_for_user(user_id: int):
    async with db.acquire() as conn:
        await conn.execute("""
            INSERT INTO cash_wallet_accounts(user_id) VALUES($1)
            ON CONFLICT(user_id) DO NOTHING
        """, user_id)
        account = await conn.fetchrow(
            "SELECT balance_minor FROM cash_wallet_accounts WHERE user_id=$1",
            user_id,
        )
    return int(account["balance_minor"])


def wallet_topup_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="➕ 500 ₽", callback_data="wallet_topup:500"),
            InlineKeyboardButton(text="➕ 1 000 ₽", callback_data="wallet_topup:1000"),
        ],
        [
            InlineKeyboardButton(text="➕ 3 000 ₽", callback_data="wallet_topup:3000"),
            InlineKeyboardButton(text="➕ 5 000 ₽", callback_data="wallet_topup:5000"),
        ],
    ])


async def send_rollypay_invoice(
    message: types.Message,
    user_id: int,
    amount_minor: int,
    description: str | None = None,
):
    try:
        payment = await create_rollypay_topup_for_user(user_id, amount_minor, description)
    except web.HTTPException as exc:
        await message.answer(f"Не удалось создать пополнение: {exc.text}")
        return
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(
            text=f"💳 Оплатить {format_price(amount_minor, 'RUB')}",
            url=payment["payment_url"],
        )
    ]])
    text = (
        f"🧾 Платёж NEXORA #{payment['topup_id']} создан.\n"
        f"Сумма: {format_price(amount_minor, 'RUB')}.\n"
    )
    if description:
        text += f"Комментарий: {description}\n"
    text += "После подтверждения RollyPay деньги автоматически поступят на внутренний баланс."
    await message.answer(text, reply_markup=keyboard)


@dp.message(F.text & ~F.text.startswith("/"))
async def handle_payment_verification_code(message: types.Message):
    user_id = message.from_user.id
    async with db.acquire() as conn:
        pending = await conn.fetchrow(
            "SELECT attempts, blocked_until FROM payment_verification_pending WHERE user_id=$1",
            user_id,
        )
    if not pending:
        raise SkipHandler
    if pending["blocked_until"] and pending["blocked_until"] > datetime.now(timezone.utc):
        await message.answer("Слишком много попыток. Попробуйте позже.")
        return
    if not NEXORA_VERIFICATION_CODE:
        await message.answer("Верификация временно недоступна. Администратор ещё не настроил код.")
        return
    supplied_code = (message.text or "").strip()
    if hmac.compare_digest(supplied_code, NEXORA_VERIFICATION_CODE):
        async with db.acquire() as conn:
            await conn.execute("""
                INSERT INTO verified_payment_users(user_id) VALUES($1)
                ON CONFLICT(user_id) DO NOTHING
            """, user_id)
            await conn.execute("DELETE FROM payment_verification_pending WHERE user_id=$1", user_id)
        await message.answer("✅ Аккаунт успешно верифицирован. Теперь вы можете создавать платежи через /new 500. Повторно вводить код не потребуется.")
        return
    attempts = int(pending["attempts"]) + 1
    blocked = attempts >= 5
    async with db.acquire() as conn:
        await conn.execute("""
            UPDATE payment_verification_pending
            SET attempts=$2, blocked_until=CASE WHEN $3 THEN NOW() + INTERVAL '15 minutes' ELSE NULL END
            WHERE user_id=$1
        """, user_id, attempts, blocked)
    await message.answer("❌ Неверный код. " + ("Попытки временно заблокированы на 15 минут." if blocked else f"Осталось попыток: {5-attempts}."))


@dp.message(Command("p2p", "p2p_new", "p2p_status"))
async def cmd_p2p_sandbox(message: types.Message):
    if not message.from_user or message.chat.type != "private" or not is_admin(message.from_user.id):
        return
    if p2p_sandbox is None:
        await message.answer("Тестовые счета P2P не включены.")
        return
    await p2p_sandbox.command(message)


@dp.callback_query(F.data.startswith(P2P_CARD_PREFIX))
async def cb_p2p_sandbox(query: types.CallbackQuery):
    message = query.message
    if (p2p_sandbox is None or not isinstance(message, types.Message)
            or message.chat.type != "private" or message.chat.id != query.from_user.id
            or not is_admin(query.from_user.id)):
        await query.answer()
        return
    await p2p_sandbox.callback(query)


@dp.message(Command("new"))
async def cmd_new_payment(message: types.Message):
    user_id = message.from_user.id
    if not is_admin(user_id):
        async with db.acquire() as conn:
            verified = await conn.fetchval("SELECT 1 FROM verified_payment_users WHERE user_id=$1", user_id)
            if not verified:
                await conn.execute("""
                    INSERT INTO payment_verification_pending(user_id, attempts, created_at, blocked_until)
                    VALUES($1, 0, NOW(), NULL)
                    ON CONFLICT(user_id) DO NOTHING
                """, user_id)
                await message.answer("🔐 Для доступа к созданию платежей NEXORA введите одноразовый код следующим сообщением.")
                return
    parts = message.text.split(maxsplit=2)
    if len(parts) < 2:
        await message.answer(
            "Формат: /new СУММА [комментарий]\n"
            "Примеры:\n/new 10\n/new 150 Оплата заказа #123"
        )
        return
    try:
        amount = Decimal(parts[1].replace(",", "."))
        amount_minor = int((amount * 100).quantize(Decimal("1")))
        if amount != Decimal(amount_minor) / Decimal(100):
            raise ValueError
    except (InvalidOperation, ValueError, TypeError):
        await message.answer("Укажите корректную сумму, например: /new 10")
        return
    if amount_minor < ROLLYPAY_MIN_TOPUP_MINOR or amount_minor > ROLLYPAY_MAX_TOPUP_MINOR:
        await message.answer("Сумма должна быть от 10 до 100 000 ₽.")
        return
    description = parts[2].strip()[:200] if len(parts) > 2 else None
    await send_rollypay_invoice(message, message.from_user.id, amount_minor, description)


@dp.message(Command("balance"))
async def cmd_balance(message: types.Message):
    balance = await get_rollypay_balance_for_user(message.from_user.id)
    await message.answer(
        f"💰 Ваш внутренний баланс NEXORA: {format_price(balance, 'RUB')}.\n"
        "Баланс предназначен только для покупок.",
        reply_markup=wallet_topup_keyboard(),
    )


@dp.message(Command("topup"))
async def cmd_topup(message: types.Message):
    raw_amount = message.text.partition(" ")[2].strip().replace(",", ".")
    if not raw_amount:
        await message.answer(
            "Укажите сумму пополнения командой:\n/topup 500\n\n"
            "Минимум — 500 ₽, максимум — 100 000 ₽.",
            reply_markup=wallet_topup_keyboard(),
        )
        return
    try:
        amount_minor = int((Decimal(raw_amount) * 100).quantize(Decimal("1")))
    except (InvalidOperation, ValueError, TypeError):
        await message.answer("Укажите корректную сумму, например: /topup 1000")
        return
    await send_rollypay_invoice(message, message.from_user.id, amount_minor)


@dp.callback_query(lambda query: query.data and query.data.startswith("wallet_topup:"))
async def callback_wallet_topup(query: types.CallbackQuery):
    try:
        amount = int(query.data.split(":", 1)[1])
    except (ValueError, IndexError):
        await query.answer("Некорректная сумма", show_alert=True)
        return
    await query.answer()
    await send_rollypay_invoice(query.message, query.from_user.id, amount * 100)


@dp.callback_query(lambda query: query.data == "wallet_balance")
async def callback_wallet_balance(query: types.CallbackQuery):
    balance = await get_rollypay_balance_for_user(query.from_user.id)
    await query.answer()
    await query.message.answer(
        f"💰 Ваш внутренний баланс NEXORA: {format_price(balance, 'RUB')}.\n"
        "Баланс предназначен только для покупок.",
        reply_markup=wallet_topup_keyboard(),
    )


async def sell_inventory_item(request):
    user = verify_telegram_user(request)
    try:
        inventory_id = int(request.match_info["inventory_id"])
    except (ValueError, TypeError):
        raise web.HTTPBadRequest(text="Некорректный ID предмета")

    async with db.acquire() as conn:
        async with conn.transaction():
            item = await conn.fetchrow("""
                SELECT id, item_type, item_name, market_hash_name, value_minor
                FROM user_inventory
                WHERE id=$1 AND user_id=$2 AND consumed_at IS NULL
                FOR UPDATE
            """, inventory_id, user["id"])
            if not item:
                raise web.HTTPNotFound(text="Предмет уже продан, использован или не найден")
            if item["item_type"] != "skin" or not item["market_hash_name"]:
                raise web.HTTPBadRequest(text="Этот тип предмета нельзя продать за виртуальные рубли")

            price = await conn.fetchrow("""
                SELECT lowest_price, fetched_at FROM cs2_steam_prices
                WHERE market_hash_name=$1 AND price_source <> 'steam'
            """, item["market_hash_name"])
            fresh = bool(price and
                         (datetime.now(timezone.utc) - price["fetched_at"]).total_seconds() <= 43200)
            market_minor = steam_price_to_minor(price["lowest_price"]) if fresh else None
            # Demo-only fallback: use catalog virtual value when no fresh quote exists.
            virtual_base = market_minor or int(item["value_minor"] or 0)
            if not virtual_base:
                queue_cs2_price_refresh([{"market_hash_name": item["market_hash_name"]}])
                raise web.HTTPConflict(text="Не удалось рассчитать виртуальную стоимость предмета. Попробуйте позже.")
            sale_minor = virtual_base * 90 // 100
            if sale_minor <= 0:
                raise web.HTTPConflict(text="Не удалось рассчитать цену продажи")
            await conn.execute("""
                INSERT INTO wallet_accounts(user_id) VALUES($1)
                ON CONFLICT (user_id) DO NOTHING
            """, user["id"])
            await conn.execute("""
                UPDATE user_inventory SET consumed_at=NOW() WHERE id=$1
            """, inventory_id)
            await conn.execute("""
                INSERT INTO wallet_ledger(user_id, inventory_id, amount_minor, currency, reason)
                VALUES($1,$2,$3,'RUB','virtual_skin_sale')
            """, user["id"], inventory_id, sale_minor)
            wallet = await conn.fetchrow("""
                UPDATE wallet_accounts
                SET balance_minor=balance_minor+$2, updated_at=NOW()
                WHERE user_id=$1 RETURNING balance_minor
            """, user["id"], sale_minor)

    return web.json_response({
        "ok": True, "inventory_id": inventory_id,
        "item_name": item["item_name"], "credited_minor": sale_minor,
        "balance_minor": wallet["balance_minor"], "currency": "RUB",
        "virtual_only": True,
        "message": "Предмет обменян на виртуальные рубли. Вывод средств отключён."
    })


async def get_inventory(request):
    user = verify_telegram_user(request)
    try:
        cursor = getattr(request, "query", {}).get("before")
        before = int(cursor) if cursor else None
        if before is not None and not 0 < before <= 2**63 - 1:
            raise ValueError
    except (ValueError, TypeError):
        raise web.HTTPBadRequest(text="Некорректная страница инвентаря")
    async with db.acquire() as conn:
        rows = await conn.fetch("""
            SELECT i.id, i.item_type, i.item_name, i.rarity, i.image_url,
                   i.value_minor, i.source, i.created_at, i.market_hash_name,
                   i.wear, i.stattrak, i.souvenir, i.phase,
                   p.lowest_price, p.fetched_at, p.price_source,
                   (f.inventory_id IS NOT NULL) AS is_favorite
            FROM user_inventory i
            LEFT JOIN cs2_steam_prices p ON p.market_hash_name=i.market_hash_name
                AND p.price_source <> 'steam' AND p.currency='RUB'
            LEFT JOIN user_inventory_favorites f
                ON f.inventory_id=i.id AND f.user_id=i.user_id
            WHERE i.user_id = $1 AND i.consumed_at IS NULL
              AND ($2::bigint IS NULL OR i.id < $2)
            ORDER BY i.id DESC LIMIT 101
        """, user["id"], before)
    next_cursor = rows[99]["id"] if len(rows) > 100 else None
    rows = rows[:100]
    items = []
    for row in rows:
        age_seconds = (datetime.now(timezone.utc) - row["fetched_at"]).total_seconds() if row["fetched_at"] else float("inf")
        quote = market_quote(row["market_hash_name"], row)
        market_minor = quote["market_price_minor"]
        refresh_due = quote["market_price_source"] != "market_csgo_rub" and age_seconds > CS2_PRICE_REFRESH_TTL_SECONDS
        if row["market_hash_name"] and refresh_due:
            queue_cs2_price_refresh([{"market_hash_name": row["market_hash_name"]}])
        items.append({
            "id": row["id"], "item_type": row["item_type"],
            "item_name": row["item_name"], "rarity": row["rarity"],
            "image_url": row["image_url"],
            "value_minor": market_minor or row["value_minor"] or cs2_virtual_value(row["rarity"]),
            "demo_value_minor": cs2_virtual_value(row["rarity"]),
            **quote,
            "market_price_stale": bool(market_minor and refresh_due),
            "sell_value_minor": ((market_minor or int(row["value_minor"] or 0)) * 90 // 100),
            "price_updated_at": quote["market_price_updated_at"],
            "source": row["source"], "created_at": row["created_at"].isoformat(),
            "market_hash_name": row["market_hash_name"], "wear": row["wear"],
            "stattrak": row["stattrak"], "souvenir": row["souvenir"],
            "phase": row["phase"], "is_favorite": row["is_favorite"]
        })
    return web.json_response({"items": items, "next_cursor": next_cursor},
                             headers={"Cache-Control": "no-store"})

# ============================================================
# CS2 PUBLIC CATALOG AND VIRTUAL UPGRADER
# ============================================================

CS2_CATALOG_URLS = {
    "skins": "https://raw.githubusercontent.com/ByMykel/CSGO-API/main/public/api/en/skins_not_grouped.json",
    "cases": "https://raw.githubusercontent.com/ByMykel/CSGO-API/main/public/api/en/crates.json",
}

def cs2_virtual_value(rarity) -> int:
    label = str((rarity or {}).get("name", rarity or "")).lower() if isinstance(rarity, dict) else str(rarity or "").lower()
    if any(x in label for x in ("extraordinary", "covert", "тайное", "контрабанд", "contraband")):
        return 80000
    if any(x in label for x in ("classified", "засекреч")):
        return 30000
    if any(x in label for x in ("restricted", "запрещ")):
        return 12000
    if any(x in label for x in ("mil-spec", "армейское", "армейск")):
        return 5000
    if any(x in label for x in ("industrial", "промышлен")):
        return 2500
    return 1500


def cs2_case_weight(rarity) -> int:
    label = str(rarity or "").lower()
    if any(x in label for x in ("covert", "тайное", "extraordinary")):
        return 2
    if any(x in label for x in ("classified", "засекреч")):
        return 8
    if any(x in label for x in ("restricted", "запрещ")):
        return 24
    if any(x in label for x in ("mil-spec", "армейск")):
        return 72
    if any(x in label for x in ("industrial", "промышлен")):
        return 150
    return 220

async def persist_cs2_skin_catalog(items):
    """Persist the complete normalized skin catalog in small additive batches."""
    if not items or db is None:
        return 0
    rows = [
        (
            item["market_hash_name"], item.get("base_name", ""),
            item.get("weapon", ""), item.get("wear", ""),
            item.get("rarity", ""), item.get("phase", ""),
            bool(item.get("stattrak")), bool(item.get("souvenir")),
            item.get("image_url"), int(item.get("value_minor") or 0),
        )
        for item in items if item.get("market_hash_name")
    ]
    async with db.acquire() as conn:
        for offset in range(0, len(rows), 500):
            await conn.executemany("""
                INSERT INTO cs2_skin_catalog(
                    market_hash_name, base_name, weapon, wear, rarity, phase,
                    stattrak, souvenir, image_url, value_minor, catalog_updated_at
                ) VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,NOW())
                ON CONFLICT (market_hash_name) DO UPDATE SET
                    base_name=EXCLUDED.base_name,
                    weapon=EXCLUDED.weapon,
                    wear=EXCLUDED.wear,
                    rarity=EXCLUDED.rarity,
                    phase=EXCLUDED.phase,
                    stattrak=EXCLUDED.stattrak,
                    souvenir=EXCLUDED.souvenir,
                    image_url=COALESCE(EXCLUDED.image_url, cs2_skin_catalog.image_url),
                    value_minor=EXCLUDED.value_minor,
                    catalog_updated_at=NOW()
            """, rows[offset:offset + 500])
    logger.info("CS2 skin catalog persisted: %s variants", len(rows))
    return len(rows)


async def load_cs2_catalog(kind: str):
    if kind not in CS2_CATALOG_URLS:
        raise web.HTTPBadRequest(text="Неизвестный тип каталога")
    now = time.time()
    if kind in CS2_CATALOG_CACHE and now - CS2_CATALOG_CACHE_AT.get(kind, 0) < 21600:
        return CS2_CATALOG_CACHE[kind]
    timeout = aiohttp.ClientTimeout(total=18)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(CS2_CATALOG_URLS[kind], headers={"User-Agent": "QR-BOT-PRO/1.0"}) as response:
                if response.status != 200:
                    raise RuntimeError(f"catalog upstream returned {response.status}")
                raw = await response.json(content_type=None)
        if not isinstance(raw, list):
            raise RuntimeError("catalog payload is not a list")
        normalized = []
        for entry in raw:
            if not isinstance(entry, dict):
                continue
            name = str(entry.get("name") or "").strip()
            image_url = str(entry.get("image") or "").strip()
            if not name:
                continue
            if not image_url.startswith("https://"):
                image_url = None
            rarity = entry.get("rarity") or {}
            rarity_name = rarity.get("name", "Неизвестно") if isinstance(rarity, dict) else str(rarity)
            wear = entry.get("wear") or {}
            wear_name = wear.get("name", "") if isinstance(wear, dict) else str(wear or "")
            weapon = entry.get("weapon") or {}
            weapon_name = weapon.get("name", "") if isinstance(weapon, dict) else str(weapon or "")
            market_hash_name = str(entry.get("market_hash_name") or name).strip()
            item = {
                "id": str(entry.get("id") or market_hash_name),
                "skin_id": str(entry.get("skin_id") or entry.get("id") or market_hash_name),
                "name": market_hash_name if kind == "skins" else name,
                "base_name": name,
                "contains_ids": [
                    str(item.get("id")) for item in (
                        list(entry.get("contains") or []) + list(entry.get("contains_rare") or [])
                    )
                    if isinstance(item, dict) and item.get("id") is not None
                ] if kind == "cases" else [],
                "market_hash_name": market_hash_name,
                "weapon": weapon_name,
                "wear": wear_name,
                "rarity": rarity_name,
                "stattrak": bool(entry.get("stattrak", False)),
                "souvenir": bool(entry.get("souvenir", False)),
                "phase": str(entry.get("phase") or ""),
                "float_min": entry.get("min_float"),
                "float_max": entry.get("max_float"),
                "crate_ids": [
                    str(crate.get("id")) for crate in (entry.get("crates") or [])
                    if isinstance(crate, dict) and crate.get("id") is not None
                ],
                "crate_names": [
                    str(crate.get("name")).strip().casefold()
                    for crate in (entry.get("crates") or [])
                    if isinstance(crate, dict) and crate.get("name")
                ],
                "image_url": image_url,
                "value_minor": cs2_virtual_value(rarity),
                "item_type": "skin" if kind == "skins" else "case",
            }
            normalized.append(item)
        normalized.sort(key=lambda x: (x["value_minor"], x["name"]))
        if kind == "skins":
            await persist_cs2_skin_catalog(normalized)
        CS2_CATALOG_CACHE[kind] = normalized
        CS2_CATALOG_CACHE_AT[kind] = now
        return normalized
    except web.HTTPException:
        raise
    except Exception:
        logger.exception("Could not load CS2 %s catalog", kind)
        if kind in CS2_CATALOG_CACHE:
            return CS2_CATALOG_CACHE[kind]
        raise web.HTTPServiceUnavailable(text="Каталог CS2 временно недоступен")



def steam_price_to_minor(value):
    """Parse a localized Steam RUB price into kopecks without guessing missing values."""
    if not value or "-" in str(value):
        return None
    raw = re.sub(r"[^0-9,\.]", "", str(value))
    if not raw:
        return None
    if "," in raw and "." in raw:
        decimal_sep = "," if raw.rfind(",") > raw.rfind(".") else "."
        thousands_sep = "." if decimal_sep == "," else ","
        raw = raw.replace(thousands_sep, "").replace(decimal_sep, ".")
    elif "," in raw:
        raw = raw.replace(",", ".")
    try:
        amount = Decimal(raw)
        if amount <= 0:
            return None
        return int(amount * 100)
    except (InvalidOperation, ValueError):
        return None


async def get_usd_rub_rate(session):
    """Fetch and cache the current USD/RUB reference rate for marketplace quotes."""
    global USD_RUB_RATE, USD_RUB_RATE_AT
    if USD_RUB_RATE and time.time() - USD_RUB_RATE_AT < 3600:
        return USD_RUB_RATE
    async with session.get("https://open.er-api.com/v6/latest/USD") as response:
        if response.status != 200:
            raise RuntimeError(f"FX service returned HTTP {response.status}")
        payload = await response.json(content_type=None)
    rate = (payload.get("rates") or {}).get("RUB")
    if not rate or float(rate) <= 0:
        raise RuntimeError("USD/RUB rate is missing")
    USD_RUB_RATE = Decimal(str(rate))
    USD_RUB_RATE_AT = time.time()
    return USD_RUB_RATE


async def _save_market_price_updates(updates):
    if not updates:
        return 0
    async with db.acquire() as conn:
        await conn.executemany("""
            INSERT INTO cs2_steam_prices(
                market_hash_name, lowest_price, median_price,
                volume, currency, fetched_at, price_source, image_url
            )
            VALUES($1, $2, NULL, NULL, 'RUB', $3, $4, $5)
            ON CONFLICT (market_hash_name) DO UPDATE SET
                lowest_price=EXCLUDED.lowest_price,
                median_price=NULL,
                volume=NULL,
                currency='RUB',
                fetched_at=EXCLUDED.fetched_at,
                price_source=EXCLUDED.price_source,
                image_url=COALESCE(EXCLUDED.image_url, cs2_steam_prices.image_url)
            WHERE cs2_steam_prices.fetched_at IS NULL OR EXCLUDED.fetched_at >= cs2_steam_prices.fetched_at
        """, updates)
    # Updated quotes appear on the next 30-second cache refresh.
    return len(updates)


def _parse_market_timestamp(value):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except (TypeError, ValueError):
        return None


async def _fetch_openskin_prices(session, batch):
    """Fetch up to 500 exact market names from OpenSkin's public batch endpoint."""
    global OPENSKIN_RETRY_AT
    if time.monotonic() < OPENSKIN_RETRY_AT:
        return []
    try:
        async with session.post(
            "https://api.openskin.dev/v1/prices/batch",
            json={"items": batch},
            headers={"Accept": "application/json"},
        ) as response:
            if response.status != 200:
                if response.status == 429 or response.status >= 500:
                    OPENSKIN_RETRY_AT = time.monotonic() + 180
                logger.warning("OpenSkin batch returned HTTP %s", response.status)
                return []
            payload = await response.json(content_type=None)
    except asyncio.CancelledError:
        raise
    except Exception:
        OPENSKIN_RETRY_AT = time.monotonic() + 180
        logger.warning("OpenSkin price batch failed", exc_info=True)
        return []

    data = payload.get("data", {}) if isinstance(payload, dict) else {}
    if not isinstance(data, dict) or not data:
        logger.info("OpenSkin returned no priced items for batch of %s", len(batch))
        return []

    now = datetime.now(timezone.utc)
    fx_rate = None
    updates = []
    for market_name, item in data.items():
        if not isinstance(item, dict):
            continue
        steam = item.get("steam") or {}
        lowest = item.get("lowest_ask") or {}
        # Use the cheapest currently listed ask across supported marketplaces,
        # like case sites that benchmark against tradable marketplace listings.
        # Fall back to Steam's own ask only when the aggregator has no floor quote.
        price = lowest.get("price")
        marketplace = str(lowest.get("marketplace") or "").strip().lower()
        provider = (
            "openskin_" + re.sub(r"[^a-z0-9_]+", "_", marketplace)[:32]
            if marketplace else "openskin_market"
        )
        if price is None:
            price = steam.get("ask")
            provider = "openskin_steam"
        if price is None:
            for marketplace in ("skinport", "csfloat", "buff", "youpin"):
                quote = item.get(marketplace) or {}
                if quote.get("ask") is not None:
                    price = quote["ask"]
                    provider = "openskin_" + marketplace
                    break
        try:
            usd_price = Decimal(str(price))
        except (InvalidOperation, TypeError, ValueError):
            continue
        if not usd_price.is_finite() or usd_price <= 0:
            continue
        updated_at = _parse_market_timestamp(item.get("updated_at") or payload.get("updated_at"))
        if updated_at and (now - updated_at).total_seconds() > CS2_PRICE_USABLE_TTL_SECONDS:
            continue
        if updated_at and updated_at > now + timedelta(minutes=5):
            continue
        if fx_rate is None:
            try:
                fx_rate = await get_usd_rub_rate(session)
            except Exception:
                logger.warning("USD/RUB rate unavailable; OpenSkin quotes were not stored", exc_info=True)
                return []
        rub_price = (usd_price * fx_rate).quantize(Decimal("0.01"))
        if rub_price <= 0:
            continue
        # Keep the upstream observation time where supplied; this lets the
        # normal seven-day freshness check reject old market snapshots.
        fetched_at = updated_at or now
        image_url = str(item.get("icon_url") or item.get("image_url") or "").strip()
        if not image_url.startswith("https://"):
            image_url = None
        updates.append((market_name, f"{rub_price} ₽", fetched_at, provider, image_url))
    return updates


async def _fetch_apiskins_prices(session, batch):
    """Legacy paid-key provider fallback; a 429 is remembered instead of busy-looped."""
    global APISKINS_COOLDOWN_UNTIL
    if not APISKINS_API_KEY or time.time() < APISKINS_COOLDOWN_UNTIL:
        return []
    payload = {
        "market_hash_names": batch,
        "providers": ["lis_skins", "market_csgo", "cs_float", "skinport", "dmarket", "waxpeer"],
    }
    try:
        async with session.post(
            "https://api.apiskins.com/v1/offers/batch",
            json=payload,
            headers={"Accept": "application/json", "X-API-KEY": APISKINS_API_KEY},
        ) as response:
            if response.status == 429:
                APISKINS_COOLDOWN_UNTIL = time.time() + 1800
                logger.warning("API Skins rate limited; fallback disabled for 30 minutes")
                return []
            if response.status != 200:
                body = (await response.text())[:250]
                logger.warning("API Skins fallback returned HTTP %s: %s", response.status, body)
                return []
            offers_payload = await response.json(content_type=None)
        if not isinstance(offers_payload, list):
            return []
        rate = await get_usd_rub_rate(session)
        updates = []
        for item in offers_payload:
            if not isinstance(item, dict):
                continue
            by_provider = {
                offer.get("provider"): offer.get("price")
                for offer in item.get("offers", [])
                if isinstance(offer, dict)
            }
            provider = next(
                (name for name in ("lis_skins", "market_csgo", "cs_float", "skinport", "dmarket", "waxpeer")
                 if by_provider.get(name) is not None),
                None,
            )
            if not provider:
                continue
            try:
                rub_price = (Decimal(str(by_provider[provider])) * rate).quantize(Decimal("0.01"))
            except (InvalidOperation, TypeError, ValueError):
                continue
            if rub_price > 0 and item.get("market_hash_name"):
                updates.append((item["market_hash_name"], f"{rub_price} ₽", datetime.now(timezone.utc), provider, None))
        return updates
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.warning("API Skins fallback failed", exc_info=True)
        return []


async def cs2_steam_price_worker():
    """Refresh market quotes in one batch, preferring OpenSkin over quota-limited API Skins."""
    timeout = aiohttp.ClientTimeout(total=35, connect=10)
    headers = {"Accept": "application/json"}
    async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
        while True:
            first = await CS2_PRICE_QUEUE.get()
            batch = [first]
            # Keep provider requests and in-memory batches small on Render Free (512 MiB).
            while len(batch) < 100:
                try:
                    batch.append(CS2_PRICE_QUEUE.get_nowait())
                except asyncio.QueueEmpty:
                    break
            try:
                if not APISKINS_API_KEY and OPENSKIN_RETRY_AT > time.monotonic():
                    await asyncio.sleep(OPENSKIN_RETRY_AT - time.monotonic())
                needed = [name for name in batch if not market_quote(name)["market_price_minor"]]
                if not needed:
                    continue
                updates = await _fetch_openskin_prices(session, needed)
                updated_names = {row[0] for row in updates}
                missing = [name for name in needed if name not in updated_names]
                if missing:
                    # Use API Skins only for gaps, never for items already priced
                    # by OpenSkin. A 429 is remembered and never stalls the queue.
                    updates.extend(await _fetch_apiskins_prices(session, missing))
                saved = await _save_market_price_updates(updates)
                updated_names = {row[0] for row in updates}
                async with db.acquire() as conn:
                    await conn.executemany("""
                        INSERT INTO cs2_price_checks(market_hash_name, last_checked_at, has_quote, price_source)
                        VALUES($1, NOW(), $2, $3)
                        ON CONFLICT (market_hash_name) DO UPDATE SET
                            last_checked_at=NOW(),
                            has_quote=EXCLUDED.has_quote,
                            price_source=EXCLUDED.price_source
                    """, [
                        (name, name in updated_names,
                         next((row[3] for row in updates if row[0] == name), None))
                        for name in needed
                    ])
                logger.info(
                    "CS2 market price batch completed: %s requested, %s updated (OpenSkin primary)",
                    len(needed), saved
                )
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.warning("CS2 market price worker failed for batch of %s", len(batch), exc_info=True)
            finally:
                for market_name in batch:
                    CS2_PRICE_QUEUED.discard(market_name)
                    CS2_PRICE_QUEUE.task_done()
            await asyncio.sleep(0.05)


def queue_cs2_price_refresh(items):
    """Queue a bounded batch of missing/stale prices; duplicates are coalesced."""
    for item in items:
        if CS2_PRICE_QUEUE.qsize() >= 1000:
            break
        market_name = item.get("market_hash_name")
        if market_name in RUB_SNAPSHOT[2] and -300 <= time.time()-RUB_SNAPSHOT[0] <= 3600:
            continue
        if market_name and market_name not in CS2_PRICE_QUEUED:
            CS2_PRICE_QUEUED.add(market_name)
            CS2_PRICE_QUEUE.put_nowait(market_name)


async def cs2_price_catalog_warmup():
    """Warm all CS2 skin quotes in the background without delaying app startup."""
    try:
        catalog = await load_cs2_catalog("skins")
        names = [item["market_hash_name"] for item in catalog if item.get("market_hash_name")]
        async with db.acquire() as conn:
            rows = await conn.fetch("""
                SELECT market_hash_name FROM cs2_price_checks
                WHERE last_checked_at > NOW() - INTERVAL '12 hours'
                UNION
                SELECT market_hash_name FROM cs2_steam_prices
                WHERE fetched_at > NOW() - INTERVAL '12 hours'
                  AND lowest_price IS NOT NULL
            """)
        fresh = {row["market_hash_name"] for row in rows}
        pending = [name for name in names if name not in fresh]
        logger.info(
            "CS2 catalog price warmup: %s total skins, %s already fresh, %s queued",
            len(names), len(fresh), len(pending)
        )
        for offset in range(0, len(pending), 500):
            # Leave room for user-triggered refreshes and keep the worker queue bounded.
            while CS2_PRICE_QUEUE.qsize() > 500:
                await asyncio.sleep(0.5)
            queue_cs2_price_refresh(
                {"market_hash_name": name} for name in pending[offset:offset + 500]
            )
            await asyncio.sleep(0.25)
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.warning("CS2 catalog price warmup failed", exc_info=True)


async def upgrade_catalog(local=False):
    """Keep virtual upgrades available with the active cases during provider outages."""
    if not local:
        try:
            catalog = await load_cs2_catalog("skins")
            if catalog:
                return catalog
        except web.HTTPServiceUnavailable:
            logger.warning("Upgrade catalog unavailable, using active case items")
    async with db.acquire() as conn:
        rows = await conn.fetch("""
            SELECT DISTINCT ON (COALESCE(i.market_hash_name, i.name))
                   i.id, i.name, i.rarity, i.image_url, i.market_hash_name,
                   i.wear, i.phase, i.stattrak, i.souvenir, i.value_minor
            FROM case_items i JOIN cases c ON c.id=i.case_id
            WHERE i.is_active AND c.active AND c.price_minor=0
            ORDER BY COALESCE(i.market_hash_name, i.name), i.id
        """)
    return [dict(row, id=f"local:{row['id']}", item_type="skin",
                 market_hash_name=row["market_hash_name"] or "",
                 wear=row["wear"] or "", phase=row["phase"] or "",
                 value_minor=row["value_minor"] or cs2_virtual_value(row["rarity"]))
            for row in rows]


async def get_cs2_skins(request):
    catalog = (await upgrade_catalog() if "demo_min" in request.query
               else await load_cs2_catalog("skins"))
    query = request.query.get("q", "").strip().casefold()[:80]
    wear_filter = request.query.get("wear", "").strip().casefold()
    rarity_filter = request.query.get("rarity", "").strip().casefold()
    phase_filter = request.query.get("phase", "").strip().casefold()
    stattrak_only = request.query.get("stattrak") == "1"
    souvenir_only = request.query.get("souvenir") == "1"
    # No implicit price filter: return every matching CS2 skin variant.
    # Price bounds are applied only when the user explicitly enters them.
    min_raw = request.query.get("min_price", "").strip()
    max_raw = request.query.get("max_price", "").strip()
    min_price_minor = steam_price_to_minor(min_raw) if min_raw else None
    max_price_minor = steam_price_to_minor(max_raw) if max_raw else None
    if min_price_minor is not None:
        min_price_minor = max(200, min_price_minor)
    if max_price_minor is not None:
        max_price_minor = min(10000000, max_price_minor)
    if min_price_minor is not None and max_price_minor is not None and min_price_minor > max_price_minor:
        raise web.HTTPBadRequest(text="Минимальная цена не может быть выше максимальной")
    sort = request.query.get("sort", "name")
    try:
        page = max(0, min(int(request.query.get("page", "0")), 10000))
        limit = max(1, min(int(request.query.get("limit", "24")), 40))
    except ValueError:
        page, limit = 0, 48

    # Search is optional: with an empty query the UI can browse the entire
    # paginated CS2 catalog; no giant response is sent to the client.
    terms = [term for term in query.split() if term]
    items = [
        item for item in catalog
        if all(term in (
            item["name"] + " " + item.get("base_name", "") + " " +
            item.get("weapon", "") + " " + item.get("rarity", "") + " " +
            item.get("wear", "") + " " + item.get("phase", "") +
            (" StatTrak" if item.get("stattrak") else "") +
            (" Souvenir" if item.get("souvenir") else "")
        ).casefold() for term in terms)
    ]
    if wear_filter:
        items = [x for x in items if x.get("wear", "").casefold() == wear_filter]
    if rarity_filter:
        items = [x for x in items if x.get("rarity", "").casefold() == rarity_filter]
    if phase_filter:
        items = [x for x in items if x.get("phase", "").casefold() == phase_filter]
    if stattrak_only:
        items = [x for x in items if x.get("stattrak")]
    if souvenir_only:
        items = [x for x in items if x.get("souvenir")]

    # Apply demo bounds before pagination, independently of market quotes.
    if "demo_min" in request.query or "demo_max" in request.query:
        try:
            low = int(request.query.get("demo_min", "0"))
            high = int(request.query.get("demo_max", "10000000"))
        except ValueError:
            raise web.HTTPBadRequest(text="Укажите числовой диапазон баллов")
        if not 0 <= low <= high <= 10000000:
            raise web.HTTPBadRequest(text="Проверьте диапазон баллов")
        items = [x for x in items if low <= cs2_virtual_value(x.get("rarity")) <= high]
    all_prices = {}
    price_pending_count = 0
    if items and (
        sort in {"price_asc", "price_desc"}
        or min_price_minor is not None
        or max_price_minor is not None
    ):
        all_names = [x["market_hash_name"] for x in items]
        async with db.acquire() as conn:
            all_price_rows = await conn.fetch("""
                SELECT market_hash_name, lowest_price, fetched_at
                FROM cs2_steam_prices
                WHERE market_hash_name = ANY($1::text[])
                  AND price_source <> 'steam' AND currency='RUB'
            """, all_names)
        now_utc = datetime.now(timezone.utc)
        all_prices = {
            row["market_hash_name"]: steam_price_to_minor(row["lowest_price"])
            for row in all_price_rows
            if (now_utc - row["fetched_at"]).total_seconds() <= CS2_PRICE_USABLE_TTL_SECONDS
            and steam_price_to_minor(row["lowest_price"]) is not None
        }
        if -300 <= time.time()-RUB_SNAPSHOT[0] <= 3600:
            all_prices.update((name, RUB_SNAPSHOT[2][name]) for name in all_names if name in RUB_SNAPSHOT[2])
        # If the user applies a price filter, request prices for the next
        # 100 matching skins in one API Skins batch. Never fabricate a price.
        missing_price_items = [
            x for x in items if x["market_hash_name"] not in all_prices
        ]
        price_pending_count = len(missing_price_items)
        queue_cs2_price_refresh(missing_price_items[:100])

    if min_price_minor is not None or max_price_minor is not None:
        items = [
            x for x in items
            if all_prices.get(x["market_hash_name"]) is not None
            and (min_price_minor is None or all_prices[x["market_hash_name"]] >= min_price_minor)
            and (max_price_minor is None or all_prices[x["market_hash_name"]] <= max_price_minor)
        ]

    if sort in {"price_asc", "price_desc"}:
        items.sort(
            key=lambda x: (
                all_prices.get(x["market_hash_name"]) is None,
                -(all_prices.get(x["market_hash_name"]) or 0)
                if sort == "price_desc"
                else (all_prices.get(x["market_hash_name"]) or 0),
            )
        )
    elif sort in {"demo_asc", "demo_desc"}:
        items.sort(key=lambda x: cs2_virtual_value(x.get("rarity")), reverse=sort=="demo_desc")
    elif sort == "rarity":
        items.sort(key=lambda x: x.get("rarity", ""))
    else:
        items.sort(key=lambda x: x.get("name", "").casefold())

    total = len(items)
    start = page * limit
    page_items = items[start:start + limit]
    names = [x["market_hash_name"] for x in page_items]

    async with db.acquire() as conn:
        price_rows = await conn.fetch("""
            SELECT market_hash_name, lowest_price, median_price, volume, fetched_at,
                   price_source, image_url
            FROM cs2_steam_prices
            WHERE market_hash_name = ANY($1::text[])
              AND price_source <> 'steam' AND currency='RUB'
        """, names) if names else []
    prices = {row["market_hash_name"]: row for row in price_rows}

    enriched = []
    stale = []
    now = time.time()
    for source in page_items:
        item = dict(source)
        price = prices.get(item["market_hash_name"])
        if price:
            item["steam_lowest_price"] = price["lowest_price"]
            item["steam_median_price"] = price["median_price"]
            item["steam_volume"] = price["volume"]
            item["steam_fetched_at"] = price["fetched_at"].isoformat()
            if not item.get("image_url") and price["image_url"]:
                item["image_url"] = price["image_url"]
        else:
            item.update(steam_lowest_price=None, steam_median_price=None, steam_volume=None, steam_fetched_at=None)
        item.update(market_quote(item["market_hash_name"], price, now))
        if item["market_price_minor"]:
            item["value_minor"] = item["market_price_minor"]
        refresh = item["market_price_source"] != "market_csgo_rub" and (
            not price or now - price["fetched_at"].timestamp() > CS2_PRICE_REFRESH_TTL_SECONDS)
        item["market_price_stale"] = bool(item["market_price_minor"] and refresh)
        if refresh:
            stale.append(source)
        item["demo_value_minor"] = cs2_virtual_value(item.get("rarity"))
        enriched.append(item)

    # Warm the visible page in one batch so unpriced targets become selectable
    # without requiring the user to click a disabled card or change sort order.
    price_pending_count = sum(1 for item in enriched if not item.get("market_price_minor"))
    queue_cs2_price_refresh(stale[:40])
    return web.json_response({
        "items": enriched,
        "total": total,
        "matched": total,
        "page": page,
        "limit": limit,
        "has_more": start + len(page_items) < total,
        "price_source": "Steam via OpenSkin (primary) / marketplace fallback",
        "price_currency": "RUB",
        "price_cache_hours": 168,
        "price_refresh_after_hours": 12,
        "price_range_minor": {"min": 200, "max": 10000000},
        "price_pending_count": price_pending_count,
        "demo_only": True,
    })


async def get_cs2_catalog(request):
    kind = request.query.get("kind", "skins")
    items = await load_cs2_catalog(kind)
    try:
        limit = min(max(int(request.query.get("limit", "120")), 1), 200)
    except ValueError:
        limit = 120
    selected = items[-limit:]
    if kind == "skins" and selected:
        names = [x.get("market_hash_name") for x in selected if x.get("market_hash_name")]
        async with db.acquire() as conn:
            rows = await conn.fetch("""
                SELECT market_hash_name, lowest_price, median_price, volume, fetched_at,
                   price_source, image_url
                FROM cs2_steam_prices WHERE market_hash_name = ANY($1::text[])
                    AND price_source <> 'steam' AND currency='RUB'
            """, names) if names else []
        price_map = {r["market_hash_name"]: r for r in rows}
        for item in selected:
            price = price_map.get(item.get("market_hash_name"))
            if price:
                item["steam_lowest_price"] = price["lowest_price"]
                item["steam_median_price"] = price["median_price"]
                item["steam_volume"] = price["volume"]
                item["market_price_source"] = price["price_source"]
                item["market_price_updated_at"] = price["fetched_at"].isoformat()
                if not item.get("image_url") and price["image_url"]:
                    item["image_url"] = price["image_url"]
            item.update(market_quote(item.get("market_hash_name"), price))
            if item["market_price_minor"]:
                item["value_minor"] = item["market_price_minor"]
    return web.json_response({
        "items": selected,
        "source": "ByMykel/CSGO-API",
        "demo_only": True,
    })

async def claim_demo_case(request):
    user = verify_telegram_user(request)
    try:
        case_id = int(request.match_info["case_id"])
    except (ValueError, TypeError):
        raise web.HTTPBadRequest(text="Некорректный ID кейса")

    async with db.acquire() as conn:
        async with conn.transaction():
            case = await conn.fetchrow(
                "SELECT id, title FROM cases WHERE id=$1 AND active=TRUE",
                case_id,
            )
            if not case:
                raise web.HTTPNotFound(text="Кейс не найден")

            # A daily demo claim grants a virtual catalog skin for practicing
            # target selection. It is not a Steam item and has no cash value.
            item = await conn.fetchrow("""
                SELECT name, rarity, image_url, value_minor, market_hash_name,
                       wear, stattrak, souvenir, phase
                FROM case_items
                WHERE case_id=$1 AND is_active=TRUE
                  AND market_hash_name IS NOT NULL
                  AND COALESCE(value_minor, 1000) > 0
                ORDER BY COALESCE(value_minor, 1000), id
                LIMIT 1
            """, case_id)
            if not item:
                raise web.HTTPConflict(text="В этом кейсе пока нет предмета для тестового апгрейда")

            claimed = await conn.fetchval("""
                INSERT INTO demo_case_claims(user_id, claim_date)
                VALUES($1, CURRENT_DATE)
                ON CONFLICT DO NOTHING
                RETURNING user_id
            """, user["id"])
            if not claimed:
                raise web.HTTPConflict(text="Бесплатный тестовый скин уже получен сегодня")

            inventory_id = await conn.fetchval("""
                INSERT INTO user_inventory(
                    user_id, item_type, item_name, rarity, image_url,
                    value_minor, source, market_hash_name, wear,
                    stattrak, souvenir, phase
                )
                VALUES($1, 'skin', $2, $3, $4, $5, 'daily_demo',
                       $6, $7, $8, $9, $10)
                RETURNING id
            """, user["id"], item["name"], item["rarity"] or "Обычный",
                item["image_url"], int(item["value_minor"] or 1000),
                item["market_hash_name"], item["wear"], bool(item["stattrak"]),
                bool(item["souvenir"]), item["phase"])

    return web.json_response({
        "ok": True,
        "inventory_id": inventory_id,
        "item_name": item["name"],
        "message": "Тестовый виртуальный скин добавлен в инвентарь",
        "demo_only": True,
    })

async def get_demo_claim_status(request):
    user = verify_telegram_user(request)
    async with db.acquire() as conn:
        claimed = await conn.fetchval("""
            SELECT EXISTS(
                SELECT 1 FROM demo_case_claims
                WHERE user_id=$1 AND claim_date=CURRENT_DATE
            )
        """, user["id"])
    return web.json_response({"claimed_today": bool(claimed)})


def upgrade_basis_points(source, target):
    """Integer hundredths of a percent, rounded half up as in the Mini App."""
    if not 0 < source < target:
        raise ValueError("Invalid upgrade values")
    return min(7500, max(1, (15000 * source + target) // (2 * target)))


async def suggest_upgrade_target(request):
    """Suggest a virtual target using the same rarity-based values as demo upgrades."""
    user = verify_telegram_user(request)
    try:
        data = await request.json()
        source_id = int(data.get("source_inventory_id"))
        item_type = str(data.get("item_type", "skin"))
        mode = str(data.get("mode", "multiplier"))
        raw_value = float(data.get("value"))
    except (ValueError, TypeError, json.JSONDecodeError):
        raise web.HTTPBadRequest(text="Передайте корректный режим и значение")
    if item_type != "skin":
        raise web.HTTPBadRequest(text="Демо-подбор доступен для скинов")
    if mode not in {"multiplier", "chance"}:
        raise web.HTTPBadRequest(text="Неизвестный режим подбора")
    if mode == "multiplier" and not 1.01 <= raw_value <= 500:
        raise web.HTTPBadRequest(text="Множитель должен быть от 1.01x до 500x")
    if mode == "chance" and not 0.1 <= raw_value < 75:
        raise web.HTTPBadRequest(text="Шанс должен быть от 0.1% до 75%")

    async with db.acquire() as conn:
        source = await conn.fetchrow("""
            SELECT id, item_name, rarity FROM user_inventory
            WHERE id=$1 AND user_id=$2 AND item_type='skin' AND consumed_at IS NULL
        """, source_id, user["id"])
    if not source:
        raise web.HTTPNotFound(text="Исходный скин не найден в инвентаре")

    source_value = cs2_virtual_value(source["rarity"])
    desired = (
        source_value * raw_value if mode == "multiplier"
        else source_value * 75.0 / raw_value
    )
    catalog = await upgrade_catalog()
    # For chance presets compare probabilities rather than distances in price.
    best, candidates = None, []
    for item in catalog:
        value = cs2_virtual_value(item.get("rarity"))
        if value <= source_value:
            continue
        actual = upgrade_basis_points(source_value, value) / 100 if mode == "chance" else value / source_value
        distance = abs(actual - raw_value)
        if best is None or distance < best:
            best, candidates = distance, [item]
        elif distance == best:
            candidates.append(item)
    if not candidates:
        raise web.HTTPConflict(text="Нет скинов выше по баллам. Выбери другой исходный предмет.")
    chosen = dict(secrets.choice(candidates))
    value = cs2_virtual_value(chosen.get("rarity"))
    chosen.update(demo_value_minor=value, value_minor=value,
                  suggested_multiplier=round(value / source_value, 2),
                  suggested_chance_percent=upgrade_basis_points(source_value, value) / 100)
    chosen.update(market_quote(chosen.get("market_hash_name")))
    if not chosen["market_price_minor"]:
        async with db.acquire() as conn:
            quote = await conn.fetchrow("""
                SELECT lowest_price, price_source, fetched_at FROM cs2_steam_prices
                WHERE market_hash_name=$1 AND currency='RUB' AND price_source <> 'steam'
            """, chosen.get("market_hash_name"))
        chosen.update(market_quote(chosen.get("market_hash_name"), quote))
    return web.json_response({
        "item": chosen, "source_value_minor": source_value,
        "desired_target_minor": round(desired), "mode": mode, "value": raw_value,
        "preview_only": True, "demo_only": True,
    })


async def create_upgrade_attempt(request):
    """Server-side virtual upgrade. No cash or Steam items are involved."""
    user = verify_telegram_user(request)
    try:
        data = await request.json()
        source_id = int(data.get("source_inventory_id"))
        item_type = str(data.get("item_type", "skin"))
        target_id = str(data.get("target_id", ""))
    except (ValueError, TypeError, json.JSONDecodeError):
        raise web.HTTPBadRequest(text="Некорректные данные апгрейда")
    if item_type not in {"skin", "case"} or not target_id:
        raise web.HTTPBadRequest(text="Некорректный тип или цель апгрейда")
    catalog = (await upgrade_catalog(local=target_id.startswith("local:"))
               if item_type == "skin" else await load_cs2_catalog("cases"))
    target = next((x for x in catalog if str(x.get("id")) == target_id), None)
    if not target:
        raise web.HTTPNotFound(text="Целевой предмет не найден в каталоге")
    async with db.acquire() as conn:
        async with conn.transaction():
            source = await conn.fetchrow("""
                SELECT id, item_type, item_name, rarity, value_minor
                FROM user_inventory
                WHERE id=$1 AND user_id=$2 AND item_type=$3 AND consumed_at IS NULL
                FOR UPDATE
            """, source_id, user["id"], item_type)
            if not source:
                raise web.HTTPNotFound(text="Предмет уже использован или не найден")
            source_value = cs2_virtual_value(source["rarity"])
            target_value = cs2_virtual_value(target.get("rarity"))
            if source_value <= 0 or target_value <= 0:
                raise web.HTTPConflict(text="Не удалось рассчитать виртуальную стоимость предметов")
            if target_value <= source_value:
                raise web.HTTPBadRequest(text="Выберите цель дороже исходного предмета")
            threshold = upgrade_basis_points(source_value, target_value)
            if data.get("expected_bps") is not None and data["expected_bps"] != threshold:
                raise web.HTTPConflict(text="Шанс изменился. Обнови выбор и подтверди его заново.")
            chance = threshold / 100
            roll = secrets.randbelow(10000)
            success = roll < threshold
            await conn.execute(
                "UPDATE user_inventory SET consumed_at=NOW() WHERE id=$1 AND user_id=$2",
                source_id, user["id"]
            )
            if success:
                await conn.execute("""
                    INSERT INTO user_inventory(
                        user_id, item_type, item_name, rarity, image_url,
                        value_minor, source, market_hash_name, wear,
                        stattrak, souvenir, phase
                    )
                    VALUES($1,$2,$3,$4,$5,$6,'demo_upgrade',$7,$8,$9,$10,$11)
                """, user["id"], item_type, target["name"], target.get("rarity") or "Неизвестно",
                     target.get("image_url"), target_value, target.get("market_hash_name"),
                     target.get("wear"), bool(target.get("stattrak")),
                     bool(target.get("souvenir")), target.get("phase"))
            attempt_id = await conn.fetchval("""
                INSERT INTO upgrade_attempts(
                    user_id, item_type, source_inventory_id, source_name,
                    target_name, target_image_url, source_value_minor,
                    target_value_minor, chance_percent, roll_value, success
                )
                VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)
                RETURNING id
            """, user["id"], item_type, source_id, source["item_name"],
                 target["name"], target.get("image_url"), source_value,
                 target_value, Decimal(threshold) / 100, roll, success)
    return web.json_response({
        "ok": True, "attempt_id": attempt_id, "success": success,
        "chance_percent": chance, "roll_percent": roll / 100.0,
        "source_name": source["item_name"], "target": target,
        "preview_only": False, "demo_only": True,
        "message": "Успех! Виртуальный предмет добавлен в инвентарь." if success
                   else "Неудача. Виртуальный предмет ставки списан.",
    })


async def get_live_drops(request):
    """Public, anonymized feed of real demo case openings and upgrader results."""
    async with db.acquire() as conn:
        rows = await conn.fetch("""
            SELECT event_id, event_type, title, rarity, image_url,
                   value_minor, context, success, created_at
            FROM (
                SELECT
                    'case:' || co.id::text AS event_id,
                    'case'::text AS event_type,
                    co.item_name AS title,
                    co.rarity,
                    ci.image_url,
                    COALESCE(ci.value_minor, 0)::BIGINT AS value_minor,
                    c.title AS context,
                    NULL::BOOLEAN AS success,
                    co.created_at
                FROM (SELECT * FROM case_openings ORDER BY id DESC LIMIT 40) co
                JOIN cases c ON c.id = co.case_id
                LEFT JOIN case_items ci ON ci.id = co.item_id

                UNION ALL

                SELECT
                    'upgrade:' || ua.id::text AS event_id,
                    'upgrade'::text AS event_type,
                    ua.target_name AS title,
                    NULL::TEXT AS rarity,
                    ua.target_image_url AS image_url,
                    ua.target_value_minor AS value_minor,
                    ua.source_name AS context,
                    ua.success,
                    ua.created_at
                FROM (SELECT * FROM upgrade_attempts ORDER BY id DESC LIMIT 40) ua

                UNION ALL

                SELECT
                    'creator_case:' || co.id::text AS event_id,
                    'case'::text AS event_type,
                    co.item_name AS title,
                    co.rarity,
                    ci.image_url,
                    COALESCE(ci.value_minor, 0)::BIGINT AS value_minor,
                    c.title AS context,
                    NULL::BOOLEAN AS success,
                    co.created_at
                FROM (SELECT * FROM creator_case_openings ORDER BY id DESC LIMIT 40) co
                JOIN creator_cases c ON c.id=co.creator_case_id
                LEFT JOIN creator_case_items ci ON ci.id=co.item_id
            ) events
            ORDER BY created_at DESC
            LIMIT 40
        """)
    items = []
    for row in rows:
        items.append({
            "id": row["event_id"],
            "player": "Игрок",
            "type": row["event_type"],
            "title": row["title"],
            "rarity": row["rarity"],
            "image_url": row["image_url"],
            "value_minor": row["value_minor"],
            "context": row["context"],
            "success": row["success"],
            "created_at": row["created_at"].isoformat(),
            "demo_only": True,
        })
    return web.json_response({"items": items, "demo_only": True})

async def get_upgrade_history(request):
    user = verify_telegram_user(request)
    async with db.acquire() as conn:
        rows = await conn.fetch("""
            SELECT id, item_type, source_inventory_id, roll_value, source_name, target_name, source_value_minor,
                   target_value_minor, chance_percent, success, created_at
            FROM upgrade_attempts
            WHERE user_id=$1 ORDER BY id DESC LIMIT 50
        """, user["id"])
    return web.json_response({"items": [{
        "id": row["id"], "item_type": row["item_type"],
        "source_inventory_id": row["source_inventory_id"], "roll_percent": row["roll_value"] / 100,
        "source_name": row["source_name"], "target_name": row["target_name"],
        "source_value_minor": row["source_value_minor"],
        "target_value_minor": row["target_value_minor"],
        "chance_percent": float(row["chance_percent"]),
        "success": row["success"], "created_at": row["created_at"].isoformat(),
    } for row in rows]})


async def create_bulk_orders(request):
    user = verify_telegram_user(request)
    try:
        data = await request.json()
        raw_ids = data.get("product_ids")
        if not isinstance(raw_ids, list) or not raw_ids or len(raw_ids) > 20:
            raise ValueError()
        product_ids = [int(value) for value in raw_ids]
    except (ValueError, TypeError, json.JSONDecodeError):
        raise web.HTTPBadRequest(text="Передайте от 1 до 20 корректных product_ids")

    created = []
    async with db.acquire() as conn:
        async with conn.transaction():
            for product_id in product_ids:
                product = await conn.fetchrow("""
                    SELECT id, title, price_minor, currency, stock_quantity
                    FROM products
                    WHERE id = $1 AND active = TRUE
                    FOR UPDATE
                """, product_id)
                if not product:
                    raise web.HTTPNotFound(text=f"Товар {product_id} не найден или отключён")
                if product["stock_quantity"] == 0:
                    raise web.HTTPConflict(text=f"Товар «{product['title']}» закончился")
                if product["stock_quantity"] > 0:
                    await conn.execute("UPDATE products SET stock_quantity=stock_quantity-1 WHERE id=$1", product_id)
                order_id = await conn.fetchval("""
                    INSERT INTO orders(user_id, username, product_id, product_title, amount_minor, currency)
                    VALUES($1, $2, $3, $4, $5, $6)
                    RETURNING id
                """, user["id"], user.get("username"), product["id"],
                     product["title"], product["price_minor"], product["currency"])
                created.append({
                    "order_id": order_id, "title": product["title"],
                    "amount_minor": product["price_minor"], "currency": product["currency"]
                })
                await conn.execute("""
                    INSERT INTO audit_log(actor_id, action, details)
                    VALUES($1, 'order_created', $2::jsonb)
                """, user["id"], json.dumps({
                    "order_id": order_id, "product_id": product_id, "source": "cart"
                }))

    summary = "\n".join(
        f"#{x['order_id']} — {x['title']} ({format_price(x['amount_minor'], x['currency'])})"
        for x in created
    )
    for admin_id in ADMIN_IDS:
        try:
            await bot.send_message(
                admin_id,
                f"🛒 Новые заказы из корзины ({len(created)})\n"
                f"Покупатель: {user.get('first_name', '')} (@{user.get('username') or 'не указан'})\n"
                f"Telegram ID: {user['id']}\n\n{summary}"
            )
        except Exception:
            logger.exception("Could not notify admin %s", admin_id)

    return web.json_response({"ok": True, "orders": created, "count": len(created)})


async def ensure_customer_profile(conn, user_id: int):
    row = await conn.fetchrow(
        "SELECT user_id, referral_code, referred_by FROM customer_profiles WHERE user_id=$1",
        user_id,
    )
    if row:
        return row
    for _ in range(5):
        code = secrets.token_hex(4).upper()
        await conn.execute("""
            INSERT INTO customer_profiles(user_id, referral_code)
            VALUES($1, $2) ON CONFLICT DO NOTHING
        """, user_id, code)
        row = await conn.fetchrow(
            "SELECT user_id, referral_code, referred_by FROM customer_profiles WHERE user_id=$1",
            user_id,
        )
        if row:
            return row
    raise web.HTTPConflict(text="Не удалось создать профиль. Повторите попытку.")


async def create_steam_auth_url(user_id: int) -> str:
    if not PUBLIC_BASE_URL:
        raise RuntimeError("PUBLIC_BASE_URL не настроен")
    state = secrets.token_urlsafe(32)
    callback_url = f"{PUBLIC_BASE_URL}/api/steam/callback?state={state}"
    params = {
        "openid.ns": "http://specs.openid.net/auth/2.0",
        "openid.mode": "checkid_setup",
        "openid.return_to": callback_url,
        "openid.realm": f"{PUBLIC_BASE_URL}/",
        "openid.identity": "http://specs.openid.net/auth/2.0/identifier_select",
        "openid.claimed_id": "http://specs.openid.net/auth/2.0/identifier_select",
    }
    async with db.acquire() as conn:
        await conn.execute("""
            DELETE FROM steam_auth_states
            WHERE created_at < NOW() - INTERVAL '30 minutes'
               OR consumed_at IS NOT NULL
        """)
        await conn.execute("""
            INSERT INTO steam_auth_states(state,user_id)
            VALUES($1,$2)
        """, state, user_id)
    return "https://steamcommunity.com/openid/login?" + urlencode(params)


async def start_steam_auth(request):
    user = verify_telegram_user(request)
    auth_url = await create_steam_auth_url(user["id"])
    return web.json_response({"ok": True, "auth_url": auth_url})


async def steam_auth_callback(request):
    state = request.query.get("state", "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{32,64}", state):
        raise web.HTTPBadRequest(text="Ссылка авторизации недействительна. Вернитесь в ShirpDrop и попробуйте ещё раз.")

    identity = request.query.get("openid.claimed_id", "")
    steam_match = re.fullmatch(r"https://steamcommunity.com/openid/id/(\d{17})", identity)
    if not steam_match:
        raise web.HTTPUnauthorized(text="Steam не вернул корректный SteamID64.")

    expected_return_to = f"{PUBLIC_BASE_URL}/api/steam/callback?state={state}"
    if request.query.get("openid.return_to") != expected_return_to:
        raise web.HTTPUnauthorized(text="Не совпадает адрес возврата Steam OpenID.")
    if request.query.get("openid.identity") != identity:
        raise web.HTTPUnauthorized(text="Steam identity не совпадает с claimed_id.")
    if request.query.get("openid.op_endpoint") != "https://steamcommunity.com/openid/login":
        raise web.HTTPUnauthorized(text="Неизвестный OpenID endpoint.")

    verification = {
        key: value for key, value in request.query.items()
        if key.startswith("openid.")
    }
    verification["openid.mode"] = "check_authentication"
    timeout = aiohttp.ClientTimeout(total=15)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(
                "https://steamcommunity.com/openid/login",
                data=verification,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            ) as response:
                body = await response.text()
                if response.status != 200 or not re.search(r"(?m)^is_valid:true\s*$", body):
                    raise web.HTTPUnauthorized(text="Steam не подтвердил подлинность авторизации.")
    except web.HTTPException:
        raise
    except Exception:
        logger.exception("Steam OpenID verification failed")
        raise web.HTTPBadGateway(text="Не удалось проверить ответ Steam. Попробуйте позже.")

    steam_id64 = steam_match.group(1)
    async with db.acquire() as conn:
        async with conn.transaction():
            auth = await conn.fetchrow("""
                UPDATE steam_auth_states
                SET consumed_at=NOW()
                WHERE state=$1 AND consumed_at IS NULL
                  AND created_at > NOW() - INTERVAL '10 minutes'
                RETURNING user_id
            """, state)
            if not auth:
                raise web.HTTPUnauthorized(text="Ссылка авторизации истекла или уже использована.")
            try:
                await conn.execute("""
                    INSERT INTO steam_identities(user_id,steam_id64,verified_at)
                    VALUES($1,$2,NOW())
                    ON CONFLICT(user_id) DO UPDATE SET
                        steam_id64=EXCLUDED.steam_id64,
                        verified_at=NOW(),
                        updated_at=NOW()
                """, auth["user_id"], steam_id64)
            except asyncpg.UniqueViolationError:
                raise web.HTTPConflict(text="Этот Steam-аккаунт уже привязан к другому пользователю ShirpDrop.")
            await conn.execute("""
                INSERT INTO audit_log(actor_id,action,details)
                VALUES($1,'steam_account_linked',$2::jsonb)
            """, auth["user_id"], json.dumps({"steam_id64": steam_id64}))
    try:
        notifier = cases_bot or bot
        await notifier.send_message(
            auth["user_id"],
            f"✅ <b>Steam успешно привязан к ShirpDrop!</b>\\n\\nSteamID64: <code>{steam_id64}</code>\\nВернитесь в Mini App и откройте профиль, чтобы увидеть статус подключения.",
            parse_mode="HTML",
        )
    except Exception:
        logger.exception("Could not notify ShirpDrop user about Steam link")
    return web.Response(
        text="""<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Steam подключён — ShirpDrop</title><body style="margin:0;min-height:100vh;display:grid;place-items:center;background:#0d121a;color:#eef4fc;font:16px -apple-system,BlinkMacSystemFont,Segoe UI,sans-serif;padding:24px;box-sizing:border-box"><main style="width:min(100%,420px);text-align:center;padding:28px 22px;border:1px solid #29415b;border-radius:22px;background:linear-gradient(145deg,#17283a,#111923);box-shadow:0 20px 60px #0006"><div style="width:58px;height:58px;margin:0 auto 18px;border-radius:18px;display:grid;place-items:center;background:#174b3a;color:#72e0ad;font-size:30px">✓</div><h2 style="margin:0 0 10px">Steam успешно подключён</h2><p style="color:#aebdce;line-height:1.55;margin:0 0 20px">Аккаунт Steam подтверждён и связан с вашим профилем ShirpDrop. Вернитесь в Telegram и обновите профиль.</p><a href="https://t.me/ShirpDrop_bot" style="display:block;padding:14px;border-radius:12px;background:#285783;color:#fff;text-decoration:none;font-weight:700">Вернуться в ShirpDrop</a><small style="display:block;color:#8091a5;margin-top:16px">SteamID64: STEAM_ID_PLACEHOLDER</small></main></body></html>""".replace("STEAM_ID_PLACEHOLDER", steam_id64),
        content_type="text/html",
    )


async def get_player_stats(request):
    user = verify_telegram_user(request)
    async with db.acquire() as conn:
        stats = await conn.fetchrow("""
            SELECT (SELECT count(*) FROM case_openings WHERE user_id=$1) AS openings,
                   (SELECT count(*) FROM user_inventory WHERE user_id=$1 AND consumed_at IS NULL) AS owned,
                   count(*) AS attempts, count(*) FILTER (WHERE success) AS successes
              FROM upgrade_attempts WHERE user_id=$1
        """, user["id"])
    return web.json_response(dict(stats), headers={"Cache-Control": "no-store"})


async def get_my_profile(request):
    user = verify_telegram_user(request)
    async with db.acquire() as conn:
        async with conn.transaction():
            profile = await ensure_customer_profile(conn, user["id"])
        stats = await conn.fetchrow("""
            SELECT COUNT(*)::INTEGER AS orders_count,
                   COUNT(*) FILTER (WHERE status IN ('paid','delivered'))::INTEGER AS paid_orders_count
            FROM orders WHERE user_id=$1
        """, user["id"])
        points = await conn.fetchval(
            "SELECT COALESCE(SUM(points_delta),0)::INTEGER FROM loyalty_ledger WHERE user_id=$1",
            user["id"],
        )
        steam = await conn.fetchrow("""
            SELECT steam_id64, verified_at FROM steam_identities WHERE user_id=$1
        """, user["id"])
        referrals = await conn.fetchval(
            "SELECT COUNT(*)::INTEGER FROM customer_profiles WHERE referred_by=$1",
            user["id"],
        )
        ledger = await conn.fetch("""
            SELECT points_delta, reason, created_at FROM loyalty_ledger
            WHERE user_id=$1 ORDER BY id DESC LIMIT 30
        """, user["id"])
        case_drops = await conn.fetch("""
            SELECT co.id, co.case_id, co.item_name, co.rarity, co.created_at,
                   c.title AS case_title, ci.image_url, ci.value_minor
            FROM case_openings co
            JOIN cases c ON c.id=co.case_id
            LEFT JOIN case_items ci ON ci.id=co.item_id
            WHERE co.user_id=$1
            ORDER BY co.id DESC LIMIT 50
        """, user["id"])
    return web.json_response({
        "user_id": user["id"], "referral_code": profile["referral_code"],
        "steam": {"connected": bool(steam), "steam_id64": steam["steam_id64"] if steam else None, "verified_at": steam["verified_at"].isoformat() if steam and steam["verified_at"] else None},
        "has_referrer": profile["referred_by"] is not None,
        "points": points, "orders_count": stats["orders_count"],
        "paid_orders_count": stats["paid_orders_count"], "referrals_count": referrals,
        "ledger": [{"points_delta": r["points_delta"], "reason": r["reason"],
                    "created_at": r["created_at"].isoformat()} for r in ledger],
        "case_drops": [{
            "id": r["id"], "item_name": r["item_name"], "rarity": r["rarity"],
            "case_id": r["case_id"], "case_title": r["case_title"], "image_url": r["image_url"],
            "value_minor": r["value_minor"],
            "created_at": r["created_at"].isoformat()
        } for r in case_drops],
        "points_rule": "1 балл за каждые 100 ₽ подтверждённого заказа."
    })


async def apply_referral_code(request):
    user = verify_telegram_user(request)
    try:
        data = await request.json()
        code = str(data.get("code", "")).strip().upper()
    except (ValueError, TypeError, json.JSONDecodeError):
        raise web.HTTPBadRequest(text="Некорректные данные")
    if not code or len(code) > 32:
        raise web.HTTPBadRequest(text="Введите корректный реферальный код")
    async with db.acquire() as conn:
        async with conn.transaction():
            profile = await ensure_customer_profile(conn, user["id"])
            if profile["referred_by"] is not None:
                raise web.HTTPConflict(text="Реферальный код уже применён")
            orders = await conn.fetchval("SELECT COUNT(*) FROM orders WHERE user_id=$1", user["id"])
            if orders:
                raise web.HTTPConflict(text="Код можно применить только до первого заказа")
            referrer = await conn.fetchrow(
                "SELECT user_id FROM customer_profiles WHERE referral_code=$1", code
            )
            if not referrer:
                raise web.HTTPNotFound(text="Реферальный код не найден")
            if referrer["user_id"] == user["id"]:
                raise web.HTTPBadRequest(text="Нельзя применить собственный код")
            await conn.execute("""
                UPDATE customer_profiles SET referred_by=$1, updated_at=NOW()
                WHERE user_id=$2 AND referred_by IS NULL
            """, referrer["user_id"], user["id"])
            await conn.execute("""
                INSERT INTO audit_log(actor_id, action, details)
                VALUES($1, 'referral_code_applied', $2::jsonb)
            """, user["id"], json.dumps({"referrer_id": referrer["user_id"]}))
    return web.json_response({"ok": True, "message": "Код применён. Бонусы начислятся после подтверждённой оплаты."})


async def get_my_orders(request):
    user = verify_telegram_user(request)

    async with db.acquire() as conn:
        async with conn.transaction():
            # Expire only locally overdue, still-unconfirmed Platega orders.
            # A late but authenticated CONFIRMED callback is still accepted below.
            await conn.execute("""
                UPDATE orders o
                SET status='expired', updated_at=NOW()
                WHERE o.user_id=$1
                  AND o.status IN ('new','invoice_sent','pending','pending_payment')
                  AND EXISTS (
                      SELECT 1 FROM payment_transactions pt
                      WHERE pt.external_reference=o.payment_group_id
                        AND pt.provider_code='platega'
                        AND pt.status NOT IN ('confirmed','paid')
                        AND COALESCE(pt.expires_at, pt.created_at + INTERVAL '30 minutes') <= NOW()
                  )
            """, user["id"])
            rows = await conn.fetch(
                """
                SELECT
                    o.id,
                    o.product_title,
                    o.amount_minor,
                    o.currency,
                    o.status,
                    o.created_at,
                    COALESCE(pt.expires_at, o.created_at + INTERVAL '30 minutes') AS expires_at
                FROM orders o
                LEFT JOIN payment_transactions pt
                  ON pt.external_reference=o.payment_group_id
                 AND pt.provider_code='platega'
                WHERE o.user_id = $1
                ORDER BY o.id DESC
                LIMIT 50
                """,
                user["id"],
            )

    items = []

    for row in rows:
        item = dict(row)
        item["created_at"] = row["created_at"].isoformat()
        item["expires_at"] = row["expires_at"].isoformat()
        item["amount"] = int(item["amount_minor"] or 0) / 100
        items.append(item)

    return web.json_response({"items": items})


# ============================================================
# ADMIN API
# ============================================================

async def admin_add_product(request):
    user = require_admin(request)

    try:
        data = await request.json()

        title = str(data.get("title", "")).strip()
        description = str(data.get("description", "")).strip()
        currency = str(data.get("currency", "RUB")).upper()
        price_minor = price_to_minor(data.get("price"))
        category = str(data.get("category", "")).strip()[:60]
        image_url = str(data.get("image_url", "")).strip()
        stock_quantity = int(data.get("stock_quantity", -1))

    except (ValueError, TypeError, json.JSONDecodeError):
        raise web.HTTPBadRequest(text="Проверьте данные товара")

    if not title or len(title) > 120:
        raise web.HTTPBadRequest(text="Название товара обязательно")

    if len(description) > 1500:
        raise web.HTTPBadRequest(text="Слишком длинное описание")

    if currency not in {"RUB", "EUR", "USD"}:
        raise web.HTTPBadRequest(text="Недопустимая валюта")
    if stock_quantity < -1:
        raise web.HTTPBadRequest(text="Количество: -1 для безлимита или число от 0")
    if image_url and not image_url.startswith(("https://", "http://")):
        raise web.HTTPBadRequest(text="Изображение должно быть по HTTP(S)-ссылке")

    async with db.acquire() as conn:
        product_id = await conn.fetchval(
            """
            INSERT INTO products(title, description, price_minor, currency, category, image_url, stock_quantity)
            VALUES($1, $2, $3, $4, $5, $6, $7)
            RETURNING id
            """,
            title, description, price_minor, currency, category, image_url or None, stock_quantity,
        )

    await write_audit(
        user["id"],
        "product_created",
        {"product_id": product_id},
    )

    return web.json_response({
        "ok": True,
        "product_id": product_id,
    })


async def admin_toggle_product(request):
    user = require_admin(request)

    try:
        product_id = int(request.match_info["product_id"])
    except ValueError:
        raise web.HTTPBadRequest(text="Некорректный ID товара")

    async with db.acquire() as conn:
        active = await conn.fetchval(
            """
            UPDATE products
            SET active = NOT active
            WHERE id = $1
            RETURNING active
            """,
            product_id,
        )

    if active is None:
        raise web.HTTPNotFound(text="Товар не найден")

    await write_audit(
        user["id"],
        "product_toggled",
        {"product_id": product_id, "active": active},
    )

    return web.json_response({
        "ok": True,
        "active": active,
    })


async def admin_get_dashboard(request):
    require_admin(request)
    async with db.acquire() as conn:
        totals = await conn.fetchrow("""
            SELECT COUNT(*)::BIGINT AS total_orders,
                   COUNT(*) FILTER (WHERE status IN ('new','invoice_sent'))::BIGINT AS pending_orders,
                   COUNT(*) FILTER (WHERE status IN ('paid','delivered'))::BIGINT AS paid_orders
            FROM orders
        """)
        turnover = await conn.fetch("""
            SELECT currency, COALESCE(SUM(amount_minor), 0)::BIGINT AS amount_minor
            FROM orders
            WHERE status IN ('paid','delivered')
            GROUP BY currency ORDER BY currency
        """)
    return web.json_response({
        "total_orders": totals["total_orders"],
        "pending_orders": totals["pending_orders"],
        "paid_orders": totals["paid_orders"],
        "turnover": [{"currency": r["currency"], "amount_minor": r["amount_minor"]} for r in turnover],
    })


async def admin_get_products(request):
    require_admin(request)
    async with db.acquire() as conn:
        rows = await conn.fetch("""
            SELECT id, title, description, price_minor, currency, active, stock_quantity, category, image_url, created_at
            FROM products ORDER BY id DESC LIMIT 200
        """)
    return web.json_response({"items": [{
        "id": r["id"], "title": r["title"], "description": r["description"],
        "price_minor": r["price_minor"], "currency": r["currency"],
        "active": r["active"], "stock_quantity": r["stock_quantity"],
        "category": r["category"], "image_url": r["image_url"],
        "created_at": r["created_at"].isoformat(),
    } for r in rows]})


async def admin_get_orders(request):
    require_admin(request)

    async with db.acquire() as conn:
        rows = await conn.fetch("""
            SELECT
                id,
                user_id,
                username,
                product_title,
                amount_minor,
                currency,
                status,
                created_at
            FROM orders
            ORDER BY id DESC
            LIMIT 100
        """)

    items = []

    for row in rows:
        item = dict(row)
        item["created_at"] = row["created_at"].isoformat()
        items.append(item)

    return web.json_response({"items": items})


async def admin_set_order_status(request):
    user = require_admin(request)

    try:
        order_id = int(request.match_info["order_id"])
        data = await request.json()
        status = str(data.get("status", ""))
    except (ValueError, TypeError, json.JSONDecodeError):
        raise web.HTTPBadRequest(text="Некорректные данные")

    allowed_statuses = {
        "new",
        "invoice_sent",
        "paid",
        "delivered",
        "cancelled",
        "refunded",
    }

    if status not in allowed_statuses:
        raise web.HTTPBadRequest(text="Недопустимый статус")

    async with db.acquire() as conn:
        async with conn.transaction():
            current = await conn.fetchrow("""
                SELECT user_id, amount_minor, currency, status
                FROM orders WHERE id=$1 FOR UPDATE
            """, order_id)
            if not current:
                raise web.HTTPNotFound(text="Заказ не найден")
            row = await conn.fetchrow("""
                UPDATE orders SET status=$1, updated_at=NOW()
                WHERE id=$2 RETURNING user_id
            """, status, order_id)

            # Баллы начисляются только при первом ручном переводе заказа в paid.
            if status == "paid" and current["status"] != "paid":
                await ensure_customer_profile(conn, current["user_id"])
                if current["currency"] == "RUB":
                    points = int(current["amount_minor"]) // 10000
                    if points > 0:
                        await conn.execute("""
                            INSERT INTO loyalty_ledger(user_id, order_id, points_delta, reason)
                            VALUES($1, $2, $3, 'purchase_reward')
                            ON CONFLICT DO NOTHING
                        """, current["user_id"], order_id, points)
                referred_by = await conn.fetchval(
                    "SELECT referred_by FROM customer_profiles WHERE user_id=$1",
                    current["user_id"],
                )
                if referred_by:
                    paid_count = await conn.fetchval("""
                        SELECT COUNT(*) FROM orders
                        WHERE user_id=$1 AND status IN ('paid','delivered')
                    """, current["user_id"])
                    if paid_count == 1:
                        await conn.execute("""
                            INSERT INTO loyalty_ledger(user_id, order_id, points_delta, reason)
                            VALUES($1, $2, 50, 'referral_reward')
                            ON CONFLICT DO NOTHING
                        """, current["user_id"], order_id)
                        await conn.execute("""
                            INSERT INTO loyalty_ledger(user_id, order_id, points_delta, reason)
                            VALUES($1, $2, 100, 'referral_reward')
                            ON CONFLICT DO NOTHING
                        """, referred_by, order_id)

    await write_audit(
        user["id"],
        "order_status_changed",
        {"order_id": order_id, "status": status},
    )

    try:
        await bot.send_message(
            row["user_id"],
            f"Обновлён статус вашего заказа #{order_id}: {status}",
        )
    except Exception:
        logger.exception("Could not notify customer")

    return web.json_response({"ok": True})





# ============================================================
# FULL ADMIN EDITOR: PRODUCTS, CASES, CASE CONTENTS AND USERS
# ============================================================

def admin_json_body(request):
    try:
        return request._cached_json if request.has_body else {}
    except Exception:
        return {}

async def admin_update_product(request):
    user = require_admin(request)
    try:
        product_id = int(request.match_info["product_id"])
        data = await request.json()
        title = str(data.get("title", "")).strip()
        description = str(data.get("description", "")).strip()
        currency = str(data.get("currency", "RUB")).upper()
        price_minor = price_to_minor(data.get("price"))
        active = data.get("active", True) is True or str(data.get("active", True)).lower() == "true"
        category = str(data.get("category", "")).strip()[:60]
        image_url = str(data.get("image_url", "")).strip()
        stock_quantity = int(data.get("stock_quantity", -1))
    except (ValueError, TypeError, json.JSONDecodeError):
        raise web.HTTPBadRequest(text="Проверьте название, цену и валюту")
    if not title or len(title) > 120 or len(description) > 1500:
        raise web.HTTPBadRequest(text="Название обязательно; описание до 1500 символов")
    if currency not in {"RUB", "EUR", "USD"}:
        raise web.HTTPBadRequest(text="Недопустимая валюта")
    if stock_quantity < -1:
        raise web.HTTPBadRequest(text="Количество: -1 для безлимита или число от 0")
    if image_url and not image_url.startswith(("https://", "http://")):
        raise web.HTTPBadRequest(text="Изображение должно быть по HTTP(S)-ссылке")
    async with db.acquire() as conn:
        row = await conn.fetchrow("""
            UPDATE products SET title=$1, description=$2, price_minor=$3,
                currency=$4, active=$5, category=$6, image_url=$7, stock_quantity=$8
            WHERE id=$9 RETURNING id
        """, title, description, price_minor, currency, active, category, image_url or None, stock_quantity, product_id)
    if not row:
        raise web.HTTPNotFound(text="Товар не найден")
    await write_audit(user["id"], "product_updated", {"product_id": product_id})
    return web.json_response({"ok": True})

async def admin_get_cases(request):
    require_admin(request)
    async with db.acquire() as conn:
        rows = await conn.fetch("""
            SELECT c.id,c.title,c.description,c.price_minor,c.reference_price_minor,c.currency,c.active,
                   c.image_url,c.created_at,
                   COUNT(ci.id) FILTER (WHERE ci.is_active)::INTEGER AS active_items,
                   COUNT(ci.id)::INTEGER AS total_items
            FROM cases c LEFT JOIN case_items ci ON ci.case_id=c.id
            GROUP BY c.id ORDER BY c.id DESC
        """)
    return web.json_response({"items":[{
        "id":r["id"],"title":r["title"],"description":r["description"],
        "price_minor":r["price_minor"],"reference_price_minor":r["reference_price_minor"],"currency":r["currency"],
        "active":r["active"],"image_url":r["image_url"],
        "active_items":r["active_items"],"total_items":r["total_items"],
        "created_at":r["created_at"].isoformat()
    } for r in rows]})

async def admin_save_case(request):
    user = require_admin(request)
    try:
        data = await request.json()
        case_id = int(request.match_info["case_id"]) if request.match_info.get("case_id") else None
        title = str(data.get("title","")).strip()[:120]
        description = str(data.get("description","")).strip()[:1500]
        currency = str(data.get("currency","RUB")).upper()
        raw_price = Decimal(str(data.get("price","0")).replace(",","."))
        price_minor = int(raw_price * 100)
        raw_reference_price = Decimal(str(data.get("reference_price","0")).replace(",","."))
        reference_price_minor = int(raw_reference_price * 100)
        image_url = str(data.get("image_url","")).strip()[:1000] or None
        active = bool(data.get("active", True))
    except (ValueError, TypeError, InvalidOperation, OverflowError, json.JSONDecodeError):
        raise web.HTTPBadRequest(text="Проверьте данные кейса")
    if not title or currency not in {"RUB","EUR","USD"} or not 0 <= price_minor <= 10**12 or not 0 <= reference_price_minor <= 10**12:
        raise web.HTTPBadRequest(text="Название обязательно, цена не может быть отрицательной")
    if image_url and not image_url.startswith(("https://","http://")):
        raise web.HTTPBadRequest(text="Ссылка на изображение должна начинаться с http:// или https://")
    async with db.acquire() as conn:
        if case_id:
            row = await conn.fetchrow("""
                UPDATE cases SET title=$1,description=$2,price_minor=$3,
                    reference_price_minor=$4,currency=$5,image_url=$6,active=$7 WHERE id=$8 RETURNING id
            """,title,description,price_minor,reference_price_minor,currency,image_url,active,case_id)
            if not row: raise web.HTTPNotFound(text="Кейс не найден")
            saved_id=case_id
        else:
            saved_id = await conn.fetchval("""
                INSERT INTO cases(title,description,price_minor,reference_price_minor,currency,image_url,active)
                VALUES($1,$2,$3,$4,$5,$6,$7) RETURNING id
            """,title,description,price_minor,reference_price_minor,currency,image_url,active)
    invalidate_cases()
    await write_audit(user["id"],"case_saved",{"case_id":saved_id})
    return web.json_response({"ok":True,"case_id":saved_id})

async def admin_toggle_case(request):
    user=require_admin(request)
    try: case_id=int(request.match_info["case_id"])
    except ValueError: raise web.HTTPBadRequest(text="Некорректный ID кейса")
    async with db.acquire() as conn:
        active=await conn.fetchval("UPDATE cases SET active=NOT active WHERE id=$1 RETURNING active",case_id)
    if active is None: raise web.HTTPNotFound(text="Кейс не найден")
    invalidate_cases()
    await write_audit(user["id"],"case_toggled",{"case_id":case_id,"active":active})
    return web.json_response({"ok":True,"active":active})

async def admin_get_case_items(request):
    require_admin(request)
    try: case_id=int(request.match_info["case_id"])
    except ValueError: raise web.HTTPBadRequest(text="Некорректный ID кейса")
    async with db.acquire() as conn:
        rows=await conn.fetch("""
            SELECT id,case_id,name,rarity,weight,image_url,value_minor,
                   market_hash_name,wear,stattrak,souvenir,phase,is_active
            FROM case_items WHERE case_id=$1 ORDER BY id
        """,case_id)
    return web.json_response({"items":[dict(r) for r in rows]})

async def admin_save_case_item(request):
    user=require_admin(request)
    try:
        data=await request.json()
        case_id=int(request.match_info["case_id"])
        item_id=int(request.match_info["item_id"]) if request.match_info.get("item_id") else None
        name=str(data.get("name","")).strip()[:180]
        rarity=str(data.get("rarity","Обычный")).strip()[:80]
        weight=int(data.get("weight",1))
        value_minor=int(Decimal(str(data.get("price","0")).replace(",", "."))*100)
        image_url=str(data.get("image_url","")).strip()[:1000] or None
        market_hash_name=str(data.get("market_hash_name","")).strip()[:220] or None
        wear=str(data.get("wear","")).strip()[:80] or None
        phase=str(data.get("phase","")).strip()[:80] or None
        stattrak=bool(data.get("stattrak",False))
        souvenir=bool(data.get("souvenir",False))
        active=bool(data.get("active",True))
    except (ValueError,TypeError,InvalidOperation,json.JSONDecodeError):
        raise web.HTTPBadRequest(text="Проверьте поля предмета")
    if not name or weight < 1 or weight > 1000000000 or value_minor < 0:
        raise web.HTTPBadRequest(text="Название обязательно; вес должен быть положительным")
    if image_url and not image_url.startswith(("https://","http://")):
        raise web.HTTPBadRequest(text="Ссылка на изображение должна начинаться с http:// или https://")
    async with db.acquire() as conn:
        exists=await conn.fetchval("SELECT id FROM cases WHERE id=$1",case_id)
        if not exists: raise web.HTTPNotFound(text="Кейс не найден")
        if item_id:
            row=await conn.fetchrow("""
                UPDATE case_items SET name=$1,rarity=$2,weight=$3,image_url=$4,
                    value_minor=$5,market_hash_name=$6,wear=$7,stattrak=$8,
                    souvenir=$9,phase=$10,is_active=$11
                WHERE id=$12 AND case_id=$13 RETURNING id
            """,name,rarity,weight,image_url,value_minor,market_hash_name,wear,
                stattrak,souvenir,phase,active,item_id,case_id)
            if not row: raise web.HTTPNotFound(text="Предмет кейса не найден")
            saved_id=item_id
        else:
            saved_id=await conn.fetchval("""
                INSERT INTO case_items(case_id,name,rarity,weight,image_url,value_minor,
                    market_hash_name,wear,stattrak,souvenir,phase,is_active)
                VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12) RETURNING id
            """,case_id,name,rarity,weight,image_url,value_minor,market_hash_name,
                wear,stattrak,souvenir,phase,active)
    invalidate_cases()
    await write_audit(user["id"],"case_item_saved",{"case_id":case_id,"item_id":saved_id})
    return web.json_response({"ok":True,"item_id":saved_id})

async def admin_toggle_case_item(request):
    user=require_admin(request)
    try:
        case_id=int(request.match_info["case_id"]); item_id=int(request.match_info["item_id"])
    except ValueError: raise web.HTTPBadRequest(text="Некорректный ID")
    async with db.acquire() as conn:
        active=await conn.fetchval("""
            UPDATE case_items SET is_active=NOT is_active
            WHERE id=$1 AND case_id=$2 RETURNING is_active
        """,item_id,case_id)
    if active is None: raise web.HTTPNotFound(text="Предмет не найден")
    invalidate_cases()
    await write_audit(user["id"],"case_item_toggled",{"case_id":case_id,"item_id":item_id,"active":active})
    return web.json_response({"ok":True,"active":active})

async def admin_get_wallet_users(request):
    require_admin(request)
    q = str(request.query.get("q", "")).strip()[:100]
    async with db.acquire() as conn:
        rows = await conn.fetch("""
            WITH known_users AS (
                SELECT user_id FROM wallet_accounts
                UNION SELECT user_id FROM orders
                UNION SELECT user_id FROM user_inventory
                UNION SELECT user_id FROM customer_profiles
            )
            SELECT u.user_id, COALESCE(w.balance_minor, 0)::BIGINT AS balance_minor,
                   COALESCE(w.updated_at, NOW()) AS updated_at,
                   (SELECT COUNT(*) FROM orders o WHERE o.user_id=u.user_id) AS orders_count
            FROM known_users u
            LEFT JOIN wallet_accounts w ON w.user_id=u.user_id
            WHERE ($1='' OR u.user_id::text ILIKE '%'||$1||'%')
            ORDER BY COALESCE(w.updated_at, NOW()) DESC
            LIMIT 100
        """, q)
    return web.json_response({"items":[{
        "user_id":r["user_id"],"balance_minor":r["balance_minor"],
        "orders_count":r["orders_count"],"updated_at":r["updated_at"].isoformat()
    } for r in rows]})


async def admin_adjust_wallet(request):
    admin=require_admin(request)
    try:
        user_id=int(request.match_info["user_id"])
        data=await request.json()
        delta=int(Decimal(str(data.get("amount","0")).replace(",", "."))*100)
        reason=str(data.get("reason","Ручная корректировка администратором")).strip()[:250]
    except (ValueError,TypeError,InvalidOperation,json.JSONDecodeError):
        raise web.HTTPBadRequest(text="Укажите пользователя и сумму")
    if delta == 0 or abs(delta) > 100000000:
        raise web.HTTPBadRequest(text="Сумма должна быть ненулевой и не превышать 1 000 000 ₽")
    async with db.acquire() as conn:
        known_user = await conn.fetchval("""
            SELECT EXISTS(SELECT 1 FROM orders WHERE user_id=$1)
                OR EXISTS(SELECT 1 FROM user_inventory WHERE user_id=$1)
                OR EXISTS(SELECT 1 FROM customer_profiles WHERE user_id=$1)
                OR EXISTS(SELECT 1 FROM wallet_accounts WHERE user_id=$1)
        """, user_id)
        if not known_user:
            raise web.HTTPNotFound(text="Пользователь не найден")
        async with conn.transaction():
            await conn.execute("""
                INSERT INTO wallet_accounts(user_id,balance_minor)
                VALUES($1,0) ON CONFLICT(user_id) DO NOTHING
            """,user_id)
            row=await conn.fetchrow("""
                UPDATE wallet_accounts SET balance_minor=balance_minor+$1,updated_at=NOW()
                WHERE user_id=$2 AND balance_minor+$1>=0
                RETURNING balance_minor
            """,delta,user_id)
            if not row: raise web.HTTPBadRequest(text="Недостаточно средств для списания")
            await conn.execute("""
                INSERT INTO admin_wallet_adjustments(user_id,admin_id,delta_minor,
                    balance_after_minor,reason) VALUES($1,$2,$3,$4,$5)
            """,user_id,admin["id"],delta,row["balance_minor"],reason)
            await conn.execute("""
                INSERT INTO audit_log(actor_id,action,details)
                VALUES($1,'wallet_manually_adjusted',$2::jsonb)
            """,admin["id"],json.dumps({"user_id":user_id,"delta_minor":delta,"balance_after_minor":row["balance_minor"],"reason":reason}))
    return web.json_response({"ok":True,"balance_minor":row["balance_minor"]})




# ============================================================
# FINANCIAL MOVEMENT REPORTS
# ============================================================

async def admin_finance_rows(request):
    require_admin(request)
    mode = request.headers.get("X-Store-Mode", "digital").strip().lower()
    if mode not in {"digital", "cases"}:
        raise web.HTTPBadRequest(text="Неизвестный магазин")
    date_from = request.query.get("from", "").strip()
    date_to = request.query.get("to", "").strip()
    user_q = request.query.get("user", "").strip()[:40]
    kind = request.query.get("type", "").strip()[:40]
    try:
        from_dt = datetime.fromisoformat(date_from).replace(tzinfo=timezone.utc) if date_from else None
        to_dt = datetime.fromisoformat(date_to).replace(tzinfo=timezone.utc) + timedelta(days=1) if date_to else None
        user_id = int(user_q) if user_q else None
    except ValueError:
        raise web.HTTPBadRequest(text="Некорректный фильтр даты или Telegram ID")

    if mode == "digital":
        sql = """
            SELECT 'order'::text AS event_type, o.id::text AS ref,
                   o.user_id, COALESCE(o.username,'') AS username,
                   CASE WHEN o.status IN ('paid','delivered') THEN 'Покупка подтверждена'
                        WHEN o.status='refunded' THEN 'Возврат по заказу'
                        WHEN o.status='cancelled' THEN 'Заказ отменён'
                        ELSE 'Заказ создан — ожидает оплаты' END AS title,
                   CASE WHEN o.status IN ('paid','delivered') THEN o.amount_minor
                        WHEN o.status='refunded' THEN -o.amount_minor ELSE 0 END::bigint AS amount_minor,
                   o.currency, o.status AS status,
                   CASE WHEN o.status IN ('paid','delivered') THEN 'in'
                        WHEN o.status='refunded' THEN 'out' ELSE 'info' END AS direction,
                   o.updated_at AS created_at,
                   'Заказ #' || o.id || ': ' || o.product_title AS details,
                   FALSE AS demo
            FROM orders o
            WHERE ($1::timestamptz IS NULL OR o.updated_at >= $1)
              AND ($2::timestamptz IS NULL OR o.updated_at < $2)
              AND ($3::bigint IS NULL OR o.user_id=$3)
              AND ($4::text='' OR 'order'=$4)

            UNION ALL

            SELECT 'topup'::text, wt.id::text, wt.user_id, ''::text,
                   CASE WHEN wt.status='credited' THEN 'Пополнение кошелька подтверждено'
                        WHEN wt.status='pending' THEN 'Пополнение ожидает оплаты'
                        ELSE 'Пополнение: ' || wt.status END,
                   CASE WHEN wt.status='credited' THEN wt.amount_minor ELSE 0 END::bigint,
                   wt.currency, wt.status,
                   CASE WHEN wt.status='credited' THEN 'in' ELSE 'info' END,
                   COALESCE(wt.credited_at, wt.updated_at, wt.created_at),
                   'Пополнение #' || wt.id || ' · TeleBotly · платёж ' || COALESCE(wt.provider_payment_id,'не создан'),
                   NOT wt.livemode
            FROM wallet_topups wt
            WHERE ($1::timestamptz IS NULL OR COALESCE(wt.credited_at, wt.updated_at, wt.created_at) >= $1)
              AND ($2::timestamptz IS NULL OR COALESCE(wt.credited_at, wt.updated_at, wt.created_at) < $2)
              AND ($3::bigint IS NULL OR wt.user_id=$3)
              AND ($4::text='' OR 'topup'=$4)

            UNION ALL

            SELECT 'payment'::text, pt.id::text, pt.user_id, ''::text,
                   'Платёжная транзакция · ' || pt.provider_code,
                   0::bigint, pt.currency, pt.status, 'info', pt.updated_at,
                   'Транзакция #' || pt.id || ' · заказ #' || pt.order_id || ' · ' || pt.external_reference,
                   TRUE
            FROM payment_transactions pt
            WHERE ($1::timestamptz IS NULL OR pt.updated_at >= $1)
              AND ($2::timestamptz IS NULL OR pt.updated_at < $2)
              AND ($3::bigint IS NULL OR pt.user_id=$3)
              AND ($4::text='' OR 'payment'=$4)
            ORDER BY created_at DESC LIMIT 10000
        """
    else:
        sql = """
            SELECT 'skin_sale'::text AS event_type, wl.id::text AS ref,
                   wl.user_id, ''::text AS username,
                   'Продажа скина — виртуальное зачисление' AS title,
                   wl.amount_minor::bigint AS amount_minor, wl.currency,
                   'completed'::text AS status, 'in'::text AS direction,
                   wl.created_at, 'Инвентарь #' || wl.inventory_id AS details,
                   TRUE AS demo
            FROM wallet_ledger wl
            WHERE ($1::timestamptz IS NULL OR wl.created_at >= $1)
              AND ($2::timestamptz IS NULL OR wl.created_at < $2)
              AND ($3::bigint IS NULL OR wl.user_id=$3)
              AND ($4::text='' OR 'skin_sale'=$4)
            UNION ALL
            SELECT 'adjustment', aw.id::text, aw.user_id, '',
                   CASE WHEN aw.delta_minor>=0 THEN 'Ручное пополнение администратором'
                        ELSE 'Ручное списание администратором' END,
                   aw.delta_minor, 'RUB',
                   'completed', CASE WHEN aw.delta_minor>=0 THEN 'in' ELSE 'out' END,
                   aw.created_at,
                   'Администратор #' || aw.admin_id || ' · ' || aw.reason,
                   TRUE
            FROM admin_wallet_adjustments aw
            WHERE ($1::timestamptz IS NULL OR aw.created_at >= $1)
              AND ($2::timestamptz IS NULL OR aw.created_at < $2)
              AND ($3::bigint IS NULL OR aw.user_id=$3)
              AND ($4::text='' OR 'adjustment'=$4)
            ORDER BY created_at DESC LIMIT 10000
        """
    async with db.acquire() as conn:
        rows = await conn.fetch(sql, from_dt, to_dt, user_id, kind)
    items = []
    for row in rows:
        item = dict(row)
        item["created_at"] = row["created_at"].isoformat()
        item["amount"] = str((Decimal(item.get("amount_minor") or 0) / Decimal(100)).quantize(Decimal("0.01")))
        items.append(item)
    return items


async def admin_get_finance(request):
    items = await admin_finance_rows(request)
    totals = {"sales_turnover": {}, "real_topups": {}, "refunds": {}, "demo_topups": {}}
    for item in items:
        currency = item["currency"]
        bucket = None
        if item["event_type"] == "order" and item["status"] in {"paid", "delivered"}:
            bucket = "sales_turnover"
        elif item["event_type"] == "order" and item["status"] == "refunded":
            bucket = "refunds"
        elif item["event_type"] == "topup" and item["status"] == "credited":
            bucket = "demo_topups" if item["demo"] else "real_topups"
        if bucket:
            totals[bucket][currency] = totals[bucket].get(currency, 0) + abs(item["amount_minor"])
    incoming = {}
    outgoing = {}
    for item in items:
        currency = item["currency"]
        if item["direction"] == "in":
            incoming[currency] = incoming.get(currency, 0) + item["amount_minor"]
        elif item["direction"] == "out":
            outgoing[currency] = outgoing.get(currency, 0) + abs(item["amount_minor"])
    return web.json_response({
        "items": items,
        "count": len(items),
        "incoming": incoming,
        "outgoing": outgoing,
        **totals,
        "purchase_count": sum(1 for x in items if x["event_type"] == "order" and x["status"] in {"paid", "delivered"}),
        "pending_topups": sum(1 for x in items if x["event_type"] == "topup" and x["status"] == "pending"),
        "store": request.headers.get("X-Store-Mode", "digital"),
        "note": "Пополнения — это средства на балансе покупателя, а не выручка магазина. DEMO и виртуальные операции не являются реальными денежными платежами. Комиссии провайдера не учитываются, пока провайдер не передаёт их в API."
    })


async def admin_export_finance(request):
    items = await admin_finance_rows(request)
    fmt = request.query.get("format", "xlsx").lower()
    columns = [
        ("Дата и время", "created_at"), ("Тип", "title"),
        ("Telegram ID", "user_id"), ("Username", "username"),
        ("Сумма", "amount"), ("Валюта", "currency"),
        ("Направление", "direction"), ("Статус", "status"),
        ("Источник / комментарий", "details"),
        ("DEMO / виртуально", "demo"), ("ID записи", "ref")
    ]
    if fmt in {"csv", "txt"}:
        import csv
        import io
        output = io.StringIO(newline="")
        writer = csv.writer(output, delimiter=";" if fmt == "csv" else "\t")
        writer.writerow([x[0] for x in columns])
        for item in items:
            writer.writerow([item.get(key, "") for _, key in columns])
        body = output.getvalue().encode("utf-8-sig")
        content_type = "text/csv; charset=utf-8" if fmt == "csv" else "text/plain; charset=utf-8"
        filename = "finance_report.csv" if fmt == "csv" else "finance_report.txt"
    elif fmt == "xlsx":
        try:
            from openpyxl import Workbook
            from openpyxl.styles import Font, PatternFill
            from openpyxl.utils import get_column_letter
        except ImportError:
            raise web.HTTPServiceUnavailable(text="Экспорт XLSX временно недоступен")
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "Движение средств"
        sheet.append([x[0] for x in columns])
        for cell in sheet[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="262626")
        for item in items:
            sheet.append([item.get(key, "") for _, key in columns])
        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = sheet.dimensions
        for col in sheet.columns:
            width = min(48, max(12, max(len(str(cell.value or "")) for cell in col) + 2))
            sheet.column_dimensions[get_column_letter(col[0].column)].width = width
        import io
        output = io.BytesIO()
        workbook.save(output)
        body = output.getvalue()
        content_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        filename = "finance_report.xlsx"
    else:
        raise web.HTTPBadRequest(text="Формат должен быть xlsx, csv или txt")
    return web.Response(
        body=body, content_type=content_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'}
    )


# ============================================================
# DEMO PAYMENT PROVIDER MANAGEMENT
# ============================================================

async def admin_get_payment_providers(request):
    require_admin(request)
    async with db.acquire() as conn:
        rows = await conn.fetch("""
            SELECT code, title, mode, enabled, public_config, updated_at
            FROM payment_providers ORDER BY code
        """)
        transactions = await conn.fetchval(
            "SELECT COUNT(*) FROM payment_transactions"
        )
    return web.json_response({
        "items": [{
            "code": row["code"], "title": row["title"],
            "mode": row["mode"], "enabled": row["enabled"],
            "public_config": (json.loads(row["public_config"]) if isinstance(row["public_config"], str) else (row["public_config"] or {})),
            "updated_at": row["updated_at"].isoformat()
        } for row in rows],
        "transaction_count": transactions,
        "real_payments_enabled": False
    })


async def admin_configure_payment_provider(request):
    user = require_admin(request)
    code = request.match_info["provider_code"]
    if code not in {"demo", "antilopay"}:
        raise web.HTTPNotFound(text="Провайдер не найден")
    try:
        data = await request.json()
        enabled = bool(data.get("enabled", False))
        merchant_id = str(data.get("merchant_id", "")).strip()[:100]
        api_url = str(data.get("api_url", "")).strip()[:300]
    except (TypeError, json.JSONDecodeError):
        raise web.HTTPBadRequest(text="Некорректные данные")
    # No secret keys are accepted or persisted in this demo configuration.
    if code == "antilopay":
        if api_url and not api_url.startswith("https://"):
            raise web.HTTPBadRequest(text="API URL должен начинаться с https://")
        async with db.acquire() as conn:
            await conn.execute("""
                UPDATE payment_providers
                SET enabled = FALSE, mode = 'unconfigured',
                    public_config = jsonb_build_object(
                        'description', 'Демо-профиль. Реальное подключение ещё не выполнено.',
                        'merchant_id', $1,
                        'api_url', $2,
                        'credentials_saved', FALSE
                    ),
                    updated_at = NOW()
                WHERE code = 'antilopay'
            """, merchant_id, api_url)
        await write_audit(user["id"], "payment_provider_demo_profile_saved", {
            "provider": code, "merchant_id_present": bool(merchant_id),
            "api_url_present": bool(api_url), "secrets_saved": False
        })
        return web.json_response({
            "ok": True, "provider": code, "enabled": False,
            "mode": "unconfigured",
            "message": "Демо-профиль сохранён. API-ключ не запрашивался; реальная оплата не подключена."
        })
    async with db.acquire() as conn:
        await conn.execute("""
            UPDATE payment_providers
            SET enabled = $1, mode = CASE WHEN $1 THEN 'demo' ELSE 'unconfigured' END,
                updated_at = NOW()
            WHERE code = 'demo'
        """, enabled)
    await write_audit(user["id"], "payment_provider_configured", {
        "provider": code, "enabled": enabled, "mode": "demo"
    })
    return web.json_response({"ok": True, "provider": code,
                              "enabled": enabled, "mode": "demo"})


async def create_demo_payment(request):
    user = verify_telegram_user(request)
    try:
        data = await request.json()
        order_id = int(data.get("order_id"))
    except (ValueError, TypeError, json.JSONDecodeError):
        raise web.HTTPBadRequest(text="Некорректный ID заказа")
    async with db.acquire() as conn:
        async with conn.transaction():
            provider = await conn.fetchrow("""
                SELECT code FROM payment_providers
                WHERE code = 'demo' AND enabled = TRUE AND mode = 'demo'
            """)
            if not provider:
                raise web.HTTPServiceUnavailable(text="Демо-платежи временно отключены")
            order = await conn.fetchrow("""
                SELECT id, user_id, amount_minor, currency, status
                FROM orders WHERE id = $1 FOR UPDATE
            """, order_id)
            if not order or order["user_id"] != user["id"]:
                raise web.HTTPNotFound(text="Заказ не найден")
            if order["status"] in {"paid", "delivered", "refunded", "cancelled"}:
                raise web.HTTPConflict(text="Для этого заказа нельзя создать платёж")
            reference = "QRDEMO-" + secrets.token_hex(8).upper()
            tx_id = await conn.fetchval("""
                INSERT INTO payment_transactions(
                    order_id, user_id, provider_code, amount_minor, currency,
                    status, external_reference
                ) VALUES($1, $2, 'demo', $3, $4, 'demo_pending', $5)
                RETURNING id
            """, order_id, user["id"], order["amount_minor"], order["currency"], reference)
            await conn.execute("""
                INSERT INTO audit_log(actor_id, action, details)
                VALUES($1, 'demo_payment_created', $2::jsonb)
            """, user["id"], json.dumps({"transaction_id": tx_id, "order_id": order_id}))
    return web.json_response({
        "ok": True, "transaction_id": tx_id, "order_id": order_id,
        "status": "demo_pending", "reference": reference,
        "amount_minor": order["amount_minor"], "currency": order["currency"],
        "demo_only": True,
        "message": "Тестовая операция. Деньги не списываются, заказ не считается оплаченным."
    })





async def create_wallet_checkout(request):
    """Atomically debit the customer's NEXORA cash balance and create paid orders."""
    user = verify_telegram_user(request)
    try:
        data = await request.json()
        raw_ids = data.get("product_ids")
        if not isinstance(raw_ids, list) or not raw_ids or len(raw_ids) > 20:
            raise ValueError()
        product_ids = [int(value) for value in raw_ids]
    except (ValueError, TypeError, json.JSONDecodeError):
        raise web.HTTPBadRequest(text="Передайте от 1 до 20 корректных product_ids")

    payment_group = "wallet-" + secrets.token_hex(16)
    created_orders = []
    total_minor = 0
    async with db.acquire() as conn:
        async with conn.transaction():
            await conn.execute("""
                INSERT INTO cash_wallet_accounts(user_id) VALUES($1)
                ON CONFLICT(user_id) DO NOTHING
            """, user["id"])
            account = await conn.fetchrow("""
                SELECT balance_minor FROM cash_wallet_accounts
                WHERE user_id=$1 FOR UPDATE
            """, user["id"])

            quantities = {}
            for product_id in product_ids:
                quantities[product_id] = quantities.get(product_id, 0) + 1

            locked_products = []
            for product_id, quantity in quantities.items():
                product = await conn.fetchrow("""
                    SELECT id, title, price_minor, currency, stock_quantity
                    FROM products
                    WHERE id=$1 AND active=TRUE
                    FOR UPDATE
                """, product_id)
                if not product:
                    raise web.HTTPNotFound(text=f"Товар {product_id} не найден или отключён")
                if product["currency"] != "RUB":
                    raise web.HTTPBadRequest(text="Покупка с внутреннего баланса доступна только для товаров в RUB")
                if int(product["price_minor"]) <= 0:
                    raise web.HTTPBadRequest(text=f"У товара «{product['title']}» некорректная цена")
                if int(product["stock_quantity"]) >= 0 and int(product["stock_quantity"]) < quantity:
                    raise web.HTTPConflict(text=f"Недостаточно товара «{product['title']}» на складе")
                locked_products.append((product, quantity))
                total_minor += int(product["price_minor"]) * quantity

            if total_minor <= 0:
                raise web.HTTPBadRequest(text="Сумма заказа должна быть больше нуля")
            balance_minor = int(account["balance_minor"])
            if balance_minor < total_minor:
                missing_minor = total_minor - balance_minor
                raise web.HTTPPaymentRequired(
                    text=(
                        f"Недостаточно средств. Не хватает {format_price(missing_minor, 'RUB')}. "
                        "Пополните баланс в Telegram командой /topup."
                    )
                )

            updated_balance = await conn.fetchval("""
                UPDATE cash_wallet_accounts
                SET balance_minor=balance_minor-$2, updated_at=NOW()
                WHERE user_id=$1 AND balance_minor >= $2
                RETURNING balance_minor
            """, user["id"], total_minor)
            if updated_balance is None:
                raise web.HTTPPaymentRequired(text="Недостаточно средств на внутреннем балансе")

            await conn.execute("""
                INSERT INTO cash_wallet_ledger(user_id, operation_id, amount_minor, currency, reason)
                VALUES($1, $2, $3, 'RUB', 'purchase')
            """, user["id"], "purchase:" + payment_group, -total_minor)

            for product, quantity in locked_products:
                if int(product["stock_quantity"]) > 0:
                    await conn.execute(
                        "UPDATE products SET stock_quantity=stock_quantity-$2 WHERE id=$1",
                        product["id"], quantity,
                    )
                for _ in range(quantity):
                    order_id = await conn.fetchval("""
                        INSERT INTO orders(
                            user_id, username, product_id, product_title,
                            amount_minor, currency, status, payment_group_id
                        )
                        VALUES($1,$2,$3,$4,$5,'RUB','paid',$6)
                        RETURNING id
                    """, user["id"], user.get("username"), product["id"],
                         product["title"], product["price_minor"], payment_group)
                    created_orders.append({
                        "order_id": int(order_id),
                        "title": product["title"],
                        "amount_minor": int(product["price_minor"]),
                    })

            await ensure_customer_profile(conn, int(user["id"]))
            reward_points = total_minor // 10000
            if reward_points > 0 and created_orders:
                await conn.execute("""
                    INSERT INTO loyalty_ledger(user_id, order_id, points_delta, reason)
                    VALUES($1,$2,$3,'purchase_reward')
                    ON CONFLICT DO NOTHING
                """, user["id"], created_orders[0]["order_id"], reward_points)

            await conn.execute("""
                INSERT INTO audit_log(actor_id, action, details)
                VALUES($1,'wallet_checkout_paid',$2::jsonb)
            """, user["id"], json.dumps({
                "payment_group": payment_group,
                "order_ids": [item["order_id"] for item in created_orders],
                "amount_minor": total_minor,
                "balance_after_minor": int(updated_balance),
            }))

    try:
        order_list = ", ".join(f"№{item['order_id']}" for item in created_orders)
        await bot.send_message(
            user["id"],
            f"✅ <b>Заказ NEXORA оплачен с внутреннего баланса.</b>\n"
            f"Списано: <b>{format_price(total_minor, 'RUB')}</b>.\n"
            f"Заказы: {html.escape(order_list)}.\n"
            f"Остаток баланса: <b>{format_price(int(updated_balance), 'RUB')}</b>.",
            parse_mode="HTML",
        )
    except Exception:
        logger.exception("Could not send wallet checkout confirmation to customer %s", user["id"])

    for admin_id in ADMIN_IDS:
        try:
            await bot.send_message(
                admin_id,
                f"🛒 NEXORA: оплачен заказ с внутреннего баланса.\n"
                f"Покупатель: {user['id']}\n"
                f"Сумма: {format_price(total_minor, 'RUB')}\n"
                f"Заказы: {', '.join(str(item['order_id']) for item in created_orders)}",
            )
        except Exception:
            logger.exception("Could not notify admin about wallet checkout")

    return web.json_response({
        "ok": True,
        "status": "paid",
        "orders": created_orders,
        "amount_minor": total_minor,
        "balance_minor": int(updated_balance),
        "currency": "RUB",
        "payment_method": "internal_wallet",
    })


async def create_platega_checkout(request):
    """Create one Platega SBP payment for all items in the customer's cart."""
    user = verify_telegram_user(request)
    if not PLATEGA_MERCHANT_ID or not PLATEGA_SECRET:
        raise web.HTTPServiceUnavailable(
            text="Оплата временно недоступна: администратор не настроил Platega API."
        )
    try:
        data = await request.json()
        raw_ids = data.get("product_ids")
        if not isinstance(raw_ids, list) or not raw_ids or len(raw_ids) > 20:
            raise ValueError()
        product_ids = [int(value) for value in raw_ids]
    except (ValueError, TypeError, json.JSONDecodeError):
        raise web.HTTPBadRequest(text="Передайте от 1 до 20 корректных product_ids")

    payment_group = secrets.token_hex(16)
    created_orders = []
    total_minor = 0
    currency = "RUB"

    async with db.acquire() as conn:
        async with conn.transaction():
            for product_id in product_ids:
                product = await conn.fetchrow("""
                    SELECT id, title, price_minor, currency, stock_quantity
                    FROM products
                    WHERE id=$1 AND active=TRUE
                    FOR UPDATE
                """, product_id)
                if not product:
                    raise web.HTTPNotFound(text=f"Товар {product_id} не найден или отключён")
                if product["currency"] != "RUB":
                    raise web.HTTPBadRequest(text="Platega checkout сейчас принимает только RUB")
                if product["stock_quantity"] == 0:
                    raise web.HTTPConflict(text=f"Товар «{product['title']}» закончился")
                if product["stock_quantity"] > 0:
                    await conn.execute(
                        "UPDATE products SET stock_quantity=stock_quantity-1 WHERE id=$1",
                        product_id,
                    )
                order_id = await conn.fetchval("""
                    INSERT INTO orders(
                        user_id, username, product_id, product_title,
                        amount_minor, currency, status, payment_group_id
                    )
                    VALUES($1,$2,$3,$4,$5,$6,'invoice_sent',$7)
                    RETURNING id
                """, user["id"], user.get("username"), product["id"],
                     product["title"], product["price_minor"], product["currency"],
                     payment_group)
                created_orders.append({
                    "order_id": order_id,
                    "title": product["title"],
                    "amount_minor": int(product["price_minor"]),
                })
                total_minor += int(product["price_minor"])

            if total_minor <= 0:
                raise web.HTTPBadRequest(text="Сумма заказа должна быть больше нуля")

            await conn.execute("""
                INSERT INTO payment_providers(code, title, mode, enabled, public_config)
                VALUES('platega', 'Platega', 'live', TRUE, '{"method":"SBP"}'::jsonb)
                ON CONFLICT(code) DO UPDATE SET
                    mode='live', enabled=TRUE, updated_at=NOW()
            """)
            first_order_id = created_orders[0]["order_id"]
            await conn.execute("""
                INSERT INTO payment_transactions(
                    order_id, user_id, provider_code, amount_minor, currency,
                    status, external_reference, expires_at
                )
                VALUES($1,$2,'platega',$3,'RUB','creating',$4,NOW()+INTERVAL '30 minutes')
            """, first_order_id, user["id"], total_minor, payment_group)
            await conn.execute("""
                INSERT INTO audit_log(actor_id, action, details)
                VALUES($1,'platega_checkout_created',$2::jsonb)
            """, user["id"], json.dumps({
                "payment_group": payment_group,
                "order_ids": [x["order_id"] for x in created_orders],
                "amount_minor": total_minor,
            }))

    base_url = PUBLIC_BASE_URL or f"{request.scheme}://{request.host}"
    payload = {
        "paymentMethod": 2,
        "paymentDetails": {
            "amount": float(Decimal(total_minor) / Decimal(100)),
            "currency": "RUB",
        },
        "description": f"NEXORA — заказ {payment_group[:10]}",
        "return": f"{base_url}/?payment=success",
        "failedUrl": f"{base_url}/?payment=failed",
        "payload": payment_group,
        "orderId": payment_group,
        "metadata": {
            "userId": str(user["id"]),
            "userName": str(user.get("username") or ""),
            "user_email": f"{user['id']}@telegram.org",
        },
    }
    headers = {
        "X-MerchantId": PLATEGA_MERCHANT_ID,
        "X-Secret": PLATEGA_SECRET,
        "Content-Type": "application/json",
    }

    try:
        timeout = aiohttp.ClientTimeout(total=25)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(
                f"{PLATEGA_API_BASE}/transaction/process",
                json=payload,
                headers=headers,
            ) as response:
                response_text = await response.text()
                try:
                    result = json.loads(response_text) if response_text else {}
                except json.JSONDecodeError:
                    result = {}
                if response.status not in (200, 201):
                    logger.error(
                        "Platega create payment failed: http=%s body=%s",
                        response.status, json.dumps(result, ensure_ascii=False)[:1000],
                    )
                    raise RuntimeError("Platega API отклонил создание платежа")
    except Exception as exc:
        async with db.acquire() as conn:
            async with conn.transaction():
                await conn.execute("""
                    UPDATE payment_transactions
                    SET status='creation_failed', updated_at=NOW()
                    WHERE external_reference=$1 AND provider_code='platega'
                """, payment_group)
                await conn.execute("""
                    UPDATE orders SET status='cancelled', updated_at=NOW()
                    WHERE payment_group_id=$1 AND status='invoice_sent'
                """, payment_group)
                # Release reserved stock only for products that were limited.
                for item in created_orders:
                    await conn.execute("""
                        UPDATE products SET stock_quantity=stock_quantity+1
                        WHERE id=(SELECT product_id FROM orders WHERE id=$1)
                          AND stock_quantity >= 0
                    """, item["order_id"])
        logger.exception("Platega checkout creation failed")
        raise web.HTTPBadGateway(text="Не удалось создать платёж. Попробуйте ещё раз.")

    payment_url = result.get("redirect") or result.get("url")
    provider_tx_id = result.get("transactionId") or result.get("id")
    if not payment_url or not provider_tx_id:
        logger.error("Unexpected Platega create response: %s", json.dumps(result, ensure_ascii=False)[:1000])
        raise web.HTTPBadGateway(text="Platega вернула неполный ответ при создании платежа.")

    async with db.acquire() as conn:
        await conn.execute("""
            UPDATE payment_transactions
            SET status='pending', provider_transaction_id=$1, payment_url=$2, updated_at=NOW()
            WHERE external_reference=$3 AND provider_code='platega'
        """, str(provider_tx_id), str(payment_url), payment_group)

    # Send the real checkout URL to the customer's Telegram chat as a
    # clickable inline button. A cart may contain several separate order IDs.
    order_numbers = ", ".join(f"№{item['order_id']}" for item in created_orders)
    payment_button_label = (
        f"Оплатить заказ №{created_orders[0]['order_id']}"
        if len(created_orders) == 1
        else f"Оплатить заказы ({len(created_orders)})"
    )
    payment_keyboard = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=payment_button_label, url=payment_url)
    ]])
    try:
        await bot.send_message(
            user["id"],
            f"🧾 <b>Заказ NEXORA создан.</b> К оплате: <b>{format_price(total_minor, 'RUB')}</b>.\n"
            f"Количество позиций: {len(created_orders)}.\n"
            f"Время на оплату: <b>30 минут</b>.\n"
            f'Ссылка на оплату: <a href="{html.escape(str(payment_url), quote=True)}">Оплатить заказ {order_numbers}</a>.\n'
            "После оплаты заказ обновится автоматически.",
            reply_markup=payment_keyboard,
            parse_mode="HTML",
        )
    except Exception:
        logger.exception("Could not send NEXORA payment link to customer %s", user["id"])

    for admin_id in ADMIN_IDS:
        try:
            await bot.send_message(
                admin_id,
                "🛒 Создан новый заказ NEXORA\n"
                f"Сумма: {format_price(total_minor, 'RUB')}\n"
                f"Покупатель Telegram ID: {user['id']}\n"
                f"Username: @{user.get('username') or 'не указан'}\n"
                f"Заказы: {order_numbers}\n"
                "Статус: ожидает оплаты · срок 30 минут",
            )
        except Exception:
            logger.exception("Could not notify admin %s about new NEXORA order", admin_id)

    return web.json_response({
        "ok": True,
        "payment_url": payment_url,
        "payment_group": payment_group,
        "amount_minor": total_minor,
        "currency": "RUB",
        "orders": created_orders,
        "status": "pending",
    })


async def platega_webhook(request):
    """Authenticated, amount-checked and idempotent Platega payment callback."""
    merchant_header = request.headers.get("X-MerchantId", "")
    secret_header = request.headers.get("X-Secret", "")
    if (
        not PLATEGA_MERCHANT_ID or not PLATEGA_SECRET
        or not hmac.compare_digest(merchant_header, PLATEGA_MERCHANT_ID)
        or not hmac.compare_digest(secret_header, PLATEGA_SECRET)
    ):
        raise web.HTTPUnauthorized(text="Invalid Platega callback credentials")

    try:
        data = await request.json()
    except (json.JSONDecodeError, TypeError):
        raise web.HTTPBadRequest(text="Invalid callback JSON")

    provider_tx_id = str(data.get("id") or "").strip()
    payment_group = str(data.get("payload") or "").strip()
    status = str(data.get("status") or "").upper()
    if not provider_tx_id or not payment_group:
        raise web.HTTPBadRequest(text="Missing transaction id or payload")

    if status != "CONFIRMED":
        async with db.acquire() as conn:
            await conn.execute("""
                UPDATE payment_transactions
                SET status=$1, updated_at=NOW()
                WHERE provider_code='platega'
                  AND external_reference=$2
                  AND status NOT IN ('confirmed','paid')
            """, status.lower(), payment_group)
        return web.json_response({"ok": True, "ignored": True})

    try:
        callback_amount_minor = int(
            (Decimal(str(data.get("amount"))) * Decimal(100)).quantize(Decimal("1"))
        )
    except (InvalidOperation, TypeError, ValueError):
        raise web.HTTPBadRequest(text="Invalid payment amount")
    callback_currency = str(data.get("currency") or "").upper()
    if callback_currency != "RUB":
        raise web.HTTPBadRequest(text="Unexpected payment currency")

    user_id = None
    order_ids = []
    amount_minor = None
    newly_confirmed = False
    async with db.acquire() as conn:
        async with conn.transaction():
            payment = await conn.fetchrow("""
                SELECT id, order_id, user_id, amount_minor, currency,
                       status, provider_transaction_id
                FROM payment_transactions
                WHERE provider_code='platega' AND external_reference=$1
                FOR UPDATE
            """, payment_group)
            if not payment:
                raise web.HTTPNotFound(text="Payment reference not found")
            if payment["provider_transaction_id"] and not hmac.compare_digest(
                str(payment["provider_transaction_id"]), provider_tx_id
            ):
                raise web.HTTPConflict(text="Provider transaction does not match")
            if int(payment["amount_minor"]) != callback_amount_minor:
                raise web.HTTPConflict(text="Payment amount mismatch")
            if payment["currency"] != callback_currency:
                raise web.HTTPConflict(text="Payment currency mismatch")

            if payment["status"] not in ("confirmed", "paid"):
                await conn.execute("""
                    UPDATE payment_transactions
                    SET status='confirmed', provider_transaction_id=$1, updated_at=NOW()
                    WHERE id=$2
                """, provider_tx_id, payment["id"])
                updated = await conn.fetch("""
                    UPDATE orders SET status='paid', updated_at=NOW()
                    WHERE payment_group_id=$1
                      AND user_id=$2
                      AND status IN ('new','invoice_sent','pending','pending_payment','expired')
                    RETURNING id, amount_minor, currency
                """, payment_group, payment["user_id"])
                order_ids = [int(row["id"]) for row in updated]
                user_id = int(payment["user_id"])
                amount_minor = int(payment["amount_minor"])
                newly_confirmed = True
                await ensure_customer_profile(conn, user_id)
                points = amount_minor // 10000
                if points > 0:
                    # One reward entry per payment group; the first order is the anchor.
                    await conn.execute("""
                        INSERT INTO loyalty_ledger(user_id, order_id, points_delta, reason)
                        VALUES($1,$2,$3,'purchase_reward')
                        ON CONFLICT DO NOTHING
                    """, user_id, payment["order_id"], points)
                await conn.execute("""
                    INSERT INTO audit_log(actor_id, action, details)
                    VALUES($1,'platega_payment_confirmed',$2::jsonb)
                """, user_id, json.dumps({
                    "payment_group": payment_group,
                    "provider_transaction_id": provider_tx_id,
                    "amount_minor": amount_minor,
                    "order_ids": order_ids,
                }))
            else:
                user_id = int(payment["user_id"])
                amount_minor = int(payment["amount_minor"])

    if newly_confirmed:
        try:
            await bot.send_message(
                user_id,
                f"✅ <b>Оплата NEXORA прошла успешно!</b>\n"
                f"Сумма: <b>{format_price(amount_minor, 'RUB')}</b>\n"
                f"Заказы: {', '.join('#'+str(x) for x in order_ids)}",
                parse_mode="HTML",
            )
        except Exception:
            logger.exception("Could not send Platega success notification to customer %s", user_id)
        for admin_id in ADMIN_IDS:
            try:
                await bot.send_message(
                    admin_id,
                    f"💳 Platega: подтверждена оплата NEXORA\n"
                    f"Сумма: {format_price(amount_minor, 'RUB')}\n"
                    f"Покупатель Telegram ID: {user_id}\n"
                    f"Заказы: {', '.join('#'+str(x) for x in order_ids)}\n"
                    f"Платёж Platega: {provider_tx_id}",
                )
            except Exception:
                logger.exception("Could not notify admin %s about Platega payment", admin_id)

    return web.json_response({"ok": True, "confirmed": True, "duplicate": not newly_confirmed})


async def get_my_demo_payments(request):
    user = verify_telegram_user(request)
    async with db.acquire() as conn:
        rows = await conn.fetch("""
            SELECT id, order_id, amount_minor, currency, status,
                   external_reference, created_at
            FROM payment_transactions
            WHERE user_id = $1 ORDER BY id DESC LIMIT 50
        """, user["id"])
    return web.json_response({"items": [{
        "id": r["id"], "order_id": r["order_id"],
        "amount_minor": r["amount_minor"], "currency": r["currency"],
        "status": r["status"], "reference": r["external_reference"],
        "created_at": r["created_at"].isoformat()
    } for r in rows], "demo_only": True})


async def admin_simulate_demo_payment(request):
    user = require_admin(request)
    try:
        tx_id = int(request.match_info["transaction_id"])
        data = await request.json()
        outcome = str(data.get("outcome", "success"))
    except (ValueError, TypeError, json.JSONDecodeError):
        raise web.HTTPBadRequest(text="Некорректные данные")
    if outcome not in {"success", "failed", "cancelled"}:
        raise web.HTTPBadRequest(text="Недопустимый результат")
    status = "demo_" + outcome
    async with db.acquire() as conn:
        row = await conn.fetchrow("""
            UPDATE payment_transactions
            SET status = $1, updated_at = NOW()
            WHERE id = $2 AND provider_code = 'demo' AND status = 'demo_pending'
            RETURNING order_id
        """, status, tx_id)
    if not row:
        raise web.HTTPNotFound(text="Ожидающая демо-транзакция не найдена")
    await write_audit(user["id"], "demo_payment_simulated", {
        "transaction_id": tx_id, "outcome": outcome,
        "note": "Order status intentionally unchanged"
    })
    return web.json_response({
        "ok": True, "status": status, "order_status_changed": False,
        "message": "Демо-результат сохранён. Статус заказа не изменён."
    })


async def admin_get_payment_transactions(request):
    require_admin(request)
    async with db.acquire() as conn:
        rows = await conn.fetch("""
            SELECT id, order_id, user_id, provider_code, amount_minor,
                   currency, status, external_reference, created_at
            FROM payment_transactions ORDER BY id DESC LIMIT 100
        """)
    return web.json_response({"items": [{
        "id": r["id"], "order_id": r["order_id"], "user_id": r["user_id"],
        "provider": r["provider_code"], "amount_minor": r["amount_minor"],
        "currency": r["currency"], "status": r["status"],
        "reference": r["external_reference"],
        "created_at": r["created_at"].isoformat()
    } for r in rows]})


# ============================================================
# TELEGRAM COMMANDS
# ============================================================

@dp.message(Command("start"))
async def cmd_start(message: types.Message):
    # Wallet top-ups work directly in Telegram and do not require the Mini App.
    # The shop button is shown only when the public Mini App URL is configured.
    # Give the administrator a private Telegram chat menu button for the admin panel.
    # The global menu button remains the public store for all customers.
    if is_admin(message.from_user.id) and PUBLIC_BASE_URL:
        await bot.set_chat_menu_button(
            chat_id=message.chat.id,
            menu_button=MenuButtonWebApp(
                text="Админ-панель",
                web_app=WebAppInfo(url=f"{PUBLIC_BASE_URL}/admin"),
            ),
        )

    # Public legal information and support for NEXORA customers.
    buttons = []
    if PUBLIC_BASE_URL:
        buttons.append([
            InlineKeyboardButton(
                text="🛍 Открыть магазин",
                web_app=WebAppInfo(url=f"{PUBLIC_BASE_URL}/"),
            )
        ])
    buttons.extend([[
        InlineKeyboardButton(text="💰 Мой баланс", callback_data="wallet_balance"),
        InlineKeyboardButton(text="➕ Пополнить 500 ₽", callback_data="wallet_topup:500"),
    ], [
        InlineKeyboardButton(
            text="📄 Политика конфиденциальности",
            url="https://telegra.ph/POLITIKA-KONFIDENCIALNOSTI-08-12-99",
        )
    ], [
        InlineKeyboardButton(
            text="📑 Публичная оферта",
            url="https://telegra.ph/PUBLICHNAYA-OFERTA-08-12-15",
        )
    ], [
        InlineKeyboardButton(
            text="💬 Поддержка",
            url="https://t.me/FrezzyBrezzy1",
        )
    ]])
    if is_admin(message.from_user.id) and PUBLIC_BASE_URL:
        buttons.append([
            InlineKeyboardButton(
                text="⚙️ Админ-панель",
                web_app=WebAppInfo(url=f"{PUBLIC_BASE_URL}/admin"),
            )
        ])
    keyboard = InlineKeyboardMarkup(inline_keyboard=buttons)

    await message.answer(
        "Добро пожаловать в NEXORA!\n\n"
        "Здесь вы можете посмотреть каталог цифровых товаров, оформить заказ и пополнить внутренний баланс.\n"
        "Пополнение доступно прямо в Telegram — Mini App для этого не нужен.",
        reply_markup=keyboard,
    )


@cases_dp.message(Command("start"))
async def cmd_cases_start(message: types.Message):
    if not cases_bot or not CASES_APP_URL:
        await message.answer("QR CASES ещё не настроен. Администратор подключит отдельного бота.")
        return

    if is_admin(message.from_user.id):
        await message.bot.set_chat_menu_button(
            chat_id=message.chat.id,
            menu_button=MenuButtonWebApp(
                text="Админ-панель CS2",
                web_app=WebAppInfo(url=f"{PUBLIC_BASE_URL}/admin?store=cases"),
            ),
        )

    buttons = [[
        InlineKeyboardButton(
            text="🎁 Открыть CS2-кейсы",
            web_app=WebAppInfo(url=CASES_APP_URL),
        )
    ]]
    if is_admin(message.from_user.id):
        buttons.append([
            InlineKeyboardButton(
                text="⚙️ Управление кейсами",
                web_app=WebAppInfo(url=f"{PUBLIC_BASE_URL}/admin?store=cases"),
            )
        ])

    await message.answer(
        "Добро пожаловать в ShirpDrop!\n\n"
        "Открывай кейсы бесплатно, собирай скины и пробуй апгрейды. "
        "Цены справочные. Предметы виртуальные, без вывода в Steam.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
    )


@cases_dp.message(Command("help"))
async def cmd_cases_help(message: types.Message):
    await message.answer(
        "ShirpDrop — бесплатные демо-кейсы CS2.\n"
        "/start — открыть кейсы\n"
        "/help — помощь"
    )


@dp.message(Command("help"))
async def cmd_help(message: types.Message):
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="💬 Написать в поддержку", url="https://t.me/FrezzyBrezzy1")],
        [InlineKeyboardButton(text="📄 Политика конфиденциальности", url="https://telegra.ph/POLITIKA-KONFIDENCIALNOSTI-08-12-99")],
        [InlineKeyboardButton(text="📑 Публичная оферта", url="https://telegra.ph/PUBLICHNAYA-OFERTA-08-12-15")],
    ])
    await message.answer(
        "NEXORA — магазин цифровых товаров.\\n\\n"
        "/start — открыть магазин\\n"
        "/balance — проверить внутренний баланс\\n"
        "/topup 500 — пополнить баланс (от 500 до 100 000 ₽)\\n"
        "/help — помощь\\n\\n"
        "Поддержка: @FrezzyBrezzy1",
        reply_markup=keyboard,
    )


@dp.message(Command("addproduct"))
async def cmd_add_product(message: types.Message):
    if not is_admin(message.from_user.id):
        return

    raw = message.text.partition(" ")[2]
    parts = [part.strip() for part in raw.split("|")]

    if len(parts) != 4:
        await message.answer(
            "Формат команды:\n"
            "/addproduct Название | Описание | Цена | RUB\n\n"
            "Пример:\n"
            "/addproduct Дизайн баннера | PNG-файл | 990 | RUB"
        )
        return

    title, description, raw_price, currency = parts

    try:
        price_minor = price_to_minor(raw_price)
    except ValueError:
        await message.answer("Укажите корректную цену.")
        return

    currency = currency.upper()

    if not title or currency not in {"RUB", "EUR", "USD"}:
        await message.answer("Проверьте название и валюту.")
        return

    async with db.acquire() as conn:
        product_id = await conn.fetchval(
            """
            INSERT INTO products(title, description, price_minor, currency)
            VALUES($1, $2, $3, $4)
            RETURNING id
            """,
            title,
            description,
            price_minor,
            currency,
        )

    await write_audit(
        message.from_user.id,
        "product_created",
        {"product_id": product_id},
    )

    await message.answer(f"✅ Товар добавлен. ID: {product_id}")


@dp.message(Command("orders"))
async def cmd_orders(message: types.Message):
    if not is_admin(message.from_user.id):
        return

    async with db.acquire() as conn:
        rows = await conn.fetch("""
            SELECT id, user_id, product_title, amount_minor, currency, status
            FROM orders
            ORDER BY id DESC
            LIMIT 30
        """)

    if not rows:
        await message.answer("Заказов пока нет.")
        return

    result = []

    for row in rows:
        result.append(
            f"#{row['id']} · {row['product_title']} · "
            f"{format_price(row['amount_minor'], row['currency'])} · "
            f"{row['status']} · user {row['user_id']}"
        )

    await message.answer("\n".join(result))


@dp.message(Command("setstatus"))
async def cmd_set_status(message: types.Message):
    if not is_admin(message.from_user.id):
        return

    parts = message.text.split(maxsplit=2)

    if len(parts) != 3:
        await message.answer(
            "Формат:\n"
            "/setstatus ID paid\n\n"
            "Статусы: invoice_sent, paid, delivered, cancelled, refunded"
        )
        return

    try:
        order_id = int(parts[1])
    except ValueError:
        await message.answer("ID заказа должен быть числом.")
        return

    status = parts[2].strip()

    allowed = {
        "invoice_sent",
        "paid",
        "delivered",
        "cancelled",
        "refunded",
    }

    if status not in allowed:
        await message.answer("Недопустимый статус.")
        return

    async with db.acquire() as conn:
        row = await conn.fetchrow(
            """
            UPDATE orders
            SET status = $1, updated_at = NOW()
            WHERE id = $2
            RETURNING user_id
            """,
            status,
            order_id,
        )

    if not row:
        await message.answer("Заказ не найден.")
        return

    await write_audit(
        message.from_user.id,
        "order_status_changed",
        {"order_id": order_id, "status": status},
    )

    try:
        await bot.send_message(
            row["user_id"],
            f"Статус вашего заказа #{order_id}: {status}",
        )
    except Exception:
        logger.exception("Could not notify customer")

    await message.answer(f"✅ Статус заказа #{order_id} изменён: {status}")


# ============================================================
# CASER-INSPIRED CREATOR CASES, FAVORITES AND WEEKLY REWARDS
# Demo-only: no real payments, cashout or Steam item transfers.
# ============================================================

async def get_creator_cases(request):
    user = verify_telegram_user(request)
    mine_only = request.query.get("mine") == "1"
    favorites_only = request.query.get("favorites") == "1"
    async with db.acquire() as conn:
        rows = await conn.fetch("""
            SELECT c.id, c.user_id, c.title, c.description, c.image_url,
                   c.created_at,
                   COUNT(ci.id)::INTEGER AS items_count,
                   COALESCE(SUM(ci.value_minor * ci.chance_bp)::BIGINT / 10000, 0)::BIGINT AS estimated_value_minor,
                   EXISTS(SELECT 1 FROM creator_case_favorites f
                          WHERE f.creator_case_id=c.id AND f.user_id=$1) AS is_favorite
            FROM creator_cases c
            LEFT JOIN creator_case_items ci ON ci.creator_case_id=c.id
            WHERE c.active=TRUE
              AND ($2::BOOLEAN=FALSE OR c.user_id=$1)
              AND ($3::BOOLEAN=FALSE OR EXISTS(
                  SELECT 1 FROM creator_case_favorites f
                  WHERE f.creator_case_id=c.id AND f.user_id=$1
              ))
            GROUP BY c.id
            ORDER BY c.created_at DESC
            LIMIT 100
        """, user["id"], mine_only, favorites_only)
        items = []
        for row in rows:
            contents = await conn.fetch("""
                SELECT item_name, rarity, chance_bp, image_url, value_minor,
                       wear, stattrak, souvenir, phase
                FROM creator_case_items
                WHERE creator_case_id=$1
                ORDER BY chance_bp DESC, id
            """, row["id"])
            items.append({
                "id": row["id"], "title": row["title"],
                "description": row["description"], "image_url": row["image_url"],
                "creator": "Вы" if row["user_id"] == user["id"] else "Игрок",
                "is_mine": row["user_id"] == user["id"],
                "is_favorite": row["is_favorite"],
                "items_count": row["items_count"],
                "estimated_value_minor": row["estimated_value_minor"],
                "created_at": row["created_at"].isoformat(),
                "items": [{
                    "name": x["item_name"], "rarity": x["rarity"],
                    "chance_percent": round(x["chance_bp"] / 100, 2),
                    "image_url": x["image_url"], "value_minor": x["value_minor"],
                    "wear": x["wear"], "stattrak": x["stattrak"],
                    "souvenir": x["souvenir"], "phase": x["phase"]
                } for x in contents]
            })
    return web.json_response({"items": items, "demo_only": True})


async def create_creator_case(request):
    user = verify_telegram_user(request)
    try:
        data = await request.json()
        title = str(data.get("title", "")).strip()[:48]
        description = str(data.get("description", "")).strip()[:240]
        raw_items = data.get("items")
        if not title or not isinstance(raw_items, list) or not 2 <= len(raw_items) <= 30:
            raise ValueError()
        items = []
        seen = set()
        total_bp = 0
        for raw in raw_items:
            market_name = str(raw.get("market_hash_name", "")).strip()
            chance_bp = int(raw.get("chance_bp", 0))
            if not market_name or market_name in seen or not 1 <= chance_bp <= 10000:
                raise ValueError()
            seen.add(market_name)
            total_bp += chance_bp
            items.append((market_name, chance_bp))
        if total_bp != 10000:
            raise ValueError()
    except (ValueError, TypeError, json.JSONDecodeError, AttributeError):
        raise web.HTTPBadRequest(text="Укажите название, от 2 до 30 разных скинов и вероятности в сумме ровно 100%.")
    catalog = await load_cs2_catalog("skins")
    by_market = {x.get("market_hash_name"): x for x in catalog}
    if any(name not in by_market for name, _ in items):
        raise web.HTTPBadRequest(text="Один из скинов отсутствует в каталоге CS2. Обновите список и попробуйте снова.")
    async with db.acquire() as conn:
        async with conn.transaction():
            case_id = await conn.fetchval("""
                INSERT INTO creator_cases(user_id, title, description, image_url)
                VALUES($1,$2,$3,$4) RETURNING id
            """, user["id"], title, description,
                 by_market[items[0][0]].get("image_url"))
            names = [name for name, _ in items]
            prices = await conn.fetch("""
                SELECT market_hash_name, lowest_price, fetched_at
                FROM cs2_steam_prices
                WHERE market_hash_name=ANY($1::text[]) AND price_source <> 'steam'
            """, names)
            price_map = {
                x["market_hash_name"]: steam_price_to_minor(x["lowest_price"])
                for x in prices
                if (datetime.now(timezone.utc)-x["fetched_at"]).total_seconds() <= CS2_PRICE_USABLE_TTL_SECONDS
            }
            records = []
            for market_name, chance_bp in items:
                skin = by_market[market_name]
                records.append((
                    case_id, market_name, skin["name"], skin.get("rarity") or "Обычный",
                    chance_bp, skin.get("image_url"), price_map.get(market_name) or 0,
                    skin.get("wear"), bool(skin.get("stattrak")),
                    bool(skin.get("souvenir")), skin.get("phase")
                ))
            await conn.executemany("""
                INSERT INTO creator_case_items(
                    creator_case_id, market_hash_name, item_name, rarity, chance_bp,
                    image_url, value_minor, wear, stattrak, souvenir, phase
                ) VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)
            """, records)
            await conn.execute("""
                INSERT INTO audit_log(actor_id, action, details)
                VALUES($1,'creator_case_created',$2::jsonb)
            """, user["id"], json.dumps({"creator_case_id": case_id, "items": len(items)}))
    return web.json_response({
        "ok": True, "id": case_id,
        "message": "Авторский кейс создан в демо-режиме. Открытия не списывают деньги."
    })


async def toggle_creator_case_favorite(request):
    user = verify_telegram_user(request)
    case_id = int(request.match_info["case_id"])
    async with db.acquire() as conn:
        exists = await conn.fetchval(
            "SELECT EXISTS(SELECT 1 FROM creator_cases WHERE id=$1 AND active=TRUE)",
            case_id
        )
        if not exists:
            raise web.HTTPNotFound(text="Авторский кейс не найден")
        removed = await conn.fetchval("""
            DELETE FROM creator_case_favorites
            WHERE user_id=$1 AND creator_case_id=$2
            RETURNING TRUE
        """, user["id"], case_id)
        if not removed:
            await conn.execute("""
                INSERT INTO creator_case_favorites(user_id, creator_case_id)
                VALUES($1,$2) ON CONFLICT DO NOTHING
            """, user["id"], case_id)
    return web.json_response({"ok": True, "is_favorite": not bool(removed)})


async def open_creator_case(request):
    user = verify_telegram_user(request)
    case_id = int(request.match_info["case_id"])
    try:
        data = await request.json()
        count = int(data.get("count", 1))
        if not 1 <= count <= 5:
            raise ValueError()
    except (ValueError, TypeError, json.JSONDecodeError):
        raise web.HTTPBadRequest(text="Можно открыть от 1 до 5 кейсов за раз.")
    results = []
    async with db.acquire() as conn:
        async with conn.transaction():
            case = await conn.fetchrow("""
                SELECT id, title FROM creator_cases
                WHERE id=$1 AND active=TRUE FOR SHARE
            """, case_id)
            if not case:
                raise web.HTTPNotFound(text="Авторский кейс не найден")
            contents = await conn.fetch("""
                SELECT id, market_hash_name, item_name, rarity, chance_bp,
                       image_url, value_minor, wear, stattrak, souvenir, phase
                FROM creator_case_items WHERE creator_case_id=$1
                ORDER BY id
            """, case_id)
            if not contents or sum(x["chance_bp"] for x in contents) != 10000:
                raise web.HTTPConflict(text="Состав кейса не прошёл проверку вероятностей.")
            for _ in range(count):
                roll = secrets.randbelow(10000)
                cursor = 0
                selected = contents[-1]
                for item in contents:
                    cursor += item["chance_bp"]
                    if roll < cursor:
                        selected = item
                        break
                inventory_id = await conn.fetchval("""
                    INSERT INTO user_inventory(
                        user_id,item_type,item_name,rarity,image_url,value_minor,source,
                        market_hash_name,wear,stattrak,souvenir,phase
                    ) VALUES($1,'skin',$2,$3,$4,$5,'creator_case',$6,$7,$8,$9,$10)
                    RETURNING id
                """, user["id"], selected["item_name"], selected["rarity"],
                     selected["image_url"], selected["value_minor"],
                     selected["market_hash_name"], selected["wear"],
                     selected["stattrak"], selected["souvenir"], selected["phase"])
                opening_id = await conn.fetchval("""
                    INSERT INTO creator_case_openings(
                        creator_case_id,user_id,item_id,item_name,rarity
                    ) VALUES($1,$2,$3,$4,$5) RETURNING id
                """, case_id, user["id"], selected["id"],
                     selected["item_name"], selected["rarity"])
                results.append({
                    "opening_id": opening_id, "inventory_id": inventory_id,
                    "item_name": selected["item_name"], "rarity": selected["rarity"],
                    "image_url": selected["image_url"],
                    "market_hash_name": selected["market_hash_name"],
                    "value_minor": selected["value_minor"],
                    "chance_percent": round(selected["chance_bp"]/100, 2)
                })
            await conn.execute("""
                INSERT INTO audit_log(actor_id,action,details)
                VALUES($1,'creator_case_opened',$2::jsonb)
            """, user["id"], json.dumps({"creator_case_id": case_id, "count": count}))
    return web.json_response({
        "ok": True, "case_title": case["title"], "items": results,
        "demo_only": True, "message": "Демо-открытие завершено. Предметы добавлены в виртуальный инвентарь."
    })


async def toggle_inventory_favorite(request):
    user = verify_telegram_user(request)
    try:
        inventory_id = int(request.match_info["inventory_id"])
    except (ValueError, TypeError):
        raise web.HTTPBadRequest(text="Некорректный предмет")
    async with db.acquire() as conn:
        owned = await conn.fetchval("""
            SELECT EXISTS(SELECT 1 FROM user_inventory
            WHERE id=$1 AND user_id=$2 AND consumed_at IS NULL)
        """, inventory_id, user["id"])
        if not owned:
            raise web.HTTPNotFound(text="Предмет не найден в инвентаре")
        removed = await conn.fetchval("""
            DELETE FROM user_inventory_favorites
            WHERE user_id=$1 AND inventory_id=$2 RETURNING TRUE
        """, user["id"], inventory_id)
        if not removed:
            await conn.execute("""
                INSERT INTO user_inventory_favorites(user_id,inventory_id)
                VALUES($1,$2) ON CONFLICT DO NOTHING
            """, user["id"], inventory_id)
    return web.json_response({"ok": True, "is_favorite": not bool(removed)})


async def get_rewards(request):
    user = verify_telegram_user(request)
    async with db.acquire() as conn:
        points = await conn.fetchval(
            "SELECT points FROM user_reward_points WHERE user_id=$1", user["id"]
        ) or 0
        last = await conn.fetchrow("""
            SELECT claimed_at, points FROM weekly_reward_claims
            WHERE user_id=$1 ORDER BY claimed_at DESC LIMIT 1
        """, user["id"])
    available = (not last or (datetime.now(timezone.utc)-last["claimed_at"]).total_seconds() >= 7*86400) and int(points) < 1000
    next_at = (last["claimed_at"] + timedelta(days=7)).isoformat() if last and not available and int(points) < 1000 else None
    return web.json_response({
        "points": int(points), "weekly_points": 100, "points_cap": 1000,
        "cap_reached": int(points) >= 1000,
        "available": available, "next_claim_at": next_at,
        "last_claim_at": last["claimed_at"].isoformat() if last else None,
        "demo_only": True
    })


async def claim_weekly_reward(request):
    user = verify_telegram_user(request)
    async with db.acquire() as conn:
        async with conn.transaction():
            await conn.execute("""
                INSERT INTO user_reward_points(user_id,points) VALUES($1,0)
                ON CONFLICT(user_id) DO NOTHING
            """, user["id"])
            await conn.fetchrow("""
                SELECT user_id FROM user_reward_points WHERE user_id=$1 FOR UPDATE
            """, user["id"])
            last = await conn.fetchrow("""
                SELECT claimed_at FROM weekly_reward_claims
                WHERE user_id=$1 ORDER BY claimed_at DESC LIMIT 1
            """, user["id"])
            if last and (datetime.now(timezone.utc)-last["claimed_at"]).total_seconds() < 7*86400:
                raise web.HTTPConflict(text="Еженедельная награда уже получена. Загляните позже.")
            current_points = await conn.fetchval("SELECT points FROM user_reward_points WHERE user_id=$1", user["id"]) or 0
            if int(current_points) >= 1000:
                raise web.HTTPConflict(text="Достигнут лимит демонстрационных бонусов — 1 000 баллов.")
            award_points = min(100, 1000 - int(current_points))
            await conn.execute("""
                INSERT INTO weekly_reward_claims(user_id,points) VALUES($1,$2)
            """, user["id"], award_points)
            points = await conn.fetchval("""
                UPDATE user_reward_points SET points=points+$2,updated_at=NOW()
                WHERE user_id=$1 RETURNING points
            """, user["id"], award_points)
            await conn.execute("""
                INSERT INTO audit_log(actor_id,action,details)
                VALUES($1,'weekly_demo_reward_claimed',$2::jsonb)
            """, user["id"], json.dumps({"points":award_points, "cap":1000}))
    return web.json_response({
        "ok": True, "points": int(points), "added_points": award_points,
        "message": f"Начислено {award_points} демонстрационных бонусных баллов. Лимит — 1 000 баллов; они не являются деньгами и не выводятся."
    })


# ============================================================
# APPLICATION
# ============================================================

async def on_startup(app: web.Application):
    global p2p_sandbox

    if not PUBLIC_BASE_URL.startswith("https://"):
        raise RuntimeError("PUBLIC_BASE_URL должен начинаться с https://")
    if BOT_TOKEN and CASES_BOT_TOKEN == BOT_TOKEN:
        raise RuntimeError("Для ShirpDrop нужен отдельный CASES_BOT_TOKEN")

    if not WEBHOOK_SECRET and not (CASES_ONLY and CASES_WEBHOOK_SECRET):
        raise RuntimeError("Не задан WEBHOOK_SECRET")
    if cases_bot and not CASES_APP_URL.startswith("https://"):
        raise RuntimeError("Для CASES_APP_URL необходим https://")
    await init_db()
    if NEXORA_P2P_SANDBOX and not CASES_ONLY:
        if bot is None or not ROLLYPAY_API_KEY or not ROLLYPAY_SIGNING_SECRET or ROLLYPAY_API_BASE.rstrip("/") != "https://rollypay.io":
            raise RuntimeError("NEXORA P2P Sandbox requires the official RollyPay API, webhook verification and NEXORA bot.")
        p2p_sandbox = P2PSandbox(db, bot, ROLLYPAY_API_KEY, ROLLYPAY_API_BASE)
        await p2p_sandbox.setup()

    if bot:
        # The digital-products bot always opens its own storefront.
        bot_identity = await bot.get_me()
        logger.info("Telegram bot identity: @%s (id=%s)", bot_identity.username, bot_identity.id)
        await bot.set_chat_menu_button(
            menu_button=MenuButtonWebApp(
                text="Открыть магазин",
                web_app=WebAppInfo(url=f"{PUBLIC_BASE_URL}/"),
            )
        )

        await bot.set_webhook(
            url=f"{PUBLIC_BASE_URL}{WEBHOOK_PATH}",
            secret_token=WEBHOOK_SECRET,
            allowed_updates=dp.resolve_used_update_types(),
        )

    if cases_bot:
        cases_identity = await cases_bot.get_me()
        logger.info("CS2 bot identity: @%s (id=%s)", cases_identity.username, cases_identity.id)
        await cases_bot.set_chat_menu_button(
            menu_button=MenuButtonWebApp(
                text="Открыть CS2",
                web_app=WebAppInfo(url=CASES_APP_URL),
            )
        )
        await cases_bot.set_webhook(
            url=f"{PUBLIC_BASE_URL}{CASES_WEBHOOK_PATH}",
            secret_token=CASES_WEBHOOK_SECRET or WEBHOOK_SECRET,
            allowed_updates=cases_dp.resolve_used_update_types(),
        )
    else:
        logger.warning("CASES_BOT_TOKEN is not set; QR CASES Mini App is deployed but its Telegram bot is not connected")

    # Render Free has a 512 MiB memory ceiling. Run one bounded worker and
    # avoid a full-catalog warmup at boot, which can spike memory during deploy.
    global CS2_PRICE_WORKER_TASK, RUB_TASK, SHELF_TASK
    if RUB_TASK is None or RUB_TASK.done():
        RUB_TASK = asyncio.create_task(refresh_rub_prices())
    if SHELF_TASK is None or SHELF_TASK.done():
        SHELF_TASK = asyncio.create_task(warm_shelf())
    if CS2_PRICE_WORKER_TASK is None or CS2_PRICE_WORKER_TASK.done():
        CS2_PRICE_WORKER_TASK = asyncio.create_task(cs2_steam_price_worker())
    logger.info("QR BOT PRO started")


async def on_cleanup(app: web.Application):
    global CS2_PRICE_WORKER_TASK, CS2_PRICE_WORKER_TASK_2, CS2_PRICE_WARMUP_TASK
    for task in (SHELF_TASK, RUB_TASK, CASE_IMPORT_TASK, CS2_PRICE_WARMUP_TASK, CS2_PRICE_WORKER_TASK, CS2_PRICE_WORKER_TASK_2):
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
    CS2_PRICE_WARMUP_TASK = None
    CS2_PRICE_WORKER_TASK = None
    CS2_PRICE_WORKER_TASK_2 = None
    if db is not None:
        await db.close()

    if bot:
        await bot.session.close()
    if cases_bot:
        await cases_bot.session.close()


@web.middleware
async def store_boundary_middleware(request: web.Request, handler):
    if CASES_ONLY and request.path in {"/index.html", "/admin/finance"}:
        raise web.HTTPNotFound()
    if request.path.startswith("/api/"):
        mode = request.headers.get("X-Store-Mode", "digital").strip().lower()
        if mode not in {"digital", "cases"}:
            raise web.HTTPBadRequest(text="Неизвестный магазин")

        if CASES_ONLY and mode != "cases":
            raise web.HTTPNotFound()
        if CASES_ONLY and request.path.startswith(("/api/checkout/", "/api/webhooks/", "/api/wallet/topups")):
            raise web.HTTPNotFound()
        case_only = (
            "/api/cases", "/api/cs2", "/api/live-drops",
            "/api/creator-cases", "/api/inventory", "/api/upgrades",
            "/api/rewards", "/api/admin/cases", "/api/admin/cs2-providers",
        )
        digital_only = (
            "/api/products", "/api/orders", "/api/payments",
            "/api/referrals", "/api/admin/products", "/api/admin/orders",
            "/api/admin/payment-providers", "/api/admin/payment-transactions",
            "/api/admin/dashboard",
        )

        def matches(prefixes):
            return any(request.path == prefix or request.path.startswith(prefix + "/") for prefix in prefixes)

        # Demo features remain enabled; admin handlers still enforce Telegram admin access.
        # Explicit demo-only gameplay: no cash payments or Steam item transfers.
        if request.path.startswith("/api/cases/") and request.method == "POST" and not (
            re.fullmatch(r"/api/cases/\d+/claim", request.path)
            or re.fullmatch(r"/api/cases/\d+/open", request.path)
        ):
            raise web.HTTPGone(text="Эта операция недоступна в демоверсии.")
        if request.path.startswith("/api/upgrades/") and not (
            request.path == "/api/upgrades/history" and request.method == "GET"
            or request.path == "/api/upgrades/suggest" and request.method == "POST"
            or request.path == "/api/upgrades/attempt" and request.method == "POST"
        ):
            raise web.HTTPGone(text="Эта операция недоступна в демоверсии.")
        if mode == "cases" and request.path == "/api/wallet/topups" and request.method == "POST":
            raise web.HTTPGone(text="Пополнение реальными деньгами отключено в демоверсии ShirpDrop.")

        if mode == "digital" and matches(case_only):
            raise web.HTTPNotFound(text="Этот раздел доступен в магазине QR CASES")
        if mode == "cases" and matches(digital_only):
            raise web.HTTPNotFound(text="Этот раздел доступен в магазине цифровых товаров")

    return await handler(request)


def create_app():
    app = web.Application(middlewares=[error_middleware, store_boundary_middleware])

    # Public endpoints
    app.router.add_get("/health", health)
    app.router.add_get("/api/products", get_products)
    app.router.add_post("/api/orders", create_order)
    app.router.add_post("/api/orders/bulk", create_bulk_orders)
    app.router.add_post("/api/checkout/wallet", create_wallet_checkout)
    app.router.add_post("/api/checkout/platega", create_platega_checkout)
    app.router.add_post("/api/webhooks/platega", platega_webhook)
    app.router.add_get("/api/orders", get_my_orders)
    app.router.add_get("/api/profile", get_my_profile)
    app.router.add_post("/api/steam/connect", start_steam_auth)
    app.router.add_get("/api/steam/callback", steam_auth_callback)
    app.router.add_post("/api/referrals/apply", apply_referral_code)
    app.router.add_get("/api/cases", get_cases)
    app.router.add_get("/api/cases/stats", get_player_stats)
    app.router.add_post("/api/cases/{case_id}/claim", claim_demo_case)
    app.router.add_post("/api/cases/{case_id}/open", open_case)
    app.router.add_get("/api/demo-claim-status", get_demo_claim_status)
    app.router.add_get("/api/live-drops", get_live_drops)
    app.router.add_get("/api/creator-cases", get_creator_cases)
    app.router.add_post("/api/creator-cases", create_creator_case)
    app.router.add_post("/api/creator-cases/{case_id}/favorite", toggle_creator_case_favorite)
    app.router.add_post("/api/inventory/{inventory_id}/favorite", toggle_inventory_favorite)
    app.router.add_get("/api/rewards", get_rewards)
    app.router.add_get("/api/inventory", get_inventory)
    # Read-only upgrade target discovery used by the Mini App auto-picker.
    app.router.add_post("/api/upgrades/suggest", suggest_upgrade_target)
    app.router.add_get("/api/upgrades/history", get_upgrade_history)
    app.router.add_post("/api/upgrades/attempt", create_upgrade_attempt)
    app.router.add_get("/api/wallet", get_wallet)
    app.router.add_get("/api/wallet/cash", get_cash_wallet)
    app.router.add_post("/api/wallet/topups", create_rollypay_topup)
    app.router.add_post("/api/webhooks/rollypay", rollypay_webhook)
    app.router.add_post("/api/webhooks/telebotly", telebotly_webhook)

    # Payment administration endpoints
    app.router.add_get("/api/admin/payment-providers", admin_get_payment_providers)
    app.router.add_post(
        "/api/admin/payment-providers/{provider_code}",
        admin_configure_payment_provider,
    )
    app.router.add_get("/api/admin/payment-transactions", admin_get_payment_transactions)
    app.router.add_get("/api/cs2/catalog", get_cs2_catalog)
    app.router.add_get("/api/cs2/skins", get_cs2_skins)

    # Admin endpoints
    app.router.add_put("/api/admin/products/{product_id}", admin_update_product)
    app.router.add_get("/api/admin/cases", admin_get_cases)
    app.router.add_get("/api/admin/cs2-providers", admin_get_cs2_provider_status)
    app.router.add_post("/api/admin/cases", admin_save_case)
    app.router.add_put("/api/admin/cases/{case_id}", admin_save_case)
    app.router.add_post("/api/admin/cases/{case_id}/toggle", admin_toggle_case)
    app.router.add_get("/api/admin/cases/{case_id}/items", admin_get_case_items)
    app.router.add_post("/api/admin/cases/{case_id}/items", admin_save_case_item)
    app.router.add_put("/api/admin/cases/{case_id}/items/{item_id}", admin_save_case_item)
    app.router.add_post("/api/admin/cases/{case_id}/items/{item_id}/toggle", admin_toggle_case_item)
    app.router.add_get("/api/admin/wallet-users", admin_get_wallet_users)
    app.router.add_post("/api/admin/wallet-users/{user_id}/adjust", admin_adjust_wallet)
    app.router.add_post("/api/admin/products", admin_add_product)
    app.router.add_post(
        "/api/admin/products/{product_id}/toggle",
        admin_toggle_product,
    )
    app.router.add_get("/api/admin/dashboard", admin_get_dashboard)
    app.router.add_get("/api/admin/finance", admin_get_finance)
    app.router.add_get("/api/admin/finance/export", admin_export_finance)
    app.router.add_get("/api/admin/products", admin_get_products)
    app.router.add_get("/api/admin/orders", admin_get_orders)
    app.router.add_post(
        "/api/admin/orders/{order_id}/status",
        admin_set_order_status,
    )

    # Telegram webhooks: one dispatcher and token per independent storefront.
    if bot:
        SimpleRequestHandler(
            dispatcher=dp,
            bot=bot,
            secret_token=WEBHOOK_SECRET,
        ).register(app, path=WEBHOOK_PATH)
        setup_application(app, dp, bot=bot)

    if cases_bot:
        SimpleRequestHandler(
            dispatcher=cases_dp,
            bot=cases_bot,
            secret_token=CASES_WEBHOOK_SECRET or WEBHOOK_SECRET,
        ).register(app, path=CASES_WEBHOOK_PATH)

    # Static Mini Apps
    async def index_handler(request):
        response = web.FileResponse(STATIC_DIR / "index.html")
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
        return response

    async def cases_page_handler(request):
        return web.FileResponse(STATIC_DIR / "cases.html", headers={"Cache-Control": "no-cache"})

    async def admin_page_handler(request):
        if CASES_ONLY and request.query.get("store") != "cases":
            raise web.HTTPFound("/admin?store=cases")
        # Serve only the static shell here. Telegram initData is not attached to
        # the initial document navigation; every admin API request verifies it.
        return web.FileResponse(STATIC_DIR / "admin.html")

    app.router.add_get("/admin/finance", admin_page_handler)
    app.router.add_get("/admin", admin_page_handler)
    app.router.add_get("/admin/", admin_page_handler)
    app.router.add_get("/cases", cases_page_handler)
    app.router.add_get("/cases/", cases_page_handler)
    app.router.add_get("/", cases_page_handler if CASES_ONLY else index_handler)
    app.router.add_static("/", path=STATIC_DIR, show_index=False)

    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)

    return app


async def main():
    runner = web.AppRunner(create_app())
    await runner.setup()

    site = web.TCPSite(
        runner,
        host="0.0.0.0",
        port=PORT,
    )

    await site.start()

    logger.info("HTTP server listening on port %s", PORT)

    try:
        await asyncio.Event().wait()
    finally:
        await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())

import asyncpg
import redis.asyncio as redis

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  id SERIAL PRIMARY KEY,
  role TEXT NOT NULL CHECK (role IN ('customer','restaurant','rider','admin')),
  email TEXT UNIQUE,
  password_hash TEXT,
  lat DOUBLE PRECISION,
  lng DOUBLE PRECISION,
  capacity INT NOT NULL DEFAULT 2,
  active INT NOT NULL DEFAULT 0 CHECK (active >= 0 AND active <= capacity)
);
CREATE TABLE IF NOT EXISTS orders (
  id SERIAL PRIMARY KEY,
  customer_id INT NOT NULL REFERENCES users(id),
  restaurant_id INT NOT NULL REFERENCES users(id),
  rider_id INT REFERENCES users(id),
  status TEXT NOT NULL DEFAULT 'PLACED',
  total NUMERIC(12,2) NOT NULL,
  items JSONB NOT NULL,
  drop_lat DOUBLE PRECISION NOT NULL,
  drop_lng DOUBLE PRECISION NOT NULL,
  paid BOOLEAN NOT NULL DEFAULT FALSE,
  idempotency_key TEXT NOT NULL,
  request_hash TEXT NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  status_changed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (customer_id, idempotency_key)
);
CREATE INDEX IF NOT EXISTS orders_waiting ON orders(id) WHERE status='READY' AND rider_id IS NULL;
CREATE TABLE IF NOT EXISTS offers (
  id SERIAL PRIMARY KEY,
  order_id INT NOT NULL REFERENCES orders(id),
  rider_id INT NOT NULL REFERENCES users(id),
  status TEXT NOT NULL DEFAULT 'pending',
  expires_at TIMESTAMPTZ NOT NULL
);
-- the database itself refuses a second open offer for the same order
CREATE UNIQUE INDEX IF NOT EXISTS one_pending_offer ON offers(order_id) WHERE status='pending';
CREATE INDEX IF NOT EXISTS offers_by_rider ON offers(rider_id) WHERE status='pending';
CREATE TABLE IF NOT EXISTS webhook_events (id TEXT PRIMARY KEY);
"""

pool: asyncpg.Pool = None
r: redis.Redis = None


async def connect():
    global pool, r
    pool = await asyncpg.create_pool(config.DATABASE_URL, min_size=2, max_size=15)
    # socket_timeout must be longer than the 10 s blocking read used by live tracking
    r = redis.from_url(config.REDIS_URL, decode_responses=True, socket_timeout=30)
    async with pool.acquire() as con:
        await con.execute(SCHEMA)


async def close():
    await pool.close()
    await r.aclose()

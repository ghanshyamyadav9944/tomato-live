"""Dispatch worker. The queue is a Redis sorted set: member = order id, score = when to look at it next."""
import asyncio
import logging
import time

import asyncpg

from . import config, db, events, geo

QUEUE = "dispatch:queue"
WAKE = asyncio.Event()
GIVE_UP_SECONDS = 600
log = logging.getLogger("dispatch")


async def enqueue(order_id: int, delay: float = 0):
    await db.r.zadd(QUEUE, {str(order_id): time.time() + delay})
    WAKE.set()


async def process(order_id: int):
    order = await db.pool.fetchrow(
        "SELECT o.status, o.rider_id, u.lat, u.lng, EXTRACT(EPOCH FROM now() - o.status_changed_at) AS age FROM orders o JOIN users u ON u.id=o.restaurant_id WHERE o.id=$1",
        order_id,
    )
    if not order or order["status"] != "READY" or order["rider_id"]:
        return
    if order["age"] > GIVE_UP_SECONDS:
        return  # nobody took it for 10 minutes: stop polling (each retry costs Redis commands)
    await db.pool.execute(
        "UPDATE offers SET status='expired' WHERE order_id=$1 AND status='pending' AND expires_at <= now()", order_id
    )
    wait = await db.pool.fetchval(
        "SELECT EXTRACT(EPOCH FROM expires_at - now())::float FROM offers WHERE order_id=$1 AND status='pending'",
        order_id,
    )
    if wait is not None:
        return await enqueue(order_id, max(wait, 0.1))

    nearby = await geo.nearest_riders(order["lat"], order["lng"])
    # free = carried orders + open offers is still below capacity
    rows = await db.pool.fetch(
        """SELECT u.id FROM users u WHERE u.id = ANY($1::int[]) AND u.role='rider'
           AND u.active + (SELECT count(*) FROM offers f WHERE f.rider_id=u.id AND f.status='pending'
                           AND f.expires_at > now()) < u.capacity""",
        nearby,
    )
    free = {row["id"] for row in rows}
    offered = await db.pool.fetch("SELECT rider_id, max(id) AS last FROM offers WHERE order_id=$1 GROUP BY rider_id", order_id)
    last_offer = {row["rider_id"]: row["last"] for row in offered}
    candidates = [i for i in nearby if i in free]
    # never-offered riders first (nearest first), then whoever was asked longest ago
    candidates.sort(key=lambda i: last_offer.get(i, 0))
    if not candidates:
        return await enqueue(order_id, 2)
    try:
        await db.pool.execute(
            "INSERT INTO offers(order_id, rider_id, expires_at) VALUES($1,$2, now() + make_interval(secs => $3))",
            order_id, candidates[0], config.OFFER_SECONDS,
        )
    except asyncpg.UniqueViolationError:
        pass  # another worker already made the offer
    else:
        await events.publish(order_id, "offer", rider_id=candidates[0])
    await enqueue(order_id, config.OFFER_SECONDS)


async def worker():
    """Sleeps until the next order is due or enqueue() wakes it. A hosted Redis bills per command,
    so a polling loop would burn the free quota in a day."""
    rows = await db.pool.fetch("SELECT id FROM orders WHERE status='READY' AND rider_id IS NULL AND status_changed_at > now() - interval '10 minutes'")  # recover after restart
    if rows:
        await db.r.zadd(QUEUE, {str(x["id"]): time.time() for x in rows}, nx=True)
    while True:
        try:
            WAKE.clear()
            due = await db.r.zrangebyscore(QUEUE, 0, time.time(), start=0, num=50)
            for member in due:
                if await db.r.zrem(QUEUE, member):  # only one worker wins the removal
                    await process(int(member))
            if due:
                continue
            nxt = await db.r.zrange(QUEUE, 0, 0, withscores=True)
            wait = min(30.0, max(0.05, nxt[0][1] - time.time())) if nxt else 30.0
            try:
                await asyncio.wait_for(WAKE.wait(), wait)
            except asyncio.TimeoutError:
                pass
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("dispatch loop failed")
            await asyncio.sleep(1)

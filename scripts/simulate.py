"""200 orders, 100 moving riders. Run: python scripts/simulate.py  (server needs EVAL_ENABLED=true)"""
import asyncio
import hashlib
import hmac
import json
import os
import random
import time
import uuid
from collections import Counter

import httpx

BASE = os.getenv("BASE_URL", "http://127.0.0.1:8000")
SECRET = os.getenv("WEBHOOK_SECRET", "whsec_aiopen_r2_test")
RIDERS, ORDERS = int(os.getenv("RIDERS", 100)), int(os.getenv("ORDERS", 200))
NEAR = {"lat": random.uniform(-60, 60), "lng": random.uniform(-170, 170)}


def bearer(actor):
    return {"Authorization": f"Bearer {actor['token']}"}


async def main():
    async with httpx.AsyncClient(base_url=BASE, timeout=60, limits=httpx.Limits(max_connections=60)) as c:
        a = (await c.post("/api/eval/actors", json={"riders": RIDERS, "restaurants": 10, "customers": 50,
                                                     "near": NEAR, "rider_capacity": 2})).raise_for_status().json()
        assigned, carried, errors, done = {}, Counter(), Counter(), asyncio.Event()
        peak = Counter()

        async def rider(x):
            mine = []
            while not done.is_set():
                pos = {k: v + random.uniform(-0.001, 0.001) for k, v in NEAR.items()}
                await c.post(f"/api/riders/{x['id']}/location", json=pos, headers=bearer(x))
                offers = (await c.get(f"/api/riders/{x['id']}/offers", headers=bearer(x))).json()["offers"]
                for o in offers:
                    res = await c.post(f"/api/riders/{x['id']}/offers/{o['offer_id']}/accept", headers=bearer(x))
                    if res.status_code != 200:
                        errors[res.json()["error"]["code"]] += 1
                        continue
                    assigned.setdefault(o["order_id"], set()).add(x["id"])
                    carried[x["id"]] += 1
                    peak[x["id"]] = max(peak[x["id"]], carried[x["id"]])
                    mine.append((o["order_id"], time.time()))
                for order_id, since in list(mine):
                    if time.time() - since > 8:  # deliver, which frees capacity
                        url = f"/api/orders/{order_id}/status"
                        await c.post(url, json={"status": "PICKED_UP"}, headers=bearer(x))
                        carried[x["id"]] -= 1
                        await c.post(url, json={"status": "DELIVERED"}, headers=bearer(x))
                        mine.remove((order_id, since))
                await asyncio.sleep(2)

        async def order(i):
            await asyncio.sleep(i * 60 / ORDERS)
            customer, shop = random.choice(a["customers"]), random.choice(a["restaurants"])
            body = {"restaurant_id": shop["id"], "items": [{"name": "Thali", "qty": 1, "price": 120}], "drop": NEAR}
            o = (await c.post("/api/orders", json=body, headers=bearer(customer) | {"Idempotency-Key": uuid.uuid4().hex})).json()
            raw = json.dumps({"id": uuid.uuid4().hex, "type": "payment.succeeded", "data": {"order_id": o["id"], "amount": o["total"]}})
            t = int(time.time())
            sig = hmac.new(SECRET.encode(), f"{t}.{raw}".encode(), hashlib.sha256).hexdigest()
            await c.post("/api/payments/webhook", content=raw, headers={"X-Signature": f"t={t},v1={sig}"})
            for status in ("ACCEPTED", "READY"):
                await c.post(f"/api/orders/{o['id']}/status", json={"status": status}, headers=bearer(shop))

        riders = [asyncio.create_task(rider(x)) for x in a["riders"]]
        started = time.time()
        await asyncio.gather(*(order(i) for i in range(ORDERS)))
        while len(assigned) < ORDERS and time.time() - started < 180:
            await asyncio.sleep(1)
        done.set()
        await asyncio.gather(*riders)
        print(f"assigned {len(assigned)}/{ORDERS} in {time.time() - started:.0f}s")
        print("double assignments:", sum(len(v) > 1 for v in assigned.values()))
        print("max carried by one rider:", max(peak.values(), default=0))
        print("rejected accepts:", dict(errors))


asyncio.run(main())

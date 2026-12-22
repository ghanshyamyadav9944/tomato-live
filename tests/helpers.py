import hashlib
import hmac
import json
import os
import time
import uuid

import httpx

BASE = os.getenv("BASE_URL", "http://127.0.0.1:8000")
SECRET = os.getenv("WEBHOOK_SECRET", "whsec_aiopen_r2_test")
NEAR = {"lat": 25.1337, "lng": 82.5644}
client = httpx.Client(base_url=BASE, timeout=30)


def auth(actor):
    return {"Authorization": f"Bearer {actor['token']}"}


def actors(riders=1, restaurants=1, customers=1, near=NEAR, capacity=2):
    r = client.post("/api/eval/actors", json={"riders": riders, "restaurants": restaurants, "customers": customers,
                                              "near": near, "rider_capacity": capacity})
    r.raise_for_status()
    return r.json()


def place(customer, restaurant, key=None, qty=1):
    body = {"restaurant_id": restaurant["id"], "items": [{"name": "Biryani", "qty": qty, "price": 180}], "drop": NEAR}
    return client.post("/api/orders", json=body, headers=auth(customer) | {"Idempotency-Key": key or uuid.uuid4().hex})


def webhook(order, event_id=None, secret=SECRET, amount=None):
    raw = json.dumps({"id": event_id or uuid.uuid4().hex, "type": "payment.succeeded",
                      "data": {"order_id": order["id"], "amount": amount or order["total"]}})
    t = int(time.time())
    sig = hmac.new(secret.encode(), f"{t}.{raw}".encode(), hashlib.sha256).hexdigest()
    return client.post("/api/payments/webhook", content=raw, headers={"X-Signature": f"t={t},v1={sig}"})


def set_status(order, actor, status):
    return client.post(f"/api/orders/{order['id']}/status", json={"status": status}, headers=auth(actor))


def ready_order(customer, restaurant):
    order = place(customer, restaurant).json()
    assert webhook(order).status_code == 200
    assert set_status(order, restaurant, "ACCEPTED").status_code == 200
    assert set_status(order, restaurant, "READY").status_code == 200
    return order


def ping(rider, near=NEAR):
    return client.post(f"/api/riders/{rider['id']}/location", json=near, headers=auth(rider))


def offers(rider):
    return client.get(f"/api/riders/{rider['id']}/offers", headers=auth(rider)).json()["offers"]


def accept(rider, offer):
    return client.post(f"/api/riders/{rider['id']}/offers/{offer['offer_id']}/accept", headers=auth(rider))

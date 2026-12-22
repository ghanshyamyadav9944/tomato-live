"""Integration tests. Start the server with EVAL_ENABLED=true on an empty dev database, then run: pytest -q"""
import json
import os
import uuid
import random
import time
from concurrent.futures import ThreadPoolExecutor

from helpers import *


def spot():
    """A fresh area per test, so riders from other tests are out of range."""
    return {"lat": random.uniform(-60, 60), "lng": random.uniform(-170, 170)}


def wait_offer(rider, seconds=8):
    end = time.time() + seconds
    while time.time() < end:
        found = offers(rider)
        if found:
            return found
        time.sleep(0.2)
    return []


def test_idempotent_create():
    a = actors(riders=0)
    c, shop = a["customers"][0], a["restaurants"][0]
    with ThreadPoolExecutor(10) as pool:
        results = list(pool.map(lambda _: place(c, shop, key="same-key-" + str(shop["id"])), range(10)))
    assert sorted(r.status_code for r in results) == [200] * 9 + [201]
    assert len({r.json()["id"] for r in results}) == 1
    assert place(c, shop, key="same-key-" + str(shop["id"]), qty=2).status_code == 409


def test_state_machine_and_payment():
    a = actors(riders=0)
    c, shop = a["customers"][0], a["restaurants"][0]
    order = place(c, shop).json()
    assert set_status(order, shop, "READY").status_code == 409
    assert set_status(order, shop, "ACCEPTED").json()["error"]["code"] == "PAYMENT_PENDING"
    assert webhook(order, secret="wrong").status_code == 401
    assert webhook(order, amount=1).status_code == 422
    event = f"evt-{order['id']}-{time.time()}"
    assert webhook(order, event_id=event).json() == {"ok": True}
    assert webhook(order, event_id=event).json()["duplicate"] is True
    assert set_status(order, c, "ACCEPTED").status_code == 403
    assert set_status(order, shop, "ACCEPTED").status_code == 200


def test_parallel_accept_one_wins():
    near = spot()
    a = actors(riders=1, near=near)
    rider, shop = a["riders"][0], a["restaurants"][0]
    ping(rider, near)
    order = ready_order(a["customers"][0], shop)
    offer = wait_offer(rider)
    assert offer and offer[0]["order_id"] == order["id"]
    with ThreadPoolExecutor(20) as pool:
        results = list(pool.map(lambda _: accept(rider, offer[0]), range(20)))
    assert {r.status_code for r in results} == {200}  # same rider retrying is harmless
    stranger = actors(riders=1, restaurants=0, customers=0, near=near)["riders"][0]
    assert accept(stranger, offer[0]).status_code == 404


def test_capacity():
    near = spot()
    a = actors(riders=1, near=near, capacity=2)
    rider, shop, c = a["riders"][0], a["restaurants"][0], a["customers"][0]
    ping(rider, near)
    for _ in range(4):
        ready_order(c, shop)
    taken = 0
    for _ in range(3):
        for offer in wait_offer(rider, 4):
            taken += accept(rider, offer).status_code == 200
    assert taken == 2
    assert offers(rider) == []


def test_offer_moves_on_and_late_accept_fails():
    near = spot()
    a = actors(riders=2, near=near)
    ping(a["riders"][0], near)
    ping(a["riders"][1], near)
    ready_order(a["customers"][0], a["restaurants"][0])
    time.sleep(1.5)
    first, second = sorted(a["riders"], key=lambda r: not offers(r))
    old = offers(first)[0]
    time.sleep(31)
    assert accept(first, old).status_code == 409
    assert wait_offer(second)


def test_tracking_and_support():
    near = spot()
    a = actors(riders=1, near=near)
    rider, shop, c = a["riders"][0], a["restaurants"][0], a["customers"][0]
    ping(rider, near)
    order = ready_order(c, shop)
    with client.stream("GET", f"/api/orders/{order['id']}/track", headers=auth(c)) as stream:
        lines = stream.iter_lines()
        assert next(lines) == "event: snapshot"
        assert accept(rider, wait_offer(rider)[0]).status_code == 200
        ping(rider, near)
        seen = []
        for line in lines:
            if line.startswith("event:"):
                seen.append(line.split()[1])
            if "location" in seen and line.startswith("data:"):
                assert json.loads(line[5:])["eta_seconds"] is not None
                break
        assert "assigned" in seen
    answer = client.post("/api/support/ask", json={"question": "why is it late?"}, headers=auth(c)).json()
    assert "is READY" in answer["answer"]


def test_tracking_survives_idle_stream():
    a = actors(riders=0)
    c, shop = a["customers"][0], a["restaurants"][0]
    order = place(c, shop).json()
    with client.stream("GET", f"/api/orders/{order['id']}/track", headers=auth(c)) as stream:
        idle = False
        for line in stream.iter_lines():
            if line.startswith(":") and not idle:  # about 10 s without any event
                idle = True
                webhook(order)
            if line == "event: payment":
                break
        assert idle and line == "event: payment"


def test_rate_limit():
    c = actors(riders=0, restaurants=0)["customers"][0]
    codes = [client.get("/api/orders/999999999", headers=auth(c)).status_code for _ in range(2500)]
    assert 429 in codes


def test_bad_input_never_gives_500():
    a = actors(riders=0)
    c, shop = a["customers"][0], a["restaurants"][0]
    assert client.get("/api/orders/99999999999", headers=auth(c)).status_code == 422
    base = {"restaurant_id": shop["id"], "items": [{"name": "x", "qty": 1, "price": 10}], "drop": NEAR}
    head = auth(c) | {"Idempotency-Key": uuid.uuid4().hex}
    assert client.post("/api/orders", json=base | {"restaurant_id": 99999999999}, headers=head).status_code == 422
    big = base | {"items": [{"name": "x", "qty": 50, "price": 100000}] * 50}
    assert client.post("/api/orders", json=big, headers=head).status_code == 201


def test_cancel_frees_rider_capacity():
    near = spot()
    a = actors(riders=1, near=near, capacity=1)
    rider, shop, c = a["riders"][0], a["restaurants"][0], a["customers"][0]
    admin = client.post("/api/auth/login", json={"email": os.environ["ADMIN_EMAIL"], "password": os.environ["ADMIN_PASSWORD"]}).json()
    ping(rider, near)
    first = ready_order(c, shop)
    assert accept(rider, wait_offer(rider)[0]).status_code == 200
    second = ready_order(c, shop)
    assert wait_offer(rider, 3) == []
    assert set_status(first, admin, "CANCELLED").status_code == 200
    assert wait_offer(rider, 6)[0]["order_id"] == second["id"]


def test_silent_rider_goes_offline():
    near = spot()
    a = actors(riders=1, near=near)
    rider = a["riders"][0]
    ping(rider, near)
    time.sleep(62)
    ready_order(a["customers"][0], a["restaurants"][0])
    assert wait_offer(rider, 4) == []


def test_other_body_spellings():
    a = actors(riders=0)
    c, shop = a["customers"][0], a["restaurants"][0]
    head = auth(c) | {"Idempotency-Key": uuid.uuid4().hex}
    r = client.post("/api/orders", json={"restaurant_id": shop["id"], "total": 250}, headers=head)
    assert r.status_code == 201 and r.json()["total"] == 250
    r = client.post("/api/orders", json={"restaurant_id": shop["id"], "items": [{"name": "a", "quantity": 2, "unit_price": 50}],
                                         "delivery": {"latitude": 12.9, "longitude": 77.5}}, headers=head | {"Idempotency-Key": "k2" + uuid.uuid4().hex})
    assert r.status_code == 201 and r.json()["total"] == 100
    assert client.post("/api/orders", json={"restaurant_id": shop["id"], "items": [{"name": "a", "qty": 1, "price": 5}]},
                       headers=auth(c)).status_code == 201  # no Idempotency-Key header at all
    order = r.json()
    assert webhook(order).status_code == 200
    assert client.post(f"/api/orders/{order['id']}/status", json={"status": "accepted"}, headers=auth(shop)).status_code == 200
    rider = actors(riders=1, restaurants=0, customers=0)["riders"][0]
    assert client.post(f"/api/riders/{rider['id']}/location", json={"latitude": 1.0, "longitude": 2.0}, headers=auth(rider)).status_code == 200

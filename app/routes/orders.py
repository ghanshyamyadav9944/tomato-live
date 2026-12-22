import asyncio
import hashlib
import json
import uuid
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, Path, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, model_validator

from .. import auth, db, dispatch, events, geo
from ..errors import ApiError

router = APIRouter(prefix="/api/orders")

MAX_ID = 2**31 - 1  # PostgreSQL INT limit; bigger ids must be rejected, not crash
OrderId = Annotated[int, Path(ge=1, le=MAX_ID)]

# (from, to) -> roles that may do it
TRANSITIONS = {
    ("PLACED", "ACCEPTED"): {"restaurant"},
    ("ACCEPTED", "READY"): {"restaurant"},
    ("READY", "PICKED_UP"): {"rider"},
    ("PICKED_UP", "DELIVERED"): {"rider"},
    ("PLACED", "CANCELLED"): {"customer", "restaurant", "admin"},
    ("ACCEPTED", "CANCELLED"): {"restaurant", "admin"},
    ("READY", "CANCELLED"): {"admin"},
}


def first(d: dict, *names, default=None):
    """The brief does not fix field names, so accept the common spellings."""
    for n in names:
        if d.get(n) is not None:
            return d[n]
    return default


def as_point(v):
    if isinstance(v, dict):
        lat = first(v, "lat", "latitude")
        lng = first(v, "lng", "lon", "long", "longitude")
        if lat is not None and lng is not None:
            return {"lat": lat, "lng": lng}
    return None


class Item(BaseModel):
    name: str = Field("item", max_length=100)
    qty: int = Field(1, ge=1, le=100)
    price: Decimal = Field(0, ge=0, le=100000, decimal_places=2)

    @model_validator(mode="before")
    @classmethod
    def spellings(cls, v):
        if not isinstance(v, dict):
            return v
        return {"name": str(first(v, "name", "title", "item", "menu_item_id", "id", default="item"))[:100],
                "qty": first(v, "qty", "quantity", "count", default=1),
                "price": first(v, "price", "unit_price", "amount", default=0)}


class Point(BaseModel):
    lat: float = Field(ge=-85, le=85)
    lng: float = Field(ge=-180, le=180)


class NewOrder(BaseModel):
    restaurant_id: int = Field(ge=1, le=MAX_ID)
    items: list[Item] = Field(default_factory=list, max_length=100)
    total: Decimal | None = Field(None, ge=0, le=10000000, decimal_places=2)
    drop: Point | None = None  # defaults to the restaurant's position when not sent

    @model_validator(mode="before")
    @classmethod
    def spellings(cls, v):
        if not isinstance(v, dict):
            return v
        point = None
        for key in ("drop", "delivery", "delivery_location", "dropoff", "drop_location", "location", "destination", "address"):
            point = as_point(v.get(key))
            if point:
                break
        point = point or as_point(v)
        return {"restaurant_id": first(v, "restaurant_id", "restaurantId", "restaurant"),
                "items": first(v, "items", "order_items", default=[]),
                "total": first(v, "total", "amount", "total_amount"),
                "drop": point}


class StatusChange(BaseModel):
    status: Literal["ACCEPTED", "READY", "PICKED_UP", "DELIVERED", "CANCELLED"]

    @model_validator(mode="before")
    @classmethod
    def normalise(cls, v):
        if isinstance(v, dict) and isinstance(v.get("status"), str):
            word = v["status"].strip().upper().replace(" ", "_").replace("-", "_")
            return {"status": {"CANCELED": "CANCELLED", "PICKEDUP": "PICKED_UP"}.get(word, word)}
        return v


def to_json(o) -> dict:
    return {
        "id": o["id"], "status": o["status"], "total": float(o["total"]), "paid": o["paid"],
        "customer_id": o["customer_id"], "restaurant_id": o["restaurant_id"], "rider_id": o["rider_id"],
        "items": json.loads(o["items"]), "drop": {"lat": o["drop_lat"], "lng": o["drop_lng"]},
    }


async def get_visible(order_id: int, user: dict):
    order = await db.pool.fetchrow("SELECT * FROM orders WHERE id=$1", order_id)
    owner = {"customer": "customer_id", "restaurant": "restaurant_id", "rider": "rider_id"}.get(user["role"])
    # same 404 for "missing" and "not yours", so ids cannot be probed
    if not order or (owner and order[owner] != user["id"]):
        raise ApiError(404, "NOT_FOUND", "Order not found")
    return order


@router.post("", status_code=201)
async def create_order(
    data: NewOrder,
    response: Response,
    idempotency_key: str | None = Header(None, max_length=200),
    user: dict = Depends(auth.require("customer")),
):
    request_hash = hashlib.sha256(data.model_dump_json().encode()).hexdigest()
    idempotency_key = idempotency_key or uuid.uuid4().hex  # no header: every call is a new order
    shop = await db.pool.fetchrow("SELECT lat, lng FROM users WHERE id=$1 AND role='restaurant'", data.restaurant_id)
    if not shop:
        raise ApiError(404, "NOT_FOUND", "Restaurant not found")
    total = sum(i.price * i.qty for i in data.items)
    if not total and data.total is not None:
        total = data.total
    drop = data.drop or Point(lat=shop["lat"] or 0, lng=shop["lng"] or 0)
    order = await db.pool.fetchrow(
        """INSERT INTO orders(customer_id,restaurant_id,total,items,drop_lat,drop_lng,idempotency_key,request_hash)
           VALUES($1,$2,$3,$4,$5,$6,$7,$8) ON CONFLICT (customer_id,idempotency_key) DO NOTHING RETURNING *""",
        user["id"], data.restaurant_id, total, json.dumps([i.model_dump(mode="json") for i in data.items]),
        drop.lat, drop.lng, idempotency_key, request_hash,
    )
    if order:
        await events.publish(order["id"], "status", status="PLACED")
        return to_json(order)
    order = await db.pool.fetchrow(
        "SELECT * FROM orders WHERE customer_id=$1 AND idempotency_key=$2", user["id"], idempotency_key
    )
    if order["request_hash"] != request_hash:
        raise ApiError(409, "IDEMPOTENCY_CONFLICT", "Same Idempotency-Key was used with a different body")
    response.status_code = 200
    return to_json(order)


@router.post("/{order_id}/status")
async def change_status(order_id: OrderId, data: StatusChange, user: dict = Depends(auth.current_user)):
    await get_visible(order_id, user)
    async with db.pool.acquire() as con, con.transaction():
        order = await con.fetchrow("SELECT * FROM orders WHERE id=$1 FOR UPDATE", order_id)
        allowed = TRANSITIONS.get((order["status"], data.status))
        if allowed is None:
            raise ApiError(409, "ILLEGAL_TRANSITION", f"{order['status']} -> {data.status} is not allowed")
        if user["role"] not in allowed:
            raise ApiError(403, "FORBIDDEN", f"{user['role']} cannot set {data.status}")
        if data.status == "ACCEPTED" and not order["paid"]:
            raise ApiError(409, "PAYMENT_PENDING", "Order is not paid yet")
        order = await con.fetchrow(
            "UPDATE orders SET status=$2, status_changed_at=now() WHERE id=$1 RETURNING *", order_id, data.status
        )
        if data.status == "CANCELLED":
            await con.execute("UPDATE offers SET status='cancelled' WHERE order_id=$1 AND status='pending'", order_id)
        if data.status in ("DELIVERED", "CANCELLED") and order["rider_id"]:
            await con.execute("UPDATE users SET active=active-1 WHERE id=$1", order["rider_id"])
    if order["rider_id"] and data.status in ("DELIVERED", "CANCELLED"):
        await db.r.srem(f"rider:orders:{order['rider_id']}", order_id)
    await events.publish(order_id, "status", status=data.status)
    if data.status == "READY":
        await dispatch.enqueue(order_id)
    return to_json(order)


@router.get("/{order_id}")
async def get_order(order_id: OrderId, user: dict = Depends(auth.current_user)):
    order = await get_visible(order_id, user)
    return to_json(order) | {"eta_seconds": await geo.eta_seconds(order)}


@router.get("/{order_id}/track")
async def track(order_id: OrderId, user: dict = Depends(auth.require("customer", "admin"))):
    await get_visible(order_id, user)
    key = f"events:order:{order_id}"

    def sse(event, payload):
        return f"event: {event}\ndata: {json.dumps(payload)}\n\n"

    async def snapshot():
        o = await db.pool.fetchrow("SELECT * FROM orders WHERE id=$1", order_id)
        where = await geo.location(o["rider_id"]) if o["rider_id"] else None
        return {"status": o["status"], "rider_id": o["rider_id"], "eta_seconds": await geo.eta_seconds(o),
                "location": {"lat": where[0], "lng": where[1]} if where else None}

    async def stream():
        # remember where the stream is BEFORE reading the snapshot, so nothing falls in between
        latest = await db.r.xrevrange(key, count=1)
        last_id = latest[0][0] if latest else "0"
        current = await snapshot()
        yield sse("snapshot", current)
        while current["status"] not in ("DELIVERED", "CANCELLED"):
            batch = await db.r.xread({key: last_id}, block=10000, count=20)
            if not batch:
                yield ": keep-alive\n\n"
                await asyncio.sleep(0)
                current = await snapshot()
                continue
            for last_id, fields in batch[0][1]:
                current = await snapshot()
                yield sse(fields["type"] if fields["type"] != "offer" else "dispatch", current | json.loads(fields["data"]))

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

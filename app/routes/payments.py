import hashlib
import hmac
import time
from decimal import Decimal

from fastapi import APIRouter, Header, Request
from pydantic import BaseModel, Field, ValidationError

from .. import config, db, events
from ..errors import ApiError

router = APIRouter(prefix="/api/payments")


class Data(BaseModel):
    order_id: int = Field(ge=1, le=2**31 - 1)
    amount: Decimal


class Event(BaseModel):
    id: str
    type: str
    data: Data


def verify(raw: bytes, header: str):
    try:
        parts = dict(p.split("=", 1) for p in header.split(","))
        timestamp, given = int(parts["t"]), parts["v1"]
    except (ValueError, KeyError):
        raise ApiError(401, "BAD_SIGNATURE", "Malformed X-Signature header")
    expected = hmac.new(config.WEBHOOK_SECRET.encode(), f"{timestamp}.".encode() + raw, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected.encode(), given.encode()):
        raise ApiError(401, "BAD_SIGNATURE", "Signature does not match")
    if abs(time.time() - timestamp) > 300:
        raise ApiError(401, "STALE_SIGNATURE", "Timestamp is older than 5 minutes")


@router.post("/webhook")
async def webhook(request: Request, x_signature: str = Header("")):
    raw = await request.body()  # sign-check the exact bytes, before parsing
    verify(raw, x_signature)
    try:
        event = Event.model_validate_json(raw)
    except ValidationError:
        raise ApiError(422, "VALIDATION_ERROR", "Unexpected webhook body")

    async with db.pool.acquire() as con, con.transaction():
        fresh = await con.fetchval(
            "INSERT INTO webhook_events(id) VALUES($1) ON CONFLICT DO NOTHING RETURNING id", event.id
        )
        if not fresh:
            return {"ok": True, "duplicate": True}
        if event.type != "payment.succeeded":
            return {"ok": True, "ignored": True}
        order = await con.fetchrow("SELECT total FROM orders WHERE id=$1 FOR UPDATE", event.data.order_id)
        if not order:
            raise ApiError(404, "NOT_FOUND", "Order not found")  # rolls back, so a retry can work
        if order["total"] != event.data.amount:
            raise ApiError(422, "AMOUNT_MISMATCH", "Amount does not match the order total")
        await con.execute("UPDATE orders SET paid=TRUE WHERE id=$1", event.data.order_id)
    await events.publish(event.data.order_id, "payment", paid=True)
    return {"ok": True}

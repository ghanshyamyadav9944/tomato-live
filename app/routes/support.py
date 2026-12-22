"""Grounded support: every sentence is built from tool results, so no status can be invented.
No LLM yet: intent is picked by keywords."""
import re
from datetime import datetime, timezone

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from .. import auth, db, geo
from ..errors import ApiError
from .orders import get_visible

router = APIRouter(prefix="/api")


class Ask(BaseModel):
    question: str = Field(min_length=2, max_length=500)
    order_id: int | None = Field(None, ge=1, le=2**31 - 1)


def classify_delay(order, minutes: float) -> str:
    """Why is this order late? Based on how long it has sat in its current status."""
    status = order["status"]
    if status in ("DELIVERED", "CANCELLED"):
        return "NONE"
    if status == "PLACED" and not order["paid"]:
        return "PAYMENT_PENDING" if minutes > 2 else "NONE"
    if status == "PLACED":
        return "RESTAURANT_NOT_ACCEPTING" if minutes > 5 else "NONE"
    if status == "ACCEPTED":
        return "KITCHEN_SLOW" if minutes > 20 else "NONE"
    if status == "READY" and not order["rider_id"]:
        return "NO_RIDER_AVAILABLE" if minutes > 2 else "NONE"
    if status == "READY":
        return "RIDER_NOT_PICKED_UP" if minutes > 10 else "NONE"
    return "DELIVERY_SLOW" if minutes > 30 else "NONE"


def minutes_in_status(order) -> float:
    return (datetime.now(timezone.utc) - order["status_changed_at"]).total_seconds() / 60


async def tool_get_order(order_id: int, user: dict) -> dict:
    o = await get_visible(order_id, user)
    return {"order_id": o["id"], "status": o["status"], "paid": o["paid"], "rider_assigned": bool(o["rider_id"]),
            "eta_seconds": await geo.eta_seconds(o), "minutes_in_status": round(minutes_in_status(o), 1),
            "delay_reason": classify_delay(o, minutes_in_status(o))}


async def tool_get_rider_location(order_id: int, user: dict) -> dict:
    o = await get_visible(order_id, user)
    active = o["rider_id"] and o["status"] not in ("DELIVERED", "CANCELLED")
    where = await geo.location(o["rider_id"]) if active else None
    return {"location": {"lat": where[0], "lng": where[1]} if where else None}


REASONS = {
    "NONE": "I do not see a delay at this stage.",
    "PAYMENT_PENDING": "The payment has not been confirmed yet.",
    "RESTAURANT_NOT_ACCEPTING": "The restaurant has not accepted the order yet.",
    "KITCHEN_SLOW": "The restaurant is still preparing the food.",
    "NO_RIDER_AVAILABLE": "The food is ready but no rider has accepted it yet.",
    "RIDER_NOT_PICKED_UP": "A rider is assigned but has not picked the food up yet.",
    "DELIVERY_SLOW": "The rider has the food but the trip is taking longer than usual.",
}


@router.post("/support/ask")
async def ask(data: Ask, user: dict = Depends(auth.require("customer", "admin"))):
    order_id = data.order_id
    if order_id is None:  # "where is order 12?"
        named = re.search(r"order\s*#?\s*(\d{1,9})\b", data.question.lower())
        order_id = int(named.group(1)) if named else None
    if order_id is None:
        order_id = await db.pool.fetchval("SELECT id FROM orders WHERE customer_id=$1 ORDER BY id DESC LIMIT 1", user["id"])
    if order_id is None:
        raise ApiError(404, "NOT_FOUND", "You have no orders")
    facts = await tool_get_order(order_id, user)
    answer = f"Order {facts['order_id']} is {facts['status']}."
    if any(word in data.question.lower() for word in ("late", "delay", "why", "der", "kyu")):
        answer += " " + REASONS[facts["delay_reason"]]
    calls = [{"name": "get_order", "args": {"order_id": order_id}, "result": facts}]
    if any(word in data.question.lower() for word in ("where", "kahan", "kaha")):
        where = await tool_get_rider_location(order_id, user)
        calls.append({"name": "get_rider_location", "args": {"order_id": order_id}, "result": where})
        if where["location"]:
            answer += f" Your rider is at {where['location']['lat']:.4f}, {where['location']['lng']:.4f}."
        else:
            answer += " I do not have a live rider location right now."
    if facts["eta_seconds"] is not None:
        answer += f" Estimated arrival in about {max(1, round(facts['eta_seconds'] / 60))} minutes."
    return {"answer": answer, "tool_calls": calls}


@router.get("/ops/delays")
async def delays(user: dict = Depends(auth.require("admin"))):
    rows = await db.pool.fetch("SELECT * FROM orders WHERE status NOT IN ('DELIVERED','CANCELLED') ORDER BY id LIMIT 500")
    result = [{"order_id": o["id"], "reason": classify_delay(o, minutes_in_status(o))} for o in rows]
    return {"delays": [x for x in result if x["reason"] != "NONE"]}

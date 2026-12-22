from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, model_validator

from .. import auth, db, events, geo
from ..errors import ApiError
from .orders import OrderId as Id

router = APIRouter(prefix="/api/riders")


class Location(BaseModel):
    lat: float = Field(ge=-85, le=85)
    lng: float = Field(ge=-180, le=180)

    @model_validator(mode="before")
    @classmethod
    def spellings(cls, v):
        if isinstance(v, dict):
            return {"lat": v.get("lat", v.get("latitude")), "lng": v.get("lng", v.get("lon", v.get("longitude")))}
        return v


def own(rider_id: int, user: dict):
    if user["id"] != rider_id:
        raise ApiError(403, "FORBIDDEN", "You can only act as yourself")


@router.post("/{rider_id}/location")
async def ping(rider_id: Id, data: Location, user: dict = Depends(auth.require("rider"))):
    own(rider_id, user)
    await geo.save_location(rider_id, data.lat, data.lng)  # no SQL on this hot path
    for order_id in await db.r.smembers(f"rider:orders:{rider_id}"):
        await events.publish(int(order_id), "location", lat=data.lat, lng=data.lng)
    return {"ok": True}


@router.get("/{rider_id}/offers")
async def offers(rider_id: Id, user: dict = Depends(auth.require("rider"))):
    own(rider_id, user)
    rows = await db.pool.fetch(
        "SELECT id, order_id FROM offers WHERE rider_id=$1 AND status='pending' AND expires_at > now() ORDER BY id",
        rider_id,
    )
    return {"offers": [{"offer_id": x["id"], "order_id": x["order_id"]} for x in rows]}


@router.post("/{rider_id}/offers/{offer_id}/accept")
async def accept(rider_id: Id, offer_id: Id, user: dict = Depends(auth.require("rider"))):
    own(rider_id, user)
    order_id = await db.pool.fetchval("SELECT order_id FROM offers WHERE id=$1 AND rider_id=$2", offer_id, rider_id)
    if not order_id:
        raise ApiError(404, "NOT_FOUND", "Offer not found")

    # One transaction: if any step fails, raising rolls back all of them.
    async with db.pool.acquire() as con, con.transaction():
        order = await con.fetchrow("SELECT status, rider_id FROM orders WHERE id=$1 FOR UPDATE", order_id)
        state = await con.fetchval("SELECT status FROM offers WHERE id=$1", offer_id)
        if state == "accepted" and order["rider_id"] == rider_id:
            return {"order_id": order_id, "rider_id": rider_id}  # safe retry
        if order["status"] != "READY" or order["rider_id"]:
            raise ApiError(409, "ORDER_UNAVAILABLE", "Order is already taken or no longer ready")
        won = await con.fetchval(
            "UPDATE offers SET status='accepted' WHERE id=$1 AND status='pending' AND expires_at > now() RETURNING id",
            offer_id,
        )
        if not won:
            raise ApiError(409, "OFFER_EXPIRED", "This offer has expired")
        room = await con.fetchval(
            "UPDATE users SET active=active+1 WHERE id=$1 AND active < capacity RETURNING id", rider_id
        )
        if not room:
            raise ApiError(409, "AT_CAPACITY", "You are already carrying the maximum number of orders")
        await con.execute("UPDATE orders SET rider_id=$2 WHERE id=$1", order_id, rider_id)

    await db.r.sadd(f"rider:orders:{rider_id}", order_id)
    await events.publish(order_id, "assigned", rider_id=rider_id)
    return {"order_id": order_id, "rider_id": rider_id}

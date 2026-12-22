from math import asin, cos, radians, sin, sqrt

from . import config, db

GEO_KEY = "riders:geo"


def km(lat1, lng1, lat2, lng2) -> float:
    a = sin(radians(lat2 - lat1) / 2) ** 2 + cos(radians(lat1)) * cos(radians(lat2)) * sin(radians(lng2 - lng1) / 2) ** 2
    return 2 * 6371 * asin(sqrt(a))


async def save_location(rider_id: int, lat: float, lng: float):
    async with db.r.pipeline(transaction=False) as p:
        p.geoadd(GEO_KEY, (lng, lat, str(rider_id)))  # Redis wants lng first
        p.set(f"rider:alive:{rider_id}", "1", ex=config.RIDER_TTL_SECONDS)
        await p.execute()


async def location(rider_id: int):
    """(lat, lng), or None when the rider has been silent for 60 s."""
    if not await db.r.exists(f"rider:alive:{rider_id}"):
        return None
    pos = (await db.r.geopos(GEO_KEY, str(rider_id)))[0]
    return (pos[1], pos[0]) if pos else None


async def nearest_riders(lat: float, lng: float) -> list[int]:
    ids = await db.r.geosearch(GEO_KEY, longitude=lng, latitude=lat, radius=config.RADIUS_KM, unit="km", sort="ASC")
    if not ids:
        return []
    alive = await db.r.mget([f"rider:alive:{i}" for i in ids])
    return [int(i) for i, a in zip(ids, alive) if a]


async def eta_seconds(order) -> int | None:
    if not order["rider_id"] or order["status"] in ("DELIVERED", "CANCELLED"):
        return None
    rider = await location(order["rider_id"])
    if not rider:
        return None
    drop = (order["drop_lat"], order["drop_lng"])
    if order["status"] == "PICKED_UP":
        distance = km(*rider, *drop)
    else:  # rider still has to reach the restaurant first
        shop = await db.pool.fetchrow("SELECT lat,lng FROM users WHERE id=$1", order["restaurant_id"])
        distance = km(*rider, shop["lat"], shop["lng"]) + km(shop["lat"], shop["lng"], *drop)
    return round(distance / config.SPEED_KMPH * 3600)
